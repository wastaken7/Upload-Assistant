"""Pure policy shared by the WebUI preview and automatic injection."""

import posixpath
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TypeIs, cast

from src.args import CATEGORY_CHOICES
from src.torrent_clients.path_utils import clean, client_path, coerce_str_list, is_path_under
from src.torrent_clients.qui import RouteHold, native_url, torrent_endpoint

MEDIA_TYPES = [category.upper() for category in CATEGORY_CHOICES] + ["ANIME"]
OPTIONS = {
    "qbit_tag",
    "qbit_cat",
    "qbit_cross_tag",
    "qbit_cross_cat",
    "local_path",
    "remote_path",
    "linking",
    "linked_folder",
    "cross_seed",
    "start_cross_seeds",
    "match_existing_content",
    "use_tracker_as_tag",
    "super_seed_trackers",
    "content_layout",
}
FILTERS = {"priority", "source_tag", "source_category", "path", "tracker"}


def _is_dict(value: object) -> TypeIs[dict[str, Any]]:
    return isinstance(value, dict)


def validate_settings(settings: dict[str, Any]) -> None:
    if not isinstance(settings, dict) or type(settings.get("enabled")) is not bool or not isinstance(settings.get("instances"), dict):
        raise RouteHold("Invalid routing settings.")
    if set(settings) - {"url", "api_key", "ca_file", "enabled", "instances"}:
        raise RouteHold("Unknown routing setting.")
    for field in ("url", "api_key", "ca_file"):
        value = settings.get(field, "")
        if not isinstance(value, str) or any(ord(c) < 32 for c in value):
            raise RouteHold("Invalid Qui connection setting.")
    if not settings.get("api_key", "").isascii():
        raise RouteHold("Invalid Qui API key.")
    if settings.get("ca_file") and not absolute(settings["ca_file"]):
        raise RouteHold("Use an absolute CA file path.")
    if settings.get("url"):
        native_url(settings["url"])
    for name, card in settings["instances"].items():
        if not isinstance(name, str) or name.strip() != name or name.casefold() == "none":
            raise RouteHold("Invalid client name.")
        if name.startswith("qui:"):
            torrent_endpoint(name)
        if not name or "," in name or not _is_dict(card) or set(card) - {"types", "defaults"} or not _is_dict(card.get("types")) or set(card["types"]) - set(MEDIA_TYPES):
            raise RouteHold("Invalid client or media assignment.")
        groups: list[tuple[str | None, Any]] = [(None, card.get("defaults", {})), *card["types"].items()]
        for media, values in groups:
            if name.startswith("qui:") and card["types"] and settings["enabled"] and not (settings.get("url") and settings.get("api_key", "").strip()):
                raise RouteHold("Configure Qui before enabling native routes.")
            if not _is_dict(values) or set(values) - (OPTIONS | (FILTERS if media else set())):
                raise RouteHold("Unknown routing option.")
            for key, value in values.items():
                if key == "priority":
                    if type(value) is not int:
                        raise RouteHold("Priority must be a whole number.")
                elif key == "super_seed_trackers":
                    if name.startswith("qui:") or not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in cast(list[object], value)):
                        raise RouteHold("Super-seeding requires a named client and a tracker list.")
                elif key == "match_existing_content":
                    if value not in ("", "off", "prefer", "require") and type(value) is not bool:
                        raise RouteHold("Invalid existing content mode.")
                elif key == "content_layout" and value not in ("Original", "NoSubfolder"):
                    raise RouteHold("Invalid content layout.")
                elif key == "path" and value and (not isinstance(value, str) or not absolute(value)):
                    raise RouteHold("Use an absolute path filter.")
                elif key in ("cross_seed", "start_cross_seeds", "use_tracker_as_tag"):
                    if type(value) is not bool:
                        raise RouteHold("Invalid cross-seed setting.")
                elif key in ("local_path", "remote_path", "linked_folder"):
                    paths = cast(list[object], value) if isinstance(value, list) else [value]
                    for path in paths:
                        if not isinstance(path, str) or not absolute(path):
                            raise RouteHold("Use absolute paths without parent traversal.")
                elif not isinstance(value, str):
                    raise RouteHold("Invalid routing option value.")
            if len(coerce_str_list(values.get("local_path"))) != len(coerce_str_list(values.get("remote_path"))):
                raise RouteHold("Pair each Upload Assistant path with one client path.")
            if values.get("linking") not in (None, "none", "hardlink", "symlink"):
                raise RouteHold("Invalid link method.")


def absolute(path: str) -> bool:
    return (
        path == path.strip()
        and not any(ord(c) < 32 for c in path)
        and (PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute())
        and ".." not in PureWindowsPath(path).parts
    )


def options(config: dict[str, Any], name: str, media: str) -> dict[str, Any]:
    card = config["TORRENT_ROUTING"]["instances"].get(name, {})
    base: dict[str, Any] = {} if name.startswith("qui:") else config.get("TORRENT_CLIENTS", {}).get(name, {})
    # Only validated routing rules may opt into starting a cross-seed.
    client = base.copy()
    client.pop("start_cross_seeds", None)
    # Blank legacy cross-seed labels inherit. A blank supplied by the card
    # below is an explicit clear, distinct from an absent override.
    for key in ("qbit_cross_cat", "qbit_cross_tag"):
        if not client.get(key):
            client.pop(key, None)
    client.update(card.get("defaults", {}))
    client.update(card.get("types", {}).get(media, {}))
    return client


class OutsideMapping(RouteHold):
    """The client maps a different disk."""


def mapped(path: str | Path, client: dict[str, Any]) -> str:
    local = coerce_str_list(client.get("local_path"))
    remote = coerce_str_list(client.get("remote_path"))
    if not local and not remote:
        return client_path(str(path))
    if len(local) != len(remote) or not all(absolute(p) for p in local + remote):
        raise RouteHold("Invalid client path mapping.")
    matches = [(root, dest) for root, dest in zip(local, remote, strict=True) if is_path_under(path, root, client_path=True)]
    if not matches:
        raise OutsideMapping("Payload is outside the configured storage paths.")
    root, destination = max(matches, key=lambda pair: len(PurePosixPath(clean(pair[0])).parts))
    if any(clean(other) == clean(root) and clean(dest) != clean(destination) for other, dest in matches):
        raise RouteHold("Conflicting storage paths.")
    normalized = PurePosixPath(posixpath.normpath(client_path(str(path))))
    suffix = normalized.parts[len(PurePosixPath(clean(root)).parts) :]
    if not suffix:
        return client_path(destination)
    return PurePosixPath(client_path(destination), *suffix).as_posix()


@dataclass(frozen=True)
class Source:
    client: str
    tags: frozenset[str]
    category: str
    infohash: str = ""
    anchor: str = ""


def media_type(config: dict[str, Any], category: str, anime: bool) -> str:
    cards = config["TORRENT_ROUTING"]["instances"]
    if anime and any("ANIME" in card["types"] for card in cards.values()):
        return "ANIME"
    return category.upper()


def sample_path(path: str) -> str:
    if path and not PurePosixPath(path).is_absolute() and not PureWindowsPath(path).is_absolute():
        return str(Path(path).absolute())
    return path


def client_label(name: str) -> str:
    """Only expose plain client keys, never a path, URL or connection string."""
    return name if re.fullmatch(r"qui:[1-9]\d*|[\w .()\[\]-]{1,80}", name) else "named client"


def route(config: dict[str, Any], category: str, anime: bool, path: str, tracker: str, cross: bool, sources: list[Source]) -> tuple[str, str]:
    """Prefer anime to a broad category. Ties never depend on instance order."""
    cards = config["TORRENT_ROUTING"]["instances"]
    path = sample_path(path)
    matches: list[tuple[int, str]] = []
    media = category.upper()
    for media in dict.fromkeys([media_type(config, category, anime), category.upper()]):
        for name, card in cards.items():
            rule = card["types"].get(media)
            if rule is None or (rule.get("tracker") and tracker.upper() != rule["tracker"].upper()):
                continue
            if rule.get("path") and (not path or not is_path_under(path, rule["path"], client_path=True)):
                continue
            if (rule.get("source_tag") or rule.get("source_category")) and not any(
                (not rule.get("source_tag") or rule["source_tag"] in source.tags) and (not rule.get("source_category") or rule["source_category"] == source.category)
                for source in sources
            ):
                continue
            matches.append((rule.get("priority", 0), name))
        if matches:
            break
    if not matches:
        raise RouteHold("No matching media rule. Assign a client or use --client.")
    matches.sort(reverse=True)
    priority, name = matches[0]
    if len(matches) > 1 and priority == matches[1][0]:
        raise RouteHold("Ambiguous media assignments. Set a distinct priority or narrow the filters.")
    conflicts = {source.client for source in sources} - {name}
    if conflicts:
        owners = ", ".join(client_label(owner) for owner in sorted(conflicts))
        raise RouteHold(f"Payload ownership conflict. Already on {owners}, routed to {client_label(name)} ({media}). Select a verified client explicitly or adjust routing.")
    check_destination(config, name, media, tracker, cross)
    return name, media


def check_destination(config: dict[str, Any], name: str, media: str, tracker: str, cross: bool) -> None:
    if name in coerce_str_list(config.get("TRACKERS", {}).get(tracker, {}).get("client_to_skip")):
        raise RouteHold("Tracker excludes the selected client.")
    if not name.startswith("qui:") and not named_qbit(config, name):
        raise RouteHold("The selected qBittorrent client is missing.")
    if cross and not options(config, name, media).get("cross_seed", True):
        raise RouteHold("Cross-seeding is disabled for this route.")


def named_qbit(config: dict[str, Any], name: str) -> bool:
    clients = config.get("TORRENT_CLIENTS")
    return _is_dict(clients) and _is_dict(client := clients.get(name)) and client.get("torrent_client") == "qbit"


def retry_clients(config: dict[str, Any], tracker: str) -> list[str]:
    """Fall back to named qBittorrent clients if a prepared release has lost its routing cards."""
    settings = config.get("TORRENT_ROUTING")
    enabled = _is_dict(settings) and settings.get("enabled") is True
    cards = settings.get("instances") if _is_dict(settings) else None
    fallback = not enabled or not _is_dict(cards) or not cards
    names = config.get("TORRENT_CLIENTS") if fallback else cards
    if not _is_dict(names):
        return []
    choices: list[str] = []
    for name in names:
        if not isinstance(name, str) or name.startswith("-") or name.casefold() == "none" or name != client_label(name):
            continue
        if name.startswith("qui:") and fallback:
            continue
        try:
            check_destination(config, name, "", tracker, False)
        except RouteHold:
            continue
        choices.append(name)
    return choices

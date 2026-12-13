"""Pure policy shared by the WebUI preview and automatic injection."""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TypeIs, cast

from src.args import CATEGORY_CHOICES
from src.torrent_clients.path_utils import coerce_str_list, map_save_path
from src.torrent_clients.qui import RouteHold, native_url, torrent_endpoint

MEDIA_TYPES = [category.upper() for category in CATEGORY_CHOICES] + ["ANIME"]
OPTIONS = {"qbit_tag", "qbit_cat", "qbit_cross_tag", "qbit_cross_cat", "local_path", "remote_path", "linking", "linked_folder", "cross_seed"}
FILTERS = {"priority", "source_tag", "source_category", "path", "tracker"}


def _is_dict(value: object) -> TypeIs[dict[str, Any]]:
    return isinstance(value, dict)


def validate_settings(settings: dict[str, Any]) -> None:
    if not isinstance(settings, dict) or type(settings.get("enabled")) is not bool or not isinstance(settings.get("instances"), dict):
        raise RouteHold("Invalid routing settings.")
    if settings.get("url"):
        native_url(settings["url"])
    for name, card in settings["instances"].items():
        if name.startswith("qui:"):
            torrent_endpoint(name)
        if not name or "," in name or not _is_dict(card) or set(card) - {"types", "defaults"} or not _is_dict(card.get("types")) or set(card["types"]) - set(MEDIA_TYPES):
            raise RouteHold("Invalid client or media assignment.")
        groups: list[tuple[str | None, Any]] = [(None, card.get("defaults", {})), *card["types"].items()]
        for media, values in groups:
            if not _is_dict(values) or set(values) - (OPTIONS | (FILTERS if media else set())):
                raise RouteHold("Unknown routing option.")
            for key, value in values.items():
                if key == "priority":
                    if type(value) is not int:
                        raise RouteHold("Priority must be a whole number.")
                elif key == "cross_seed":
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
    return (PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()) and ".." not in PureWindowsPath(path).parts


def options(config: dict[str, Any], name: str, media: str) -> dict[str, Any]:
    card = config["TORRENT_ROUTING"]["instances"].get(name, {})
    base: dict[str, Any] = {} if name.startswith("qui:") else config.get("TORRENT_CLIENTS", {}).get(name, {})
    return {**base, **card.get("defaults", {}), **card.get("types", {}).get(media, {})}


class OutsideMapping(RouteHold):
    """The client maps a different disk."""


def mapped(path: Path, client: dict[str, Any]) -> str:
    local = coerce_str_list(client.get("local_path"))
    remote = coerce_str_list(client.get("remote_path"))
    if not local and not remote:
        return str(path).replace("\\", "/")
    if len(local) != len(remote) or not all(absolute(p) for p in local + remote):
        raise RouteHold("Invalid client path mapping.")
    matches = [(Path(root), dest) for root, dest in zip(local, remote, strict=True) if path.is_relative_to(root)]
    if not matches:
        raise OutsideMapping("Payload is outside the configured storage paths.")
    root, destination = max(matches, key=lambda pair: len(pair[0].parts))
    if any(other == root and dest != destination for other, dest in matches):
        raise RouteHold("Conflicting storage paths.")
    return map_save_path(path, root, destination, trailing_slash=False)


@dataclass(frozen=True)
class Source:
    client: str
    tags: frozenset[str]
    category: str
    same_pieces: bool = False


def media_type(config: dict[str, Any], category: str, anime: bool) -> str:
    cards = config["TORRENT_ROUTING"]["instances"]
    if anime and any("ANIME" in card["types"] for card in cards.values()):
        return "ANIME"
    return category.upper()


def route(config: dict[str, Any], category: str, anime: bool, path: str, tracker: str, cross: bool, sources: list[Source]) -> tuple[str, str]:
    """Prefer anime to a broad category. Ties never depend on instance order."""
    cards = config["TORRENT_ROUTING"]["instances"]
    media = media_type(config, category, anime)
    matches: list[tuple[int, str]] = []
    for name, card in cards.items():
        rule = card["types"].get(media)
        if rule is None:
            continue
        if rule.get("tracker") and tracker.upper() != rule["tracker"].upper():
            continue
        if rule.get("path") and not Path(path).is_relative_to(rule["path"]):
            continue
        if (rule.get("source_tag") or rule.get("source_category")) and not any(
            (not rule.get("source_tag") or rule["source_tag"] in source.tags) and (not rule.get("source_category") or rule["source_category"] == source.category)
            for source in sources
        ):
            continue
        matches.append((rule.get("priority", 0), name))
    if not matches:
        raise RouteHold("No matching media rule. Assign a client or use --client.")
    matches.sort(reverse=True)
    priority, name = matches[0]
    if len(matches) > 1 and priority == matches[1][0]:
        raise RouteHold("Ambiguous media assignments. Set a distinct priority or narrow the filters.")
    if {source.client for source in sources} - {name}:
        raise RouteHold("Payload ownership conflicts with the route. Select a verified client explicitly.")
    check_destination(config, name, media, tracker, cross)
    return name, media


def check_destination(config: dict[str, Any], name: str, media: str, tracker: str, cross: bool) -> None:
    if name in coerce_str_list(config.get("TRACKERS", {}).get(tracker, {}).get("client_to_skip")):
        raise RouteHold("Tracker excludes the selected client.")
    if not name.startswith("qui:") and config.get("TORRENT_CLIENTS", {}).get(name, {}).get("torrent_client") != "qbit":
        raise RouteHold("The selected qBittorrent client is missing.")
    if cross and not options(config, name, media).get("cross_seed", True):
        raise RouteHold("Cross-seeding is disabled for this route.")

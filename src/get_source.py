# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import importlib
import json
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.console import logger
from src.exceptions import WeirdSystemError
from src.meta import Meta
from src.tags import get_tag

GuessitFn = Callable[[str, dict[str, Any] | None], dict[str, Any]]
_guessit_module = importlib.import_module("guessit")
_guessit_fn: GuessitFn = _guessit_module.guessit


def guessit_fn(value: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    return _guessit_fn(value, options)


async def _without_release_group(value: str, meta: Meta) -> str:
    """Remove a recognized trailing release group before GuessIt detects the source."""
    tag = await get_tag(value, meta)
    if not tag:
        return value

    value_path = Path(value)
    if value_path.is_dir():
        stem = value_path.name
        suffix = ""
    else:
        stem = value_path.stem
        suffix = value_path.suffix

    if not stem.casefold().endswith(tag.casefold()):
        return value

    return str(value_path.with_name(f"{stem[: -len(tag)]}{suffix}"))


async def get_source(type: str, video: str, path: str, is_disc: str, meta: Meta, folder_id: str, base_dir: str) -> tuple[str, str]:
    raw_source: object = "BluRay"
    system = ""
    mi: dict[str, Any] = {}
    if meta.is_disc != "BDMV":
        try:
            mi_text = await asyncio.to_thread(Path(f"{base_dir}{'/' + 'tmp' + '/'}{folder_id}/MediaInfo.json").read_text, encoding="utf-8")
            mi = json.loads(mi_text)
        except Exception:
            logger.debug("No mediainfo.json")
    try:
        if meta.manual_source:
            raw_source = meta.manual_source
        else:
            try:
                source_input = await _without_release_group(video, meta)
                raw_source = guessit_fn(source_input).get("source", raw_source)
            except Exception:
                try:
                    source_input = await _without_release_group(path, meta)
                    raw_source = guessit_fn(source_input).get("source", raw_source)
                except Exception:
                    raw_source = "BluRay"
        source = "BluRay"
        if isinstance(raw_source, list):
            raw_list: list[object] = list(raw_source)
            source = str(raw_list[-1]) if raw_list else "BluRay"
        elif isinstance(raw_source, str):
            source = raw_source
        if source in ("Blu-ray", "Ultra HD Blu-ray", "BluRay", "BR") or is_disc == "BDMV":
            if type == "DISC":
                source = "Blu-ray"
            elif type in ("ENCODE", "REMUX"):
                source = "BluRay"
        if is_disc == "DVD" or source in ("DVD", "dvd"):
            try:
                mediainfo = mi
                for track in mediainfo["media"]["track"]:
                    if track["@type"] == "Video":
                        system = str(track.get("Standard", ""))
                if system not in ("PAL", "NTSC"):
                    raise WeirdSystemError
            except Exception:
                try:
                    other = guessit_fn(video).get("other", [])
                    if isinstance(other, list):
                        if "PAL" in other:
                            system = "PAL"
                        elif "NTSC" in other:
                            system = "NTSC"
                except Exception:
                    system = ""
                if system == "" or system not in ("PAL", "NTSC"):
                    # Progressive/film-flagged PAL titles may lack "Standard" and report 24 fps,
                    # so use the frame height (576 = PAL, 480 = NTSC) before falling back to framerate.
                    tracks = mi.get("media", {}).get("track", []) if isinstance(mi, dict) else []
                    video = next((t for t in tracks if isinstance(t, dict) and t.get("@type") == "Video"), {})
                    height = str(video.get("Height", "")).strip()
                    if height == "576":
                        system = "PAL"
                    elif height == "480":
                        system = "NTSC"
                if system == "" or system not in ("PAL", "NTSC"):
                    try:
                        framerate = str(mi["media"]["track"][1].get("FrameRate", ""))
                        if "25" in framerate or "50" in framerate:
                            system = "PAL"
                        elif framerate:
                            system = "NTSC"
                        else:
                            system = ""
                    except Exception:
                        system = ""
            finally:
                if type == "REMUX":
                    system = f"{system} DVD".strip()
                source = system
        if source in ("Web", "WEB") and type == "ENCODE":
            type = "WEBRIP"
        if source in ("HD-DVD", "HD DVD", "HDDVD"):
            if is_disc == "HDDVD":
                source = "HD DVD"
            if type in ("ENCODE", "REMUX"):
                source = "HDDVD"
        if type in ("WEBDL", "WEBRIP"):
            source = "Web"
        if source == "Ultra HDTV":
            source = "UHDTV"
    except Exception:
        logger.info(traceback.format_exc())
        source = "BluRay"

    return source, type

"""Optional release checks. A configured check must succeed before upload."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from src.console import logger
from src.meta import Meta
from src.upload_hooks import HOOKS_DIR, hook_path, hook_payload, run_inprocess_hook, run_subprocess_hook, timeout_seconds

DEFAULT_TIMEOUT_SECONDS = 60.0
_HOOK_SETTINGS = ("pre_upload_hooks", "pre_upload_inprocess_hooks")


@dataclass(frozen=True)
class PreUploadHookResult:
    allowed: bool
    reason: str = ""
    hook: str = ""


def pre_upload_hooks_enabled(meta: Meta, config: Mapping[str, Any]) -> bool:
    """Only missing or empty lists disable checks. Malformed settings must be reported."""
    if meta.debug or meta.site_check:
        return False
    defaults = config.get("DEFAULT", {})
    return any(defaults.get(key, ()) not in ([], ()) for key in _HOOK_SETTINGS)


def _message(data: Mapping[str, object]) -> str:
    for key in ("message", "reason"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


async def _check_subprocess(path: Path, payload: bytes, limit_seconds: float) -> str:
    try:
        code, stdout, stderr = await run_subprocess_hook(path, HOOKS_DIR, payload, limit_seconds)
    except TimeoutError:
        return f"Timed out after {limit_seconds:g} seconds."
    if code == 0:
        return ""
    for line in (stderr, stdout):
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and (message := _message(data)):
                return message
    return stderr or stdout or f"Refused upload (exit code {code})."


def _inprocess_reason(result: object) -> str:
    """An empty reason means approval. Unexpected return types fail closed."""
    match result:
        case None | True | tuple([True, str()]) | {"allow": True}:
            return ""
        case False:
            return "Refused upload."
        case (str() as reason) | tuple([False, str() as reason]):
            return reason.strip() or "Refused upload."
        case {"allow": False}:
            return _message(cast(Mapping[str, object], result)) or "Refused upload."
        case _:
            return "Invalid return value from before_upload(meta, config)."


async def run_pre_upload_hooks(meta: Meta, config: Mapping[str, Any]) -> PreUploadHookResult:
    """Run subprocesses first, then isolated callbacks. Stop at the first refusal."""
    if not pre_upload_hooks_enabled(meta, config):
        return PreUploadHookResult(True)

    defaults = config.get("DEFAULT", {})
    for setting in _HOOK_SETTINGS:
        names = defaults.get(setting, [])
        if not isinstance(names, (list, tuple)):
            return PreUploadHookResult(False, f"{setting} must be a list of script names.")
        if not names:
            continue
        payload = None
        timeout = timeout_seconds(config, "pre_upload_hook_timeout", DEFAULT_TIMEOUT_SECONDS) if setting == "pre_upload_hooks" else None
        for entry in cast(list[object] | tuple[object, ...], names):
            if not isinstance(entry, str) or not entry.strip():
                return PreUploadHookResult(False, f"{setting} must contain non-empty script names.")
            name = entry.strip()
            try:
                path = hook_path(HOOKS_DIR, name)
                if path is None:
                    return PreUploadHookResult(False, "Expected a Python script inside custom_hooks/.", name)
                if not path.is_file():
                    return PreUploadHookResult(False, f"Script not found: {path}", name)

                if timeout is not None:
                    if payload is None:
                        payload = hook_payload(meta, "upload.before")
                    reason = await _check_subprocess(path, payload, timeout)
                else:
                    result = await run_inprocess_hook(path, meta, config, "before_upload")
                    reason = _inprocess_reason(result)
                if reason:
                    return PreUploadHookResult(False, reason, name)
                logger.info(f"[hook: {path.stem}] Finished.", extra={"markup": False})
            except (Exception, SystemExit) as exc:
                logger.error(f"[hook: {name}] Failed: {exc}", extra={"markup": False})
                return PreUploadHookResult(False, f"{type(exc).__name__}: {exc}", name)

    return PreUploadHookResult(True)

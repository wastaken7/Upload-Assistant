"""Run user-managed post-upload hook scripts without coupling them to the core."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypeIs

from src.console import logger
from src.meta import Meta
from src.upload_hooks import HOOKS_DIR, hook_path, hook_payload, run_inprocess_hook, run_subprocess_hook, timeout_seconds

DEFAULT_TIMEOUT_SECONDS = 30.0


def _is_obj_seq(value: object) -> TypeIs[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(value, str)


def _configured_hook_names(config: Mapping[str, Any], setting: str) -> list[str]:
    configured = config.get("DEFAULT", {}).get(setting, [])
    if not _is_obj_seq(configured):
        logger.warning(f"{setting} must be a list of script names; ignoring it.")
        return []
    return [name for name in configured if isinstance(name, str) and name.strip()]


def _hook_path(name: str) -> Path | None:
    path = hook_path(HOOKS_DIR, name)
    if path is None:
        logger.warning(f"Ignoring invalid post-upload hook: {name!r}")
    return path


async def run_post_upload_hooks(meta: Meta, config: Mapping[str, Any]) -> None:
    """Send the final metadata snapshot to each configured user hook.

    Subprocess hooks receive JSON; in-process hooks receive an isolated
    ``meta.copy()`` and a deep copy of the active configuration. Hook failures
    never fail an upload.
    """
    names = _configured_hook_names(config, "post_upload_hooks")
    inprocess_names = _configured_hook_names(config, "post_upload_inprocess_hooks")
    if not names and not inprocess_names:
        return

    HOOKS_DIR.mkdir(parents=True, exist_ok=True)

    if names:
        payload = hook_payload(meta, "upload.finished")
        timeout = timeout_seconds(config, "post_upload_hook_timeout", DEFAULT_TIMEOUT_SECONDS)

        for name in names:
            path = _hook_path(name.strip())
            if path is None:
                continue
            if not path.is_file():
                logger.warning(f"Configured post-upload hook was not found: {path}")
                continue
            try:
                returncode, _, _ = await run_subprocess_hook(path, HOOKS_DIR, payload, timeout)
                if returncode != 0:
                    logger.error(f"[hook: {path.stem}] Exited with code {returncode}.", extra={"markup": False})
                else:
                    logger.info(f"[hook: {path.stem}] Finished.", extra={"markup": False})
            except TimeoutError:
                logger.error(f"[hook: {path.stem}] Timed out after {timeout:g} seconds.", extra={"markup": False})
            except Exception as exc:
                logger.error(f"[hook: {path.stem}] Could not run: {exc}", extra={"markup": False})

    for name in inprocess_names:
        path = _hook_path(name.strip())
        if path is None:
            continue
        if not path.is_file():
            logger.warning(f"Configured in-process post-upload hook was not found: {path}")
            continue
        try:
            await run_inprocess_hook(path, meta, config, "on_upload_finished")
            logger.info(f"[hook: {path.stem}] Finished.", extra={"markup": False})
        except Exception as exc:
            logger.exception(f"[hook: {path.stem}] Failed: {exc}", extra={"markup": False})

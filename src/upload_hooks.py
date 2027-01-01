"""Script loading, subprocess execution and metadata snapshots for custom hooks."""

import asyncio
import contextlib
import copy
import importlib.util
import inspect
import json
import math
import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.app_paths import STATE_DIR
from src.cogs.redaction import PathAwareEncoder
from src.console import logger
from src.meta import Meta

HOOKS_DIR = STATE_DIR / "custom_hooks"


def hook_path(directory: Path, name: str) -> Path | None:
    root = directory.resolve()
    path = (root / name).resolve()
    if path.suffix != ".py" or not path.is_relative_to(root):
        return None
    return path


def timeout_seconds(config: Mapping[str, Any], setting: str, default: float) -> float:
    value = config.get("DEFAULT", {}).get(setting, default)
    try:
        timeout = float(value)
        if math.isfinite(timeout) and timeout > 0 and not isinstance(value, bool):
            return timeout
    except TypeError, ValueError, OverflowError:
        pass
    logger.warning(f"Invalid {setting} {value!r}; using {default:g} seconds.")
    return default


def hook_payload(meta: Meta, event: str) -> bytes:
    return json.dumps({"schema_version": 1, "event": event, "meta": meta.to_dict()}, cls=PathAwareEncoder).encode("utf-8")


async def _relay(stream: asyncio.StreamReader | None, hook_name: str, error: bool = False) -> str:
    """Stream output as it arrives, retaining only the final nonempty line."""
    if stream is None:
        return ""
    last = ""
    log = logger.error if error else logger.info
    async for raw_line in stream:
        line = raw_line.decode(errors="replace").rstrip()
        if line:
            log(f"[hook: {hook_name}] {line}", extra={"markup": False})
            last = line.strip()
    return last


def _hook_process_group_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def _terminate_hook_process_tree(process: asyncio.subprocess.Process) -> None:
    """Terminate the hook and every process that can retain its output pipes."""
    if os.name == "nt" and process.returncode is not None:
        return
    try:
        if os.name == "nt":
            taskkill = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await taskkill.wait()
        elif process.pid is not None:
            os.killpg(process.pid, signal.SIGTERM)
    except OSError, ProcessLookupError:
        pass

    try:
        await asyncio.wait_for(process.wait(), timeout=2)
    except TimeoutError:
        try:
            if os.name == "nt":
                process.kill()
            elif process.pid is not None:
                os.killpg(process.pid, signal.SIGKILL)
        except OSError, ProcessLookupError:
            pass
        await process.wait()


async def _send_payload(process: asyncio.subprocess.Process, payload: bytes) -> None:
    if process.stdin is not None:
        # A hook may exit with its decision without reading the entire snapshot.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(payload)
            await process.stdin.drain()
            process.stdin.close()


async def run_subprocess_hook(path: Path, directory: Path, payload: bytes, limit_seconds: float) -> tuple[int, str, str]:
    """Bound the full exchange, including a blocked stdin or inherited output pipes."""
    logger.info(f"[hook: {path.stem}] Starting.", extra={"markup": False})
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=directory,
        **_hook_process_group_kwargs(),
    )
    try:
        async with asyncio.timeout(limit_seconds):
            code, stdout, stderr, _ = await asyncio.gather(
                process.wait(), _relay(process.stdout, path.stem), _relay(process.stderr, path.stem, error=True), _send_payload(process, payload)
            )
    except BaseException:
        await _terminate_hook_process_tree(process)
        raise
    return code, stdout, stderr


async def run_inprocess_hook(path: Path, meta: Meta, config: Mapping[str, Any], callback_name: str) -> object:
    logger.info(f"[hook: {path.stem}] Starting in-process.", extra={"markup": False})
    module_name = f"_ua_{callback_name}_{path.stem}_{abs(hash(path))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError("could not create a module specification")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    callback = getattr(module, callback_name, None)
    if not callable(callback):
        raise AttributeError(f"Missing callable {callback_name}(meta, config).")
    result = callback(meta.copy(), copy.deepcopy(config))
    return await result if inspect.isawaitable(result) else result

# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import builtins
import contextlib
import contextvars
import importlib
import io
import logging
import os
import re
import sys
import threading
from collections.abc import AsyncGenerator, Callable, Generator, Mapping
from pathlib import Path
from typing import Any, TypeIs

from rich.console import Console
from rich.logging import RichHandler
from rich.progress import Progress
from rich.text import Text

_original_input = builtins.input


def _is_str_mapping(value: object) -> TypeIs[Mapping[str, Any]]:
    return isinstance(value, Mapping)


class PromptBlockedError(BaseException):
    """A question was asked where none may be (while building a Web UI preview).

    A BaseException, so code that falls back to a default on ``Exception`` does
    not hide that the real run would have asked.
    """


_prompts_blocked = contextvars.ContextVar("prompts_blocked", default=False)


@contextlib.contextmanager
def prompts_blocked() -> Generator[None]:
    """Refuse every question asked in this block, including from worker threads it starts."""
    token = _prompts_blocked.set(True)
    try:
        yield
    finally:
        _prompts_blocked.reset(token)


def check_prompt_allowed() -> None:
    if _prompts_blocked.get():
        raise PromptBlockedError("a question was asked while questions are blocked")


def _safe_input(prompt: str = "") -> str:
    """Thread-safe input that avoids readline terminal state corruption.

    When `readline` is imported, calling `input()` in a background thread makes it
    vulnerable to terminal state corruption (like losing echo) if a SIGWINCH occurs
    (e.g., when resizing the terminal or switching windows). Bypassing `readline`
    by using `sys.stdin.readline` natively fixes this at the cost of history and
    advanced editing commands, which aren't needed for our CLI prompts.
    """
    check_prompt_allowed()
    prompt_id = None
    if prompt and os.environ.get("UA_WEBUI_GUI_EVENTS") == "1":
        from src import webui_events

        prompt_id = webui_events.prompt_open("text", prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        line = sys.stdin.readline()
    finally:
        if prompt_id is not None:
            from src import webui_events

            webui_events.prompt_close(prompt_id)
    if not line:
        raise EOFError
    return line.rstrip("\n")


builtins.input = _safe_input


def ansi_to_html(ansi_chunk: str, width: int = 120) -> str:
    """Convert an ANSI-containing text chunk to an HTML fragment using Rich.

    This creates a short-lived Console in record mode, renders the ANSI
    content into it (via Text.from_ansi) and exports an HTML fragment
    with inline styles so it can be embedded directly into the web UI.
    """
    try:
        # Windows pipes and ConPTY end lines with CRLF. Rich decodes a carriage
        # return as "rewrite this line", which would blank every CRLF line.
        ansi_chunk = ansi_chunk.replace("\r\n", "\n")
        c = Console(file=io.StringIO(), record=True, force_terminal=True, width=width)
        # Try parsing ANSI sequences first. If there are no style spans and
        # the chunk looks like Rich markup (e.g. contains [bold] tags),
        # parse as markup so styled output is preserved.
        text = Text.from_ansi(ansi_chunk)
        with contextlib.suppress(Exception):
            if (not getattr(text, "spans", None) or len(text.spans) == 0) and "[" in ansi_chunk and "]" in ansi_chunk:
                # Parse Rich markup into a Text instance
                with contextlib.suppress(Exception):
                    text = Text.from_markup(ansi_chunk)
            # If introspecting spans fails for any reason, proceed with the original text
        c.print(text, end="")
        # inline_styles keeps the fragment self-contained
        # export the recorded renderable as HTML with inline styles
        html = c.export_html(inline_styles=True)
        # Rich returns a full HTML document; extract the body contents so the
        # web UI can embed the fragment directly.
        with contextlib.suppress(Exception):
            import re

            m = re.search(r"<body[^>]*>(.*?)</body>", html, re.S | re.I)
            if m:
                return m.group(1).strip()
        return html
    except Exception:
        # Fallback: escape HTML to avoid breaking the page
        import html as _html

        return f"<div>{_html.escape(ansi_chunk)}</div>"


# Create a shared Console instance used throughout the project.
# Force terminal mode so that when other processes import `src.console.console`
# they will emit ANSI color codes to stdout even when not attached to a real TTY.
_webui_force_color = bool(os.environ.get("UA_WEBUI_FORCE_COLOR", "").strip())
console = Console(
    force_terminal=True,
    color_system="truecolor" if _webui_force_color else "auto",
    legacy_windows=False if _webui_force_color else None,
)

# Rich permits one Live renderable per Console. Long-running local jobs can
# overlap (for example, an early BASE torrent hash alongside Usenet archive
# preparation), so they share one multi-row progress panel instead of raising
# ``LiveError`` and forcing a slower fallback.
_live_progress_lock = threading.Lock()
_shared_progress: Progress | None = None
_shared_progress_users = 0


class CliProgressGate:
    """A hidden progress display that can become visible after CLI prompts."""

    def __init__(self) -> None:
        self.progress: Progress | None = None
        self.users = 0
        self.released = False

    def release(self) -> None:
        with _live_progress_lock:
            self.released = True
            if self.progress is not None:
                self.progress.start()


_cli_progress_gate = contextvars.ContextVar[CliProgressGate | None]("cli_progress_gate", default=None)


@contextlib.contextmanager
def suppress_cli_progress(gate: CliProgressGate | None = None) -> Generator[None]:
    """Temporarily hide terminal progress while background preparation runs."""
    token = _cli_progress_gate.set(gate or CliProgressGate())
    try:
        yield
    finally:
        _cli_progress_gate.reset(token)


def is_cli_progress_suppressed() -> bool:
    """Return whether the current task should avoid rendering terminal progress."""
    gate = _cli_progress_gate.get()
    return gate is not None and not gate.released


@contextlib.contextmanager
def progress_display(*columns: Any, **kwargs: Any) -> Generator[Progress]:
    """Yield a progress panel that safely shares the console's single Live display."""
    global _shared_progress, _shared_progress_users

    gate = _cli_progress_gate.get()
    explicitly_disabled = bool(kwargs.get("disable", False))
    gated = gate is not None and not explicitly_disabled
    shared = gate is None and not explicitly_disabled
    if gated:
        kwargs.pop("disable", None)
    if shared:
        with _live_progress_lock:
            if _shared_progress is None:
                new_progress = Progress(*columns, **kwargs)
                new_progress.start()
                _shared_progress = new_progress
            progress = _shared_progress
            _shared_progress_users += 1
    elif gate is not None and not explicitly_disabled:
        with _live_progress_lock:
            if gate.progress is None:
                gate.progress = Progress(*columns, **kwargs)
                if gate.released:
                    gate.progress.start()
            progress = gate.progress
            gate.users += 1
    else:
        kwargs["disable"] = True
        progress = Progress(*columns, **kwargs)
        progress.start()

    try:
        yield progress
    finally:
        if shared:
            with _live_progress_lock:
                _shared_progress_users -= 1
                if _shared_progress_users == 0 and _shared_progress is not None:
                    _shared_progress.stop()
                    _shared_progress = None
        elif gate is not None and not explicitly_disabled:
            with _live_progress_lock:
                gate.users -= 1
                if gate.users == 0 and gate.progress is not None:
                    gate.progress.stop()
                    gate.progress = None
        else:
            progress.stop()


def _protect_announce_paths(record: logging.LogRecord) -> bool:
    # Apply before dispatch so Rich, the WebUI and per-release logs agree.
    from src.cogs.redaction import redact_announces

    if isinstance(record.msg, str):
        message = record.getMessage()
        safe = redact_announces(message)
        if safe != message:
            record.msg, record.args = safe, ()
    return True


# Configure logger integrated with Rich console
logger = logging.getLogger("UploadAssistant")
logger.setLevel(logging.INFO)
logger.addFilter(_protect_announce_paths)

# Load configuration settings for the RichHandler
config: Mapping[str, Any] = {}
config_default: Mapping[str, Any] = {}
try:
    _data_config = importlib.import_module("data.config")
    _raw_config = getattr(_data_config, "config", None)
    if _is_str_mapping(_raw_config):
        config = _raw_config
        _raw_default = config.get("DEFAULT", {})
        if _is_str_mapping(_raw_default):
            config_default = _raw_default
except ImportError:
    pass

# RichHandler captures logs and outputs them using our shared console instance.
# We enable markup=True to preserve Rich color formatting like [yellow], [red], etc.
rich_handler = RichHandler(
    console=console,
    show_time=bool(config_default.get("console_show_time", False)),
    show_level=bool(config_default.get("console_show_level", False)),
    show_path=bool(config_default.get("console_show_path", False)),
    markup=bool(config_default.get("console_markup", True)),
)
rich_handler.setFormatter(logging.Formatter("%(message)s"))
logger.addHandler(rich_handler)


class LogBufferHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.buffer: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.buffer.append(record)


_log_buffer_lock: asyncio.Lock | None = None
_log_buffer_loop: asyncio.AbstractEventLoop | None = None
_log_buffer_state_lock = threading.Lock()


def _get_log_buffer_lock() -> asyncio.Lock:
    """Return a lock owned by the active event loop.

    The Web UI runs each in-process upload with a fresh ``asyncio.run`` call.
    Asyncio locks cannot be reused after they have been bound to an earlier
    event loop, so replace the lock once that earlier loop has stopped.
    """
    global _log_buffer_lock, _log_buffer_loop

    current_loop = asyncio.get_running_loop()
    with _log_buffer_state_lock:
        if _log_buffer_loop is not current_loop:
            if _log_buffer_loop is not None and _log_buffer_loop.is_running():
                raise RuntimeError("Console log buffering cannot span concurrent event loops")
            _log_buffer_loop = current_loop
            _log_buffer_lock = None

        lock = _log_buffer_lock
        if lock is None:
            lock = asyncio.Lock()
            _log_buffer_lock = lock
        return lock


@contextlib.asynccontextmanager
async def buffer_console_logs() -> AsyncGenerator[None]:
    """Temporarily hold console log output in memory while user prompts are active."""
    async with _get_log_buffer_lock():
        root_logger = logger
        original_rich_handlers = [h for h in root_logger.handlers if isinstance(h, RichHandler)]
        buffer_handler = LogBufferHandler()

        for h in original_rich_handlers:
            root_logger.removeHandler(h)
        root_logger.addHandler(buffer_handler)

        try:
            yield
        finally:
            root_logger.removeHandler(buffer_handler)
            for h in original_rich_handlers:
                root_logger.addHandler(h)
            for record in buffer_handler.buffer:
                for h in original_rich_handlers:
                    h.handle(record)


async def prompt_in_thread[PromptResult](callback: Callable[..., PromptResult], /, *args: Any, **kwargs: Any) -> PromptResult:
    """Run an interactive prompt without blocking the event loop or interleaving logs."""
    # Refuse before the question is printed, not when its answer is read.
    check_prompt_allowed()
    async with buffer_console_logs():
        return await asyncio.to_thread(callback, *args, **kwargs)


# Context variable to hold the path to the current release's log file (e.g. /tmp/<uuid>/upload.log)
current_release_log_path: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_release_log_path", default=None)


class LogFileFormatter(logging.Formatter):
    def __init__(self, fmt: str = "[%(asctime)s] %(levelname)s: %(message)s", datefmt: str = "%Y-%m-%d %H:%M:%S") -> None:
        super().__init__(fmt, datefmt)
        self.console = Console(color_system=None, width=150)
        self.ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

    def format(self, record: logging.LogRecord) -> str:
        # Format the record normally first
        formatted = super().format(record)

        # Strip ANSI escape sequences
        formatted = self.ansi_escape.sub("", formatted)

        # Strip Rich markup using Console
        if getattr(record, "markup", True):
            with contextlib.suppress(Exception):
                formatted = self.console.render_str(formatted).plain

        from src.cogs.redaction import redact_announces

        return redact_announces(formatted)


class DynamicFileHandler(logging.Handler):
    def __init__(self, formatter: logging.Formatter | None = None) -> None:
        super().__init__()
        if formatter:
            self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            # Check if write_log is enabled in config. Use lazy lookup to support reload
            try:
                data_config = importlib.import_module("data.config")
                raw_cfg = getattr(data_config, "config", None)
                write_log = False
                if _is_str_mapping(raw_cfg):
                    raw_def = raw_cfg.get("DEFAULT")
                    if _is_str_mapping(raw_def):
                        write_log = bool(raw_def.get("write_log", False))
            except Exception:
                write_log = False

            if not write_log:
                return

            log_path = current_release_log_path.get()
            if not log_path:
                return

            # Format message
            msg = self.format(record)

            # Ensure target directory exists
            log_dir = Path(log_path).parent
            if str(log_dir) and not log_dir.exists():
                log_dir.mkdir(parents=True, exist_ok=True)

            # Append message to file
            with Path(log_path).open("a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            self.handleError(record)


# Add the dynamic file handler to UploadAssistant logger
dynamic_file_handler = DynamicFileHandler(LogFileFormatter())
logger.addHandler(dynamic_file_handler)


# Most errors are logged at INFO level with red markup, so the log level alone
# cannot find them. Yellow markup is also used for ordinary progress messages
# and is therefore left to the terminal; only WARNING-level records count.
_RED_MARKUP_PREFIX = re.compile(r"^\s*\[(?:bold red|red bold|red|bold #ff0000|#ff0000)\]", re.I)
_MAX_GUI_NOTICES = 500


class GuiNoticeHandler(logging.Handler):
    """Forward errors and warnings to the Web UI's GUI mode.

    Records logged with ``extra={"ua_gui": False}`` are skipped; they are
    either decoration or already reported as a structured event.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.sent = 0
        self.item: int | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "ua_gui", True) is False:
            return
        from src import webui_events

        # The limit applies per queue item, so a noisy item cannot hide later ones.
        item = webui_events.current_item_index()
        if item != self.item:
            self.item = item
            self.sent = 0
        if self.sent >= _MAX_GUI_NOTICES:
            return
        try:
            message = record.getMessage()
            first_line = message.lstrip("\n").split("\n", 1)[0]
            if record.levelno >= logging.ERROR or _RED_MARKUP_PREFIX.match(first_line):
                level = "error"
            elif record.levelno >= logging.WARNING:
                level = "warning"
            else:
                return
            text = webui_events.plain_text(message, markup=getattr(record, "markup", True) is not False)
            # Skip box drawing, separators and other lines without words.
            if sum(char.isalnum() for char in text) < 3:
                return
            self.sent += 1
            webui_events.notice(level, text)
        except Exception:
            self.handleError(record)


_gui_prompt_events_installed = False


def install_gui_prompt_events() -> None:
    """Announce cli_ui prompts as structured events; answers still go through stdin.

    Called by the upload entry point rather than at import time: importing
    cli_ui initialises colorama, which must not happen as a side effect of
    importing this module.
    """
    global _gui_prompt_events_installed
    if _gui_prompt_events_installed or os.environ.get("UA_WEBUI_GUI_EVENTS") != "1":
        return
    _gui_prompt_events_installed = True
    import cli_ui

    from src import webui_events

    def question_text(tokens: tuple[Any, ...]) -> str:
        return " ".join(str(token) for token in tokens if isinstance(token, str)).strip()

    original_yes_no = cli_ui.ask_yes_no
    original_string = cli_ui.ask_string
    original_choice = cli_ui.ask_choice
    original_select = cli_ui.select_choices

    def ask_yes_no(*question: Any, default: bool = False) -> bool:
        prompt_id = webui_events.prompt_open("yes_no", question_text(question), default=default)
        try:
            return original_yes_no(*question, default=default)
        finally:
            webui_events.prompt_close(prompt_id)

    def ask_string(*question: Any, default: str | None = None) -> str | None:
        prompt_id = webui_events.prompt_open("text", question_text(question), default=default)
        try:
            return original_string(*question, default=default)
        finally:
            webui_events.prompt_close(prompt_id)

    def ask_choice(*prompt: Any, choices: list[Any], func_desc: Callable[[Any], str] | None = None, sort: bool | None = True) -> Any:
        describe = func_desc or str
        # Sort first so the announced order matches the numbers cli_ui prints.
        if sort:
            choices.sort(key=describe)
        prompt_id = webui_events.prompt_open("choice", question_text(prompt), choices=[describe(choice) for choice in choices])
        try:
            return original_choice(*prompt, choices=choices, func_desc=func_desc, sort=False)
        finally:
            webui_events.prompt_close(prompt_id)

    def select_choices(*prompt: Any, choices: list[Any], func_desc: Callable[[Any], str] | None = None, sort: bool | None = True) -> Any:
        describe = func_desc or str
        if sort:
            choices.sort(key=describe)
        prompt_id = webui_events.prompt_open("multi_choice", question_text(prompt), choices=[describe(choice) for choice in choices])
        try:
            return original_select(*prompt, choices=choices, func_desc=func_desc, sort=False)
        finally:
            webui_events.prompt_close(prompt_id)

    cli_ui.ask_yes_no = ask_yes_no
    cli_ui.ask_string = ask_string
    cli_ui.ask_choice = ask_choice
    cli_ui.select_choices = select_choices


if os.environ.get("UA_WEBUI_GUI_EVENTS") == "1":
    gui_notice_handler = GuiNoticeHandler()
    logger.addHandler(gui_notice_handler)

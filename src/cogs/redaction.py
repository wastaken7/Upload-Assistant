# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import aiofiles

from src.meta import Meta

if TYPE_CHECKING:
    from upload import Meta

SENSITIVE_KEYS: set[str] = {
    "token",
    "passkey",
    "password",
    "auth",
    "cookie",
    "csrf",
    "email",
    "username",
    "catbox_userhash",
    "user",
    "key",
    "info_hash",
    "AntiCsrfToken",
    "torrent_pass",
    "Popcron",
}


class PathAwareEncoder(json.JSONEncoder):
    """JSON encoder that converts pathlib.Path objects to strings."""

    def default(self, o: Any) -> Any:
        if isinstance(o, Path):
            return str(o)
        return super().default(o)


# An HTTP request line can contain just the path. Require a standalone
# leading slash and a second segment in that case. Query-only relative
# requests are handled by _PRIVATE_QUERY so their parameter names survive.
_PATH_SEGMENT = r"""[^/\s"'<>?#\[\]`|]+"""
_ORIGIN = r"""(?<![a-z0-9+.-])(?P<scheme>https?|udp|wss?)://(?:[^/\s"<>?#\[\]`|]*@)?(?P<host>\[[\da-f:.]+\](?::\d+)?|[^/\s"'<>?#\[\]`|]+)"""
_RELATIVE = r"""(?:^|(?<=[\s"'<>(){}\[\],;:=`|*]))""" rf"(?=/{_PATH_SEGMENT}/)"
# A period or Markdown emphasis can close a sentence or wrapper, but
# cannot split a filename or identifier such as announce.py or announce_url.
_SENTENCE_PUNCTUATION = ".!:\u2026\u3002\u3001\uff01\uff1f\uff0c\uff1a\uff1b\u2019\u201d"
_ENDPOINT_END = rf"""(?=[/?#]|(?:[{_SENTENCE_PUNCTUATION}]+|__?|~~)?(?:[\s"'<>()\]}},;`|*]|\[[a-z#/@][^\[\]\n]*\]|$))"""


def _encoded_literal(value: str) -> str:
    # Match escapes only in the endpoint, without decoding URL boundaries or log text.
    return "".join(f"(?:{char}|%{ord(char):02x}|%{ord(char.upper()):02x})" for char in value)


_ANNOUNCE_PATH = re.compile(
    rf"""(?:{_ORIGIN}|{_RELATIVE})/(?:{_PATH_SEGMENT}/)*{_encoded_literal("announce")}(?:(?:\.|%2e){_encoded_literal("php")})?{_ENDPOINT_END}"""
    r"""(?:[/?#][^\s"'<>\[\]`|]*)?""",
    re.I,
)
_PRIVATE_QUERY = re.compile(r"""([?&](?:passkey|key|token|api_key|auth|info_hash|torrent_pass)=)[^&\s]+""", re.I)
# Any Rich style can include a URL. Only split brackets with a path or
# query marker so a bracketed IPv6 host stays attached to its URL.
_RICH_STYLE = re.compile(r"\[[a-z#][^\[\]]*\]", re.I)
_RICH_TAG = re.compile(r"(\[(?=[^\[\]\r\n]*[/?&])[^\[\]\r\n]*\])")


def redact_announces(text: str) -> str:
    if "[" not in text:
        return _redact_urls(text, "[REDACTED]")
    # The captured opening tags occupy the odd positions. Brackets in a
    # replacement there would close the tag before its visible text.
    return "".join("[" + _redact_urls(part[1:-1], "REDACTED") + "]" if index % 2 else _redact_urls(part, "[REDACTED]") for index, part in enumerate(_RICH_TAG.split(text)))


def _redact_urls(text: str, placeholder: str) -> str:
    def replace(match: re.Match[str]) -> str:
        origin = f"{match['scheme']}://{match['host']}" if match["scheme"] else ""
        # Underscores, stars and tildes can also occur inside a credential.
        # Preserve only trailing markup, never split the token at them.
        path = match[0]
        trailing = path[len(path.rstrip(")]},;*_~" + _SENTENCE_PUNCTUATION)) :]
        return origin + "/" + placeholder + trailing

    if "announce" in text.lower() or "%" in text:
        text = _ANNOUNCE_PATH.sub(replace, text)
    # A named query parameter is explicit even when only a relative URL was logged.
    if "?" in text or "&" in text:

        def redact_span(match: re.Match[str]) -> str:
            span = match[0]
            first = _PRIVATE_QUERY.search(span)
            if not first:
                return span

            # Locate markup once per whitespace-delimited span, not once per key.
            # An unpaired delimiter can be part of the credential itself.
            prefix = span[: first.start()]
            end = len(span)
            attribute = re.match(r"""[\w:-]+=(["'])""", prefix)
            if attribute:
                quote = span.find(attribute[1], first.start())
                if quote != -1:
                    end = quote
            elif prefix.startswith("|"):
                boundary = span.find("|", first.start())
                if boundary != -1:
                    end = boundary
            elif _RICH_STYLE.match(prefix):
                tag = _RICH_STYLE.search(span, first.start())
                if tag:
                    end = tag.start()
            else:
                closing = {"(": ")", "{": "}", "<": ">", "\u201c": "\u201d", "\u2018": "\u2019"}
                closers: list[str] = []
                for opener in prefix:
                    if opener not in closing and opener not in "'\"`*_~":
                        break
                    closers.append(closing.get(opener, opener))
                suffix = "".join(reversed(closers))
                if span.endswith(suffix):
                    end -= len(suffix)
            return "".join(_PRIVATE_QUERY.sub(lambda item: item[1] + placeholder, part) for part in (span[:end], span[end:]))

        # Isolate quoted JSON fields before scanning whitespace spans. Escaped
        # quotes inside a value must not end a credential prematurely.
        if '"' in text and ":" in text:
            fields = re.split(r'([{,]\s*"(?:[^"\\]|\\.)*"\s*:\s*")((?:[^"\\]|\\.)*)(")', text)
            return "".join(re.sub(r"\S+", redact_span, part) for part in fields)
        text = re.sub(r"\S+", redact_span, text)
    return text


class Redaction:
    @staticmethod
    def extract_json_blocks(text: str) -> list[tuple[int, int]]:
        """Extract JSON-like blocks from a string using bracket counting.

        Returns a list of (start, end) slices where `text[start:end]` is a candidate JSON
        object (`{...}`) or array (`[...]`). This supports *nested* JSON by tracking a
        bracket stack, and ignores brackets that occur inside quoted strings.

        Notes / limitations:
        - This is a best-effort extractor for embedded JSON substrings.
        - It does not attempt to support non-standard JSON (JSON5, trailing commas, etc.).
        - Blocks are only redacted if `json.loads` successfully parses them.
        """
        blocks: list[tuple[int, int]] = []
        stack: list[str] = []
        start: int | None = None
        in_string = False
        string_char: str | None = None
        escape = False

        for i, ch in enumerate(text):
            if escape:
                escape = False
                continue

            if in_string:
                if ch == "\\":
                    escape = True
                elif ch == string_char:
                    in_string = False
                    string_char = None
                continue

            if ch == '"':
                in_string = True
                string_char = ch
                continue

            if ch in ("{", "["):
                if not stack:
                    start = i
                stack.append(ch)
                continue

            if ch in ("}", "]") and stack:
                top = stack[-1]
                if (ch == "}" and top == "{") or (ch == "]" and top == "["):
                    stack.pop()
                    if not stack and start is not None:
                        blocks.append((start, i + 1))
                        start = None

        return blocks

    @staticmethod
    def redact_value(val: Any, sensitive_keys: set[str] | None = None, public_ids: Iterable[object] = ()) -> Any:
        """Redact sensitive values, including passkeys in URLs and JSON substrings.

        ``public_ids`` are identifiers known to be public, such as a torrent ID that is
        a hash; a long hex string equal to one of them is kept, any other is redacted.
        """
        keys = sensitive_keys or SENSITIVE_KEYS
        kept = {str(value).lower() for value in public_ids if value not in (None, "")}
        if isinstance(val, str):
            # First, try to find and redact embedded JSON substrings within the string.
            # This uses bracket counting (not regex) so it can handle nested JSON.
            blocks = Redaction.extract_json_blocks(val)
            for start, end in reversed(blocks):
                json_str = val[start:end]
                try:
                    parsed = json.loads(json_str)
                except json.JSONDecodeError, TypeError:
                    continue

                try:
                    redacted = Redaction.redact_private_info(parsed, keys)
                    redacted_str = json.dumps(redacted)
                except TypeError, ValueError:
                    continue

                val = val[:start] + redacted_str + val[end:]

            val = redact_announces(val)
            # Redact content between /proxy/ and /api (e.g. /proxy/<secret>/api)
            val = re.sub(r"(?<=/proxy/)[^/]+(?=/api)", "[REDACTED]", val)
            # Redact long hex or base64-like strings (common for tokens)
            val = re.sub(r"\b[a-fA-F0-9]{32,}\b", lambda match: match.group(0) if match.group(0).lower() in kept else "[REDACTED]", val)
        return val

    @staticmethod
    def redact_private_info(data: Any, sensitive_keys: set[str] | None = None) -> Any:
        """Recursively redact sensitive info in dicts/lists/strings containing JSON."""
        keys = sensitive_keys or SENSITIVE_KEYS
        if isinstance(data, dict):
            typed_data = cast(dict[str, Any], data)
            return {k: ("[REDACTED]" if any(s.lower() in k.lower() for s in keys) else Redaction.redact_private_info(v, keys)) for k, v in typed_data.items()}
        if isinstance(data, list):
            return [Redaction.redact_private_info(item, keys) for item in cast(list[Any], data)]
        if isinstance(data, str):
            # Try to parse as JSON first
            try:
                parsed_json = json.loads(data)
                redacted_json = Redaction.redact_private_info(parsed_json, keys)
                return json.dumps(redacted_json)
            except json.JSONDecodeError, TypeError:
                # Not valid JSON, treat as regular string
                return Redaction.redact_value(data, keys)
        return data

    @staticmethod
    async def clean_meta_for_export(meta: Meta) -> Meta:
        """
        Removes all 'status_message' keys from meta.tracker_status and
        removes or clears 'torrent_comments' from meta.
        """
        # tracker status is not in the saved meta file, but adding the catch here
        # in case the meta file is updated in the future
        tracker_status = meta.tracker_status
        if tracker_status:
            typed_status = cast(dict[str, dict[str, Any]], tracker_status)
            for tracker in list(typed_status):  # list() to avoid RuntimeError if deleting keys
                if "status_message" in typed_status[tracker]:
                    del typed_status[tracker]["status_message"]

        if "torrent_comments" in meta:
            meta.pop("torrent_comments")

        if "matched_episode_ids" in meta:
            meta.pop("matched_episode_ids")

        output_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/meta.json"
        async with aiofiles.open(output_path, "w", encoding="utf-8") as f:
            export_data = meta.to_dict()
            export_data.pop("archive_password", None)
            # Trump plans belong to one duplicate review; a reused meta file must not send them again.
            export_data.pop("trump_plans", None)
            await f.write(json.dumps(export_data, indent=4, cls=PathAwareEncoder))

        return meta


def extract_json_blocks(text: str) -> list[tuple[int, int]]:
    return Redaction.extract_json_blocks(text)


def redact_value(val: Any) -> Any:
    return Redaction.redact_value(val)


def redact_private_info(data: Any, sensitive_keys: set[str] | None = None) -> Any:
    return Redaction.redact_private_info(data, sensitive_keys)


async def clean_meta_for_export(meta: Meta) -> Meta:
    return await Redaction.clean_meta_for_export(meta)

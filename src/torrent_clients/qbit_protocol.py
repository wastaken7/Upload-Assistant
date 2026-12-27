"""Torrent identity and add acknowledgements shared by qBittorrent transports."""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, cast

import bencodepy

if TYPE_CHECKING:
    from torf import Torrent


_bencode: Callable[[object], bytes] = cast(Any, bencodepy).encode


def _hybrid_metainfo(torrent: Torrent) -> dict[bytes, Any]:
    # torf.convert() requires text keys, but BEP 52 piece layers are keyed by
    # binary Merkle roots. Let bencodepy encode that one field losslessly.
    if "piece layers" not in torrent.metainfo:
        return torrent.convert()
    copy = torrent.copy()
    layers = cast(dict[str, Any], copy.metainfo).pop("piece layers")
    encoded = copy.convert()
    encoded[b"piece layers"] = layers
    return encoded


def qbit_dump(torrent: Torrent) -> bytes:
    if "piece layers" not in torrent.metainfo or torrent.metainfo["info"].get("meta version") != 2:
        return torrent.dump()
    torrent.validate()
    return _bencode(_hybrid_metainfo(torrent))


@dataclass(frozen=True)
class QbitHashes:
    id: str
    values: frozenset[str]

    def matches(self, row: object) -> bool:
        for key in ("hash", "infohash_v1", "infohash_v2"):
            value = cast(Mapping[str, Any], row).get(key) if isinstance(row, Mapping) else getattr(row, key, None)
            if isinstance(value, str) and value and value.lower() in self.values:
                return True
        return False

    def in_rows(self, rows: object) -> bool:
        # qbittorrentapi returns a UserList of TorrentDictionary objects.
        return isinstance(rows, Sequence) and not isinstance(rows, str | bytes) and any(self.matches(row) for row in cast(Sequence[object], rows))


def qbit_hashes(torrent: Torrent | str | QbitHashes) -> QbitHashes:
    """Use the WebUI's 40-character ID for requests and full hashes for matching."""
    if isinstance(torrent, QbitHashes):
        return torrent
    if isinstance(torrent, str):
        value = torrent.lower()
        torrent_id = value[:40] if len(value) == 64 else value
        return QbitHashes(torrent_id, frozenset({torrent_id, value}))
    v1 = torrent.infohash.lower()
    info = torrent.metainfo["info"]
    if info.get("meta version") == 2 or "file tree" in info:
        v2 = hashlib.sha256(_bencode(_hybrid_metainfo(torrent)[b"info"])).hexdigest()
        return QbitHashes(v2[:40], frozenset({v2[:40], v2, v1}))
    return QbitHashes(v1, frozenset({v1}))


class AddOutcome(Enum):
    ACCEPTED = auto()
    REJECTED = auto()
    UNKNOWN = auto()


def _add_body(result: object) -> Mapping[str, Any] | None:
    if isinstance(result, str):
        text = result.strip().lower()
        if text in {"ok.", "fails."}:
            return {"success": text == "ok."}
        try:
            result = json.loads(result)
        except ValueError, RecursionError:
            return None
    return cast(Mapping[str, Any], result) if isinstance(result, Mapping) else None


_COUNTS = ("successCount", "success_count", "added")
_PENDING_COUNTS = ("pending", "pendingCount", "pending_count")


def _positive_count(data: Mapping[str, Any], keys: tuple[str, ...]) -> bool:
    return any(type(data.get(k)) is int and data[k] > 0 for k in keys)


def _rejected(data: Mapping[str, Any]) -> bool:
    if data.get("success") is False or any(data.get(key) for key in ("error", "errors", "failureCount", "failure_count")):
        return True
    if any(value for key, value in data.items() if key.startswith("failed")):
        return True
    return not _positive_count(data, _PENDING_COUNTS) and any(type(data.get(key)) is int and data[key] == 0 for key in _COUNTS)


def add_failed(result: object) -> bool:
    """Action endpoints may return an empty success body or pending work."""
    if isinstance(result, str) and not result.strip():
        return False
    data = _add_body(result)
    return data is None or _rejected(data) or (data.get("success") is not True and not _positive_count(data, _COUNTS + _PENDING_COUNTS))


def add_outcome(result: object, hashes: QbitHashes | None) -> AddOutcome:
    """Only a positive acknowledgement can establish ownership of a stopped add."""
    data = _add_body(result)
    if data is None:
        return AddOutcome.UNKNOWN
    if _rejected(data):
        return AddOutcome.REJECTED
    for key in ("added_torrent_ids", "addedTorrentIds", "hashes"):
        if key in data:
            ids = data[key]
            if isinstance(ids, str):
                ids = [ids]
            if hashes is None or not isinstance(ids, list) or not any(isinstance(value, str) and value.lower() in hashes.values for value in cast(list[object], ids)):
                return AddOutcome.UNKNOWN
    if data.get("success") is True or _positive_count(data, _COUNTS):
        return AddOutcome.ACCEPTED
    return AddOutcome.UNKNOWN

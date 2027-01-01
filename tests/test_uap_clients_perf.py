# ruff: noqa: S101

import asyncio
import os
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bencode
import httpx
import pytest
from torf import Torrent

from src.clients import Clients
from src.meta import Meta
from src.torrent_clients.qbittorrent import qbittorrent_cached_clients, qbittorrent_locks
from src.torrent_manifest import TorrentManifest


def release_meta(tmp_path: Path) -> Meta:
    video = tmp_path / "Fictional.Release.mkv"
    video.touch()
    return Meta(base_dir=str(tmp_path), uuid=video.stem, path=str(video), filelist=[str(video)], client="none")


def torrent_bytes(meta: Meta, fill: bytes = b"x") -> bytes:
    torrent = Torrent()
    torrent.metainfo["info"] = {
        "name": Path(meta.path).name,
        "length": 8 * 1024 * 1024,
        "piece length": 1024 * 1024,
        "pieces": fill * 160,
    }
    return torrent.dump()


def proxy_sessions(monkeypatch, handler):
    async_client = httpx.AsyncClient
    sessions = []
    settings = []

    def open_session(**kwargs):
        settings.append(kwargs)
        session = async_client(transport=httpx.MockTransport(handler), **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr("src.clients.httpx.AsyncClient", open_session)
    return sessions, settings


@pytest.mark.asyncio
async def test_proxy_lookups_overlap_but_first_client_wins(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    first_search_may_finish = asyncio.Event()
    calls = []
    names = ("first", "second")

    async def respond(request):
        name = request.url.host.split(".")[0]
        action = request.url.path.rsplit("/", 1)[1]
        calls.append((name, action))
        if action == "search":
            if name == "first":
                await asyncio.wait_for(first_search_may_finish.wait(), timeout=2)
            else:
                first_search_may_finish.set()
            return httpx.Response(
                200,
                json={"torrents": [{"hash": "a" * 40, "name": Path(meta.path).name, "content_path": meta.path, "comment": name}]},
            )
        assert action == "export"
        return httpx.Response(200, content=torrent_bytes(meta, name[:1].encode()))

    sessions, settings = proxy_sessions(monkeypatch, respond)
    monkeypatch.setattr("src.clients.record_event_async", AsyncMock())
    clients = Clients(
        {
            "DEFAULT": {"searching_client_list": list(names)},
            "TORRENT_CLIENTS": {name: {"torrent_client": "qbit", "enable_search": True, "qui_proxy_url": f"https://{name}.invalid/"} for name in names},
        }
    )
    monkeypatch.setattr(clients, "_extract_tracker_ids_from_comment", lambda comment: {"PTP": {"first": "100", "second": "200"}[comment]})

    chosen = await clients.find_existing_torrent(meta)

    manifest = TorrentManifest(meta.base_dir, meta.uuid)
    assert chosen is not None
    assert manifest.entry_for_path(chosen).origin == "client:first"
    assert {entry.origin for entry in manifest.entries()} == {"client:first", "client:second"}
    assert meta.get_tracker_id("PTP") == "100"
    assert meta.reuse_torrent_client == "first"
    assert meta.client == "none"
    assert calls == [("first", "search"), ("second", "search"), ("first", "export"), ("second", "export")]
    assert len(sessions) == 2 and all(session.is_closed for session in sessions)
    assert [options["timeout"] for options in settings] == [10.0, 10.0]


@pytest.mark.asyncio
async def test_exact_hash_exports_share_default_proxy_session(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    meta.torrenthash = "a" * 40
    meta.ext_torrenthash = "b" * 40
    requested = []

    async def respond(request):
        requested.append(request.content.decode())
        if len(requested) == 1:
            return httpx.Response(404)
        return httpx.Response(200, content=torrent_bytes(meta))

    sessions, settings = proxy_sessions(monkeypatch, respond)
    clients = Clients({"TORRENT_CLIENTS": {"qui": {"torrent_client": "qbit", "qui_proxy_url": "https://qui.invalid"}}})
    direct = AsyncMock(side_effect=AssertionError("404 must not fall back to WebUI"))
    monkeypatch.setattr(clients, "init_qbittorrent_client", direct)

    chosen = await clients._search_single_client_for_torrent(meta, "qui", False, False, None)

    assert isinstance(chosen, str) and Path(chosen).stem == meta.ext_torrenthash
    assert requested == [f"hash={meta.torrenthash}", f"hash={meta.ext_torrenthash}"]
    assert settings == [{}]
    assert len(sessions) == 1 and sessions[0].is_closed
    direct.assert_not_awaited()


@pytest.mark.asyncio
async def test_proxy_failure_reuses_direct_connection_for_remaining_hashes(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    meta.torrenthash = "a" * 40
    meta.ext_torrenthash = "b" * 40
    proxy_calls = []
    exports = []

    async def respond(request):
        proxy_calls.append(request.content.decode())
        return httpx.Response(503)

    def export(*, torrent_hash):
        exports.append(torrent_hash)
        return b"" if torrent_hash == meta.torrenthash else torrent_bytes(meta)

    sessions, _ = proxy_sessions(monkeypatch, respond)
    clients = Clients(
        {
            "TORRENT_CLIENTS": {
                "qui": {
                    "torrent_client": "qbit",
                    "qui_proxy_url": "https://qui.invalid",
                    "qbit_url": "https://webui.invalid",
                    "qbit_port": 443,
                    "qbit_user": "fictional",
                }
            }
        }
    )
    direct = AsyncMock(return_value=SimpleNamespace(torrents_export=export))
    monkeypatch.setattr(clients, "init_qbittorrent_client", direct)

    chosen = await clients._search_single_client_for_torrent(meta, "qui", False, False, None)

    assert isinstance(chosen, str) and Path(chosen).stem == meta.ext_torrenthash
    assert proxy_calls == [f"hash={meta.torrenthash}"]
    assert exports == [meta.torrenthash, meta.ext_torrenthash]
    direct.assert_awaited_once()
    assert sessions[0].is_closed


@pytest.mark.asyncio
async def test_cancelled_prefetch_closes_all_proxy_sessions(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    names = ("first", "second")
    started = set()
    all_started = asyncio.Event()

    async def respond(request):
        started.add(request.url.host)
        if len(started) == len(names):
            all_started.set()
        await asyncio.Future()

    sessions, _ = proxy_sessions(monkeypatch, respond)
    clients = Clients(
        {
            "DEFAULT": {"searching_client_list": list(names)},
            "TORRENT_CLIENTS": {name: {"torrent_client": "qbit", "enable_search": True, "qui_proxy_url": f"https://{name}.invalid"} for name in names},
        }
    )

    lookup = asyncio.create_task(clients.find_existing_torrents(meta))
    try:
        await asyncio.wait_for(all_started.wait(), timeout=2)
    finally:
        lookup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await lookup

    assert len(sessions) == 2 and all(session.is_closed for session in sessions)
    assert meta.client == "none"


@pytest.mark.asyncio
async def test_direct_aliases_share_one_rpc_at_a_time(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    names = ("primary", "alias", "independent")
    callers = Counter()
    rpc_lock = threading.Lock()
    independent_started = threading.Event()
    overlapping = []

    def shared_list():
        callers["shared"] += 1
        if not rpc_lock.acquire(blocking=False):
            overlapping.append("shared")
            return []
        try:
            overlapping.append(independent_started.wait(timeout=2))
            return []
        finally:
            rpc_lock.release()

    def independent_list():
        callers["independent"] += 1
        independent_started.set()
        return []

    shared = SimpleNamespace(torrents_info=shared_list)
    independent = SimpleNamespace(torrents_info=independent_list)
    clients = Clients(
        {
            "DEFAULT": {"searching_client_list": list(names)},
            "TORRENT_CLIENTS": {name: {"torrent_client": "qbit", "enable_search": True, "name": name} for name in names},
        }
    )
    monkeypatch.setattr(clients, "init_qbittorrent_client", AsyncMock(side_effect=lambda client: independent if client["name"] == "independent" else shared))
    monkeypatch.setattr("src.clients.record_event_async", AsyncMock())

    assert await clients.find_existing_torrents(meta) == []
    assert callers == {"shared": 2, "independent": 1}
    assert overlapping == [True, True]


@pytest.mark.asyncio
async def test_sync_injection_offloads_rpc_and_keeps_config_order(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    meta.client = None
    kinds = ("rtorrent", "deluge", "transmission")
    clients = Clients(
        {
            "DEFAULT": {"injecting_client_list": list(kinds)},
            "TRACKERS": {"TEST": {}},
            "TORRENT_CLIENTS": {kind: {"torrent_client": kind} for kind in kinds},
        }
    )
    torrent_path = tmp_path / "tmp" / meta.uuid / "[TEST].torrent"
    torrent_path.parent.mkdir(parents=True)
    torrent_path.write_bytes(torrent_bytes(meta))
    monkeypatch.setattr(clients, "remote_path_map", AsyncMock(return_value=("/local", "/remote")))
    telemetry = AsyncMock()
    monkeypatch.setattr("src.clients.record_event_async", telemetry)
    event_loop_thread = threading.get_ident()
    operations = []

    def add(kind):
        assert threading.get_ident() != event_loop_thread
        operations.append(kind)
        if kind == "deluge":
            raise RuntimeError("fictional RPC error")

    for kind in kinds:
        monkeypatch.setattr(clients, kind, lambda *_args, kind=kind: add(kind))

    await clients.add_to_client(meta, "TEST")

    assert operations == list(kinds)
    assert [(call.kwargs["service"], call.kwargs["outcome"]) for call in telemetry.await_args_list] == [
        ("rtorrent", "success"),
        ("deluge", "error"),
        ("transmission", "success"),
    ]


@pytest.mark.asyncio
async def test_failed_direct_prefetch_login_is_not_retried(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    infohash = "c" * 40
    init_calls = Counter()
    online_torrent = SimpleNamespace(
        hash=infohash,
        name=Path(meta.path).name,
        save_path=str(tmp_path),
        content_path=meta.path,
        comment="",
    )
    online_client = SimpleNamespace(
        torrents_info=lambda: [online_torrent],
        torrents_properties=lambda **_kwargs: {"comment": ""},
        torrents_export=lambda **_kwargs: torrent_bytes(meta),
    )

    async def fake_init(client):
        init_calls[client["name"]] += 1
        return None if client["name"] == "offline" else online_client

    names = ("offline", "online")
    clients = Clients(
        {
            "DEFAULT": {"searching_client_list": list(names)},
            "TORRENT_CLIENTS": {name: {"torrent_client": "qbit", "enable_search": True, "name": name} for name in names},
        }
    )
    monkeypatch.setattr(clients, "init_qbittorrent_client", fake_init)
    monkeypatch.setattr("src.clients.record_event_async", AsyncMock())

    paths = await clients.find_existing_torrents(meta)

    assert len(paths) == 1
    assert init_calls == {"offline": 1, "online": 1}
    assert meta.reuse_torrent_client == "online"


@pytest.mark.asyncio
async def test_prefetch_qui_fallback_state_is_reused_without_reprobing(tmp_path, monkeypatch):
    meta = release_meta(tmp_path)
    infohash = "d" * 40
    proxy_calls = []
    direct_exports = []

    async def respond(request):
        name = request.url.host.split(".")[0]
        action = request.url.path.rsplit("/", 1)[1]
        proxy_calls.append((name, action))
        if name == "primary":
            return httpx.Response(503)
        return httpx.Response(200, json={"torrents": []})

    primary_torrent = SimpleNamespace(
        hash=infohash,
        name=Path(meta.path).name,
        save_path=str(tmp_path),
        content_path=meta.path,
        comment="",
    )

    def export(*, torrent_hash):
        direct_exports.append(torrent_hash)
        return torrent_bytes(meta)

    direct_client = SimpleNamespace(
        torrents_info=lambda: [primary_torrent],
        torrents_properties=lambda **_kwargs: {"comment": ""},
        torrents_export=export,
    )

    sessions, _ = proxy_sessions(monkeypatch, respond)
    clients = Clients(
        {
            "DEFAULT": {"searching_client_list": ["primary", "secondary"]},
            "TORRENT_CLIENTS": {
                "primary": {
                    "torrent_client": "qbit",
                    "enable_search": True,
                    "qui_proxy_url": "https://primary.invalid",
                    "qbit_url": "https://webui.invalid",
                    "qbit_port": 443,
                    "qbit_user": "fictional",
                },
                "secondary": {
                    "torrent_client": "qbit",
                    "enable_search": True,
                    "qui_proxy_url": "https://secondary.invalid",
                },
            },
        }
    )
    direct_init = AsyncMock(return_value=direct_client)
    monkeypatch.setattr(clients, "init_qbittorrent_client", direct_init)
    monkeypatch.setattr("src.clients.record_event_async", AsyncMock())

    # Remove the staged .torrent file after search_qbit_for_torrent so _search_client_torrents
    # also exercises its post-search export path against qui_access.
    original_search = clients.search_qbit_for_torrent

    async def search_and_clear_staging(meta_arg, client_arg, qbt_client=None, qbt_session=None, proxy_url=None, **kwargs):
        result = await original_search(meta_arg, client_arg, qbt_client, qbt_session, proxy_url, **kwargs)
        if client_arg.get("qui_proxy_url") == "https://primary.invalid":
            assert qbt_client is direct_client
            assert proxy_url is None
            staged = Path(meta_arg.base_dir) / "tmp" / meta_arg.uuid / "torrents" / ".client" / f"{infohash}.torrent"
            staged.unlink(missing_ok=True)
        return result

    monkeypatch.setattr(clients, "search_qbit_for_torrent", search_and_clear_staging)

    paths = await clients.find_existing_torrents(meta)

    assert len(paths) == 1
    assert proxy_calls == [("primary", "search"), ("secondary", "search")]
    assert direct_exports == [infohash, infohash]
    direct_init.assert_awaited_once()
    assert len(sessions) == 2 and all(session.is_closed for session in sessions)
    assert meta.reuse_torrent_client == "primary"


@pytest.mark.asyncio
async def test_concurrent_mapped_rtorrent_injections_isolate_staged_fast_resume_files(tmp_path, monkeypatch):
    local_root = tmp_path / "local"
    release_dir = local_root / "Fictional.Release.2026"
    release_dir.mkdir(parents=True)
    payload = release_dir / "movie.mkv"
    payload.write_bytes(b"fictional movie data")

    torrents_dir = tmp_path / "torrents"
    torrents_dir.mkdir()
    torrent_paths = {}
    for tracker, announce in (("TRACKER_A", "https://a.invalid/announce"), ("TRACKER_B", "https://b.invalid/announce")):
        path = torrents_dir / f"[{tracker}].torrent"
        bencode.bwrite(
            {
                "announce": announce,
                "info": {
                    "files": [{"length": payload.stat().st_size, "path": [payload.name]}],
                    "name": release_dir.name,
                    "piece length": 16384,
                    "pieces": b"0" * 20,
                },
            },
            str(path),
        )
        torrent_paths[tracker] = path

    both_started = threading.Barrier(2, timeout=5)
    first_done = threading.Event()
    staged_remote_paths: list[str] = []
    staged_lock = threading.Lock()
    second_file_existed_after_first_cleanup: list[bool] = []

    def start_verbose(_target, fr_file, _directory_cmd):
        with staged_lock:
            idx = len(staged_remote_paths)
            staged_remote_paths.append(fr_file)
        local_staged = local_root / Path(fr_file).name
        assert local_staged.is_file()
        both_started.wait()
        if idx == 1:
            assert first_done.wait(timeout=5)
            # First worker already finished and unlinked its file; ours must still be intact.
            second_file_existed_after_first_cleanup.append(local_staged.is_file())

    fake_server = SimpleNamespace(load=SimpleNamespace(start_verbose=start_verbose))
    monkeypatch.setattr("src.torrent_clients.rtorrent.xmlrpc.client.Server", lambda *_args, **_kwargs: fake_server)
    monkeypatch.setattr("src.torrent_clients.rtorrent.time.sleep", lambda _seconds: None)

    clients = Clients({})
    client_cfg = {"linking": None, "rtorrent_label": None, "rtorrent_url": "https://rtorrent.invalid"}
    meta = Meta(filelist=[str(payload)], path=str(release_dir))

    def inject(tracker: str, infohash: str) -> None:
        clients.rtorrent(
            str(release_dir),
            str(torrent_paths[tracker]),
            SimpleNamespace(infohash=infohash),
            meta,
            str(local_root),
            "/remote",
            client_cfg,
            tracker,
        )
        # Only the idx == 0 worker can return while idx == 1 waits on first_done.
        first_done.set()

    # Use one normal hash and one containing path traversal characters to verify sanitization too.
    t1 = asyncio.to_thread(inject, "TRACKER_A", "a" * 40)
    t2 = asyncio.to_thread(inject, "TRACKER_B", "../evil/hash?name")
    await asyncio.gather(t1, t2)

    assert len(staged_remote_paths) == 2
    assert staged_remote_paths[0] != staged_remote_paths[1]
    assert all(p.startswith("/remote/fr-") and p.endswith(".torrent") for p in staged_remote_paths)
    assert all(".." not in Path(p).name and "/" not in Path(p).name for p in staged_remote_paths)
    assert second_file_existed_after_first_cleanup == [True]
    # Both staged fast-resume files must be cleaned up.
    assert list(local_root.glob("fr*.torrent")) == []


@pytest.mark.asyncio
async def test_concurrent_hardlinked_rtorrent_injections_serialize_link_population(tmp_path, monkeypatch):
    local_root = tmp_path / "local"
    release_dir = local_root / "Fictional.Release.2026"
    sub_dir = release_dir / "subs"
    sub_dir.mkdir(parents=True)
    payload = release_dir / "movie.mkv"
    payload.write_bytes(b"fictional movie data")
    subtitle = sub_dir / "movie.srt"
    subtitle.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nhello\n")

    linked_root = local_root / "linked"
    linked_root.mkdir()
    expected_dst = linked_root / "shared_links" / release_dir.name

    torrents_dir = tmp_path / "torrents"
    torrents_dir.mkdir()
    torrent_paths = {}
    for tracker, announce in (("TRACKER_A", "https://a.invalid/announce"), ("TRACKER_B", "https://b.invalid/announce")):
        path = torrents_dir / f"[{tracker}].torrent"
        bencode.bwrite(
            {
                "announce": announce,
                "info": {
                    "files": [
                        {"length": payload.stat().st_size, "path": [payload.name]},
                        {"length": subtitle.stat().st_size, "path": ["subs", subtitle.name]},
                    ],
                    "name": release_dir.name,
                    "piece length": 16384,
                    "pieces": b"0" * 20,
                },
            },
            str(path),
        )
        torrent_paths[tracker] = path

    real_link = os.link
    first_dir_created_and_paused = threading.Event()
    allow_linking_to_finish = threading.Event()
    linking_calls: list[Path] = []
    linking_calls_lock = threading.Lock()
    first_paused = False

    def pausing_link(src_file, dst_file):
        nonlocal first_paused
        with linking_calls_lock:
            should_pause = not first_paused
            first_paused = True
        if should_pause:
            assert expected_dst.is_dir()
            first_dir_created_and_paused.set()
            assert allow_linking_to_finish.wait(timeout=5)
        real_link(src_file, dst_file)
        with linking_calls_lock:
            linking_calls.append(Path(dst_file))

    monkeypatch.setattr("src.torrent_clients.rtorrent.os.link", pausing_link)

    rpc_calls: list[str] = []
    rpc_lock = threading.Lock()

    def start_verbose(_target, fr_file, _directory_cmd):
        with rpc_lock:
            rpc_calls.append(fr_file)

    fake_server = SimpleNamespace(load=SimpleNamespace(start_verbose=start_verbose))
    monkeypatch.setattr("src.torrent_clients.rtorrent.xmlrpc.client.Server", lambda *_args, **_kwargs: fake_server)
    monkeypatch.setattr("src.torrent_clients.rtorrent.time.sleep", lambda _seconds: None)

    clients = Clients(
        {
            "TRACKERS": {
                "TRACKER_A": {"link_dir_name": "shared_links"},
                "TRACKER_B": {"link_dir_name": "shared_links"},
            }
        }
    )

    original_add_fast_resume = clients.add_fast_resume
    fast_resume_saw_complete_files: list[bool] = []
    fast_resume_lock = threading.Lock()

    def tracking_add_fast_resume(metainfo, datapath, torrent):
        saw_all = (Path(datapath) / payload.name).is_file() and (Path(datapath) / "subs" / subtitle.name).is_file()
        with fast_resume_lock:
            fast_resume_saw_complete_files.append(saw_all)
        return original_add_fast_resume(metainfo, datapath, torrent)

    monkeypatch.setattr(clients, "add_fast_resume", tracking_add_fast_resume)

    client_cfg = {
        "linking": "hardlink",
        "linked_folder": [str(linked_root)],
        "rtorrent_label": None,
        "rtorrent_url": "https://rtorrent.invalid",
    }
    meta = Meta(filelist=[str(payload), str(subtitle)], path=str(release_dir))

    def inject(tracker: str, infohash: str) -> None:
        clients.rtorrent(
            str(release_dir),
            str(torrent_paths[tracker]),
            SimpleNamespace(infohash=infohash),
            meta,
            str(local_root),
            "/remote",
            client_cfg,
            tracker,
        )

    worker1 = asyncio.create_task(asyncio.to_thread(inject, "TRACKER_A", "a" * 40))
    await asyncio.to_thread(first_dir_created_and_paused.wait, 5)
    assert first_dir_created_and_paused.is_set()

    # Worker 1 created expected_dst but has not finished linking files yet.
    # Start worker 2 targeting the exact same dst; it must block on the per-dst lock.
    worker2 = asyncio.create_task(asyncio.to_thread(inject, "TRACKER_B", "b" * 40))
    await asyncio.sleep(0.05)
    with fast_resume_lock:
        assert fast_resume_saw_complete_files == []

    allow_linking_to_finish.set()
    await asyncio.gather(worker1, worker2)

    assert fast_resume_saw_complete_files == [True, True]
    assert len(linking_calls) == 2
    assert len(rpc_calls) == 2
    assert (expected_dst / payload.name).is_file()
    assert (expected_dst / "subs" / subtitle.name).is_file()
    assert list((linked_root / "shared_links").glob("fr-*.torrent")) == []


def test_rtorrent_cleans_up_partial_staged_fast_resume_when_copy_fails(tmp_path, monkeypatch):
    local_root = tmp_path / "local"
    release_dir = local_root / "Fictional.Release.2026"
    release_dir.mkdir(parents=True)
    payload = release_dir / "movie.mkv"
    payload.write_bytes(b"fictional movie data")

    torrent_path = tmp_path / "[TRACKER_A].torrent"
    bencode.bwrite(
        {
            "announce": "https://a.invalid/announce",
            "info": {
                "files": [{"length": payload.stat().st_size, "path": [payload.name]}],
                "name": release_dir.name,
                "piece length": 16384,
                "pieces": b"0" * 20,
            },
        },
        str(torrent_path),
    )

    partial_targets: list[Path] = []
    rpc_called = False

    def failing_copy(_src, dst):
        dst_path = Path(dst)
        dst_path.write_bytes(b"partial-fast-resume")
        partial_targets.append(dst_path)
        raise OSError("simulated copy failure")

    def start_verbose(*_args):
        nonlocal rpc_called
        rpc_called = True

    monkeypatch.setattr("src.torrent_clients.rtorrent.shutil.copy", failing_copy)
    monkeypatch.setattr(
        "src.torrent_clients.rtorrent.xmlrpc.client.Server",
        lambda *_args, **_kwargs: SimpleNamespace(load=SimpleNamespace(start_verbose=start_verbose)),
    )

    clients = Clients({})
    client_cfg = {"linking": None, "rtorrent_label": None, "rtorrent_url": "https://rtorrent.invalid"}
    meta = Meta(filelist=[str(payload)], path=str(release_dir))

    with pytest.raises(OSError, match="simulated copy failure"):
        clients.rtorrent(
            str(release_dir),
            str(torrent_path),
            SimpleNamespace(infohash="c" * 40),
            meta,
            str(local_root),
            "/remote",
            client_cfg,
            "TRACKER_A",
        )

    assert len(partial_targets) == 1
    assert not partial_targets[0].exists()
    assert list(local_root.glob("fr-*.torrent")) == []
    assert not rpc_called


@pytest.mark.asyncio
async def test_qbittorrent_cache_isolates_tls_verification_settings(monkeypatch):
    qbittorrent_cached_clients.clear()
    qbittorrent_locks.clear()

    created: list[SimpleNamespace] = []

    def make_client(**kwargs):
        instance = SimpleNamespace(
            kwargs=kwargs,
            auth_log_in=lambda: None,
            app_version=lambda: "5.0.0",
        )
        created.append(instance)
        return instance

    monkeypatch.setattr("src.torrent_clients.qbittorrent.qbittorrentapi.Client", make_client)

    clients = Clients({})
    base = {"qbit_url": "https://seedbox.invalid", "qbit_port": 443, "qbit_user": "user", "qbit_pass": "pass"}
    insecure_cfg = {**base, "VERIFY_WEBUI_CERTIFICATE": False}
    strict_cfg = {**base, "VERIFY_WEBUI_CERTIFICATE": True}
    default_strict_cfg = dict(base)
    custom_ca_cfg = {**base, "VERIFY_WEBUI_CERTIFICATE": "/etc/ssl/custom-ca.pem"}

    try:
        # Populate cache with VERIFY_WEBUI_CERTIFICATE=False first, simulating a lower-priority entry winning a race.
        insecure_client = await clients.init_qbittorrent_client(insecure_cfg)
        strict_client, default_strict_client, custom_ca_client = await asyncio.gather(
            clients.init_qbittorrent_client(strict_cfg),
            clients.init_qbittorrent_client(default_strict_cfg),
            clients.init_qbittorrent_client(custom_ca_cfg),
        )

        assert insecure_client is not None
        assert strict_client is not None
        assert default_strict_client is not None
        assert custom_ca_client is not None
        assert strict_client is not insecure_client
        assert strict_client.kwargs["VERIFY_WEBUI_CERTIFICATE"] is True
        assert insecure_client.kwargs["VERIFY_WEBUI_CERTIFICATE"] is False
        assert default_strict_client is strict_client
        assert custom_ca_client is not strict_client
        assert custom_ca_client is not insecure_client
        assert custom_ca_client.kwargs["VERIFY_WEBUI_CERTIFICATE"] == "/etc/ssl/custom-ca.pem"
        assert len(created) == 3

        # Also verify API-key auth isolates VERIFY_WEBUI_CERTIFICATE.
        api_base = {"qbit_url": "https://seedbox.invalid", "qbit_port": 443, "qbit_api_key": "secret-key"}
        api_insecure = await clients.init_qbittorrent_client({**api_base, "VERIFY_WEBUI_CERTIFICATE": False})
        api_strict = await clients.init_qbittorrent_client({**api_base, "VERIFY_WEBUI_CERTIFICATE": True})
        assert api_insecure is not None and api_strict is not None
        assert api_strict is not api_insecure
        assert api_strict.kwargs["VERIFY_WEBUI_CERTIFICATE"] is True
        assert api_insecure.kwargs["VERIFY_WEBUI_CERTIFICATE"] is False
    finally:
        qbittorrent_cached_clients.clear()
        qbittorrent_locks.clear()

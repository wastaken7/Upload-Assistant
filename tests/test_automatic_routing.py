# ruff: noqa: S101
"""Offline routing tests. Exercise real .torrent files against a simulated Qui."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from torf import Torrent

from src.clients import Clients
from src.meta import Meta
from src.torrent_clients.injection import inject, prepare_routing, snapshot
from src.torrent_clients.payload import Payload, verify_add
from src.torrent_clients.qbittorrent import QbitAccess
from src.torrent_clients.qui import Qui, RouteHold
from src.torrent_clients.routing import MEDIA_TYPES, Source, mapped, route

ROOT = "/api/instances/{instanceID}/torrents"


def schema():
    def post(content, properties):
        return {"post": {"requestBody": {"content": {content: {"schema": {"properties": properties}}}}}}

    fields = dict.fromkeys(["torrent", "category", "tags", "savepath", "autoTMM", "paused", "skip_checking", "contentLayout", "useDownloadPath"])
    return {
        "paths": {
            ROOT: {"get": {}, **post("multipart/form-data", fields)},
            ROOT + "/bulk-action": post("application/json", {"action": {"enum": ["resume", "recheck"]}}),
            ROOT + "/{hash}/files": {"get": {}},
            ROOT + "/{hash}/export": {"get": {}},
        }
    }


@pytest.fixture
def job(tmp_path):
    file = tmp_path / "Library" / "Lunar Current.mkv"
    file.parent.mkdir()
    file.write_bytes(b"movie" * 4000)
    torrent = Torrent(path=file, private=True)
    torrent.generate(threads=1)
    meta = Meta(base_dir=str(tmp_path), uuid="release", path=str(file), filelist=[str(file)], category="MOVIE")
    snapshot(meta).parent.mkdir(parents=True)
    torrent.write(snapshot(meta).parent / "[TEST].torrent")
    torrent.write(snapshot(meta).parent / "[TEST_cross].torrent")
    card = {
        "types": {"MOVIE": {"qbit_tag": "new,film", "qbit_cat": "Cinema", "qbit_cross_tag": "cross", "qbit_cross_cat": "Existing"}},
        "defaults": {"local_path": str(file.parent), "remote_path": "/films"},
    }
    settings = {"enabled": True, "url": "https://qui.invalid/media", "api_key": "fictional", "instances": {"qui:7": card}}
    config = {"DEFAULT": {"injecting_client_list": ["other"]}, "TORRENT_ROUTING": settings, "TRACKERS": {"TEST": {}}}
    return Clients(config), meta, torrent


class Server:
    def __init__(self, torrent):
        self.torrent = torrent
        self.instances = [{"id": 7, "name": "Screen", "connected": True, "password": "unused"}]
        self.spec = schema()
        self.rows = {}
        self.posts = []
        self.status = 200
        self.exports = 0
        self.recheck = False

    def row(self):
        return {
            "hash": self.torrent.infohash,
            "state": "stoppedUP",
            "save_path": "/films",
            "content_path": "/films/" + self.torrent.name,
            "progress": 1,
            "tags": "import, archive",
            "category": "Cinema",
        }

    def __call__(self, request):
        assert request.headers["X-API-Key"] == "fictional"
        path = request.url.path.removeprefix("/media/api/")
        if path == "instances":
            return httpx.Response(self.status, json=self.instances)
        if path == "openapi.json":
            return httpx.Response(200, json=self.spec)
        if path == "version":
            return httpx.Response(200, json={"version": "v1.2.3"})
        number = int(path.split("/")[1])
        if request.method == "POST":
            self.posts.append(request)
            if path.endswith("/bulk-action"):
                if json.loads(request.content)["action"] == "recheck":
                    self.rows[number] = [self.row()]
                return httpx.Response(200, json={})
            assert path == f"instances/{number}/torrents"
            self.rows[number] = [{**self.row(), "progress": 0, "state": "stoppedDL"} if self.recheck else self.row()]
            return httpx.Response(201, json={"added": 1})
        if path.endswith("/files"):
            return httpx.Response(200, json=[{"name": self.torrent.name, "size": self.torrent.size, "progress": 1}])
        if path.endswith("/export"):
            self.exports += 1
            return httpx.Response(200, content=self.torrent.dump())
        rows = self.rows.get(number, [])
        return httpx.Response(200, json={"torrents": rows, "total": len(rows)})


@pytest.fixture
def server(job, monkeypatch):
    fake = Server(job[2])
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(fake), **kwargs))
    return fake


@pytest.mark.asyncio
async def test_discovery_refresh_rename_limit_and_old_api(job, server):
    settings = job[0].config["TORRENT_ROUTING"]
    qui = Qui(settings)
    async with qui.http:
        version, found = await qui.discover()
        assert version == "v1.2.3" and found == {"qui:7": {"name": "Screen", "online": True}}
        server.instances[0]["name"] = "Renamed"
        server.instances.append({"id": 9, "name": "Spare", "connected": False})
        _, found = await qui.discover()
        assert found["qui:7"]["name"] == "Renamed" and not found["qui:9"]["online"]
        assert "qui:9" not in settings["instances"]
        server.status = 403
        with pytest.raises(RouteHold, match="Torrents write"):
            await qui.discover()
        server.status = 200
        del server.spec["paths"][ROOT]["post"]
        with pytest.raises(RouteHold, match="upgrade"):
            await qui.discover()


@pytest.mark.parametrize("cross", [True, False])
@pytest.mark.asyncio
async def test_native_add_and_retry(job, server, cross):
    clients, meta, torrent = job
    with patch("src.clients.record_event_async", new=AsyncMock()):
        await clients.add_to_client(meta, "TEST", cross=cross)
        await clients.add_to_client(meta, "TEST", cross=cross)
    assert len(server.posts) == (1 if cross else 2)
    request = server.posts[0]
    assert request.url.path == "/media/api/instances/7/torrents"
    body = request.content
    assert b'name="torrent";' in body and torrent.dump() in body
    for field, value in {
        "category": "Existing" if cross else "Cinema",
        "tags": "cross" if cross else "new,film",
        "savepath": "/films",
        "contentLayout": "Original",
        "autoTMM": "false",
        "paused": "true",
        "skip_checking": "false",
        "useDownloadPath": "false",
    }.items():
        assert f'name="{field}"\r\n\r\n{value}\r\n'.encode() in body
    if not cross:
        assert json.loads(server.posts[1].content) == {"action": "resume", "hashes": [torrent.infohash]}
    assert "fictional" not in snapshot(meta).read_text()
    assert server.exports == 1


@pytest.mark.asyncio
async def test_stopped_recheck_before_resume(job, server):
    server.recheck = True
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()):
        assert await inject(*job[:2], "TEST", False, job[2], None)
    assert [json.loads(r.content)["action"] for r in server.posts[1:]] == ["recheck", "resume"]


@pytest.mark.parametrize(
    "problem", ["offline", "removed", "skip", "missing", "ambiguous", "wrong_owner", "stale", "cross_disabled", "no_seed", "none", "default", "outside", "changed_disk"]
)
@pytest.mark.asyncio
async def test_hold_never_uses_default(job, server, problem):
    clients, meta, _torrent = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    if problem == "offline":
        server.instances[0]["connected"] = False
    elif problem == "removed":
        server.instances = []
    elif problem == "skip":
        clients.config["TRACKERS"]["TEST"]["client_to_skip"] = ["qui:7"]
    elif problem == "missing":
        meta.path = str(Path(meta.path).with_name("Missing.mkv"))
    elif problem == "ambiguous":
        server.instances.append({"id": 8, "name": "Other", "connected": True})
        cards["qui:8"] = cards["qui:7"]
    elif problem == "wrong_owner":
        server.instances.append({"id": 8, "name": "Other", "connected": True})
        cards["qui:8"] = {**cards["qui:7"], "types": {"TV": {}}}
        server.rows[8] = [server.row()]
    elif problem == "stale":
        prepare_routing(clients.config, meta)
        cards["qui:7"]["types"]["MOVIE"]["qbit_cat"] = "Changed"
    elif problem == "cross_disabled":
        cards["qui:7"]["defaults"]["cross_seed"] = False
    elif problem == "no_seed":
        meta.no_seed = True
    elif problem == "none":
        meta.client = "none"
    elif problem == "default":
        meta.category = "GAME"
    elif problem == "outside":
        cards["qui:7"]["defaults"]["local_path"] = str(Path(meta.path).parent / "other")
    elif problem == "changed_disk":
        server.rows[7] = [{**server.row(), "save_path": "/elsewhere"}]
    with patch.object(clients, "qbittorrent", new=AsyncMock()) as legacy, patch("src.clients.logger.info") as log:
        await clients.add_to_client(meta, "TEST", cross=problem == "cross_disabled")
        legacy.assert_not_awaited()
        assert "fictional" not in str(log.call_args_list)
        if problem not in ("no_seed", "none"):
            assert "injection held" in str(log.call_args_list)
    assert not server.posts


def test_priorities_anime_sources_and_all_categories(job):
    clients, meta, _ = job
    cfg = clients.config
    cards = cfg["TORRENT_ROUTING"]["instances"]
    cards["qui:7"]["types"] = {key: {} for key in MEDIA_TYPES if key != "ANIME"}
    cards["qui:8"] = {"types": {"ANIME": {}, "TV": {"priority": 3, "source_tag": "import", "source_category": "Shows", "path": str(Path(meta.path).parent), "tracker": "TEST"}}}
    for category in MEDIA_TYPES:
        name, _ = route(cfg, category, False, meta.path, "TEST", False, [])
        assert name == ("qui:8" if category == "ANIME" else "qui:7")
    assert route(cfg, "MOVIE", True, meta.path, "TEST", False, []) == ("qui:8", "ANIME")
    assert route(cfg, "TV", False, meta.path, "TEST", False, [Source("qui:8", frozenset({"import"}), "Shows")]) == ("qui:8", "TV")
    with pytest.raises(RouteHold, match="ownership"):
        route(cfg, "TV", False, meta.path, "TEST", False, [Source("qui:8", frozenset({"other"}), "Shows")])


def test_season_layout_and_nested_mapping(tmp_path):
    root = tmp_path / "Shows" / "Orbital S01"
    root.mkdir(parents=True)
    for i in range(3):
        (root / f"Ep{i}.mkv").write_bytes(bytes([i]) * 1000)
    torrent = Torrent(path=root)
    torrent.generate(threads=1)
    payload = Payload.inspect(Meta(path=str(root)), torrent)
    client = {"local_path": [str(tmp_path), str(root.parent)], "remote_path": ["/disk", "/tv"]}
    assert payload.placement(client) == ("/tv", "Original")
    assert mapped(root, client) == "/tv/Orbital S01"
    assert payload.placement({"local_path": str(root), "remote_path": "/show"}) == ("/show", "NoSubfolder")
    (root / "Ep1.mkv").write_bytes(b"short")
    with pytest.raises(RouteHold, match="mismatched"):
        Payload.inspect(Meta(path=str(root)), torrent)


@pytest.mark.asyncio
async def test_direct_manual_override_and_hardlinks(job, server, tmp_path):
    clients, meta, torrent = job
    folder = tmp_path / "links"
    folder.mkdir()
    clients.config["TORRENT_CLIENTS"] = {"manual": {"torrent_client": "qbit", "linking": "hardlink", "linked_folder": str(folder), "qbit_cat": "Films"}}
    qbt = MagicMock()
    qbt.torrents_info.side_effect = [[], [{**server.row(), "save_path": str(folder / "TEST")}]]
    qbt.torrents_files.return_value = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=qbt)):
        await inject(clients, meta, "TEST", False, torrent, "manual")
    assert (folder / "TEST" / torrent.name).samefile(meta.path)
    args = qbt.torrents_add.call_args.kwargs
    assert args["category"] == "Films" and args["is_stopped"] and not args["is_skip_checking"] and not args["use_auto_torrent_management"]
    qbt.torrents_resume.assert_called_once()
    assert not server.posts


@pytest.mark.asyncio
async def test_incomplete_never_resumes(job, server):
    target = AsyncMock()
    target.inventory.return_value = [{**server.row(), "state": "checkingDL", "progress": 0.3}]
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()), pytest.raises(RouteHold, match="pending"):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_same_length_different_cross_seed_is_held(job, server):
    clients, meta, torrent = job
    Path(meta.path).write_bytes(b"other" * 4000)
    with pytest.raises(RouteHold, match="pieces"):
        await inject(clients, meta, "TEST", True, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
async def test_retry_finishes_only_our_interrupted_add(job, server):
    clients, meta, torrent = job
    with patch("src.torrent_clients.injection.verify_add", side_effect=RouteHold("pending")), pytest.raises(RouteHold):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert len(server.posts) == 1
    assert await inject(clients, meta, "TEST", False, torrent, None)
    assert not await inject(clients, meta, "TEST", False, torrent, None)
    assert len(server.posts) == 2 and json.loads(server.posts[1].content)["action"] == "resume"


@pytest.mark.asyncio
async def test_on_disk_policy_change_and_disabled_retry(job, server, tmp_path):
    clients, meta, torrent = job
    prepare_routing(clients.config, meta)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "config.py").write_text("config = {'TORRENT_ROUTING': {'enabled': False}}")
    with pytest.raises(RouteHold, match="settings changed"):
        await inject(clients, meta, "TEST", False, torrent, None)
    clients.config["TORRENT_ROUTING"]["enabled"] = False
    clients.config["TORRENT_CLIENTS"] = {"other": {"torrent_client": "qbit"}}
    with patch.object(clients, "qbittorrent", new=AsyncMock()) as legacy:
        await clients.add_to_client(meta, "TEST")
        legacy.assert_not_awaited()
    assert not server.posts


@pytest.mark.asyncio
async def test_sports_flag_prevents_movie_route(job, server):
    clients, meta, torrent = job
    meta.is_sports = True
    with pytest.raises(RouteHold, match="No matching"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
async def test_inventory_pagination_and_partial_results(job):
    qui = Qui(job[0].config["TORRENT_ROUTING"])
    async with qui.http:
        first = httpx.Response(200, json={"torrents": [{"hash": "a"}], "hasMore": True, "total": 2})
        second = httpx.Response(200, json={"torrents": [{"hash": "b"}], "hasMore": False, "total": 2})
        partial = httpx.Response(200, json={"torrents": [], "total": 0, "partialResults": True})
        with patch.object(qui, "request", side_effect=[first, second, partial]) as request:
            assert len(await qui.torrents("root")) == 2
            assert "page=1" in request.call_args.args[0]
            with pytest.raises(RouteHold, match="inventory"):
                await qui.torrents("root")


@pytest.mark.asyncio
async def test_proxy_route_and_manual_multi_client(job, server):
    clients, meta, torrent = job
    meta.client = "named,qui:7"
    clients.config["TORRENT_CLIENTS"] = {
        "named": {"torrent_client": "qbit", "qui_proxy_url": "https://proxy.invalid", "local_path": str(Path(meta.path).parent), "remote_path": "/films"}
    }
    proxy = AsyncMock()
    proxy.get.side_effect = [
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[server.row()]),
        httpx.Response(200, json=[{"name": torrent.name, "size": torrent.size, "progress": 1}]),
    ]
    proxy.post.return_value = httpx.Response(200, request=httpx.Request("POST", "https://proxy.invalid"))
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, "https://proxy.invalid", proxy)):
        await clients.add_to_client(meta, "TEST")
    assert len(server.posts) == 2
    assert proxy.post.call_args_list[0].kwargs["data"]["stopped"] == "true"
    assert proxy.post.call_args_list[1].args[0].endswith("/start")
    proxy.aclose.assert_awaited_once()

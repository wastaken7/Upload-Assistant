# ruff: noqa: S101
"""Offline routing tests. Exercise real .torrent files against a simulated Qui."""

import asyncio
import hashlib
import json
import os
import re
import time
from pathlib import Path, PurePosixPath
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import bencodepy
import httpx
import pytest
import pytest_asyncio
import qbittorrentapi
import requests
from torf import Torrent

from src.clients import Clients
from src.meta import Meta
from src.torrent_clients.injection import inject, prepare_routing, snapshot
from src.torrent_clients.payload import Payload, manual_placement, verify_add
from src.torrent_clients.qbit_protocol import qbit_hashes
from src.torrent_clients.qbittorrent import QbitAccess, qbit_labels
from src.torrent_clients.qui import AmbiguousAdd, Qui, RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import MEDIA_TYPES, Source, mapped, options, route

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
        self.added_on = int(time.time())
        self.instances = [{"id": 7, "name": "Screen", "connected": True, "password": "unused"}]
        self.spec = schema()
        self.rows = {}
        self.tags = {}
        self.deleted_tags = []
        self.posts = []
        self.status = 200
        self.exports = 0
        self.export_data = None
        self.visited = set()
        self.queries = []
        self.recheck = False
        self.variants = {}
        self.file_reads = []
        self.source_files = {}

    def row(self, infohash=None):
        return {
            "hash": infohash or self.torrent.infohash,
            "state": "stoppedUP",
            "added_on": self.added_on,
            "save_path": "/films",
            "auto_tmm": False,
            "content_path": "/films/" + self.torrent.name,
            "progress": 1,
            "tags": self.tags.get(infohash or self.torrent.infohash, "import, archive"),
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
        self.visited.add(number)
        if request.method == "DELETE":
            assert path == f"instances/{number}/tags"
            (tag,) = json.loads(request.content)["tags"]
            assert re.fullmatch(r"ua-pending-[0-9a-f]{32}", tag)
            self.deleted_tags.append(tag)
            for row in self.rows.get(number, []):
                row["tags"] = self.tags[row["hash"]] = ", ".join(t for t in row["tags"].split(", ") if t != tag)
            return httpx.Response(200, json={"message": "Tags deleted successfully"})
        if request.method == "POST":
            self.posts.append(request)
            if path.endswith("/bulk-action"):
                if json.loads(request.content)["action"] == "recheck":
                    self.rows[number] = [self.row()]
                return httpx.Response(200, json={"success": True})
            assert path == f"instances/{number}/torrents"
            assert request.extensions["timeout"]["read"] >= 60
            assert b'name="torrent";' in request.content
            match = re.search(rb'name="tags"\r\n\r\n([^\r]*)', request.content)
            tags = ", ".join(match[1].decode().split(",")) if match else ""
            if self.variants:
                h = next(h for h, raw in self.variants.items() if raw in request.content)
                self.tags[h] = tags
                self.rows.setdefault(number, []).append(self.row(h))
                return httpx.Response(201, json={"added": 1})
            self.tags[self.torrent.infohash] = tags
            assert self.torrent.dump() in request.content
            for option, value in (("paused", "true"), ("autoTMM", "false"), ("useDownloadPath", "false")):
                assert f'name="{option}"\r\n\r\n{value}\r\n'.encode() in request.content
            self.rows[number] = [{**self.row(), "progress": 0, "state": "stoppedDL"} if self.recheck else self.row()]
            return httpx.Response(201, json={"added": 1})
        if path.endswith(("/files", "/export")):
            assert path.split("/")[-2] in [r["hash"] for r in self.rows[number]]
        if path.endswith("/files"):
            assert request.url.params["refresh"] == "true"
            h = path.split("/")[-2]
            self.file_reads.append(h)
            return httpx.Response(200, json=self.source_files.get(h, [{"name": self.torrent.name, "size": self.torrent.size, "progress": 1}]))
        if path.endswith("/export"):
            self.exports += 1
            return httpx.Response(200, content=self.export_data or self.torrent.dump())
        rows = self.rows.get(number, [])
        filters = json.loads(request.url.params.get("filters", "{}"))
        self.queries.append((number, filters))
        hashes = filters.get("hashes")
        if hashes:
            rows = [r for r in rows if r["hash"].lower() in hashes]
        query = request.url.params
        if "expr" in filters:
            if "TotalSize ==" in filters["expr"]:
                rows = [r for r in rows if r.get("total_size", self.torrent.size) == self.torrent.size]
            if "checkingDL" in filters["expr"]:
                assert query["limit"] == "1"
                # Qui 1.37 silently returns no matches for bare TorrentState comparisons.
                clauses = filters["expr"].split(" || ")
                rows = [r for r in rows if f'string(State) == "{r["state"]}"' in clauses]
            rows = sorted(rows, key=lambda row: row["added_on"], reverse=query.get("order") == "desc")
        assert "search" not in query
        limit = int(query["limit"])
        start = int(query["page"]) * limit
        return httpx.Response(200, json={"torrents": rows[start : start + limit], "total": len(rows)})


@pytest.fixture
def server(job, monkeypatch):
    fake = Server(job[2])
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(fake), **kwargs))
    return fake


@pytest.fixture
def named_row(server, monkeypatch):
    """Named client mocks build their inventory before executing the add."""
    from src.torrent_clients import injection

    tag = injection.submission_tag()
    monkeypatch.setattr(injection, "submission_tag", lambda: tag)
    return {**server.row(), "tags": f"import, {tag}"}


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
        "tags": "cross" if cross else f"new,film,{server.deleted_tags[0]}",
        "savepath": "/films",
        "contentLayout": "Original",
        "autoTMM": "false",
        "paused": "true",
        "skip_checking": "false",
        "useDownloadPath": "false",
    }.items():
        assert f'name="{field}"\r\n\r\n{value}\r\n'.encode() in body
    if not cross:
        assert server.rows[7][0]["tags"] == "new, film"
        assert json.loads(server.posts[1].content) == {"action": "resume", "hashes": [torrent.infohash]}
    assert "fictional" not in snapshot(meta).read_text()
    assert server.exports == 0


@pytest.mark.asyncio
async def test_cross_seed_cleared_labels_are_omitted_from_add(job, server):
    clients, meta, torrent = job
    card = clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]
    card["defaults"].update(qbit_cross_tag="cross", qbit_cross_cat="Existing", use_tracker_as_tag=True)
    card["types"]["MOVIE"].update(qbit_cross_cat="", qbit_cross_tag="")
    meta.qbit_cat, meta.qbit_tag = "Movies", "uploaded"
    assert await inject(clients, meta, "TEST", True, torrent, None)
    body = server.posts[0].content
    assert b'name="category"' not in body
    assert b'name="tags"' not in body


def test_blank_legacy_cross_seed_labels_inherit_until_explicitly_cleared():
    base = {"qbit_cat": "series", "qbit_tag": "tv", "qbit_cross_cat": "", "qbit_cross_tag": ""}
    card = {"defaults": {}, "types": {"TV": {}}}
    config = {"TORRENT_CLIENTS": {"named": base}, "TORRENT_ROUTING": {"instances": {"named": card}}}
    assert qbit_labels(base, Meta(), "TEST", True) == ("series", "tv")

    def labels(cross=True):
        return qbit_labels(options(config, "named", "TV"), Meta(), "TEST", cross, routed=True)

    assert labels() == ("series", "tv")
    card["defaults"].update(qbit_cross_cat="", use_tracker_as_tag=True)
    assert labels() == (None, "TEST")
    card["types"]["TV"].update(qbit_cross_tag="", qbit_cross_cat="Shows")
    assert labels() == ("Shows", None)
    assert labels(cross=False) == ("series", "TEST")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("default", "override", "resume"),
    [(None, None, False), (False, None, False), (True, None, True), (True, False, False), (False, True, True)],
)
async def test_start_cross_seeds_inherits_and_overrides(job, server, default, override, resume):
    clients, meta, torrent = job
    card = clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]
    if default is not None:
        card["defaults"]["start_cross_seeds"] = default
    if override is not None:
        meta.anime = True
        card["types"]["ANIME"] = {"start_cross_seeds": override}
    assert await inject(clients, meta, "TEST", True, torrent, None)
    assert json.loads(snapshot(meta).read_text())["intents"] == {}
    assert not await inject(clients, meta, "TEST", True, torrent, None)
    assert checks(server) == [True]
    assert [json.loads(req.content) for req in server.posts[1:]] == ([{"action": "resume", "hashes": [torrent.infohash]}] if resume else [])


@pytest.mark.asyncio
async def test_start_cross_seeds_leaves_unrelated_stopped_hash_alone(job, server):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["start_cross_seeds"] = True
    server.rows[7] = [server.row()]
    assert not await inject(clients, meta, "TEST", True, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["incomplete", "layout", "path", "managed"])
async def test_start_cross_seeds_requires_verified_payload(job, server, problem):
    torrent = job[2]
    target = AsyncMock()
    row = server.row()
    target.files.return_value = [{"name": "wrong.mkv" if problem == "layout" else torrent.name, "size": torrent.size, "progress": 1}]
    if problem == "path":
        row["save_path"] = "/other"
    elif problem == "managed":
        row["auto_tmm"] = True
    if problem == "incomplete":
        target.inventory.side_effect = [[{**row, "state": state, "progress": 0.9}] for state in ("checkingDL", "stoppedDL")]
    else:
        target.inventory.return_value = [row]
    with patch("asyncio.sleep", new=AsyncMock()), pytest.raises(RouteHold):
        await verify_add(target, torrent, "/films", "Original", True, existing=False, start_cross_seeds=True)
    target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_stopped_recheck_before_resume(job, server):
    server.recheck = True
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()):
        assert await inject(*job[:2], "TEST", False, job[2], None)
    assert [json.loads(r.content)["action"] for r in server.posts[1:]] == ["recheck", "resume"]


@pytest.mark.parametrize(
    "problem", ["offline", "removed", "skip", "missing", "ambiguous", "wrong_owner", "stale", "cross_disabled", "no_seed", "none", "default", "outside", "changed_disk", "null"]
)
@pytest.mark.asyncio
async def test_hold_never_uses_default(job, server, problem):
    clients, meta, _torrent = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    if problem == "null":
        clients.config["TORRENT_ROUTING"] = None
        prepare_routing(clients.config, meta)
    elif problem == "offline":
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
            assert "Could not verify the route (" not in str(log.call_args_list)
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
    client = {"local_path": [str(root.parent), str(root)], "remote_path": ["/disk", "/show"]}
    assert payload.placement(client) == ("/show", "NoSubfolder")
    assert set(payload.paths(client)) == {f"/show/Ep{i}.mkv" for i in range(3)}
    (root / "Ep1.mkv").write_bytes(b"short")
    with pytest.raises(RouteHold, match="mismatched"):
        Payload.inspect(Meta(path=str(root)), torrent)


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_preflight_holds_split_storage_before_post(job, server, routing_upload, tmp_path, linked):
    from src.torrent_manifest import TorrentManifest

    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    root = tmp_path / "Pack"
    (root / "Extras").mkdir(parents=True)
    (root / "Movie.mkv").write_bytes(b"main")
    (root / "Extras" / "Trailer.mkv").write_bytes(b"trailer")
    meta.path = str(root)
    torrent = Torrent(path=root)
    torrent.generate(threads=1)
    path = snapshot(meta).parent / "pack.torrent"
    torrent.write(path)
    TorrentManifest(meta.base_dir, meta.uuid).register(path, "base", "test", make_default=True)
    server.rows.clear()
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    del cards["qui:8"]
    defaults = cards["qui:7"]["defaults"]
    dest = root
    if linked:
        folder = tmp_path / "links"
        folder.mkdir()
        defaults.update(linking="hardlink", linked_folder=str(folder))
        dest = folder / "TEST" / root.name
    defaults.update(local_path=[str(tmp_path), str(dest / "Extras")], remote_path=["/films", "/extras"])
    await run("TEST")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert "mapping" in meta.tracker_status["TEST"]["status_message"]
    assert not server.posts and not snapshot(meta).exists()
    if linked:
        assert not dest.exists()


@pytest.mark.asyncio
async def test_direct_manual_override_and_hardlinks(job, server, tmp_path, named_row):
    clients, meta, torrent = job
    folder = tmp_path / "links"
    folder.mkdir()
    clients.config["TORRENT_CLIENTS"] = {"manual": {"torrent_client": "qbit", "linking": "hardlink", "linked_folder": str(folder), "qbit_cat": "Films"}}
    qbt = MagicMock()
    qbt._session.post.return_value = httpx.Response(200, text="Ok.")
    qbt.torrents_info.side_effect = [[]] + [[{**named_row, "save_path": str(folder / "TEST")}]] * 2
    qbt.torrents_files.return_value = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=qbt)):
        await inject(clients, meta, "TEST", False, torrent, "manual")
    assert (folder / "TEST" / torrent.name).samefile(meta.path)
    args = qbt._session.post.call_args_list[0].kwargs["data"]
    assert args["category"] == "Films" and args["stopped"] == "true" and args["skip_checking"] == args["autoTMM"] == "false"
    assert [call.args[1] for call in qbt._url.build.call_args_list] == ["add", "start"]
    assert qbt._session.post.call_args.kwargs["data"] == {"hashes": torrent.infohash}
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
    with patch.object(Qui, "action", side_effect=RouteHold("resume failed")), pytest.raises(RouteHold):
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
async def test_proxy_route_and_manual_multi_client(job, server, named_row):
    clients, meta, torrent = job
    meta.client = "named,qui:7"
    clients.config["TORRENT_CLIENTS"] = {
        "named": {"torrent_client": "qbit", "qui_proxy_url": "https://proxy.invalid", "local_path": str(Path(meta.path).parent), "remote_path": "/films"}
    }
    proxy = AsyncMock()
    proxy.get.side_effect = [
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[named_row]),
        httpx.Response(200, json=[{"name": torrent.name, "size": torrent.size, "progress": 1}]),
        httpx.Response(200, json=[named_row]),
    ]
    proxy.post.side_effect = [httpx.Response(200, text="Ok."), httpx.Response(200), httpx.Response(200)]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, "https://proxy.invalid", proxy)):
        await clients.add_to_client(meta, "TEST")
    assert len(server.posts) == 2
    assert proxy.post.call_args_list[0].kwargs["data"]["stopped"] == "true"
    assert proxy.post.call_args_list[1].args[0].endswith("/start")
    assert proxy.post.call_args_list[2].args[0].endswith("/deleteTags")
    assert proxy.post.call_args_list[2].kwargs["data"] == {"tags": server.deleted_tags[0]}
    proxy.aclose.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["", "missing", "short", "invalid", "range", "name", "size", "moved", "unavailable"])
async def test_proxy_stale_file_progress_requires_complete_piece_proof(job, server, problem):
    clients, _, torrent = job
    row = server.row()
    file = {"name": torrent.name, "size": torrent.size, "progress": 0, "piece_range": [0, torrent.pieces - 1]}
    pieces = [2] * torrent.pieces
    latest = row.copy()
    if problem == "missing":
        pieces[-1] = 0
    elif problem == "short":
        pieces.pop()
    elif problem == "invalid":
        pieces[-1] = "2"
    elif problem == "range":
        file["piece_range"][-1] -= 1
    elif problem == "name":
        file["name"] = "unrelated.mkv"
    elif problem == "size":
        file["size"] += 1
    elif problem == "moved":
        latest["save_path"] = "/other"

    proxy = AsyncMock()
    proxy.get.side_effect = [
        httpx.Response(200, json=[row]),
        httpx.Response(200, json=[file]),
        httpx.Response(503 if problem == "unavailable" else 200, json=pieces),
        httpx.Response(200, json=[latest]),
    ]
    proxy.post.return_value = httpx.Response(200)
    target = Target("proxy", clients, access=QbitAccess({}, "https://proxy.invalid", proxy, fallback_tried=True))
    verify = verify_add(target, torrent, "/films", "Original", False, existing=False)
    if problem:
        with pytest.raises(RouteHold):
            await verify
        proxy.post.assert_not_awaited()
    else:
        assert await verify
        assert proxy.get.await_args_list[2].args[0].endswith("/api/v2/torrents/pieceStates")
        assert proxy.get.await_args_list[2].kwargs["params"] == {"hash": torrent.infohash}
        assert proxy.post.await_count == 1 and proxy.post.await_args.args[0].endswith("/start")


@pytest.mark.asyncio
async def test_proxy_partial_pack_proves_only_complete_source_files(job):
    clients, _, torrent = job
    proxy = AsyncMock()
    files = [
        {"name": torrent.name, "size": torrent.size, "progress": 0, "piece_range": [0, 1]},
        {"name": "skipped.mkv", "size": 19000, "progress": 0, "piece_range": [1, 2]},
    ]
    proxy.get.side_effect = [httpx.Response(200, json=files), httpx.Response(200, json=[2, 2, 0])]
    target = Target("proxy", clients, access=QbitAccess({}, "https://proxy.invalid", proxy, fallback_tried=True))
    reported = await target.source_files("a" * 40)
    assert [f["progress"] for f in reported] == [1, 0]
    proxy.post.assert_not_awaited()


def test_expression_config_and_scoped_policy(job, tmp_path):
    from src.torrent_clients.injection import check_policy, policy_id

    clients, meta, _ = job
    config = clients.config
    (tmp_path / "data").mkdir()
    (tmp_path / "data/config.py").write_text("import os\nconfig = dict(" + repr(config) + ", tmdb_api=os.environ.get('TMDB'))")
    prepare_routing(config, meta)
    check_policy(config, meta, "TEST")
    before = policy_id(config, meta)
    config["TORRENT_ROUTING"]["api_key"] = "rotated"
    config["TORRENT_ROUTING"]["instances"]["music"] = {"types": {"MUSIC": {}}}
    assert before == policy_id(config, meta)
    config["TORRENT_CLIENTS"] = {"music": {"torrent_client": "qbit", "qbit_url": "http://music"}}
    before = policy_id(config, meta)
    config["TORRENT_ROUTING"]["instances"]["music"]["types"]["MUSIC"]["qbit_tag"] = "archive"
    assert before == policy_id(config, meta)
    config["TORRENT_ROUTING"]["url"] = "https://elsewhere.invalid"
    assert before != policy_id(config, meta)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["link", "require", "prefer"])
async def test_named_existing_seed_and_super_seed(job, named_row, tmp_path, mode):
    clients, meta, torrent = job
    folder = tmp_path / "links"
    folder.mkdir()
    clients.config["TRACKERS"]["TEST"]["link_dir_name"] = None
    clients.config["TORRENT_CLIENTS"] = {
        "named": {
            "torrent_client": "qbit",
            "linking": "hardlink",
            "linked_folder": str(folder),
            "super_seed_trackers": ["TEST"],
            "match_existing_content": mode if mode != "link" else "",
        }
    }
    original = str(Path(meta.path).parent) if mode == "link" else "/seedbox"
    dest = str(folder / "TEST") if mode == "link" else original
    row = {**named_row, "save_path": original, "content_path": original + "/" + torrent.name, "size": torrent.size}
    qbt = MagicMock()
    qbt._session.post.return_value = httpx.Response(200, text="Ok.")
    qbt.torrents_info.side_effect = [[{**row, "hash": "a" * 40}]] + [[{**row, "save_path": dest}]] * 2
    qbt.torrents_files.return_value = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=qbt)):
        await inject(clients, meta, "TEST", False, torrent, "named")
    assert qbt._session.post.call_args_list[0].kwargs["data"]["savepath"] == dest.replace("\\", "/")
    assert (folder / "TEST" / torrent.name).exists() == (mode == "link")
    assert [call.args[1] for call in qbt._url.build.call_args_list] == ["add", "start", "setSuperSeeding"]
    assert qbt._session.post.call_args.kwargs["data"] == {"hashes": torrent.infohash, "value": "true"}


@pytest.mark.asyncio
@pytest.mark.parametrize("opt_in", [False, True])
@pytest.mark.parametrize(("state", "endpoint"), [("pausedUP", "resume"), ("stoppedUP", "start")])
async def test_named_cross_seed_requires_routing_opt_in(job, named_row, opt_in, state, endpoint):
    clients, meta, torrent = job
    clients.config["TORRENT_CLIENTS"] = {"named": {"torrent_client": "qbit", "start_cross_seeds": True, "super_seed_trackers": ["TEST"]}}
    card = clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]
    clients.config["TORRENT_ROUTING"]["instances"] = {"named": card}
    if opt_in:
        card["defaults"]["start_cross_seeds"] = True
    named_row["state"] = state
    qbt = MagicMock()
    qbt._session.post.return_value = httpx.Response(200, text="Ok.")
    qbt.torrents_info.side_effect = [[], [], [named_row], [named_row]]
    qbt.torrents_files.return_value = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=qbt)):
        assert await inject(clients, meta, "TEST", True, torrent, None)
    assert qbt._session.post.call_args_list[0].kwargs["data"]["stopped"] == "true"
    assert [call.args[1] for call in qbt._url.build.call_args_list] == (["add", endpoint] if opt_in else ["add"])


def test_cross_rename_excludes_exact_matches_from_cached_candidates(tmp_path):
    for name, size in (("a.bin", 10), ("b.bin", 20), ("c.bin", 20)):
        (tmp_path / name).write_bytes(b"x" * size)
    torrent = Torrent(path=tmp_path)
    files = torrent.metainfo["info"]["files"]
    files[0]["path"] = ["renamed-a.bin"]
    files[2]["path"] = ["renamed-c.bin"]
    meta = Meta(path=str(tmp_path))
    payload = Payload.inspect(meta, torrent, cross=True)
    assert [local.name for local, _, _ in payload.files] == ["a.bin", "b.bin", "c.bin"]
    files[1]["path"] = ["renamed-b.bin"]
    with pytest.raises(RouteHold, match="mismatched"):
        Payload.inspect(meta, torrent, cross=True)


@pytest.mark.parametrize("multi", [True, False])
def test_renamed_cross_files(job, multi):
    _, meta, torrent = job
    root = Path(meta.path).parent
    meta.path = str(root)
    if multi:
        other = root / "other.mkv"
        other.write_bytes(b"two")
        meta.filelist.append(str(other))
        torrent = Torrent(path=root)
        torrent.generate(threads=1)
        torrent.metainfo["info"]["files"][0]["path"] = ["folder", "renamed.mkv"]
    else:
        torrent.name = "renamed.mkv"
    payload = Payload.inspect(meta, torrent, cross=True)
    payload.verify_cross(torrent)
    Path(meta.filelist[0]).write_bytes(b"other" * 4000)
    with pytest.raises(RouteHold, match="pieces"):
        payload.verify_cross(torrent)


@pytest.mark.parametrize("requested", [None, "qui:7"])
@pytest.mark.asyncio
async def test_uncertain_submission_retry(job, server, requested):
    clients, meta, torrent = job

    async def lost(*_args, **_kwargs):
        assert json.loads(snapshot(meta).read_text())["intents"]
        raise httpx.ReadTimeout("uncertain")

    with patch("src.torrent_clients.routed_qbit.Target.add", side_effect=lost), pytest.raises((httpx.ReadTimeout, RouteHold)):
        await inject(clients, meta, "TEST", False, torrent, requested)
    server.rows[7] = [server.row()]
    with pytest.raises(RouteHold, match="attribute"):
        await inject(clients, meta, "TEST", False, torrent, requested)
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, "qui:7"])
@pytest.mark.parametrize("change", ["none", "endpoint", "path", "hash"])
async def test_changing_selection_mode_cannot_bypass_unconfirmed_add(job, server, initial, change):
    clients, meta, torrent = job
    with patch.object(Target, "add", side_effect=httpx.ReadTimeout("lost")), pytest.raises(RouteHold, match="unconfirmed"):
        await inject(clients, meta, "TEST", False, torrent, initial)
    before = json.loads(snapshot(meta).read_bytes())
    settings = clients.config["TORRENT_ROUTING"]
    if change == "endpoint":
        settings["url"] = "https://different.invalid/media"
    elif change == "path":
        settings["instances"]["qui:7"]["defaults"]["remote_path"] = "/new"
    elif change == "hash":
        server.torrent = torrent = variant(torrent, "changed")
    with pytest.raises(RouteHold, match=r"unconfirmed|changed"):
        await inject(clients, meta, "TEST", False, torrent, None if initial else "qui:7")
    after = json.loads(snapshot(meta).read_bytes())
    assert before["intents"] == after["intents"] and before["routes"] == after["routes"]
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, "qui:7"])
async def test_changed_mode_recovers_accepted_add_without_duplicate_post(job, server, initial):
    clients, meta, torrent = job
    with patch.object(Qui, "action", side_effect=RouteHold("resume failed")), pytest.raises(RouteHold, match="resume failed"):
        await inject(clients, meta, "TEST", False, torrent, initial)
    assert await inject(clients, meta, "TEST", False, torrent, None if initial else "qui:7")
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    assert len(server.posts) == 2 and json.loads(server.posts[1].content)["action"] == "resume"


@pytest.mark.asyncio
@pytest.mark.parametrize("other_tracker,cross", [("OTHER", False), ("TEST", True)])
async def test_unconfirmed_hash_cannot_be_reposted_under_another_key(job, server, other_tracker, cross):
    clients, meta, torrent = job
    with patch.object(Target, "add", side_effect=httpx.ReadTimeout("lost")), pytest.raises(RouteHold, match="unconfirmed"):
        await inject(clients, meta, "TEST", False, torrent, None)
    with pytest.raises(RouteHold, match=r"unconfirmed|pending"):
        await inject(clients, meta, other_tracker, cross, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
async def test_transient_states(job, server):
    target = AsyncMock()
    target.inventory.side_effect = [[{**server.row(), "state": state}] for state in ("unknown", "metaDL", "moving", "checkingDL", "stoppedUP", "stoppedUP")]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    target.action.assert_awaited_once()


def test_filtered_anime_and_boundaries(job):
    from src.torrent_clients.payload import clean

    clients, meta, _ = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:8"] = {"types": {"ANIME": {"tracker": "NYAA"}}}
    assert route(clients.config, "MOVIE", True, meta.path, "BLU", False, []) == ("qui:7", "MOVIE")
    cards["qui:7"]["types"]["MOVIE"]["path"] = "/films"
    with pytest.raises(RouteHold, match="No matching"):
        route(clients.config, "MOVIE", False, "/films/../tv/title", "BLU", False, [])
    assert clean("D:\\Movies") == clean("d:/movies")
    assert clean("/Movies") != clean("/movies")
    root = str(Path(meta.path).parent)
    assert mapped(Path(meta.path), {"local_path": [root, root + "/"], "remote_path": ["/films", "/films/"]}).startswith("/films/")


@pytest.mark.asyncio
async def test_ignored_instances_and_none(job, server):
    clients, meta, torrent = job
    server.instances.append({"id": 9, "name": "idle", "connected": True})
    server.rows[9] = [server.row()]
    meta.client = " 'NoNe' "
    with patch("src.clients.inject", new=AsyncMock()) as add:
        await clients.add_to_client(meta, "TEST")
        add.assert_not_awaited()
    meta.client = ""
    assert await inject(clients, meta, "TEST", False, torrent, None)

    assert server.visited == {7}


@pytest.mark.asyncio
async def test_v2_owner_uses_local_pieces(job, server):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["types"]["MOVIE"]["source_tag"] = "import"
    server.rows[7] = [{**server.row(), "hash": "e" * 64}]
    server.export_data = b"d4:infod12:meta versioni2eee"
    Path(meta.path).write_bytes(b"wrong" * 4000)
    with pytest.raises(RouteHold, match="pieces"):
        await inject(clients, meta, "TEST", True, torrent, None)
    assert server.exports == 1 and not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [True, False])
async def test_lost_response_exact_reconciliation(job, server, old):
    clients, meta, torrent = job

    async def lost(*_args, **_kwargs):
        server.rows[7] = [{**server.row(), "added_on": int(time.time()) - int(old) * 300}]
        raise httpx.ReadTimeout("timeout")

    with patch("src.torrent_clients.routed_qbit.Target.add", side_effect=lost):
        with pytest.raises(RouteHold, match="attribute"):
            await inject(clients, meta, "TEST", False, torrent, None)
        assert not server.posts


@pytest.mark.asyncio
async def test_unrelated_complete_untouched_and_metrics(job, server):
    clients, meta, torrent = job
    server.rows[7] = [server.row()]
    with patch("src.clients.record_event_async", new=AsyncMock()) as metric:
        await clients.add_to_client(meta, "TEST")
    assert metric.call_args.kwargs["service"] == "qui:7"
    assert not server.posts
    server.rows[7][0].update(state="stoppedDL", progress=0)
    with pytest.raises(RouteHold, match="already exists"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
async def test_disc_and_conflicting_link(tmp_path):
    root = tmp_path / "Movie"
    stream = root / "BDMV" / "STREAM"
    stream.mkdir(parents=True)
    (stream / "00001.m2ts").write_bytes(b"x" * 20000)
    (root / "BDMV" / "index.bdmv").write_bytes(b"index")
    torrent = Torrent(path=root)
    torrent.generate(threads=1)
    payload = Payload.inspect(Meta(path=str(root)), torrent)
    payload.verify_cross(torrent)
    dest = tmp_path / "links" / "BLU"
    collision = dest / torrent.name / "BDMV" / "index.bdmv"
    collision.parent.mkdir(parents=True)
    collision.write_bytes(b"other")
    with pytest.raises(RouteHold, match="conflicting"):
        await payload.links(dest, True)
    assert not (collision.parent / "STREAM").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("path", "/safe/../bad"),
        ("path", "relative"),
        ("linking", "copy"),
        ("cross_seed", 0),
        ("start_cross_seeds", "false"),
        ("start_cross_seeds", 1),
        ("start_cross_seeds", None),
        ("priority", 1.5),
        ("local_path", ["/no-remote"]),
        ("linked_folder", [None]),
        ("match_existing_content", "maybe"),
        ("content_layout", "unsafe"),
        ("super_seed_trackers", ["TEST"]),
        ("use_tracker_as_tag", "yes"),
        ("unknown", True),
    ],
)
def test_invalid_hand_edited_settings(job, field, value):
    from src.torrent_clients.routing import validate_settings

    settings = job[0].config["TORRENT_ROUTING"]
    settings["instances"]["qui:7"]["types"]["MOVIE"][field] = value
    with pytest.raises(RouteHold):
        validate_settings(settings)


@pytest.mark.asyncio
async def test_concurrent_snapshot_transactions(job):

    from src.torrent_clients.injection import update_snapshot

    _, meta, _ = job
    await asyncio.gather(*(asyncio.to_thread(update_snapshot, meta, "shared", lambda s, i=i: s["routes"].update({str(i): i})) for i in range(6)))
    assert len(json.loads(snapshot(meta).read_text())["routes"]) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize("failure", ["timeout", 500, 503, 408])
async def test_named_add_never_replays_ambiguous_post(job, proxy, failure):
    clients, _, torrent = job
    session = AsyncMock()
    qbt = qbittorrentapi.Client(host="https://direct.invalid/base", api_key="fictional", FORCE_SCHEME_FROM_HOST=True)
    access = QbitAccess({}, "https://proxy.invalid/base", session) if proxy else QbitAccess({}, qbt_client=qbt)
    target = Target("named", clients, access=access)
    session.get.return_value = httpx.Response(200, json=[])
    with patch("requests.Session.send") as send, patch("asyncio.sleep"):
        if failure == "timeout":
            session.post.side_effect = httpx.ReadTimeout("lost")
            send.side_effect = requests.ReadTimeout("lost")
        else:
            session.post.return_value = httpx.Response(failure)
            send.return_value = requests.Response()
            send.return_value.status_code = failure
            send.return_value._content = b"failed"
        with pytest.raises(AmbiguousAdd):
            await target.add(torrent, "/films", "Original", None, None)
    session.get.assert_not_awaited()
    if proxy:
        session.post.assert_awaited_once()
        assert session.post.call_args.kwargs["timeout"] == httpx.Timeout(75, connect=12)
    else:
        send.assert_called_once()
        request = send.call_args.args[0]
        assert request.method == "POST" and request.url == "https://direct.invalid/base/api/v2/torrents/add"
        assert request.headers["Authorization"] == "Bearer fictional"
        assert send.call_args.kwargs["timeout"] == (12, 75)
        assert not send.call_args.kwargs["allow_redirects"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_named_timeout_preserves_intent_until_attributed(job, server, stale):
    clients, meta, torrent = job
    clients.config["TORRENT_CLIENTS"] = {"named": {"torrent_client": "qbit", "qui_proxy_url": "https://proxy.invalid"}}
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["named"] = cards.pop("qui:7")
    session = AsyncMock()
    session.post.side_effect = [httpx.ReadTimeout("lost"), httpx.Response(200, text="Fails.")]
    session.get.return_value = httpx.Response(200, json=[])
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, "https://proxy.invalid", session)), patch("asyncio.sleep"):
        with pytest.raises(RouteHold, match="unconfirmed"):
            await inject(clients, meta, "TEST", False, torrent, None)
        intent = json.loads(snapshot(meta).read_text())["intents"]["TEST/normal"]
        assert not intent.get("accepted")
        session.post.assert_awaited_once()
        row = {**server.row(), "added_on": intent["at"] - (300 if stale else 0)}
        session.get.return_value = httpx.Response(200, json=[row])
        with pytest.raises(RouteHold, match="attribute"):
            await inject(clients, meta, "TEST", False, torrent, None)
        assert json.loads(snapshot(meta).read_text())["intents"]["TEST/normal"] == intent
        session.post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["downloading", "stalledDL", "queuedDL", "forcedDL", "stoppedUP", "pausedUP"])
async def test_unexpected_add_state_holds_immediately(job, server, state):
    target = AsyncMock()
    target.inventory.return_value = [{**server.row(), "state": state, "progress": 1 if state == "pausedUP" else 0.9, "amount_left": 1}]
    with patch("asyncio.sleep") as sleep, pytest.raises(RouteHold):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    target.inventory.assert_awaited_once()
    sleep.assert_not_awaited()
    target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_named_proxy_rejection_and_no_url_in_errors(job):
    clients, _, torrent = job
    proxy = AsyncMock()
    proxy.post.side_effect = [httpx.Response(200, text="Fails."), httpx.Response(403)]
    target = Target("test", clients, access=QbitAccess({}, "https://example.invalid/proxy/secret", proxy))
    with pytest.raises(RouteHold, match="accept"):
        await target.add(torrent, "/media", "Original", None, None)
    with pytest.raises(RouteHold) as error:
        await target.action(torrent.infohash)
    assert "secret" not in str(error.value)
    qbt = MagicMock()
    qbt._session.post.return_value = httpx.Response(200, json={"failed_count": 1})
    direct = Target("test", clients, access=QbitAccess({}, qbt_client=qbt))
    with pytest.raises(RouteHold, match="accept"):
        await direct.add(torrent, "/media", "Original", None, None)


def named_client(clients):
    clients.config["TORRENT_CLIENTS"] = {"named": {"torrent_client": "qbit", "qui_proxy_url": "https://proxy.invalid"}}
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["named"] = cards.pop("qui:7")


def hybrid_id(torrent):
    info = torrent.metainfo["info"]
    info["meta version"] = 2
    info["file tree"] = {torrent.name: {"": {"length": torrent.size, "pieces root": bytes(range(32))}}}
    raw = bencodepy.decode(torrent.dump())[b"info"]
    return hashlib.sha256(bencodepy.encode(raw)).hexdigest()


def layered_hybrid(torrent, path):
    # The fixture has two 16 KiB pieces. The top-level layer is keyed by
    # binary data that cannot be decoded as UTF-8.
    data = Path(path).read_bytes()
    assert torrent.piece_size == 16384 and 16384 < len(data) <= 32768
    leaves = hashlib.sha256(data[:16384]).digest() + hashlib.sha256(data[16384:]).digest()
    root = hashlib.sha256(leaves).digest()
    metainfo = bencodepy.decode(torrent.dump())
    info = metainfo[b"info"]
    info[b"meta version"] = 2
    info[b"file tree"] = {info[b"name"]: {b"": {b"length": len(data), b"pieces root": root}}}
    metainfo[b"piece layers"] = {root: leaves}
    raw = bencodepy.encode(metainfo)
    loaded = Torrent.read_stream(raw)
    assert loaded.metainfo["piece layers"] == {root: leaves}
    return loaded, raw, hashlib.sha256(bencodepy.encode(info)).hexdigest()


def test_hybrid_hashes_match_canonical_id_and_full_infohashes(job):
    torrent = job[2]
    assert qbit_hashes(torrent).id == torrent.infohash
    assert qbit_hashes(torrent).values == {torrent.infohash}
    v2 = hybrid_id(torrent)
    hashes = qbit_hashes(torrent)
    assert hashes.id == v2[:40] != torrent.infohash
    assert hashes.values == {v2[:40], v2, torrent.infohash}
    assert hashes.matches({"hash": v2[:40].upper()})
    assert hashes.matches({"infohash_v1": torrent.infohash})
    assert hashes.matches({"infohash_v2": v2})
    assert not hashes.matches({"infohash_v2": v2[:40] + "0" * 24})


@pytest.mark.asyncio
async def test_hybrid_direct_uses_canonical_id_for_lookup_verification_actions_and_journal(job, named_row):
    clients, meta, torrent = job
    named_client(clients)
    clients.config["TORRENT_ROUTING"]["instances"]["named"]["defaults"]["super_seed_trackers"] = ["TEST"]
    v2 = hybrid_id(torrent)
    canonical = v2[:40]
    row = {**named_row, "hash": canonical}
    direct = MagicMock()
    direct._session.post.return_value = httpx.Response(200, json={"success_count": 1, "hashes": [v2]})
    direct.torrents_info.side_effect = [[], [{**row, "state": "stoppedDL", "progress": 0}], [row], [row]]
    direct.torrents_files.return_value = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=direct)), patch("asyncio.sleep"):
        assert await inject(clients, meta, "TEST", False, torrent, None)
    assert [call.kwargs for call in direct.torrents_info.call_args_list] == [{"torrent_hashes": canonical}] * 4
    direct.torrents_files.assert_called_once_with(torrent_hash=canonical)
    assert [call.args[1] for call in direct._url.build.call_args_list] == ["add", "recheck", "start", "setSuperSeeding"]
    assert [call.kwargs["data"]["hashes"] for call in direct._session.post.call_args_list[1:]] == [canonical] * 3
    assert json.loads(snapshot(meta).read_text())["routes"]["TEST/normal"]["hash"] == canonical


@pytest.mark.asyncio
async def test_native_hybrid_source_export_and_add_use_canonical_ids(job, server):
    clients, meta, torrent = job
    _, server.export_data, source_hash = layered_hybrid(variant(torrent, "source"), meta.path)
    torrent, raw, v2 = layered_hybrid(torrent, meta.path)
    source_id = source_hash[:40]
    canonical = v2[:40]
    server.rows[7] = [{**server.row(), "hash": source_id}]
    server.variants = {canonical: raw}
    assert await inject(clients, meta, "TEST", False, torrent, None)
    assert raw in server.posts[0].content
    assert torrent.metainfo["piece layers"] == bencodepy.decode(raw)[b"piece layers"]
    assert checks(server) == [False]
    assert server.exports == 1
    assert server.file_reads == [source_id, canonical]
    assert [query["hashes"] for _, query in server.queries if "hashes" in query] == [[canonical]] * 3
    assert json.loads(server.posts[-1].content) == {"hashes": [canonical], "action": "resume"}


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [False, True])
async def test_hybrid_properties_and_export_use_qbit_id(job, full):
    clients, meta, torrent = job
    v2 = hybrid_id(torrent)
    meta.infohash = v2 if full else v2[:40]
    qbt = MagicMock()
    qbt.torrents_properties.return_value = {"infohash_v1": torrent.infohash, "infohash_v2": v2}
    qbt.torrents_export.return_value = torrent.dump()
    with patch.object(clients, "init_qbittorrent_client", return_value=qbt), patch.object(clients, "is_valid_torrent", return_value=(False, "")):
        await clients.get_ptp_from_hash_qbit(meta, {})
    qbt.torrents_properties.assert_called_once_with(torrent_hash=v2[:40])
    qbt.torrents_export.assert_called_once_with(torrent_hash=v2[:40])


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
async def test_legacy_hybrid_lookup_verifies_aliases_and_uses_canonical_actions(job, proxy):
    clients, meta, torrent = job
    torrent, raw, v2 = layered_hybrid(torrent, meta.path)
    session, qbt = AsyncMock(), MagicMock()
    config = {"super_seed_trackers": ["TEST"]}
    access = QbitAccess(config, "https://proxy.invalid", session) if proxy else QbitAccess(config, qbt_client=qbt)
    rows = [[{"infohash_v1": torrent.infohash}], [{"infohash_v2": v2}], [{"hash": v2[:40], "state": "stalledUP"}]]
    session.post.side_effect = [httpx.Response(409), httpx.Response(200), httpx.Response(200)]
    session.get.side_effect = [httpx.Response(200, json=batch) for batch in rows]
    qbt.torrents_add.side_effect = qbittorrentapi.Conflict409Error("duplicate")
    qbt.torrents_info.side_effect = rows
    with patch.object(clients, "_open_qbit_access", return_value=access), patch("asyncio.sleep"):
        assert await clients.qbittorrent(str(meta.path), torrent, "/films", "/films", config, "", meta.filelist, meta, "TEST")
    if proxy:
        assert session.post.await_args_list[0].kwargs["files"]["torrents"][1] == raw
        assert [call.kwargs["params"] for call in session.get.await_args_list] == [{"hashes": v2[:40]}] * 3
        assert [call.kwargs["data"]["hashes"] for call in session.post.await_args_list[1:]] == [v2[:40]] * 2
    else:
        assert qbt.torrents_add.call_args.kwargs["torrent_files"] == raw
        assert [call.kwargs for call in qbt.torrents_info.call_args_list] == [{"torrent_hashes": v2[:40]}] * 3
        qbt.torrents_resume.assert_called_once_with(v2[:40], requests_args=ANY)
        qbt.torrents_set_super_seeding.assert_called_once_with(torrent_hashes=v2[:40], requests_args=ANY)


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize("recovery", [False, True])
async def test_legacy_recovery_and_poll_ignore_hashless_and_unrelated_rows(job, proxy, recovery):
    clients, meta, torrent = job
    session, qbt = AsyncMock(), MagicMock()
    access = QbitAccess({}, "https://proxy.invalid", session) if proxy else QbitAccess({}, qbt_client=qbt)
    rows = [None, {}, {"error": "denied"}, {"hash": "e" * 40}]
    session.get.return_value = httpx.Response(200, json=rows)
    qbt.torrents_info.return_value = rows
    method = "_add_torrent_via_proxy" if proxy else "_add_torrent_direct"
    with (
        patch.object(clients, "_open_qbit_access", return_value=access),
        patch.object(clients, method, side_effect=TimeoutError if recovery else None),
        patch.object(clients, "_qbit_action") as action,
        patch("asyncio.sleep"),
    ):
        assert await clients.qbittorrent(str(meta.path), torrent, "/films", "/films", {}, "", meta.filelist, meta, "TEST") is False
    assert (session.get.await_count if proxy else qbt.torrents_info.call_count) == (1 if recovery else 30)
    action.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [httpx.Response(409), httpx.Response(200, text="Fails.")])
@pytest.mark.parametrize("found", [False, True])
async def test_rejected_legacy_add_never_replays_via_webui_fallback(job, response, found):
    clients, meta, torrent = job
    config = {"qui_proxy_url": "https://proxy.invalid", "qbit_url": "http://example.invalid", "qbit_port": 8080, "qbit_user": "test"}
    session = AsyncMock()
    session.post.return_value = response
    rows = [{"hash": torrent.infohash, "state": "stalledUP"}] if found else []
    session.get.side_effect = [httpx.Response(502), httpx.Response(200, json=[])] + [httpx.Response(200, json=rows)] * 3
    with (
        patch.object(clients, "_open_qbit_access", return_value=QbitAccess(config, config["qui_proxy_url"], session)),
        patch.object(clients, "init_qbittorrent_client") as direct,
        patch.object(clients, "_qbit_action") as action,
        patch("asyncio.sleep"),
    ):
        assert await clients.qbittorrent(str(meta.path), torrent, "/films", "/films", config, "", meta.filelist, meta, "TEST") is found
    session.post.assert_awaited_once()
    # On a match, the last two reads confirm the add and report its state.
    assert session.get.await_count == 5
    assert action.await_count == int(found)
    direct.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize(
    ("body", "rejected"),
    [
        ("", False),
        ("{}", False),
        ("[]", False),
        ("unexpected", False),
        ('{"added_torrent_ids":["other"]}', False),
        ('{"success_count":1,"added_torrent_ids":["other"]}', False),
        ('{"success":true,"hashes":[]}', False),
        ('{"successCount":0,"pendingCount":1}', False),
        ('{"error":"rejected"}', True),
        ('{"errors":["rejected"],"success":true}', True),
        ('{"failedCount":1,"successCount":1}', True),
        ('{"success":false}', True),
        ('{"added":0}', True),
        ("Fails.", True),
        ("409", True),
    ],
)
async def test_unacknowledged_add_never_claims_concurrent_stopped_torrent(job, server, proxy, body, rejected):
    clients, meta, torrent = job
    named_client(clients)
    session, qbt = AsyncMock(), MagicMock()
    access = QbitAccess({}, "https://proxy.invalid", session) if proxy else QbitAccess({}, qbt_client=qbt)
    post = session.post if proxy else qbt._session.post
    post.return_value = httpx.Response(409 if body == "409" else 200, text=body)
    # An operator submits exactly the same hash between our inventory and POST.
    with (
        patch.object(clients, "_open_qbit_access", return_value=access),
        patch.object(clients, "_qbit_read", side_effect=[[], [server.row()]]) as read,
        pytest.raises(RouteHold, match="did not accept" if rejected else "Cannot attribute"),
    ):
        await inject(clients, meta, "TEST", False, torrent, None)
    state = json.loads(snapshot(meta).read_text())
    if rejected:
        assert not state["intents"] and not state["routes"]
        read.assert_awaited_once()
    else:
        assert not state["intents"]["TEST/normal"].get("accepted")
        assert read.await_count == 2
    post.assert_called_once()
    assert post.call_args.args[0] == ("https://proxy.invalid/api/v2/torrents/add" if proxy else qbt._url.build.return_value)
    qbt.torrents_resume.assert_not_called()
    qbt.torrents_recheck.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize("ack", ["Ok.", " oK.\n", "successCount", "success_count", "added", "success"])
async def test_named_add_requires_positive_acknowledgement_before_start(job, named_row, proxy, ack):
    clients, meta, torrent = job
    named_client(clients)
    session, qbt = AsyncMock(), MagicMock()
    access = QbitAccess({}, "https://proxy.invalid", session) if proxy else QbitAccess({}, qbt_client=qbt)
    post = session.post if proxy else qbt._session.post
    body = ack if "." in ack else json.dumps({ack: True if ack == "success" else 1, "added_torrent_ids": [torrent.infohash.upper()], "failure_count": 0})
    post.side_effect = [httpx.Response(200, text=body), httpx.Response(200), httpx.Response(200)]
    files = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with patch.object(clients, "_open_qbit_access", return_value=access), patch.object(clients, "_qbit_read", side_effect=[[], [named_row], files, [named_row]]):
        assert await inject(clients, meta, "TEST", False, torrent, None)
    assert not json.loads(snapshot(meta).read_text())["intents"]
    if proxy:
        assert post.await_count == 3 and post.await_args_list[1].args[0].endswith("/start")
        assert post.await_args_list[1].kwargs["data"]["hashes"] == torrent.infohash
        assert post.await_args.args[0].endswith("/deleteTags")
    else:
        assert [call.args[1] for call in qbt._url.build.call_args_list] == ["add", "start"]
        assert post.call_args.kwargs["data"] == {"hashes": torrent.infohash}


@pytest.mark.asyncio
async def test_direct_failed_resume_keeps_intent_for_retry(job, named_row):
    clients, meta, torrent = job
    named_client(clients)
    direct = qbittorrentapi.Client(host="https://direct.invalid/base", api_key="fictional", FORCE_SCHEME_FROM_HOST=True)
    files = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    row = [named_row]

    def response(content):
        result = requests.Response()
        result.status_code = 200
        result._content = content
        return result

    with (
        patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=direct)),
        patch.object(clients, "_qbit_read", side_effect=[[], row, files, row, row, row, files, row]),
        patch.object(direct, "app_web_api_version", return_value="2.11.0"),
        patch.object(requests.adapters.HTTPAdapter, "send", side_effect=[response(b"Ok."), response(b"Fails."), response(b""), response(b"")]) as send,
    ):
        with pytest.raises(RouteHold, match="action failed"):
            await inject(clients, meta, "TEST", False, torrent, None)
        assert json.loads(snapshot(meta).read_text())["intents"]["TEST/normal"]["accepted"] is True
        assert await inject(clients, meta, "TEST", False, torrent, None)
    assert [call.args[0].url.rsplit("/", 1)[-1] for call in send.call_args_list] == ["add", "start", "start", "deleteTags"]
    assert not json.loads(snapshot(meta).read_text())["intents"]


@pytest.mark.asyncio
async def test_optional_super_seed_failure_still_runs_release_hook(job, named_row, routing_upload):
    clients, meta, torrent = job
    run, upload, add, _ = routing_upload
    named_client(clients)
    meta.client = "named"
    clients.config["TORRENT_ROUTING"]["instances"]["named"]["defaults"]["super_seed_trackers"] = ["TEST"]
    add.side_effect = Clients.add_to_client.__get__(clients)
    hook = AsyncMock()
    direct = MagicMock()
    direct._session.post.side_effect = [httpx.Response(200, text="Ok."), httpx.Response(200), ValueError("private endpoint")]
    files = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    with (
        patch.object(clients, "_open_qbit_access", return_value=QbitAccess({}, qbt_client=direct)),
        patch.object(clients, "_qbit_read", side_effect=[[], [], [named_row], files, [named_row]]),
        patch("src.clients.record_event_async", new=AsyncMock()),
        patch("src.clients.webui_events.routing_hold") as hold,
        patch("src.torrent_clients.injection.logger.warning") as warning,
    ):
        await run("TEST", hook=hook)
    upload.assert_awaited_once()
    assert [call.args[1] for call in direct._url.build.call_args_list] == ["add", "start", "setSuperSeeding"]
    assert "super-seeding" in str(warning.call_args) and "private endpoint" not in str(warning.call_args)
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    hold.assert_not_called()
    hook.assert_awaited_once_with(meta)
    assert meta.tracker_status["TEST"]["upload_success"]


async def _hold_upload(job, server, client=None):
    from src.meta_file import write_meta_file

    clients, meta, torrent = job
    folder = snapshot(meta).parent
    meta.uuid = Path(meta.path).name
    folder.rename(snapshot(meta).parent)
    meta.client = client
    meta.tracker_status = {"TEST": {"upload_success": True, "release_pending": True, "torrent_id": "42"}}
    with patch.object(Qui, "action", side_effect=RouteHold("start failed")), pytest.raises(RouteHold, match="start failed"):
        await inject(clients, meta, "TEST", False, torrent, meta.client)
    assert not server.deleted_tags
    await write_meta_file(meta)
    return Meta(base_dir=meta.base_dir, path=meta.path, retry_injection="test", client=meta.client)


@pytest_asyncio.fixture
async def held_upload(job, server, request):
    return await _hold_upload(job, server, getattr(request, "param", None))


@pytest.fixture
def release_alias(job, tmp_path):
    import sys

    disk = Path(job[1].path).parent
    alias = tmp_path / "Alias"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(disk), str(alias))
    else:
        alias.symlink_to(disk, target_is_directory=True)
    return alias


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", ["alias", "relative", "resolved"])
async def test_retry_injection_keeps_saved_queue_path(job, server, tmp_path, monkeypatch, release_alias, saved):
    from src.torrent_clients.recovery import retry_injection

    clients, meta, torrent = job
    monkeypatch.chdir(tmp_path)
    # Text queues retain the given spelling. Standalone uploads resolve it first.
    meta.path = {"alias": str(release_alias), "relative": "./Alias", "resolved": str(release_alias.resolve())}[saved]
    meta.filelist = [str(Path(meta.path) / torrent.name)]
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["local_path"] = str(Path(meta.path).absolute())
    args = await _hold_upload(job, server)
    args.path = str(release_alias)
    tracker = MagicMock(is_usenet=False)
    tracker.return_value.after_client_add = AsyncMock()
    await retry_injection(args, clients, {"TEST": tracker})
    tracker.return_value.after_client_add.assert_awaited_once()
    restored = tracker.return_value.after_client_add.await_args.args[0]
    assert (restored.path, restored.uuid) == (meta.path, meta.uuid)
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    assert len(server.posts) == 2 and json.loads(server.posts[1].content)["action"] == "resume"


@pytest.mark.asyncio
async def test_webui_recovery_uses_alias_record_with_validated_target(job, server, tmp_path, monkeypatch, release_alias):
    import upload
    from src.webui_paths import ROOTS_ENV

    clients, meta, torrent = job
    meta.path = str(release_alias)
    meta.filelist = [str(release_alias / torrent.name)]
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["local_path"] = meta.path
    args = await _hold_upload(job, server)
    monkeypatch.setattr(upload, "client", clients)
    tracker = MagicMock(is_usenet=False)
    tracker.return_value.after_client_add = AsyncMock(return_value=True)
    monkeypatch.setattr(upload, "tracker_class_map", {"TEST": tracker})
    monkeypatch.setenv(ROOTS_ENV, json.dumps([str(tmp_path / "Outside")]))
    assert not await upload._run_client_recovery(args)
    monkeypatch.setenv(ROOTS_ENV, json.dumps([str(tmp_path)]))
    with patch.object(upload, "validate_subprocess_path", return_value=str(tmp_path / "Other")):
        assert not await upload._run_client_recovery(args)
    assert len(server.posts) == 1
    tracker.assert_not_called()
    assert await upload._run_client_recovery(args)
    tracker.return_value.after_client_add.assert_awaited_once()
    assert len(server.posts) == 2 and json.loads(server.posts[1].content)["action"] == "resume"
    assert not json.loads(snapshot(meta).read_bytes())["intents"]


@pytest.mark.asyncio
async def test_webui_recovery_uses_lexical_alias_when_path_already_resolved(job, server, tmp_path, monkeypatch, release_alias):
    import upload
    from src.webui_paths import ROOTS_ENV

    clients, meta, torrent = job
    meta.path = str(release_alias)
    meta.filelist = [str(release_alias / torrent.name)]
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["local_path"] = meta.path
    args = await _hold_upload(job, server)
    # Queue/WebUI processing has already resolved the path to the link
    # target, whose basename differs from the alias record's.
    args.path = str(release_alias.resolve())
    monkeypatch.setattr(upload, "client", clients)
    tracker = MagicMock(is_usenet=False)
    tracker.return_value.after_client_add = AsyncMock(return_value=True)
    monkeypatch.setattr(upload, "tracker_class_map", {"TEST": tracker})
    monkeypatch.setenv(ROOTS_ENV, json.dumps([str(tmp_path)]))
    assert await upload._run_client_recovery(args, lexical_path=str(release_alias))
    tracker.return_value.after_client_add.assert_awaited_once()
    assert len(server.posts) == 2 and json.loads(server.posts[1].content)["action"] == "resume"
    assert not json.loads(snapshot(meta).read_bytes())["intents"]


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["same-name", "missing", "wrong-uuid", "wrong-basename"])
async def test_retry_injection_never_bypasses_stale_queue_metadata(job, server, tmp_path, release_alias, problem):
    from src.torrent_clients.recovery import retry_injection

    clients, meta, _ = job
    disk = release_alias.resolve()
    meta.path = str(disk)
    args = await _hold_upload(job, server)
    args.path = str(release_alias)
    # The resolved path has a valid pending upload, but the selected alias has
    # its own stale record. Recovery must stop before touching either journal.
    other = tmp_path / "Other" / release_alias.name
    if problem != "missing":
        other.mkdir(parents=True)
    folder = tmp_path / "tmp" / release_alias.name
    folder.mkdir()
    record = json.loads((snapshot(meta).parent / "meta.json").read_bytes())
    record["uuid"] = disk.name if problem == "wrong-uuid" else release_alias.name
    record["path"] = str({"wrong-uuid": release_alias, "wrong-basename": disk}.get(problem, other))
    (folder / "meta.json").write_text(json.dumps(record), encoding="utf-8")
    before = snapshot(meta).read_bytes()
    tracker = MagicMock(is_usenet=False)
    with pytest.raises(RouteHold, match="Cannot load" if problem == "missing" else "selected path"):
        await retry_injection(args, clients, {"TEST": tracker})
    assert len(server.posts) == 1 and snapshot(meta).read_bytes() == before
    tracker.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("held_upload", [None, "qui:7"], indirect=True)
async def test_retry_injection_cli_resumes_once_without_tracker_upload(job, server, held_upload, monkeypatch):
    import sys

    import upload
    from src import webui_events
    from src.args import Args
    from src.queuemanage import QueueManager

    clients, meta, torrent = job
    config = clients.config
    config["DEFAULT"]["screens"] = 0
    tracker = MagicMock(is_usenet=False)
    tracker.return_value.after_client_add = AsyncMock()
    selection = ["--client", meta.client] if meta.client else []
    monkeypatch.setattr(sys, "argv", ["upload.py", meta.path, "--retry-injection", "test", *selection])
    monkeypatch.setattr(webui_events, "_listeners", [])
    monkeypatch.setattr(webui_events, "_detail_listeners", [])
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "_initial_config", config)
    monkeypatch.setattr(upload, "_config_loaded_once", False)
    monkeypatch.setattr(upload, "_is_webui_mode", False)
    monkeypatch.setattr(upload, "load_heavy_globals", MagicMock())
    monkeypatch.setattr(upload, "parser", Args(config))
    monkeypatch.setattr(upload, "client", clients)
    monkeypatch.setattr(upload, "tracker_class_map", {"TEST": tracker})
    monkeypatch.setattr(upload, "update_notification", AsyncMock(return_value="test"))
    monkeypatch.setattr("src.prowlarr.configured_prowlarr", lambda _config: None)
    monkeypatch.setattr(QueueManager, "handle_queue", AsyncMock())
    await upload.do_the_thing(meta.base_dir)
    tracker.return_value.upload.assert_not_called()
    QueueManager.handle_queue.assert_not_called()
    hook = tracker.return_value.after_client_add
    hook.assert_awaited_once()
    assert hook.await_args.args[0].tracker_status == meta.tracker_status
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    assert len(server.posts) == 2
    assert json.loads(server.posts[1].content) == {"action": "resume", "hashes": [torrent.infohash]}

    from src.torrent_clients.recovery import retry_injection

    with pytest.raises(RouteHold, match="pending"):
        await retry_injection(held_upload, clients, {"TEST": tracker})
    hook.assert_awaited_once()
    assert len(server.posts) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["wrong-release", "failed", "skip", "debug", "disabled", "changed-torrent", "changed-client", "changed-id", "replacement", "multiple"])
async def test_retry_injection_refuses_unrelated_or_unsafe_add(job, server, held_upload, problem):
    from src.meta_file import write_meta_file
    from src.torrent_clients.recovery import retry_injection

    clients, meta, torrent = job
    tracker = MagicMock(is_usenet=False)
    if problem == "wrong-release":
        meta.path = str(Path(meta.path).parent.parent / meta.uuid)
    elif problem == "failed":
        meta.tracker_status["TEST"]["upload_success"] = False
    elif problem == "changed-id":
        meta.tracker_status["TEST"]["torrent_id"] = "43"
    elif problem == "skip":
        meta.tracker_status["TEST"]["skip_client_injection"] = True
    elif problem == "debug":
        meta.debug = True
    elif problem == "disabled":
        clients.config["TORRENT_ROUTING"]["enabled"] = False
    elif problem == "changed-torrent":
        variant(torrent, "other").write(snapshot(meta).parent / "[TEST].torrent", overwrite=True)
    elif problem == "changed-client":
        held_upload.client = "qui:8"
        server.instances.append({"id": 8, "name": "other", "connected": True})
    elif problem == "replacement":
        server.rows[7][0]["added_on"] += 10
    elif problem == "multiple":
        held_upload.client = "qui:7,qui:8"
    await write_meta_file(meta)
    before = snapshot(meta).read_bytes()
    with pytest.raises(RouteHold):
        await retry_injection(held_upload, clients, {"TEST": tracker})
    tracker.assert_not_called()
    assert len(server.posts) == 1 and snapshot(meta).read_bytes() == before


def test_policy_distinguishes_proxy_targets(job):
    from src.torrent_clients.injection import policy_id

    clients, meta, _ = job
    cfg = clients.config
    cfg["TORRENT_ROUTING"]["instances"] = {"box": {"types": {"MOVIE": {}}}}
    cfg["TORRENT_CLIENTS"] = {"box": {"torrent_client": "qbit", "qui_proxy_url": "https://qui.invalid/proxy/one"}}
    before = policy_id(cfg, meta)
    cfg["TORRENT_CLIENTS"]["box"]["qui_proxy_url"] = "https://qui.invalid/proxy/two"
    assert before != policy_id(cfg, meta)


@pytest.mark.asyncio
@pytest.mark.parametrize("modify", [False, True])
async def test_repeat_uses_proof_only_for_unchanged_payload(job, server, modify):
    clients, meta, first = job
    assert await inject(clients, meta, "TEST", False, first, None)
    second = first.copy()
    second.metainfo["info"]["source"] = "NEXT"
    old = server.row()
    server.torrent = second
    server.rows[7] = [old]
    if modify:
        Path(meta.path).write_bytes(b"other" * 4000)
        with pytest.raises(RouteHold, match="pieces"):
            await inject(clients, meta, "NEXT", True, second, None)
        assert len(server.posts) == 2
    else:
        assert await inject(clients, meta, "NEXT", True, second, None)
        assert b'name="skip_checking"\r\n\r\ntrue\r\n' in server.posts[-1].content


def test_selected_library_junction_and_escape(tmp_path):
    import sys

    media = tmp_path / "library"
    disk = tmp_path / "disk"
    disk.mkdir()
    media.mkdir()
    (disk / "film.mkv").write_bytes(b"x" * 20000)
    torrent = Torrent(path=disk)
    torrent.generate(threads=1)
    torrent.metainfo["info"]["files"][0]["path"] = ["mounted", "film.mkv"]
    link = media / "mounted"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(disk), str(link))
    else:
        link.symlink_to(disk, target_is_directory=True)
    meta = Meta(path=str(media), filelist=[str(link / "film.mkv")])
    payload = Payload.inspect(meta, torrent)
    payload.verify_cross(torrent)
    meta.filelist = []
    with pytest.raises(RouteHold, match="External library"):
        Payload.inspect(meta, torrent)


def test_startup_rejects_bad_section():
    from src.configvalidator import validate_config

    _, errors, _ = validate_config({"TORRENT_ROUTING": "bad"})
    assert any("TORRENT_ROUTING" in msg for msg in errors)


@pytest.mark.asyncio
async def test_stopped_after_check_fails_promptly(job, server):
    target = AsyncMock()
    target.inventory.side_effect = [[{**server.row(), "state": state, "progress": 0.1}] for state in ("stoppedDL", "checkingDL", "stoppedDL")]
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()), pytest.raises(RouteHold, match="failed"):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    assert target.inventory.await_count == 3
    target.action.assert_awaited_once_with(job[2].infohash, "recheck")


@pytest.mark.parametrize(
    "body",
    ["{not-json", "<html>Bad Gateway</html>", {"successCount": 0, "failureCount": 1}, {"failure_count": 1}, {"success_count": 0, "pending_count": 0}, {"failureCount": "bad"}],
)
def test_bad_qbit_add_responses(body):
    from src.torrent_clients.qbittorrent import add_failed

    assert add_failed(body)
    assert not add_failed('{"successCount":1,"failureCount":0}')
    assert not add_failed({"success_count": 0, "pending_count": 1})
    assert not add_failed("Ok.")


@pytest.mark.parametrize("field", ["added", "success_count", "successCount"])
def test_only_integer_zero_is_a_rejection(field):
    from src.torrent_clients.qbit_protocol import AddOutcome, add_outcome

    assert add_outcome({field: 0}, None) is AddOutcome.REJECTED
    for malformed in (False, 0.0, "0", None):
        assert add_outcome({field: malformed}, None) is AddOutcome.UNKNOWN


def test_platform_specific_names(monkeypatch):
    from src.torrent_clients.payload import safe_relative

    for name in ("Re:Zero/Story.", "Movie: Subtitle (2025).mkv"):
        with monkeypatch.context() as m:
            m.setattr("os.name", "posix")
            accepted = safe_relative(name)
        assert accepted
        with monkeypatch.context() as m:
            m.setattr("os.name", "nt")
            accepted = safe_relative(name)
        assert not accepted
    for bad in ("C:/bad", "/absolute", "../escape", "folder/../escape", "folder\\file", "folder//file", "folder/\x00file"):
        assert not safe_relative(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("acknowledged", [True, False])
async def test_retry_with_seedbox_skew(job, server, acknowledged):
    clients, meta, torrent = job
    if acknowledged:
        server.added_on -= 3600
        with patch.object(Qui, "action", side_effect=RouteHold("resume failed")), pytest.raises(RouteHold):
            await inject(clients, meta, "TEST", False, torrent, None)
    else:
        with patch("src.torrent_clients.routed_qbit.Target.add", side_effect=httpx.ReadTimeout("lost")), pytest.raises(RouteHold):
            await inject(clients, meta, "TEST", False, torrent, None)
        server.rows[7] = [{**server.row(), "added_on": int(time.time()) - 2}]
    if acknowledged:
        assert await inject(clients, meta, "TEST", False, torrent, None)
        assert json.loads(server.posts[-1].content)["action"] == "resume"
    else:
        with pytest.raises(RouteHold, match="attribute"):
            await inject(clients, meta, "TEST", False, torrent, None)
        assert not server.posts


def test_unlisted_subtitle_junction(tmp_path):
    import sys

    root = tmp_path / "Release"
    root.mkdir()
    video = root / "Movie.mkv"
    video.write_bytes(b"x" * 20000)
    disk = tmp_path / "LibrarySubs"
    disk.mkdir()
    (disk / "Movie.srt").write_bytes(b"sub")
    link = root / "Subs"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(disk), str(link))
    else:
        link.symlink_to(disk, target_is_directory=True)
    torrent = Torrent(path=root)
    torrent.generate(threads=1)
    assert len(torrent.files) == 2
    meta = Meta(path=str(root), filelist=[str(video)])
    Payload.inspect(meta, torrent).verify_cross(torrent)
    with pytest.raises(RouteHold, match="External"):
        Payload.inspect(meta, torrent, cross=True)
    (disk / "Movie.srt").write_bytes(b"shorter")
    with pytest.raises(RouteHold, match="mismatched"):
        Payload.inspect(meta, torrent)


@pytest.mark.asyncio
async def test_native_superseed_never_resumes(job):
    native = AsyncMock()
    target = Target("qui:7", job[0], native=native)
    with pytest.raises(RouteHold):
        await target.action(job[2].infohash, "setSuperSeeding")
    native.action.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unchanged", "rival", "stopped", "modified"])
async def test_shared_root_rechecks_owner_and_competitor(job, server, change):
    clients, meta, first = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:8"] = {"types": {"TV": {}}, "defaults": cards["qui:7"]["defaults"]}
    server.instances.append({"id": 8, "name": "TV", "connected": True})
    assert await inject(clients, meta, "TEST", False, first, None)
    second = first.copy()
    second.metainfo["info"]["source"] = "NEXT"
    server.torrent = second
    if change == "rival":
        server.rows[8] = [{**server.row(), "hash": "e" * 40}]
        with pytest.raises(RouteHold, match="ownership"):
            await inject(clients, meta, "NEXT", False, second, None)
        assert len(server.posts) == 2
    else:
        if change == "stopped":
            server.rows[7][0].update(state="stoppedDL", progress=0)
        elif change == "modified":
            Path(meta.path).write_bytes(b"other" * 4000)
        assert await inject(clients, meta, "NEXT", False, second, None)
        skip = "true" if change == "unchanged" else "false"
        assert f'name="skip_checking"\r\n\r\n{skip}\r\n'.encode() in server.posts[-2].content
    rivals = [filters for number, filters in server.queries if number == 8]
    assert len(rivals) == 2 and all('"/films/Lunar Current.mkv/" startsWith ContentPath' in query["expr"] for query in rivals)
    destination = [query for number, query in server.queries if number == 7]
    assert sum("expr" in query for query in destination) == 1
    assert all("hashes" in query or "expr" in query for query in destination)


@pytest.mark.asyncio
async def test_filter_rechecks_source_labels(job, server):
    clients, meta, torrent = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:7"]["types"]["MOVIE"]["source_tag"] = "import"
    cards["qui:8"] = {"types": {"TV": {}}, "defaults": cards["qui:7"]["defaults"]}
    server.instances.append({"id": 8, "name": "TV", "connected": True})
    server.rows[7] = [{**server.row(), "hash": "c" * 40}]
    assert await inject(clients, meta, "TEST", False, torrent, None)
    server.rows[7][0]["tags"] = "other"
    with pytest.raises(RouteHold, match="No matching"):
        await inject(clients, meta, "NEXT", False, torrent, None)
    assert len(server.posts) == 2


def variant(torrent, tracker):
    other = torrent.copy()
    other.metainfo["info"]["source"] = tracker
    return other


def larger_pieces(meta, torrent):
    other = Torrent(path=Path(meta.path), piece_size=torrent.piece_size * 2, private=True)
    other.generate(threads=1)
    return other


def checks(server):
    return [b'name="skip_checking"\r\n\r\nfalse\r\n' in r.content for r in server.posts if r.url.path.endswith("/torrents")]


@pytest.mark.asyncio
@pytest.mark.parametrize("seeded", [False, True])
async def test_concurrent_hdd_batch(job, server, seeded):
    from src.torrent_clients import injection

    clients, meta, source = job
    batch = [variant(source, str(n)) for n in range(14)]
    server.variants = {item.infohash: item.dump() for item in batch}
    if seeded:
        server.rows[7] = [{**server.row(), "state": "stalledUP"}]

    # Hold the first check until every tracker has performed its initial lookup.
    ready = asyncio.Event()
    seen = set()
    inspect = injection.inspect_targets

    async def lookup(targets, config, payload, torrent, *args):
        result = await inspect(targets, config, payload, torrent, *args)
        seen.add(torrent.infohash)
        if len(seen) == len(batch):
            ready.set()
        return result

    async def slow_check(*args, **kwargs):
        await asyncio.wait_for(ready.wait(), 10)
        if not kwargs.get("verified"):
            clock.monotonic.return_value += 90
        return await verify_add(*args, **kwargs)

    with patch.object(injection, "inspect_targets", lookup), patch.object(injection, "verify_add", slow_check), patch.object(injection, "time", wraps=time) as clock:
        clock.monotonic.return_value = 1000
        assert all(await asyncio.gather(*(inject(clients, meta, str(n), False, item, None) for n, item in enumerate(batch))))
    assert len(checks(server)) == len(batch)
    assert sum(checks(server)) == (0 if seeded else 1)
    assert server.exports == int(seeded)
    assert len(server.file_reads) == 2 * len(batch) - int(not seeded)
    assert sum("expr" in query for _, query in server.queries) == 1
    assert all(query for _, query in server.queries)
    assert len(server.posts) == 2 * len(batch)
    assert json.loads(snapshot(meta).read_text())["intents"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "pieces", "piece_size", "export", "progress", "auto", "unknown", "path", "layout", "size", "partial", "extra"])
async def test_cold_source_proof(job, server, change):
    clients, meta, torrent = job
    source = variant(torrent, "source")
    if change == "pieces":
        source.metainfo["info"]["pieces"] = b"x" * len(source.metainfo["info"]["pieces"])
    elif change == "piece_size":
        source = larger_pieces(meta, torrent)
    row = {**server.row(), "hash": source.infohash, "save_path": "/films/"}
    if change == "progress":
        row["progress"] = 0.5
    elif change == "auto":
        row["auto_tmm"] = True
    elif change == "unknown":
        del row["auto_tmm"]
    elif change == "path":
        row["save_path"] = "/other"
    files = [{"name": torrent.name, "size": torrent.size, "progress": 1}]
    if change == "layout":
        files[0]["name"] = "elsewhere/" + torrent.name
    elif change == "size":
        files[0]["size"] += 1
    elif change == "partial":
        files[0]["progress"] = 0.5
    elif change == "extra":
        files.append({"name": "extra", "size": 1, "progress": 1})
    server.source_files[source.infohash] = files
    server.export_data = torrent.dump() if change == "export" else source.dump()
    server.rows[7] = [row]
    assert await inject(clients, meta, "TEST", False, torrent, None)
    assert checks(server) == [change != "none"]
    assert all(query for _, query in server.queries)
    if change in ("none", "pieces", "piece_size", "export"):
        assert server.exports == 1


@pytest.mark.asyncio
async def test_queued_hdd_check(job, server):
    target = AsyncMock()
    stopped = [{**server.row(), "state": "stoppedDL", "progress": 0}]
    target.has_active_checks.return_value = True
    target.inventory.side_effect = [stopped] * 18 + [[{**server.row(), "state": "checkingDL", "progress": 0.2}], [server.row()], [server.row()]]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    with patch("src.torrent_clients.payload.asyncio.sleep", new=AsyncMock()) as sleep:
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    assert sum(call.args[0] for call in sleep.await_args_list) >= 120
    assert target.has_active_checks.await_count == 2
    assert [call.args[1] for call in target.action.await_args_list] == ["recheck", "start"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("cross", "start"), [(False, False), (True, False), (True, True)])
async def test_accepted_timeout_recovery(job, server, cross, start):
    clients, meta, torrent = job
    if start:
        clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["start_cross_seeds"] = True
    server.recheck = True
    key = "TEST/cross" if cross else "TEST/normal"

    async def queued(*_args):
        server.rows[7].append({**server.row(), "hash": "a" * 40, "state": "checkingDL", "progress": 0.1})

    # Start on a whole second so the final poll lands exactly on the deadline.
    loop = asyncio.get_running_loop()
    started = int(loop.time())

    async def advance(delay):
        clock.return_value += delay

    with (
        patch.object(loop, "time", return_value=started) as clock,
        patch("asyncio.sleep", side_effect=advance),
        patch.object(Qui, "action", side_effect=queued) as action,
        pytest.raises(RouteHold, match="pending"),
    ):
        await inject(clients, meta, "TEST", cross, torrent, None)
    assert clock.return_value - started == 15 * 60
    action.assert_awaited_once()
    assert json.loads(snapshot(meta).read_text())["intents"][key]["accepted"] is True
    server.rows[7] = [server.row()]
    server.source_files[torrent.infohash] = [{"name": "wrong", "size": torrent.size, "progress": 1}]
    with pytest.raises(RouteHold, match="layout"):
        await inject(clients, meta, "TEST", cross, torrent, None)
    assert len(server.posts) == 1
    server.source_files.clear()
    if start:
        server.rows[7][0]["state"] = "pausedUP"
    if not cross or start:
        with patch.object(Qui, "action", side_effect=RouteHold("resume failed")), pytest.raises(RouteHold, match="resume failed"):
            await inject(clients, meta, "TEST", cross, torrent, None)
        assert json.loads(snapshot(meta).read_text())["intents"][key]["accepted"] is True
    assert await inject(clients, meta, "TEST", cross, torrent, None)
    assert not await inject(clients, meta, "TEST", cross, torrent, None)
    assert checks(server) == [True]
    assert [json.loads(r.content)["action"] for r in server.posts[1:]] == (["resume"] if not cross or start else [])
    assert json.loads(snapshot(meta).read_text())["intents"] == {}


@pytest.mark.asyncio
async def test_failed_verification_does_not_authorize_waiters(job, server):
    from src.torrent_clients import injection

    clients, meta, source = job
    batch = [variant(source, str(n)) for n in range(3)]
    server.variants = {item.infohash: item.dump() for item in batch}

    async def fail_first(target, torrent, *args, **kwargs):
        if len(checks(server)) == 1:
            server.rows[7][0].update(state="error", progress=0)
            raise RouteHold("failed check")
        return await verify_add(target, torrent, *args, **kwargs)

    with patch.object(injection, "verify_add", fail_first):
        results = await asyncio.wait_for(asyncio.gather(*(inject(clients, meta, str(n), False, item, None) for n, item in enumerate(batch)), return_exceptions=True), 10)
    assert results.count(True) == 2
    assert sum(isinstance(result, RouteHold) for result in results) == 1
    assert checks(server) == [True, True, False]
    assert len(json.loads(snapshot(meta).read_text())["intents"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "path", "managed", "file", "disk"])
async def test_revalidate_proof_after_long_check(job, server, change):
    clients, meta, first = job
    second = variant(first, "next")
    server.variants = {item.infohash: item.dump() for item in (first, second)}
    with patch("src.torrent_clients.injection.time", wraps=time) as clock:
        clock.monotonic.return_value = 10
        await inject(clients, meta, "TEST", False, first, None)
        clock.monotonic.return_value += 125
        if change == "path":
            server.rows[7][0]["save_path"] = "/wrong"
        elif change == "managed":
            server.rows[7][0]["auto_tmm"] = True
        elif change == "file":
            server.source_files[first.infohash] = [{"name": first.name, "size": first.size, "progress": 0}]
        elif change == "disk":
            Path(meta.path).write_bytes(b"other" * 4000)
        await inject(clients, meta, "NEXT", False, second, None)
    assert checks(server) == [True, change != "none"]
    assert server.exports == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", [{"state": "error"}, {"state": "missingFiles"}, {"auto_tmm": True}, {"save_path": "/wrong"}])
async def test_queued_check_stops_on_drift_or_error(job, server, problem):
    target = AsyncMock()
    stopped = {**server.row(), "state": "stoppedDL", "progress": 0}
    target.inventory.side_effect = [[stopped], [{**stopped, "state": "checkingUP", **problem}]]
    with patch("asyncio.sleep", new=AsyncMock()), pytest.raises(RouteHold, match="missing data"):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    target.action.assert_awaited_once_with(job[2].infohash, "recheck")


@pytest.mark.asyncio
async def test_skipped_check_waits_for_qui_sync_without_rechecking(job, server):
    target = AsyncMock()
    target.inventory.side_effect = [[{**server.row(), "state": "stoppedDL", "progress": 0}], [server.row()], [server.row()]]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    with patch("asyncio.sleep", new=AsyncMock()):
        await verify_add(target, job[2], "/films", "Original", False, existing=False, verified=True)
    target.action.assert_awaited_once_with(job[2].infohash, "start")


@pytest.mark.asyncio
async def test_distinct_piece_sizes_verify_independently(job, server):
    clients, meta, first = job
    second = larger_pieces(meta, first)
    batch = [variant(item, tag) for item in (first, second) for tag in ("a", "b")]
    server.variants = {item.infohash: item.dump() for item in batch}
    both_checking = asyncio.Barrier(2)

    async def check(*args, **kwargs):
        if not kwargs["verified"]:
            await asyncio.wait_for(both_checking.wait(), 5)
        return await verify_add(*args, **kwargs)

    with patch("src.torrent_clients.injection.verify_add", check):
        assert all(await asyncio.gather(*(inject(clients, meta, str(n), False, item, None) for n, item in enumerate(batch))))
    assert sum(checks(server)) == 2


@pytest.mark.asyncio
async def test_disk_change_during_source_proof_blocks_submission(job, server):
    clients, meta, torrent = job
    source = variant(torrent, "source")
    server.rows[7] = [{**server.row(), "hash": source.infohash}]

    async def export(*_args):
        Path(meta.path).write_bytes(b"other" * 4000)
        return source.dump()

    with patch.object(Qui, "export", export), pytest.raises(RouteHold, match="Payload changed"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
async def test_shared_folder_probe_finds_newer_matching_source(job, server):
    clients, meta, torrent = job
    source = variant(torrent, "source")
    server.export_data = source.dump()
    folder = {**server.row(), "content_path": "/films", "total_size": torrent.size + 1}
    server.rows[7] = [{**folder, "hash": f"{n:040x}", "added_on": n} for n in range(40)]
    server.rows[7].append({**folder, "hash": source.infohash, "added_on": 41, "total_size": torrent.size})
    assert await inject(clients, meta, "TEST", False, torrent, None)
    assert checks(server) == [False]
    assert server.file_reads == [source.infohash, torrent.infohash]
    assert server.exports == 1
    probes = [q["expr"] for _, q in server.queries if "expr" in q]
    assert len(probes) == 1
    assert f"!AutoManaged && Progress == 1 && AmountLeft == 0 && TotalSize == {torrent.size}" in probes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("state", ["stoppedDL", "pausedDL"])
async def test_stuck_incomplete_add_on_idle_instance(job, server, verified, state):
    clients, _, torrent = job
    server.rows[7] = [{**server.row(), "progress": 0, "state": state}]
    qui = Qui(clients.config["TORRENT_ROUTING"])
    target = Target("qui:7", clients, native=qui)
    large = MagicMock(infohash=torrent.infohash, size=37 * 1024**3)
    async with qui.http:
        with patch.object(qui, "action", new=AsyncMock()) as action, patch("asyncio.sleep", new=AsyncMock()) as sleep, pytest.raises(RouteHold):
            await verify_add(target, large, "/films", "Original", False, verified=verified, existing=False)
    assert 30 <= sum(call.args[0] for call in sleep.await_args_list) <= 60
    assert sleep.await_count <= 10
    assert action.await_count == int(not verified)
    assert sum("expr" in q for _, q in server.queries) == int(not verified)
    assert all(q for _, q in server.queries)


@pytest.mark.asyncio
async def test_handover_arrival_rechecks_competing_owner(job, server):
    from src.release_locks import release_routing_lock

    clients, meta, torrent = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:8"] = {"types": {"TV": {}}, "defaults": cards["qui:7"]["defaults"]}
    server.instances.append({"id": 8, "name": "TV", "connected": True})
    lock = release_routing_lock(meta, b"handover")
    await lock.acquire()

    async def queued_owner():
        async with lock:
            server.rows[8] = [{**server.row(), "hash": "a" * 40}]

    queued = asyncio.create_task(queued_owner())
    await asyncio.sleep(0)

    def handover(*_args):
        # A waiter has been woken but hasn't resumed yet. A new arrival must
        # queue behind it even though asyncio reports an unlocked lock.
        lock.release()
        assert not lock.locked()
        return lock

    with patch("src.torrent_clients.injection.release_routing_lock", handover), pytest.raises(RouteHold, match="ownership"):
        await inject(clients, meta, "TEST", False, torrent, None)
    await queued
    assert not server.posts
    assert sum(number == 8 for number, _ in server.queries) == 2


@pytest.mark.asyncio
async def test_wrong_size_probe_result_never_reads_files(job, server):
    clients, meta, torrent = job
    wrong = {**server.row(), "hash": "b" * 40, "total_size": torrent.size + 1}
    server.rows[7] = [wrong]
    with patch.object(Qui, "probe", return_value=[wrong]):
        assert await inject(clients, meta, "TEST", False, torrent, None)
    assert checks(server) == [True]
    assert server.file_reads == [torrent.infohash]
    assert server.exports == 0


@pytest.mark.asyncio
async def test_named_client_queue_probes_are_filtered_and_limited(job):
    qbt = MagicMock()
    qbt.torrents_info.return_value = [{"state": "checkingUP"}]
    direct = Target("named", job[0], access=QbitAccess({}, qbt_client=qbt))
    assert await direct.has_active_checks()
    qbt.torrents_info.assert_called_once_with(status_filter="checking", limit=1)

    proxy = AsyncMock()
    proxy.get.return_value = httpx.Response(200, json=[])
    proxied = Target("named", job[0], access=QbitAccess({}, "https://proxy.invalid", proxy))
    assert not await proxied.has_active_checks()
    proxy.get.assert_awaited_once_with("https://proxy.invalid/api/v2/torrents/info", params={"filter": "checking", "limit": "1"})


@pytest.mark.asyncio
async def test_concurrent_automatic_routes_reserve_release_before_submission(job, server):
    clients, meta, source = job
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    server.instances.append({"id": 8, "name": "Other", "connected": True})
    cards["qui:7"]["types"] = {"MOVIE": {"tracker": "A"}}
    cards["qui:8"] = {**cards["qui:7"], "types": {"MOVIE": {"tracker": "B"}}}
    started, release = asyncio.Event(), asyncio.Event()
    original = Target.add

    async def delayed(target, *args, **kwargs):
        if target.name == "qui:7":
            started.set()
            await release.wait()
        return await original(target, *args, **kwargs)

    other = variant(source, "B")
    server.variants = {v.infohash: v.dump() for v in (source, other)}
    with patch.object(Target, "add", delayed):
        first = asyncio.create_task(inject(clients, meta, "A", False, source, None))
        try:
            await asyncio.wait_for(started.wait(), 3)
            with pytest.raises(RouteHold, match="reserved"):
                await inject(clients, meta, "B", False, other, None)
        finally:
            release.set()
            await first
    assert set(server.rows) == {7}


@pytest.mark.asyncio
async def test_operator_add_not_resumed_after_lost_cross_response(job, server):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["start_cross_seeds"] = True
    with patch.object(Target, "add", side_effect=AmbiguousAdd("lost")), pytest.raises(RouteHold):
        await inject(clients, meta, "TEST", True, torrent, None)
    server.rows[7] = [server.row()]
    with pytest.raises(RouteHold, match="attribute"):
        await inject(clients, meta, "TEST", True, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize(("existing", "cross", "state"), [(False, False, "stoppedUP"), (True, False, "stoppedUP"), (False, True, "stoppedUP"), (False, False, "stalledUP")])
@pytest.mark.parametrize("change", [{"auto_tmm": True}, {"progress": 0.5}, {"save_path": "/moved"}])
async def test_placement_rechecked_after_manifest(job, server, existing, cross, state, change):
    target = AsyncMock()
    row = {**server.row(), "state": state}
    target.inventory.side_effect = [[row], [{**row, **change}]]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    with pytest.raises(RouteHold):
        await verify_add(target, job[2], "/films", "Original", cross, existing=existing)
    target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_queue_read_is_not_idle(job):
    proxy = AsyncMock()
    proxy.get.return_value = httpx.Response(503)
    target = Target("named", job[0], access=QbitAccess({}, "https://proxy.invalid", proxy))
    with pytest.raises(RouteHold):
        await target.has_active_checks()


@pytest.mark.asyncio
async def test_file_link_plan_rolls_back_only_new_links(tmp_path):
    from src.torrent_clients.qbittorrent import link_files

    source = tmp_path / "source"
    source.write_bytes(b"payload")
    kept, first, second = (tmp_path / name for name in ("kept", "first", "second"))
    kept.hardlink_to(source)
    create = os.link

    def fail_second(src, dst, **kwargs):
        if Path(dst) == second:
            raise OSError("full")
        create(src, dst, **kwargs)

    with patch("os.link", fail_second):
        assert not await link_files([(source, x) for x in (kept, first, second)], tmp_path, True)
    assert kept.samefile(source) and not first.exists()
    assert not await link_files([(tmp_path / "missing", second)], tmp_path, True)
    assert not second.exists()


def test_none_tokens_disable_injection_and_posix_mapping_is_literal():
    assert Meta(client="none,NONE").client_disabled()
    assert not Meta(client="none,Movies").client_disabled()
    assert mapped(PurePosixPath(r"/library/Season\One"), {"local_path": "/library", "remote_path": "/data"}) == r"/data/Season\One"


@pytest.mark.asyncio
async def test_removed_acknowledged_add_requires_explicit_retry(job, server):
    clients, meta, torrent = job
    with patch("src.torrent_clients.injection.verify_add", side_effect=RouteHold("interrupted")), pytest.raises(RouteHold):
        await inject(clients, meta, "TEST", False, torrent, None)
    server.rows[7].clear()
    with pytest.raises(RouteHold, match="unconfirmed"):
        await inject(clients, meta, "TEST", False, torrent, "qui:7")
    state = json.loads(snapshot(meta).read_text())
    state["intents"]["TEST/normal"]["at"] -= 150
    snapshot(meta).write_text(json.dumps(state))
    with pytest.raises(RouteHold, match="explicitly"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert len(server.posts) == 1
    assert await inject(clients, meta, "TEST", False, torrent, "qui:7")
    saved = json.loads(snapshot(meta).read_text())
    assert not saved["intents"] and list(saved["routes"]) == ["TEST/normal"]
    assert len(server.posts) == 3


@pytest.mark.asyncio
async def test_client_request_time_counts_toward_missing_deadline(job):
    target = AsyncMock()
    clock = MagicMock()
    clock.time.return_value = asyncio.get_running_loop().time()

    async def slow_inventory(_hashes):
        clock.time.return_value += 20
        return []

    target.inventory.side_effect = slow_inventory
    with patch("src.torrent_clients.payload.asyncio.get_running_loop", return_value=clock), patch("asyncio.sleep"), pytest.raises(RouteHold, match="pending"):
        await verify_add(target, job[2], "/films", "Original", False, existing=False)
    assert target.inventory.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["missing", "files", "placement", "identity", "recheck", "queue", "start"])
async def test_verification_cancels_hung_requests_without_repeating_actions(job, server, stage):
    target = AsyncMock()
    row = server.row()
    if stage in {"recheck", "queue"}:
        row.update(state="stoppedDL", progress=0)
    sleep = asyncio.sleep

    async def stall(*_args, **_kwargs):
        # Advance the event loop past the deadline and let its timer fire.
        clock.return_value += {"missing": 61, "queue": 901}.get(stage, 121)
        await sleep(0)
        await sleep(0)
        pytest.fail("client request outlived its verification window")

    async def inventory(_hashes):
        if stage == "missing" or (stage == "placement" and target.inventory.await_count == 2):
            await stall()
        return [row]

    target.inventory.side_effect = inventory
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    if stage == "files":
        target.files.side_effect = stall
    if stage == "queue":
        target.has_active_checks.side_effect = stall
    else:
        target.action.side_effect = stall
    loop = asyncio.get_running_loop()
    with patch.object(loop, "time", return_value=loop.time()) as clock, patch("asyncio.sleep"), pytest.raises(RouteHold, match="pending"):
        await verify_add(target, job[2], "/films", "Original", False, existing=False, check_add=stall if stage == "identity" else None)
    if stage == "queue":
        target.has_active_checks.assert_awaited_once()
    if stage in {"start", "recheck", "queue"}:
        target.action.assert_awaited_once_with(job[2].infohash, "start" if stage == "start" else "recheck")
    else:
        target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_checking_gets_a_full_window_after_a_long_queue_wait(job, server):
    target = AsyncMock()

    async def inventory(_hashes):
        if target.inventory.await_count == 1:
            return [{**server.row(), "state": "stoppedDL", "progress": 0}]
        if target.inventory.await_count == 2:
            clock.return_value += 899
            return [{**server.row(), "state": "checkingDL", "progress": 0.1}]
        if target.inventory.await_count == 3:
            clock.return_value += 119
        return [server.row()]

    target.inventory.side_effect = inventory
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    loop = asyncio.get_running_loop()
    with patch.object(loop, "time", return_value=loop.time()) as clock, patch("asyncio.sleep"):
        assert await verify_add(target, job[2], "/films", "Original", False, existing=False)
    assert [call.args[1] for call in target.action.await_args_list] == ["recheck", "start"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RouteHold("queue unavailable"), TimeoutError()])
async def test_transient_queue_failure_keeps_waiting_for_the_same_check(job, server, error):
    target = AsyncMock()
    stopped = [{**server.row(), "state": "stoppedDL", "progress": 0}]
    target.inventory.side_effect = [stopped] * 18 + [[server.row()], [server.row()]]
    target.has_active_checks.side_effect = [error, True]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    with patch("asyncio.sleep"):
        assert await verify_add(target, job[2], "/films", "Original", False, existing=False)
    assert target.has_active_checks.await_count == 2
    assert [call.args[1] for call in target.action.await_args_list] == ["recheck", "start"]


@pytest.mark.asyncio
async def test_native_override_leaves_named_search_intact(job):
    clients, meta, _ = job
    meta.client = "qui:7"
    clients.config["DEFAULT"]["searching_client_list"] = ["library"]
    clients.config["TORRENT_CLIENTS"] = {"library": {"torrent_client": "qbit"}}
    with patch.object(clients, "_search_single_client_for_torrent", return_value=[]) as search:
        await clients.find_existing_torrents(meta)
    assert search.await_args.args[1] == "library"
    assert meta.requested_clients() == ["qui:7"]
    meta.client = "library,qui:7"
    assert meta.requested_clients(search=True) == ["library"]


@pytest.mark.asyncio
async def test_hardlink_policy_rejects_existing_symlink(job, tmp_path):
    from src.torrent_clients.qbittorrent import link_files

    src = Path(job[1].path)
    dst = tmp_path / "existing"
    try:
        dst.symlink_to(src)
    except OSError:
        pytest.skip("Symlink privilege unavailable")
    assert not await link_files([(src, dst)], tmp_path, True)
    assert dst.is_symlink() and dst.samefile(src)
    assert await link_files([(src, dst)], tmp_path, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["action", "serialization"])
async def test_legacy_proxy_add_cleanup_and_action_fallback(job, failure):
    clients, meta, torrent = job
    proxy = AsyncMock()
    proxy.get.return_value = httpx.Response(200, json=[{"hash": torrent.infohash}])
    direct = MagicMock()
    config = {"qui_proxy_url": "https://proxy.invalid", "qbit_url": "http://example.invalid", "qbit_port": 8080, "qbit_user": "test", "qbit_pass": "fixture"}
    with (
        patch.object(clients, "_open_qbit_access", return_value=QbitAccess(config, config["qui_proxy_url"], proxy)),
        patch.object(clients, "init_qbittorrent_client", return_value=direct),
        patch.object(clients, "_add_torrent_via_proxy"),
        patch.object(clients, "_report_added_torrent_state"),
        patch.object(Torrent, "dump", side_effect=ValueError if failure == "serialization" else None, return_value=b"data"),
        patch("asyncio.sleep"),
    ):
        proxy.post.return_value = httpx.Response(503)
        await clients.qbittorrent(str(meta.path), torrent, "/films", "/films", config, "", meta.filelist, meta, "TEST")
    proxy.aclose.assert_awaited_once()
    assert direct.torrents_resume.call_count == int(failure == "action")


@pytest.mark.asyncio
@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("before_first_read", [False, True])
async def test_never_start_an_untagged_replacement_even_with_identical_timestamp(job, server, cross, before_first_read):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["start_cross_seeds"] = True
    original = Target.inventory

    async def inventory(target, *args, **kwargs):
        if server.posts and (before_first_read or server.file_reads):
            server.rows[7][0]["tags"] = "new,film,cross"
        return await original(target, *args, **kwargs)

    with patch.object(Target, "inventory", inventory), pytest.raises(RouteHold, match="submission tag"):
        await inject(clients, meta, "TEST", cross, torrent, None)
    assert len(server.posts) == 1 and not server.deleted_tags
    intent = next(iter(json.loads(snapshot(meta).read_bytes())["intents"].values()))
    assert intent["accepted"] and ("added_on" in intent) != before_first_read


@pytest.mark.asyncio
async def test_tag_cleanup_never_deletes_configured_labels_or_blocks_a_verified_seed(job, server):
    clients, meta, torrent = job
    target = Target("qui:7", clients, native=AsyncMock())
    for invalid in ("movies", "ua-pending-incomplete", "ua-pending-" + "0" * 32 + ",movies"):
        with pytest.raises(RouteHold, match="Unexpected"):
            await target.clear_submission_tag(invalid)
    target.native.delete_tag.assert_not_awaited()
    with patch.object(Qui, "delete_tag", side_effect=RouteHold("cleanup failed")):
        assert await inject(clients, meta, "TEST", False, torrent, None)
    assert json.loads(server.posts[-1].content)["action"] == "resume"
    assert not json.loads(snapshot(meta).read_bytes())["intents"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cross", [False, True])
async def test_retry_does_not_start_replacement_after_failed_resume(job, server, cross):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["start_cross_seeds"] = True
    with patch.object(Qui, "action", side_effect=RouteHold("resume failed")), pytest.raises(RouteHold, match="resume failed"):
        await inject(clients, meta, "TEST", cross, torrent, None)
    before = json.loads(snapshot(meta).read_text())["intents"]
    server.rows[7][0]["added_on"] += 1
    with pytest.raises(RouteHold, match="addition"):
        await inject(clients, meta, "TEST", cross, torrent, None)
    assert len(server.posts) == 1
    assert json.loads(snapshot(meta).read_text())["intents"] == before


@pytest.mark.asyncio
async def test_retry_does_not_adopt_unobserved_acknowledged_hash(job, server):
    clients, meta, torrent = job
    with patch("src.torrent_clients.injection.verify_add", side_effect=RouteHold("interrupted")), pytest.raises(RouteHold):
        await inject(clients, meta, "TEST", False, torrent, None)
    with pytest.raises(RouteHold, match="addition"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert len(server.posts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [None, 0, True, "123", 123])
async def test_client_identity_rechecked_after_manifest(job, server, replacement):
    clients, meta, torrent = job
    original = Target.files

    async def replace_during_read(target, infohash, *, expected_pieces):
        assert expected_pieces == torrent.pieces
        files = await original(target, infohash, expected_pieces=expected_pieces)
        server.rows[7][0]["added_on"] = replacement
        return files

    with patch.object(Target, "files", replace_during_read), pytest.raises(RouteHold, match="addition"):
        await inject(clients, meta, "TEST", False, torrent, None)
    assert len(server.posts) == 1
    assert json.loads(snapshot(meta).read_text())["intents"]["TEST/normal"]["added_on"] == server.added_on


@pytest.fixture
def routing_upload(job, server, monkeypatch):
    from src import trackerhandle
    from src.torrent_manifest import TorrentManifest

    clients, meta, _ = job
    meta.anime = True
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:8"] = {"types": {"TV": {}, "ANIME": {}}, "defaults": cards["qui:7"]["defaults"].copy()}
    server.instances.append({"id": 8, "name": "TV", "connected": True})
    server.rows[7] = [{**server.row(), "hash": "e" * 40}]
    TorrentManifest(meta.base_dir, meta.uuid).register(snapshot(meta).parent / "[TEST].torrent", "base", "test", make_default=True)
    clients.config["DEFAULT"]["smart_image_host_selection"] = False
    upload = AsyncMock(return_value=True)
    add = AsyncMock()
    results = MagicMock()
    monkeypatch.setattr(clients, "add_to_client", add)
    monkeypatch.setattr(trackerhandle.TrackerSetup, "trackers_enabled", lambda _self, meta: meta.trackers)
    monkeypatch.setattr(trackerhandle, "check_tracker_image_hosts", AsyncMock())
    monkeypatch.setattr(trackerhandle, "record_event_async", AsyncMock())
    monkeypatch.setattr(trackerhandle.webui_events, "tracker_result", results)

    async def run(*trackers, hook=None, http=False, bandwidth_control=False):
        meta.trackers = list(trackers)
        meta.tracker_status = {name: {"upload": True} for name in trackers}
        factories = {name: lambda n=name, **_kwargs: MagicMock(tracker=n, upload=upload, is_usenet=False, after_client_add=hook) for name in trackers}
        await trackerhandle.process_trackers(
            meta, clients.config, clients, [] if http else trackers, factories, trackers if http else [], [], bandwidth_control=bandwidth_control
        )

    return run, upload, add, results


@pytest.mark.asyncio
@pytest.mark.parametrize("web", [False, True])
async def test_explicit_native_webui_selection_requires_saved_card(job, server, routing_upload, monkeypatch, web):
    from src.webui_paths import ROOTS_ENV

    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    meta.client = "qui:7"
    card = clients.config["TORRENT_ROUTING"]["instances"].pop(meta.client)
    if web:
        monkeypatch.setenv(ROOTS_ENV, json.dumps([meta.base_dir]))
        with patch.object(Qui, "discover") as discover:
            await run("TEST")
        discover.assert_not_awaited()
        assert not server.visited
        upload.assert_not_awaited()
        add.assert_not_awaited()
        assert "routing card" in meta.tracker_status["TEST"]["status_message"]
        clients.config["TORRENT_ROUTING"]["instances"][meta.client] = card
    else:
        monkeypatch.delenv(ROOTS_ENV, raising=False)
    await run("TEST")
    upload.assert_awaited_once()
    add.assert_awaited_once()


@pytest.mark.asyncio
async def test_webui_recovery_holds_removed_native_card_before_discovery(job, server, monkeypatch):
    from src.torrent_clients.recovery import retry_injection
    from src.webui_paths import ROOTS_ENV

    clients, meta, _ = job
    args = await _hold_upload(job, server, "qui:7")
    before = snapshot(meta).read_bytes()
    del clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]
    monkeypatch.setenv(ROOTS_ENV, json.dumps([meta.base_dir]))
    with patch.object(Qui, "discover") as discover, pytest.raises(RouteHold, match="routing card"):
        await retry_injection(args, clients, {"TEST": MagicMock(is_usenet=False)})
    discover.assert_not_awaited()
    assert snapshot(meta).read_bytes() == before
    assert len(server.posts) == 1


@pytest.mark.asyncio
async def test_explicit_retry_checks_live_destination_before_post(job, server, routing_upload):
    _, meta, _ = job
    run, upload, add, _ = routing_upload
    await run("TEST")  # conflict also primes Qui discovery
    assert "qui:7" in meta.tracker_status["TEST"]["retry_clients"]
    meta.client = "qui:7"
    server.instances[0]["connected"] = False
    await run("TEST")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert "offline" in meta.tracker_status["TEST"]["status_message"]
    server.instances[0]["connected"] = True
    server.instances[1]["connected"] = False
    await run("TEST")
    upload.assert_awaited_once()
    add.assert_awaited_once()
    assert len(server.queries) == 3 and server.queries[-1][0] == 7 and "hashes" in server.queries[-1][1]
    assert not snapshot(meta).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 503])
async def test_preflight_checks_connected_qui_torrent_access_before_post(job, server, routing_upload, status):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    del clients.config["TORRENT_ROUTING"]["instances"]["qui:8"]
    server.rows.clear()
    handle = Server.__call__

    def deny(self, request):
        if request.url.path.endswith("/torrents") and request.method == "GET":
            return httpx.Response(status)
        return handle(self, request)

    with patch.object(Server, "__call__", deny):
        await run("TEST")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert "held before posting" in meta.tracker_status["TEST"]["status_message"]
    assert not server.posts and not snapshot(meta).exists()


@pytest.mark.asyncio
async def test_automatic_preflight_probes_single_offline_proxy_before_reserving(job, routing_upload):
    from src.torrent_manifest import TorrentManifest

    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    del clients.config["TORRENT_ROUTING"]["instances"]["qui:8"]
    named_client(clients)
    session = AsyncMock()
    session.get.side_effect = httpx.ConnectError("offline")
    access = QbitAccess({}, "https://proxy.invalid", session)
    with patch.object(clients, "_open_qbit_access", return_value=access):
        await run("TEST", "OTHER")
    prepared = TorrentManifest(meta.base_dir, meta.uuid).selected_path("TEST")
    session.get.assert_awaited_once_with("https://proxy.invalid/api/v2/torrents/info", params={"hashes": Torrent.read(prepared).infohash})
    session.post.assert_not_awaited()
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not snapshot(meta).exists()
    assert all("held before posting" in s["status_message"] for s in meta.tracker_status.values())


@pytest.mark.asyncio
async def test_explicit_retry_rechecks_qui_if_destination_goes_offline_after_preflight(job, server, routing_upload):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    meta.client = "qui:7"

    def accept_upload(_meta):
        # Preflight just cached a healthy instance. Simulate a disconnect
        # while the tracker accepts the upload, before client injection.
        server.instances[0]["connected"] = False
        return True

    upload.side_effect = accept_upload
    add.side_effect = Clients.add_to_client.__get__(clients)
    with patch("src.clients.record_event_async", new=AsyncMock()), patch("src.clients.webui_events.routing_hold") as hold:
        await run("TEST")
    upload.assert_awaited_once()
    add.assert_awaited_once()
    assert meta.tracker_status["TEST"]["upload_success"] is True
    assert not server.posts
    assert not json.loads(snapshot(meta).read_bytes()).get("intents")
    hold.assert_called_once()
    assert "offline" in hold.call_args.args[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("linking", ["hardlink", "symlink"])
async def test_preflight_checks_link_conflicts_without_writing(job, server, routing_upload, linking):
    clients, meta, torrent = job
    run, upload, add, _ = routing_upload
    server.rows.clear()
    root = Path(meta.path).parent / "links"
    clients.config["TORRENT_ROUTING"]["instances"]["qui:8"]["defaults"].update(linking=linking, linked_folder=str(root))
    dst = root / "TEST" / torrent.name
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"unrelated")
    await run("TEST", "OTHER")
    upload.assert_awaited_once()
    add.assert_awaited_once_with(meta, "OTHER")
    assert "conflicting links" in meta.tracker_status["TEST"]["status_message"]
    assert dst.read_bytes() == b"unrelated" and not (root / "OTHER").exists()
    dst.unlink()
    dst.hardlink_to(meta.path)
    await run("TEST")
    assert upload.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["mapping", "endpoint"])
async def test_competing_storage_change_invalidates_prepared_route(job, routing_upload, change):
    from copy import deepcopy

    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    meta.anime = False
    config = clients.config
    cards = config["TORRENT_ROUTING"]["instances"]
    cards.pop("qui:8")
    cards["TV"] = {"types": {"TV": {"local_path": "/other", "remote_path": "/tv"}}}
    config["TORRENT_CLIENTS"] = {"TV": {"torrent_client": "qbit", "qbit_url": "http://old"}}
    prepare_routing(config, meta)
    updated = deepcopy(config)
    if change == "mapping":
        updated["TORRENT_ROUTING"]["instances"]["TV"]["types"]["TV"].update(local_path=str(Path(meta.path).parent), remote_path="/films")
    else:
        updated["TORRENT_CLIENTS"]["TV"]["qbit_url"] = "http://new"
    path = Path(meta.base_dir) / "data/config.py"
    path.parent.mkdir()
    path.write_text(f"config = {updated!r}")
    await run("TEST")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert "changed during this job" in meta.tracker_status["TEST"]["status_message"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("routing_upload")
async def test_concurrent_preflights_reserve_before_post(job, server):
    from src.torrent_clients import injection

    clients, meta, _ = job
    server.rows.clear()
    clients.config["TORRENT_ROUTING"]["instances"]["qui:8"]["types"]["ANIME"]["tracker"] = "A"
    prepare_routing(clients.config, meta)
    manifest = injection.TorrentManifest(meta.base_dir, meta.uuid)
    for name in ("A", "B"):
        manifest.select(name, "base")
    ready = asyncio.Barrier(2)
    plan = injection.plan_placement

    async def together(*args, **kwargs):
        result = await plan(*args, **kwargs)
        await asyncio.wait_for(ready.wait(), 3)
        return result

    with patch.object(injection, "plan_placement", together):
        results = await asyncio.gather(*(injection.preflight_uploads(clients, meta, [name]) for name in ("A", "B")))
    assert results.count({}) == 1
    loser, reason = next(iter(next(result for result in results if result).items()))
    assert "reserved" in reason
    state = json.loads(snapshot(meta).read_bytes())
    assert not state["routes"] and not state.get("intents")
    with pytest.raises(RouteHold, match="reserved"):
        await inject(clients, meta, loser, False, job[2], None)
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("http", [True, False])
async def test_tracker_acceptance_is_recoverable_during_verification(job, server, routing_upload, http):
    from src.torrent_clients.recovery import retry_injection

    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    folder = snapshot(meta).parent
    meta.uuid = Path(meta.path).name
    folder.rename(snapshot(meta).parent)
    server.rows.clear()
    meta.client = "qui:7"
    add.side_effect = Clients.add_to_client.__get__(clients)

    def accept(_meta):
        meta.tracker_status["TEST"].update(torrent_id="42", release_pending=True)
        return True

    upload.side_effect = accept
    with patch.object(Qui, "action", side_effect=asyncio.CancelledError), patch("src.clients.record_event_async", new=AsyncMock()):
        await run("TEST", http=http, hook=AsyncMock())
    assert json.loads(snapshot(meta).read_bytes())["intents"]["TEST/normal/qui:7"]["accepted"]
    tracker = MagicMock(is_usenet=False)
    tracker.return_value.after_client_add = AsyncMock(return_value=True)
    args = Meta(base_dir=meta.base_dir, path=meta.path, retry_injection="TEST", client=meta.client)
    await retry_injection(args, clients, {"TEST": tracker})
    tracker.return_value.after_client_add.assert_awaited_once()
    assert tracker.return_value.after_client_add.await_args.args[0].tracker_status["TEST"]["torrent_id"] == "42"
    assert len(server.posts) == 2 and not json.loads(snapshot(meta).read_bytes())["intents"]
    upload.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["queued", "interrupted", "unpublished"])
async def test_recovery_retains_outstanding_tracker_release(job, server, held_upload, problem):
    from src.torrent_clients.recovery import retry_injection

    clients, meta, _ = job
    tracker = MagicMock(is_usenet=False)
    hook = tracker.return_value.after_client_add = AsyncMock(return_value=True)
    if problem == "queued":
        server.rows[7][0]["state"] = "queuedUP"
    elif problem == "interrupted":
        hook.side_effect = asyncio.CancelledError
    else:
        hook.return_value = False
    with pytest.raises(asyncio.CancelledError if problem == "interrupted" else RouteHold):
        await retry_injection(held_upload, clients, {"TEST": tracker})
    assert json.loads(snapshot(meta).read_bytes())["intents"]["TEST/normal"]["accepted"]
    assert hook.await_count == int(problem != "queued")
    assert not server.deleted_tags
    posts = len(server.posts)
    if problem != "queued":
        # The previous start succeeded, but the operator has since stopped it.
        server.rows[7][0]["state"] = "stoppedUP"
        with pytest.raises(RouteHold, match="not running"):
            await retry_injection(held_upload, clients, {"TEST": tracker})
        assert len(server.posts) == posts
    hook.side_effect = None
    hook.return_value = True
    server.rows[7][0]["state"] = "stalledUP"
    await retry_injection(held_upload, clients, {"TEST": tracker})
    assert len(server.posts) == posts
    assert hook.await_count == 1 + int(problem != "queued")
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    assert len(server.deleted_tags) == 1


@pytest.mark.asyncio
async def test_existing_seed_release_only_recovery(job, server):
    from src.meta_file import write_meta_file
    from src.torrent_clients.recovery import retry_injection

    clients, meta, torrent = job
    folder = snapshot(meta).parent
    meta.uuid = Path(meta.path).name
    folder.rename(snapshot(meta).parent)
    meta.tracker_status = {"TEST": {"upload_success": True, "release_pending": True, "torrent_id": "42"}, "OTHER": {"upload_success": True}}
    await write_meta_file(meta)
    path = snapshot(meta).parent / "meta.json"
    saved = json.loads(path.read_bytes())
    saved["extra"] = "keep"
    path.write_text(json.dumps(saved))
    row = {**server.row(), "state": "uploading"}
    server.rows[7] = [row]
    with pytest.raises(RouteHold, match="not confirmed"):
        await inject(clients, meta, "TEST", False, torrent, None, after_client_add=AsyncMock(return_value=False))
    intent = json.loads(snapshot(meta).read_bytes())["intents"]["TEST/normal"]
    assert intent["release_only"] and not intent.get("accepted") and intent["tracker_id"] == "42"

    async def publish(verified):
        verified.tracker_status["TEST"].update(release_pending=False, status_message="Published")
        return True

    args = Meta(base_dir=meta.base_dir, path=meta.path, retry_injection="TEST")
    tracker = MagicMock(is_usenet=False)
    hook = tracker.return_value.after_client_add = AsyncMock(side_effect=publish)
    for rows in ([], [{**row, "added_on": row["added_on"] + 1}], [{**row, "state": "stoppedUP"}]):
        server.rows[7] = rows
        with pytest.raises(RouteHold):
            await retry_injection(args, clients, {"TEST": tracker})
    hook.assert_not_awaited()
    server.rows[7] = [row]
    await retry_injection(args, clients, {"TEST": tracker})
    hook.assert_awaited_once()
    saved["tracker_status"]["TEST"].update(release_pending=False, status_message="Published")
    assert json.loads(path.read_bytes()) == saved
    assert not json.loads(snapshot(meta).read_bytes())["intents"]
    assert not server.posts and not server.deleted_tags


@pytest.mark.asyncio
async def test_failed_acknowledgment_write_holds_client_work_after_upload(job, server, routing_upload):
    _, meta, _ = job
    server.rows.clear()
    run, upload, add, _ = routing_upload
    with patch("src.trackerhandle.write_meta_file", side_effect=OSError("disk full")), patch("src.trackerhandle.webui_events.routing_hold") as hold:
        await run("TEST")
    upload.assert_awaited_once()
    add.assert_not_awaited()
    assert meta.tracker_status["TEST"]["upload_success"]
    assert "saving" in hold.call_args.args[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_legacy_pending_release_still_checks_tracker_after_client_failure(job, routing_upload, automatic):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    clients.config["TORRENT_ROUTING"]["enabled"] = automatic
    if automatic:
        meta.client = "Transmission"
        clients.config["TORRENT_CLIENTS"] = {meta.client: {"torrent_client": "transmission"}}
    hook = AsyncMock()

    def accept(_meta):
        meta.tracker_status["TEST"].update(torrent_id="42", release_pending=True)
        return True

    upload.side_effect = accept
    add.return_value = False
    await run("TEST", hook=hook)
    add.assert_awaited_once()
    hook.assert_awaited_once_with(meta)


@pytest.mark.parametrize("mode", ["mixed", "verified", "save_failure", "both"])
@pytest.mark.asyncio
async def test_pending_release_saved_after_verified_or_legacy_add(job, server, routing_upload, mode, monkeypatch):
    from src.meta_file import write_meta_file

    async def fail_release_save(verified, *, recovered_tracker=None):
        if recovered_tracker:
            raise OSError("disk full")
        await write_meta_file(verified)

    if mode == "save_failure":
        monkeypatch.setattr("src.trackerhandle.write_meta_file", fail_release_save)
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    meta.client = "qui:7,legacy" if mode in ("mixed", "both") else "qui:7"
    clients.config.setdefault("TORRENT_CLIENTS", {})["legacy"] = {"torrent_client": "transmission"}
    server.rows.clear()
    add.side_effect = Clients.add_to_client.__get__(clients)

    def accept(_meta):
        meta.tracker_status["TEST"].update(torrent_id="42", release_pending=True)
        return True

    async def publish(verified):
        verified.tracker_status["TEST"]["release_pending"] = False
        return True

    upload.side_effect = accept
    hook = AsyncMock(side_effect=publish)
    with patch.object(clients, "transmission", return_value=True), patch("src.clients.record_event_async", new=AsyncMock()):
        if mode == "mixed":
            with patch("src.clients.inject", side_effect=RouteHold("offline")):
                await run("TEST", hook=hook)
        else:
            await run("TEST", hook=hook)
    hook.assert_awaited_once_with(meta)
    assert json.loads((snapshot(meta).parent / "meta.json").read_bytes())["tracker_status"]["TEST"]["release_pending"] is (mode == "save_failure")
    if mode == "save_failure":
        assert json.loads(snapshot(meta).read_bytes())["intents"]["TEST/normal/qui:7"]["awaiting_release"]


@pytest.mark.parametrize("http", [True, False])
@pytest.mark.asyncio
async def test_after_client_add_requires_successful_injection(job, server, routing_upload, http):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    server.rows.clear()
    hook = AsyncMock()
    add.side_effect = Clients.add_to_client.__get__(clients)
    with patch("src.clients.inject", side_effect=[RouteHold("offline"), True]), patch("src.clients.record_event_async", new=AsyncMock()):
        await run("TEST", hook=hook, http=http)
        hook.assert_not_awaited()
        assert meta.tracker_status["TEST"]["upload_success"] is True
        await run("TEST", hook=hook, http=http)
    hook.assert_awaited_once_with(meta)
    assert upload.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [None, "qui:7"])
@pytest.mark.parametrize("missing", [False, True])
async def test_unreadable_tracker_torrent_holds_injection_and_continues_uploads(job, server, routing_upload, selection, missing):
    clients, meta, torrent = job
    run, upload, add, results = routing_upload
    server.rows.clear()
    meta.client = selection
    hook = AsyncMock()
    add.side_effect = Clients.add_to_client.__get__(clients)

    def accepted(_meta):
        # The prepared manifest passed preflight, but the first site did not return a usable torrent.
        folder = snapshot(meta).parent
        if upload.await_count == 1:
            returned = folder / "[TEST].torrent"
            if missing:
                returned.unlink()
            else:
                returned.write_bytes(b"<html>Unexpected tracker response</html>")
        else:
            torrent.write(folder / "[OTHER].torrent")
        return True

    upload.side_effect = accepted
    with patch("src.trackerhandle.Wait"), patch("src.clients.record_event_async", new=AsyncMock()), patch("src.clients.webui_events.routing_hold") as hold:
        await run("TEST", "OTHER", hook=hook, bandwidth_control=True)
    assert [result.args for result in results.call_args_list] == [("TEST", "success"), ("OTHER", "success")]
    assert all(status["upload_success"] is True for status in meta.tracker_status.values())
    hold.assert_called_once()
    tracker, client, reason = hold.call_args.args
    assert (tracker, client) == ("TEST", selection or "automatic")
    assert "torrent" in reason and meta.base_dir not in reason
    hook.assert_awaited_once_with(meta)
    assert len(server.posts) == 2  # Only OTHER adds and resumes.
    assert list(json.loads(snapshot(meta).read_text())["routes"]) == ["OTHER/normal" + (f"/{selection}" if selection else "")]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["connect", "add", None])
async def test_transmission_hook_and_stats_require_successful_add(job, routing_upload, failure):
    clients, meta, _ = job
    run, _, add, _ = routing_upload
    meta.client = "Transmission"
    clients.config["TORRENT_CLIENTS"] = {
        meta.client: {
            "torrent_client": "transmission",
            "transmission_protocol": "http",
            "transmission_host": "transmission.invalid",
            "transmission_port": 9091,
            "transmission_username": "",
            "transmission_password": "",
        }
    }
    hook = AsyncMock()
    add.side_effect = Clients.add_to_client.__get__(clients)
    with patch("src.torrent_clients.transmission.transmission_rpc.Client") as connect, patch("src.clients.record_event_async", new=AsyncMock()) as record:
        if failure == "connect":
            connect.side_effect = ConnectionError("offline")
        elif failure == "add":
            connect.return_value.add_torrent.side_effect = RuntimeError("rejected")
        await run("TEST", hook=hook)
    assert meta.tracker_status["TEST"]["upload_success"] is True
    assert connect.return_value.add_torrent.call_count == int(failure != "connect")
    assert hook.await_count == int(failure is None)
    assert record.await_count == 1
    assert record.await_args.kwargs["outcome"] == ("error" if failure else "success")


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["uploading", "stalledUP", "forcedUP", "queuedUP", "pausedUP", "stoppedUP"])
async def test_after_client_add_for_existing_verified_seed(job, server, routing_upload, state):
    clients, meta, _ = job
    run, _, add, _ = routing_upload
    meta.client = "qui:7"
    hook = AsyncMock()
    add.side_effect = Clients.add_to_client.__get__(clients)

    async def external_add(*_args):
        server.rows[7] = [{**server.row(), "state": state}]

    with patch.object(clients, "inject_delay", external_add), patch("src.clients.record_event_async", new=AsyncMock()):
        await run("TEST", hook=hook)
    assert meta.tracker_status["TEST"]["upload_success"] is True
    assert hook.await_count == int(state in {"uploading", "stalledUP", "forcedUP"})
    assert server.file_reads == [job[2].infohash]
    assert not server.posts and not json.loads(snapshot(meta).read_bytes()).get("intents")


@pytest.mark.asyncio
@pytest.mark.parametrize(("before", "after", "ready"), [("stalledUP", "stoppedUP", False), ("pausedUP", "uploading", True)])
async def test_existing_seed_hook_uses_state_after_manifest(job, server, before, after, ready):
    target = AsyncMock()
    target.inventory.side_effect = [[{**server.row(), "state": state}] for state in (before, after)]
    target.files.return_value = [{"name": job[2].name, "size": job[2].size, "progress": 1}]
    assert await verify_add(target, job[2], "/films", "Original", False, existing=True) is ready
    target.action.assert_not_awaited()


@pytest.mark.asyncio
async def test_running_cross_seed_from_another_client_is_not_counted_as_an_add(job, server):
    clients, meta, _ = job
    server.rows[7] = [{**server.row(), "state": "stalledUP"}]
    with patch("src.clients.record_event_async", new=AsyncMock()) as record:
        assert not await clients.add_to_client(meta, "TEST", cross=True)
    assert all(call.args[0] != "post_upload" for call in record.await_args_list)
    assert not server.posts


def test_retry_without_routing_cards_offers_only_eligible_named_qbit(job):
    from src.torrent_clients.routing import retry_clients

    config = job[0].config
    del config["TORRENT_ROUTING"]
    config["TORRENT_CLIENTS"] = {name: {"torrent_client": "qbit"} for name in ("Movies", "Excluded", "qui:7", "none")}
    config["TORRENT_CLIENTS"]["Watch"] = {"torrent_client": "watch"}
    config["TRACKERS"]["TEST"]["client_to_skip"] = "Excluded"
    assert retry_clients(config, "TEST") == ["Movies"]


@pytest.mark.asyncio
async def test_preflight_holds_before_tracker_post_and_allows_explicit_retry(job, server, routing_upload):
    clients, meta, torrent = job
    run, upload, add, results = routing_upload
    trackers = ["TEST", *(f"TRK{n}" for n in range(13))]
    await run(*trackers)
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not server.posts and not snapshot(meta).exists()
    assert server.file_reads == ["e" * 40]
    assert len(server.queries) == 2
    assert all(("expr" if number == 7 else "hashes") in query for number, query in server.queries)
    assert results.call_count == len(trackers)
    for name in trackers:
        status = meta.tracker_status[name]
        assert status["upload_success"] is False
        assert all(s in status["status_message"] for s in ("qui:7", "qui:8", "ANIME"))
        assert "/films" not in status["status_message"]
        results.assert_any_call(
            name, "failed", link=None, torrent_id=None, duration=None, message=status["status_message"], retry_clients=["qui:7", "qui:8"], retry_automatic=True
        )
    meta.client = "qui:7"
    add.side_effect = Clients.add_to_client.__get__(clients)
    with patch("src.clients.record_event_async", new=AsyncMock()):
        await run("TEST")
    upload.assert_awaited_once()
    add.assert_awaited_once_with(meta, "TEST")
    assert len(server.posts) == 2
    assert server.posts[0].url.path == "/media/api/instances/7/torrents"
    assert json.loads(server.posts[1].content) == {"action": "resume", "hashes": [torrent.infohash]}
    assert not json.loads(snapshot(meta).read_text())["intents"]


@pytest.mark.asyncio
async def test_preflight_filters_each_tracker_and_rechecks_at_injection(job, server, routing_upload):
    clients, meta, torrent = job
    run, upload, add, _ = routing_upload
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    cards["qui:8"]["types"]["ANIME"]["tracker"] = "ANIMETRACKER"
    await run("ANIMETRACKER", "MOVIES")
    assert meta.tracker_status["ANIMETRACKER"]["upload_success"] is False
    assert meta.tracker_status["MOVIES"]["upload_success"] is True
    upload.assert_awaited_once()
    add.assert_awaited_once_with(meta, "MOVIES")
    server.rows[8] = [{**server.row(), "hash": "f" * 40}]
    with pytest.raises(RouteHold, match=r"qui:8.*qui:7.*MOVIE"):
        await inject(clients, meta, "MOVIES", False, torrent, None)
    assert not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("problem", "reason"),
    [
        ("ambiguous", "Ambiguous"),
        ("missing", "No matching"),
        ("mapping", "storage paths"),
        ("moved", "reserved"),
        ("offline", "offline"),
        ("split", "different clients"),
    ],
)
async def test_preflight_deterministic_holds_do_not_post(job, server, routing_upload, problem, reason):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    server.rows.clear()
    if problem == "ambiguous":
        cards["qui:7"]["types"]["ANIME"] = {}
    elif problem == "missing":
        meta.category = "BOOK"
        meta.anime = False
    elif problem == "mapping":
        cards["qui:8"]["defaults"]["local_path"] = "/other"
    elif problem == "moved":
        snapshot(meta).write_text(json.dumps({"routes": {"OLD/normal": {"client": "qui:7"}}}))
    elif problem == "offline":
        server.instances[1]["connected"] = False
    else:
        cards["qui:8"]["types"]["ANIME"]["tracker"] = "ONE"
    await run("ONE", "TWO")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not server.posts
    for status in meta.tracker_status.values():
        assert reason in status["status_message"]
        assert status["upload_success"] is False


@pytest.mark.asyncio
async def test_preflight_owner_read_failure_shared_and_redacted(job, routing_upload):
    run, upload, _, _ = routing_upload
    with patch.object(Target, "inventory", side_effect=httpx.ReadError("https://secret.invalid/private")) as inventory:
        await run("ONE", "TWO")
    assert inventory.await_count == 2  # One owner read and one destination probe for both trackers.
    upload.assert_not_awaited()
    for status in job[1].tracker_status.values():
        assert "secret" not in status["status_message"] and "held before posting" in status["status_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bypass", ["disabled", "disabled_named", "none", "no_seed", "debug", "legacy_client"])
async def test_preflight_bypasses_nonautomatic_jobs(job, server, routing_upload, bypass):
    clients, meta, _ = job
    run, upload, _, _ = routing_upload
    if bypass in {"disabled", "disabled_named"}:
        clients.config["TORRENT_ROUTING"]["enabled"] = False
        if bypass == "disabled_named":
            meta.client = "Movies"
            clients.config["TORRENT_CLIENTS"] = {"Movies": {"torrent_client": "qbit"}}
    elif bypass in {"none", "legacy_client"}:
        meta.client = "none" if bypass == "none" else "watch"
        clients.config["TORRENT_CLIENTS"] = {"watch": {"torrent_client": "watch"}}
    else:
        setattr(meta, bypass, True)
    await run("TEST")
    upload.assert_awaited_once()
    assert not server.queries and not server.posts


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_settings", [False, True])
@pytest.mark.parametrize("selection", ["qui:7", "watch,qui:7"])
async def test_disabled_native_selection_holds_before_post_without_snapshot(job, server, routing_upload, remove_settings, selection):
    clients, meta, _ = job
    run, upload, add, results = routing_upload
    meta.client = selection
    clients.config["TORRENT_CLIENTS"] = {"watch": {"torrent_client": "watch"}, "Movies": {"torrent_client": "qbit"}}
    if remove_settings:
        del clients.config["TORRENT_ROUTING"]
    else:
        clients.config["TORRENT_ROUTING"]["enabled"] = False
    await run("TEST", "OTHER")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not server.queries and not server.posts and not snapshot(meta).exists()
    assert results.call_count == 2
    for status in meta.tracker_status.values():
        assert status["upload_success"] is False
        assert "disabled" in status["status_message"]
        assert status["retry_clients"] == ["Movies"]
        assert status["retry_automatic"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["Missing", "qui:7,Missing", "Missing,watch"])
async def test_missing_explicit_client_holds_entire_selection_before_post(job, server, routing_upload, selection):
    clients, meta, _ = job
    run, upload, add, _ = routing_upload
    meta.client = selection
    clients.config["TORRENT_CLIENTS"] = {"watch": {"torrent_client": "watch"}}
    await run("TEST", "OTHER")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not server.posts and not snapshot(meta).exists()
    for status in meta.tracker_status.values():
        assert status["upload_success"] is False
        assert "missing" in status["status_message"]
        assert status["retry_clients"] == ["qui:7", "qui:8"]


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_settings", [False, True])
async def test_disabled_after_prep_holds_automatic_retry_before_post(job, server, routing_upload, remove_settings):
    from src.torrent_manifest import TorrentManifest

    clients, meta, _ = job
    run, upload, add, results = routing_upload
    prepare_routing(clients.config, meta)
    saved = snapshot(meta).read_bytes()
    if remove_settings:
        del clients.config["TORRENT_ROUTING"]
    else:
        clients.config["TORRENT_ROUTING"]["enabled"] = False
    await run("ONE", "TWO")
    upload.assert_not_awaited()
    add.assert_not_awaited()
    assert not server.queries and not server.posts
    assert snapshot(meta).read_bytes() == saved
    assert results.call_count == 2
    for call in results.call_args_list:
        assert call.args[1] == "failed" and "disabled" in call.kwargs["message"]
        assert call.kwargs["retry_clients"] == []
    meta.client = "Movies"
    clients.config["TORRENT_CLIENTS"] = {"Movies": {"torrent_client": "qbit"}}
    qbt = MagicMock()
    qbt.torrents_info.return_value = []
    with patch.object(clients, "_open_qbit_access", side_effect=[None, QbitAccess({}, qbt_client=qbt)]):
        await run("ONE")
        upload.assert_not_awaited()
        await run("ONE")
    prepared = TorrentManifest(meta.base_dir, meta.uuid).selected_path("ONE")
    qbt.torrents_info.assert_called_once_with(torrent_hashes=Torrent.read(prepared).infohash)
    assert snapshot(meta).read_bytes() == saved
    upload.assert_awaited_once()
    add.assert_awaited_once_with(meta, "ONE")


@pytest.mark.parametrize("enabled", [True, False, "yes", 1, None])
def test_retry_choices_require_enabled_native_routing(job, enabled):
    from src.torrent_clients.routing import retry_clients

    config = job[0].config
    config["TORRENT_CLIENTS"] = {"Movies": {"torrent_client": "qbit"}}
    config["TORRENT_ROUTING"]["instances"]["Movies"] = {"types": {}}
    config["TORRENT_ROUTING"]["enabled"] = enabled
    expected = ["qui:7", "Movies"] if enabled is True else ["Movies"]
    assert retry_clients(config, "TEST") == expected


@pytest.mark.asyncio
async def test_preflight_plain_status_preserves_brackets(job, routing_upload):
    run, upload, _, results = routing_upload
    with patch("src.trackerhandle.preflight_uploads", return_value={"TEST": "Already on my [box]."}):
        await run("TEST")
    upload.assert_not_awaited()
    message = job[1].tracker_status["TEST"]["status_message"]
    assert message == "Upload held before posting. Already on my [box]."
    assert results.call_args.kwargs["message"] == message


@pytest.mark.asyncio
async def test_preflight_anime_fallback_and_exclusions(job, routing_upload):
    clients, meta, _ = job
    run, upload, add, results = routing_upload
    cards = clients.config["TORRENT_ROUTING"]["instances"]
    del cards["qui:8"]["types"]["ANIME"]
    assert route(clients.config, "MOVIE", True, meta.path, "TEST", False, []) == ("qui:7", "MOVIE")
    assert route(clients.config, "TV", True, meta.path, "TEST", False, []) == ("qui:8", "TV")
    clients.config["TRACKERS"]["TEST"]["client_to_skip"] = "qui:7"
    await run("TEST", "OTHER")
    upload.assert_awaited_once()
    add.assert_awaited_once_with(meta, "OTHER")
    assert results.call_args_list[0].kwargs["retry_clients"] == ["qui:8"]
    assert "excludes" in meta.tracker_status["TEST"]["status_message"]


def test_conflict_message_identifies_distinct_owners_without_connection_details(job):
    clients, meta, _ = job
    owners = [Source(key, frozenset(), "private-category") for key in ("qui:9", "qui:8", "qui:9", "https://user:secret@example.invalid")]
    with pytest.raises(RouteHold) as caught:
        route(clients.config, "MOVIE", False, meta.path, "TEST", False, owners)
    message = str(caught.value)
    assert "qui:8, qui:9" in message and message.count("qui:9") == 1 and "qui:7 (MOVIE)" in message
    assert not any(value in message for value in ("secret", "example.invalid", "private-category", str(meta.path)))


@pytest.mark.parametrize(
    ("remote_path", "expected_root", "expected_child"),
    [
        ("D:\\", "D:/", "D:/sub"),
        ("D:/", "D:/", "D:/sub"),
        ("/", "/", "/sub"),
        ("/data/movies/", "/data/movies", "/data/movies/sub"),
        ("\\\\server\\share\\", "//server/share/", "//server/share/sub"),
        ("\\\\server\\share\\dir\\", "//server/share/dir", "//server/share/dir/sub"),
    ],
)
def test_mapped_preserves_canonical_root_when_suffix_is_empty(remote_path, expected_root, expected_child):
    client = {"local_path": "/mnt/movies", "remote_path": remote_path}
    assert mapped("/mnt/movies", client) == expected_root
    assert mapped("/mnt/movies/sub", client) == expected_child


@pytest.mark.parametrize("remote_path", ["D:\\", "D:/"])
@pytest.mark.parametrize("reported_save_path", ["D:\\", "D:/", "d:\\", "d:/"])
def test_windows_drive_root_placement_and_manual_placement(job, tmp_path, remote_path, reported_save_path):
    _clients, meta, torrent = job
    payload = Payload.inspect(meta, torrent)
    client = {"local_path": str(Path(meta.path).parent), "remote_path": remote_path}
    save, layout = payload.placement(client)
    assert (save, layout) == ("D:/", "Original")
    assert manual_placement({"save_path": reported_save_path, "auto_tmm": False}, save)

    show = tmp_path / "Shows" / "Orbital S01"
    show.mkdir(parents=True)
    (show / "Ep1.mkv").write_bytes(b"episode" * 200)
    multi_torrent = Torrent(path=show)
    multi_torrent.generate(threads=1)
    multi_payload = Payload.inspect(Meta(path=str(show)), multi_torrent)
    multi_save, multi_layout = multi_payload.placement({"local_path": str(show.parent), "remote_path": remote_path})
    assert (multi_save, multi_layout) == ("D:/", "Original")
    assert manual_placement({"save_path": reported_save_path, "auto_tmm": False}, multi_save)


@pytest.mark.asyncio
@pytest.mark.parametrize("remote_path", ["D:\\", "D:/"])
@pytest.mark.parametrize("reported_save_path", ["D:\\", "D:/"])
async def test_windows_drive_root_injection_verifies_save_path(job, server, remote_path, reported_save_path):
    clients, meta, torrent = job
    clients.config["TORRENT_ROUTING"]["instances"]["qui:7"]["defaults"]["remote_path"] = remote_path
    original_row = server.row
    server.row = lambda: {**original_row(), "save_path": reported_save_path, "content_path": f"{reported_save_path}{torrent.name}"}
    assert await inject(clients, meta, "TEST", False, torrent, None)
    assert b'name="savepath"\r\n\r\nD:/\r\n' in server.posts[0].content
    assert json.loads(server.posts[1].content) == {"action": "resume", "hashes": [torrent.infohash]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_cfg", "env_override", "expected_verify"),
    [
        ({}, False, True),
        ({"VERIFY_WEBUI_CERTIFICATE": True}, False, True),
        ({"VERIFY_WEBUI_CERTIFICATE": False}, False, False),
        ({}, True, False),
    ],
)
async def test_direct_qbit_target_add_passes_verify_webui_certificate(job, monkeypatch, client_cfg, env_override, expected_verify):
    clients, _, torrent = job
    key = "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PYTHON_" + key, raising=False)
    if env_override:
        monkeypatch.setenv(key, "1")
    qbt = qbittorrentapi.Client(host="https://qbit.invalid", api_key="fictional", FORCE_SCHEME_FROM_HOST=True, **client_cfg)
    target = Target("named", clients, access=QbitAccess(client_cfg, qbt_client=qbt))
    with patch.object(requests.Session, "post", return_value=httpx.Response(200, text="Ok.")) as post:
        await target.add(torrent, "/films", "Original", None, None)
    post.assert_called_once()
    assert post.call_args.kwargs["verify"] is expected_verify

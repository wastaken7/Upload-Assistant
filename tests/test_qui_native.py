# ruff: noqa: S101
"""Offline native API contract tests using the real HTTP encoder and response parser."""

import asyncio
import json
import ssl
from unittest.mock import MagicMock, patch

import certifi
import httpx
import pytest

from src.torrent_clients import qui
from src.torrent_clients.qui import Qui, RouteHold, native_url, torrent_endpoint
from src.torrent_clients.routed_qbit import Target

ROOT = torrent_endpoint("qui:3")
HASH = "abcde123" * 5
SETTINGS = {"url": "https://test.invalid/qui", "api_key": "fictional"}


@pytest.fixture
def connect(monkeypatch):
    original = httpx.AsyncClient

    def factory(handler, **overrides):
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
        return Qui({**SETTINGS, **overrides})

    return factory


@pytest.mark.parametrize(
    "bad",
    [
        "http://[bad",
        "http://qui:abc",
        "http://qui:65536",
        "http://qui:0",
        "http://qui:\n80",
        "https://qui/PROXY/key",
        "https://qui/%70roxy/key",
        "https://qui/app%2fproxy%2fkey",
        "https://a b/",
    ],
)
def test_reject_malformed_native_urls(bad):
    with pytest.raises(RouteHold):
        native_url(bad)


@pytest.mark.parametrize("host", ["qui.lan", "192.168.1.2", "[fd00::1]", "localhost.example"])
def test_native_remote_requires_https(host):
    with pytest.raises(RouteHold, match="HTTPS"):
        native_url(f"http://{host}:7476")
    assert native_url(f"https://{host}:7476/") == f"https://{host}:7476"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_native_loopback_allows_http(host):
    assert native_url(f"http://{host}:7476/") == f"http://{host}:7476"


def test_private_ca_and_no_insecure_fallback(tmp_path):
    with patch.object(httpx, "AsyncClient") as ctor:
        Qui({**SETTINGS, "ca_file": certifi.where()})
        context = ctor.call_args.kwargs["verify"]
        assert isinstance(context, ssl.SSLContext)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        with pytest.raises(RouteHold) as exc:
            Qui({**SETTINGS, "ca_file": str(tmp_path / "nonexistent.pem")})
        assert "nonexistent" not in str(exc.value)
        assert ctor.call_count == 1


@pytest.mark.asyncio
async def test_add_timeout_is_ambiguous_and_never_replayed(connect):
    calls = []

    def server(request):
        calls.append(request)
        raise httpx.ReadTimeout("sensitive response")

    client = connect(server)
    async with client.http:
        with pytest.raises(RouteHold) as exc:
            await client.request(ROOT, data={"paused": "true"}, files={"torrent": ("test.torrent", b"test")})
    assert len(calls) == 1
    assert calls[0].extensions["timeout"]["read"] > 60
    assert isinstance(exc.value, qui.AmbiguousAdd)
    assert "sensitive" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(201, b"<html>private</html>"), (201, b'{"added":true}'), (502, b"private"), (200, b"{}")])
async def test_unconfirmed_add_requires_reconciliation(connect, status, body):
    client = connect(lambda _: httpx.Response(status, content=body))
    async with client.http:
        with pytest.raises(qui.AmbiguousAdd) as exc:
            await client.add(ROOT, {"paused": "true"}, {"torrent": ("test.torrent", b"test")})
        assert "private" not in str(exc.value)


@pytest.mark.asyncio
async def test_files_refresh_export_and_bulk_action(connect):
    def server(request):
        if request.url.path.endswith("bulk-action"):
            assert request.method == "POST" and json.loads(request.content) == {"hashes": [HASH], "action": "recheck"}
            return httpx.Response(200, json={"message": "Bulk action completed successfully"})
        assert request.method == "GET"
        if request.url.path.endswith("/files"):
            assert request.url.params["refresh"] == "true"
            return httpx.Response(200, json=[{"name": "video", "size": 8, "progress": 1}])
        assert request.url.path.endswith(f"/{HASH}/export")
        return httpx.Response(200, content=b"torrent")

    client = connect(server)
    async with client.http:
        assert (await client.files(ROOT, HASH))[0]["name"] == "video"
        assert await client.export(ROOT, HASH) == b"torrent"
        await client.action(ROOT, HASH, "recheck")


@pytest.mark.asyncio
async def test_exact_hash_filter_and_uncached_inventory(connect):
    requests = []

    def server(request):
        requests.append(request)
        return httpx.Response(200, json={"total": 1, "torrents": [{"hash": HASH.upper()}]})

    client = connect(server)
    async with client.http:
        await client.torrents(ROOT, HASH.upper())
        await client.torrents(ROOT)
    assert len(requests) == 2
    assert json.loads(requests[0].url.params["filters"]) == {"hashes": [HASH]}
    assert "search" not in requests[0].url.params and "filters" not in requests[1].url.params


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"private", b"null", b'{"torrents":[]}', b'{"total":1,"torrents":[{}]}', b'{"total":false,"torrents":[]}'])
async def test_unexpected_inventory_is_a_safe_hold(connect, body):
    client = connect(lambda _: httpx.Response(200, content=body))
    async with client.http:
        with pytest.raises(RouteHold) as exc:
            await client.torrents(ROOT)
        assert "private" not in str(exc.value)


@pytest.mark.asyncio
async def test_pagination_drift_restarts_once(connect):
    pages = []

    def server(request):
        page = int(request.url.params["page"])
        pages.append(page)
        return httpx.Response(200, json={"total": 2, "hasMore": page == 0, "torrents": [{"hash": "b" if len(pages) == 4 else "a"}]})

    client = connect(server)
    async with client.http:
        assert [row["hash"] for row in await client.torrents(ROOT)] == ["a", "b"]
        assert pages == [0, 1, 0, 1]
        with pytest.raises(RouteHold, match="inventory"):
            await client.torrents(ROOT)
        assert len(pages) == 8


@pytest.mark.asyncio
async def test_discovery_ttl_credential_scope_and_manual_refresh(connect, monkeypatch):
    calls = []
    now = 1000
    monkeypatch.setattr(qui, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(qui, "check_schema", lambda _: None)

    def server(request):
        name = request.url.path.split("/")[-1]
        calls.append(name)
        instances = [{"id": 3, "connected": True, "name": "Screen"}, {"id": 4, "isActive": False, "connected": False, "name": "Disabled"}]
        return httpx.Response(200, json={"instances": instances, "version": {"version": "1"}}.get(name, {}))

    async def read(**settings):
        client = connect(server, **settings)
        async with client.http:
            return await client.discover(cached=True)

    first, second = await asyncio.gather(read(), read())
    first[1]["qui:3"]["name"] = "changed"
    assert second[1]["qui:3"]["name"] == "Screen"
    assert len(calls) == 3
    await read(api_key="different")
    await read(url="https://different.invalid")
    await read(ca_file=certifi.where())
    assert len(calls) == 12
    now += 600
    await read()
    assert len(calls) == 15
    client = connect(server)
    async with client.http:
        await client.discover()
    assert len(calls) == 18


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403, 503])
async def test_cold_active_instance_probed_but_disabled_never_contacted(connect, monkeypatch, status):
    monkeypatch.setattr(qui, "check_schema", lambda _: None)
    probes = []

    def server(request):
        name = request.url.path.split("/")[-1]
        if name == "torrents":
            probes.append(request.url.path)
            return httpx.Response(status, json={"total": 0, "torrents": []})
        instances = [{"id": i, "name": "Screen", "isActive": i == 3, "connected": False} for i in (3, 4)]
        return httpx.Response(200, json={"instances": instances, "version": {"version": "1"}}.get(name, {}))

    client = connect(server)
    async with client.http:
        if status == 403:
            with pytest.raises(RouteHold, match="denied"):
                await client.discover(check_access=True)
        else:
            _, found = await client.discover(check_access=True)
            assert found["qui:3"]["online"] is (status == 200)
            assert not found["qui:4"]["online"]
    assert probes == ["/qui/api/instances/3/torrents"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation, status, body",
    [
        ("files", 200, b"[null]"),
        ("files", 200, b"not JSON"),
        ("action", 200, b'{"error":"sensitive details"}'),
        ("action", 200, b"{}"),
        ("action", 200, b'{"success":false,"message":"Bulk action completed successfully"}'),
        ("export", 403, b"sensitive details"),
        ("export", 302, b"sensitive details"),
    ],
)
async def test_unconfirmed_operations_hold_without_disclosing_response(connect, operation, status, body):
    client = connect(lambda _: httpx.Response(status, content=body))
    async with client.http:
        with pytest.raises(RouteHold) as exc:
            if operation == "action":
                await client.action(ROOT, HASH, "resume")
            elif operation == "export":
                await client.export(ROOT, HASH)
            else:
                await client.files(ROOT, HASH)
        assert "sensitive" not in str(exc.value)


@pytest.mark.asyncio
async def test_access_change_invalidates_discovery_and_does_not_replay_add(connect, monkeypatch):
    monkeypatch.setattr(qui, "check_schema", lambda _: None)
    posts = 0

    def server(request):
        nonlocal posts
        name = request.url.path.split("/")[-1]
        if request.method == "POST":
            posts += 1
            return httpx.Response(403)
        instances = [] if posts else [{"id": 3, "connected": True, "name": "Screen"}]
        return httpx.Response(200, json={"instances": instances, "version": {"version": "1"}}.get(name, {}))

    client = connect(server)
    async with client.http:
        assert (await client.discover(cached=True))[1]
        with pytest.raises(RouteHold, match="denied") as exc:
            await client.add(ROOT, {"paused": "true"}, {"torrent": ("test.torrent", b"test")})
        assert not isinstance(exc.value, qui.AmbiguousAdd)
        assert not (await client.discover(cached=True))[1]
    assert posts == 1


@pytest.mark.asyncio
async def test_owner_filter_escapes_paths_and_falls_back_if_unsupported(connect):
    requests = []

    def server(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, json={"exprError": "unsupported", "torrents": [], "total": 0})
        return httpx.Response(200, json={"torrents": [{"hash": HASH}], "total": 1})

    client = connect(server)
    path = '/media/Film "one".mkv'
    async with client.http:
        assert await client.torrents(ROOT, owner_path=path) == [{"hash": HASH}]
    expr = json.loads(requests[0].url.params["filters"])["expr"]
    assert expr.startswith(json.dumps(path + "/") + " startsWith ContentPath")
    assert len(requests) == 2 and "filters" not in requests[1].url.params


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["checkingDL", "checkingUP", "checkingResumeData", "stalledUP"])
async def test_active_check_probe_converts_qui_torrent_state(connect, state):
    def server(request):
        assert request.url.params["limit"] == "1"
        expr = json.loads(request.url.params["filters"])["expr"]
        # Bare State comparisons on Qui 1.37 yield an empty result without an error.
        matches = f'string(State) == "{state}"' in expr.split(" || ")
        rows = [{"hash": HASH, "state": state}] if matches else []
        return httpx.Response(200, json={"torrents": rows, "total": len(rows), "exprError": None})

    client = connect(server)
    async with client.http:
        target = Target("qui:3", MagicMock(), native=client)
        assert await target.has_active_checks() is (state != "stalledUP")


@pytest.mark.asyncio
async def test_optional_owner_probe_never_scans_inventory(connect):
    requests = []

    def server(request):
        requests.append(request)
        expr = json.loads(request.url.params["filters"])["expr"]
        assert "TotalSize == 1234 && (" in expr and expr.endswith(")")
        assert request.url.params["order"] == "desc" and request.url.params["limit"] == "32"
        if len(requests) == 1:
            return httpx.Response(200, json={"exprError": "unsupported", "torrents": [], "total": 0})
        return httpx.Response(200, json={"torrents": [{"hash": HASH}], "total": 54000, "hasMore": True})

    client = connect(server)
    async with client.http:
        for path in ("", "Z:/file", "//unc/share", "/" + "a" * 512):
            assert not await client.torrents(ROOT, owner_path=path, probe_size=1234)
        with pytest.raises(RouteHold):
            await client.torrents(ROOT, owner_path="/media/file", probe_size=1234)
        assert await client.torrents(ROOT, owner_path="/media/file", probe_size=1234) == [{"hash": HASH}]
    assert len(requests) == 2

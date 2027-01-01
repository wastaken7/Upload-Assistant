import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import qbittorrentapi
import requests

from src.torrent_clients.qbit_protocol import qbit_hashes
from src.torrent_clients.qbittorrent import QbitAccess, QbittorrentClientMixin, _ProxyAddError, _ProxyResponseError, _RetryableProxyResponseError
from src.torrent_clients.qui import RouteHold
from src.torrent_clients.routed_qbit import Target


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["resume", "start", "recheck", "setSuperSeeding"])
@pytest.mark.parametrize(
    ("status", "body", "accepted"),
    [
        (200, b"", True),
        (200, b"Ok.", True),
        (200, b'{"success_count":1}', True),
        (200, b'{"success_count":0,"pending_count":1}', True),
        (200, b"Fails.", False),
        (200, b"<html>Login</html>", False),
        (200, b'{"success":false}', False),
        (200, b"{}", False),
        (302, b"", False),
        (403, b"", False),
    ],
)
async def test_direct_actions_check_http_response(action, status, body, accepted):
    direct = qbittorrentapi.Client(host="https://direct.invalid/base", api_key="fictional", FORCE_SCHEME_FROM_HOST=True)
    target = Target("named", QbittorrentClientMixin(), access=QbitAccess({}, qbt_client=direct))
    response = requests.Response()
    response.status_code = status
    response._content = body
    with (
        patch.object(requests.adapters.HTTPAdapter, "send", return_value=response) as send,
        patch("asyncio.sleep"),
    ):
        attempt = target.action("a" * 40, action)
        if accepted:
            await attempt
        else:
            with pytest.raises(RouteHold, match="action failed"):
                await attempt
    request = send.call_args.args[0]
    assert request.url == f"https://direct.invalid/base/api/v2/torrents/{action}"  # noqa: S101
    assert "hashes=" + "a" * 40 in request.body  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
@pytest.mark.parametrize("failure", [404, 503, "timeout"])
async def test_routed_start_is_never_replayed_by_hash(proxy, failure):
    direct = qbittorrentapi.Client(host="https://direct.invalid/base", api_key="fictional", FORCE_SCHEME_FROM_HOST=True)
    session = AsyncMock()
    access = QbitAccess({}, "https://proxy.invalid", session) if proxy else QbitAccess({}, qbt_client=direct)
    target = Target("named", QbittorrentClientMixin(), access=access)
    with patch.object(direct, "app_web_api_version", return_value="2.11.0"), patch.object(requests.adapters.HTTPAdapter, "send") as send, patch("asyncio.sleep"):
        if failure == "timeout":
            session.post.side_effect = httpx.ReadTimeout("lost")
            send.side_effect = requests.ReadTimeout("lost")
        else:
            session.post.return_value = httpx.Response(failure)
            send.return_value = requests.Response()
            send.return_value.status_code = failure
            send.return_value._content = b"error"
        with pytest.raises(RouteHold, match="action failed"):
            await target.action("a" * 40)
    if proxy:
        session.post.assert_awaited_once()
        assert session.post.await_args.kwargs["follow_redirects"] is False  # noqa: S101
    else:
        send.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["{}", '{"success":"false"}', '{"message":"unavailable"}'])
async def test_proxy_action_rejects_unconfirmed_json(body):
    session = FakeProxySession([httpx.Response(200, text=body)], [])
    target = Target("proxy", QbittorrentClientMixin(), access=QbitAccess({}, "https://proxy.invalid", session))
    with pytest.raises(RouteHold, match="action failed"):
        await target.action("a" * 40)


class FakeProxySession:
    def __init__(self, post_responses, get_responses):
        self.post_responses = iter(post_responses)
        self.get_responses = iter(get_responses)
        self.post_calls = 0
        self.get_calls = 0

    async def post(self, *_args, **_kwargs):
        self.post_calls += 1
        return next(self.post_responses)

    async def get(self, *_args, **_kwargs):
        self.get_calls += 1
        return next(self.get_responses)


@pytest.mark.asyncio
async def test_proxy_retry_retries_a_transient_http_status(monkeypatch):
    client = QbittorrentClientMixin()
    attempts = 0

    async def no_sleep(_seconds):
        return None

    async def operation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _RetryableProxyResponseError("proxy returned HTTP 502")
        return "added"

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = await client.retry_qbt_operation(
        operation,
        "Add torrent to qBittorrent via proxy",
        max_retries=1,
        retryable_errors=(TimeoutError, httpx.HTTPError, _RetryableProxyResponseError),
    )

    assert result == "added"  # noqa: S101
    assert attempts == 2  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_retry_retries_httpx_connection_errors(monkeypatch):
    client = QbittorrentClientMixin()
    attempts = 0

    async def no_sleep(_seconds):
        return None

    async def operation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("proxy unavailable")
        return "added"

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = await client.retry_qbt_operation(
        operation,
        "Add torrent to qBittorrent via proxy",
        max_retries=1,
        retryable_errors=(TimeoutError, httpx.HTTPError, _RetryableProxyResponseError),
    )

    assert result == "added"  # noqa: S101
    assert attempts == 2  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_retry_checks_for_existing_torrent_before_second_post(monkeypatch):
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(502)],
        get_responses=[httpx.Response(502), httpx.Response(200, json=[{"hash": "abc123"}])],
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 2  # noqa: S101


class FakeDirectClient:
    def __init__(self, add_side_effects=None, info_responses=None):
        self.add_side_effects = list(add_side_effects or [])
        self.info_responses = list(info_responses or [])
        self.add_calls = 0
        self.info_calls = 0

    def torrents_add(self, **_kwargs):
        self.add_calls += 1
        if self.add_side_effects:
            effect = self.add_side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return "Ok."

    def torrents_info(self, **_kwargs):
        self.info_calls += 1
        if self.info_responses:
            effect = self.info_responses.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return []


@pytest.mark.asyncio
async def test_direct_add_recovers_if_torrent_already_present_after_failure(monkeypatch):
    client = QbittorrentClientMixin()
    fake_qbt = FakeDirectClient(
        add_side_effects=[qbittorrentapi.APIConnectionError("connection dropped")],
        info_responses=[[{"hash": "abc123"}]],
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    await client._add_torrent_direct(fake_qbt, "abc123", {"save_path": "/data"})

    assert fake_qbt.add_calls == 1  # noqa: S101
    assert fake_qbt.info_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_add_accepts_409_when_torrent_already_exists():
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(409)],
        get_responses=[httpx.Response(200, json=[{"hash": "ABC123"}])],
    )

    await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 1  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [httpx.Response(409), httpx.Response(200, text="Fails.")])
@pytest.mark.parametrize("misses", [1, 3])
async def test_proxy_add_waits_for_qui_to_list_a_recent_duplicate(response, misses):
    session = AsyncMock()
    session.post.return_value = response
    session.get.side_effect = [httpx.Response(200, json=[])] * misses + [httpx.Response(200, json=[{"infohash_v1": "ABC123"}])]

    with patch("asyncio.sleep") as sleep:
        await QbittorrentClientMixin()._add_torrent_via_proxy(session, "https://proxy.invalid", "abc123", {}, {})

    session.post.assert_awaited_once()
    assert sleep.await_count == misses  # noqa: S101
    assert session.get.await_count == misses + 1  # noqa: S101
    for request in session.get.await_args_list:
        assert request.args == ("https://proxy.invalid/api/v2/torrents/info",)  # noqa: S101
        assert request.kwargs["params"] == {"hashes": "abc123"}  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize(("response", "message"), [(httpx.Response(409), "HTTP 409"), (httpx.Response(200, text="Fails."), "rejected")])
async def test_proxy_add_preserves_rejection_when_qui_never_lists_the_hash(response, message):
    session = AsyncMock()
    session.post.return_value = response
    session.get.return_value = httpx.Response(200, json=[])

    with patch("asyncio.sleep") as sleep, pytest.raises(_ProxyAddError, match=message):
        await QbittorrentClientMixin()._add_torrent_via_proxy(session, "https://proxy.invalid", "abc123", {}, {})

    session.post.assert_awaited_once()
    assert session.get.await_count == 4  # noqa: S101
    assert sleep.await_count == 3  # noqa: S101
    assert 0 < sum(delay.args[0] for delay in sleep.await_args_list) <= 3  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ['{"error":"denied"}', "{}", ""])
async def test_other_proxy_add_responses_do_not_wait_for_sync(body):
    session = FakeProxySession([httpx.Response(200, text=body)], [httpx.Response(200, json=[])])

    with patch("asyncio.sleep") as sleep, pytest.raises(_ProxyAddError):
        await QbittorrentClientMixin()._add_torrent_via_proxy(session, "https://proxy.invalid", "abc123", {}, {})

    sleep.assert_not_awaited()
    assert session.post_calls == session.get_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_add_raises_on_409_when_info_hash_does_not_match():
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(409)],
        get_responses=[httpx.Response(200, json=[{"hash": "other999"}])],
    )

    with pytest.raises(_ProxyResponseError, match="HTTP 409"):
        await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_add_accepts_200_fails_when_torrent_already_exists():
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(200, text="Fails.")],
        get_responses=[httpx.Response(200, json=[{"hash": "abc123"}])],
    )

    await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_proxy_add_retries_transient_error_during_409_verification(monkeypatch):
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(409)],
        get_responses=[httpx.Response(502), httpx.Response(200, json=[{"hash": "abc123"}])],
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 2  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("info_response", [httpx.Response(200, text="not-json"), httpx.Response(200, json={"error": "bad"})])
async def test_proxy_add_rejects_invalid_info_payload_on_409(info_response):
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(409)],
        get_responses=[info_response],
    )

    with pytest.raises(_ProxyResponseError):
        await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_direct_add_handles_conflict_409(monkeypatch):
    client = QbittorrentClientMixin()
    fake_qbt = FakeDirectClient(
        add_side_effects=[qbittorrentapi.Conflict409Error("torrent already exists")],
        info_responses=[[{"hash": "abc123"}]],
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    await client._add_torrent_direct(fake_qbt, "abc123", {"save_path": "/data"})

    assert fake_qbt.add_calls == 1  # noqa: S101
    assert fake_qbt.info_calls == 1  # noqa: S101


@pytest.mark.asyncio
async def test_direct_add_reraises_conflict_409_when_torrent_not_present(monkeypatch):
    client = QbittorrentClientMixin()
    fake_qbt = FakeDirectClient(
        add_side_effects=[qbittorrentapi.Conflict409Error("invalid torrent")],
        info_responses=[[]],
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    with pytest.raises(qbittorrentapi.Conflict409Error):
        await client._add_torrent_direct(fake_qbt, "abc123", {"save_path": "/data"})

    assert fake_qbt.add_calls == 1  # noqa: S101
    assert fake_qbt.info_calls == 1  # noqa: S101


@pytest.mark.parametrize("row", [None, {}, {"error": "denied"}, {"hash": "wrong"}, {"infohash_v1": "other", "infohash_v2": "wrong"}])
@pytest.mark.asyncio
async def test_invalid_info_does_not_confirm_a_rejected_add(row):
    client = QbittorrentClientMixin()
    proxy = FakeProxySession([httpx.Response(409)], [httpx.Response(200, json=[row])])
    direct = FakeDirectClient([qbittorrentapi.Conflict409Error("conflict")], [[row]])
    with pytest.raises(_ProxyResponseError, match="409"):
        await client._add_torrent_via_proxy(proxy, "https://proxy.invalid", "abc123", {}, {})
    with pytest.raises(qbittorrentapi.Conflict409Error):
        await client._add_torrent_direct(direct, "abc123", {})
    assert proxy.post_calls == direct.add_calls == 1  # noqa: S101
    assert proxy.get_calls == direct.info_calls == 1  # noqa: S101


@pytest.mark.parametrize("key", ["hash", "infohash_v1", "infohash_v2"])
def test_hash_matcher_checks_rows_and_client_objects(key):
    hashes = qbit_hashes("abc123")
    assert hashes.in_rows([None, {}, {key: "ABC123"}])  # noqa: S101
    assert hashes.in_rows([SimpleNamespace(**{key: "ABC123"})])  # noqa: S101
    assert hashes.in_rows(qbittorrentapi.TorrentInfoList([{key: "ABC123"}]))  # noqa: S101
    assert not hashes.in_rows([SimpleNamespace(**{key: "different"})])  # noqa: S101


@pytest.mark.parametrize("found", [False, True])
@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.asyncio
async def test_verification_retry_never_replays_rejected_post(found, conflict):
    client = QbittorrentClientMixin()
    rows = [{"hash": "abc123"}] if found else []
    proxy = FakeProxySession(
        [httpx.Response(409) if conflict else httpx.Response(200, text="Fails.")],
        [httpx.Response(200, json=[]), httpx.Response(502)] + [httpx.Response(200, json=rows)] * 3,
    )
    direct = FakeDirectClient(
        [qbittorrentapi.Conflict409Error("conflict") if conflict else "Fails."],
        [qbittorrentapi.APIConnectionError("offline"), rows],
    )
    with patch("asyncio.sleep", new=AsyncMock()):
        if found:
            await client._add_torrent_via_proxy(proxy, "https://proxy.invalid", "abc123", {}, {})
            await client._add_torrent_direct(direct, "abc123", {})
        else:
            with pytest.raises(_ProxyResponseError, match="409" if conflict else "rejected"):
                await client._add_torrent_via_proxy(proxy, "https://proxy.invalid", "abc123", {}, {})
            with pytest.raises(qbittorrentapi.Conflict409Error if conflict else qbittorrentapi.APIError):
                await client._add_torrent_direct(direct, "abc123", {})
    assert proxy.post_calls == direct.add_calls == 1  # noqa: S101
    assert proxy.get_calls == (3 if found else 5)  # noqa: S101
    assert direct.info_calls == 2  # noqa: S101


@pytest.mark.parametrize("body", ["", "{}", '{"error":"denied"}', '{"success_count":1,"added_torrent_ids":["other"]}'])
@pytest.mark.asyncio
async def test_unconfirmed_legacy_add_requires_matching_inventory(body):
    client = QbittorrentClientMixin()
    proxy = FakeProxySession([httpx.Response(200, text=body)], [httpx.Response(200, json=[{"hash": "different"}])])
    direct = FakeDirectClient([body], [[{"hash": "different"}]])
    with pytest.raises(_ProxyResponseError):
        await client._add_torrent_via_proxy(proxy, "https://proxy.invalid", "abc123", {}, {})
    with pytest.raises(qbittorrentapi.APIError):
        await client._add_torrent_direct(direct, "abc123", {})
    assert proxy.post_calls == direct.add_calls == 1  # noqa: S101
    assert proxy.get_calls == direct.info_calls == 1  # noqa: S101

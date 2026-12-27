import asyncio

import httpx
import pytest

from src.torrent_clients.qbittorrent import QbittorrentClientMixin, _ProxyResponseError, _RetryableProxyResponseError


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
            return self.info_responses.pop(0)
        return []


@pytest.mark.asyncio
async def test_direct_add_recovers_if_torrent_already_present_after_failure(monkeypatch):
    import qbittorrentapi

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
async def test_proxy_add_raises_on_409_when_torrent_not_present():
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(409)],
        get_responses=[httpx.Response(200, json=[])],
    )

    with pytest.raises(_ProxyResponseError, match="HTTP 409"):
        await client._add_torrent_via_proxy(session, "https://qbit-proxy.example", "abc123", {"savepath": "/data"}, {})

    assert session.post_calls == 1  # noqa: S101
    assert session.get_calls == 1  # noqa: S101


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
async def test_proxy_add_raises_on_200_fails_when_torrent_not_present():
    client = QbittorrentClientMixin()
    session = FakeProxySession(
        post_responses=[httpx.Response(200, text="Fails.")],
        get_responses=[httpx.Response(200, json=[])],
    )

    with pytest.raises(_ProxyResponseError, match="rejected"):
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
    import qbittorrentapi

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
    import qbittorrentapi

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

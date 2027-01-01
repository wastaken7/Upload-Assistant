from types import SimpleNamespace

import pytest

from src.trackers.AVISTAZ.routing import AvistaZNetworkRouter
from src.trackerstatus import merge_tracker_status


class FakeTracker:
    cookie_valid = True

    def __init__(self, config):
        self.config = config

    async def validate_credentials(self, _meta):
        return self.cookie_valid


def make_meta(**overrides):
    values = {
        "origin_country": ["US"],
        "year": 2020,
        "sd": False,
        "resolution": "1080p",
        "trackers": ["PRIVATEHD"],
        "tracker_status": {},
        "unattended": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def router(auto_redirect=True):
    return AvistaZNetworkRouter({"DEFAULT": {"avistaz_network_auto_redirect": auto_redirect}}, {"AVISTAZ": FakeTracker, "CINEMAZ": FakeTracker, "PRIVATEHD": FakeTracker})


@pytest.mark.asyncio
async def test_old_privatehd_content_is_redirected_after_cookie_validation():
    meta = make_meta(year=1970)

    await router().apply(meta)

    assert meta.trackers == ["CINEMAZ"]  # noqa: S101
    assert meta.tracker_status["PRIVATEHD"]["redirected_to"] == "CINEMAZ"  # noqa: S101
    assert meta.tracker_status["CINEMAZ"]["redirected_from"] == ["PRIVATEHD"]  # noqa: S101


@pytest.mark.asyncio
async def test_redirect_keeps_source_when_destination_cookie_is_invalid():
    meta = make_meta(year=1970)
    FakeTracker.cookie_valid = False
    try:
        await router().apply(meta)
    finally:
        FakeTracker.cookie_valid = True

    assert meta.trackers == ["PRIVATEHD"]  # noqa: S101
    assert "routing_error" in meta.tracker_status["PRIVATEHD"]  # noqa: S101


@pytest.mark.asyncio
async def test_conflicting_rules_require_manual_review():
    meta = make_meta(year=1970, origin_country=["JP"])

    await router().apply(meta)

    assert meta.trackers == ["PRIVATEHD"]  # noqa: S101
    assert meta.tracker_status["PRIVATEHD"]["routing_suggested_to"] is None  # noqa: S101


@pytest.mark.asyncio
async def test_asian_privatehd_content_is_redirected_to_avistaz():
    meta = make_meta(origin_country=["JP"])

    await router().apply(meta)

    assert meta.trackers == ["AVISTAZ"]  # noqa: S101


@pytest.mark.asyncio
async def test_disabled_string_value_does_not_enable_unattended_redirects():
    meta = make_meta(year=1970)

    await router("false").apply(meta)

    assert meta.trackers == ["PRIVATEHD"]  # noqa: S101
    assert meta.tracker_status["PRIVATEHD"]["routing_suggested_to"] == "CINEMAZ"  # noqa: S101


@pytest.mark.asyncio
async def test_recent_english_content_on_cinemaz_is_only_suggested():
    meta = make_meta(trackers=["CINEMAZ"])

    await router().apply(meta)

    assert meta.trackers == ["CINEMAZ"]  # noqa: S101
    assert meta.tracker_status["CINEMAZ"]["routing_suggested_to"] == "PRIVATEHD"  # noqa: S101


@pytest.mark.asyncio
async def test_sd_resolution_prevents_cinemaz_to_privatehd_suggestion():
    meta = make_meta(trackers=["CINEMAZ"], resolution="480p", sd=False)

    await router().apply(meta)

    assert meta.tracker_status == {}  # noqa: S101


def test_merge_tracker_status_preserves_routing_metadata():
    merged = merge_tracker_status(
        {"CINEMAZ": {"upload": True, "skipped": False}},
        {"PRIVATEHD": {"redirected_to": "CINEMAZ", "skipped": True}, "CINEMAZ": {"redirected_from": ["PRIVATEHD"]}},
    )

    assert merged["PRIVATEHD"]["redirected_to"] == "CINEMAZ"  # noqa: S101
    assert merged["CINEMAZ"] == {"redirected_from": ["PRIVATEHD"], "upload": True, "skipped": False}  # noqa: S101


@pytest.mark.asyncio
async def test_retry_does_not_redirect_outside_the_retried_trackers(monkeypatch):
    from src import webui_events

    monkeypatch.setenv(webui_events.GUI_RETRY_TRACKERS_ENV, "PRIVATEHD")
    meta = make_meta(year=1970)

    await router().apply(meta)

    assert meta.trackers == ["PRIVATEHD"]  # noqa: S101
    assert meta.tracker_status["PRIVATEHD"]["routing_suggested_to"] == "CINEMAZ"  # noqa: S101
    assert "CINEMAZ" not in meta.tracker_status  # noqa: S101


@pytest.mark.asyncio
async def test_retry_may_redirect_to_another_retried_tracker(monkeypatch):
    from src import webui_events

    monkeypatch.setenv(webui_events.GUI_RETRY_TRACKERS_ENV, "PRIVATEHD,CINEMAZ")
    meta = make_meta(year=1970)

    await router().apply(meta)

    assert meta.trackers == ["CINEMAZ"]  # noqa: S101


@pytest.mark.asyncio
async def test_redirect_revalidates_selected_destination_after_transient_failure(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    import upload
    from src import trackerstatus
    from src.meta import Meta

    config = {
        "DEFAULT": {"avistaz_network_auto_redirect": True},
        "TRACKERS": {name: {"announce_url": "https://tracker.example/announce/test"} for name in ("PRIVATEHD", "AVISTAZ")},
    }
    monkeypatch.setattr(upload, "config", config)
    meta = Meta(**vars(make_meta(origin_country=["JP"], trackers=["PRIVATEHD", "AVISTAZ"], category="MOVIE", name="Example", title="Example")))
    for name in meta.trackers:
        client = SimpleNamespace(
            tracker=name,
            banned_groups=[],
            validate_credentials=AsyncMock(side_effect=[False, True] if name == "AVISTAZ" else [True]),
            get_additional_checks=Mock(return_value=True),
            search_existing=AsyncMock(return_value=[]),
            get_name=AsyncMock(return_value=None),
        )
        monkeypatch.setitem(trackerstatus.tracker_class_map, name, Mock(return_value=client, supported_categories=("TV", "MOVIE")))
    await upload.validate_tracker_logins(meta, meta.trackers)
    assert meta.tracker_status["AVISTAZ"]["credentials_failed"]  # noqa: S101
    assert await trackerstatus.TrackerStatusManager(config).process_all_trackers(meta) == 1  # noqa: S101
    status = meta.tracker_status["AVISTAZ"]
    assert meta.trackers == ["AVISTAZ"] and status["redirected_from"] == ["PRIVATEHD"]  # noqa: S101
    assert status["upload"] and not status["skipped"] and not status.get("credentials_failed")  # noqa: S101
    client.search_existing.assert_awaited_once()

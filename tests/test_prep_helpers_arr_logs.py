from typing import Any

import pytest

from src import prep_helpers


def _capture_info(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []
    monkeypatch.setattr(prep_helpers.logger, "info", lambda message, *_args, **_kwargs: messages.append(str(message)))
    return messages


def test_radarr_ids_are_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = _capture_info(monkeypatch)

    prep_helpers._log_arr_ids("Radarr", {"imdb_id": 123456, "tmdb_id": 4242, "year": 1999, "genres": [], "release_group": "GROUP"})

    assert messages == ["[green]Radarr IDs: TMDB 4242 / IMDb tt0123456[/green]"]  # noqa: S101


def test_sonarr_ids_are_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = _capture_info(monkeypatch)

    prep_helpers._log_arr_ids("Sonarr", {"tvdb_id": 81189, "imdb_id": None, "tvmaze_id": 169, "tmdb_id": None, "genres": []})

    assert messages == ["[green]Sonarr IDs: TVDB 81189 / TVmaze 169[/green]"]  # noqa: S101


@pytest.mark.parametrize("ids", [{}, {"imdb_id": None, "tmdb_id": None}, {"imdb_id": 0, "tmdb_id": 0}])
def test_nothing_is_shown_without_ids(monkeypatch: pytest.MonkeyPatch, ids: dict[str, Any]) -> None:
    messages = _capture_info(monkeypatch)

    prep_helpers._log_arr_ids("Radarr", ids)

    assert messages == []  # noqa: S101

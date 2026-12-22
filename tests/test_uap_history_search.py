"""History search stays correct while using the ID lookup index and a table-pass ordering."""

import sqlite3
from contextlib import closing

from src import app_db, upload_history

COLUMNS = "started_at, finished_at, source, path, name, title, category, outcome, fingerprint"


def _seed(state_dir, count=30):
    path = app_db.database_path(state_dir)
    with closing(app_db.connect(path)) as db, db:
        for number in range(1, count + 1):
            db.execute(
                f"INSERT INTO history_items ({COLUMNS}) VALUES (?, ?, 'cli', ?, ?, ?, 'MOVIE', 'success', ?)",  # noqa: S608
                (
                    "2025-01-01T00:00:00+00:00",
                    f"2025-01-{(number % 28) + 1:02d}T00:00:00+00:00",
                    f"/fiction/{number}",
                    f"Fictional.Film.{number}",
                    f"Fictional Film {number}",
                    f"fp{number}",
                ),
            )
            db.execute("INSERT INTO history_ids VALUES (?, 'imdb', ?)", (number, f"tt{number:07d}"))
            db.execute("INSERT INTO history_trackers VALUES (?, 'FIC', 'success', '', '', '', NULL, '', '')", (number,))
    return path


def test_new_databases_get_the_id_lookup_index(tmp_path):
    path = _seed(tmp_path)
    with closing(sqlite3.connect(path)) as db:
        names = {row[1] for row in db.execute("PRAGMA index_list(history_ids)")}
    assert "history_ids_lookup" in names


def test_version_three_database_is_upgraded_in_place(tmp_path):
    path = app_db.database_path(tmp_path)
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db:
        db.isolation_level = None
        db.execute("BEGIN")
        for migration in app_db.MIGRATIONS[:3]:
            migration(db, path.parent)
        db.execute("PRAGMA user_version = 3")
        db.execute("COMMIT")
    with closing(app_db.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (app_db.SCHEMA_VERSION,)
        assert "history_ids_lookup" in {row[1] for row in db.execute("PRAGMA index_list(history_ids)")}


def test_id_search_uses_the_index_not_a_per_item_probe(tmp_path):
    path = _seed(tmp_path)
    clause, parameters = upload_history._id_exists(("imdb",), ["TT0000007"])
    with closing(app_db.connect(path)) as db:
        plan = " ".join(str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN SELECT id FROM history_items WHERE {clause}", parameters))  # noqa: S608
    assert "history_ids_lookup" in plan
    assert "CORRELATED" not in plan


def test_search_by_id_matches_unpadded_and_hyphenless_forms(tmp_path):
    _seed(tmp_path)
    for term in ("tt0000007", "tt7", "imdb:tt0000007", "TT0000007"):
        page = upload_history.list_items(tmp_path, search=term)
        assert [item["name"] for item in page["items"]] == ["Fictional.Film.7"], term
        assert page["total"] == 1


def test_filtered_pages_stay_newest_first_with_id_tiebreak(tmp_path):
    _seed(tmp_path)
    page = upload_history.list_items(tmp_path, search="Fictional", limit=30)
    keys = [(item["finished_at"], item["id"]) for item in page["items"]]
    assert keys == sorted(keys, reverse=True)
    assert page["total"] == 30
    tracker_page = upload_history.list_items(tmp_path, tracker="fic", tracker_status="success", limit=30, offset=5)
    tracker_keys = [(item["finished_at"], item["id"]) for item in tracker_page["items"]]
    assert tracker_keys == sorted(tracker_keys, reverse=True)
    assert len(tracker_keys) == 25
    unfiltered = upload_history.list_items(tmp_path, limit=30)
    assert [item["id"] for item in unfiltered["items"]][5:] == [item["id"] for item in tracker_page["items"]]

"""Offline testy denních snapshotů čítačů listingů (bod 133)."""

import sqlite3

import pytest

from manager import listing_snapshots as snapshots


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.executescript(snapshots.SNAPSHOT_TABLE_SQL)
    yield connection
    connection.close()


def _listing(**overrides):
    raw = {"listing_id": 111, "state": "active", "views": 100,
           "num_favorers": 5}
    raw.update(overrides)
    return raw


def test_record_snapshot_idempotent_and_same_day_update(conn):
    first = snapshots.record_snapshot(
        conn, _listing(), snapshot_date="2026-12-23",
        captured_at="2026-12-23T08:00:00Z")
    again = snapshots.record_snapshot(
        conn, _listing(), snapshot_date="2026-12-23",
        captured_at="2026-12-23T09:00:00Z")
    newer = snapshots.record_snapshot(
        conn, _listing(views=120, num_favorers=None),
        snapshot_date="2026-12-23",
        captured_at="2026-12-23T20:00:00Z")
    stale = snapshots.record_snapshot(
        conn, _listing(views=90), snapshot_date="2026-12-23",
        captured_at="2026-12-23T10:00:00Z")

    assert first["status"] == "inserted"
    assert again["status"] == "unchanged"
    assert newer["status"] == "updated"
    # Neznámá hodnota známou nemaže a starší zachycení nepřepisuje.
    assert newer["snapshot"]["views"] == 120
    assert newer["snapshot"]["num_favorers"] == 5
    assert stale["status"] == "unchanged"
    rows = snapshots.list_snapshots(conn, 111)
    assert len(rows) == 1
    assert rows[0]["views"] == 120
    assert rows[0]["source"] == "etsy_api"


def test_record_snapshots_skips_non_active_and_invalid(conn):
    report = snapshots.record_snapshots(conn, [
        _listing(),
        _listing(listing_id=222, state="draft"),
        _listing(listing_id=333, views=-1),
        _listing(listing_id=444, views=None, num_favorers=None),
    ], snapshot_date="2026-12-23",
        captured_at="2026-12-23T08:00:00+01:00")

    assert report["inserted"] == 2
    assert report["skipped_non_active"] == 1
    assert report["skipped_invalid"] == 1
    assert report["errors"][0]["index"] == 2
    rows = snapshots.list_snapshots(conn)
    assert [row["etsy_listing_id"] for row in rows] == [111, 444]
    # Chybějící čítače zůstávají neznámé, ne nula.
    assert rows[1]["views"] is None
    assert rows[1]["num_favorers"] is None


def test_record_snapshot_rejects_non_active_and_bad_counters(conn):
    with pytest.raises(ValueError, match="jen pro active"):
        snapshots.record_snapshot(conn, _listing(state="inactive"))
    with pytest.raises(ValueError, match="views"):
        snapshots.record_snapshot(conn, _listing(views=1.5))
    with pytest.raises(ValueError, match="num_favorers"):
        snapshots.record_snapshot(conn, _listing(num_favorers=True))
    assert snapshots.list_snapshots(conn) == []


def test_increments_ok_reset_and_unknown(conn):
    days = [
        ("2026-12-20", 100, 5),
        ("2026-12-21", 130, 5),
        ("2026-12-22", 20, 9),      # views klesly -> reset
        ("2026-12-23", None, 9),    # chybějící views -> unknown
        ("2026-12-24", 40, None),   # chybějící favorers -> unknown
    ]
    for day, views, favorers in days:
        snapshots.record_snapshot(
            conn, _listing(views=views, num_favorers=favorers),
            snapshot_date=day, captured_at=f"{day}T08:00:00Z")

    increments = snapshots.snapshot_increments(conn, 111)
    assert len(increments) == 4
    assert increments[0]["status"] == "ok"
    assert increments[0]["views_increment"] == 30
    assert increments[0]["num_favorers_increment"] == 0
    assert increments[0]["days"] == 1
    assert increments[1]["views_status"] == "reset"
    assert increments[1]["views_increment"] is None
    assert increments[1]["num_favorers_increment"] == 4
    assert increments[1]["status"] == "reset"
    assert increments[2]["views_status"] == "unknown"
    assert increments[2]["views_increment"] is None
    assert increments[3]["views_status"] == "unknown"
    assert increments[3]["num_favorers_status"] == "unknown"
    assert increments[3]["num_favorers_increment"] is None


def test_increments_only_between_comparable_active_snapshots(conn):
    snapshots.record_snapshot(
        conn, _listing(views=100), snapshot_date="2026-12-20",
        captured_at="2026-12-20T08:00:00Z")
    # Ručně vložený neaktivní řádek (např. legacy data) řetěz přeruší:
    # přírůstek přes něj se nepočítá.
    conn.execute(
        "INSERT INTO listing_api_snapshots (etsy_listing_id, "
        "snapshot_date, captured_at, state, views, num_favorers, "
        "source) VALUES (111, '2026-12-21', '2026-12-21T08:00:00+00:00',"
        " 'draft', 150, 6, 'manual')")
    snapshots.record_snapshot(
        conn, _listing(views=200), snapshot_date="2026-12-22",
        captured_at="2026-12-22T08:00:00Z")
    snapshots.record_snapshot(
        conn, _listing(views=210), snapshot_date="2026-12-24",
        captured_at="2026-12-24T08:00:00Z")

    increments = snapshots.snapshot_increments(conn, 111)
    assert len(increments) == 1
    assert increments[0]["from_date"] == "2026-12-22"
    assert increments[0]["to_date"] == "2026-12-24"
    assert increments[0]["days"] == 2
    assert increments[0]["views_increment"] == 10


def test_missing_table_is_explicit_error():
    bare = sqlite3.connect(":memory:")
    with pytest.raises(snapshots.SnapshotTableMissingError,
                       match="migrace v14"):
        snapshots.record_snapshot(bare, _listing())
    with pytest.raises(snapshots.SnapshotTableMissingError):
        snapshots.list_snapshots(bare)
    bare.close()

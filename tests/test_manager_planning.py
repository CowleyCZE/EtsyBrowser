"""Offline testy experimentů, sezónnosti a marketingu (body 47–50)."""

import json

import pytest

from manager import db, planning


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    connection.execute(
        "INSERT INTO products (sku, name) VALUES ('SP-1', 'Obraz')")
    connection.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, title, price, "
        "currency, state) VALUES (1, 111, 'Obraz', 10, 'EUR', 'active')")
    connection.commit()
    yield connection
    connection.close()


def test_experiment_without_baseline_cannot_close(conn):
    exp_id = planning.create_experiment(
        conn, "Nový náhled zvýší prokliky", "Výměna hlavního náhledu",
        listing_id=1, starts_at="2026-12-12")
    with pytest.raises(ValueError, match="výchozího stavu"):
        planning.close_experiment(conn, exp_id, {"visits": 120}, "keep")
    # Po doplnění výchozího stavu uzavřít jde, delty se spočítají.
    planning.set_experiment_baseline(conn, exp_id, {"visits": 100,
                                                   "favorites": 5})
    result = planning.close_experiment(
        conn, exp_id, {"visits": 120, "favorites": 5}, "keep",
        conclusion="Návštěvnost vzrostla.")
    assert result["deltas"] == {"visits": 20, "favorites": 0}
    assert planning.list_experiments(conn, status="closed")[0]["decision"] == "keep"
    with pytest.raises(ValueError, match="uzavřený"):
        planning.close_experiment(conn, exp_id, {"visits": 1}, "revert")


def test_experiment_validation(conn):
    with pytest.raises(ValueError):
        planning.create_experiment(conn, "", "změna")
    with pytest.raises(ValueError):
        planning.create_experiment(conn, "hypotéza", "")
    with pytest.raises(ValueError):
        planning.create_experiment(conn, "hypotéza", "změna", listing_id=999)


def test_seasonal_calendar_differs_by_country(conn):
    first = planning.seed_seasonal_events(conn, 2027)
    second = planning.seed_seasonal_events(conn, 2027)
    assert first["created"] and second["created"] == []
    cz = {e["name"]: e for e in planning.seasonal_calendar(conn, "CZ", 2027)}
    gb = {e["name"]: e for e in planning.seasonal_calendar(conn, "GB", 2027)}
    us = {e["name"]: e for e in planning.seasonal_calendar(conn, "US", 2027)}
    # Vánoce: CZ Štědrý den, US 25. 12.; Den matek GB dřív než CZ.
    assert cz["Vánoce (Štědrý den)"]["event_date"] == "2027-12-24"
    assert us["Vánoce"]["event_date"] == "2027-12-25"
    gb_mothers = gb["Den matek (Mothering Sunday)"]["event_date"]
    assert gb_mothers < cz["Den matek"]["event_date"]
    # Zpětné termíny: výroba 45 dní a publikace 30 dní před Valentýnem.
    valentine = cz["Valentýn"]
    assert valentine["event_date"] == "2027-02-14"
    assert valentine["production_deadline"] == "2026-12-31"
    assert valentine["publish_deadline"] == "2027-01-15"
    assert valentine["info_type"] == "observation"


def test_content_plan_requires_listing(conn):
    campaign_id = planning.create_campaign(
        conn, "pinterest", name="Vánoční kampaň", listing_id=1, country="CZ")
    content_id = planning.plan_content(
        conn, listing_id=1, campaign_id=campaign_id, content_type="pin",
        planned_at="2026-12-15", text="Vánoční obraz")
    planned = planning.list_planned_content(conn, status="planned")
    assert planned[0]["id"] == content_id
    assert planned[0]["listing_id"] == 1
    assert planned[0]["channel"] == "pinterest"  # zděděno z kampaně
    with pytest.raises(ValueError, match="listing"):
        planning.plan_content(conn, listing_id=None, content_type="pin")
    with pytest.raises(ValueError, match="neexistuje"):
        planning.plan_content(conn, listing_id=999, content_type="pin")


def test_content_results_and_channel_report(conn):
    pin = planning.plan_content(conn, listing_id=1, content_type="pin",
                                channel="pinterest")
    post = planning.plan_content(conn, listing_id=1, content_type="post",
                                 channel="instagram")
    planning.mark_content_published(conn, pin, "2026-12-12")
    planning.record_content_results(
        conn, pin, source="pinterest_analytics", clicks=40, visits=25,
        orders_count=1, measured_at="2026-12-19")
    with pytest.raises(ValueError, match="zdroj"):
        planning.record_content_results(conn, post, source="", clicks=1)
    with pytest.raises(ValueError, match="záporná"):
        planning.record_content_results(conn, post, source="ručně", clicks=-1)
    report = {row["channel"]: row for row in planning.channel_report(conn)}
    assert report["pinterest"]["clicks"] == 40
    assert report["pinterest"]["conversion_rate"] == round(1 / 25, 4)
    # Bez měření zůstávají metriky neznámé, ne nula.
    assert report["instagram"]["clicks"] is None
    assert report["instagram"]["unmeasured"] == 1
    assert report["instagram"]["conversion_rate"] is None


def test_content_cannot_target_other_listing_than_campaign(conn):
    conn.execute(
        "INSERT INTO listings (product_id, title, price, currency, state) "
        "VALUES (1, 'Jiný obraz', 12, 'EUR', 'draft')")
    conn.commit()
    other_listing_id = conn.execute(
        "SELECT id FROM listings WHERE title = 'Jiný obraz'").fetchone()[0]
    campaign_id = planning.create_campaign(
        conn, "pinterest", name="Kampaň", listing_id=1)
    with pytest.raises(ValueError, match="jiný|navázaná"):
        planning.plan_content(
            conn, listing_id=other_listing_id, campaign_id=campaign_id,
            content_type="pin")
    assert planning.list_planned_content(conn) == []
    # Kampaň bez listingu obsah na konkrétní listing připouští.
    free_campaign = planning.create_campaign(conn, "instagram", name="Volná")
    content_id = planning.plan_content(
        conn, listing_id=other_listing_id, campaign_id=free_campaign,
        content_type="post")
    assert content_id


def test_second_results_write_merges_with_first(conn):
    pin = planning.plan_content(conn, listing_id=1, content_type="pin",
                                channel="pinterest")
    planning.record_content_results(
        conn, pin, source="pinterest_analytics", clicks=40, visits=25,
        measured_at="2026-12-19")
    merged = planning.record_content_results(
        conn, pin, source="etsy_stats", orders_count=2,
        measured_at="2026-12-26")
    assert merged["clicks"] == 40 and merged["visits"] == 25
    assert merged["orders_count"] == 2
    row = conn.execute(
        "SELECT clicks, visits, favorites, orders_count, results "
        "FROM content_items WHERE id = ?", (pin,)).fetchone()
    assert tuple(row[:4]) == (40, 25, None, 2)
    # JSON results odpovídá sloupcům, první měření se neztratilo.
    assert json.loads(row[4]) == {"clicks": 40, "visits": 25, "orders_count": 2}
    # Přepsání jedné metriky ostatní ponechá.
    planning.record_content_results(conn, pin, source="oprava", clicks=41)
    row = conn.execute(
        "SELECT clicks, visits, orders_count, results FROM content_items "
        "WHERE id = ?", (pin,)).fetchone()
    assert tuple(row[:3]) == (41, 25, 2)
    assert json.loads(row[3]) == {"clicks": 41, "visits": 25, "orders_count": 2}


def test_channel_conversion_only_from_items_with_both_metrics(conn):
    visits_only = planning.plan_content(
        conn, listing_id=1, content_type="pin", channel="pinterest")
    orders_only = planning.plan_content(
        conn, listing_id=1, content_type="pin", channel="pinterest")
    both = planning.plan_content(
        conn, listing_id=1, content_type="pin", channel="pinterest")
    planning.record_content_results(
        conn, visits_only, source="měření", visits=100)
    planning.record_content_results(
        conn, orders_only, source="měření", orders_count=5)
    planning.record_content_results(
        conn, both, source="měření", visits=50, orders_count=1)
    report = {row["channel"]: row for row in planning.channel_report(conn)}
    pin = report["pinterest"]
    # Součty nesou všechna měření, konverze jen položku s oběma metrikami
    # (1/50, ne 6/150 z promíchaných položek).
    assert pin["visits"] == 150 and pin["orders_count"] == 6
    assert pin["conversion_rate"] == round(1 / 50, 4)

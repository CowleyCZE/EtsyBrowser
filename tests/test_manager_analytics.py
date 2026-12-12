"""Offline testy analytiky (body 42–46) a potvrzených sazeb (bod 37)."""

import pytest

from manager import analytics, db, pricing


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


ORDERS = [{
    "receipt_id": 9001, "order_date": "2026-12-10", "currency": "EUR",
    "gross_amount": 20.0, "net_income": 16.0,
    "items": [{"etsy_listing_id": 111, "title": "Obraz", "quantity": 2,
               "unit_price": 10.0}],
}, {
    "receipt_id": 9002, "order_date": "2026-12-11", "currency": "EUR",
    "gross_amount": 10.0,  # net_income neznámé
    "items": [{"etsy_listing_id": 999, "title": "Cizí", "quantity": 1,
               "unit_price": 10.0}],
}]


def test_import_orders_idempotent(conn):
    first = analytics.import_orders(conn, ORDERS)
    second = analytics.import_orders(conn, ORDERS)
    assert first["orders_new"] == 2 and first["items_new"] == 2
    assert first["unresolved_items"] == 1
    assert second["orders_new"] == 0 and second["items_new"] == 0
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 2
    # Chybějící čistý příjem zůstává neznámý, ne nula.
    assert conn.execute(
        "SELECT net_income FROM orders WHERE etsy_receipt_id = 9002"
    ).fetchone()[0] is None


def test_import_orders_csv(conn, tmp_path):
    path = tmp_path / "orders.csv"
    path.write_text(
        "Order ID,Sale Date,Item Name,Quantity,Price,Order Value,Currency,"
        "Listing ID\n"
        "7001,12/10/2026,Obraz,1,10.00,10.00,EUR,111\n"
        "7001,12/10/2026,Obraz 2,1,5.00,10.00,EUR,111\n",
        encoding="utf-8")
    report = analytics.import_orders_csv(conn, path)
    analytics.import_orders_csv(conn, path)
    assert report["orders_new"] == 1 and report["items_new"] == 2
    assert conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 2
    assert conn.execute("SELECT order_date FROM orders").fetchone()[0] == "2026-12-10"


def test_import_traffic_idempotent_and_sources(conn):
    rows = [{"etsy_listing_id": 111, "period_start": "2026-12-07",
             "period_end": "2026-12-13", "visits": 200, "views": 260,
             "favorites": 5, "traffic_source": "etsy_search"},
            {"etsy_listing_id": 111, "period_start": "2026-12-07",
             "period_end": "2026-12-13", "visits": 50,
             "traffic_source": "direct"}]
    first = analytics.import_traffic(conn, rows, source="shop_manager")
    second = analytics.import_traffic(conn, rows, source="shop_manager")
    assert first["new"] == 2 and second["new"] == 0 and second["updated"] == 2
    row = conn.execute(
        "SELECT source, imported_at, views FROM traffic_analytics "
        "WHERE traffic_source = 'direct'").fetchone()
    assert row["source"] == "shop_manager" and row["imported_at"]
    assert row["views"] is None  # neznámé, ne nula
    with pytest.raises(ValueError):
        analytics.import_traffic(conn, rows, source="")


def _seed_kpi(conn):
    analytics.import_orders(conn, ORDERS)
    analytics.import_traffic(conn, [{
        "period_start": "2026-12-07", "period_end": "2026-12-13",
        "visits": 250, "views": 300, "favorites": 8}],
        source="shop_manager")
    conn.execute(
        "INSERT INTO prices_costs (cost_type, amount, currency, cost_date) "
        "VALUES ('advertising', 3.0, 'EUR', '2026-12-09')")
    conn.commit()


def test_kpi_dashboard_conversion_and_unknowns(conn):
    _seed_kpi(conn)
    kpi = analytics.kpi_dashboard(conn, "2026-12-07", "2026-12-13")
    assert kpi["visits"] == 250 and kpi["orders"] == 2
    assert kpi["conversion_rate"] == round(2 / 250, 4)
    assert kpi["revenue"] == {"EUR": 30.0}
    # Jedné objednávce chybí net_income -> čistý příspěvek neznámý.
    assert kpi["net_contribution"] == {"EUR": None}
    assert kpi["costs"] == {"EUR": 3.0}
    assert kpi["traffic_sources"] == ["shop_manager"]
    assert any("čistý příspěvek" in u for u in kpi["unknown"])


def test_kpi_without_traffic_conversion_unknown(conn):
    analytics.import_orders(conn, ORDERS)
    kpi = analytics.kpi_dashboard(conn, "2026-12-07", "2026-12-13")
    assert kpi["visits"] is None and kpi["conversion_rate"] is None


def test_weekly_report_and_diagnostics(conn):
    analytics.import_traffic(conn, [{
        "etsy_listing_id": 111, "period_start": "2026-12-07",
        "period_end": "2026-12-13", "visits": 300, "favorites": 4}],
        source="shop_manager")
    conn.execute(
        "INSERT INTO tasks (title, owner, priority) VALUES "
        "('Doplnit mockupy', 'Cowley', 'P1')")
    conn.commit()
    report = analytics.weekly_report(conn, "2026-12-07", "2026-12-13")
    for section in ("## KPI", "## Experimenty", "## Doporučení",
                    "## Diagnostika (hypotézy", "## Úkoly", "Doplnit mockupy"):
        assert section in report
    findings = analytics.diagnostics(conn, "2026-12-07", "2026-12-13")
    rules = {f["rule"] for f in findings}
    assert "návštěvnost bez objednávek" in rules
    assert "listing s návštěvností bez prodeje" in rules
    assert all(f["info_type"] == "hypothesis" for f in findings)


def test_analytics_gui(conn, tmp_path, monkeypatch):
    _seed_kpi(conn)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    from fastapi.testclient import TestClient

    from gui.app import app
    client = TestClient(app, base_url="http://127.0.0.1:8080")
    response = client.get("/manager/analytics",
                          params={"period_start": "2026-12-07",
                                  "period_end": "2026-12-13"})
    assert response.status_code == 200
    assert "KPI dashboard" in response.text and "250" in response.text


def test_seed_confirmed_fee_rates_cz_idempotent_and_calculation(conn):
    first = pricing.seed_confirmed_fee_rates_cz(conn)
    second = pricing.seed_confirmed_fee_rates_cz(conn)
    assert first == {"inserted": 5, "skipped_existing": 0}
    assert second == {"inserted": 0, "skipped_existing": 5}
    rates = pricing.get_fee_rates(conn, country="CZ", currency="EUR",
                                  on_date="2026-12-12")
    assert rates["listing"]["fixed_amount"] == 0.20
    assert rates["listing"]["currency"] == "USD"
    assert rates["regulatory"]["rate_percent"] == 0.0
    # Bez kurzu USD->EUR se nepočítá, kurz se nevymýšlí.
    with pytest.raises(pricing.MissingFeeRateError):
        pricing.calculate(conn, price=10.0, country="CZ", currency="EUR",
                          on_date="2026-12-12")
    result = pricing.calculate(conn, price=10.0, country="CZ", currency="EUR",
                               on_date="2026-12-12",
                               fx_rates={"USD": 0.90})
    # listing 0,18; transakční 0,65; platební 0,70; regulatorní 0;
    # DPH 21 % z 1,53 = 0,32; celkem 1,85; příspěvek 8,15.
    assert result["fees"] == {"listing": 0.18, "transaction": 0.65,
                              "payment_processing": 0.70, "regulatory": 0.0,
                              "vat_on_fees": 0.32}
    assert result["total_fees"] == 1.85
    assert result["net_contribution"] == 8.15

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
        "period_end": "2026-12-13", "visits": 300, "favorites": 4,
            "orders_count": 0}],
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
    assert first["inserted"] == 5 and first["skipped_existing"] == 0
    assert second["inserted"] == 0 and second["skipped_existing"] == 5
    assert first["conflicts"] == second["conflicts"] == []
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


# --- Opravy: celek vs. rozpad, NULL metriky, import položek, diagnostika ---

def test_kpi_celek_a_rozpad_se_nescitaji(conn):
    analytics.import_orders(conn, ORDERS)
    analytics.import_traffic(conn, [
        {"period_start": "2026-12-07", "period_end": "2026-12-13",
         "visits": 250, "views": 300, "favorites": 8},  # celek obchodu
        {"etsy_listing_id": 111, "period_start": "2026-12-07",
         "period_end": "2026-12-13", "visits": 200, "views": 240,
         "favorites": 6}],  # rozpad po listingu
        source="shop_manager")
    kpi = analytics.kpi_dashboard(conn, "2026-12-07", "2026-12-13")
    # Celek je kanonický, rozpad se k němu nepřičítá. Nesouhlasící
    # rozpad se ale označí jako neúplný.
    assert kpi["visits"] == 250 and kpi["views"] == 300
    assert kpi["conversion_rate"] == round(2 / 250, 4)
    assert kpi["traffic_incomplete"] is True
    assert any("rozpad views" in u for u in kpi["unknown"])


def test_kpi_rozpad_bez_celku_se_scita(conn):
    analytics.import_orders(conn, ORDERS)
    analytics.import_traffic(conn, [
        {"etsy_listing_id": 111, "period_start": "2026-12-07",
         "period_end": "2026-12-13", "visits": 200, "views": 240,
         "favorites": 6, "traffic_source": "etsy_search"},
        {"etsy_listing_id": 111, "period_start": "2026-12-07",
         "period_end": "2026-12-13", "visits": 50, "views": 60,
         "favorites": 2, "traffic_source": "direct"}],
        source="shop_manager")
    kpi = analytics.kpi_dashboard(conn, "2026-12-07", "2026-12-13")
    assert kpi["visits"] == 250 and kpi["views"] == 300
    assert kpi["conversion_rate"] == round(2 / 250, 4)
    assert kpi["traffic_incomplete"] is False


def test_kpi_null_metrika_je_neuplny_soucet(conn):
    conn.execute("INSERT INTO products (sku, name) VALUES ('SP-2', 'Druhý')")
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, title, price, "
        "currency, state) VALUES (2, 222, 'Druhý', 10, 'EUR', 'active')")
    conn.commit()
    analytics.import_traffic(conn, [
        {"etsy_listing_id": 111, "period_start": "2026-12-07",
         "period_end": "2026-12-13", "visits": 100, "favorites": 1},
        {"etsy_listing_id": 222, "period_start": "2026-12-07",
         "period_end": "2026-12-13", "visits": 50, "views": 60,
         "favorites": 2}],
        source="shop_manager")
    kpi = analytics.kpi_dashboard(conn, "2026-12-07", "2026-12-13")
    assert kpi["visits"] == 150 and kpi["favorites"] == 3
    # Views chybí u jednoho listingu: 60 by byl zkreslený součet.
    assert kpi["views"] is None
    assert kpi["traffic_incomplete"] is True
    assert any("views" in u and "neúplný" in u for u in kpi["unknown"])


def test_diagnostika_paruje_pres_listings_id(conn):
    # Dva listingy bez etsy_listing_id; prodaný je jen první z nich.
    for sku in ("SP-A", "SP-B"):
        cursor = conn.execute(
            "INSERT INTO products (sku, name) VALUES (?, ?)", (sku, sku))
        cursor = conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title, price, "
            "currency, state) VALUES (?, NULL, ?, 10, 'EUR', 'active')",
            (cursor.lastrowid, sku))
        listing_id = cursor.lastrowid
        conn.execute(
            "INSERT INTO traffic_analytics (listing_id, period_start, "
            "period_end, visits, traffic_source, source) "
            "VALUES (?, '2026-12-07', '2026-12-13', 300, '', 'test')",
            (listing_id,))
        if sku == "SP-A":
            sold_listing_id = listing_id
    cursor = conn.execute(
        "INSERT INTO orders (etsy_receipt_id, order_date, currency) "
        "VALUES (9200, '2026-12-10', 'EUR')")
    conn.execute(
        "INSERT INTO order_items (order_id, listing_id, quantity, unit_price) "
        "VALUES (?, ?, 1, 10)", (cursor.lastrowid, sold_listing_id))
    conn.commit()
    findings = analytics.diagnostics(conn, "2026-12-07", "2026-12-13")
    bez_prodeje = [f for f in findings
                   if f["rule"] == "listing s návštěvností bez prodeje"]
    # Jen SP-B: prodej SP-A se nesmí připsat oběma přes NULL etsy id.
    assert len(bez_prodeje) == 1
    assert "SP-B" in bez_prodeje[0]["observation"]


def test_import_stejnych_polozek_a_validace(conn):
    item = {"etsy_listing_id": 111, "title": "Obraz", "quantity": 1,
            "unit_price": 10.0}
    order = {"receipt_id": 9100, "order_date": "2026-12-10",
             "currency": "EUR", "items": [dict(item), dict(item)]}
    first = analytics.import_orders(conn, [order])
    second = analytics.import_orders(conn, [order])
    # Dvě stejné položky zůstanou dvě (rozliší je index), reimport
    # nevytvoří další.
    assert first["items_new"] == 2 and second["items_new"] == 0
    assert conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 2

    report = analytics.import_orders(conn, [{
        "receipt_id": 9101, "order_date": "2026-12-10", "currency": "EUR",
        "items": [
            {"title": "Nulové množství", "quantity": 0, "unit_price": 5},
            {"title": "Zlomkové množství", "quantity": 1.5, "unit_price": 5},
            {"title": "Záporná cena", "quantity": 1, "unit_price": -5},
            {"title": "Záporná sleva", "quantity": 1, "unit_price": 5,
             "discount": -1},
            {"title": "Platná", "quantity": 2, "unit_price": 5},
        ]}])
    assert report["items_skipped"] == 4 and report["items_new"] == 1

    # Nevalidní datum objednávku přeskočí, neuloží se jako text.
    report = analytics.import_orders(conn, [{
        "receipt_id": 9102, "order_date": "32.13.2026", "currency": "EUR",
        "items": []}])
    assert report["skipped"] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM orders WHERE etsy_receipt_id = 9102"
    ).fetchone()[0] == 0


def _snapshot_rows():
    period = {"period_start": "2026-11-23", "period_end": "2026-12-22"}
    return [
        {**period, "dimension": "shop_total", "visits": 7, "views": 6,
         "favorites": 0, "orders_count": 0, "revenue_amount": 0,
         "revenue_currency": "EUR", "conversion_rate": "0%"},
        {**period, "dimension": "traffic_source",
         "traffic_source": "Etsy app and pages", "visits": 1},
        {**period, "dimension": "traffic_source",
         "traffic_source": "Etsy Search", "visits": 0},
        {**period, "dimension": "traffic_source",
         "traffic_source": "Etsy marketing and SEO", "visits": 3},
        {**period, "dimension": "traffic_source",
         "traffic_source": "Direct and referral traffic", "visits": 3},
        {**period, "dimension": "listing", "etsy_listing_id": 111,
         "listing_title": "Obraz", "listing_state": "active",
         "views": 3, "favorites": 0, "orders_count": 0,
         "revenue_amount": 0, "revenue_currency": "EUR"},
        {**period, "dimension": "listing",
         "listing_title": "Neuschwanstein Castle Art Print",
         "listing_state": "expired", "views": 3, "favorites": 0,
         "orders_count": 0, "revenue_amount": 0,
         "revenue_currency": "EUR"},
    ]


def test_snapshot_stats_dimense_se_nescitaji_a_import_je_idempotentni(conn):
    rows = _snapshot_rows()
    first = analytics.import_traffic(
        conn, rows, source="shop_manager_stats_snapshot")
    second = analytics.import_traffic(
        conn, rows, source="shop_manager_stats_snapshot")
    assert first == {"new": 7, "updated": 0, "skipped": 0,
                     "unresolved": 1}
    assert second == {"new": 0, "updated": 7, "skipped": 0,
                      "unresolved": 1}
    assert conn.execute(
        "SELECT COUNT(*) FROM traffic_analytics").fetchone()[0] == 7

    kpi = analytics.kpi_dashboard(conn, "2026-11-23", "2026-12-22")
    assert kpi["exact_snapshot"] is True
    assert kpi["visits"] == 7 and kpi["views"] == 6
    assert kpi["favorites"] == 0 and kpi["orders"] == 0
    assert kpi["orders_known"] is True
    assert kpi["conversion_rate"] == 0
    assert kpi["views_per_visit"] == round(6 / 7, 4)
    assert kpi["revenue"] == {"EUR": 0.0}
    assert kpi["traffic_incomplete"] is False
    assert {item["traffic_source"]: item["visits"]
            for item in kpi["traffic_source_breakdown"]} == {
                "etsy_app_and_pages": 1,
                "etsy_search": 0,
                "etsy_marketing_and_seo": 3,
                "direct_and_referral": 3,
            }
    expired = [item for item in kpi["listings"]
               if item["state"] == "expired"]
    assert len(expired) == 1 and expired[0]["views"] == 3
    assert expired[0]["listing_id"] is None

    report = analytics.weekly_report(conn, "2026-11-23", "2026-12-22")
    assert "| Visits | 7 |" in report
    assert "## Zdroje návštěvnosti" in report
    assert "Neuschwanstein Castle Art Print" in report
    assert "chybí data návštěvnosti" not in report


def test_presny_snapshot_ma_prednost_pred_kratsim_obdobim(conn):
    analytics.import_traffic(
        conn, _snapshot_rows(), source="shop_manager_stats_snapshot")
    analytics.import_traffic(conn, [
        {"period_start": "2024-01-01", "period_end": "2026-12-22",
         "dimension": "shop_total", "visits": 62, "views": 59,
         "favorites": 0, "orders_count": 3, "revenue_amount": 13.90,
         "revenue_currency": "EUR"},
        {"period_start": "2024-01-01", "period_end": "2026-12-22",
         "dimension": "traffic_source", "traffic_source": "Etsy Search",
         "visits": 9},
        {"period_start": "2024-01-01", "period_end": "2026-12-22",
         "dimension": "search_term", "traffic_source": "Etsy Search",
         "search_term": "dunrobin castle", "visits": 2},
        {"period_start": "2024-01-01", "period_end": "2026-12-22",
         "dimension": "listing", "etsy_listing_id": 111,
         "listing_title": "Obraz", "listing_state": "active",
         "views": 36, "favorites": 0, "orders_count": 1,
         "revenue_amount": 5.50, "revenue_currency": "EUR"},
    ], source="shop_manager_stats_snapshot")

    all_time = analytics.kpi_dashboard(conn, "2024-01-01", "2026-12-22")
    assert all_time["visits"] == 62 and all_time["views"] == 59
    assert all_time["orders"] == 3
    assert all_time["revenue"] == {"EUR": 13.9}
    assert all_time["search_terms"] == [{
        "traffic_source": "etsy_search",
        "search_term": "dunrobin castle", "visits": 2}]
    # Kratší období se z all-time snapshotu nedopočítává ani se k němu
    # nepřičítá; přesný last-30-days snapshot zůstává samostatný.
    last_30 = analytics.kpi_dashboard(conn, "2026-11-23", "2026-12-22")
    assert last_30["visits"] == 7 and last_30["orders"] == 0


def test_snapshot_csv_aliasy_a_validace(conn, tmp_path):
    path = tmp_path / "snapshot.csv"
    path.write_text(
        "period_start,period_end,dimension,listing,state,views,"
        "favorites,orders,revenue,currency,search term,visits\n"
        "2026-12-01,2026-12-07,listing,Obraz,active,10,2,1,5.50,EUR,,"
        "\n"
        "2026-12-01,2026-12-07,search_term,,,,,,,,dunrobin castle,2\n"
        "2026-12-01,2026-12-07,listing,Chybný,active,-1,0,0,0,EUR,,\n",
        encoding="utf-8")
    report = analytics.import_traffic_csv(
        conn, path, source="shop_manager_stats_snapshot")
    assert report["new"] == 2 and report["skipped"] == 1
    assert report["unresolved"] == 1
    kpi = analytics.kpi_dashboard(conn, "2026-12-01", "2026-12-07")
    assert kpi["views"] == 10 and kpi["favorites"] == 2
    assert kpi["search_terms"][0]["search_term"] == "dunrobin castle"


def test_sirsi_dashboard_nezdvoji_all_time_a_last_30_snapshot(conn):
    analytics.import_traffic(
        conn, _snapshot_rows(), source="shop_manager_stats_snapshot")
    analytics.import_traffic(conn, [{
        "period_start": "2024-01-01", "period_end": "2026-12-22",
        "dimension": "shop_total", "visits": 62, "views": 59,
        "favorites": 0, "orders_count": 3, "revenue_amount": 13.90,
        "revenue_currency": "EUR",
    }], source="shop_manager_stats_snapshot")
    kpi = analytics.kpi_dashboard(conn, "2024-01-01", "2026-12-31")
    assert kpi["visits"] == 62 and kpi["views"] == 59
    assert kpi["traffic_incomplete"] is True


def test_mcp_import_navstevnosti_migruje_starsi_databazi(tmp_path,
                                                         monkeypatch):
    """Regrese bodu 123: notebook po aktualizaci zůstal na schématu v9
    a MCP import spadl na chybějícím sloupci dimension. Zápis přes
    MCP musí nejdřív aplikovat čekající migrace jako GUI import."""
    path = tmp_path / "manager.db"
    db.migrate(path, migrations=db.MIGRATIONS[:9])
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    from mcp_server import service_layer

    result = service_layer.call_tool(
        "manager_analytics_import_traffic",
        {"records": [{
            "period_start": "2026-11-23", "period_end": "2026-12-22",
            "dimension": "shop_total", "visits": 7, "views": 6,
            "favorites": 0, "orders_count": 0, "revenue_amount": 0,
            "revenue_currency": "EUR",
        }], "source": "shop_manager_stats_snapshot"})
    assert result.ok, result.error
    assert result.data["new"] == 1
    conn = db.connect(path)
    try:
        assert db.current_version(conn) == 15
        assert conn.execute(
            "SELECT visits FROM traffic_analytics").fetchone()[0] == 7
    finally:
        conn.close()

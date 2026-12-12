"""Offline testy cen a ziskovosti (Etapa 3, body 38–41).

Sazby v testech jsou ZJEVNĚ FIKTIVNÍ — skutečné sazby Etsy
potvrdí a zapíše majitel v manuálním bodu 37.
"""

import pytest

from manager import audit, db, pricing


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def _fiktivni_sazby(conn):
    """Fiktivní sazby jen pro testy (nejsou to sazby Etsy)."""
    spolecne = dict(country="CZ", currency="EUR", valid_from="2026-01-01",
                    source="FIKTIVNÍ testovací sazba")
    pricing.add_fee_rate(conn, fee_type="listing", fixed_amount=0.20, **spolecne)
    pricing.add_fee_rate(conn, fee_type="transaction", rate_percent=10, **spolecne)
    pricing.add_fee_rate(conn, fee_type="payment_processing", rate_percent=5,
                         fixed_amount=0.30, **spolecne)
    pricing.add_fee_rate(conn, fee_type="regulatory", rate_percent=0, **spolecne)
    pricing.add_fee_rate(conn, fee_type="vat_on_fees", rate_percent=20, **spolecne)


def _produkt_a_listing(conn, price=10.0):
    cursor = conn.execute(
        "INSERT INTO products (sku, name) VALUES ('SP-TEST-1-S', 'Test')")
    product_id = cursor.lastrowid
    cursor = conn.execute(
        "INSERT INTO listings (product_id, price, currency) VALUES (?, ?, 'EUR')",
        (product_id, price))
    conn.commit()
    return product_id, cursor.lastrowid


# Bod 38: bez potvrzených sazeb se nepočítá
def test_bez_sazeb_kalkulace_odmitne(conn):
    with pytest.raises(pricing.MissingFeeRateError) as exc:
        pricing.calculate(conn, price=10, country="CZ")
    assert set(exc.value.missing) == set(pricing.FEE_TYPES)
    # Částečné sazby nestačí — chybějící není nula.
    pricing.add_fee_rate(conn, fee_type="listing", country="CZ",
                         fixed_amount=0.20, valid_from="2026-01-01",
                         source="FIKTIVNÍ testovací sazba")
    with pytest.raises(pricing.MissingFeeRateError):
        pricing.calculate(conn, price=10, country="CZ")


def test_sazba_vyzaduje_zdroj_datum_a_zemi(conn):
    with pytest.raises(ValueError):
        pricing.add_fee_rate(conn, fee_type="listing", country="CZ",
                             fixed_amount=0.2, valid_from="2026-01-01",
                             source="")
    with pytest.raises(ValueError):
        pricing.add_fee_rate(conn, fee_type="listing", country="",
                             fixed_amount=0.2, valid_from="2026-01-01",
                             source="zdroj")
    with pytest.raises(ValueError):
        pricing.add_fee_rate(conn, fee_type="listing", country="CZ",
                             valid_from="2026-01-01", source="zdroj")


def test_kalkulace_rucni_prepocet(conn):
    _fiktivni_sazby(conn)
    result = pricing.calculate(conn, price=10, country="CZ", costs=1.60)
    # Ručně: listing 0,20; transakční 10 % = 1,00; platební 5 % + 0,30
    # = 0,80; regulatorní 0; mezisoučet 2,00; DPH 20 % = 0,40;
    # poplatky celkem 2,40; čistý příspěvek 10 − 2,40 − 1,60 = 6,00.
    assert result["fees"] == {"listing": 0.20, "transaction": 1.00,
                              "payment_processing": 0.80, "regulatory": 0.0,
                              "vat_on_fees": 0.40}
    assert result["total_fees"] == 2.40
    assert result["net_contribution"] == 6.00
    assert result["rates_used"]["transaction"]["source"].startswith("FIKTIVNÍ")


def test_zmena_sazby_bez_zasahu_do_kodu(conn):
    _fiktivni_sazby(conn)
    pricing.add_fee_rate(conn, fee_type="transaction", country="CZ",
                         rate_percent=20, valid_from="2026-06-01",
                         source="FIKTIVNÍ novější sazba")
    stara = pricing.calculate(conn, price=10, country="CZ",
                              on_date="2026-03-01")
    nova = pricing.calculate(conn, price=10, country="CZ",
                             on_date="2026-07-01")
    assert stara["fees"]["transaction"] == 1.00
    assert nova["fees"]["transaction"] == 2.00


# Bod 39: evidence nákladů
def test_naklady_vcetne_opakovanych_se_projevi_v_prispevku(conn):
    _fiktivni_sazby(conn)
    product_id, listing_id = _produkt_a_listing(conn)
    pricing.add_cost(conn, product_id=product_id, cost_type="license",
                     amount=1.00, source="doklad")
    pricing.add_cost(conn, product_id=product_id, cost_type="software",
                     amount=0.50, is_recurring=True,
                     recurrence_period="monthly")
    pricing.add_cost(conn, listing_id=listing_id, cost_type="advertising",
                     amount=0.10)
    with pytest.raises(ValueError):
        pricing.add_cost(conn, product_id=product_id, cost_type="software",
                         amount=1, is_recurring=True)  # bez období
    totals = pricing.total_costs(conn, product_id=product_id,
                                 recurring_periods=2)
    assert totals["one_off"] == 1.00
    assert totals["recurring_per_period"] == 0.50
    assert totals["total"] == 2.00
    result = pricing.calculate_for_listing(conn, listing_id, country="CZ")
    # Náklady 1,00 + 0,50 + 0,10 = 1,60 → příspěvek 10 − 2,40 − 1,60.
    assert result["costs"] == 1.60
    assert result["net_contribution"] == 6.00


# Bod 40: simulace ceny a slevy
def test_simulace_slevy_s_predpoklady_a_neznamymi(conn):
    _fiktivni_sazby(conn)
    sim = pricing.simulate_price_change(conn, price=10, country="CZ",
                                        discount_percent=20)
    # Sleva 20 %: hrubá 8,00; poplatky 0,20+0,80+0,70+0 = 1,70;
    # DPH 0,34; celkem 2,04; příspěvek 5,96; delta −1,64.
    assert sim["simulated"]["gross"] == 8.00
    assert sim["simulated"]["total_fees"] == 2.04
    assert sim["simulated"]["net_contribution"] == 5.96
    assert sim["net_delta"] == -1.64
    assert sim["assumptions"] and sim["unknowns"]
    assert any("Elasticita" in u for u in sim["unknowns"])


# Bod 41: tržní vs. interní cena + brána změny ceny
def test_trzni_reference_ma_vzorek_a_interni_cena_je_oddlena(conn):
    _fiktivni_sazby(conn)
    cursor = conn.execute(
        "INSERT INTO competitors (shop_name) VALUES ('Konkurent')")
    competitor_id = cursor.lastrowid
    for price in (5.0, 8.0, 10.0, 12.0, 20.0):
        conn.execute(
            "INSERT INTO competitor_listings (competitor_id, price, currency, "
            "snapshot_at) VALUES (?, ?, 'EUR', '2026-12-01')",
            (competitor_id, price))
    conn.commit()
    result = pricing.price_recommendation(
        conn, country="CZ", costs=0, target_margin_percent=30,
        market_recommended_price=9.0,
        market_note="40. percentil sad (fiktivní test)")
    market = result["market_reference"]
    assert market["sample_size"] == 5
    assert market["median"] == 10.00
    internal = result["internal_recommendation"]
    # Interní cena je výpočet z marže, ne medián trhu.
    assert internal["recommended_price"] != market["median"]
    assert "ne tržní průměr" in internal["label"]
    assert result["market_research_recommendation"]["price"] == 9.0


def test_brana_zmeny_ceny_bez_schvaleni_nic_nemeni(conn):
    _fiktivni_sazby(conn)
    _, listing_id = _produkt_a_listing(conn)
    proposal = pricing.propose_price(conn, listing_id=listing_id,
                                     new_price=12.0, country="CZ")
    # Návrh sám cenu nemění a čeká na schválení.
    assert pricing._listing_row(conn, listing_id)["price"] == 10.0
    with pytest.raises(PermissionError):
        pricing.apply_price_change(conn, listing_id=listing_id,
                                   approval_id=proposal["approval_id"])
    assert pricing._listing_row(conn, listing_id)["price"] == 10.0
    audit.decide_approval(conn, proposal["approval_id"], decision="approved")
    applied = pricing.apply_price_change(
        conn, listing_id=listing_id, approval_id=proposal["approval_id"])
    assert applied["new_price"] == 12.0
    assert applied["applied_to_etsy"] is False  # jen lokální evidence
    assert pricing._listing_row(conn, listing_id)["price"] == 12.0
    # Schválení nelze použít podruhé; stopa je v change_log.
    with pytest.raises(PermissionError):
        pricing.apply_price_change(conn, listing_id=listing_id,
                                   approval_id=proposal["approval_id"])
    log = conn.execute(
        "SELECT reason FROM change_log WHERE field = 'price'").fetchall()
    assert len(log) == 1 and "na Etsy neprovedeno" in log[0][0]

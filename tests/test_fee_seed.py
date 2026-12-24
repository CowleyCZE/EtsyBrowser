"""Bod 132: bezpečný seed potvrzených CZ/EUR poplatků."""

import pytest

from manager import db, pricing


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def test_seed_dry_run_idempotence_audit_a_kalkulace(conn):
    plan = pricing.seed_confirmed_fee_rates_cz(conn, dry_run=True)
    assert plan["ready"] is True
    assert plan["would_insert"] == 5
    assert plan["inserted"] == 0
    assert conn.execute("SELECT COUNT(*) FROM fee_rates").fetchone()[0] == 0

    first = pricing.seed_confirmed_fee_rates_cz(conn, actor="owner")
    second = pricing.seed_confirmed_fee_rates_cz(conn, actor="owner")
    assert first["inserted"] == 5
    assert second["inserted"] == 0
    assert second["skipped_existing"] == 5
    assert conn.execute("SELECT COUNT(*) FROM fee_rates").fetchone()[0] == 5
    audits = conn.execute(
        "SELECT actor, field FROM change_log "
        "WHERE entity_type = 'fee_rates' ORDER BY id").fetchall()
    assert len(audits) == 5
    assert {row[0] for row in audits} == {"owner"}
    assert {row[1] for row in audits} == {"seed_confirmed_cz"}

    result = pricing.calculate(
        conn, price=7.90, country="CZ", currency="EUR",
        fx_rates={"USD": 0.90})
    assert result["rates_used"]["listing"]["fixed_amount"] == 0.20
    assert result["rates_used"]["listing"]["currency"] == "USD"
    assert result["rates_used"]["transaction"]["rate_percent"] == 6.5
    assert result["rates_used"]["payment_processing"]["rate_percent"] == 4.0
    assert result["rates_used"]["payment_processing"]["fixed_amount"] == 0.30
    assert result["rates_used"]["regulatory"]["rate_percent"] == 0.0
    assert result["rates_used"]["vat_on_fees"]["rate_percent"] == 21.0
    recommendation = pricing.price_recommendation(
        conn, country="CZ", currency="EUR", fx_rates={"USD": 0.90})
    assert recommendation["internal_recommendation"]["recommended_price"] > 0


def test_seed_konflikt_nic_neprepise_ani_castecne_nevlozi(conn):
    pricing.add_fee_rate(
        conn, fee_type="transaction", country="CZ", currency="EUR",
        rate_percent=9.9, valid_from="2026-12-01",
        source="ruční úprava majitele")
    plan = pricing.seed_confirmed_fee_rates_cz(conn, dry_run=True)
    assert plan["ready"] is False
    assert [item["fee_type"] for item in plan["conflicts"]] == ["transaction"]

    result = pricing.seed_confirmed_fee_rates_cz(conn)
    assert result["inserted"] == 0
    assert result["would_insert"] == 0
    rows = conn.execute(
        "SELECT fee_type, rate_percent, source FROM fee_rates").fetchall()
    assert len(rows) == 1
    assert rows[0]["rate_percent"] == 9.9
    assert rows[0]["source"] == "ruční úprava majitele"


def test_seed_shodne_hodnoty_z_jineho_zdroje_ponechava(conn):
    pricing.add_fee_rate(
        conn, fee_type="transaction", country="CZ", currency="EUR",
        rate_percent=6.5, valid_from="2026-12-01", source="jiný doklad")
    result = pricing.seed_confirmed_fee_rates_cz(conn)
    assert result["inserted"] == 4
    assert result["skipped_existing"] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM fee_rates WHERE fee_type = 'transaction'"
    ).fetchone()[0] == 1

"""Offline testy schvalování a auditu řídicí vrstvy (bod 27)."""

import pytest

from manager import audit, db


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def test_schvaleni_zapise_approvals_i_change_log(conn):
    approval_id = audit.request_approval(
        conn, approval_type="production", entity_type="product_ideas", entity_id=7,
        requested_by="ai", note="Skóre 84, výroba bundle.")
    assert not audit.has_approval(
        conn, approval_type="production", entity_type="product_ideas", entity_id=7)

    audit.decide_approval(conn, approval_id, decision="approved",
                          decided_by="owner", note="Souhlasím.")
    assert audit.has_approval(
        conn, approval_type="production", entity_type="product_ideas", entity_id=7)

    row = conn.execute(
        "SELECT decision, decided_by, decided_at FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()
    assert row[0] == "approved" and row[1] == "owner" and row[2] is not None
    log = conn.execute(
        "SELECT field, old_value, new_value, reason, approval_id FROM change_log "
        "ORDER BY id").fetchall()
    assert [tuple(r) for r in log] == [
        ("approval_requested", None, "production", "Skóre 84, výroba bundle.", approval_id),
        ("approval_decision", "pending", "approved", "Souhlasím.", approval_id),
    ]


def test_zamitnuti_a_opakovane_rozhodnuti(conn):
    approval_id = audit.request_approval(
        conn, approval_type="deletion", entity_type="products", entity_id=3)
    audit.decide_approval(conn, approval_id, decision="rejected", note="Nechat.")
    assert not audit.has_approval(
        conn, approval_type="deletion", entity_type="products", entity_id=3)
    with pytest.raises(ValueError):
        audit.decide_approval(conn, approval_id, decision="approved")


def test_neplatne_vstupy_a_primy_audit(conn):
    with pytest.raises(ValueError):
        audit.request_approval(conn, approval_type="neznamy",
                               entity_type="products", entity_id=1)
    with pytest.raises(ValueError):
        audit.decide_approval(conn, 999, decision="approved")
    log_id = audit.log_change(
        conn, actor="owner", entity_type="listings", entity_id=5, field="price",
        old_value=5.9, new_value=7.5, reason="Test ceny po schválení.")
    row = conn.execute(
        "SELECT actor, field, old_value, new_value, reason FROM change_log WHERE id = ?",
        (log_id,)).fetchone()
    assert tuple(row) == ("owner", "price", "5.9", "7.5", "Test ceny po schválení.")

"""Schvalovací brány a auditní log řídicí vrstvy (bod 27).

Každé schválení a každá významná změna se zapisuje s důvodem:
rozhodnutí v approvals, stopa v change_log. Kódová cesta k obchodní
akci (výroba, publikace, změna ceny, mazání) má před akcí ověřit
has_approval(); bez schválení majitele akci odmítne
(docs/navrh-ridici-vrstvy.md, kapitola 3).
"""

from __future__ import annotations

import sqlite3

APPROVAL_TYPES = ("production", "publication", "price_change", "deletion")


def log_change(conn: sqlite3.Connection, *, actor: str, entity_type: str, entity_id: int,
               field: str | None = None, old_value=None, new_value=None,
               reason: str | None = None, approval_id: int | None = None) -> int:
    """Zapíše záznam do change_log a vrátí jeho id."""
    cursor = conn.execute(
        "INSERT INTO change_log (actor, entity_type, entity_id, field, old_value, "
        "new_value, reason, approval_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (actor, entity_type, entity_id, field,
         None if old_value is None else str(old_value),
         None if new_value is None else str(new_value),
         reason, approval_id))
    conn.commit()
    return cursor.lastrowid


def request_approval(conn: sqlite3.Connection, *, approval_type: str, entity_type: str,
                     entity_id: int, requested_by: str = "ai",
                     note: str | None = None) -> int:
    """Založí čekající žádost o schválení a zapíše ji do auditu."""
    if approval_type not in APPROVAL_TYPES:
        raise ValueError(f"Neznámý typ schválení: {approval_type}")
    cursor = conn.execute(
        "INSERT INTO approvals (approval_type, entity_type, entity_id, requested_by, note) "
        "VALUES (?, ?, ?, ?, ?)",
        (approval_type, entity_type, entity_id, requested_by, note))
    approval_id = cursor.lastrowid
    conn.commit()
    log_change(conn, actor=requested_by, entity_type=entity_type, entity_id=entity_id,
               field="approval_requested", new_value=approval_type,
               reason=note, approval_id=approval_id)
    return approval_id


def decide_approval(conn: sqlite3.Connection, approval_id: int, *, decision: str,
                    decided_by: str = "owner", note: str | None = None) -> None:
    """Rozhodne o čekajícím schválení (approved/rejected) a zapíše audit."""
    if decision not in ("approved", "rejected"):
        raise ValueError(f"Neplatné rozhodnutí: {decision}")
    row = conn.execute(
        "SELECT approval_type, entity_type, entity_id, decision FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()
    if row is None:
        raise ValueError(f"Schválení {approval_id} neexistuje.")
    if row[3] != "pending":
        raise ValueError(f"Schválení {approval_id} už bylo rozhodnuto ({row[3]}).")
    conn.execute(
        "UPDATE approvals SET decision = ?, decided_by = ?, decided_at = datetime('now'), "
        "note = COALESCE(?, note) WHERE id = ?",
        (decision, decided_by, note, approval_id))
    conn.commit()
    log_change(conn, actor=decided_by, entity_type=row[1], entity_id=row[2],
               field="approval_decision", old_value="pending", new_value=decision,
               reason=note or row[0], approval_id=approval_id)


def has_approval(conn: sqlite3.Connection, *, approval_type: str, entity_type: str,
                 entity_id: int) -> bool:
    """True, pokud pro entitu existuje schválená brána daného typu."""
    row = conn.execute(
        "SELECT 1 FROM approvals WHERE approval_type = ? AND entity_type = ? "
        "AND entity_id = ? AND decision = 'approved' LIMIT 1",
        (approval_type, entity_type, entity_id)).fetchone()
    return row is not None

"""Publikační brána řídicí vrstvy (bod 57).

Bez úplné licenční evidence produktu a bez schválení publikace
majitelem listing bránou neprojde. Listing už publikovaný/aktivní
(stav 'published' i 'active' z Etsy) je blocker. Schválení publikace
je jednorázové: publikace ho spotřebuje (záznam v change_log
s approval_id a field='state', stejně jako brána ceny v pricing.py),
další publikace vyžaduje nové schválení. Samotná publikace na Etsy
se zde neprovádí (živá aktivace čeká na bod 18); funkce jen ověřují
bránu a zapisují lokální stav po ověřené publikaci.
"""

from __future__ import annotations

import sqlite3

from manager import audit

_LICENSE_FIELDS = ("source", "license", "proof_path", "allowed_use")


def license_evidence_status(conn: sqlite3.Connection, product_id: int) -> dict:
    """Stav licenční evidence: úplný doklad, nebo seznam chybějících polí."""
    rows = conn.execute(
        "SELECT source, license, proof_path, allowed_use FROM licenses_assets "
        "WHERE product_id = ?", (product_id,)).fetchall()
    if not rows:
        return {"complete": False, "records": 0,
                "missing": list(_LICENSE_FIELDS)}
    best_missing: list[str] | None = None
    for row in rows:
        missing = [field for field, value in zip(_LICENSE_FIELDS, row)
                   if not (value or "").strip()]
        if not missing:
            return {"complete": True, "records": len(rows), "missing": []}
        if best_missing is None or len(missing) < len(best_missing):
            best_missing = missing
    return {"complete": False, "records": len(rows), "missing": best_missing or []}


def _available_publication_approval(conn: sqlite3.Connection,
                                    listing_id: int) -> int | None:
    """Id platného nespotřebovaného schválení publikace (audit, vylepšení 2)."""
    return audit.available_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)


def publication_blockers(conn: sqlite3.Connection, listing_id: int) -> list[str]:
    """Důvody, proč listing nesmí do publikace (prázdný seznam = smí)."""
    row = conn.execute(
        "SELECT product_id, state FROM listings WHERE id = ?",
        (listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    product_id, state = row
    blockers: list[str] = []
    if state == "published":
        blockers.append("listing už je publikovaný")
    elif state == "active":
        blockers.append("listing už je publikovaný (aktivní na Etsy, stav active)")
    status = license_evidence_status(conn, product_id)
    if not status["complete"]:
        blockers.append(
            "chybí úplná licenční evidence produktu (chybí: "
            + ", ".join(status["missing"]) + ")")
    if _available_publication_approval(conn, listing_id) is None:
        if conn.execute(
                "SELECT 1 FROM approvals WHERE approval_type = 'publication' "
                "AND entity_type = 'listings' AND entity_id = ? "
                "AND decision = 'approved' LIMIT 1",
                (listing_id,)).fetchone():
            blockers.append(
                "schválení publikace už bylo použito nebo expirovalo; "
                "je potřeba nové schválení majitele")
        else:
            blockers.append("chybí schválení publikace majitelem")
    return blockers


def assert_can_publish(conn: sqlite3.Connection, listing_id: int) -> None:
    """Vynucení brány: bez licence a schválení vyhodí PermissionError."""
    blockers = publication_blockers(conn, listing_id)
    if blockers:
        raise PermissionError(
            "Listing nelze publikovat: " + "; ".join(blockers) + ".")


def mark_listing_published(conn: sqlite3.Connection, listing_id: int,
                           *, actor: str = "owner") -> dict:
    """Zapíše lokální stav 'published' až po průchodu bránou (bod 57).

    Nevolá Etsy API; živou aktivaci provádí majitel/API cesta bodu 18.
    """
    assert_can_publish(conn, listing_id)
    approval_id = _available_publication_approval(conn, listing_id)
    old_state = conn.execute(
        "SELECT state FROM listings WHERE id = ?", (listing_id,)).fetchone()[0]
    conn.execute(
        "UPDATE listings SET state = 'published', "
        "published_at = COALESCE(published_at, datetime('now')), "
        "updated_at = datetime('now') WHERE id = ?", (listing_id,))
    # Spotřebování schválení: druhá publikace týmž schválením
    # už bránou neprojde.
    audit.consume_approval(
        conn, approval_id, actor=actor, entity_type="listings",
        entity_id=listing_id, field="state", old_value=old_state,
        new_value="published",
        reason="Publikační brána splněna: licenční evidence "
               "i schválení majitele v evidenci.")
    row = conn.execute(
        "SELECT id, product_id, state, published_at FROM listings WHERE id = ?",
        (listing_id,)).fetchone()
    return {"id": row[0], "product_id": row[1], "state": row[2],
            "published_at": row[3]}

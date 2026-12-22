"""Schvalovací brány a auditní log řídicí vrstvy (bod 27).

Každé schválení a každá významná změna se zapisuje s důvodem:
rozhodnutí v approvals, stopa v change_log. Kódová cesta k obchodní
akci (výroba, publikace, změna ceny, mazání) má před akcí ověřit
dostupné schválení přes available_approval()/has_approval() a po
provedení akce ho spotřebovat přes consume_approval(); bez platného
schválení majitele akci odmítne (docs/navrh-ridici-vrstvy.md, kap. 3).

Schválení majitele platí 30 dní od rozhodnutí (expires_at, migrace
v7) a je jednorázové: spotřebování zapíše consumed_at a zároveň
záznam do change_log s approval_id (historický mechanismus spotřeby
přes change_log se respektuje dál, viz _CONSUMED_FIELDS).
"""

from __future__ import annotations

import sqlite3

APPROVAL_TYPES = ("production", "publication", "price_change", "deletion")
APPROVAL_TTL_DAYS = 30

# Pole change_log, jejichž záznam s approval_id historicky znamenal
# spotřebování schválení (před zavedením consumed_at v migraci v7).
_CONSUMED_FIELDS = ("state", "price", "deleted", "status")


def _approval_columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(approvals)")}


def log_change(conn: sqlite3.Connection, *, actor: str, entity_type: str, entity_id: int,
               field: str | None = None, old_value=None, new_value=None,
               reason: str | None = None, approval_id: int | None = None,
               commit: bool = True) -> int:
    """Zapíše záznam do change_log a vrátí jeho id (commit=False = součást transakce volajícího)."""
    cursor = conn.execute(
        "INSERT INTO change_log (actor, entity_type, entity_id, field, old_value, "
        "new_value, reason, approval_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (actor, entity_type, entity_id, field,
         None if old_value is None else str(old_value),
         None if new_value is None else str(new_value),
         reason, approval_id))
    if commit:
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


class OwnerAuthority:
    """Opaque oprávnění rozhodnout o schválení (bod 95).

    Vzniká jen přes owner_authority(), kterou v produkčním kódu volá
    výhradně GUI routa rozhodnutí majitele (localhost + CSRF).
    Řetězec "owner" ani None nestačí. V rámci procesu Pythonu to
    není kryptografická bariéra — skutečnou hranicí je absence
    decide v MCP nástrojích a budoucí scopes (bod 110); cílem je
    jediné grepovatelné místo a žádný řetězcový parametr.
    """

    __slots__ = ("_token",)

    def __init__(self, token: object) -> None:
        if token is not _OWNER_TOKEN:
            raise PermissionError(
                "OwnerAuthority lze získat jen přes owner_authority().")
        self._token = token


_OWNER_TOKEN = object()


def owner_authority() -> OwnerAuthority:
    """Oprávnění majitele pro decide_approval; volat jen z GUI vrstvy."""
    return OwnerAuthority(_OWNER_TOKEN)


def decide_approval(conn: sqlite3.Connection, approval_id: int, *, decision: str,
                    authority: OwnerAuthority, note: str | None = None) -> None:
    """Rozhodne o čekajícím schválení (approved/rejected) a zapíše audit.

    Rozhodnout smí jen majitel přes authority z GUI vrstvy
    (owner_authority()); AI/MCP cesta decide nemá. UPDATE je atomický
    s podmínkou decision='pending' — souběžné rozhodnutí projde
    právě jednou. Rozhodovací poznámka nepřepisuje poznámku žádosti;
    schválené rozhodnutí dostane platnost APPROVAL_TTL_DAYS dní.
    """
    if decision not in ("approved", "rejected"):
        raise ValueError(f"Neplatné rozhodnutí: {decision}")
    if not isinstance(authority, OwnerAuthority):
        raise PermissionError(
            "O schválení smí rozhodnout jen majitel přes GUI "
            "(authority z owner_authority()), ne řetězcový parametr.")
    row = conn.execute(
        "SELECT approval_type, entity_type, entity_id FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()
    if row is None:
        raise ValueError(f"Schválení {approval_id} neexistuje.")
    expires_sql = ""
    params: list = [decision, note, note, note]
    if "expires_at" in _approval_columns(conn):
        expires_sql = (", expires_at = CASE WHEN ? = 'approved' "
                       "THEN datetime('now', ?) ELSE NULL END")
        params += [decision, f"+{APPROVAL_TTL_DAYS} days"]
    params.append(approval_id)
    with conn:
        cursor = conn.execute(
            "UPDATE approvals SET decision = ?, decided_by = 'owner', "
            "decided_at = datetime('now'), "
            "note = CASE WHEN ? IS NULL THEN note "
            "WHEN note IS NULL OR note = '' THEN ? "
            "ELSE note || char(10) || 'Rozhodnutí majitele: ' || ? END"
            f"{expires_sql} WHERE id = ? AND decision = 'pending'",
            params)
        if cursor.rowcount != 1:
            current = conn.execute(
                "SELECT decision FROM approvals WHERE id = ?",
                (approval_id,)).fetchone()
            raise ValueError(
                f"Schválení {approval_id} už bylo rozhodnuto "
                f"({current[0] if current else 'neexistuje'}).")
        log_change(conn, actor="owner", entity_type=row[1], entity_id=row[2],
                   field="approval_decision", old_value="pending",
                   new_value=decision, reason=note or row[0],
                   approval_id=approval_id, commit=False)


def _available_sql(conn: sqlite3.Connection) -> str:
    """Podmínky platného, dosud nespotřebovaného schválení (alias a).

    Platnost: expires_at v budoucnosti; u záznamů bez expires_at
    (databáze před migrací v7) rozhoduje decided_at + TTL.
    Spotřeba: consumed_at, nebo historický záznam v change_log.
    """
    columns = _approval_columns(conn)
    expiry = (
        "COALESCE(a.expires_at, datetime(a.decided_at, ?)) > datetime('now')"
        if "expires_at" in columns
        else "datetime(a.decided_at, ?) > datetime('now')")
    consumed = ""
    if "consumed_at" in columns:
        consumed = "AND a.consumed_at IS NULL "
    fields = ", ".join(f"'{field}'" for field in _CONSUMED_FIELDS)
    return (
        "a.decision = 'approved' AND a.decided_by = 'owner' "
        f"AND a.decided_at IS NOT NULL AND {expiry} {consumed}"
        "AND NOT EXISTS (SELECT 1 FROM change_log c "
        f"WHERE c.approval_id = a.id AND c.field IN ({fields}))")


def available_approval(conn: sqlite3.Connection, *, approval_type: str,
                       entity_type: str, entity_id: int,
                       approval_id: int | None = None) -> int | None:
    """Id nejstaršího platného nespotřebovaného schválení, nebo None.

    S approval_id ověří přesně toto schválení (typ, entita, platnost,
    nespotřebovanost) — pro brány vázané na konkrétní návrh.
    """
    if approval_type not in APPROVAL_TYPES:
        raise ValueError(f"Neznámý typ schválení: {approval_type}")
    sql = ("SELECT a.id FROM approvals a WHERE a.approval_type = ? "
           "AND a.entity_type = ? AND a.entity_id = ? AND "
           + _available_sql(conn))
    params: list = [approval_type, entity_type, entity_id,
                    f"+{APPROVAL_TTL_DAYS} days"]
    if approval_id is not None:
        sql += " AND a.id = ?"
        params.append(approval_id)
    row = conn.execute(sql + " ORDER BY a.id LIMIT 1", params).fetchone()
    return row[0] if row else None


def has_approval(conn: sqlite3.Connection, *, approval_type: str, entity_type: str,
                 entity_id: int) -> bool:
    """True, pokud existuje platné nespotřebované schválení majitele.

    Expirované ani už spotřebované schválení se nepočítá — brána
    vyžaduje nové rozhodnutí majitele.
    """
    return available_approval(
        conn, approval_type=approval_type, entity_type=entity_type,
        entity_id=entity_id) is not None


def consume_approval(conn: sqlite3.Connection, approval_id: int, *,
                     actor: str, entity_type: str, entity_id: int,
                     field: str, old_value=None, new_value=None,
                     reason: str | None = None) -> int:
    """Spotřebuje schválení provedenou akcí a zapíše audit; vrátí id logu.

    Atomicky (jedna transakce): ověří, že schválení je schválené
    majitelem, neexpirované a nespotřebované, nastaví consumed_at
    a zapíše change_log s approval_id. Opakované spotřebování,
    expirované i cizí schválení odmítne PermissionError a nic nemění.
    Volající provádí vlastní akci ve stejné transakci před/po volání
    podle potřeby; zde se commitne jen spotřeba + audit.
    """
    columns = _approval_columns(conn)
    row = conn.execute(
        "SELECT approval_type, entity_type, entity_id FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()
    if row is None:
        raise PermissionError(f"Schválení {approval_id} neexistuje.")
    if row[1] != entity_type or row[2] != entity_id:
        raise PermissionError(
            f"Schválení {approval_id} patří entitě {row[1]}:{row[2]}, "
            f"ne {entity_type}:{entity_id}.")
    if available_approval(conn, approval_type=row[0], entity_type=entity_type,
                          entity_id=entity_id,
                          approval_id=approval_id) is None:
        raise PermissionError(
            f"Schválení {approval_id} není platné (rozhodnutí, expirace "
            "nebo už bylo spotřebováno); je potřeba nové schválení majitele.")
    with conn:
        if "consumed_at" in columns:
            cursor = conn.execute(
                "UPDATE approvals SET consumed_at = datetime('now') "
                "WHERE id = ? AND consumed_at IS NULL", (approval_id,))
            if cursor.rowcount != 1:
                raise PermissionError(
                    f"Schválení {approval_id} už bylo spotřebováno.")
        cursor = conn.execute(
            "INSERT INTO change_log (actor, entity_type, entity_id, field, "
            "old_value, new_value, reason, approval_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (actor, entity_type, entity_id, field,
             None if old_value is None else str(old_value),
             None if new_value is None else str(new_value),
             reason, approval_id))
        return cursor.lastrowid


def invalidate_approvals(conn: sqlite3.Connection, *, approval_type: str,
                         entity_type: str, entity_id: int,
                         reason: str) -> int:
    """Zneplatní platná nespotřebovaná schválení (podklad se změnil).

    Nastaví expires_at na nyní a zapíše audit; rozhodnutí majitele
    se nepřepisuje. Vrací počet zneplatněných schválení. Databáze
    před migrací v7 (bez expires_at) vrací 0 — po migraci se
    zneplatnění uplatní.
    """
    if "expires_at" not in _approval_columns(conn):
        return 0
    rows = conn.execute(
        "SELECT a.id FROM approvals a WHERE a.approval_type = ? "
        "AND a.entity_type = ? AND a.entity_id = ? AND "
        + _available_sql(conn),
        (approval_type, entity_type, entity_id,
         f"+{APPROVAL_TTL_DAYS} days")).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE approvals SET expires_at = datetime('now') WHERE id = ?",
            (row[0],))
        conn.commit()
        log_change(conn, actor="system", entity_type=entity_type,
                   entity_id=entity_id, field="approval_invalidated",
                   old_value=approval_type, reason=reason,
                   approval_id=row[0])
    return len(rows)

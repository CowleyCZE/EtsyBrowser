"""SQLite databáze řídicí vrstvy: schéma a verzované migrace (bod 22).

Schéma odpovídá návrhu v docs/navrh-ridici-vrstvy.md (bod 8):
20 tabulek ze specifikace + research_runs, jobs, approvals, fee_rates.
Před aplikací čekajících migrací na existující databázi se vytvoří záloha.
Žádné pole pro klíče, tokeny ani hesla schéma neobsahuje (bod 12).
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "manager.db"

# Typy informací podle dokumentu systému v2.0, kapitola 7.1.
INFO_TYPES = ("measured", "observation", "calculation", "estimate", "hypothesis", "unknown")

_SCHEMA_V1 = """
CREATE TABLE niches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    country TEXT,
    language TEXT,
    category TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    score REAL,
    review_date TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE keywords (
    id INTEGER PRIMARY KEY,
    niche_id INTEGER REFERENCES niches(id),
    term TEXT NOT NULL,
    language TEXT,
    country TEXT,
    category TEXT,
    search_volume REAL,
    competition REAL,
    source TEXT,
    period TEXT,
    measured_at TEXT,
    info_type TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE competitors (
    id INTEGER PRIMARY KEY,
    shop_name TEXT NOT NULL,
    url TEXT,
    country TEXT,
    notes TEXT,
    checked_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE competitor_listings (
    id INTEGER PRIMARY KEY,
    competitor_id INTEGER REFERENCES competitors(id),
    niche_id INTEGER REFERENCES niches(id),
    url TEXT,
    title TEXT,
    price REAL,
    currency TEXT,
    reviews_count INTEGER,
    tags TEXT,
    snapshot_at TEXT NOT NULL,
    source TEXT,
    info_type TEXT NOT NULL DEFAULT 'observation',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE product_ideas (
    id INTEGER PRIMARY KEY,
    niche_id INTEGER REFERENCES niches(id),
    title TEXT NOT NULL,
    customer TEXT,
    problem TEXT,
    solution TEXT,
    package_contents TEXT,
    score_total REAL,
    score_demand REAL,
    score_competition REAL,
    score_profit REAL,
    score_trend REAL,
    score_differentiation REAL,
    score_effort REAL,
    effort_estimate TEXT,
    risks TEXT,
    status TEXT NOT NULL DEFAULT 'idea',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    product_folder_path TEXT,
    idea_id INTEGER REFERENCES product_ideas(id),
    name TEXT,
    product_type TEXT,
    version TEXT,
    language TEXT,
    target_customer TEXT,
    production_status TEXT NOT NULL DEFAULT 'idea',
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE product_files (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    file_name TEXT NOT NULL,
    file_type TEXT,
    path TEXT NOT NULL,
    size_bytes INTEGER,
    version TEXT,
    quality_check TEXT,
    is_final INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (product_id, path)
);
CREATE TABLE licenses_assets (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    source TEXT,
    author TEXT,
    license TEXT,
    proof_path TEXT,
    allowed_use TEXT,
    restrictions TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE listings (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    etsy_listing_id INTEGER UNIQUE,
    url TEXT,
    title TEXT,
    description TEXT,
    tags TEXT,
    language TEXT,
    price REAL,
    currency TEXT,
    state TEXT NOT NULL DEFAULT 'draft',
    published_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE prices_costs (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    listing_id INTEGER REFERENCES listings(id),
    cost_type TEXT NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    cost_date TEXT,
    source TEXT,
    is_recurring INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    etsy_receipt_id INTEGER UNIQUE,
    order_date TEXT,
    currency TEXT,
    gross_amount REAL,
    discounts REAL,
    fees REAL,
    refunds REAL,
    net_income REAL,
    import_source TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    listing_id INTEGER REFERENCES listings(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price REAL,
    discount REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE traffic_analytics (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER REFERENCES listings(id),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    visits INTEGER,
    views INTEGER,
    favorites INTEGER,
    conversion_rate REAL,
    traffic_source TEXT,
    source TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, period_start, period_end, source)
);
CREATE TABLE campaigns (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    platform TEXT NOT NULL,
    name TEXT,
    country TEXT,
    starts_at TEXT,
    ends_at TEXT,
    budget REAL,
    url TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE content_items (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER REFERENCES campaigns(id),
    content_type TEXT,
    file_path TEXT,
    text TEXT,
    planned_at TEXT,
    published_at TEXT,
    results TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE experiments (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER REFERENCES listings(id),
    hypothesis TEXT NOT NULL,
    change_description TEXT,
    starts_at TEXT,
    ends_at TEXT,
    metrics_before TEXT,
    metrics_after TEXT,
    conclusion TEXT,
    decision TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    title TEXT NOT NULL,
    description TEXT,
    owner TEXT,
    due_at TEXT,
    priority TEXT NOT NULL DEFAULT 'P2',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE sources_observations (
    id INTEGER PRIMARY KEY,
    entity_type TEXT,
    entity_id INTEGER,
    source TEXT,
    url TEXT,
    data_type TEXT,
    value TEXT,
    observed_at TEXT,
    methodology TEXT,
    reliability TEXT,
    info_type TEXT NOT NULL DEFAULT 'observation',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE ai_recommendations (
    id INTEGER PRIMARY KEY,
    entity_type TEXT,
    entity_id INTEGER,
    area TEXT,
    recommendation TEXT NOT NULL,
    evidence TEXT,
    assumptions TEXT,
    confidence REAL,
    info_type TEXT NOT NULL DEFAULT 'hypothesis',
    approval_status TEXT NOT NULL DEFAULT 'pending',
    outcome TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY,
    approval_type TEXT NOT NULL CHECK (approval_type IN ('production', 'publication', 'price_change', 'deletion')),
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    requested_by TEXT,
    decided_by TEXT,
    decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending', 'approved', 'rejected')),
    decided_at TEXT,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE change_log (
    id INTEGER PRIMARY KEY,
    actor TEXT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    field TEXT,
    old_value TEXT,
    new_value TEXT,
    reason TEXT,
    approval_id INTEGER REFERENCES approvals(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE research_runs (
    id INTEGER PRIMARY KEY,
    niche_id INTEGER REFERENCES niches(id),
    query TEXT,
    parameters TEXT,
    result_file_path TEXT,
    source TEXT,
    run_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (result_file_path, run_at)
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    idea_id INTEGER REFERENCES product_ideas(id),
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    started_at TEXT,
    finished_at TEXT,
    result TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE fee_rates (
    id INTEGER PRIMARY KEY,
    fee_type TEXT NOT NULL,
    country TEXT,
    rate_percent REAL,
    fixed_amount REAL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    source TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_keywords_niche ON keywords(niche_id);
CREATE INDEX idx_competitor_listings_competitor ON competitor_listings(competitor_id);
CREATE INDEX idx_product_ideas_niche ON product_ideas(niche_id);
CREATE INDEX idx_products_idea ON products(idea_id);
CREATE INDEX idx_product_files_product ON product_files(product_id);
CREATE INDEX idx_listings_product ON listings(product_id);
CREATE INDEX idx_order_items_order ON order_items(order_id);
CREATE INDEX idx_traffic_listing ON traffic_analytics(listing_id);
CREATE INDEX idx_change_log_entity ON change_log(entity_type, entity_id);
CREATE INDEX idx_approvals_entity ON approvals(entity_type, entity_id);
"""

# Bod 32: podklady a neznámé složky bodovacího modelu příležitostí.
_SCHEMA_V2 = """
ALTER TABLE product_ideas ADD COLUMN score_evidence TEXT;
ALTER TABLE product_ideas ADD COLUMN score_unknown TEXT;
"""

# Bod 39: poznámka a období opakovaného nákladu.
_SCHEMA_V3 = """
ALTER TABLE prices_costs ADD COLUMN recurrence_period TEXT;
ALTER TABLE prices_costs ADD COLUMN note TEXT;
"""

# Bod 42–43: klíč položky objednávky pro idempotenci a unikátnost
# návštěvnosti včetně zdroje návštěvnosti (traffic_source).
_SCHEMA_V4 = """
ALTER TABLE order_items ADD COLUMN title TEXT;
ALTER TABLE order_items ADD COLUMN external_key TEXT;
CREATE UNIQUE INDEX idx_order_items_external_key
    ON order_items(external_key) WHERE external_key IS NOT NULL;
CREATE TABLE traffic_analytics_v4 (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER REFERENCES listings(id),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    visits INTEGER,
    views INTEGER,
    favorites INTEGER,
    conversion_rate REAL,
    traffic_source TEXT NOT NULL DEFAULT '',
    source TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, period_start, period_end, source, traffic_source)
);
INSERT INTO traffic_analytics_v4 (id, listing_id, period_start, period_end,
    visits, views, favorites, conversion_rate, traffic_source, source, imported_at)
SELECT id, listing_id, period_start, period_end, visits, views, favorites,
    conversion_rate, COALESCE(traffic_source, ''), source, imported_at
FROM traffic_analytics;
DROP TABLE traffic_analytics;
ALTER TABLE traffic_analytics_v4 RENAME TO traffic_analytics;
CREATE INDEX idx_traffic_listing ON traffic_analytics(listing_id);
"""

# Verze migrací: (číslo verze, SQL). Nové migrace se přidávají na konec,
# existující se nikdy neupravují.
MIGRATIONS: list[tuple[int, str]] = [
    (1, _SCHEMA_V1),
    (2, _SCHEMA_V2),
    (3, _SCHEMA_V3),
    (4, _SCHEMA_V4),
]


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Otevře spojení s databází (cizí klíče zapnuté, řádky jako dict-like)."""
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def current_version(conn: sqlite3.Connection) -> int:
    """Aktuální verze schématu (0 = prázdná databáze bez migrací)."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if not exists:
        return 0
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0])


def _backup(db_path: Path, backup_dir: Path | None, from_version: int) -> Path:
    """Záloha databáze před migrací; vrací cestu k záloze."""
    target_dir = backup_dir or (db_path.parent / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = target_dir / f"{db_path.stem}-v{from_version}-{stamp}{db_path.suffix}"
    # Atomický zápis přes dočasný soubor, stejně jako ostatní zápisy v projektu.
    tmp = target.with_suffix(target.suffix + ".tmp")
    shutil.copyfile(db_path, tmp)
    tmp.replace(target)
    return target


def migrate(
    db_path: str | Path = DEFAULT_DB_PATH,
    backup_dir: str | Path | None = None,
    migrations: list[tuple[int, str]] | None = None,
) -> dict:
    """Aplikuje čekající migrace. Idempotentní: bez čekajících migrací nic nedělá.

    Před aplikací migrací na existující neprázdnou databázi vytvoří zálohu.
    Vrací slovník s verzí před/po, aplikovanými verzemi a cestou k záloze.
    """
    path = Path(db_path)
    all_migrations = MIGRATIONS if migrations is None else migrations
    conn = connect(path)
    try:
        before = current_version(conn)
        pending = [(v, sql) for v, sql in sorted(all_migrations) if v > before]
        backup_path = None
        if pending and before > 0 and str(path) != ":memory:" and path.exists():
            backup_path = _backup(path, Path(backup_dir) if backup_dir else None, before)
        applied = []
        for version, sql in pending:
            with conn:
                conn.executescript(
                    "CREATE TABLE IF NOT EXISTS schema_migrations ("
                    "version INTEGER PRIMARY KEY, "
                    "applied_at TEXT NOT NULL DEFAULT (datetime('now')));"
                )
                conn.executescript(sql)
                conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
            applied.append(version)
        return {
            "version_before": before,
            "version_after": current_version(conn),
            "applied": applied,
            "backup_path": str(backup_path) if backup_path else None,
        }
    finally:
        conn.close()

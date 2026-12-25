"""SQLite databáze řídicí vrstvy: schéma a verzované migrace (bod 22).

Schéma odpovídá návrhu v docs/navrh-ridici-vrstvy.md (bod 8):
20 tabulek ze specifikace + research_runs, jobs, approvals, fee_rates.
Před aplikací čekajících migrací na existující databázi se vytvoří záloha.
Žádné pole pro klíče, tokeny ani hesla schéma neobsahuje (bod 12).
"""

from __future__ import annotations

import sqlite3
import uuid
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

# Body 47–50: stav experimentu, sezónní kalendář a vazba obsahu na
# listing včetně měřených výsledků (prokliky, návštěvy).
_SCHEMA_V5 = """
ALTER TABLE experiments ADD COLUMN status TEXT NOT NULL DEFAULT 'planned';
ALTER TABLE campaigns ADD COLUMN listing_id INTEGER REFERENCES listings(id);
ALTER TABLE content_items ADD COLUMN listing_id INTEGER REFERENCES listings(id);
ALTER TABLE content_items ADD COLUMN channel TEXT;
ALTER TABLE content_items ADD COLUMN status TEXT NOT NULL DEFAULT 'planned';
ALTER TABLE content_items ADD COLUMN clicks INTEGER;
ALTER TABLE content_items ADD COLUMN visits INTEGER;
ALTER TABLE content_items ADD COLUMN favorites INTEGER;
ALTER TABLE content_items ADD COLUMN orders_count INTEGER;
ALTER TABLE content_items ADD COLUMN results_source TEXT;
ALTER TABLE content_items ADD COLUMN measured_at TEXT;
CREATE TABLE seasonal_events (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    country TEXT NOT NULL,
    event_date TEXT NOT NULL,
    category TEXT,
    lead_days_production INTEGER NOT NULL DEFAULT 45,
    lead_days_publish INTEGER NOT NULL DEFAULT 30,
    source TEXT,
    info_type TEXT NOT NULL DEFAULT 'observation',
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (name, country, event_date)
);
CREATE INDEX idx_seasonal_country_date ON seasonal_events(country, event_date);
CREATE INDEX idx_content_listing ON content_items(listing_id);
CREATE INDEX idx_experiments_listing ON experiments(listing_id);
"""

# Body 51–56: výrobní checklisty nových typů produktů, lokalizace
# listingů s lidskou kontrolou a historie verzí listingů.
_SCHEMA_V6 = """
CREATE TABLE production_checklists (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_type TEXT NOT NULL CHECK (product_type IN
        ('pdf_planner', 'canva_template', 'graphic_elements')),
    status TEXT NOT NULL DEFAULT 'in_progress'
        CHECK (status IN ('in_progress', 'ready')),
    access_url TEXT,
    access_ok INTEGER,
    access_checked_at TEXT,
    access_note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (product_id, product_type)
);
CREATE TABLE checklist_items (
    id INTEGER PRIMARY KEY,
    checklist_id INTEGER NOT NULL REFERENCES production_checklists(id),
    item_key TEXT NOT NULL,
    label TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 1,
    done INTEGER NOT NULL DEFAULT 0,
    evidence TEXT,
    checked_by TEXT,
    checked_at TEXT,
    UNIQUE (checklist_id, item_key)
);
CREATE TABLE listing_localizations (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    language TEXT NOT NULL,
    title TEXT,
    description TEXT,
    tags TEXT,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'human_reviewed', 'approved')),
    demand_evidence TEXT,
    economics_note TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, language)
);
CREATE TABLE listing_versions (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    version INTEGER NOT NULL,
    title TEXT,
    description TEXT,
    tags TEXT,
    price REAL,
    currency TEXT,
    language TEXT,
    change_reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, version)
);
CREATE INDEX idx_checklist_items_checklist ON checklist_items(checklist_id);
CREATE INDEX idx_localizations_listing ON listing_localizations(listing_id);
CREATE INDEX idx_listing_versions_listing ON listing_versions(listing_id, version);
"""


# Vylepšení 2, 5 a 6 (kontrola 12. 12. 2026): expirace/spotřebování
# schválení, CHECK constrainty a unikátní indexy proti duplicitám.
# Tabulky se přestavují oficiálním SQLite postupem (rename, create,
# copy, drop) s vypnutými cizími klíči a legacy_alter_table — viz
# marker na prvním řádku a obsluhu v migrate(). Data se zachovávají;
# řádky porušující nové CHECKy migraci zastaví (transakce se vrátí,
# záloha před migrací zůstává) místo tichého přepisu dat.
_SCHEMA_V7 = """
-- manager:rebuild-foreign-keys-off
ALTER TABLE niches RENAME TO niches_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (score IS NULL OR (score >= 0 AND score <= 100))
);
INSERT INTO niches (id, name, description, country, language, category, status, score, review_date, created_at, updated_at) SELECT id, name, description, country, language, category, status, score, review_date, created_at, updated_at FROM niches_v6;
DROP TABLE niches_v6;
ALTER TABLE keywords RENAME TO keywords_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (search_volume IS NULL OR search_volume >= 0),
    CHECK (competition IS NULL OR competition >= 0),
    CHECK (info_type IN ('measured','observation','calculation','estimate','hypothesis','unknown'))
);
INSERT INTO keywords (id, niche_id, term, language, country, category, search_volume, competition, source, period, measured_at, info_type, created_at, updated_at) SELECT id, niche_id, term, language, country, category, search_volume, competition, source, period, measured_at, info_type, created_at, updated_at FROM keywords_v6;
DROP TABLE keywords_v6;
ALTER TABLE competitor_listings RENAME TO competitor_listings_v6;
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
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (price IS NULL OR price >= 0),
    CHECK (reviews_count IS NULL OR reviews_count >= 0)
);
INSERT INTO competitor_listings (id, competitor_id, niche_id, url, title, price, currency, reviews_count, tags, snapshot_at, source, info_type, created_at) SELECT id, competitor_id, niche_id, url, title, price, currency, reviews_count, tags, snapshot_at, source, info_type, created_at FROM competitor_listings_v6;
DROP TABLE competitor_listings_v6;
ALTER TABLE product_ideas RENAME TO product_ideas_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    score_evidence TEXT,
    score_unknown TEXT,
    CHECK (score_total IS NULL OR (score_total >= 0 AND score_total <= 100)),
    CHECK (score_demand IS NULL OR (score_demand >= 0 AND score_demand <= 25)),
    CHECK (score_competition IS NULL OR (score_competition >= 0 AND score_competition <= 20)),
    CHECK (score_profit IS NULL OR (score_profit >= 0 AND score_profit <= 20)),
    CHECK (score_trend IS NULL OR (score_trend >= 0 AND score_trend <= 15)),
    CHECK (score_differentiation IS NULL OR (score_differentiation >= 0 AND score_differentiation <= 15)),
    CHECK (score_effort IS NULL OR (score_effort >= 0 AND score_effort <= 5))
);
INSERT INTO product_ideas (id, niche_id, title, customer, problem, solution, package_contents, score_total, score_demand, score_competition, score_profit, score_trend, score_differentiation, score_effort, effort_estimate, risks, status, created_at, updated_at, score_evidence, score_unknown) SELECT id, niche_id, title, customer, problem, solution, package_contents, score_total, score_demand, score_competition, score_profit, score_trend, score_differentiation, score_effort, effort_estimate, risks, status, created_at, updated_at, score_evidence, score_unknown FROM product_ideas_v6;
DROP TABLE product_ideas_v6;
ALTER TABLE product_files RENAME TO product_files_v6;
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
    UNIQUE (product_id, path),
    CHECK (size_bytes IS NULL OR size_bytes >= 0),
    CHECK (is_final IN (0, 1))
);
INSERT INTO product_files (id, product_id, file_name, file_type, path, size_bytes, version, quality_check, is_final, created_at, updated_at) SELECT id, product_id, file_name, file_type, path, size_bytes, version, quality_check, is_final, created_at, updated_at FROM product_files_v6;
DROP TABLE product_files_v6;
ALTER TABLE listings RENAME TO listings_v6;
CREATE TABLE listings (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    etsy_listing_id INTEGER,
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (etsy_listing_id),
    CHECK (price IS NULL OR price >= 0),
    CHECK (version >= 1)
);
INSERT INTO listings (id, product_id, etsy_listing_id, url, title, description, tags, language, price, currency, state, published_at, version, created_at, updated_at) SELECT id, product_id, etsy_listing_id, url, title, description, tags, language, price, currency, state, published_at, version, created_at, updated_at FROM listings_v6;
DROP TABLE listings_v6;
ALTER TABLE prices_costs RENAME TO prices_costs_v6;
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
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    recurrence_period TEXT,
    note TEXT,
    CHECK (amount >= 0),
    CHECK (is_recurring IN (0, 1))
);
INSERT INTO prices_costs (id, product_id, listing_id, cost_type, amount, currency, cost_date, source, is_recurring, created_at, recurrence_period, note) SELECT id, product_id, listing_id, cost_type, amount, currency, cost_date, source, is_recurring, created_at, recurrence_period, note FROM prices_costs_v6;
DROP TABLE prices_costs_v6;
ALTER TABLE orders RENAME TO orders_v6;
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    etsy_receipt_id INTEGER,
    order_date TEXT,
    currency TEXT,
    gross_amount REAL,
    discounts REAL,
    fees REAL,
    refunds REAL,
    net_income REAL,
    import_source TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (etsy_receipt_id),
    CHECK (gross_amount IS NULL OR gross_amount >= 0),
    CHECK (discounts IS NULL OR discounts >= 0),
    CHECK (fees IS NULL OR fees >= 0),
    CHECK (refunds IS NULL OR refunds >= 0)
);
INSERT INTO orders (id, etsy_receipt_id, order_date, currency, gross_amount, discounts, fees, refunds, net_income, import_source, created_at, updated_at) SELECT id, etsy_receipt_id, order_date, currency, gross_amount, discounts, fees, refunds, net_income, import_source, created_at, updated_at FROM orders_v6;
DROP TABLE orders_v6;
ALTER TABLE order_items RENAME TO order_items_v6;
CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    listing_id INTEGER REFERENCES listings(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price REAL,
    discount REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    title TEXT,
    external_key TEXT,
    CHECK (quantity > 0),
    CHECK (unit_price IS NULL OR unit_price >= 0),
    CHECK (discount IS NULL OR discount >= 0)
);
INSERT INTO order_items (id, order_id, listing_id, quantity, unit_price, discount, created_at, title, external_key) SELECT id, order_id, listing_id, quantity, unit_price, discount, created_at, title, external_key FROM order_items_v6;
DROP TABLE order_items_v6;
ALTER TABLE traffic_analytics RENAME TO traffic_analytics_v6;
CREATE TABLE traffic_analytics (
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
    UNIQUE (listing_id, period_start, period_end, source, traffic_source),
    CHECK (visits IS NULL OR visits >= 0),
    CHECK (views IS NULL OR views >= 0),
    CHECK (favorites IS NULL OR favorites >= 0),
    CHECK (conversion_rate IS NULL OR conversion_rate >= 0),
    CHECK (period_end >= period_start)
);
INSERT INTO traffic_analytics (id, listing_id, period_start, period_end, visits, views, favorites, conversion_rate, traffic_source, source, imported_at) SELECT id, listing_id, period_start, period_end, visits, views, favorites, conversion_rate, traffic_source, source, imported_at FROM traffic_analytics_v6;
DROP TABLE traffic_analytics_v6;
ALTER TABLE campaigns RENAME TO campaigns_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    listing_id INTEGER REFERENCES listings(id),
    CHECK (budget IS NULL OR budget >= 0),
    CHECK (starts_at IS NULL OR ends_at IS NULL OR ends_at >= starts_at)
);
INSERT INTO campaigns (id, product_id, platform, name, country, starts_at, ends_at, budget, url, created_at, updated_at, listing_id) SELECT id, product_id, platform, name, country, starts_at, ends_at, budget, url, created_at, updated_at, listing_id FROM campaigns_v6;
DROP TABLE campaigns_v6;
ALTER TABLE content_items RENAME TO content_items_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    listing_id INTEGER REFERENCES listings(id),
    channel TEXT,
    status TEXT NOT NULL DEFAULT 'planned',
    clicks INTEGER,
    visits INTEGER,
    favorites INTEGER,
    orders_count INTEGER,
    results_source TEXT,
    measured_at TEXT,
    CHECK (clicks IS NULL OR clicks >= 0),
    CHECK (visits IS NULL OR visits >= 0),
    CHECK (favorites IS NULL OR favorites >= 0),
    CHECK (orders_count IS NULL OR orders_count >= 0)
);
INSERT INTO content_items (id, campaign_id, content_type, file_path, text, planned_at, published_at, results, created_at, updated_at, listing_id, channel, status, clicks, visits, favorites, orders_count, results_source, measured_at) SELECT id, campaign_id, content_type, file_path, text, planned_at, published_at, results, created_at, updated_at, listing_id, channel, status, clicks, visits, favorites, orders_count, results_source, measured_at FROM content_items_v6;
DROP TABLE content_items_v6;
ALTER TABLE experiments RENAME TO experiments_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    status TEXT NOT NULL DEFAULT 'planned',
    CHECK (starts_at IS NULL OR ends_at IS NULL OR ends_at >= starts_at)
);
INSERT INTO experiments (id, listing_id, hypothesis, change_description, starts_at, ends_at, metrics_before, metrics_after, conclusion, decision, created_at, updated_at, status) SELECT id, listing_id, hypothesis, change_description, starts_at, ends_at, metrics_before, metrics_after, conclusion, decision, created_at, updated_at, status FROM experiments_v6;
DROP TABLE experiments_v6;
ALTER TABLE ai_recommendations RENAME TO ai_recommendations_v6;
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
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    CHECK (info_type IN ('measured','observation','calculation','estimate','hypothesis','unknown'))
);
INSERT INTO ai_recommendations (id, entity_type, entity_id, area, recommendation, evidence, assumptions, confidence, info_type, approval_status, outcome, created_at, updated_at) SELECT id, entity_type, entity_id, area, recommendation, evidence, assumptions, confidence, info_type, approval_status, outcome, created_at, updated_at FROM ai_recommendations_v6;
DROP TABLE ai_recommendations_v6;
ALTER TABLE approvals RENAME TO approvals_v6;
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY,
    approval_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    requested_by TEXT,
    decided_by TEXT,
    decision TEXT NOT NULL DEFAULT 'pending',
    decided_at TEXT,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at TEXT,
    consumed_at TEXT,
    CHECK (approval_type IN ('production','publication','price_change','deletion')),
    CHECK (decision IN ('pending','approved','rejected')),
    CHECK (expires_at IS NULL OR decided_at IS NULL OR expires_at >= decided_at),
    CHECK (consumed_at IS NULL OR decided_at IS NULL OR consumed_at >= decided_at)
);
INSERT INTO approvals (id, approval_type, entity_type, entity_id, requested_by, decided_by, decision, decided_at, note, created_at) SELECT id, approval_type, entity_type, entity_id, requested_by, decided_by, decision, decided_at, note, created_at FROM approvals_v6;
DROP TABLE approvals_v6;
ALTER TABLE fee_rates RENAME TO fee_rates_v6;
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
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (rate_percent IS NULL OR (rate_percent >= 0 AND rate_percent <= 100)),
    CHECK (fixed_amount IS NULL OR fixed_amount >= 0),
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);
INSERT INTO fee_rates (id, fee_type, country, rate_percent, fixed_amount, currency, valid_from, valid_to, source, created_at) SELECT id, fee_type, country, rate_percent, fixed_amount, currency, valid_from, valid_to, source, created_at FROM fee_rates_v6;
DROP TABLE fee_rates_v6;
ALTER TABLE seasonal_events RENAME TO seasonal_events_v6;
CREATE TABLE seasonal_events (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    country TEXT NOT NULL,
    event_date TEXT NOT NULL,
    category TEXT,
    lead_days_production INTEGER NOT NULL DEFAULT 45,
    lead_days_publish INTEGER NOT NULL DEFAULT 30,
    source TEXT,
    info_type TEXT NOT NULL DEFAULT 'observation',
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (name, country, event_date),
    CHECK (lead_days_production >= 0),
    CHECK (lead_days_publish >= 0)
);
INSERT INTO seasonal_events (id, name, country, event_date, category, lead_days_production, lead_days_publish, source, info_type, notes, created_at) SELECT id, name, country, event_date, category, lead_days_production, lead_days_publish, source, info_type, notes, created_at FROM seasonal_events_v6;
DROP TABLE seasonal_events_v6;
ALTER TABLE production_checklists RENAME TO production_checklists_v6;
CREATE TABLE production_checklists (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    access_url TEXT,
    access_ok INTEGER,
    access_checked_at TEXT,
    access_note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (product_id, product_type),
    CHECK (product_type IN ('pdf_planner','canva_template','graphic_elements')),
    CHECK (status IN ('in_progress','ready')),
    CHECK (access_ok IS NULL OR access_ok IN (0, 1))
);
INSERT INTO production_checklists (id, product_id, product_type, status, access_url, access_ok, access_checked_at, access_note, created_at, updated_at) SELECT id, product_id, product_type, status, access_url, access_ok, access_checked_at, access_note, created_at, updated_at FROM production_checklists_v6;
DROP TABLE production_checklists_v6;
ALTER TABLE checklist_items RENAME TO checklist_items_v6;
CREATE TABLE checklist_items (
    id INTEGER PRIMARY KEY,
    checklist_id INTEGER NOT NULL REFERENCES production_checklists(id),
    item_key TEXT NOT NULL,
    label TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 1,
    done INTEGER NOT NULL DEFAULT 0,
    evidence TEXT,
    checked_by TEXT,
    checked_at TEXT,
    UNIQUE (checklist_id, item_key),
    CHECK (required IN (0, 1)),
    CHECK (done IN (0, 1))
);
INSERT INTO checklist_items (id, checklist_id, item_key, label, required, done, evidence, checked_by, checked_at) SELECT id, checklist_id, item_key, label, required, done, evidence, checked_by, checked_at FROM checklist_items_v6;
DROP TABLE checklist_items_v6;
ALTER TABLE listing_localizations RENAME TO listing_localizations_v6;
CREATE TABLE listing_localizations (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    language TEXT NOT NULL,
    title TEXT,
    description TEXT,
    tags TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    demand_evidence TEXT,
    economics_note TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, language),
    CHECK (status IN ('draft','human_reviewed','approved'))
);
INSERT INTO listing_localizations (id, listing_id, language, title, description, tags, status, demand_evidence, economics_note, reviewed_by, reviewed_at, created_at, updated_at) SELECT id, listing_id, language, title, description, tags, status, demand_evidence, economics_note, reviewed_by, reviewed_at, created_at, updated_at FROM listing_localizations_v6;
DROP TABLE listing_localizations_v6;
ALTER TABLE listing_versions RENAME TO listing_versions_v6;
CREATE TABLE listing_versions (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    version INTEGER NOT NULL,
    title TEXT,
    description TEXT,
    tags TEXT,
    price REAL,
    currency TEXT,
    language TEXT,
    change_reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (listing_id, version),
    CHECK (price IS NULL OR price >= 0),
    CHECK (version >= 1)
);
INSERT INTO listing_versions (id, listing_id, version, title, description, tags, price, currency, language, change_reason, created_by, created_at) SELECT id, listing_id, version, title, description, tags, price, currency, language, change_reason, created_by, created_at FROM listing_versions_v6;
DROP TABLE listing_versions_v6;
UPDATE approvals SET expires_at = datetime(COALESCE(decided_at, created_at), '+30 days')
WHERE decision = 'approved' AND expires_at IS NULL;
UPDATE approvals SET consumed_at = (
    SELECT MIN(c.created_at) FROM change_log c
    WHERE c.approval_id = approvals.id
      AND c.field IN ('state', 'price', 'deleted', 'status'))
WHERE consumed_at IS NULL AND EXISTS (
    SELECT 1 FROM change_log c WHERE c.approval_id = approvals.id
      AND c.field IN ('state', 'price', 'deleted', 'status'));
CREATE INDEX idx_approvals_entity ON approvals(entity_type, entity_id);
CREATE INDEX idx_checklist_items_checklist ON checklist_items(checklist_id);
CREATE INDEX idx_competitor_listings_competitor ON competitor_listings(competitor_id);
CREATE INDEX idx_content_listing ON content_items(listing_id);
CREATE INDEX idx_experiments_listing ON experiments(listing_id);
CREATE INDEX idx_keywords_niche ON keywords(niche_id);
CREATE INDEX idx_listing_versions_listing ON listing_versions(listing_id, version);
CREATE INDEX idx_listings_product ON listings(product_id);
CREATE INDEX idx_localizations_listing ON listing_localizations(listing_id);
CREATE UNIQUE INDEX idx_order_items_external_key
    ON order_items(external_key) WHERE external_key IS NOT NULL;
CREATE INDEX idx_order_items_order ON order_items(order_id);
CREATE INDEX idx_product_files_product ON product_files(product_id);
CREATE INDEX idx_product_ideas_niche ON product_ideas(niche_id);
CREATE INDEX idx_seasonal_country_date ON seasonal_events(country, event_date);
CREATE INDEX idx_traffic_listing ON traffic_analytics(listing_id);
CREATE UNIQUE INDEX idx_keywords_identity ON keywords(
    lower(term), COALESCE(language, ''), COALESCE(country, ''),
    COALESCE(source, ''), COALESCE(measured_at, ''));
CREATE UNIQUE INDEX idx_niches_identity ON niches(
    lower(name), COALESCE(country, ''), COALESCE(language, ''));
CREATE UNIQUE INDEX idx_product_ideas_title ON product_ideas(lower(title));
CREATE UNIQUE INDEX idx_fee_rates_identity ON fee_rates(
    fee_type, COALESCE(country, ''), currency, valid_from, COALESCE(source, ''));
CREATE UNIQUE INDEX idx_traffic_identity ON traffic_analytics(
    COALESCE(listing_id, -1), period_start, period_end,
    COALESCE(source, ''), traffic_source);
CREATE UNIQUE INDEX idx_research_runs_identity ON research_runs(
    COALESCE(result_file_path, ''), COALESCE(run_at, ''))
    WHERE result_file_path IS NOT NULL;
CREATE UNIQUE INDEX idx_competitor_snapshot_identity ON competitor_listings(
    url, snapshot_at, COALESCE(source, '')) WHERE url IS NOT NULL;
"""

# v8 (14. 12. 2026): původ a ověření vazby na Etsy. etsy_listing_id
# z listing_data.json je jen tvrzení lokálních metadat, ne důkaz, že
# listing na Etsy existuje; ověřenou vazbu (link_verified_at) smí
# zapsat jen synchronizace, která listing na Etsy našla, nebo
# skutečné vytvoření draftu přes Etsy API. Existující vazby proto
# migrace označuje jako neověřené z importu metadat a jejich URL
# (odvozenou z neověřeného ID) maže, aby se neprezentovala jako
# ověřená. Neověřená vazba přesto dál blokuje duplicitní nahrání.
_SCHEMA_V8 = """
ALTER TABLE listings ADD COLUMN link_verified_at TEXT;
ALTER TABLE listings ADD COLUMN link_source TEXT
    CHECK (link_source IS NULL OR link_source IN
           ('metadata_import', 'etsy_sync', 'api_upload'));
UPDATE listings SET link_source = 'metadata_import', url = NULL
WHERE etsy_listing_id IS NOT NULL;
"""

# v9 (22. 12. 2026, body 96 a 103): licenční doklad se váže na konkrétní
# assety produktu (covered_assets = JSON seznam cest/názvů souborů
# z product_files nebo složky produktu; prázdné = doklad nic nekryje
# a publikační brána ho odmítne) a listing eviduje, zda jsou digitální
# soubory skutečně nahrané na Etsy (files_uploaded z listing_data.json;
# NULL = neznámo, brána blokuje stejně jako 0).
_SCHEMA_V9 = """
ALTER TABLE licenses_assets ADD COLUMN covered_assets TEXT;
ALTER TABLE listings ADD COLUMN files_uploaded INTEGER
    CHECK (files_uploaded IS NULL OR files_uploaded IN (0, 1));
"""

# v10 (22. 12. 2026, bod 123): snapshot návštěvnosti z Etsy Stats.
# Shop Manager nemá CSV export návštěvnosti, proto jeden import musí
# umět nést celek obchodu, rozpad po zdrojích, rozpad po listinzích
# a vyhledávací fráze za totéž období, aniž by se dashboardu sčítaly
# dvakrát. dimension rozlišuje význam řádku; listing_title/state a
# etsy_listing_id zachovají i listing, který zatím není v lokální
# evidenci (např. expirovaný). orders_count/revenue_* jsou agregáty
# ze Stats, ne náhrada detailních objednávek z orders/order_items.
_SCHEMA_V10 = """
ALTER TABLE traffic_analytics ADD COLUMN dimension TEXT
    NOT NULL DEFAULT 'shop_total'
    CHECK (dimension IN ('shop_total', 'traffic_source', 'listing',
                         'listing_source', 'search_term'));
ALTER TABLE traffic_analytics ADD COLUMN etsy_listing_id INTEGER
    CHECK (etsy_listing_id IS NULL OR etsy_listing_id > 0);
ALTER TABLE traffic_analytics ADD COLUMN listing_title TEXT;
ALTER TABLE traffic_analytics ADD COLUMN listing_state TEXT;
ALTER TABLE traffic_analytics ADD COLUMN search_term TEXT;
ALTER TABLE traffic_analytics ADD COLUMN orders_count INTEGER
    CHECK (orders_count IS NULL OR orders_count >= 0);
ALTER TABLE traffic_analytics ADD COLUMN revenue_amount REAL
    CHECK (revenue_amount IS NULL OR revenue_amount >= 0);
ALTER TABLE traffic_analytics ADD COLUMN revenue_currency TEXT;
UPDATE traffic_analytics SET dimension = CASE
    WHEN listing_id IS NOT NULL AND COALESCE(traffic_source, '') <> ''
        THEN 'listing_source'
    WHEN listing_id IS NOT NULL THEN 'listing'
    WHEN COALESCE(traffic_source, '') <> '' THEN 'traffic_source'
    ELSE 'shop_total'
END;
UPDATE traffic_analytics SET etsy_listing_id = (
    SELECT l.etsy_listing_id FROM listings l
    WHERE l.id = traffic_analytics.listing_id)
WHERE listing_id IS NOT NULL;
DROP INDEX idx_traffic_identity;
CREATE UNIQUE INDEX idx_traffic_identity ON traffic_analytics(
    dimension, COALESCE(listing_id, -1),
    COALESCE(etsy_listing_id, -1),
    lower(COALESCE(listing_title, '')), period_start, period_end,
    COALESCE(source, ''), COALESCE(traffic_source, ''),
    lower(COALESCE(search_term, '')));
CREATE INDEX idx_traffic_period_dimension
    ON traffic_analytics(period_start, period_end, dimension);
"""

# v11 (22. 12. 2026, bod 125): evidence přímého generování.
# generation_runs/candidates nesou přesný model, prompt, seed,
# licenci/podmínky, kvótu, kontroly motivu a výběr majitele.
# products.evidence_profile odlišuje legacy produkty od přímého
# generování, u kterého brána vyžaduje úplný původ a pokrytí hashů
# finálních souborů. licenses_assets proto dostává druh assetu,
# kryté SHA-256, URL/datum ověření licence a idempotentní klíč
# automatických záznamů; product_files eviduje SHA-256 souboru.
_SCHEMA_V11 = """
ALTER TABLE products ADD COLUMN evidence_profile TEXT
    NOT NULL DEFAULT 'legacy'
    CHECK (evidence_profile IN ('legacy', 'direct_generation'));
CREATE TABLE generation_runs (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    provider TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    registry_version INTEGER NOT NULL CHECK (registry_version > 0),
    license_name TEXT NOT NULL,
    license_url TEXT NOT NULL,
    model_card_url TEXT NOT NULL,
    provider_terms_url TEXT NOT NULL,
    provider_data_usage_url TEXT NOT NULL,
    terms_verified_on TEXT NOT NULL,
    original_prompt TEXT NOT NULL,
    submitted_prompt TEXT NOT NULL,
    negative_prompt TEXT,
    seed INTEGER NOT NULL CHECK (seed >= 0),
    guidance REAL CHECK (guidance IS NULL OR guidance > 0),
    steps INTEGER NOT NULL CHECK (steps > 0),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    estimated_neurons REAL NOT NULL CHECK (estimated_neurons >= 0),
    actual_neurons REAL CHECK (actual_neurons IS NULL OR actual_neurons >= 0),
    status TEXT NOT NULL DEFAULT 'succeeded'
        CHECK (status IN ('planned', 'running', 'succeeded', 'failed')),
    generated_at TEXT,
    error_code TEXT,
    error_message TEXT,
    idempotency_key TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE generation_candidates (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES generation_runs(id),
    product_id INTEGER REFERENCES products(id),
    file_path TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    image_format TEXT,
    width INTEGER CHECK (width IS NULL OR width > 0),
    height INTEGER CHECK (height IS NULL OR height > 0),
    size_bytes INTEGER CHECK (size_bytes IS NULL OR size_bytes >= 0),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'selected', 'rejected', 'deleted')),
    checks_json TEXT NOT NULL DEFAULT '{}',
    selection_note TEXT,
    edits_note TEXT,
    selected_by TEXT,
    selected_at TEXT,
    composition_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, sha256)
);
ALTER TABLE product_files ADD COLUMN sha256 TEXT
    CHECK (sha256 IS NULL OR length(sha256) = 64);
ALTER TABLE licenses_assets ADD COLUMN asset_kind TEXT;
ALTER TABLE licenses_assets ADD COLUMN covered_sha256 TEXT;
ALTER TABLE licenses_assets ADD COLUMN license_url TEXT;
ALTER TABLE licenses_assets ADD COLUMN verified_on TEXT;
ALTER TABLE licenses_assets ADD COLUMN evidence_key TEXT;
ALTER TABLE licenses_assets ADD COLUMN generation_run_id INTEGER
    REFERENCES generation_runs(id);
ALTER TABLE licenses_assets ADD COLUMN generation_candidate_id INTEGER
    REFERENCES generation_candidates(id);
CREATE INDEX idx_generation_runs_product ON generation_runs(product_id);
CREATE INDEX idx_generation_candidates_product
    ON generation_candidates(product_id, status);
CREATE INDEX idx_generation_candidates_run
    ON generation_candidates(run_id);
CREATE UNIQUE INDEX idx_generation_runs_idempotency
    ON generation_runs(idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE UNIQUE INDEX idx_licenses_evidence_key
    ON licenses_assets(evidence_key)
    WHERE evidence_key IS NOT NULL;
"""

# v12 (22. 12. 2026, bod 126): dávky kandidátů a lidský výběr.
# Dávka váže kandidáty jednoho motivu/promptu k produktu, nese počet
# požadovaných kandidátů a retenci nevybraných souborů. Kandidát i běh
# mají pozici v dávce; rozhodnutí, kontroly a retenční smazání souboru
# se evidují časem, metadata a SHA-256 po smazání zůstávají.
_SCHEMA_V12 = """
CREATE TABLE generation_batches (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    title TEXT NOT NULL,
    theme TEXT,
    original_prompt TEXT NOT NULL,
    submitted_prompt TEXT NOT NULL,
    negative_prompt TEXT,
    requested_count INTEGER NOT NULL DEFAULT 8
        CHECK (requested_count BETWEEN 1 AND 24),
    retention_days INTEGER NOT NULL DEFAULT 14
        CHECK (retention_days BETWEEN 0 AND 365),
    status TEXT NOT NULL DEFAULT 'collecting'
        CHECK (status IN ('collecting', 'awaiting_selection',
                          'selected', 'closed')),
    created_by TEXT NOT NULL DEFAULT 'muse'
        CHECK (created_by IN ('owner', 'muse', 'system')),
    selection_completed_at TEXT,
    closed_at TEXT,
    idempotency_key TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
ALTER TABLE generation_runs ADD COLUMN batch_id INTEGER
    REFERENCES generation_batches(id);
ALTER TABLE generation_runs ADD COLUMN batch_position INTEGER
    CHECK (batch_position IS NULL OR batch_position BETWEEN 1 AND 24);
ALTER TABLE generation_candidates ADD COLUMN batch_id INTEGER
    REFERENCES generation_batches(id);
ALTER TABLE generation_candidates ADD COLUMN batch_position INTEGER
    CHECK (batch_position IS NULL OR batch_position BETWEEN 1 AND 24);
ALTER TABLE generation_candidates ADD COLUMN checks_by TEXT;
ALTER TABLE generation_candidates ADD COLUMN checks_at TEXT;
ALTER TABLE generation_candidates ADD COLUMN decision_at TEXT;
ALTER TABLE generation_candidates ADD COLUMN deleted_at TEXT;
ALTER TABLE generation_candidates ADD COLUMN deletion_reason TEXT;
CREATE INDEX idx_generation_batches_product
    ON generation_batches(product_id, status);
CREATE UNIQUE INDEX idx_generation_batches_idempotency
    ON generation_batches(idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX idx_generation_runs_batch
    ON generation_runs(batch_id, batch_position);
CREATE UNIQUE INDEX idx_generation_runs_batch_position
    ON generation_runs(batch_id, batch_position)
    WHERE batch_id IS NOT NULL AND batch_position IS NOT NULL;
CREATE INDEX idx_generation_candidates_batch
    ON generation_candidates(batch_id, batch_position, status);
CREATE UNIQUE INDEX idx_generation_candidates_batch_position
    ON generation_candidates(batch_id, batch_position)
    WHERE batch_id IS NOT NULL AND batch_position IS NOT NULL;
"""

# v13 (22. 12. 2026, bod 128): denní kvótový ledger Cloudflare.
# Rezervace se zapisuje před síťovým voláním a drží odhad neuronů
# proti internímu stropu; po generování se uzavře jako committed/
# partial/failed_unknown. Běhy generování odkazují na ledger, aby
# se spotřeba nepočítala dvakrát. Tajemství v tabulce nejsou.
_SCHEMA_V13 = """
CREATE TABLE generation_quota_ledger (
    id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    quota_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'committed', 'partial',
                          'released', 'expired', 'failed',
                          'failed_unknown')),
    batch_id INTEGER REFERENCES generation_batches(id),
    product_id INTEGER REFERENCES products(id),
    image_count INTEGER NOT NULL CHECK (image_count > 0),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    estimated_neurons REAL NOT NULL CHECK (estimated_neurons >= 0),
    actual_neurons REAL CHECK (actual_neurons IS NULL
                                OR actual_neurons >= 0),
    charged_neurons REAL NOT NULL DEFAULT 0
        CHECK (charged_neurons >= 0),
    actor TEXT NOT NULL DEFAULT 'muse'
        CHECK (actor IN ('owner', 'muse', 'system')),
    idempotency_key TEXT,
    error_code TEXT,
    error_message TEXT,
    reserved_at TEXT NOT NULL,
    generation_started_at TEXT,
    expires_at TEXT NOT NULL,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
ALTER TABLE generation_runs ADD COLUMN quota_ledger_id INTEGER
    REFERENCES generation_quota_ledger(id);
CREATE INDEX idx_generation_quota_date_status
    ON generation_quota_ledger(quota_date, status);
CREATE INDEX idx_generation_quota_batch
    ON generation_quota_ledger(batch_id, status);
CREATE UNIQUE INDEX idx_generation_quota_idempotency
    ON generation_quota_ledger(idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX idx_generation_runs_quota_ledger
    ON generation_runs(quota_ledger_id);
"""

# v14 (24. 12. 2026, bod 133): denní API snapshoty aktivních listingů.
# Kumulativní views/num_favorers z Etsy API se evidují odděleně od
# Etsy Stats visits/zdrojů/frází. Jeden řádek na listing a UTC den;
# opakovaný sběr téhož dne řádek aktualizuje, nevytváří duplicitní
# přírůstek. Chybějící hodnota zůstává NULL (neznámá), nikdy nula.
_SCHEMA_V14 = """
CREATE TABLE listing_api_snapshots (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER REFERENCES listings(id),
    etsy_listing_id INTEGER NOT NULL CHECK (etsy_listing_id > 0),
    snapshot_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    views INTEGER CHECK (views IS NULL OR views >= 0),
    num_favorers INTEGER CHECK (num_favorers IS NULL OR num_favorers >= 0),
    state TEXT NOT NULL DEFAULT 'active' CHECK (state = 'active'),
    source TEXT NOT NULL DEFAULT 'etsy_api',
    title TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (etsy_listing_id, snapshot_date)
);
CREATE INDEX idx_listing_api_snapshots_listing_date
    ON listing_api_snapshots(etsy_listing_id, snapshot_date);
CREATE INDEX idx_listing_api_snapshots_date
    ON listing_api_snapshots(snapshot_date);
"""

# v15 (25. 12. 2026, body 135–142): autonomní politika a audit
# rozhodnutí, pipeline běhy/kroky, Drive delivery evidence, scheduler/
# watchdog, objednávky/recenze, experimenty a listing operace/FX.
# Schémata vlastní jednotlivé manager moduly; migrace je jen spojuje,
# aby se definice tabulek neduplikovala. Výchozí politika i úlohy jsou
# vypnuté a aktivace autonomie zůstává výhradně na majiteli v GUI.
from manager.autonomy import SCHEMA_V15_POLICY_SQL as _SCHEMA_V15_POLICY
from manager.drive_delivery import SCHEMA_V15_DELIVERY_SQL as _SCHEMA_V15_DELIVERY
from manager.experiments_autonomy import (
    SCHEMA_V15_EXPERIMENTS_SQL as _SCHEMA_V15_EXPERIMENTS,
)
from manager.listing_ops import SCHEMA_V15_LISTING_OPS_SQL as _SCHEMA_V15_LISTING_OPS
from manager.orders import SCHEMA_V15_ORDERS_SQL as _SCHEMA_V15_ORDERS
from manager.pipeline import SCHEMA_V15_PIPELINE_SQL as _SCHEMA_V15_PIPELINE
from manager.scheduler import SCHEMA_V15_SCHEDULER_SQL as _SCHEMA_V15_SCHEDULER

_SCHEMA_V15 = "\n".join((
    _SCHEMA_V15_POLICY,
    _SCHEMA_V15_PIPELINE,
    _SCHEMA_V15_DELIVERY,
    _SCHEMA_V15_SCHEDULER,
    _SCHEMA_V15_ORDERS,
    _SCHEMA_V15_EXPERIMENTS,
    _SCHEMA_V15_LISTING_OPS,
))

# Verze migrací: (číslo verze, SQL). Nové migrace se přidávají na konec,
# existující se nikdy neupravují.
MIGRATIONS: list[tuple[int, str]] = [
    (1, _SCHEMA_V1),
    (2, _SCHEMA_V2),
    (3, _SCHEMA_V3),
    (4, _SCHEMA_V4),
    (5, _SCHEMA_V5),
    (6, _SCHEMA_V6),
    (7, _SCHEMA_V7),
    (8, _SCHEMA_V8),
    (9, _SCHEMA_V9),
    (10, _SCHEMA_V10),
    (11, _SCHEMA_V11),
    (12, _SCHEMA_V12),
    (13, _SCHEMA_V13),
    (14, _SCHEMA_V14),
    (15, _SCHEMA_V15),
]


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Otevře spojení s databází (cizí klíče zapnuté, řádky jako dict-like).

    Souborová DB běží v WAL režimu a s busy_timeout 5 s (body 95 a
    107): souběžné zápisy GUI+MCP se serializují čekáním místo chyby
    „database is locked“ a čtenáři neblokují zapisovatele. WAL se
    nezapíná pro ``:memory:``. Obnova DB (manager.backup) proto musí
    mazat vedlejší -wal/-shm soubory a běžet jen při zastavené
    aplikaci.
    """
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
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


def _applied_versions(conn: sqlite3.Connection) -> list[int]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if not exists:
        return []
    return [int(row[0]) for row in conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version")]


def _validate_migrations(all_migrations, applied: list[int]) -> list[tuple[int, str]]:
    """Ověří souvislou řadu verzí a vrátí čekající migrace.

    Aplikované verze musí tvořit řadu 1..N bez mezer, verze v DB
    nesmí být vyšší než nejvyšší známá migrace a čekající migrace
    musí navazovat přesně na aktuální verzi (žádné díry ani duplicity).
    Jinak se nic neaplikuje — nesouvislá řada znamená poškozenou
    nebo cizí databázi a tiché pokračování by ji mohlo zničit.
    """
    versions = []
    for version, sql in all_migrations:
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            raise ValueError(f"Neplatná verze migrace: {version!r}.")
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError(f"Migrace {version} nemá SQL.")
        versions.append(version)
    if len(set(versions)) != len(versions):
        raise ValueError("Řada migrací obsahuje duplicitní verze.")
    ordered = sorted(all_migrations, key=lambda item: item[0])
    known = [version for version, _ in ordered]
    if known and known != list(range(known[0], known[-1] + 1)):
        raise ValueError(
            f"Řada migrací není souvislá: {known}. Chybějící verze "
            "nelze přeskočit.")
    if applied != list(range(1, len(applied) + 1)):
        raise ValueError(
            f"Aplikované verze schématu nejsou souvislá řada od 1: {applied}. "
            "Databáze může být poškozená; migrace se neaplikují.")
    before = applied[-1] if applied else 0
    if before and (not known or before > known[-1]):
        raise ValueError(
            f"Verze databáze {before} je vyšší než nejvyšší známá migrace "
            f"{known[-1] if known else 0}; databázi vytvořila novější "
            "verze aplikace a starší kód ji nesmí měnit.")
    pending = [(version, sql) for version, sql in ordered if version > before]
    if pending and pending[0][0] != before + 1:
        raise ValueError(
            f"Řada migrací není souvislá: po verzi {before} následuje "
            f"{pending[0][0]}, chybí verze {before + 1}.")
    return pending


def _split_sql(script: str) -> list[str]:
    """Rozdělí SQL skript na jednotlivé příkazy.

    executescript() by implicitně commitnul otevřenou transakci,
    takže atomická migrace musí příkazy spouštět po jednom uvnitř
    explicitní transakce. Středníky v řetězcích/komentářích a uvnitř
    těla triggeru (BEGIN … END) příkaz neukončují — o úplnosti
    rozhoduje sqlite3.complete_statement().
    """
    statements = []
    start = 0
    index = 0
    quote = None
    while index < len(script):
        char = script[index]
        nxt = script[index + 1] if index + 1 < len(script) else ""
        if quote:
            if char == quote:
                if nxt == quote:  # zdvojená uvozovka uvnitř řetězce
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in ("'", '"', "`"):
            quote = char
        elif char == "-" and nxt == "-":
            end = script.find("\n", index)
            index = len(script) if end == -1 else end
            continue
        elif char == "/" and nxt == "*":
            end = script.find("*/", index + 2)
            index = len(script) if end == -1 else end + 2
            continue
        elif char == ";":
            candidate = script[start:index + 1]
            if sqlite3.complete_statement(candidate):
                if candidate.strip(" \t\r\n;"):
                    statements.append(candidate)
                start = index + 1
        index += 1
    tail = script[start:].strip()
    if tail:
        statements.append(tail)
    return statements


def _backup(conn: sqlite3.Connection, db_path: Path,
            backup_dir: Path | None, from_version: int) -> Path:
    """Záloha databáze před migrací; vrací cestu k záloze.

    Používá SQLite backup API (konzistentní i u WAL a otevřených
    spojení, na rozdíl od kopie souboru) a unikátní název, aby se
    dvě zálohy v téže sekundě nepřepsaly.
    """
    target_dir = backup_dir or (db_path.parent / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    unique = uuid.uuid4().hex[:8]
    target = target_dir / f"{db_path.stem}-v{from_version}-{stamp}-{unique}{db_path.suffix}"
    tmp = target.with_suffix(target.suffix + ".tmp")
    dest = sqlite3.connect(tmp)
    try:
        conn.backup(dest)
    except BaseException:
        dest.close()
        tmp.unlink(missing_ok=True)
        raise
    dest.close()
    tmp.replace(target)
    return target


def migrate(
    db_path: str | Path = DEFAULT_DB_PATH,
    backup_dir: str | Path | None = None,
    migrations: list[tuple[int, str]] | None = None,
) -> dict:
    """Aplikuje čekající migrace. Idempotentní: bez čekajících migrací nic nedělá.

    Každá migrace běží atomicky v explicitní transakci
    (BEGIN IMMEDIATE … COMMIT) včetně zápisu verze do
    schema_migrations; při chybě se celá migrace vrátí zpět.
    Před aplikací na existující neprázdný soubor databáze se vždy
    vytvoří záloha (i když databáze ještě nemá žádnou verzi).
    Nesouvislá řada verzí nebo verze vyšší než známá se odmítne.
    Vrací slovník s verzí před/po, aplikovanými verzemi a cestou k záloze.
    """
    path = Path(db_path)
    all_migrations = MIGRATIONS if migrations is None else migrations
    # Existenci a velikost zjistit před otevřením: connect() soubor
    # založí, a nová/prázdná databáze se nezálohuje.
    existed_nonempty = str(path) != ":memory:" and path.is_file() \
        and path.stat().st_size > 0
    conn = connect(path)
    try:
        applied_versions = _applied_versions(conn)
        before = applied_versions[-1] if applied_versions else 0
        pending = _validate_migrations(all_migrations, applied_versions)
        backup_path = None
        if pending and existed_nonempty:
            backup_path = _backup(conn, path,
                                  Path(backup_dir) if backup_dir else None,
                                  before)
        # Ruční řízení transakcí: executescript ani implicitní
        # commit sqlite3 modulu nesmí transakci migrace rozbít.
        conn.isolation_level = None
        applied = []
        for version, sql in pending:
            # Přestavba tabulek (v7) vyžaduje oficiální SQLite postup:
            # cizí klíče vypnout před transakcí a legacy_alter_table,
            # aby RENAME nepřepsal odkazy v dětských tabulkách.
            rebuild = sql.lstrip().startswith(
                "-- manager:rebuild-foreign-keys-off")
            if rebuild:
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("PRAGMA legacy_alter_table = ON")
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = _applied_versions(conn)
                if current != list(range(1, version)):
                    raise ValueError(
                        "Verze databáze se před migrací změnila "
                        f"(aplikováno {current}, očekávána řada do "
                        f"{version - 1}); migrace se neaplikuje.")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations ("
                    "version INTEGER PRIMARY KEY, "
                    "applied_at TEXT NOT NULL DEFAULT (datetime('now')))")
                for statement in _split_sql(sql):
                    conn.execute(statement)
                if rebuild:
                    violations = conn.execute(
                        "PRAGMA foreign_key_check").fetchall()
                    if violations:
                        raise ValueError(
                            "Migrace by porušila cizí klíče "
                            f"({len(violations)} porušení); neaplikuje se.")
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)",
                    (version,))
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if rebuild:
                    conn.execute("PRAGMA legacy_alter_table = OFF")
                    conn.execute("PRAGMA foreign_keys = ON")
                raise
            conn.execute("COMMIT")
            if rebuild:
                conn.execute("PRAGMA legacy_alter_table = OFF")
                conn.execute("PRAGMA foreign_keys = ON")
            applied.append(version)
        return {
            "version_before": before,
            "version_after": current_version(conn),
            "applied": applied,
            "backup_path": str(backup_path) if backup_path else None,
        }
    finally:
        conn.close()

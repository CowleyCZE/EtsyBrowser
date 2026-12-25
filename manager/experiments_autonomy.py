"""Autonomní experimenty s listingy (bod 141): návrh, plán, vyhodnocení.

Modul je záměrně samostatný (jen standardní knihovna) a sám nikdy
nevolá Etsy ani síť. Živou změnu provede koordinátor existujícími
nástroji pro verzi/update listingu (title/tags) a změnu ceny (price),
a to jen po ``allow`` z autonomní politiky (``manager.autonomy``):

1. :func:`propose_experiment` zapíše návrh (status ``proposed``)
   včetně výchozí hodnoty a výchozích kumulativních metrik.
2. :func:`plan_experiment_action` bez ``allow`` (včetně ``deny``,
   chybějící evaluace a ``allow`` bez verze politiky) vrací jen
   ``needs_owner`` a experiment tak i označí; s ``allow`` vrátí přesný
   plán změny i rollback hodnoty, ale nic neprovede.
3. Po provedení koordinátorem :func:`record_applied` eviduje
   aplikovanou hodnotu, verzi politiky a čas startu (``running``).
4. :func:`record_evaluation` po ``evaluate_after_days`` porovná
   přírůstky metrik s výchozím obdobím: ``keep`` experiment uzavře
   (``completed``), ``rollback`` ho nechá běžet do provedení
   rollbacku a ``inconclusive`` ho nechá běžet dál (u chybějících/
   resetovaných dat ``needs_owner``).
5. Rollback má stejný režim jako aplikace: :func:`plan_rollback`
   bez ``allow`` vrací jen ``needs_owner`` a
   :func:`record_rolled_back` eviduje provedení koordinátorem.

Metriky jsou kumulativní čítače (snapshoty ``views``/``num_favorers``
z bodu 133, objednávky/tržby z orders/traffic evidence). Chybějící
hodnota je neznámá (``None``), nikdy nula; pokles čítače znamená
reset a přírůstek nelze určit. Rozhodnutí keep/rollback vyžaduje
v baseline i ``period`` — přírůstky za výchozí období před změnou
(``{"days": 14, "views": ..., "favorites": ..., "orders": ...,
"revenue": ...}``); bez něj je výsledek poctivě ``inconclusive``,
protože samotný přírůstek po změně neříká, zda je lepší než před ní.
Poptávka ani elasticita se nikde nevymýšlí.

Tabulku přidává migrace v15 koordinátora; doporučené DDL je
:data:`SCHEMA_V15_EXPERIMENTS_SQL` (lze použít i přes
:func:`ensure_schema`). Jeden listing smí mít nejvýš jeden běžící
experiment (částečný unikátní index), aby se změny nepletly.
"""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

EXPERIMENT_TYPES = ("title", "tags", "price")
STATUSES = ("proposed", "running", "completed", "rolled_back",
            "needs_owner")
DECISIONS = ("keep", "rollback", "inconclusive")

# Limity Etsy pro titulek a tagy; cena je interní rozumný strop.
MAX_TITLE_CHARS = 140
MAX_TAGS = 13
MAX_TAG_CHARS = 20
MAX_PRICE = Decimal("10000")
MAX_EVALUATE_AFTER_DAYS = 365

# Výchozí prahy vyhodnocení: aspoň týden a aspoň 100 nových zobrazení,
# jinak je vzorek příliš malý na rozhodnutí.
DEFAULT_MIN_DAYS = 7
DEFAULT_MIN_VIEWS = 100
# Materiální zhoršení primární metriky = rollback; keep vyžaduje
# žádné materiální zhoršení a aspoň jedno materiální zlepšení.
ROLLBACK_RELATIVE_DROP = -0.20
KEEP_MAX_RELATIVE_DROP = -0.05
KEEP_MIN_RELATIVE_GAIN = 0.05

SCHEMA_V15_EXPERIMENTS_SQL = """
CREATE TABLE IF NOT EXISTS listing_experiments (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    etsy_listing_id INTEGER
        CHECK (etsy_listing_id IS NULL OR etsy_listing_id > 0),
    experiment_type TEXT NOT NULL
        CHECK (experiment_type IN ('title', 'tags', 'price')),
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'running', 'completed',
                          'rolled_back', 'needs_owner')),
    baseline_json TEXT NOT NULL,
    proposed_json TEXT NOT NULL,
    applied_json TEXT,
    policy_version INTEGER
        CHECK (policy_version IS NULL OR policy_version > 0),
    started_at TEXT,
    evaluate_after_days INTEGER NOT NULL DEFAULT 14
        CHECK (evaluate_after_days BETWEEN 1 AND 365),
    evaluated_at TEXT,
    result_json TEXT,
    rollback_json TEXT,
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (status != 'running' OR started_at IS NOT NULL),
    CHECK (evaluated_at IS NULL OR started_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_listing_experiments_listing_status
    ON listing_experiments(listing_id, status);
CREATE INDEX IF NOT EXISTS idx_listing_experiments_status_started
    ON listing_experiments(status, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_listing_experiments_one_running
    ON listing_experiments(listing_id) WHERE status = 'running';
"""

_METRIC_ALIASES = {
    "views": ("views",),
    "favorites": ("favorites", "num_favorers", "favorers"),
    "orders": ("orders", "orders_count"),
    "revenue": ("revenue", "revenue_amount", "revenue_eur"),
}
_SECRET_MARKERS = ("token", "password", "passwd", "secret", "api_key",
                   "api-key", "apikey", "private_key", "credential")
_BASELINE_EXTRA_KEYS = frozenset({
    "metrics", "etsy_listing_id", "listing_version", "source",
    "captured_at",
})
_APPLIED_EXTRA_KEYS = frozenset({
    "listing_version", "etsy_listing_id", "applied_at", "source",
    "tool", "note",
})
_ROLLBACK_EXTRA_KEYS = frozenset({
    "listing_version", "etsy_listing_id", "rolled_back_at", "source",
    "tool", "note", "policy_version",
})

__all__ = [
    "SCHEMA_V15_EXPERIMENTS_SQL", "EXPERIMENT_TYPES", "STATUSES",
    "DECISIONS", "ensure_schema", "evaluate_metrics",
    "propose_experiment", "get_experiment", "list_experiments",
    "plan_experiment_action", "record_applied", "record_evaluation",
    "plan_rollback", "record_rolled_back", "repricing_proposal",
]


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Vytvoří tabulku v15, pokud chybí (migrace koordinátora je hlavní cesta)."""
    conn.executescript(SCHEMA_V15_EXPERIMENTS_SQL)
    conn.commit()


# ---------------------------------------------------------------------------
# Pomocné funkce: čas, JSON, řádky
# ---------------------------------------------------------------------------

def _now(now=None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        moment = now
    elif isinstance(now, date):
        moment = datetime(now.year, now.month, now.day)
    elif isinstance(now, str) and now.strip():
        text = now.strip().replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(f"Neplatný čas: {now!r}.") from None
    else:
        raise ValueError(f"Neplatný čas: {now!r}.")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _parse_json(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _row_dict(cursor, row) -> dict:
    return dict(zip([col[0] for col in cursor.description], row))


def _experiment_dict(row: dict) -> dict:
    result = dict(row)
    for field, target in (("baseline_json", "baseline"),
                          ("proposed_json", "proposed"),
                          ("applied_json", "applied"),
                          ("result_json", "result"),
                          ("rollback_json", "rollback")):
        result[target] = _parse_json(result.get(field))
    return result


def _get_row(conn, experiment_id) -> dict:
    if isinstance(experiment_id, bool) \
            or not isinstance(experiment_id, int):
        raise ValueError("experiment_id musí být celé číslo.")
    cursor = conn.execute(
        "SELECT * FROM listing_experiments WHERE id = ?",
        (experiment_id,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f"Experiment {experiment_id} neexistuje.")
    return _row_dict(cursor, row)


def get_experiment(conn: sqlite3.Connection, experiment_id: int) -> dict:
    """Jeden experiment včetně rozparsovaných JSON polí."""
    return _experiment_dict(_get_row(conn, experiment_id))


def list_experiments(conn: sqlite3.Connection, listing_id=None,
                     status=None) -> list[dict]:
    """Experimenty, volitelně podle listingu a stavu (nejstarší první)."""
    if status is not None and status not in STATUSES:
        raise ValueError(f"Neznámý stav experimentu: {status!r}.")
    sql = "SELECT * FROM listing_experiments WHERE 1 = 1"
    params: list = []
    if listing_id is not None:
        sql += " AND listing_id = ?"
        params.append(listing_id)
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    cursor = conn.execute(sql + " ORDER BY id", params)
    return [_experiment_dict(_row_dict(cursor, row))
            for row in cursor.fetchall()]


def _check_no_secrets(mapping: dict, label: str) -> None:
    for key in mapping:
        if not isinstance(key, str) or any(
                marker in key.lower() for marker in _SECRET_MARKERS):
            raise ValueError(f"{label} nesmí obsahovat tajemství.")


def _positive_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} musí být kladné celé číslo.")
    return value


# ---------------------------------------------------------------------------
# Validace hodnoty experimentu (title / tags / price)
# ---------------------------------------------------------------------------

def _validate_title(value) -> str:
    if not isinstance(value, str):
        raise ValueError("Titulek musí být řetězec.")
    title = " ".join(value.split())
    if not title:
        raise ValueError("Titulek nesmí být prázdný.")
    if len(title) > MAX_TITLE_CHARS:
        raise ValueError(
            f"Titulek má {len(title)} znaků; limit Etsy je "
            f"{MAX_TITLE_CHARS}.")
    if any(ord(char) < 32 for char in value):
        raise ValueError("Titulek nesmí obsahovat řídicí znaky.")
    return title


def _validate_tags(value) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        parsed = _parse_json(text) if text.startswith("[") else None
        value = parsed if isinstance(parsed, list) else [
            part for part in text.split(",")]
    if not isinstance(value, (list, tuple)):
        raise ValueError("Tagy musí být seznam řetězců.")
    tags = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Každý tag musí být řetězec.")
        tag = " ".join(item.split())
        if not tag:
            raise ValueError("Tag nesmí být prázdný.")
        if len(tag) > MAX_TAG_CHARS:
            raise ValueError(
                f"Tag {tag!r} má {len(tag)} znaků; limit Etsy je "
                f"{MAX_TAG_CHARS}.")
        if "," in tag or any(ord(char) < 32 for char in item):
            raise ValueError(f"Tag {tag!r} nesmí obsahovat čárku "
                             "ani řídicí znaky.")
        if tag.lower() in seen:
            raise ValueError(f"Duplicitní tag: {tag!r}.")
        seen.add(tag.lower())
        tags.append(tag)
    if not tags:
        raise ValueError("Experiment s tagy potřebuje aspoň jeden tag.")
    if len(tags) > MAX_TAGS:
        raise ValueError(
            f"Tagů je {len(tags)}; limit Etsy je {MAX_TAGS}.")
    return tags


def _validate_price(value) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError("Cena musí být kladné číslo.")
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Cena musí být kladné číslo, ne {value!r}.") \
            from None
    if not price.is_finite() or price <= 0:
        raise ValueError(f"Cena musí být kladné číslo, ne {value!r}.")
    if price > MAX_PRICE:
        raise ValueError(f"Cena {value!r} přesahuje strop {MAX_PRICE}.")
    if price != price.quantize(Decimal("0.01")):
        raise ValueError("Cena smí mít nejvýš dvě desetinná místa.")
    return float(price)


def _validate_currency(value) -> str:
    currency = str(value or "").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise ValueError(f"Měna musí být třípísmenný kód, ne {value!r}.")
    return currency


def _core_value(experiment_type: str, raw, label: str,
                extra_keys=frozenset()) -> tuple[dict, dict]:
    """Normalizuje hodnotu na (jádro, extra auditní klíče).

    Přijímá holou hodnotu (řetězec/seznam/číslo) i dict s jádrem.
    Neznámé klíče v dictu odmítne: experiment mění právě jednu věc
    a další změna se do návrhu nesmí propašovat.
    """
    if experiment_type == "title":
        if isinstance(raw, str):
            return {"title": _validate_title(raw)}, {}
        core_keys = {"title"}
    elif experiment_type == "tags":
        if isinstance(raw, (list, tuple)):
            return {"tags": _validate_tags(raw)}, {}
        core_keys = {"tags"}
    else:  # price
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return {"price": _validate_price(raw)}, {}
        core_keys = {"price", "currency"}
    if not isinstance(raw, dict):
        raise ValueError(f"{label} musí být dict nebo holá hodnota "
                         f"pro typ {experiment_type}.")
    _check_no_secrets(raw, label)
    unknown = set(raw) - core_keys - set(extra_keys)
    if unknown:
        raise ValueError(
            f"{label} obsahuje nepovolené klíče {sorted(unknown)}; "
            f"experiment typu {experiment_type} mění jen "
            f"{sorted(core_keys)}.")
    extra = {key: raw[key] for key in extra_keys if key in raw}
    if experiment_type == "title":
        if "title" not in raw:
            raise ValueError(f"{label} musí obsahovat title.")
        return {"title": _validate_title(raw["title"])}, extra
    if experiment_type == "tags":
        if "tags" not in raw:
            raise ValueError(f"{label} musí obsahovat tags.")
        return {"tags": _validate_tags(raw["tags"])}, extra
    if "price" not in raw:
        raise ValueError(f"{label} musí obsahovat price.")
    core = {"price": _validate_price(raw["price"])}
    if raw.get("currency") is not None:
        core["currency"] = _validate_currency(raw["currency"])
    return core, extra


def _same_core(experiment_type: str, left: dict, right: dict) -> bool:
    if experiment_type == "tags":
        return [tag.lower() for tag in left["tags"]] == \
            [tag.lower() for tag in right["tags"]]
    if experiment_type == "price":
        return left["price"] == right["price"] and \
            left.get("currency") == right.get("currency")
    return left["title"] == right["title"]


# ---------------------------------------------------------------------------
# Metriky a vyhodnocení
# ---------------------------------------------------------------------------

def _metric_value(metrics, name: str):
    """Hodnota metriky z dictu (aliasy); chybějící/None = neznámá."""
    if not isinstance(metrics, dict):
        return None
    for alias in _METRIC_ALIASES[name]:
        if alias in metrics and metrics[alias] is not None:
            value = metrics[alias]
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value < 0:
                raise ValueError(
                    f"Metrika {name} musí být nezáporné konečné "
                    f"číslo nebo None, ne {value!r}.")
            return float(value)
    return None


def _period_baseline(baseline) -> dict | None:
    """Výchozí období z baseline['period'] (přírůstky před změnou)."""
    if not isinstance(baseline, dict):
        return None
    period = baseline.get("period") or baseline.get("baseline_period")
    if period is None:
        return None
    if not isinstance(period, dict):
        raise ValueError("baseline period musí být dict přírůstků "
                         "za výchozí období.")
    days = period.get("days", period.get("period_days"))
    if isinstance(days, bool) or not isinstance(days, (int, float)) \
            or not math.isfinite(days) or days <= 0:
        raise ValueError("baseline period musí mít kladné days.")
    return {"days": float(days),
            **{name: _metric_value(period, name)
               for name in _METRIC_ALIASES}}


def evaluate_metrics(baseline, current, days, *,
                     experiment_type=None,
                     min_days=DEFAULT_MIN_DAYS,
                     min_views=DEFAULT_MIN_VIEWS) -> dict:
    """Vyhodnotí přírůstky kumulativních metrik za ``days`` dní.

    ``baseline``/``current`` jsou dict kumulativních čítačů
    (views, favorites/num_favorers, orders, revenue); baseline může
    nést ``period`` s přírůstky za výchozí období před změnou.
    Vrací přírůstky, denní sazby, konverzi (objednávky/zobrazení,
    jen když ji lze spočítat), seznamy unknown/reset metrik
    a rozhodnutí keep/rollback/inconclusive s důvody.

    Inconclusive je výsledek při nedosažené minimální době/vzorku,
    chybějících či resetovaných čítačích a bez výchozího období —
    z pouhého přírůstku po změně se zlepšení tvrdit nedá.
    """
    if experiment_type is not None \
            and experiment_type not in EXPERIMENT_TYPES:
        raise ValueError(f"Neznámý typ experimentu: {experiment_type!r}.")
    if isinstance(days, bool) or not isinstance(days, (int, float)) \
            or not math.isfinite(days) or days < 0:
        raise ValueError("days musí být nezáporné konečné číslo.")
    for label, value in (("min_days", min_days), ("min_views", min_views)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or value < 0:
            raise ValueError(f"{label} musí být nezáporné konečné číslo.")
    if baseline is not None and not isinstance(baseline, dict):
        raise ValueError("baseline musí být dict metrik.")
    if current is not None and not isinstance(current, dict):
        raise ValueError("current musí být dict metrik.")

    metrics = {}
    unknown, reset = [], []
    for name in _METRIC_ALIASES:
        before = _metric_value(baseline, name)
        after = _metric_value(current, name)
        entry = {"baseline": before, "current": after,
                 "increment": None, "per_day": None,
                 "status": "unknown"}
        if before is None or after is None:
            unknown.append(name)
        elif after < before:
            entry["status"] = "reset"
            reset.append(name)
        else:
            increment = after - before
            entry["increment"] = round(increment, 4)
            entry["per_day"] = round(increment / days, 6) if days else None
            entry["status"] = "ok"
        metrics[name] = entry

    views_inc = metrics["views"]["increment"]
    orders_inc = metrics["orders"]["increment"]
    favorites_inc = metrics["favorites"]["increment"]
    revenue_inc = metrics["revenue"]["increment"]
    conversion = (round(orders_inc / views_inc, 6)
                  if views_inc and orders_inc is not None else None)
    favorite_rate = (round(favorites_inc / views_inc, 6)
                     if views_inc and favorites_inc is not None else None)
    result = {
        "decision": "inconclusive",
        "reasons": [],
        "days": float(days),
        "min_days": float(min_days),
        "min_views": float(min_views),
        "experiment_type": experiment_type,
        "metrics": metrics,
        "increments": {name: metrics[name]["increment"]
                       for name in metrics},
        "conversion_rate": conversion,
        "favorite_rate": favorite_rate,
        "revenue_per_view": (round(revenue_inc / views_inc, 6)
                             if views_inc and revenue_inc is not None
                             else None),
        "revenue_per_order": (round(revenue_inc / orders_inc, 4)
                              if orders_inc and revenue_inc is not None
                              else None),
        "unknown": unknown,
        "reset": reset,
        "baseline_period": None,
        "signals": [],
    }

    reasons = result["reasons"]
    if days < min_days:
        reasons.append("minimum_duration_not_reached")
    if reset:
        reasons.append("counter_reset:" + ",".join(reset))
    if metrics["views"]["status"] == "unknown" \
            or metrics["orders"]["status"] == "unknown":
        reasons.append("missing_metrics:views_or_orders")
    if views_inc is not None and views_inc < min_views:
        reasons.append("insufficient_sample:views")
    if reasons:
        return result

    period = _period_baseline(baseline)
    result["baseline_period"] = period
    if period is None:
        reasons.append("baseline_period_missing")
        return result
    if period["views"] is None or period["views"] < min_views:
        reasons.append("insufficient_baseline_sample:views")
        return result

    def rate(increment, span):
        return increment / span if increment is not None and span else None

    period_conversion = (period["orders"] / period["views"]
                         if period["orders"] is not None
                         and period["views"] else None)
    period_favorite_rate = (period["favorites"] / period["views"]
                            if period["favorites"] is not None
                            and period["views"] else None)
    candidates = {
        "views_per_day": (rate(period["views"], period["days"]),
                          rate(views_inc, days)),
        "favorite_rate": (period_favorite_rate, favorite_rate),
        "conversion_rate": (period_conversion, conversion),
        "revenue_per_day": (rate(period["revenue"], period["days"]),
                            rate(revenue_inc, days)),
        "orders_per_day": (rate(period["orders"], period["days"]),
                           rate(orders_inc, days)),
    }
    if experiment_type in ("title", "tags"):
        primary = ("views_per_day", "favorite_rate")
    elif experiment_type == "price":
        primary = ("conversion_rate", "revenue_per_day")
    else:
        primary = ("conversion_rate", "revenue_per_day", "views_per_day")

    signals = []
    for name in primary:
        before_rate, after_rate = candidates[name]
        signal = {"metric": name, "baseline_rate": before_rate,
                  "current_rate": after_rate, "relative_change": None,
                  "improvement_from_zero": False}
        if before_rate is None or after_rate is None:
            reasons.append(f"missing_primary_metric:{name}")
        elif before_rate == 0:
            signal["improvement_from_zero"] = after_rate > 0
            if after_rate == 0:
                reasons.append(f"no_signal:{name}")
        else:
            signal["relative_change"] = round(
                (after_rate - before_rate) / before_rate, 6)
        signals.append(signal)
    result["signals"] = signals
    if reasons:
        return result

    drops = [signal for signal in signals
             if signal["relative_change"] is not None
             and signal["relative_change"] <= ROLLBACK_RELATIVE_DROP]
    if drops:
        result["decision"] = "rollback"
        reasons.extend(f"material_drop:{signal['metric']}"
                       for signal in drops)
        return result
    gains = [signal for signal in signals
             if signal["improvement_from_zero"]
             or (signal["relative_change"] is not None
                 and signal["relative_change"] >= KEEP_MIN_RELATIVE_GAIN)]
    harmful = [signal for signal in signals
               if signal["relative_change"] is not None
               and signal["relative_change"] < KEEP_MAX_RELATIVE_DROP]
    if gains and not harmful:
        result["decision"] = "keep"
        reasons.extend(f"material_gain:{signal['metric']}"
                       for signal in gains)
        return result
    reasons.append("mixed_or_no_material_change")
    return result


# ---------------------------------------------------------------------------
# Návrh experimentu
# ---------------------------------------------------------------------------

def _listing_row(conn, listing_id: int) -> dict | None:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'listings'").fetchone()
    if not exists:
        return None
    cursor = conn.execute("SELECT * FROM listings WHERE id = ?",
                          (listing_id,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    return _row_dict(cursor, row)


def _baseline_from_listing(experiment_type: str, listing: dict | None):
    """Výchozí hodnota z řádku listings, když ji baseline nenese."""
    if not listing:
        return None
    if experiment_type == "title" and listing.get("title"):
        return {"title": _validate_title(listing["title"])}
    if experiment_type == "tags" and listing.get("tags"):
        return {"tags": _validate_tags(listing["tags"])}
    if experiment_type == "price" and listing.get("price") is not None:
        core = {"price": _validate_price(listing["price"])}
        if listing.get("currency"):
            core["currency"] = _validate_currency(listing["currency"])
        return core
    return None


def propose_experiment(conn: sqlite3.Connection, listing_id: int,
                       experiment_type: str, proposed, baseline,
                       evaluate_after_days: int = 14,
                       idempotency_key: str = "") -> dict:
    """Zapíše návrh experimentu (``proposed``); nic na Etsy nemění.

    ``proposed``/``baseline``: dict s jádrem typu (title/tags/price),
    nebo holá hodnota. Baseline může navíc nést ``metrics``
    (kumulativní čítače včetně ``period``), ``etsy_listing_id``,
    ``listing_version``, ``source`` a ``captured_at``; chybějící
    jádro baseline se doplní z řádku ``listings``. Návrh shodný
    s výchozí hodnotou, neplatný titulek/tagy/cena, neexistující
    listing a další návrh při běžícím experimentu téhož listingu
    se odmítnou. Idempotence: stejný klíč + stejný návrh vrací
    původní experiment (``idempotent_replay=True``), jiný návrh
    se stejným klíčem je konflikt.
    """
    listing_id = _positive_int(listing_id, "listing_id")
    if experiment_type not in EXPERIMENT_TYPES:
        raise ValueError(
            f"Typ experimentu musí být jeden z {EXPERIMENT_TYPES}.")
    if isinstance(evaluate_after_days, bool) \
            or not isinstance(evaluate_after_days, int) \
            or not 1 <= evaluate_after_days <= MAX_EVALUATE_AFTER_DAYS:
        raise ValueError(
            f"evaluate_after_days musí být 1–{MAX_EVALUATE_AFTER_DAYS}.")
    if idempotency_key is None:
        idempotency_key = ""
    if not isinstance(idempotency_key, str) \
            or len(idempotency_key) > 128 or any(
                marker in idempotency_key.lower()
                for marker in _SECRET_MARKERS):
        raise ValueError("idempotency_key musí být krátký řetězec "
                         "bez tajemství.")
    key = idempotency_key or None

    listing = _listing_row(conn, listing_id)
    proposed_core, _ = _core_value(experiment_type, proposed, "Návrh")
    if isinstance(baseline, dict) and not (
            {"title", "tags", "price"} & set(baseline)):
        _check_no_secrets(baseline, "Baseline")
        unknown = set(baseline) - _BASELINE_EXTRA_KEYS
        if unknown:
            raise ValueError(
                f"Baseline obsahuje nepovolené klíče {sorted(unknown)}.")
        baseline_core = _baseline_from_listing(experiment_type, listing)
        if baseline_core is None:
            raise ValueError(
                "Baseline musí obsahovat výchozí hodnotu; z listingu "
                "ji nelze doplnit.")
        baseline_extra = {name: baseline[name]
                          for name in _BASELINE_EXTRA_KEYS
                          if name in baseline}
    else:
        baseline_core, baseline_extra = _core_value(
            experiment_type, baseline, "Baseline",
            extra_keys=_BASELINE_EXTRA_KEYS)

    if experiment_type == "price":
        currency = proposed_core.get("currency") \
            or baseline_core.get("currency") \
            or (listing or {}).get("currency") or "EUR"
        proposed_core["currency"] = _validate_currency(currency)
        baseline_core.setdefault("currency", proposed_core["currency"])
        if baseline_core["currency"] != proposed_core["currency"]:
            raise ValueError("Měna návrhu a baseline se liší; změna "
                             "měny není cenový experiment.")
    if _same_core(experiment_type, proposed_core, baseline_core):
        raise ValueError("Navrhovaná hodnota je shodná s výchozí; "
                         "experiment by nic neměnil.")

    metrics = baseline_extra.get("metrics")
    if metrics is not None:
        if not isinstance(metrics, dict) or not metrics:
            raise ValueError("baseline metrics musí být neprázdný dict "
                             "kumulativních čítačů.")
        _check_no_secrets(metrics, "Baseline metrics")
        for name in _METRIC_ALIASES:  # ověří typy/rozsahy čítačů
            _metric_value(metrics, name)
        _period_baseline(metrics)

    etsy_listing_id = baseline_extra.get("etsy_listing_id")
    if listing and listing.get("etsy_listing_id") is not None:
        if etsy_listing_id is not None \
                and int(etsy_listing_id) != int(listing["etsy_listing_id"]):
            raise ValueError(
                "etsy_listing_id v baseline nesouhlasí s listingem.")
        etsy_listing_id = int(listing["etsy_listing_id"])
    if etsy_listing_id is not None:
        etsy_listing_id = _positive_int(etsy_listing_id,
                                        "etsy_listing_id")

    baseline_stored = {**baseline_core, **baseline_extra}
    baseline_stored.pop("etsy_listing_id", None)
    proposed_json = _json_text(proposed_core)
    baseline_json = _json_text(baseline_stored)

    if key:
        cursor = conn.execute(
            "SELECT * FROM listing_experiments WHERE idempotency_key = ?",
            (key,))
        row = cursor.fetchone()
        if row is not None:
            existing = _row_dict(cursor, row)
            if existing["listing_id"] != listing_id \
                    or existing["experiment_type"] != experiment_type \
                    or existing["proposed_json"] != proposed_json \
                    or existing["baseline_json"] != baseline_json \
                    or existing["evaluate_after_days"] \
                    != evaluate_after_days:
                raise ValueError(
                    "Idempotency konflikt: klíč už patří jinému návrhu.")
            return {**_experiment_dict(existing),
                    "idempotent_replay": True}

    running = conn.execute(
        "SELECT id FROM listing_experiments WHERE listing_id = ? "
        "AND status = 'running'", (listing_id,)).fetchone()
    if running:
        raise ValueError(
            f"Listing {listing_id} už má běžící experiment "
            f"{running[0]}; další změna by výsledek znehodnotila.")
    try:
        with conn:
            cursor = conn.execute(
                "INSERT INTO listing_experiments (listing_id, "
                "etsy_listing_id, experiment_type, status, baseline_json, "
                "proposed_json, evaluate_after_days, idempotency_key) "
                "VALUES (?, ?, ?, 'proposed', ?, ?, ?, ?)",
                (listing_id, etsy_listing_id, experiment_type,
                 baseline_json, proposed_json, evaluate_after_days, key))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"Návrh experimentu nelze zapsat: {exc}") from exc
    return {**get_experiment(conn, cursor.lastrowid),
            "idempotent_replay": False}


# ---------------------------------------------------------------------------
# Plán akce / rollbacku podle politiky (modul politiku nikdy neobchází)
# ---------------------------------------------------------------------------

def _policy_gate(row: dict, policy_evaluation) -> tuple[bool, dict, list]:
    """(allow, sanitizovaná evaluace, důvody) — fail-closed.

    Allow platí jen pro dict s decision='allow' a kladnou verzí
    politiky; nesoulad akce (price_change u cenového experimentu)
    nebo entity s experimentem allow ruší.
    """
    reasons = []
    sanitized = {"decision": None, "policy_version": None,
                 "policy_id": None, "decision_id": None,
                 "reasons": [], "action": None}
    if not isinstance(policy_evaluation, dict):
        return False, sanitized, ["policy_evaluation_missing"]
    decision = policy_evaluation.get("decision")
    sanitized["decision"] = decision if isinstance(decision, str) else None
    version = policy_evaluation.get("policy_version")
    if isinstance(version, int) and not isinstance(version, bool) \
            and version > 0:
        sanitized["policy_version"] = version
    for field in ("policy_id", "decision_id"):
        value = policy_evaluation.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            sanitized[field] = value
    raw_reasons = policy_evaluation.get("reasons")
    if isinstance(raw_reasons, (list, tuple)):
        sanitized["reasons"] = [str(item)[:200]
                                for item in raw_reasons[:20]]
    action = policy_evaluation.get("action")
    sanitized["action"] = action if isinstance(action, str) else None
    if isinstance(policy_evaluation.get("inputs_hash"), str):
        sanitized["inputs_hash"] = \
            policy_evaluation["inputs_hash"][:128]

    if decision != "allow":
        reasons.append(f"policy_decision:{decision or 'missing'}")
    if sanitized["policy_version"] is None:
        reasons.append("policy_version_missing")
    if row["experiment_type"] == "price" and action is not None \
            and action != "price_change":
        reasons.append(f"policy_action_mismatch:{action}")
    entity_id = policy_evaluation.get("entity_id")
    if entity_id is not None and entity_id not in (
            row["listing_id"], row["id"]):
        reasons.append("policy_entity_mismatch")
    return not reasons, sanitized, reasons


def _append_policy_audit(conn, row: dict, sanitized: dict,
                         moment: datetime) -> None:
    result = _parse_json(row["result_json"]) or {}
    if not isinstance(result, dict):
        result = {}
    evaluations = result.get("policy_evaluations")
    if not isinstance(evaluations, list):
        evaluations = []
    evaluations.append({**sanitized, "recorded_at": _fmt(moment)})
    result["policy_evaluations"] = evaluations
    conn.execute(
        "UPDATE listing_experiments SET result_json = ?, "
        "updated_at = ? WHERE id = ?",
        (_json_text(result), _fmt(moment), row["id"]))


def _core_of_stored(experiment_type: str, stored: dict) -> dict:
    core, _ = _core_value(experiment_type, {
        key: stored[key] for key in ("title", "tags", "price", "currency")
        if key in stored}, "Uložená hodnota")
    return core


def _plan_dict(row: dict, sanitized: dict, changes: dict,
               rollback_values: dict, kind: str) -> dict:
    experiment_type = row["experiment_type"]
    return {
        "decision": "allow",
        "kind": kind,
        "experiment_id": row["id"],
        "listing_id": row["listing_id"],
        "etsy_listing_id": row["etsy_listing_id"],
        "experiment_type": experiment_type,
        # Koordinátor provede existujícími nástroji; modul sám
        # Etsy nevolá a plán není provedení.
        "coordinator_tool": ("price_change"
                             if experiment_type == "price"
                             else "listing_version_update"),
        "changes": changes,
        "rollback_values": rollback_values,
        "baseline": _parse_json(row["baseline_json"]),
        "proposed": _parse_json(row["proposed_json"]),
        "policy_version": sanitized["policy_version"],
        "policy_decision_id": sanitized["decision_id"],
        "evaluate_after_days": row["evaluate_after_days"],
        "applied_to_etsy": False,
        "requires_record_applied": kind == "apply",
    }


def plan_experiment_action(conn: sqlite3.Connection, experiment_id: int,
                           policy_evaluation) -> dict:
    """Plán aplikace návrhu podle evaluace politiky; nic neprovede.

    Bez ``allow`` s verzí politiky vrací jen ``needs_owner``
    (a experiment do tohoto stavu přepne, evaluaci auditovně
    zapíše do result_json). S ``allow`` vrátí přesnou změnu
    a rollback hodnoty pro koordinátora; status zůstává
    ``proposed``/``needs_owner`` do :func:`record_applied`.
    Běžící/uzavřený experiment znovu aplikovat nelze.
    """
    row = _get_row(conn, experiment_id)
    if row["status"] not in ("proposed", "needs_owner") \
            or row["started_at"]:
        raise ValueError(
            f"Experiment {experiment_id} ve stavu {row['status']} "
            "nelze aplikovat.")
    allow, sanitized, reasons = _policy_gate(row, policy_evaluation)
    moment = _now()
    with conn:
        _append_policy_audit(conn, row, sanitized, moment)
        if not allow:
            conn.execute(
                "UPDATE listing_experiments SET status = 'needs_owner', "
                "updated_at = ? WHERE id = ?",
                (_fmt(moment), experiment_id))
    if not allow:
        return {"decision": "needs_owner", "kind": "apply",
                "experiment_id": experiment_id,
                "listing_id": row["listing_id"],
                "experiment_type": row["experiment_type"],
                "status": "needs_owner", "reasons": reasons,
                "plan": None, "applied_to_etsy": False}
    baseline_core = _core_of_stored(
        row["experiment_type"], _parse_json(row["baseline_json"]))
    proposed_core = _core_of_stored(
        row["experiment_type"], _parse_json(row["proposed_json"]))
    plan = _plan_dict(row, sanitized, proposed_core, baseline_core,
                      "apply")
    return {**plan, "status": row["status"], "reasons": [],
            "plan": plan}


def plan_rollback(conn: sqlite3.Connection, experiment_id: int,
                  policy_evaluation=None) -> dict:
    """Plán rollbacku na baseline hodnoty; nic neprovede.

    Stejný režim jako aplikace: bez ``allow`` s verzí politiky jen
    ``needs_owner``. Plánovat lze běžící experiment (typicky po
    rozhodnutí rollback) a experiment čekající na majitele, který
    už běžel.
    """
    row = _get_row(conn, experiment_id)
    if not row["started_at"] or row["status"] not in (
            "running", "needs_owner", "completed"):
        raise ValueError(
            f"Experiment {experiment_id} ve stavu {row['status']} "
            "nelze vrátit zpět (neběžel).")
    allow, sanitized, reasons = _policy_gate(row, policy_evaluation)
    moment = _now()
    with conn:
        _append_policy_audit(conn, row, sanitized, moment)
        if not allow and row["status"] == "running":
            conn.execute(
                "UPDATE listing_experiments SET status = 'needs_owner', "
                "updated_at = ? WHERE id = ?",
                (_fmt(moment), experiment_id))
    if not allow:
        return {"decision": "needs_owner", "kind": "rollback",
                "experiment_id": experiment_id,
                "listing_id": row["listing_id"],
                "experiment_type": row["experiment_type"],
                "status": "needs_owner", "reasons": reasons,
                "plan": None, "applied_to_etsy": False}
    baseline_core = _core_of_stored(
        row["experiment_type"], _parse_json(row["baseline_json"]))
    applied = _parse_json(row["applied_json"]) or {}
    current_core = _core_of_stored(row["experiment_type"], applied) \
        if applied else _core_of_stored(
            row["experiment_type"], _parse_json(row["proposed_json"]))
    plan = _plan_dict(row, sanitized, baseline_core, current_core,
                      "rollback")
    return {**plan, "status": row["status"], "reasons": [],
            "plan": plan}


# ---------------------------------------------------------------------------
# Evidence provedení, vyhodnocení a rollbacku
# ---------------------------------------------------------------------------

def _require_policy_version(policy_version) -> int:
    if isinstance(policy_version, bool) \
            or not isinstance(policy_version, int) or policy_version <= 0:
        raise PermissionError(
            "Provedení lze evidovat jen s verzí politiky z allow "
            "evaluace; bez ní modul politiku neobchází.")
    return policy_version


def record_applied(conn: sqlite3.Connection, experiment_id: int,
                   applied, policy_version, now=None) -> dict:
    """Eviduje aplikaci provedenou koordinátorem; status ``running``.

    Aplikovaná hodnota musí přesně odpovídat návrhu (jiná hodnota
    je jiný experiment) a ``policy_version`` musí pocházet z allow
    evaluace. Extra auditní klíče: listing_version,
    etsy_listing_id, applied_at, source, tool, note. Opakovaný
    zápis téhož je idempotentní replay.
    """
    policy_version = _require_policy_version(policy_version)
    row = _get_row(conn, experiment_id)
    applied_core, extra = _core_value(
        row["experiment_type"], applied, "Aplikovaná hodnota",
        extra_keys=_APPLIED_EXTRA_KEYS)
    proposed_core = _core_of_stored(
        row["experiment_type"], _parse_json(row["proposed_json"]))
    if row["experiment_type"] == "price":
        applied_core.setdefault("currency",
                                proposed_core.get("currency"))
    if not _same_core(row["experiment_type"], applied_core,
                      proposed_core):
        raise ValueError(
            "Aplikovaná hodnota neodpovídá návrhu experimentu.")
    if extra.get("etsy_listing_id") is not None \
            and row["etsy_listing_id"] is not None \
            and int(extra["etsy_listing_id"]) != row["etsy_listing_id"]:
        raise ValueError("etsy_listing_id aplikace nesouhlasí "
                         "s experimentem.")
    moment = _now(now if now is not None else extra.get("applied_at"))
    if row["status"] == "running":
        stored = _parse_json(row["applied_json"]) or {}
        if row["policy_version"] == policy_version and _same_core(
                row["experiment_type"],
                _core_of_stored(row["experiment_type"], stored),
                applied_core):
            return {**get_experiment(conn, experiment_id),
                    "idempotent_replay": True}
        raise ValueError("Experiment už běží s jinou aplikací.")
    if row["status"] not in ("proposed", "needs_owner") \
            or row["started_at"]:
        raise ValueError(
            f"Experiment {experiment_id} ve stavu {row['status']} "
            "nelze spustit.")
    applied_stored = {**applied_core, **extra,
                      "policy_version": policy_version,
                      "recorded_at": _fmt(moment)}
    try:
        with conn:
            conn.execute(
                "UPDATE listing_experiments SET status = 'running', "
                "applied_json = ?, policy_version = ?, started_at = ?, "
                "updated_at = ? WHERE id = ?",
                (_json_text(applied_stored), policy_version,
                 _fmt(moment), _fmt(moment), experiment_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError(
            "Listing už má jiný běžící experiment; aplikace se "
            f"neeviduje ({exc}).") from exc
    return {**get_experiment(conn, experiment_id),
            "idempotent_replay": False}


def record_evaluation(conn: sqlite3.Connection, experiment_id: int,
                      current_metrics, now=None) -> dict:
    """Vyhodnotí běžící experiment z aktuálních kumulativních metrik.

    Minimální doba je ``evaluate_after_days`` od startu. ``keep``
    experiment uzavře (``completed``), ``rollback`` ho nechá běžet
    do rollbacku, ``inconclusive`` ho nechá běžet dál — kromě
    chybějících/resetovaných dat po uplynutí doby, kdy přejde do
    ``needs_owner`` (data musí doplnit majitel/koordinátor).
    Výsledek včetně vstupů a času se auditovně zapíše do
    result_json a evaluated_at.
    """
    row = _get_row(conn, experiment_id)
    if not row["started_at"] or row["status"] not in (
            "running", "needs_owner"):
        raise ValueError(
            f"Experiment {experiment_id} ve stavu {row['status']} "
            "nelze vyhodnotit (neběží).")
    if not isinstance(current_metrics, dict) or not current_metrics:
        raise ValueError("current_metrics musí být neprázdný dict "
                         "kumulativních čítačů.")
    _check_no_secrets(current_metrics, "Aktuální metriky")
    moment = _now(now)
    started = _now(row["started_at"])
    if moment < started:
        raise ValueError("Čas vyhodnocení je před startem experimentu.")
    days = round((moment - started).total_seconds() / 86400, 4)
    baseline = _parse_json(row["baseline_json"]) or {}
    baseline_metrics = baseline.get("metrics") or {}
    evaluation = evaluate_metrics(
        baseline_metrics, current_metrics, days,
        experiment_type=row["experiment_type"],
        min_days=row["evaluate_after_days"])
    previous = _parse_json(row["result_json"]) or {}
    result = {
        "decision": evaluation["decision"],
        "evaluation": evaluation,
        "baseline_metrics": baseline_metrics,
        "current_metrics": current_metrics,
        "days_elapsed": days,
        "evaluated_at": _fmt(moment),
        "policy_version": row["policy_version"],
        "policy_evaluations": previous.get("policy_evaluations", [])
        if isinstance(previous, dict) else [],
    }
    if evaluation["decision"] == "keep":
        status = "completed"
    elif evaluation["decision"] == "rollback":
        status = "running"
    elif days >= row["evaluate_after_days"] and (
            evaluation["unknown"] or evaluation["reset"]
            or "baseline_period_missing" in evaluation["reasons"]):
        status = "needs_owner"
    else:
        status = "running"
    with conn:
        conn.execute(
            "UPDATE listing_experiments SET status = ?, "
            "result_json = ?, evaluated_at = ?, updated_at = ? "
            "WHERE id = ?",
            (status, _json_text(result), _fmt(moment), _fmt(moment),
             experiment_id))
    return {**get_experiment(conn, experiment_id),
            "evaluation": evaluation, "decision": evaluation["decision"]}


def record_rolled_back(conn: sqlite3.Connection, experiment_id: int,
                       rollback=None, policy_version=None,
                       now=None) -> dict:
    """Eviduje rollback provedený koordinátorem; status ``rolled_back``.

    Vyžaduje verzi politiky z allow evaluace (parametr, nebo
    ``rollback['policy_version']``). Uvedená rollback hodnota musí
    odpovídat baseline. Opakovaný zápis je idempotentní replay.
    """
    if policy_version is None and isinstance(rollback, dict):
        policy_version = rollback.get("policy_version")
    policy_version = _require_policy_version(policy_version)
    row = _get_row(conn, experiment_id)
    baseline_core = _core_of_stored(
        row["experiment_type"], _parse_json(row["baseline_json"]))
    extra = {}
    if rollback is not None:
        rollback_core, extra = _core_value(
            row["experiment_type"], rollback, "Rollback hodnota",
            extra_keys=_ROLLBACK_EXTRA_KEYS)
        if row["experiment_type"] == "price":
            rollback_core.setdefault("currency",
                                     baseline_core.get("currency"))
        if not _same_core(row["experiment_type"], rollback_core,
                          baseline_core):
            raise ValueError(
                "Rollback hodnota neodpovídá baseline experimentu.")
    if row["status"] == "rolled_back":
        return {**get_experiment(conn, experiment_id),
                "idempotent_replay": True}
    if not row["started_at"] or row["status"] not in (
            "running", "needs_owner", "completed"):
        raise ValueError(
            f"Experiment {experiment_id} ve stavu {row['status']} "
            "nelze označit jako vrácený.")
    moment = _now(now if now is not None
                  else extra.get("rolled_back_at"))
    rollback_stored = {"values": baseline_core, **extra,
                       "policy_version": policy_version,
                       "recorded_at": _fmt(moment)}
    with conn:
        conn.execute(
            "UPDATE listing_experiments SET status = 'rolled_back', "
            "rollback_json = ?, updated_at = ? WHERE id = ?",
            (_json_text(rollback_stored), _fmt(moment), experiment_id))
    return {**get_experiment(conn, experiment_id),
            "idempotent_replay": False}


# ---------------------------------------------------------------------------
# Návrh přecenění z pozorovaných cen konkurence
# ---------------------------------------------------------------------------

def repricing_proposal(current_price, competitor_prices,
                       margin_percent, policy_limits) -> dict:
    """Návrh ceny z mediánu konkurence v mezích politiky.

    ``competitor_prices`` jsou pozorované nabídkové ceny (ne
    realizované prodeje), ``margin_percent`` je současná marže
    z cenové kalkulace a ``policy_limits`` nese limity politiky
    (``price_min_eur``/``min_price``, ``price_max_eur``/``max_price``,
    ``price_max_change_percent``/``max_change_percent``, volitelně
    ``min_margin_percent`` a ``min_sample``). Cíl je medián
    oříznutý cenovým pásmem a maximální změnou; oříznutí se
    vykazuje. Bez limitů, s malým vzorkem, při neznámé/nízké marži
    u zlevnění a při prázdném průniku mezí vrací ``needs_owner``.
    Výstup ``propose`` není povolení — změnu dál řídí politika přes
    :func:`propose_experiment` a :func:`plan_experiment_action`.
    Poptávka ani elasticita se neodhaduje.
    """
    current = _validate_price(current_price)
    if isinstance(competitor_prices, (str, bytes)) \
            or not isinstance(competitor_prices, (list, tuple)):
        raise ValueError("competitor_prices musí být seznam cen.")
    prices = sorted(_validate_price(price)
                    for price in competitor_prices)
    if margin_percent is not None:
        if isinstance(margin_percent, bool) \
                or not isinstance(margin_percent, (int, float)) \
                or not math.isfinite(margin_percent) \
                or not -100 <= margin_percent <= 100:
            raise ValueError("margin_percent musí být číslo "
                             "v rozsahu -100 až 100, nebo None.")
    limits = policy_limits if isinstance(policy_limits, dict) else {}

    def limit(*names):
        for name in names:
            if limits.get(name) is not None:
                value = limits[name]
                if isinstance(value, bool) \
                        or not isinstance(value, (int, float)) \
                        or not math.isfinite(value):
                    raise ValueError(
                        f"Limit politiky {name} musí být konečné číslo.")
                return float(value)
        return None

    price_min = limit("price_min_eur", "min_price", "price_min")
    price_max = limit("price_max_eur", "max_price", "price_max")
    max_change = limit("price_max_change_percent",
                       "max_change_percent")
    min_margin = limit("min_margin_percent")
    min_sample = limit("min_sample")
    min_sample = int(min_sample) if min_sample is not None else 3

    median = round(statistics.median(prices), 2) if prices else None
    result = {
        "decision": "needs_owner",
        "needs_owner": True,
        "current_price": current,
        "proposed_price": None,
        "median": median,
        "sample_size": len(prices),
        "min_sample": min_sample,
        "p25": None,
        "p75": None,
        "change_percent": None,
        "clamped": [],
        "margin_percent": margin_percent,
        "policy_limits": {
            "price_min": price_min, "price_max": price_max,
            "max_change_percent": max_change,
            "min_margin_percent": min_margin,
        },
        "reasons": [],
        "unknowns": [
            "Nabídkové ceny konkurence, ne realizované prodeje.",
            "Elasticita poptávky: vliv ceny na počet prodejů "
            "není známý.",
        ],
    }
    if len(prices) >= 2:
        quartiles = statistics.quantiles(prices, n=4,
                                         method="inclusive")
        result["p25"] = round(quartiles[0], 2)
        result["p75"] = round(quartiles[2], 2)

    reasons = result["reasons"]
    if len(prices) < max(min_sample, 1):
        reasons.append("insufficient_competitor_sample")
        return result
    if price_min is None or price_max is None or max_change is None:
        reasons.append("policy_limits_missing")
        return result
    if price_min < 0 or price_max <= 0 or price_min > price_max \
            or not 0 < max_change <= 100:
        reasons.append("policy_limits_invalid")
        return result

    low = max(price_min, current * (1 - max_change / 100))
    high = min(price_max, current * (1 + max_change / 100))
    if low > high:
        reasons.append("policy_limits_empty_intersection")
        return result
    target = median
    if target < low:
        result["clamped"].append("raised_to_policy_floor")
        target = low
    if target > high:
        result["clamped"].append("lowered_to_policy_ceiling")
        target = high
    target = round(target, 2)
    # Zaokrouhlení nesmí vytlačit cíl mimo meze.
    target = min(max(target, round(low, 2)), round(high, 2)) \
        if round(low, 2) <= round(high, 2) else target
    if target < current:
        if margin_percent is None:
            reasons.append("margin_unknown")
            return result
        if min_margin is not None and margin_percent < min_margin:
            reasons.append("margin_below_minimum")
            return result
    result["proposed_price"] = target
    result["change_percent"] = round(
        (target - current) / current * 100, 4)
    result["needs_owner"] = False
    if target == current:
        result["decision"] = "no_change"
        reasons.append("median_within_policy_of_current_price")
    else:
        result["decision"] = "propose"
        reasons.append("median_competitor_price_within_policy_limits")
    return result

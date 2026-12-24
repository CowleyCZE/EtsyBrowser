"""Ceny a ziskovost řídicí vrstvy (Etapa 3, body 38–41).

Sazby poplatků se nikdy nevymýšlí. Majitel 12. 12. 2026 potvrdil
zemi platebního účtu (Česká republika, bez DIČ, listování v EUR)
a sazby Etsy (bod 37) — ty jsou v CONFIRMED_FEE_RATES_CZ a do
fee_rates je idempotentně zapisuje seed_confirmed_fee_rates_cz.
Pro jinou zemi/měnu bez zapsaných sazeb kalkulátor odmítne počítat. Chybějící sazba je chyba, ne nula —
i nulová sazba (např. regulatorní poplatek, který se na zemi
nevztahuje) musí být zapsaná výslovně se zdrojem.

Tržní cena (pozorování konkurence) a interní doporučená cena
(výpočet z nákladů a marže) se vždy vedou odděleně a doporučená
cena se nikdy neprezentuje jako tržní průměr.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation

from manager import audit
from manager.opportunities import add_ai_recommendation

# Povinné složky poplatků. Bez kterékoli z nich se nepočítá.
FEE_TYPES = ("listing", "transaction", "payment_processing",
             "regulatory", "vat_on_fees")
COST_TYPES = ("license", "asset", "software", "advertising",
              "ai_credits", "tool", "time", "other")
_CENT = Decimal("0.01")


class MissingFeeRateError(ValueError):
    """Chybí potvrzená sazba poplatku (čeká na manuální bod 37)."""

    def __init__(self, missing: list[str], country: str, currency: str):
        self.missing = missing
        super().__init__(
            f"Chybí potvrzené sazby poplatků pro zemi {country} a měnu "
            f"{currency}: {', '.join(missing)}. Sazby musí majitel zapsat "
            "do fee_rates se zdrojem a datem účinnosti (bod 37); "
            "bez nich se nepočítá.")


def _dec(value) -> Decimal:
    return Decimal(str(value))


def _money(value: Decimal) -> float:
    return float(value.quantize(_CENT, rounding=ROUND_HALF_UP))


def _finite_dec(value, label: str) -> Decimal:
    """Číslo jako Decimal; NaN/Inf/nečíslo odmítne českou chybou."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} musí být konečné číslo, ne {value!r}.")
    try:
        number = _dec(value)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(
            f"{label} musí být konečné číslo, ne {value!r}.") from None
    if not number.is_finite():
        raise ValueError(f"{label} musí být konečné číslo, ne {value!r}.")
    return number


def _nonnegative_dec(value, label: str) -> Decimal:
    number = _finite_dec(value, label)
    if number < 0:
        raise ValueError(f"{label}: hodnota nesmí být záporná, ne {value!r}.")
    return number


def _validate_fx_rates(fx_rates: dict | None) -> dict[str, Decimal]:
    """Kurzy normalizované na velká písmena měny; každý musí být > 0."""
    if fx_rates is None:
        return {}
    if not isinstance(fx_rates, dict):
        raise TypeError("fx_rates musí být slovník {měna: kurz}.")
    validated = {}
    for currency, rate in fx_rates.items():
        code = str(currency or "").strip().upper()
        if not code:
            raise ValueError("fx_rates obsahuje prázdný kód měny.")
        value = _finite_dec(rate, f"Kurz {code}")
        if value <= 0:
            raise ValueError(f"Kurz {code} musí být kladný (> 0), ne {rate!r}.")
        validated[code] = value
    return validated


def _parse_iso_date(value, label: str) -> date:
    text = str(value or "").strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(
            f"{label} musí být datum ve formátu YYYY-MM-DD, ne {value!r}.") from None
    if parsed.isoformat() != text:
        raise ValueError(
            f"{label} musí být datum ve formátu YYYY-MM-DD, ne {value!r}.")
    return parsed


# --- Bod 38: sazby a kalkulace ----------------------------------------------

def add_fee_rate(conn: sqlite3.Connection, *, fee_type: str, country: str,
                 currency: str = "EUR", rate_percent: float | None = None,
                 fixed_amount: float | None = None, valid_from: str,
                 valid_to: str | None = None, source: str) -> int:
    """Zapíše sazbu poplatku. Zdroj a datum účinnosti jsou povinné."""
    if fee_type not in FEE_TYPES:
        raise ValueError(f"Neznámý typ poplatku: {fee_type}")
    if not str(country or "").strip():
        raise ValueError("Země platebního účtu je povinná (bod 37).")
    if not str(source or "").strip():
        raise ValueError("Sazba bez zdroje se nezapisuje (bod 37).")
    if not str(valid_from or "").strip():
        raise ValueError("Datum účinnosti sazby je povinné (bod 37).")
    if not str(currency or "").strip():
        raise ValueError("Měna sazby je povinná.")
    if rate_percent is None and fixed_amount is None:
        raise ValueError("Sazba musí mít procento, pevnou částku, nebo obojí "
                         "(i nulu je třeba zapsat výslovně).")
    if rate_percent is not None:
        rate = _finite_dec(rate_percent, "Procentní sazba")
        if not 0 <= rate <= 100:
            raise ValueError(
                f"Procentní sazba musí být 0–100 %, ne {rate_percent!r}.")
        rate_percent = float(rate)
    if fixed_amount is not None:
        fixed_amount = float(_nonnegative_dec(fixed_amount, "Pevná částka sazby"))
    valid_from_date = _parse_iso_date(valid_from, "Datum účinnosti sazby (valid_from)")
    if valid_to is not None:
        valid_to_date = _parse_iso_date(valid_to, "Konec platnosti sazby (valid_to)")
        if valid_to_date < valid_from_date:
            raise ValueError(
                "Konec platnosti sazby (valid_to) nesmí být před datem "
                "účinnosti (valid_from).")
        valid_to = valid_to_date.isoformat()
    cursor = conn.execute(
        "INSERT INTO fee_rates (fee_type, country, rate_percent, fixed_amount, "
        "currency, valid_from, valid_to, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fee_type, country.strip().upper(), rate_percent, fixed_amount,
         currency.strip().upper(), valid_from_date.isoformat(), valid_to,
         source.strip()))
    conn.commit()
    return cursor.lastrowid


# Bod 37: sazby potvrzené majitelem 12. 12. 2026. Země platebního
# účtu Česká republika, majitel nemá DIČ, listuje v EUR. Zdroj:
# oficiální stránky Etsy, ověřeno 12. 12. 2026. valid_from je datum
# ověření/potvrzení. Listing poplatek je v USD — kalkulátor ho do
# EUR přepočte jen kurzem dodaným volajícím (fx_rates).
CONFIRMED_FEE_RATES_CZ = (
    {"fee_type": "listing", "country": "CZ", "currency": "USD",
     "fixed_amount": 0.20},
    {"fee_type": "transaction", "country": "CZ", "currency": "EUR",
     "rate_percent": 6.5},
    {"fee_type": "payment_processing", "country": "CZ", "currency": "EUR",
     "rate_percent": 4.0, "fixed_amount": 0.30},
    {"fee_type": "regulatory", "country": "CZ", "currency": "EUR",
     "rate_percent": 0.0},
    {"fee_type": "vat_on_fees", "country": "CZ", "currency": "EUR",
     "rate_percent": 21.0},
)
CONFIRMED_FEE_RATES_CZ_SOURCE = (
    "Oficiální stránky Etsy, ověřeno 12. 12. 2026; potvrzeno majitelem "
    "12. 12. 2026 (ČR, bez DIČ, listování v EUR; regulatorní poplatek "
    "se na ČR nevztahuje)")
CONFIRMED_FEE_RATES_CZ_VALID_FROM = "2026-12-12"


def _same_fee_value(left, right) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return _dec(left) == _dec(right)


def seed_confirmed_fee_rates_cz(conn: sqlite3.Connection, *,
                                dry_run: bool = False,
                                actor: str = "mcp_server") -> dict:
    """Bezpečně nasadí potvrzené sazby CZ/EUR (body 37 a 132).

    Idempotentní a fail-closed vůči ručním úpravám: chybějící sazby
    vloží, shodné ponechá a při jakékoli odlišné překrývající se
    sazbě nevloží nic (all-or-nothing) a vrátí konflikty. ``dry_run``
    pouze vrátí plán. Skutečné vložení se auditovává do change_log.
    """
    actor = str(actor or "").strip()
    if not actor:
        raise ValueError("Actor seedu poplatků nesmí být prázdný.")
    details = []
    conflicts = []
    to_insert = []
    skipped = 0
    for rate in CONFIRMED_FEE_RATES_CZ:
        expected = {
            "fee_type": rate["fee_type"], "country": rate["country"],
            "currency": rate["currency"],
            "rate_percent": rate.get("rate_percent"),
            "fixed_amount": rate.get("fixed_amount"),
            "valid_from": CONFIRMED_FEE_RATES_CZ_VALID_FROM,
            "valid_to": None, "source": CONFIRMED_FEE_RATES_CZ_SOURCE,
        }
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM fee_rates WHERE fee_type = ? AND country = ? "
            "AND (valid_to IS NULL OR valid_to >= ?) "
            "ORDER BY valid_from DESC, id DESC",
            (rate["fee_type"], rate["country"],
             CONFIRMED_FEE_RATES_CZ_VALID_FROM))]
        exact = next((row for row in rows
                      if row["currency"] == expected["currency"]
                      and _same_fee_value(row["rate_percent"],
                                          expected["rate_percent"])
                      and _same_fee_value(row["fixed_amount"],
                                          expected["fixed_amount"])
                      and row["valid_from"] == expected["valid_from"]
                      and row["valid_to"] is None
                      and row["source"] == expected["source"]), None)
        same_values = next((row for row in rows
                            if row["currency"] == expected["currency"]
                            and _same_fee_value(row["rate_percent"],
                                                expected["rate_percent"])
                            and _same_fee_value(row["fixed_amount"],
                                                expected["fixed_amount"])), None)
        if exact is not None or same_values is not None:
            skipped += 1
            details.append({"fee_type": rate["fee_type"],
                            "action": "skip_existing",
                            "fee_rate_id": (exact or same_values)["id"],
                            "expected": expected})
        elif rows:
            conflict = {"fee_type": rate["fee_type"],
                        "expected": expected,
                        "existing": rows,
                        "reason": "existuje odlišná překrývající se sazba; "
                                  "seed ji nepřepíše"}
            conflicts.append(conflict)
            details.append({"fee_type": rate["fee_type"],
                            "action": "conflict", **conflict})
        else:
            to_insert.append(rate)
            details.append({"fee_type": rate["fee_type"],
                            "action": "insert", "expected": expected})
    report = {
        "dry_run": bool(dry_run),
        "ready": not conflicts,
        "inserted": 0,
        "would_insert": len(to_insert) if not conflicts else 0,
        "skipped_existing": skipped,
        "conflicts": conflicts,
        "details": details,
        "country": "CZ", "currency": "EUR",
        "valid_from": CONFIRMED_FEE_RATES_CZ_VALID_FROM,
        "source": CONFIRMED_FEE_RATES_CZ_SOURCE,
        "rates": [dict(rate) for rate in CONFIRMED_FEE_RATES_CZ],
    }
    if dry_run or conflicts or not to_insert:
        return report
    inserted_ids = []
    try:
        for rate in to_insert:
            cursor = conn.execute(
                "INSERT INTO fee_rates (fee_type, country, rate_percent, "
                "fixed_amount, currency, valid_from, valid_to, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (rate["fee_type"], rate["country"],
                 rate.get("rate_percent"), rate.get("fixed_amount"),
                 rate["currency"], CONFIRMED_FEE_RATES_CZ_VALID_FROM,
                 None, CONFIRMED_FEE_RATES_CZ_SOURCE))
            inserted_ids.append(cursor.lastrowid)
            audit.log_change(
                conn, actor=actor, entity_type="fee_rates",
                entity_id=cursor.lastrowid, field="seed_confirmed_cz",
                new_value=json.dumps(rate, ensure_ascii=False, sort_keys=True),
                reason="Seed sazeb potvrzených majitelem 12. 12. 2026 "
                       "(bod 132)", commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    report["inserted"] = len(inserted_ids)
    report["inserted_ids"] = inserted_ids
    return report


def _validate_stored_rate(rate: dict) -> None:
    """Sazba z DB (i zapsaná mimo add_fee_rate) musí být použitelná."""
    label = f"Uložená sazba {rate.get('fee_type')}"
    if rate.get("rate_percent") is None and rate.get("fixed_amount") is None:
        raise ValueError(f"{label} nemá procento ani pevnou částku.")
    if rate.get("rate_percent") is not None:
        percent = _finite_dec(rate["rate_percent"], f"{label} (procento)")
        if not 0 <= percent <= 100:
            raise ValueError(f"{label} musí být 0–100 %, ne {rate['rate_percent']!r}.")
    if rate.get("fixed_amount") is not None:
        _nonnegative_dec(rate["fixed_amount"], f"{label} (pevná částka)")
    valid_from = _parse_iso_date(rate.get("valid_from"), f"{label} (valid_from)")
    if rate.get("valid_to") is not None:
        valid_to = _parse_iso_date(rate["valid_to"], f"{label} (valid_to)")
        if valid_to < valid_from:
            raise ValueError(f"{label} má valid_to před valid_from.")


def get_fee_rates(conn: sqlite3.Connection, *, country: str,
                  currency: str = "EUR", on_date: str | None = None) -> dict:
    """Aktuálně platné sazby pro zemi/měnu; chybějící vyvolá chybu."""
    if not str(country or "").strip():
        raise ValueError("Země platebního účtu je povinná (bod 37).")
    if not str(currency or "").strip():
        raise ValueError("Měna je povinná.")
    on_date = _parse_iso_date(on_date, "Datum kalkulace").isoformat() \
        if on_date else date.today().isoformat()
    rates = {}
    missing = []
    for fee_type in FEE_TYPES:
        row = conn.execute(
            "SELECT * FROM fee_rates WHERE fee_type = ? AND country = ? "
            "AND valid_from <= ? "
            "AND (valid_to IS NULL OR valid_to >= ?) "
            "ORDER BY (currency = ?) DESC, valid_from DESC, id DESC LIMIT 1",
            (fee_type, country.strip().upper(), on_date, on_date,
             currency.strip().upper())).fetchone()
        if row is None:
            missing.append(fee_type)
        else:
            rates[fee_type] = dict(row)
            _validate_stored_rate(rates[fee_type])
    if missing:
        raise MissingFeeRateError(missing, country.strip().upper(),
                                  currency.strip().upper())
    return rates


def _fixed_amount_in_currency(rate: dict, currency: str = "EUR",
                              fx_rates: dict | None = None) -> Decimal:
    """Pevná částka sazby přepočtená do měny ceny (bez zaokrouhlení).

    Pevná částka v jiné měně (listing 0,20 USD) se přepočte jen
    kurzem dodaným volajícím; kurz se nikdy nevymýšlí a musí být > 0.
    """
    if rate.get("fixed_amount") is None:
        return Decimal(0)
    fixed = _nonnegative_dec(rate["fixed_amount"],
                             f"Pevná částka sazby {rate.get('fee_type')}")
    rate_currency = str(rate.get("currency") or currency).strip().upper()
    if rate_currency != currency.strip().upper():
        fx = _validate_fx_rates(fx_rates).get(rate_currency)
        if fx is None:
            raise MissingFeeRateError(
                [f"{rate['fee_type']} (chybí kurz {rate_currency}->"
                 f"{currency.strip().upper()})"], rate.get("country") or "?",
                currency.strip().upper())
        fixed *= fx
    return fixed


def _fee_amount(rate: dict, base: Decimal, currency: str = "EUR",
                fx_rates: dict | None = None) -> Decimal:
    amount = Decimal("0")
    if rate["rate_percent"] is not None:
        percent = _finite_dec(rate["rate_percent"],
                              f"Procentní sazba {rate.get('fee_type')}")
        if not 0 <= percent <= 100:
            raise ValueError(
                f"Procentní sazba {rate.get('fee_type')} musí být 0–100 %, "
                f"ne {rate['rate_percent']!r}.")
        amount += base * percent / Decimal("100")
    amount += _fixed_amount_in_currency(rate, currency, fx_rates)
    return amount.quantize(_CENT, rounding=ROUND_HALF_UP)


def calculate(conn: sqlite3.Connection, *, price: float, country: str,
              currency: str = "EUR", shipping: float = 0.0,
              discount_percent: float = 0.0, costs: float = 0.0,
              on_date: str | None = None,
              fx_rates: dict | None = None) -> dict:
    """Poplatky a čistý příspěvek jednoho prodeje z konfigurovatelných sazeb.

    Procentní poplatky se počítají z ceny po slevě plus dopravy,
    DPH (vat_on_fees) z ostatních poplatků. Každá položka se
    zaokrouhluje na centy (HALF_UP). Bez potvrzených sazeb
    (bod 37) vyvolá MissingFeeRateError.
    """
    price_dec = _nonnegative_dec(price, "Cena")
    shipping_dec = _nonnegative_dec(shipping, "Doprava")
    costs_dec = _nonnegative_dec(costs, "Náklady")
    discount_dec = _finite_dec(discount_percent, "Sleva")
    if not 0 <= discount_dec < 100:
        raise ValueError("Sleva musí být 0 až <100 %.")
    _validate_fx_rates(fx_rates)
    rates = get_fee_rates(conn, country=country, currency=currency,
                          on_date=on_date)
    gross = (price_dec * (Decimal("100") - discount_dec)
             / Decimal("100") + shipping_dec).quantize(
                 _CENT, rounding=ROUND_HALF_UP)
    breakdown = {}
    for fee_type in ("listing", "transaction", "payment_processing",
                     "regulatory"):
        breakdown[fee_type] = _fee_amount(rates[fee_type], gross,
                                          currency, fx_rates)
    fees_before_vat = sum(breakdown.values(), Decimal("0"))
    breakdown["vat_on_fees"] = _fee_amount(rates["vat_on_fees"],
                                           fees_before_vat, currency, fx_rates)
    total_fees = fees_before_vat + breakdown["vat_on_fees"]
    # Náklady se zaokrouhlují stejně jako ostatní položky: HALF_UP.
    costs_rounded = costs_dec.quantize(_CENT, rounding=ROUND_HALF_UP)
    net = gross - total_fees - costs_rounded
    return {
        "currency": currency.strip().upper(),
        "country": country.strip().upper(),
        "price": _money(price_dec),
        "discount_percent": float(discount_dec),
        "shipping": _money(shipping_dec),
        "gross": _money(gross),
        "fees": {name: _money(amount) for name, amount in breakdown.items()},
        "total_fees": _money(total_fees),
        "costs": _money(costs_rounded),
        "net_contribution": _money(net),
        "rates_used": {name: {"rate_percent": r["rate_percent"],
                              "fixed_amount": r["fixed_amount"],
                              "currency": r["currency"],
                              "valid_from": r["valid_from"],
                              "source": r["source"]}
                       for name, r in rates.items()},
        "assumptions": [
            "Procentní poplatky z ceny po slevě plus dopravy; "
            "DPH z ostatních poplatků.",
            "Listing poplatek započten celý na jeden prodej "
            "(amortizace přes více prodejů není známá).",
            "Pevná částka v jiné měně než cena (listing USD) se "
            "přepočítá jen kurzem dodaným volajícím (fx_rates); "
            "bez kurzu se nepočítá.",
        ],
        "unknowns": ["Reálná konverze a počet prodejů nejsou součástí "
                     "kalkulace jednoho prodeje."],
    }


# --- Bod 39: evidence nákladů -----------------------------------------------

def add_cost(conn: sqlite3.Connection, *, cost_type: str, amount: float,
             product_id: int | None = None, listing_id: int | None = None,
             currency: str = "EUR", cost_date: str | None = None,
             source: str | None = None, is_recurring: bool = False,
             recurrence_period: str | None = None,
             note: str | None = None) -> int:
    """Zapíše náklad (licence, asset, software, reklama, AI kredity, čas…)."""
    if cost_type not in COST_TYPES:
        raise ValueError(f"Neznámý typ nákladu: {cost_type}")
    amount = float(_nonnegative_dec(amount, "Náklad"))
    if not str(currency or "").strip():
        raise ValueError("Měna nákladu je povinná.")
    if cost_date is not None:
        cost_date = _parse_iso_date(cost_date, "Datum nákladu").isoformat()
    if product_id is None and listing_id is None:
        raise ValueError("Náklad musí patřit produktu, nebo listingu.")
    if is_recurring and not str(recurrence_period or "").strip():
        raise ValueError("Opakovaný náklad musí mít období (např. monthly).")
    cursor = conn.execute(
        "INSERT INTO prices_costs (product_id, listing_id, cost_type, amount, "
        "currency, cost_date, source, is_recurring, recurrence_period, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (product_id, listing_id, cost_type, amount, currency.strip().upper(),
         cost_date, source, int(is_recurring),
         recurrence_period if is_recurring else None, note))
    conn.commit()
    return cursor.lastrowid


def list_costs(conn: sqlite3.Connection, *, product_id: int | None = None,
               listing_id: int | None = None) -> list[dict]:
    sql = "SELECT * FROM prices_costs WHERE 1=1"
    params: list = []
    if product_id is not None:
        sql += " AND product_id = ?"
        params.append(product_id)
    if listing_id is not None:
        sql += " AND listing_id = ?"
        params.append(listing_id)
    sql += " ORDER BY id"
    return [dict(row) for row in conn.execute(sql, params)]


def total_costs(conn: sqlite3.Connection, *, product_id: int | None = None,
                listing_id: int | None = None, currency: str = "EUR",
                recurring_periods: int = 1) -> dict:
    """Součet nákladů; opakované se násobí počtem období.

    Náklady v jiné měně se nepřepočítávají — vrátí se zvlášť jako
    neznámé pro tuto měnu. Bez filtru (produkt ani listing) odmítne:
    součet všech nákladů v DB by se snadno zaměnil za náklad produktu.
    """
    if product_id is None and listing_id is None:
        raise ValueError(
            "Součet nákladů vyžaduje filtr product_id, nebo listing_id; "
            "bez filtru se všechny náklady nesčítají.")
    if isinstance(recurring_periods, bool) \
            or not isinstance(recurring_periods, int) or recurring_periods < 0:
        raise ValueError("Počet období musí být nezáporné celé číslo.")
    one_off = Decimal("0")
    recurring = Decimal("0")
    other_currency = []
    for cost in list_costs(conn, product_id=product_id, listing_id=listing_id):
        amount = _nonnegative_dec(cost["amount"], "Uložený náklad")
        if str(cost["currency"] or "").strip().upper() != currency.strip().upper():
            other_currency.append(cost)
        elif cost["is_recurring"]:
            recurring += amount
        else:
            one_off += amount
    total = one_off + recurring * recurring_periods
    return {
        "currency": currency.strip().upper(),
        "one_off": _money(one_off),
        "recurring_per_period": _money(recurring),
        "recurring_periods": recurring_periods,
        "total": _money(total),
        "other_currency_costs": other_currency,
    }


def _listing_row(conn: sqlite3.Connection, listing_id: int) -> dict:
    row = conn.execute("SELECT * FROM listings WHERE id = ?",
                       (listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    return dict(row)


def calculate_for_listing(conn: sqlite3.Connection, listing_id: int, *,
                          country: str, recurring_periods: int = 1,
                          on_date: str | None = None,
                          fx_rates: dict | None = None) -> dict:
    """Čistý příspěvek listingu včetně evidovaných nákladů (bod 39)."""
    listing = _listing_row(conn, listing_id)
    if listing["price"] is None:
        raise ValueError(f"Listing {listing_id} nemá cenu.")
    _nonnegative_dec(listing["price"], f"Cena listingu {listing_id}")
    currency = listing["currency"] or "EUR"
    costs = total_costs(conn, product_id=listing["product_id"],
                        currency=currency,
                        recurring_periods=recurring_periods)
    listing_costs = total_costs(conn, listing_id=listing_id,
                                currency=currency,
                                recurring_periods=recurring_periods)
    total = costs["total"] + listing_costs["total"]
    result = calculate(conn, price=listing["price"], country=country,
                       currency=currency, costs=total, on_date=on_date,
                       fx_rates=fx_rates)
    result["listing_id"] = listing_id
    result["costs_detail"] = {"product": costs, "listing": listing_costs}
    if costs["other_currency_costs"] or listing_costs["other_currency_costs"]:
        result["unknowns"].append(
            "Náklady v jiné měně nejsou započtené (bez kurzového přepočtu).")
    return result


# --- Bod 40: simulace změny ceny a slevy ------------------------------------

def simulate_price_change(conn: sqlite3.Connection, *, price: float,
                          country: str, currency: str = "EUR",
                          new_price: float | None = None,
                          discount_percent: float = 0.0,
                          shipping: float = 0.0, costs: float = 0.0,
                          on_date: str | None = None,
                          fx_rates: dict | None = None) -> dict:
    """Simulace nové ceny / slevy a dopadu na čistý příspěvek.

    Předpoklady a neznámé (elasticita poptávky, konverze) jsou
    součástí výstupu — simulace neslibuje počet prodejů.
    """
    _nonnegative_dec(price, "Současná cena")
    if new_price is not None:
        _nonnegative_dec(new_price, "Nová cena")
    discount_dec = _finite_dec(discount_percent, "Sleva")
    if new_price is None and not discount_dec:
        raise ValueError("Simulace potřebuje novou cenu, nebo slevu.")
    current = calculate(conn, price=price, country=country, currency=currency,
                        shipping=shipping, costs=costs, on_date=on_date,
                        fx_rates=fx_rates)
    simulated = calculate(
        conn, price=price if new_price is None else new_price,
        country=country, currency=currency, shipping=shipping,
        discount_percent=discount_percent, costs=costs, on_date=on_date,
        fx_rates=fx_rates)
    return {
        "current": current,
        "simulated": simulated,
        "net_delta": _money(_dec(simulated["net_contribution"])
                            - _dec(current["net_contribution"])),
        "assumptions": [
            "Náklady na jeden prodej se změnou ceny nemění.",
            "Sazby poplatků zůstávají podle fee_rates k datu simulace.",
        ],
        "unknowns": [
            "Elasticita poptávky: vliv ceny na počet prodejů není známý.",
            "Vliv slevy na viditelnost a konverzi není známý.",
        ],
    }


def propose_price(conn: sqlite3.Connection, *, listing_id: int,
                  new_price: float, country: str,
                  discount_percent: float = 0.0,
                  reason: str | None = None,
                  on_date: str | None = None,
                  fx_rates: dict | None = None) -> dict:
    """Návrh ceny jako AI doporučení + žádost o schválení změny ceny.

    Nic se nemění: vznikne doporučení s podklady a čekající brána
    price_change. Provedení vyžaduje schválení majitele a i pak se
    zapíše jen lokálně (živá změna na Etsy čeká na majitele/bod 18).
    Návrh (včetně původní ceny pro kontrolu zastarání) se ukládá
    do evidence doporučení i do poznámky žádosti; rozhodovací
    poznámka majitele ho proto nemůže přepsat ani ztratit.
    """
    listing = _listing_row(conn, listing_id)
    if listing["price"] is None:
        raise ValueError(f"Listing {listing_id} nemá současnou cenu.")
    old_price = float(_nonnegative_dec(listing["price"],
                                       f"Cena listingu {listing_id}"))
    new_price = float(_nonnegative_dec(new_price, "Navrhovaná cena"))
    discount_dec = _finite_dec(discount_percent, "Sleva")
    if not 0 <= discount_dec < 100:
        raise ValueError("Sleva musí být 0 až <100 %.")
    discount_percent = float(discount_dec)
    costs = calculate_for_listing(conn, listing_id, country=country,
                                  on_date=on_date, fx_rates=fx_rates)
    simulation = simulate_price_change(
        conn, price=listing["price"], country=country,
        currency=listing["currency"] or "EUR", new_price=new_price,
        discount_percent=discount_percent, costs=costs["costs"],
        on_date=on_date, fx_rates=fx_rates)
    proposal = {"old_price": old_price, "new_price": new_price,
                "discount_percent": discount_percent,
                "currency": simulation["simulated"]["currency"],
                "reason": reason}
    evidence = json.dumps(
        {"current_net": simulation["current"]["net_contribution"],
         "simulated_net": simulation["simulated"]["net_contribution"],
         "net_delta": simulation["net_delta"],
         "currency": simulation["simulated"]["currency"],
         "proposal": proposal},
        ensure_ascii=False)
    recommendation_id = add_ai_recommendation(
        conn,
        recommendation=(f"Navrhovaná cena {new_price:.2f} "
                        f"{simulation['simulated']['currency']} "
                        f"(sleva {discount_percent:g} %) pro listing "
                        f"{listing_id}; čistý příspěvek "
                        f"{simulation['current']['net_contribution']:.2f} → "
                        f"{simulation['simulated']['net_contribution']:.2f}."),
        area="pricing", entity_type="listings", entity_id=listing_id,
        evidence=evidence,
        assumptions="; ".join(simulation["assumptions"]
                              + simulation["unknowns"]),
        confidence=None, info_type="calculation")
    approval_id = audit.request_approval(
        conn, approval_type="price_change", entity_type="listings",
        entity_id=listing_id, requested_by="ai",
        note=json.dumps({**proposal, "recommendation_id": recommendation_id},
                        ensure_ascii=False))
    return {"recommendation_id": recommendation_id,
            "approval_id": approval_id, "simulation": simulation}


def _proposal_from_json(text) -> dict | None:
    """Návrh ceny z JSON textu; snese i připojenou rozhodovací poznámku."""
    if not text:
        return None
    candidates = [text, str(text).splitlines()[0]] if "\n" in str(text) else [text]
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            if isinstance(data.get("proposal"), dict):
                return data["proposal"]
            if "new_price" in data:
                return data
    return None


def _load_price_proposal(conn: sqlite3.Connection, approval_row) -> dict:
    """Návrh ceny přeživší rozhodovací poznámku.

    Pořadí: evidence AI doporučení (odkaz z poznámky žádosti),
    auditní záznam žádosti v change_log, nakonec poznámka žádosti.
    """
    note_proposal = _proposal_from_json(approval_row["note"])
    recommendation_id = (note_proposal or {}).get("recommendation_id")
    if recommendation_id is not None:
        row = conn.execute(
            "SELECT evidence FROM ai_recommendations WHERE id = ?",
            (recommendation_id,)).fetchone()
        proposal = _proposal_from_json(row[0]) if row else None
        if proposal is not None:
            return proposal
    row = conn.execute(
        "SELECT reason FROM change_log WHERE approval_id = ? "
        "AND field = 'approval_requested' ORDER BY id LIMIT 1",
        (approval_row["id"],)).fetchone()
    proposal = _proposal_from_json(row[0]) if row else None
    if proposal is not None:
        # Starší návrhy bez evidence doporučení: recommendation_id
        # z poznámky žádosti si ponecháme, zbytek je původní návrh.
        return proposal
    if note_proposal is not None:
        return note_proposal
    raise PermissionError("Schválení neobsahuje navrhovanou cenu.")


def apply_price_change(conn: sqlite3.Connection, *, listing_id: int,
                       approval_id: int, actor: str = "owner") -> dict:
    """Provede schválenou změnu ceny jen v lokální evidenci.

    Bez schválené brány price_change pro přesně tuto cenu odmítne
    a nic nemění. Na Etsy se nic neposílá — živé provedení čeká
    na majitele (bod 18). Zastaralé schválení (cena listingu se
    od návrhu změnila) i návrh se slevou odmítne: sleva se lokálně
    neeviduje a nesmí se tiše zahodit, majitel musí navrhnout
    výslednou cenu bez slevy.
    """
    listing = _listing_row(conn, listing_id)
    row = conn.execute("SELECT * FROM approvals WHERE id = ?",
                       (approval_id,)).fetchone()
    if row is None or row["approval_type"] != "price_change" \
            or row["entity_type"] != "listings" \
            or row["entity_id"] != listing_id:
        raise PermissionError("Schválení změny ceny pro tento listing "
                              "neexistuje (brána změny ceny, bod 41).")
    if row["decision"] != "approved" or row["decided_by"] != "owner":
        raise PermissionError(
            f"Změna ceny není schválená majitelem (stav: {row['decision']}).")
    if audit.available_approval(
            conn, approval_type="price_change", entity_type="listings",
            entity_id=listing_id, approval_id=approval_id) is None:
        raise PermissionError(
            "Toto schválení už bylo použito nebo expirovalo; "
            "je potřeba nový návrh a nové schválení majitele.")
    proposal = _load_price_proposal(conn, row)
    try:
        new_price = float(_nonnegative_dec(proposal["new_price"],
                                           "Navrhovaná cena"))
        discount = _finite_dec(proposal.get("discount_percent") or 0, "Sleva")
    except (KeyError, TypeError, ValueError) as exc:
        raise PermissionError(
            f"Schválení obsahuje neplatný návrh ceny: {exc}") from exc
    if not 0 <= discount < 100:
        raise PermissionError("Schválený návrh obsahuje neplatnou slevu "
                              "(musí být 0 až <100 %).")
    if discount:
        raise PermissionError(
            f"Schválený návrh obsahuje slevu {float(discount):g} %, kterou "
            "lokální evidence neumí provést; sleva se tiše nezahazuje. "
            "Navrhněte prosím výslednou cenu bez slevy a nechte ji "
            "znovu schválit.")
    if proposal.get("old_price") is not None:
        proposed_old = _finite_dec(proposal["old_price"], "Původní cena návrhu")
        current = listing["price"]
        if current is None or _finite_dec(current, "Současná cena") != proposed_old:
            raise PermissionError(
                "Schválení změny ceny je zastaralé: cena listingu se od "
                f"návrhu změnila ({float(proposed_old):.2f} → {current}). "
                "Je třeba nový návrh a nové schválení majitele.")
    conn.execute(
        "UPDATE listings SET price = ?, version = version + 1, "
        "updated_at = datetime('now') WHERE id = ?", (new_price, listing_id))
    audit.consume_approval(
        conn, approval_id, actor=actor, entity_type="listings",
        entity_id=listing_id, field="price", old_value=listing["price"],
        new_value=new_price,
        reason="Schválená změna ceny zapsaná jen lokálně; "
               "na Etsy neprovedeno (čeká na majitele/bod 18).")
    return {"listing_id": listing_id, "old_price": listing["price"],
            "new_price": new_price, "applied_to_etsy": False}


# --- Bod 41: tržní reference vs. interní doporučená cena ---------------------

def market_price_reference(conn: sqlite3.Connection, *,
                           niche_id: int | None = None,
                           currency: str = "EUR") -> dict:
    """Tržní reference z pozorovaných cen konkurence (snapshoty, bod 31).

    Vždy s velikostí vzorku a daty pozorování; nejde o prodejní
    ceny ani průměr trhu, jen o pozorované nabídkové ceny.
    """
    sql = ("SELECT price, snapshot_at FROM competitor_listings "
           "WHERE price IS NOT NULL AND currency = ?")
    params: list = [currency.strip().upper()]
    if niche_id is not None:
        sql += " AND niche_id = ?"
        params.append(niche_id)
    rows = conn.execute(sql, params).fetchall()
    prices = sorted(float(r[0]) for r in rows)
    if not prices:
        return {"label": "tržní reference (pozorování konkurence)",
                "currency": currency.strip().upper(), "sample_size": 0,
                "median": None, "p25": None, "p75": None,
                "unknowns": ["Žádné pozorované ceny konkurence v této měně."]}
    def pct(p: float) -> float:
        if len(prices) == 1:
            return prices[0]
        return statistics.quantiles(prices, n=100, method="inclusive")[int(p) - 1]
    return {
        "label": "tržní reference (pozorování konkurence)",
        "currency": currency.strip().upper(),
        "sample_size": len(prices),
        "median": _money(_dec(statistics.median(prices))),
        "p25": _money(_dec(pct(25))),
        "p75": _money(_dec(pct(75))),
        "observed_from": min(r[1] for r in rows if r[1]),
        "observed_to": max(r[1] for r in rows if r[1]),
        "unknowns": ["Nabídkové ceny konkurence, ne realizované prodeje; "
                     "konverze konkurence není známá."],
    }


def internal_recommended_price(conn: sqlite3.Connection, *, country: str,
                               currency: str = "EUR", costs: float = 0.0,
                               target_margin_percent: float = 30.0,
                               on_date: str | None = None,
                               fx_rates: dict | None = None) -> dict:
    """Interní doporučená cena z nákladů a cílové marže.

    Není to tržní průměr ani medián — čistý výpočet z fee_rates,
    nákladů a marže. Bez potvrzených sazeb (bod 37) odmítne.
    Zahrnuje všechny složky poplatků: procenta i pevné částky
    listing/transaction/payment_processing/regulatory a DPH
    z nich včetně případné pevné částky vat_on_fees; pevné částky
    v jiné měně přepočítává kurzem fx_rates. Výsledná cena se
    zaokrouhluje nahoru na centy, aby marže neklesla pod cíl.
    """
    margin_percent = _finite_dec(target_margin_percent, "Cílová marže")
    if not 0 <= margin_percent < 100:
        raise ValueError("Cílová marže musí být 0 až <100 %.")
    costs_dec = _nonnegative_dec(costs, "Náklady")
    _validate_fx_rates(fx_rates)
    rates = get_fee_rates(conn, country=country, currency=currency,
                          on_date=on_date)
    # Procentní složky všech poplatků kromě DPH (ta se počítá z nich).
    pct = sum((_finite_dec(rates[t]["rate_percent"] or 0,
                           f"Procentní sazba {t}")
               for t in FEE_TYPES[:-1]), Decimal("0")) / Decimal("100")
    fixed = sum((_fixed_amount_in_currency(rates[t], currency, fx_rates)
                 for t in FEE_TYPES[:-1]), Decimal("0"))
    vat_rate = rates["vat_on_fees"]
    vat = _finite_dec(vat_rate["rate_percent"] or 0,
                      "Procentní sazba vat_on_fees") / Decimal("100")
    vat_fixed = _fixed_amount_in_currency(vat_rate, currency, fx_rates)
    margin = margin_percent / Decimal("100")
    denominator = Decimal("1") - margin - pct * (Decimal("1") + vat)
    if denominator <= 0:
        raise ValueError("Při této marži a sazbách cena neexistuje "
                         "(poplatky a marže pohltí celou cenu).")
    # Čistý příspěvek = cena − (pct·cena + fixed)·(1 + DPH)
    # − pevná částka DPH − náklady = marže · cena.
    price = (fixed * (Decimal("1") + vat) + vat_fixed + costs_dec) / denominator
    price = float(price.quantize(_CENT, rounding=ROUND_CEILING))
    check = calculate(conn, price=price, country=country, currency=currency,
                      costs=costs, on_date=on_date, fx_rates=fx_rates)
    return {
        "label": "interní doporučená cena (výpočet z nákladů a marže, "
                 "ne tržní průměr)",
        "currency": currency.strip().upper(),
        "recommended_price": price,
        "target_margin_percent": float(margin_percent),
        "costs": _money(costs_dec),
        "net_contribution_at_price": check["net_contribution"],
        "assumptions": check["assumptions"],
        "unknowns": ["Zda trh tuto cenu přijme, není známo — porovnej "
                     "s tržní referencí zvlášť."],
    }


def price_recommendation(conn: sqlite3.Connection, *, country: str,
                         currency: str = "EUR", costs: float = 0.0,
                         target_margin_percent: float = 30.0,
                         niche_id: int | None = None,
                         market_recommended_price: float | None = None,
                         market_note: str | None = None,
                         on_date: str | None = None,
                         fx_rates: dict | None = None) -> dict:
    """Spojení bodu 41: tržní a interní cena vždy odděleně.

    market_recommended_price je doporučení z market_research
    (např. 40. percentil sad); uvádí se jako tržní podklad
    s poznámkou, nikdy se neslévá s interní cenou do jednoho čísla.
    """
    if market_recommended_price is not None:
        market_recommended_price = float(_nonnegative_dec(
            market_recommended_price, "Tržní doporučená cena"))
    return {
        "market_reference": market_price_reference(
            conn, niche_id=niche_id, currency=currency),
        "market_research_recommendation": (
            {"label": "doporučení z průzkumu trhu (market_research)",
             "price": market_recommended_price,
             "currency": currency.strip().upper(),
             "note": market_note}
            if market_recommended_price is not None else None),
        "internal_recommendation": internal_recommended_price(
            conn, country=country, currency=currency, costs=costs,
            target_margin_percent=target_margin_percent, on_date=on_date,
            fx_rates=fx_rates),
    }

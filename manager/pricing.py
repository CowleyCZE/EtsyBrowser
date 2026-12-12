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
from decimal import ROUND_HALF_UP, Decimal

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
    if rate_percent is None and fixed_amount is None:
        raise ValueError("Sazba musí mít procento, pevnou částku, nebo obojí "
                         "(i nulu je třeba zapsat výslovně).")
    for value in (rate_percent, fixed_amount):
        if value is not None and value < 0:
            raise ValueError("Sazba nesmí být záporná.")
    cursor = conn.execute(
        "INSERT INTO fee_rates (fee_type, country, rate_percent, fixed_amount, "
        "currency, valid_from, valid_to, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fee_type, country.strip().upper(), rate_percent, fixed_amount,
         currency.strip().upper(), valid_from, valid_to, source.strip()))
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


def seed_confirmed_fee_rates_cz(conn: sqlite3.Connection) -> dict:
    """Idempotentně zapíše potvrzené sazby CZ do fee_rates (bod 37)."""
    report = {"inserted": 0, "skipped_existing": 0}
    for rate in CONFIRMED_FEE_RATES_CZ:
        exists = conn.execute(
            "SELECT 1 FROM fee_rates WHERE fee_type = ? AND country = ? "
            "AND currency = ? AND valid_from = ? AND source = ?",
            (rate["fee_type"], rate["country"], rate["currency"],
             CONFIRMED_FEE_RATES_CZ_VALID_FROM,
             CONFIRMED_FEE_RATES_CZ_SOURCE)).fetchone()
        if exists:
            report["skipped_existing"] += 1
            continue
        add_fee_rate(conn, valid_from=CONFIRMED_FEE_RATES_CZ_VALID_FROM,
                     source=CONFIRMED_FEE_RATES_CZ_SOURCE, **rate)
        report["inserted"] += 1
    return report


def get_fee_rates(conn: sqlite3.Connection, *, country: str,
                  currency: str = "EUR", on_date: str | None = None) -> dict:
    """Aktuálně platné sazby pro zemi/měnu; chybějící vyvolá chybu."""
    on_date = on_date or date.today().isoformat()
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
    if missing:
        raise MissingFeeRateError(missing, country.strip().upper(),
                                  currency.strip().upper())
    return rates


def _fee_amount(rate: dict, base: Decimal, currency: str = "EUR",
                fx_rates: dict | None = None) -> Decimal:
    amount = Decimal("0")
    if rate["rate_percent"] is not None:
        amount += base * _dec(rate["rate_percent"]) / Decimal("100")
    if rate["fixed_amount"] is not None:
        fixed = _dec(rate["fixed_amount"])
        rate_currency = (rate.get("currency") or currency).upper()
        if rate_currency != currency.upper():
            # Pevná částka v jiné měně (listing 0,20 USD) se přepočte
            # jen kurzem dodaným volajícím; kurz se nikdy nevymýšlí.
            fx = (fx_rates or {}).get(rate_currency)
            if fx is None:
                raise MissingFeeRateError(
                    [f"{rate['fee_type']} (chybí kurz {rate_currency}->"
                     f"{currency.upper()})"], rate.get("country") or "?",
                    currency.upper())
            fixed *= _dec(fx)
        amount += fixed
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
    if price < 0 or shipping < 0 or costs < 0:
        raise ValueError("Cena, doprava ani náklady nesmí být záporné.")
    if not 0 <= discount_percent < 100:
        raise ValueError("Sleva musí být 0 až <100 %.")
    rates = get_fee_rates(conn, country=country, currency=currency,
                          on_date=on_date)
    gross = (_dec(price) * (Decimal("100") - _dec(discount_percent))
             / Decimal("100") + _dec(shipping)).quantize(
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
    net = gross - total_fees - _dec(costs).quantize(_CENT)
    return {
        "currency": currency.strip().upper(),
        "country": country.strip().upper(),
        "price": _money(_dec(price)),
        "discount_percent": discount_percent,
        "shipping": _money(_dec(shipping)),
        "gross": _money(gross),
        "fees": {name: _money(amount) for name, amount in breakdown.items()},
        "total_fees": _money(total_fees),
        "costs": _money(_dec(costs)),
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
    if amount < 0:
        raise ValueError("Náklad nesmí být záporný.")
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
    neznámé pro tuto měnu.
    """
    if recurring_periods < 0:
        raise ValueError("Počet období nesmí být záporný.")
    one_off = Decimal("0")
    recurring = Decimal("0")
    other_currency = []
    for cost in list_costs(conn, product_id=product_id, listing_id=listing_id):
        if cost["currency"] != currency.strip().upper():
            other_currency.append(cost)
        elif cost["is_recurring"]:
            recurring += _dec(cost["amount"])
        else:
            one_off += _dec(cost["amount"])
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
                          on_date: str | None = None) -> dict:
    """Čistý příspěvek listingu včetně evidovaných nákladů (bod 39)."""
    listing = _listing_row(conn, listing_id)
    if listing["price"] is None:
        raise ValueError(f"Listing {listing_id} nemá cenu.")
    currency = listing["currency"] or "EUR"
    costs = total_costs(conn, product_id=listing["product_id"],
                        currency=currency,
                        recurring_periods=recurring_periods)
    listing_costs = total_costs(conn, listing_id=listing_id,
                                currency=currency,
                                recurring_periods=recurring_periods)
    total = costs["total"] + listing_costs["total"]
    result = calculate(conn, price=listing["price"], country=country,
                       currency=currency, costs=total, on_date=on_date)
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
                          on_date: str | None = None) -> dict:
    """Simulace nové ceny / slevy a dopadu na čistý příspěvek.

    Předpoklady a neznámé (elasticita poptávky, konverze) jsou
    součástí výstupu — simulace neslibuje počet prodejů.
    """
    if new_price is None and not discount_percent:
        raise ValueError("Simulace potřebuje novou cenu, nebo slevu.")
    current = calculate(conn, price=price, country=country, currency=currency,
                        shipping=shipping, costs=costs, on_date=on_date)
    simulated = calculate(
        conn, price=price if new_price is None else new_price,
        country=country, currency=currency, shipping=shipping,
        discount_percent=discount_percent, costs=costs, on_date=on_date)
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
                  reason: str | None = None) -> dict:
    """Návrh ceny jako AI doporučení + žádost o schválení změny ceny.

    Nic se nemění: vznikne doporučení s podklady a čekající brána
    price_change. Provedení vyžaduje schválení majitele a i pak se
    zapíše jen lokálně (živá změna na Etsy čeká na majitele/bod 18).
    """
    listing = _listing_row(conn, listing_id)
    if listing["price"] is None:
        raise ValueError(f"Listing {listing_id} nemá současnou cenu.")
    costs = calculate_for_listing(conn, listing_id, country=country)
    simulation = simulate_price_change(
        conn, price=listing["price"], country=country,
        currency=listing["currency"] or "EUR", new_price=new_price,
        discount_percent=discount_percent, costs=costs["costs"])
    evidence = json.dumps(
        {"current_net": simulation["current"]["net_contribution"],
         "simulated_net": simulation["simulated"]["net_contribution"],
         "net_delta": simulation["net_delta"],
         "currency": simulation["simulated"]["currency"]},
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
        note=json.dumps({"new_price": new_price,
                         "discount_percent": discount_percent,
                         "recommendation_id": recommendation_id,
                         "reason": reason}, ensure_ascii=False))
    return {"recommendation_id": recommendation_id,
            "approval_id": approval_id, "simulation": simulation}


def apply_price_change(conn: sqlite3.Connection, *, listing_id: int,
                       approval_id: int, actor: str = "owner") -> dict:
    """Provede schválenou změnu ceny jen v lokální evidenci.

    Bez schválené brány price_change pro přesně tuto cenu odmítne
    a nic nemění. Na Etsy se nic neposílá — živé provedení čeká
    na majitele (bod 18).
    """
    listing = _listing_row(conn, listing_id)
    row = conn.execute("SELECT * FROM approvals WHERE id = ?",
                       (approval_id,)).fetchone()
    if row is None or row["approval_type"] != "price_change" \
            or row["entity_type"] != "listings" \
            or row["entity_id"] != listing_id:
        raise PermissionError("Schválení změny ceny pro tento listing "
                              "neexistuje (brána změny ceny, bod 41).")
    if row["decision"] != "approved":
        raise PermissionError(
            f"Změna ceny není schválená majitelem (stav: {row['decision']}).")
    used = conn.execute(
        "SELECT 1 FROM change_log WHERE approval_id = ? AND field = 'price'",
        (approval_id,)).fetchone()
    if used:
        raise PermissionError("Toto schválení už bylo použito.")
    try:
        proposal = json.loads(row["note"] or "{}")
        new_price = float(proposal["new_price"])
    except (ValueError, KeyError, TypeError) as exc:
        raise PermissionError("Schválení neobsahuje navrhovanou cenu.") from exc
    conn.execute(
        "UPDATE listings SET price = ?, version = version + 1, "
        "updated_at = datetime('now') WHERE id = ?", (new_price, listing_id))
    conn.commit()
    audit.log_change(conn, actor=actor, entity_type="listings",
                     entity_id=listing_id, field="price",
                     old_value=listing["price"], new_value=new_price,
                     reason="Schválená změna ceny zapsaná jen lokálně; "
                            "na Etsy neprovedeno (čeká na majitele/bod 18).",
                     approval_id=approval_id)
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
                               on_date: str | None = None) -> dict:
    """Interní doporučená cena z nákladů a cílové marže.

    Není to tržní průměr ani medián — čistý výpočet z fee_rates,
    nákladů a marže. Bez potvrzených sazeb (bod 37) odmítne.
    """
    if not 0 <= target_margin_percent < 100:
        raise ValueError("Cílová marže musí být 0 až <100 %.")
    rates = get_fee_rates(conn, country=country, currency=currency,
                          on_date=on_date)
    pct = sum((_dec(rates[t]["rate_percent"] or 0)
               for t in ("transaction", "payment_processing", "regulatory")),
              Decimal("0")) / Decimal("100")
    fixed = sum((_dec(rates[t]["fixed_amount"] or 0) for t in FEE_TYPES[:-1]),
                Decimal("0"))
    vat = _dec(rates["vat_on_fees"]["rate_percent"] or 0) / Decimal("100")
    margin = _dec(target_margin_percent) / Decimal("100")
    denominator = Decimal("1") - margin - pct * (Decimal("1") + vat)
    if denominator <= 0:
        raise ValueError("Při této marži a sazbách cena neexistuje "
                         "(poplatky a marže pohltí celou cenu).")
    price = (fixed * (Decimal("1") + vat) + _dec(costs)) / denominator
    price = float(price.quantize(_CENT, rounding=ROUND_HALF_UP))
    check = calculate(conn, price=price, country=country, currency=currency,
                      costs=costs, on_date=on_date)
    return {
        "label": "interní doporučená cena (výpočet z nákladů a marže, "
                 "ne tržní průměr)",
        "currency": currency.strip().upper(),
        "recommended_price": price,
        "target_margin_percent": target_margin_percent,
        "costs": _money(_dec(costs)),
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
                         market_note: str | None = None) -> dict:
    """Spojení bodu 41: tržní a interní cena vždy odděleně.

    market_recommended_price je doporučení z market_research
    (např. 40. percentil sad); uvádí se jako tržní podklad
    s poznámkou, nikdy se neslévá s interní cenou do jednoho čísla.
    """
    return {
        "market_reference": market_price_reference(
            conn, niche_id=niche_id, currency=currency),
        "market_research_recommendation": (
            {"label": "doporučení z průzkumu trhu (market_research)",
             "price": market_recommended_price, "currency": currency.upper(),
             "note": market_note}
            if market_recommended_price is not None else None),
        "internal_recommendation": internal_recommended_price(
            conn, country=country, currency=currency, costs=costs,
            target_margin_percent=target_margin_percent),
    }

"""Průzkum trhu pro „Nový Bundle“: skutečná data z Etsy API a import výsledků z libovolné AI.

Modul je záměrně nezávislý na `super_robot` (žádné těžké importy), takže jde testovat samostatně.

Tři cesty ke stejnému výstupu (schéma viz `normalize_research`):
  1. `discover()`  – automatický průzkum. Má-li Etsy API klíč, změří několik kandidátních nik na reálných
     inzerátech (počet konkurentů, ceny, velikosti sad v titulcích, oblíbenost, nejčastější tagy) a vybere
     nejlepší. Bez klíče vrátí jen odhad AI a výslovně ho tak označí (`data_source = "llm_estimate"`).
  2. `parse_research_text()` – import JSON, který vrátila libovolná AI na základě `build_ai_prompt()`.
  3. `save_research()` / `load_research()` – uložení průzkumu, ze kterého se pak vytvoří bundle.

Poctivé omezení: veřejné Etsy API neposkytuje počty prodejů. Poptávka se odhaduje z počtu oblíbení
(`num_favorers`) nejlépe hodnocených digitálních inzerátů, konkurence z počtu výsledků hledání.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

SCHEMA_VERSION = 1
MIN_IMAGES, MAX_IMAGES, DEFAULT_IMAGES = 3, 12, 5
DEFAULT_STYLE = "cohesive collection, centered composition, rich detail, harmonious colors"
DATA_SOURCES = ("etsy_api", "ai_web_research", "llm_estimate", "ai_import", "manual")
TITLE_MAX = 140
MAX_IMPORT_CHARS = 200_000

# Přibližné směnné kurzy do EUR (jen pro převod cen z inzerátů a z cizích AI); přepsatelné v config.json -> research.fx_to_eur
DEFAULT_FX_TO_EUR = {"EUR": 1.0, "USD": 0.86, "GBP": 1.15, "CAD": 0.63, "AUD": 0.56, "CHF": 1.06}

# Záložní kandidáti, když AI není k dispozici (měří se na reálných datech, ne slepě)
SEED_NICHES = [
    {"theme": "Dark Academia Botanical", "search_query": "dark academia botanical",
     "visual_style": "Vintage, moody, herbs, muted greens and browns", "audience": "Book lovers, home decorators"},
    {"theme": "Japandi Minimalist Line Art", "search_query": "japandi line art",
     "visual_style": "Soft neutral palette, minimal line art, calm negative space", "audience": "Minimalist home decor buyers"},
    {"theme": "Moody Landscape Collection", "search_query": "moody landscape",
     "visual_style": "Misty mountains and forests, deep teal and charcoal tones", "audience": "Living room and office decorators"},
    {"theme": "Witchy Cottagecore Botanicals", "search_query": "cottagecore botanical",
     "visual_style": "Folk-style herbs, mushrooms and moon motifs, warm earthy colors", "audience": "Cottagecore and boho fans"},
    {"theme": "Abstract Organic Shapes", "search_query": "abstract organic shapes",
     "visual_style": "Boho abstract shapes, terracotta, sand and sage", "audience": "Modern boho decorators"},
    {"theme": "Vintage Coastal Sketches", "search_query": "vintage coastal",
     "visual_style": "Antique sea-life sketches, soft blues and cream paper texture", "audience": "Beach house and bathroom decorators"},
]


class ResearchError(ValueError):
    """Průzkum je neplatný nebo nejde načíst."""


class MarketDataError(RuntimeError):
    """Chyba při získávání dat z Etsy. `fatal` = nemá smysl zkoušet znovu (špatný klíč)."""

    def __init__(self, message: str, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal


@dataclass
class Settings:
    default_price: float = 9.90
    min_price: float = 3.90
    max_price: float = 29.90
    fx_to_eur: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_FX_TO_EUR))
    candidates: int = 6


def settings_from_config(config: Optional[dict], default_price: float = 9.90) -> Settings:
    """Nastavení z config.json (sekce "research": min_price, max_price, candidates, fx_to_eur)."""
    cfg = (config or {}).get("research")
    cfg = cfg if isinstance(cfg, dict) else {}
    settings = Settings(default_price=float(default_price))
    for key in ("min_price", "max_price"):
        value = to_number(cfg.get(key))
        if value and value > 0:
            setattr(settings, key, value)
    count = to_number(cfg.get("candidates"))
    if count:
        settings.candidates = max(1, min(int(count), 10))
    fx = cfg.get("fx_to_eur")
    if isinstance(fx, dict):
        for code, rate in fx.items():
            rate = to_number(rate)
            if rate and rate > 0:
                settings.fx_to_eur[str(code).upper()] = rate
    return settings


# ---------------------------------------------------------------------------
# Pomocné parsování
# ---------------------------------------------------------------------------
def to_number(value: Any) -> Optional[float]:
    """'9,90 €' / '€9.90' / 9.9 / '1,250' -> float (nebo None)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    match = re.search(r"-?\d[\d\s.,]*", value)
    if not match:
        return None
    text = match.group(0).replace(" ", "").rstrip(".,")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        head, _, tail = text.rpartition(",")
        decimal = text.count(",") == 1 and len(tail) != 3  # '9,90' = desetinná čárka, '1,250' = tisíce
        text = head.replace(",", "") + ("." + tail if decimal else tail)
    elif text.count(".") > 1:
        text = text.replace(".", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _currency_from(value: Any) -> Optional[str]:
    if isinstance(value, str):
        text = value.strip()
        for symbol, code in (("€", "EUR"), ("$", "USD"), ("£", "GBP")):
            if symbol in text:
                return code
        match = re.search(r"\b([A-Za-z]{3})\b", text)
        if match and not re.fullmatch(r"-?[\d.,\s]+", text):
            return match.group(1).upper()
    return None


def extract_json(text: str) -> dict:
    """Vytáhne první JSON objekt z textu (toleruje ```json bloky a okolní komentář AI)."""
    if not isinstance(text, str) or not text.strip():
        raise ResearchError("Vložený text je prázdný.")
    if len(text) > MAX_IMPORT_CHARS:
        raise ResearchError("Vložený text je příliš dlouhý.")
    cleaned = re.sub(r"```(?:json|JSON)?", "", text).strip()
    cleaned = cleaned.replace("\u201c", '"').replace("\u201d", '"')  # „chytré“ uvozovky z chatů
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            data, _end = decoder.raw_decode(cleaned[match.start():])
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    raise ResearchError("V textu jsem nenašel platný JSON objekt. Zkopíruj celou odpověď AI včetně složených závorek { }.")


def _get(data: dict, *names: str, default: Any = None) -> Any:
    lowered = {str(k).lower(): v for k, v in data.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value not in (None, "", [], {}):
            return value
    return default


def _clean_str(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()[:limit] if isinstance(value, (str, int, float)) else ""


def _truncate_title(title: str, limit: int = TITLE_MAX) -> str:
    title = re.sub(r"\s+", " ", title).strip(" \"'*#")
    if len(title) <= limit:
        return title
    cut = title[:limit]
    if " " in cut and title[limit] != " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-|")


def clean_tags(value: Any, limit: int = 13) -> List[str]:
    """Tagy podle limitů Etsy: max. 13, každý max. 20 znaků, bez duplicit."""
    raw = value.split(",") if isinstance(value, str) else (value if isinstance(value, list) else [])
    tags: List[str] = []
    for item in raw:
        tag = str(item).strip().strip(".,;\"'*# ")[:20].strip()
        if tag and tag.lower() not in (t.lower() for t in tags):
            tags.append(tag)
        if len(tags) >= limit:
            break
    return tags


def merge_tags(primary: List[str], extra: List[str], limit: int = 13) -> List[str]:
    """Hlavní tagy doplní dalšími (např. reálnými z trhu) do limitu."""
    return clean_tags(list(primary) + list(extra), limit)


def _to_eur(amount: Optional[float], currency: Optional[str], settings: Settings, warnings: List[str], label: str) -> Optional[float]:
    if amount is None:
        return None
    code = (currency or "EUR").upper()
    rate = settings.fx_to_eur.get(code)
    if rate is None:
        warnings.append(f"Neznámá měna {code} u pole „{label}“ – hodnota ignorována (doplň kurz v config.json → research.fx_to_eur).")
        return None
    return round(amount * rate, 2)


def _money(value: Any, default_currency: Optional[str], settings: Settings, warnings: List[str], label: str) -> Optional[float]:
    """Číslo / text s měnou / {"amount", "currency"} -> EUR."""
    currency = default_currency
    if isinstance(value, dict):
        currency = _clean_str(_get(value, "currency", "currency_code", default=default_currency or ""), 5) or default_currency
        value = _get(value, "amount", "value", "price")
    elif isinstance(value, str):
        currency = _currency_from(value) or default_currency
    return _to_eur(to_number(value), currency, settings, warnings, label)


# ---------------------------------------------------------------------------
# Normalizace (jednotné schéma pro automatický i importovaný průzkum)
# ---------------------------------------------------------------------------
def normalize_research(data: Any, settings: Optional[Settings] = None) -> dict:
    """Zvaliduje a sjednotí průzkum. Tolerantní k aliasům klíčů a formátům čísel ('9,90 €').

    Vrací slovník se schématem:
      schema_version, data_source, researched_at, bundle_theme, visual_style, target_audience,
      recommended_image_count (3-12), recommended_price (EUR), currency="EUR", price_range{low,median,high},
      market{competition_count, avg_favorites, sample_size, bundle_sizes}, seo{title,description,tags},
      prompts[], keywords[], rationale{}, sources[{title,url}], confidence, notes, candidates[], warnings[]
    Vyhodí ResearchError, když chybí téma nebo vstup není objekt.
    """
    settings = settings or Settings()
    if not isinstance(data, dict):
        raise ResearchError("Průzkum musí být JSON objekt.")
    for wrapper in ("research", "result", "data"):  # AI někdy obalí výsledek do dalšího objektu
        if len(data) == 1 and isinstance(_get(data, wrapper), dict):
            data = _get(data, wrapper)
    warnings: List[str] = []

    theme = _clean_str(_get(data, "bundle_theme", "theme", "niche", "name", "title_theme", default=""), 100)
    if not theme:
        raise ResearchError("V průzkumu chybí „bundle_theme“ (název tématu/niky).")

    visual_style = _clean_str(_get(data, "visual_style", "style", "visual_description", default=""), 500)
    if not visual_style:
        visual_style = DEFAULT_STYLE
        warnings.append("Chybí „visual_style“, použit obecný styl.")
    audience = _clean_str(_get(data, "target_audience", "audience", "buyers", default=""), 300)

    # prompty
    prompts: List[str] = []
    for item in (_get(data, "prompts", "image_prompts", default=[]) or []):
        text = _clean_str(item.get("prompt") if isinstance(item, dict) else item, 1200)
        if len(text) >= 5:
            prompts.append(text)
    prompts = prompts[:MAX_IMAGES]

    # počet obrazů
    count_raw = to_number(_get(data, "recommended_image_count", "image_count", "recommended_count",
                               "number_of_images", "pieces", "set_size"))
    if count_raw is None:
        count = len(prompts) if len(prompts) >= MIN_IMAGES else DEFAULT_IMAGES
        warnings.append(f"Chybí doporučený počet obrazů, použito {count}.")
    else:
        count = int(round(count_raw))
        if not MIN_IMAGES <= count <= MAX_IMAGES:
            clamped = max(MIN_IMAGES, min(MAX_IMAGES, count))
            warnings.append(f"Počet obrazů {count} je mimo rozsah {MIN_IMAGES}–{MAX_IMAGES}, použito {clamped}.")
            count = clamped
    if prompts and len(prompts) != count:
        warnings.append(f"Průzkum obsahuje {len(prompts)} promptů, ale doporučuje {count} obrazů – chybějící prompty se dogenerují, přebytečné se zahodí.")

    # cena (vždy EUR)
    currency = _clean_str(_get(data, "currency", "price_currency", default=""), 5).upper() or None
    price_raw = _get(data, "recommended_price", "recommended_price_eur", "price_eur", "price")
    price = _money(price_raw, currency, settings, warnings, "recommended_price")
    if price is None:
        price = round(settings.default_price, 2)
        warnings.append(f"Chybí doporučená cena, použita výchozí {price:.2f} EUR.")
    elif not settings.min_price <= price <= settings.max_price:
        clamped = max(settings.min_price, min(settings.max_price, price))
        warnings.append(f"Cena {price:.2f} EUR je mimo povolený rozsah {settings.min_price:.2f}–{settings.max_price:.2f}, použito {clamped:.2f}.")
        price = round(clamped, 2)

    range_raw = _get(data, "price_range", default={})
    range_raw = range_raw if isinstance(range_raw, dict) else {}
    price_range = {key: _money(_get(range_raw, key, f"{key}_price", default=None), currency, settings, warnings, f"price_range.{key}")
                   for key in ("low", "median", "high")}

    # trh
    market_raw = _get(data, "market", "market_data", default={})
    market_raw = market_raw if isinstance(market_raw, dict) else {}
    sizes_raw = _get(market_raw, "bundle_sizes", "common_bundle_sizes", default={})
    sizes: Dict[str, int] = {}
    if isinstance(sizes_raw, dict):
        for k, v in sizes_raw.items():
            n, c = to_number(k), to_number(v)
            if n and c is not None and MIN_IMAGES - 1 <= n <= 20:
                sizes[str(int(n))] = int(c)
    competition = to_number(_get(market_raw, "competition_count", "competition", "results_count", "total_listings"))
    favorites = to_number(_get(market_raw, "avg_favorites", "avg_favorites_top", "favorites"))
    sample = to_number(_get(market_raw, "sample_size", "listings_analyzed"))
    market = {
        "competition_count": int(competition) if competition is not None else None,
        "avg_favorites": round(favorites, 1) if favorites is not None else None,
        "sample_size": int(sample) if sample is not None else None,
        "bundle_sizes": sizes,
    }

    # SEO
    seo_raw = _get(data, "seo", "listing", default={})
    seo_raw = seo_raw if isinstance(seo_raw, dict) else {}
    seo = {
        "title": _truncate_title(_clean_str(_get(seo_raw, "title", default=_get(data, "listing_title", default="")), 300)),
        "description": re.sub(r"\n{3,}", "\n\n", str(_get(seo_raw, "description", default=_get(data, "listing_description", default=""))).strip())[:5000],
        "tags": clean_tags(_get(seo_raw, "tags", default=_get(data, "tags", default=[]))),
    }

    keywords_raw = _get(data, "keywords", "top_keywords", default=[])
    keywords = clean_tags(keywords_raw if isinstance(keywords_raw, (list, str)) else [], limit=25)

    rationale_raw = _get(data, "rationale", "reasoning", default={})
    if isinstance(rationale_raw, str):
        rationale_raw = {"summary": rationale_raw}
    rationale = {str(k)[:40]: _clean_str(v, 600) for k, v in (rationale_raw.items() if isinstance(rationale_raw, dict) else []) if _clean_str(v, 600)}

    sources: List[Dict[str, str]] = []
    for item in (_get(data, "sources", "references", default=[]) or []):
        url = _clean_str(item.get("url") if isinstance(item, dict) else item, 500)
        title = _clean_str(item.get("title", "") if isinstance(item, dict) else "", 200)
        if re.match(r"^https?://\S+$", url) and url not in [s["url"] for s in sources]:
            sources.append({"title": title, "url": url})
    sources = sources[:20]

    confidence = _clean_str(_get(data, "confidence", default=""), 10).lower()
    if confidence not in ("low", "medium", "high"):
        confidence = "low"

    source = _clean_str(_get(data, "data_source", default=""), 30)
    if source not in DATA_SOURCES:
        source = "ai_import"

    candidates = []
    for item in (_get(data, "candidates", default=[]) or [])[:10]:
        if isinstance(item, dict):
            candidates.append({str(k)[:40]: v for k, v in item.items() if isinstance(v, (str, int, float, bool, type(None)))})

    return {
        "schema_version": SCHEMA_VERSION,
        "data_source": source,
        "researched_at": _clean_str(_get(data, "researched_at", "date", default=""), 40) or datetime.now().strftime("%Y-%m-%d"),
        "bundle_theme": theme,
        "visual_style": visual_style,
        "target_audience": audience,
        "recommended_image_count": count,
        "recommended_price": price,
        "currency": "EUR",
        "price_range": price_range,
        "market": market,
        "seo": seo,
        "prompts": prompts,
        "keywords": keywords,
        "rationale": rationale,
        "sources": sources,
        "confidence": confidence,
        "notes": _clean_str(_get(data, "notes", default=""), 1000),
        "candidates": candidates,
        "warnings": warnings,
    }


def parse_research_text(text: str, settings: Optional[Settings] = None) -> dict:
    """Text vložený uživatelem (odpověď AI) -> normalizovaný průzkum."""
    research = normalize_research(extract_json(text), settings)
    if research["data_source"] == "etsy_api":  # import nesmí předstírat data z naší vlastní analýzy Etsy
        research["data_source"] = "ai_import"
    return research


def summary_line(research: dict) -> str:
    market = research.get("market") or {}
    parts = [f"{research['bundle_theme']}: {research['recommended_image_count']} obrazů, {research['recommended_price']:.2f} EUR",
             f"zdroj: {research['data_source']}", f"důvěryhodnost: {research['confidence']}"]
    if market.get("competition_count") is not None:
        parts.append(f"konkurence: {market['competition_count']} inzerátů")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Etsy: skutečná data
# ---------------------------------------------------------------------------
def _read_env_file(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("'\"")
    except OSError:
        pass
    return values


class EtsyMarketClient:
    """Veřejné hledání aktivních inzerátů (stačí ETSY_API_KEY, bez OAuth)."""

    URL = "https://openapi.etsy.com/v3/application/listings/active"

    def __init__(self, api_key: str, shared_secret: Optional[str] = None, http=None,
                 sleep: Callable[[float], None] = time.sleep, timeout=(5, 30)):
        self.api_key = api_key
        self.shared_secret = shared_secret
        self.http = http or requests
        self.sleep = sleep
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> Optional["EtsyMarketClient"]:
        oauth_env = _read_env_file(Path(__file__).resolve().parent.parent / "oauth" / ".env")
        key = os.getenv("ETSY_API_KEY") or oauth_env.get("ETSY_API_KEY", "")
        if not key:
            return None
        return cls(key, os.getenv("ETSY_SHARED_SECRET") or oauth_env.get("ETSY_SHARED_SECRET") or None)

    def _headers(self) -> Dict[str, str]:
        return {"x-api-key": f"{self.api_key}:{self.shared_secret}" if self.shared_secret else self.api_key}

    def search(self, keywords: str, limit: int = 100, sort_on: str = "score") -> dict:
        params = {"keywords": keywords, "limit": max(1, min(int(limit), 100)), "sort_on": sort_on, "sort_order": "desc"}
        last = "bez odpovědi"
        for attempt in range(3):
            try:
                response = self.http.get(self.URL, headers=self._headers(), params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last = str(exc)
                self.sleep(2 ** attempt)
                continue
            status = response.status_code
            if status in (401, 403):
                raise MarketDataError(f"Etsy API odmítlo klíč (HTTP {status}). Zkontroluj ETSY_API_KEY.", fatal=True)
            if status == 429 or status >= 500:
                last = f"HTTP {status}"
                self.sleep(2 ** attempt)
                continue
            if status != 200:
                raise MarketDataError(f"Etsy API vrátilo HTTP {status}: {response.text[:200]}")
            try:
                data = response.json()
            except ValueError as exc:
                raise MarketDataError("Etsy API vrátilo neplatnou odpověď.") from exc
            return data if isinstance(data, dict) else {}
        raise MarketDataError(f"Etsy API je nedostupné ({last}).")


_SIZE_PATTERN = re.compile(r"\b\d{1,2}\s*[x×]\s*\d{1,2}\b", re.IGNORECASE)
_BUNDLE_PATTERNS = (
    re.compile(r"\bset\s+of\s+(\d{1,2})\b", re.IGNORECASE),
    re.compile(r"(?<![\dx×.])\b(\d{1,2})\s*(?:-\s*)?(?:piece|pieces|pc|pcs|print|prints|poster|posters|art|artwork|artworks|painting|paintings)\b", re.IGNORECASE),
    re.compile(r"(?<![\dx×.])\b(\d{1,2})\s*x\s*(?:prints?|posters?|art)\b", re.IGNORECASE),
)


def bundle_size_from_title(title: str) -> Optional[int]:
    """'Set of 3 Botanical Prints' -> 3; rozměry jako '8x10 print' se nepletou s počtem kusů."""
    text = _SIZE_PATTERN.sub(" ", str(title or ""))
    for pattern in _BUNDLE_PATTERNS:
        match = pattern.search(text)
        if match:
            size = int(match.group(1))
            if 2 <= size <= MAX_IMAGES:
                return size
    return None


def is_digital_listing(listing: dict) -> bool:
    kind = str(listing.get("listing_type") or listing.get("type") or "").lower()
    if kind in ("download", "both") or listing.get("is_digital") is True:
        return True
    return "digital" in str(listing.get("title", "")).lower()


def listing_price_eur(listing: dict, settings: Settings) -> Optional[float]:
    price = listing.get("price")
    if not isinstance(price, dict):
        return None
    amount, divisor = to_number(price.get("amount")), to_number(price.get("divisor")) or 100.0
    rate = settings.fx_to_eur.get(str(price.get("currency_code") or "").upper())
    if amount is None or rate is None or divisor <= 0:
        return None
    return round(amount / divisor * rate, 2)


def percentile(values: List[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct / 100.0
    low, high = int(math.floor(pos)), int(math.ceil(pos))
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def analyze_listings(listings: List[dict], settings: Settings, top_n: int = 20) -> dict:
    """Statistiky z inzerátů: ceny, sady (velikost + cena + oblíbenost), tagy, oblíbenost nejlepších."""
    seen, digital = set(), []
    for listing in listings:
        lid = listing.get("listing_id")
        if lid in seen:
            continue
        seen.add(lid)
        if is_digital_listing(listing):
            digital.append(listing)
    prices, bundles = [], []
    for listing in digital:
        price = listing_price_eur(listing, settings)
        if price is not None:
            prices.append(price)
        size = bundle_size_from_title(listing.get("title", ""))
        if size and price is not None:
            bundles.append({"size": size, "price": price, "favorites": int(to_number(listing.get("num_favorers")) or 0)})
    tags = Counter(str(t).strip().lower() for listing in digital for t in (listing.get("tags") or []) if str(t).strip())
    favorites_top = sorted(int(to_number(l.get("num_favorers")) or 0) for l in digital[:top_n])
    return {
        "sample_size": len(digital), "prices": prices, "bundles": bundles,
        "tags": tags.most_common(25),
        "favorites_median": percentile([float(f) for f in favorites_top], 50) if favorites_top else 0.0,
    }


def _charm(value: float) -> float:
    """9.37 -> 8.90, 9.6 -> 9.90 (psychologická cena končící na .90)."""
    return round(max(round(value), 1) - 0.10, 2)


def recommend_from_stats(stats: dict, settings: Settings) -> dict:
    """Doporučený počet obrazů a cena z reálných sad konkurence (vážení oblíbeností)."""
    bundles = stats["bundles"]
    weights: Counter = Counter()
    for b in bundles:
        if MIN_IMAGES <= b["size"] <= MAX_IMAGES:
            weights[b["size"]] += 1 + math.log1p(b["favorites"])
    if len(bundles) >= 5 and weights:
        count = min(weights, key=lambda s: (-weights[s], abs(s - DEFAULT_IMAGES), s))
        count_note = (f"Nejčastější a nejoblíbenější velikost sady mezi {len(bundles)} konkurenčními sadami je {count} "
                      f"(rozdělení: {dict(sorted(Counter(b['size'] for b in bundles).items()))}).")
    else:
        count = DEFAULT_IMAGES
        count_note = f"Málo konkurenčních sad v titulcích ({len(bundles)}), použita výchozí velikost {DEFAULT_IMAGES}."

    pool = [b["price"] for b in bundles if b["size"] == count]
    pool_note = f"sady po {count} kusech"
    if len(pool) < 5:
        pool, pool_note = [b["price"] for b in bundles], "všechny nalezené sady"
    if len(pool) >= 5:
        price = max(settings.min_price, min(settings.max_price, _charm(percentile(pool, 40))))
        price_note = (f"40. percentil cen ({pool_note}, {len(pool)} inzerátů): medián {percentile(pool, 50):.2f} EUR; "
                      f"cena je mírně pod mediánem kvůli konkurenceschopnosti.")
        price_range_values = pool
    else:
        price = round(settings.default_price, 2)
        price_note = f"Málo cen konkurenčních sad ({len(pool)}), použita výchozí cena {price:.2f} EUR."
        price_range_values = stats["prices"]
    price_range = {
        "low": round(percentile(price_range_values, 25), 2) if price_range_values else None,
        "median": round(percentile(price_range_values, 50), 2) if price_range_values else None,
        "high": round(percentile(price_range_values, 75), 2) if price_range_values else None,
    }
    return {"count": count, "price": price, "count_note": count_note, "price_note": price_note, "price_range": price_range,
            "bundle_sizes": dict(sorted((str(k), v) for k, v in Counter(b["size"] for b in bundles).items()))}


def evaluate_niche(search: EtsyMarketClient, query: str, settings: Settings) -> dict:
    """Změří jednu niku na reálných inzerátech (2 dotazy: obecný a „set of“)."""
    queries = (f"{query} wall art digital download", f"{query} set of prints printable wall art")
    listings: List[dict] = []
    competition = 0
    for index, q in enumerate(queries):
        data = search.search(q, limit=100)
        if index == 0:
            competition = int(to_number(data.get("count")) or 0)
        listings.extend(data.get("results") or [])
    stats = analyze_listings(listings, settings)
    demand = float(stats["favorites_median"] or 0.0)
    opportunity = (demand + 1.0) / math.log10(competition + 10)
    return {"query": query, "competition": competition, "demand": demand, "opportunity": round(opportunity, 2), "stats": stats}


# ---------------------------------------------------------------------------
# Automatický průzkum
# ---------------------------------------------------------------------------
LLM = Callable[[str], str]


def _candidates(llm: Optional[LLM], settings: Settings, theme: Optional[str], log) -> List[dict]:
    if theme:
        return [{"theme": theme, "search_query": " ".join(theme.split()[:6]), "visual_style": DEFAULT_STYLE, "audience": ""}]
    found: List[dict] = []
    if llm:
        prompt = (
            f"You are an Etsy art market analyst. Today is {datetime.now():%Y-%m-%d}. Propose {settings.candidates} DIFFERENT niches for a "
            "digital-download wall-art bundle (printable art sets) that could have strong buyer demand but manageable competition. "
            "Avoid brands, trademarks, copyrighted characters and living artists. For each give the phrase an Etsy buyer would type (2-4 words). "
            'Return ONLY raw JSON: {"candidates": [{"theme": "...", "search_query": "...", "visual_style": "detailed visual description, colors, mood", '
            '"audience": "who buys this"}]}'
        )
        try:
            data = extract_json(llm(prompt))
            for item in data.get("candidates", []):
                if isinstance(item, dict) and _clean_str(item.get("theme"), 100) and _clean_str(item.get("search_query"), 60):
                    found.append({"theme": _clean_str(item["theme"], 100), "search_query": _clean_str(item["search_query"], 60),
                                  "visual_style": _clean_str(item.get("visual_style"), 500) or DEFAULT_STYLE,
                                  "audience": _clean_str(item.get("audience"), 300)})
        except Exception as exc:  # noqa: BLE001 - AI nesmí zastavit průzkum, existují záložní nika
            log(f"   ⚠️ Kandidáty od AI se nepodařilo získat ({exc}), použiji záložní seznam nik.")
    names = {c["theme"].lower() for c in found}
    for seed in SEED_NICHES:
        if len(found) >= settings.candidates:
            break
        if seed["theme"].lower() not in names:
            found.append(dict(seed))
    return found[:settings.candidates]


def _describe(llm: Optional[LLM], candidate: dict, evaluated: dict, rec: dict, log) -> dict:
    """Styl a publikum podle skutečných dat (AI jen doplňuje popis, čísla jsou měřená)."""
    base = {"visual_style": candidate.get("visual_style") or DEFAULT_STYLE, "target_audience": candidate.get("audience", ""), "niche": ""}
    if not llm:
        return base
    tags = ", ".join(t for t, _n in evaluated["stats"]["tags"][:12])
    prompt = (
        f"Etsy digital wall-art bundle niche: '{candidate['theme']}'. Measured market data: {evaluated['competition']} competing listings, "
        f"median favourites of top listings {evaluated['demand']:.0f}, typical bundle size {rec['count']}, common tags: {tags or 'n/a'}.\n"
        'Return ONLY raw JSON: {"visual_style": "detailed visual description incl. colors and mood, suitable for AI image prompts", '
        '"target_audience": "who buys this", "niche": "one sentence in Czech why this niche is promising, based ONLY on the data above"}'
    )
    try:
        data = extract_json(llm(prompt))
        return {"visual_style": _clean_str(data.get("visual_style"), 500) or base["visual_style"],
                "target_audience": _clean_str(data.get("target_audience"), 300) or base["target_audience"],
                "niche": _clean_str(data.get("niche"), 600)}
    except Exception as exc:  # noqa: BLE001
        log(f"   ⚠️ Popis niky od AI selhal ({exc}), použit základní popis.")
        return base


def _llm_estimate(llm: Optional[LLM], settings: Settings, theme: Optional[str], log, reason: str) -> dict:
    """Bez reálných dat: odhad AI (výslovně označen). Čísla jsou orientační, ne měřená."""
    log(f"ℹ️ {reason} Průzkum je jen odhad AI, nikoli měřená data.")
    raw: dict = {}
    if llm and not theme:
        prompt = (
            f"Act as an Etsy art market analyst (today {datetime.now():%Y-%m-%d}). Pick ONE specific niche for a digital-download wall-art bundle with "
            "high demand and low competition, and ESTIMATE realistic numbers. Return ONLY raw JSON: "
            '{"bundle_theme": "...", "visual_style": "detailed visual description, colors, mood", "target_audience": "...", '
            '"recommended_image_count": 5, "recommended_price": 9.90, "rationale": "one sentence in Czech"}'
        )
        try:
            raw = extract_json(llm(prompt))
        except Exception as exc:  # noqa: BLE001
            log(f"   ⚠️ Odhad od AI selhal ({exc}), použito záložní téma.")
    if not raw or not _clean_str(raw.get("bundle_theme"), 100):
        seed = SEED_NICHES[0]
        raw = {"bundle_theme": theme or seed["theme"], "visual_style": DEFAULT_STYLE if theme else seed["visual_style"],
               "target_audience": "" if theme else seed["audience"]}
    raw.update({"data_source": "llm_estimate", "confidence": "low",
                "notes": f"{reason} Počet obrazů a cena jsou výchozí/orientační odhady, ne měřená data."})
    return normalize_research(raw, settings)


def discover(llm: Optional[LLM], search: Optional[EtsyMarketClient], settings: Optional[Settings] = None,
             theme: Optional[str] = None, log: Callable[[str], None] = print,
             step: Optional[Callable[[str], None]] = None) -> dict:
    """Automatický průzkum trhu. Vrací normalizovaný průzkum (viz `normalize_research`).

    Se zadaným `theme` měří jen toto téma (cena, počet obrazů a konkurence z reálných dat);
    bez něj vybere nejlepší z několika kandidátních nik. `step(zpráva)` slouží k hlášení průběhu/rušení.
    """
    settings = settings or Settings()
    step = step or (lambda _msg: None)
    theme = (theme or "").strip() or None
    if search is None:
        return _llm_estimate(llm, settings, theme, log, "Etsy API klíč (ETSY_API_KEY) není k dispozici.")

    candidates = _candidates(llm, settings, theme, log)
    evaluated: List[dict] = []
    for cand in candidates:
        step(f"Průzkum trhu: {cand['theme']}")
        log(f"   🔎 Měřím niku „{cand['theme']}“ na Etsy ({cand['search_query']})...")
        try:
            result = evaluate_niche(search, cand["search_query"], settings)
        except MarketDataError as exc:
            if exc.fatal:
                return _llm_estimate(llm, settings, theme, log, str(exc))
            log(f"   ⚠️ Niku „{cand['theme']}“ se nepodařilo změřit: {exc}")
            continue
        result["candidate"] = cand
        evaluated.append(result)
        log(f"      konkurence {result['competition']}, poptávka (medián oblíbení top) {result['demand']:.0f}, "
            f"skóre příležitosti {result['opportunity']}, vzorek {result['stats']['sample_size']} digitálních inzerátů")
    if not evaluated:
        return _llm_estimate(llm, settings, theme, log, "Z Etsy se nepodařilo získat žádná data.")

    best = evaluated[0] if theme else max(evaluated, key=lambda e: e["opportunity"])
    stats = best["stats"]
    rec = recommend_from_stats(stats, settings)
    cand = best["candidate"]
    described = _describe(llm, cand, best, rec, log)

    ranked = sorted(evaluated, key=lambda e: -e["opportunity"])
    sample = stats["sample_size"]
    confidence = "high" if sample >= 60 and len(stats["bundles"]) >= 15 else "medium" if sample >= 25 and len(stats["bundles"]) >= 5 else "low"
    rationale = {
        "niche": described["niche"] or (f"Nejvyšší skóre příležitosti ({best['opportunity']}) z {len(evaluated)} změřených nik." if not theme
                                        else f"Téma zadal uživatel; změřeno {sample} digitálních inzerátů."),
        "image_count": rec["count_note"],
        "price": rec["price_note"],
    }
    raw = {
        "data_source": "etsy_api", "bundle_theme": cand["theme"], "visual_style": described["visual_style"],
        "target_audience": described["target_audience"], "recommended_image_count": rec["count"],
        "recommended_price": rec["price"], "currency": "EUR", "price_range": rec["price_range"],
        "market": {"competition_count": best["competition"], "avg_favorites": best["demand"], "sample_size": sample,
                   "bundle_sizes": rec["bundle_sizes"]},
        "keywords": [t for t, _n in stats["tags"]][:25],
        "rationale": rationale, "confidence": confidence,
        "notes": "Data z veřejného Etsy API (aktivní inzeráty). Etsy neposkytuje počty prodejů; poptávka = počet oblíbení nejlepších inzerátů, "
                 "konkurence = počet výsledků hledání. Ceny převedeny na EUR přibližným kurzem.",
        "candidates": [{"theme": e["candidate"]["theme"], "query": e["query"], "competition": e["competition"],
                        "demand": round(e["demand"], 1), "opportunity": e["opportunity"]} for e in ranked],
    }
    research = normalize_research(raw, settings)
    log(f"✅ Průzkum hotov: {summary_line(research)}")
    return research


# ---------------------------------------------------------------------------
# Prompt pro libovolnou AI (uživatel výsledek vloží do aplikace)
# ---------------------------------------------------------------------------
AI_PROMPT_TEMPLATE = """You are an Etsy market research analyst. Research the Etsy market for a DIGITAL DOWNLOAD wall-art BUNDLE (a set of printable art prints sold as ONE listing) and answer with ONE JSON object only.

TASK
{theme_line}
Today is {today}. Use web search / browsing tools. If you cannot browse the web, say so in "notes" and set "confidence" to "low". NEVER invent numbers: when you could not find a value, use null.

HOW TO RESEARCH (use real, current data)
1. Search Etsy for the niche + "digital download wall art" and for "set of printable wall art". Look at the first 30-50 relevant digital-download listings.
2. Record from them: the price range, the most common bundle sizes (e.g. "Set of 3 / 5 / 6" in titles), recurring title words and tags, the number of search results (competition) and favourites/reviews as a demand signal.
3. Check demand trends for the last 12 months (Google Trends, Pinterest Trends, Etsy trending searches).
4. Decide which niche has strong demand with manageable competition, how many prints the bundle should contain, and which price in EUR is competitive.

RULES
- Only real data with sources (URLs you actually opened). Unknown value = null.
- All prices in EUR (convert other currencies and write the rate you used in "notes").
- No brands, trademarks, copyrighted characters or living artists' names in the theme, tags or prompts.
- "recommended_image_count" must be an integer from 3 to 12.
- "prompts": exactly "recommended_image_count" different English image-generation prompts for the bundle. They must look like one cohesive collection, have NO text, letters or logos in the image, and each must end with: vertical 3:4 portrait, main subject centered with generous empty margins.
- "seo.title" max 140 characters, plain text, no emojis. "seo.tags" exactly 13 tags, each max 20 characters. "seo.description" 150-300 words of sales copy mentioning instant digital download; do NOT mention AI.
- Write "rationale" values in Czech.

OUTPUT FORMAT - respond with RAW JSON only (no markdown, no commentary before or after), with exactly these keys:
{{
  "bundle_theme": "name of the niche/theme (max 100 chars)",
  "visual_style": "detailed visual description: motifs, colors, mood",
  "target_audience": "who buys this",
  "recommended_image_count": 5,
  "recommended_price": 9.90,
  "currency": "EUR",
  "price_range": {{"low": 0.0, "median": 0.0, "high": 0.0}},
  "market": {{
    "competition_count": null,
    "avg_favorites": null,
    "sample_size": 0,
    "bundle_sizes": {{"3": 0, "5": 0, "6": 0}}
  }},
  "keywords": ["most common real keywords/tags from top listings"],
  "seo": {{"title": "...", "description": "...", "tags": ["13 tags"]}},
  "prompts": ["prompt 1", "prompt 2"],
  "rationale": {{"niche": "proč tato nika", "image_count": "proč tento počet obrazů", "price": "proč tato cena"}},
  "sources": [{{"title": "...", "url": "https://..."}}],
  "confidence": "low | medium | high",
  "notes": "limitations, assumptions, currency rates used",
  "researched_at": "{today}"
}}
"""


def build_ai_prompt(theme: str = "", today: Optional[str] = None) -> str:
    """Prompt, který uživatel vloží do libovolné AI (nejlépe s přístupem na web); výsledné JSON vloží do aplikace."""
    theme = _clean_str(theme, 100)
    theme_line = (f'Research this specific niche: "{theme}".' if theme else
                  "Pick the best niche yourself: compare at least 5 candidate niches on real Etsy data and choose the one with the best demand-to-competition ratio.")
    return AI_PROMPT_TEMPLATE.format(theme_line=theme_line, today=today or datetime.now().strftime("%Y-%m-%d"))


# ---------------------------------------------------------------------------
# Ukládání průzkumů (data/research/<id>.json)
# ---------------------------------------------------------------------------
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _slug(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]+", "-", folded).strip("-")[:30] or "research"


def save_research(research: dict, directory: os.PathLike) -> str:
    """Uloží průzkum a vrátí jeho id (YYMMDD-HHMMSS-téma)."""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{datetime.now():%y%m%d-%H%M%S}-{_slug(research.get('bundle_theme', ''))}"
    rid, n = base, 1
    while (folder / f"{rid}.json").exists():
        n += 1
        rid = f"{base}-{n}"
    tmp = folder / f"{rid}.json.tmp"
    tmp.write_text(json.dumps(research, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / f"{rid}.json")
    return rid


def load_research(rid: str, directory: os.PathLike, settings: Optional[Settings] = None) -> dict:
    """Načte uložený průzkum (znovu ho zvaliduje; id je chráněné proti cestám mimo složku)."""
    if not isinstance(rid, str) or not _ID_RE.match(rid):
        raise ResearchError("Neplatné id průzkumu.")
    path = Path(directory) / f"{rid}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResearchError("Průzkum nebyl nalezen nebo je poškozený.") from exc
    return normalize_research(data, settings)


def list_researches(directory: os.PathLike, limit: int = 8) -> List[dict]:
    """Poslední uložené průzkumy (nejnovější první) pro stránku Generovat."""
    folder = Path(directory)
    if not folder.is_dir():
        return []
    items = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        if len(items) >= limit:
            break
        try:
            research = normalize_research(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, ResearchError):
            continue
        items.append({"id": path.stem, "theme": research["bundle_theme"], "count": research["recommended_image_count"],
                      "price": research["recommended_price"], "source": research["data_source"],
                      "confidence": research["confidence"], "has_prompts": bool(research["prompts"]),
                      "warnings": research["warnings"]})
    return items

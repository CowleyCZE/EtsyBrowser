"""Gemini Deep Research jako ruční bezplatný zdroj rešerší (bod 144).

Deep Research v aplikaci Gemini (free plán) běží ručně v prohlížeči
majitele: tento modul jen (1) vygeneruje zadání (prompt) pro trendy,
konkurenci a SEO/niche otázky wall-artu pro evropský trh a (2) importuje
hotovou zprávu (vložený text/Markdown nebo export z Google Docs) do
stávající tabulky ``research_runs`` se ``source='gemini_deep_research'``.

Žádné API, žádný API klíč, žádná automatizace prohlížeče ani scraping:
API agent Deep Research je placený a rozpočet projektu je 0 €. Schéma
databáze se nemění; celý text zprávy, URL zdrojů a metadata běhu se
ukládají do JSON sloupce ``parameters``. Idempotenci drží SHA-256 hash
obsahu v ``result_file_path`` (unikátní index ``(result_file_path,
run_at)``), takže opakovaný import téže zprávy nevytvoří duplicitu.

Rešerše je jen podklad: výstupy mohou obsahovat chyby a neplatné
citace, nenahrazují licenční evidenci ani schválení výroby majitelem.
Citace je před použitím v SEO/výrobě nutné ověřit. Postup krok za
krokem: docs/gemini-deep-research.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime
from typing import Optional
from urllib.parse import urlparse

SOURCE = "gemini_deep_research"

# Limity importu: zpráva z Deep Research bývá dlouhá, ale neomezený
# text do SQLite nepatří (ochrana před omylem vloženým obřím souborem).
MAX_QUERY_CHARS = 2_000
MAX_REPORT_CHARS = 200_000
MAX_SOURCE_URLS = 200

DEFAULT_MARKET = "Evropa (EU, primárně Německo, Francie, Nizozemsko, Skandinávie)"
DEFAULT_LANGUAGE = "angličtina (SEO pro Etsy), shrnutí a doporučení česky"

# Šablony zadání: klíč -> (název, popis, specifické otázky).
TEMPLATES: dict[str, dict] = {
    "trend": {
        "label": "Trendy wall-artu",
        "description": "Aktuální trendy motivů, stylů a barev pro digitální "
                       "wall-art na evropském trhu.",
        "questions": [
            "Které motivy, styly a barevné palety digitálního wall-artu "
            "právě rostou na evropském trhu (Etsy a srovnatelné platformy) "
            "a jaký je pro to důkaz?",
            "Které trendy jsou sezónní (vánoce, jaro, svatby, stěhování) "
            "a kdy je potřeba produkty připravit, aby stihly sezónu?",
            "Které trendy už naopak opadají nebo jsou přesycené nabídkou?",
            "Jaké formáty a balíčky (sety 2–3 posterů, galerie) se "
            "v Evropě prodávají a v jakém cenovém pásmu v EUR?",
        ],
    },
    "competition": {
        "label": "Konkurence",
        "description": "Přehled konkurence: kdo prodává podobný wall-art, "
                       "za kolik a čím se odlišit.",
        "questions": [
            "Které Etsy obchody a listingy jsou hlavní konkurencí pro "
            "dané téma na evropském trhu a co nabízejí (počet obrázků, "
            "formáty, cena v EUR, hodnocení)?",
            "Jaké jsou typické ceny, slevy a obsah balíčků u konkurence "
            "a kde je prostor pro odlišení bez cenové války?",
            "Jaké slabiny mají konkurenční listingy (popisy, náhledy, "
            "recenze, doručení souborů), které lze využít?",
            "Které přístupy konkurence by mohly porušovat pravidla Etsy "
            "nebo autorská práva a je nutné se jim vyhnout?",
        ],
    },
    "seo": {
        "label": "SEO a nika",
        "description": "Klíčová slova, titulky a výběr niky pro Etsy SEO "
                       "v angličtině pro evropské kupující.",
        "questions": [
            "Jaká anglická klíčová slova a fráze (long-tail) používají "
            "evropští kupující pro dané téma na Etsy a jaká je jejich "
            "relativní poptávka a konkurence?",
            "Jaké titulky, tagy a atributy mají úspěšné listingy v této "
            "nice a co z toho lze převzít jako vzor (ne kopírovat)?",
            "Které pod-niky (místnosti, styly, příležitosti, cílové "
            "skupiny) jsou v Evropě nedostatečně obsloužené?",
            "Jaká rizika má nika z pohledu sezónnosti, přesycení a "
            "autorských práv (značky, postavy, cizí díla)?",
        ],
    },
}

_URL_RE = re.compile(r"https?://[^\s<>\[\]()\"']+")
_TRAILING_PUNCT = ".,;:!?…"


def template_kinds() -> list[dict]:
    """Dostupné šablony zadání pro GUI/MCP (klíč, název, popis)."""
    return [{"kind": kind, "label": spec["label"],
             "description": spec["description"]}
            for kind, spec in TEMPLATES.items()]


def build_prompt(template_kind: str, topic: str,
                 market: str = DEFAULT_MARKET,
                 language: str = DEFAULT_LANGUAGE,
                 today: Optional[date] = None) -> str:
    """Vygeneruje zadání pro ruční běh Gemini Deep Research.

    Zadání vždy vyžaduje trh, jazyk, datum a citace s URL zdroji, aby
    šla zpráva po importu ověřit. Neznámá šablona/prázdné téma =
    ValueError (česky, pro GUI).
    """
    kind = str(template_kind or "").strip()
    if kind not in TEMPLATES:
        raise ValueError(
            f"Neznámá šablona rešerše: {kind or '(prázdná)'}. "
            f"Dostupné: {', '.join(sorted(TEMPLATES))}.")
    clean_topic = str(topic or "").strip()
    if not clean_topic:
        raise ValueError("Téma rešerše nesmí být prázdné.")
    if len(clean_topic) > MAX_QUERY_CHARS:
        raise ValueError(
            f"Téma rešerše je příliš dlouhé (max {MAX_QUERY_CHARS} znaků).")
    clean_market = str(market or "").strip() or DEFAULT_MARKET
    clean_language = str(language or "").strip() or DEFAULT_LANGUAGE
    day = today or date.today()
    spec = TEMPLATES[kind]
    questions = "\n".join(
        f"{index}. {question}"
        for index, question in enumerate(spec["questions"], start=1))
    return f"""# Zadání rešerše: {spec['label']} — {clean_topic}

Jsi výzkumný asistent pro malý Etsy obchod s digitálním wall-artem
(stahovatelné postery/tisky). Proveď hlubokou rešerši na téma níže
a napiš zprávu, ze které půjde rozhodnout, co vyrábět a jak to
nabízet. Datum rešerše: {day.isoformat()}.

- Téma: {clean_topic}
- Trh: {clean_market}
- Jazyk zprávy a SEO výstupů: {clean_language}
- Měna cen: EUR

## Otázky, na které odpověz
{questions}

## Povinná pravidla zprávy
- Ke každému podstatnému tvrzení uveď citaci zdroje: název zdroje,
  URL a datum, ke kterému informace platí. Bez zdroje tvrzení
  označ jako odhad.
- Rozlišuj ověřená fakta, odhady a vlastní doporučení. Nevymýšlej
  objemy vyhledávání, prodeje ani statistiky; když data chybí,
  napiš to výslovně.
- Uváděj jen informace aktuální k datu rešerše výše; starší zdroje
  označ rokem vydání.
- Nejde o právní radu: u autorských práv a licencí jen upozorni na
  rizika, rozhodnutí nech na majiteli obchodu.

## Struktura zprávy
1. Shrnutí (max 10 vět) a hlavní doporučení.
2. Odpovědi na otázky výše, každá s citacemi.
3. Konkrétní návrhy produktů/SEO (titulky, tagy) pro evropský trh.
4. Rizika a co ověřit před výrobou.
5. Seznam všech zdrojů s URL na konci zprávy.
"""


def extract_source_urls(text: str) -> list[str]:
    """URL zdrojů z textu zprávy (deduplikované, v pořadí výskytu)."""
    urls: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.findall(str(text or "")):
        url = match.rstrip(_TRAILING_PUNCT)
        # Markdown odkaz [text](url) i závorka na konci věty.
        while url.endswith(")") and url.count("(") < url.count(")"):
            url = url[:-1].rstrip(_TRAILING_PUNCT)
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        if url not in seen:
            seen.add(url)
            urls.append(url)
        if len(urls) >= MAX_SOURCE_URLS:
            break
    return urls


def _parse_run_at(value: str) -> str:
    """Datum běhu rešerše jako YYYY-MM-DD; neplatné/budoucí odmítne."""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Datum rešerše nesmí být prázdné (tvar YYYY-MM-DD).")
    parsed: Optional[date] = None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(raw, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        raise ValueError(
            f"Datum rešerše musí být ve tvaru YYYY-MM-DD, ne: {raw!r}.")
    if parsed > date.today():
        raise ValueError("Datum rešerše nesmí být v budoucnosti.")
    return parsed.isoformat()


def validate_import(query: str, report_text: str, run_at: str,
                    template_kind: str = "") -> dict:
    """Ověří a znormalizuje import; chyby jako české ValueError.

    Zpráva bez URL zdrojů se neodmítá — jen se označí
    (``sources_missing``), protože citace mohly při exportu z Google
    Docs ztratit odkazy; majitel je pak musí doplnit/ověřit ručně.
    """
    clean_query = str(query or "").strip()
    if not clean_query:
        raise ValueError("Dotaz (téma rešerše) nesmí být prázdný.")
    if len(clean_query) > MAX_QUERY_CHARS:
        raise ValueError(
            f"Dotaz je příliš dlouhý (max {MAX_QUERY_CHARS} znaků).")
    clean_report = str(report_text or "").strip()
    if not clean_report:
        raise ValueError(
            "Zpráva z Deep Research nesmí být prázdná — vlož text "
            "zprávy nebo nahraj export z Google Docs (.md/.txt).")
    if len(clean_report) > MAX_REPORT_CHARS:
        raise ValueError(
            f"Zpráva je příliš velká ({len(clean_report)} znaků, "
            f"max {MAX_REPORT_CHARS}). Zkrať ji, nebo ji rozděl.")
    kind = str(template_kind or "").strip()
    if kind and kind not in TEMPLATES:
        raise ValueError(
            f"Neznámá šablona rešerše: {kind}. "
            f"Dostupné: {', '.join(sorted(TEMPLATES))}.")
    day = _parse_run_at(run_at)
    urls = extract_source_urls(clean_report)
    digest = hashlib.sha256(
        f"{clean_query}\n{day}\n{clean_report}".encode("utf-8")
    ).hexdigest()
    return {
        "query": clean_query,
        "report_text": clean_report,
        "run_at": day,
        "template_kind": kind,
        "source_urls": urls,
        "sources_missing": not urls,
        "content_sha256": digest,
        "char_count": len(clean_report),
    }


def import_report(conn: sqlite3.Connection, *, query: str,
                  report_text: str, run_at: str,
                  template_kind: str = "",
                  market: str = DEFAULT_MARKET,
                  language: str = DEFAULT_LANGUAGE,
                  imported_via: str = "gui") -> dict:
    """Uloží zprávu do research_runs (source=gemini_deep_research).

    Idempotentní: stejný dotaz+datum+text vrátí existující záznam
    s ``duplicate=True`` a nic nepřepíše. Zpráva bez zdrojů se uloží
    označená ``sources_missing`` a s varováním ve výsledku.
    """
    from manager import importer

    data = validate_import(query, report_text, run_at, template_kind)
    parameters = json.dumps({
        "template_kind": data["template_kind"] or None,
        "market": str(market or "").strip() or DEFAULT_MARKET,
        "language": str(language or "").strip() or DEFAULT_LANGUAGE,
        "report_text": data["report_text"],
        "source_urls": data["source_urls"],
        "sources_missing": data["sources_missing"],
        "content_sha256": data["content_sha256"],
        "char_count": data["char_count"],
        "imported_via": str(imported_via or "gui"),
    }, ensure_ascii=False)
    result = importer.upsert_research_run(
        conn, query=data["query"], parameters=parameters,
        result_file_path=f"{SOURCE}:{data['content_sha256']}",
        source=SOURCE, run_at=data["run_at"], update_existing=False)
    conn.commit()
    warnings = []
    if data["sources_missing"]:
        warnings.append(
            "Zpráva neobsahuje žádné URL zdrojů — citace před použitím "
            "v SEO/výrobě doplň a ověř ručně.")
    if result["duplicate"]:
        warnings.append(
            "Tatáž zpráva už v databázi je; duplicita nevznikla.")
    return {
        "research_run_id": result["id"],
        "created": result["created"],
        "duplicate": result["duplicate"],
        "source": SOURCE,
        "query": data["query"],
        "run_at": data["run_at"],
        "template_kind": data["template_kind"] or None,
        "source_urls": data["source_urls"],
        "sources_missing": data["sources_missing"],
        "content_sha256": data["content_sha256"],
        "char_count": data["char_count"],
        "warnings": warnings,
    }


def list_reports(conn: sqlite3.Connection, limit: int = 20,
                 include_text: bool = False) -> list[dict]:
    """Poslední importované Gemini rešerše (nejnovější první)."""
    rows = conn.execute(
        "SELECT id, query, parameters, source, run_at, created_at "
        "FROM research_runs WHERE source = ? "
        "ORDER BY run_at DESC, id DESC LIMIT ?",
        (SOURCE, max(1, min(int(limit), 100)))).fetchall()
    reports = []
    for row in rows:
        try:
            params = json.loads(row[2] or "{}")
        except ValueError:
            params = {}
        if not isinstance(params, dict):
            params = {}
        item = {
            "research_run_id": row[0],
            "query": row[1],
            "source": row[3],
            "run_at": row[4],
            "created_at": row[5],
            "template_kind": params.get("template_kind"),
            "market": params.get("market"),
            "language": params.get("language"),
            "source_urls": params.get("source_urls") or [],
            "sources_missing": bool(params.get("sources_missing")),
            "content_sha256": params.get("content_sha256"),
            "char_count": params.get("char_count"),
            "imported_via": params.get("imported_via"),
        }
        if include_text:
            item["report_text"] = params.get("report_text") or ""
        reports.append(item)
    return reports

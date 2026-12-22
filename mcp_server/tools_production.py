"""MCP nástroje výroby (bod 113): výzkum, generování, fronta, prompty, témata.

Modul se importuje na konci ``mcp_server.service_layer`` (centrální
integrace), proto z něj importuje dekorátor :func:`mcp_tool` a helper
``_validate_allowed_path`` — v době importu už jsou definované.
Dekorátor řeší scope podle risk třídy, audit, idempotenci a
dvoufázové potvrzení (``confirm_token``) podle ``mcp_server.access``;
registrace do ``TOOLS``/``TOOL_RISK``/``CONFIRM_TOOLS``/
``OPEN_WORLD_TOOLS`` je centrální, tady jsou jen mapy ``TOOLS_113``,
``RISK_113``, ``CONFIRM_113`` a ``OPEN_WORLD_113``.

Zásady stejné jako zbytek servisní vrstvy:

- každý zápisový nástroj má ``dry_run`` a ``idempotency_key``;
  ``dry_run=True`` skutečně nic nezapíše a nespustí úlohu, jen vrátí
  plán s ``ready``/``blockers``/``warnings`` (odhad, chybějící klíče),
- destruktivní nástroj (``queue_delete``, risk D) má
  ``dry_run=True`` jako výchozí a vyžaduje ``confirm_token``
  z dry-runu (vynutí dekorátor po integraci do access.py),
- generování běží jako úlohy sdíleného JobManageru (jako GUI),
  výsledek se čte přes ``jobs_get``/``job_result``,
- vstupy se validují fail-closed: neplatný argument = chyba,
  chybějící klíč/prázdná fronta = blocker v dry-runu a odmítnutí
  při živém spuštění (úloha by stejně selhala),
- jména souborů fronty musí přesně odpovídat existujícím souborům
  a cesta musí zůstat uvnitř fronty (``src/path_safety.py``, bod 99);
  cílové cesty zápisů musí být v povolených kořenech (bod 102),
- náhledy se vracejí jako malé JPEG miniatury v base64, nikdy celé
  velké soubory; hodnoty klíčů se nikdy nevracejí, jen názvy
  chybějících.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp_server.service_layer import _validate_allowed_path, mcp_tool
from src.logger import setup_logger

logger = setup_logger("mcp_server.tools_production")

# Klíče potřebné pro generování jako v GUI (gui/app.py GENERATE_KEYS).
GENERATE_KEYS = ["GROQ_API_KEY", "POLLINATIONS_API_KEY"]

# Limity vstupů (fail-closed; GUI používá stejné nebo přísnější).
MAX_THEME_CHARS = 100
MAX_PROMPT_CHARS = 2000
MAX_TOPIC_CHARS = 300
MAX_RESEARCH_TEXT_CHARS = 200_000
MAX_PROMPTS_TEXT_CHARS = 200_000
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # MCP upload; GUI dovoluje 80 MB z disku
MAX_UPLOAD_PIXELS = 80_000_000
MAX_THUMBNAIL_SIDE = 512
VARIANT_PURPOSES = ("variant", "pozadi")


# ---------------------------------------------------------------------------
# Pomocné validace a plány
# ---------------------------------------------------------------------------

def _clean_theme(theme: str) -> str:
    """Téma jako v GUI: sbalené mezery, max 100 znaků (delší = chyba)."""
    text = " ".join(str(theme or "").split())
    if len(text) > MAX_THEME_CHARS:
        raise ValueError(
            f"Téma je příliš dlouhé ({len(text)} znaků, max "
            f"{MAX_THEME_CHARS}).")
    return text


def _plan(action: str, blockers: list[str],
          warnings: list[str] | None = None, **extra: Any) -> dict:
    """Jednotný plán zápisového nástroje (dry-run i živé spuštění)."""
    return {"action": action, "ready": not blockers,
            "blockers": blockers, "warnings": warnings or [], **extra}


def _require_ready(plan: dict) -> None:
    """Živé spuštění s blokery odmítne stejně jako GUI (fail-closed)."""
    if plan["blockers"]:
        raise PermissionError(
            "Akce se nespouští, předkontrola našla blokery: "
            + "; ".join(plan["blockers"]))


def _missing_blockers(keys: list[str]) -> list[str]:
    """Blockery za chybějící klíče (jen názvy, nikdy hodnoty)."""
    from gui import tasks

    return [f"chybí klíč {key} v Nastavení (.env)"
            for key in tasks.missing_keys(keys)]


def _submit_job(name: str, func, args: tuple = ()) -> str:
    """Založí úlohu ve sdíleném JobManageru jako GUI/start_* nástroje."""
    from src import jobs

    job = jobs.get_manager().submit(name, func, args=args)
    return job.id


def _queue_items() -> list[dict]:
    """Soubory vstupní fronty v uloženém pořadí (jako GUI galerie)."""
    from gui import tasks

    return tasks.queue_files()


def _queue_names() -> list[str]:
    """Relativní jména souborů fronty (normalizovaná na lomítka)."""
    return [str(item["name"]).replace("\\", "/")
            for item in _queue_items()]


def _validate_queue_name(name: str) -> str:
    """Jméno musí být existující soubor fronty a cesta uvnitř fronty.

    Vrací normalizované relativní jméno; jinak ValueError. Chrání
    proti ``../``, absolutním cestám i symlinkům ven (bod 99) a
    proti jménům, která ve frontě nejsou (fail-closed).
    """
    from gui import core
    from src.path_safety import resolve_inside_root

    clean = str(name or "").strip().replace("\\", "/")
    if not clean:
        raise ValueError("Jméno souboru fronty nesmí být prázdné.")
    if clean not in _queue_names():
        raise ValueError(
            f"Soubor {clean!r} není ve vstupní frontě; jména ber "
            "z nástroje queue_list.")
    path = resolve_inside_root(core.TO_EDIT_DIR, clean)
    _validate_allowed_path(str(path), path, "Soubor fronty")
    return clean


def _validate_queue_selection(files: list[str] | None) -> list[str]:
    """Výběr souborů fronty: jen existující, bez duplicit, v pořadí fronty."""
    names = _queue_names()
    if not files:
        return names
    if not isinstance(files, list) or not all(
            isinstance(f, str) for f in files):
        raise ValueError("files musí být seznam jmen souborů fronty.")
    selected = [str(f).strip().replace("\\", "/") for f in files]
    if len(set(selected)) != len(selected):
        raise ValueError("Výběr souborů fronty obsahuje duplicity.")
    unknown = [f for f in selected if f not in names]
    if unknown:
        raise ValueError(
            "Tyto soubory nejsou ve vstupní frontě: "
            + ", ".join(unknown)
            + "; jména ber z nástroje queue_list.")
    for name in selected:
        _validate_queue_name(name)
    # Pořadí fronty (queue_order), ne pořadí zadání — jako GUI.
    return [name for name in names if name in set(selected)]


def _validate_topics(topics: dict[str, str],
                     *, require_text: bool) -> dict[str, str]:
    """Témata jen k existujícím souborům fronty, text max 300 znaků."""
    if not isinstance(topics, dict) or not topics:
        raise ValueError(
            "topics musí být neprázdný objekt {jméno souboru: téma}.")
    if len(topics) > 500:
        raise ValueError("Příliš mnoho témat najednou (max 500).")
    clean: dict[str, str] = {}
    for name, topic in topics.items():
        if not isinstance(topic, str):
            raise ValueError(  # noqa: TRY004 - neplatný vstup klienta
                f"Téma pro {name!r} musí být text.")
        text = " ".join(topic.split())
        if len(text) > MAX_TOPIC_CHARS:
            raise ValueError(
                f"Téma pro {name!r} je příliš dlouhé "
                f"(max {MAX_TOPIC_CHARS} znaků).")
        if require_text and not text:
            raise ValueError(f"Téma pro {name!r} nesmí být prázdné.")
        clean[_validate_queue_name(str(name))] = text
    return clean


def _save_topics(topics: dict[str, str]) -> None:
    """Atomicky uloží témata do topics.json vedle fronty (jako GUI)."""
    from gui import tasks
    from manager.atomic_json import atomic_write_json

    target = tasks.topics_path()
    _validate_allowed_path(str(target), target, "Soubor témat fronty")
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, topics, indent=2)


def _research_summary(research: dict) -> dict:
    """Stručný souhrn průzkumu bez celého obsahu (téma, rozsah, cena)."""
    seo = research.get("seo") or {}
    return {
        "bundle_theme": research.get("bundle_theme", ""),
        "recommended_image_count": research.get(
            "recommended_image_count"),
        "recommended_price": research.get("recommended_price"),
        "data_source": research.get("data_source", ""),
        "confidence": research.get("confidence", ""),
        "prompts_count": len(research.get("prompts") or []),
        "seo_complete": bool(seo.get("title")
                             and seo.get("description")
                             and len(seo.get("tags") or []) >= 10),
    }


def _image_result(name: str, data: bytes | None, **extra: Any) -> dict:
    """Miniatura jako base64 JPEG; None z backendu = chyba, ne prázdno."""
    if not data:
        raise ValueError(
            f"Náhled souboru {name!r} nelze vytvořit (soubor chybí, "
            "není obrázek, nebo je poškozený).")
    return {"name": name, "media_type": "image/jpeg",
            "size_bytes": len(data),
            "data_base64": base64.b64encode(data).decode("ascii"),
            **extra}


# ---------------------------------------------------------------------------
# Výzkum trhu (start / import / build bundle / prompt)
# ---------------------------------------------------------------------------

@mcp_tool("research_prompt")
def research_prompt(theme: str = "") -> dict:
    """Prompt pro libovolnou AI, jejíž JSON výstup importuje research_import."""
    from gui import tasks

    clean = _clean_theme(theme)
    return {"theme": clean, "prompt": tasks.ai_prompt(clean)}


@mcp_tool("research_start")
def research_start(theme: str = "", dry_run: bool = False,
                   idempotency_key: str = "") -> dict:
    """Spustí samotný průzkum trhu jako úlohu; vrací job_id.

    Bez tématu se vybere nejlepší nika. Průzkum se uloží do
    data/research (seznam research_list, detail research_detail);
    bundle z něj vytvoří research_build_bundle. Potřebuje
    ETSY_API_KEY (skutečná data), nebo GROQ_API_KEY (odhad AI) —
    bez obou živé spuštění odmítne. dry_run=True jen vrátí plán.
    """
    from gui import tasks

    clean = _clean_theme(theme)
    blockers: list[str] = []
    if not tasks.etsy_data_available():
        blockers = _missing_blockers(["GROQ_API_KEY"])
        if blockers:
            blockers = [("pro průzkum chybí ETSY_API_KEY (skutečná "
                         "data) i GROQ_API_KEY (odhad AI) "
                         "v Nastavení")]
    plan = _plan(
        "research_start", blockers,
        theme=clean,
        data_source=("etsy_api" if tasks.etsy_data_available()
                     else "ai_estimate"),
        estimate={"groq_calls": 0 if tasks.etsy_data_available() else 1})
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    name = ("MCP: průzkum trhu: " + clean if clean
            else "MCP: průzkum trhu (výběr nejlepší niky)")
    job_id = _submit_job(name, tasks.run_market_research, (clean,))
    return {**plan, "dry_run": False, "job_id": job_id}


@mcp_tool("research_import")
def research_import(text: str, dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Zvaliduje JSON průzkum z libovolné AI a uloží ho; vrací research_id.

    Text je odpověď AI na prompt z research_prompt. dry_run=True
    text jen zvaliduje a vrátí souhrn průzkumu, nic neuloží.
    Neplatný JSON/průzkum odmítne s českým důvodem v obou režimech.
    """
    from automation import market_research
    from gui import tasks

    raw = str(text or "")
    if not raw.strip():
        raise ValueError("Text průzkumu nesmí být prázdný.")
    if len(raw) > MAX_RESEARCH_TEXT_CHARS:
        raise ValueError(
            f"Text průzkumu je příliš dlouhý ({len(raw)} znaků, max "
            f"{MAX_RESEARCH_TEXT_CHARS}).")
    try:
        research = market_research.parse_research_text(
            raw, tasks.research_settings())
    except market_research.ResearchError as exc:
        raise ValueError(f"Průzkum nelze importovat: {exc}") from exc
    plan = _plan("research_import", [],
                 research=_research_summary(research))
    if dry_run:
        return {**plan, "dry_run": True}
    _validate_allowed_path(str(tasks.RESEARCH_DIR), tasks.RESEARCH_DIR,
                           "Složka výzkumů")
    research_id = tasks.import_research(raw)
    return {**plan, "dry_run": False, "research_id": research_id}


@mcp_tool("research_build_bundle")
def research_build_bundle(research_id: str, dry_run: bool = False,
                          idempotency_key: str = "") -> dict:
    """Vytvoří bundle z uloženého/importovaného průzkumu jako úlohu.

    Vrací job_id. Klíče se vyžadují podle úplnosti průzkumu
    (Pollinations vždy, Groq jen když průzkum nemá všechny prompty
    a SEO). dry_run=True vrátí plán s odhadem a blokery, úlohu
    nespustí; neexistující průzkum odmítne v obou režimech.
    """
    from gui import tasks

    rid = str(research_id or "").strip()
    research = tasks.get_research(rid) if rid else None
    if research is None:
        raise ValueError(
            f"Průzkum {rid!r} neexistuje nebo je poškozený; id ber "
            "z research_list / research_import.")
    required = tasks.build_required_keys(research)
    image_count = research.get("recommended_image_count") or 5
    plan = _plan(
        "research_build_bundle", _missing_blockers(required),
        research_id=rid, research=_research_summary(research),
        required_keys=required,
        estimate=tasks.generation_estimate(image_count,
                                           with_research=False))
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    name = (f"MCP: bundle z průzkumu: {research['bundle_theme']} "
            f"({image_count} obrazů, "
            f"{research['recommended_price']:.2f} EUR)")
    job_id = _submit_job(name, tasks.generate_bundle, ("", rid))
    return {**plan, "dry_run": False, "job_id": job_id}


# ---------------------------------------------------------------------------
# Generování jako úlohy (bundle / variants / solo / list / topics)
# ---------------------------------------------------------------------------

@mcp_tool("generation_bundle_start")
def generation_bundle_start(theme: str = "", dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Vygeneruje bundle (průzkum + obrazy + mockupy + SEO) jako úlohu.

    Bez tématu průzkum vybere nejlepší niku. Vyžaduje GROQ_API_KEY
    a POLLINATIONS_API_KEY. dry_run=True vrátí plán s odhadem
    a chybějícími klíči, úlohu nespustí.
    """
    from gui import tasks

    clean = _clean_theme(theme)
    plan = _plan(
        "generation_bundle_start", _missing_blockers(GENERATE_KEYS),
        theme=clean, required_keys=GENERATE_KEYS,
        estimate=tasks.generation_estimate(5, with_research=True))
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    name = ("MCP: generování bundlu: " + clean if clean
            else "MCP: generování bundlu (téma z průzkumu trhu)")
    job_id = _submit_job(name, tasks.generate_bundle, (clean,))
    return {**plan, "dry_run": False, "job_id": job_id}


@mcp_tool("generation_variants_start")
def generation_variants_start(prompt: str, count: int = 3,
                              purpose: str = "variant",
                              dry_run: bool = False,
                              idempotency_key: str = "") -> dict:
    """Vygeneruje 2–4 varianty návrhu, nebo pozadí mockupů, jako úlohu.

    purpose="variant" uloží obrázky do vstupní fronty _To_Edit,
    purpose="pozadi" do automation/1_Mockup_Sablony/pozadi_ai
    (seznam mockup_backgrounds_list). Ke každému vznikne doklad
    původu .pollinations.json. Vyžaduje POLLINATIONS_API_KEY;
    dry_run=True vrátí plán bez spuštění.
    """
    from gui import tasks

    text = str(prompt or "").strip()
    if not text:
        raise ValueError("Prompt pro varianty nesmí být prázdný.")
    if len(text) > MAX_PROMPT_CHARS:
        raise ValueError(
            f"Prompt je příliš dlouhý ({len(text)} znaků, max "
            f"{MAX_PROMPT_CHARS}).")
    if isinstance(count, bool) or not isinstance(count, int) \
            or not 2 <= count <= 4:
        raise ValueError("count musí být celé číslo 2–4.")
    if purpose not in VARIANT_PURPOSES:
        raise ValueError(
            "purpose musí být 'variant' (do fronty) nebo 'pozadi' "
            "(pozadí mockupů).")
    plan = _plan(
        "generation_variants_start",
        _missing_blockers(["POLLINATIONS_API_KEY"]),
        prompt=text, count=count, purpose=purpose,
        required_keys=["POLLINATIONS_API_KEY"],
        estimate={"images": count, "minutes": count})
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    label = "pozadí mockupů" if purpose == "pozadi" else "variant návrhu"
    job_id = _submit_job(f"MCP: Pollinations: {count}× {label}",
                         tasks.generate_variants, (text, count, purpose))
    return {**plan, "dry_run": False, "job_id": job_id}


@mcp_tool("generation_solo_start")
def generation_solo_start(files: list[str] | None = None,
                          dry_run: bool = False,
                          idempotency_key: str = "") -> dict:
    """Zpracuje obrázky vstupní fronty na Single produkty (SOLO) jako úlohu.

    Bez files zpracuje celou frontu, jinak jen vybrané existující
    soubory v pořadí fronty. Témata pro SEO se berou z topics.json
    (topics_save / generation_topics_start). Bez GROQ_API_KEY se
    použije obecný titulek a tagy (varování, ne blocker).
    dry_run=True vrátí plán bez spuštění.
    """
    from gui import tasks

    selected = _validate_queue_selection(files)
    blockers = [] if selected else ["vstupní fronta je prázdná"]
    warnings = [f"chybí {key}; SEO texty se nevygenerují, použije se "
                "obecný titulek a tagy"
                for key in tasks.missing_keys(["GROQ_API_KEY"])]
    plan = _plan("generation_solo_start", blockers, warnings,
                 files=selected, file_count=len(selected),
                 estimate={"products": len(selected),
                           "groq_calls": len(selected) if not warnings
                           else 0})
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    name = (f"MCP: zpracování fronty obrázků (SOLO, {len(selected)} "
            "vybráno)" if files else
            "MCP: zpracování fronty obrázků (SOLO)")
    job_id = _submit_job(name, tasks.process_queue,
                         (selected if files else None,))
    return {**plan, "dry_run": False, "job_id": job_id}


@mcp_tool("generation_topics_start")
def generation_topics_start(topics: dict[str, str],
                            dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Uloží témata k souborům fronty a spustí jejich SOLO zpracování.

    Odpovídá GUI formuláři SOLO (témata se uloží před spuštěním):
    témata se sloučí do topics.json a jako úloha se zpracují právě
    soubory s tématy, v pořadí fronty. dry_run=True nic neuloží
    ani nespustí, vrátí jen plán.
    """
    from gui import tasks

    clean = _validate_topics(topics, require_text=True)
    selected = _validate_queue_selection(list(clean))
    warnings = [f"chybí {key}; SEO texty se nevygenerují, použije se "
                "obecný titulek a tagy"
                for key in tasks.missing_keys(["GROQ_API_KEY"])]
    plan = _plan("generation_topics_start", [], warnings,
                 topics=clean, files=selected,
                 file_count=len(selected),
                 estimate={"products": len(selected),
                           "groq_calls": len(selected) if not warnings
                           else 0})
    if dry_run:
        return {**plan, "dry_run": True}
    queue = set(_queue_names())
    merged = {k: v for k, v in tasks.load_topics().items()
              if k in queue}
    merged.update(clean)
    _save_topics(merged)
    job_id = _submit_job(
        f"MCP: zpracování fronty obrázků (SOLO, {len(selected)} "
        "s tématy)", tasks.process_queue, (selected,))
    return {**plan, "dry_run": False, "job_id": job_id,
            "topics_saved": len(merged)}


def _prompts_counts(data: dict) -> dict:
    """Počty definic/promptů v prompts.json pro plán a souhrn."""
    counts = {"bundles": 0, "bundle_prompts": 0, "tasks": 0,
              "prompts": 0}
    if isinstance(data.get("bundles"), list):
        counts["bundles"] = len(data["bundles"])
        counts["bundle_prompts"] = sum(
            len(b.get("prompts") or []) for b in data["bundles"]
            if isinstance(b, dict))
    if isinstance(data.get("tasks"), list):
        counts["tasks"] = len(data["tasks"])
    if isinstance(data.get("prompts"), list):
        counts["prompts"] = len(data["prompts"])
    counts["images"] = (counts["bundle_prompts"] + counts["tasks"]
                        + counts["prompts"])
    return counts


@mcp_tool("generation_list_start")
def generation_list_start(dry_run: bool = False,
                          idempotency_key: str = "") -> dict:
    """Vygeneruje produkty podle data/prompts.json jako úlohu.

    Vyžaduje GROQ_API_KEY a POLLINATIONS_API_KEY a platný
    prompts.json (prompts_get/prompts_save). dry_run=True vrátí
    plán s počty promptů, odhadem a blokery, úlohu nespustí.
    """
    from gui import tasks

    blockers = _missing_blockers(GENERATE_KEYS)
    summary = tasks.prompts_summary()
    counts = {"bundles": 0, "bundle_prompts": 0, "tasks": 0,
              "prompts": 0, "images": 0}
    text = tasks.load_prompts_text()
    if summary is None or text is None:
        blockers.append("soubor data/prompts.json chybí nebo je "
                        "neplatný")
    else:
        counts = _prompts_counts(json.loads(text))
        if not counts["images"]:
            blockers.append("data/prompts.json neobsahuje žádný "
                            "prompt ke generování")
    plan = _plan(
        "generation_list_start", blockers,
        prompts_summary=summary, counts=counts,
        required_keys=GENERATE_KEYS,
        estimate=tasks.generation_estimate(
            max(1, counts["images"]), with_research=False))
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    job_id = _submit_job("MCP: generování ze seznamu (prompts.json)",
                         tasks.generate_from_list)
    return {**plan, "dry_run": False, "job_id": job_id}


# ---------------------------------------------------------------------------
# Vstupní fronta obrázků (list / náhled / ořez / pořadí / archiv / upload)
# ---------------------------------------------------------------------------

@mcp_tool("queue_list")
def queue_list(limit: int = 200) -> dict:
    """Obrázky vstupní fronty _To_Edit v uloženém pořadí (jméno, MB, téma)."""
    if isinstance(limit, bool) or not isinstance(limit, int) \
            or not 1 <= limit <= 500:
        raise ValueError("limit musí být celé číslo 1–500.")
    items = _queue_items()
    return {"count": min(len(items), limit), "total": len(items),
            "items": [{"name": str(i["name"]).replace("\\", "/"),
                       "mb": i["mb"], "topic": i["topic"]}
                      for i in items[:limit]]}


@mcp_tool("queue_thumbnail")
def queue_thumbnail(name: str, max_side: int = 200) -> dict:
    """JPEG miniatura obrázku z fronty jako base64 (max_side 32–512 px)."""
    from gui import tasks

    clean = _validate_queue_name(name)
    if isinstance(max_side, bool) or not isinstance(max_side, int) \
            or not 32 <= max_side <= MAX_THUMBNAIL_SIDE:
        raise ValueError(
            f"max_side musí být celé číslo 32–{MAX_THUMBNAIL_SIDE}.")
    return _image_result(clean, tasks.queue_thumbnail(clean, max_side),
                         max_side=max_side)


@mcp_tool("queue_crops")
def queue_crops(name: str) -> dict:
    """Přehled tiskových velikostí obrázku z fronty (ztráta ořezu, varování)."""
    from gui import tasks

    clean = _validate_queue_name(name)
    info = tasks.queue_crop_info(clean)
    if info is None:
        raise ValueError(
            f"Ořez souboru {clean!r} nelze spočítat (soubor není "
            "čtelný obrázek).")
    return {"name": clean, **info}


@mcp_tool("queue_crop_preview")
def queue_crop_preview(name: str, size: str) -> dict:
    """Miniatura středového ořezu obrázku z fronty pro tiskovou velikost.

    size je token velikosti z queue_crops (např. podle poměru stran);
    neznámý token odmítne se seznamem dostupných.
    """
    from gui import tasks

    clean = _validate_queue_name(name)
    token = str(size or "").strip()
    info = tasks.queue_crop_info(clean)
    if info is None:
        raise ValueError(
            f"Ořez souboru {clean!r} nelze spočítat (soubor není "
            "čtelný obrázek).")
    tokens = [s["token"] for s in info["sizes"]]
    if token not in tokens:
        raise ValueError(
            f"Neznámá tisková velikost {token!r}; dostupné: "
            + ", ".join(tokens) + ".")
    return _image_result(clean, tasks.queue_crop_preview(clean, token),
                         size=token)


@mcp_tool("queue_order_set")
def queue_order_set(names: list[str], dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Uloží pořadí fronty; names musí být permutace existujících souborů.

    Pořadí určuje galerii i zpracování SOLO. dry_run=True vrátí
    současné a nové pořadí bez zápisu.
    """
    from gui import tasks

    if not isinstance(names, list) or not all(
            isinstance(n, str) for n in names):
        raise ValueError("names musí být seznam jmen souborů fronty.")
    new_order = [n.strip().replace("\\", "/") for n in names]
    current = _queue_names()
    if len(new_order) != len(current) \
            or set(new_order) != set(current):
        raise ValueError(
            "names musí být přesně permutace souborů fronty "
            f"({len(current)} souborů podle queue_list), bez "
            "duplicit, chybějících i cizích jmen.")
    plan = _plan("queue_order_set", [], current_order=current,
                 new_order=new_order, changed=new_order != current)
    if dry_run:
        return {**plan, "dry_run": True}
    target = tasks.queue_order_path()
    _validate_allowed_path(str(target), target, "Soubor pořadí fronty")
    tasks.save_queue_order(new_order)
    return {**plan, "dry_run": False, "saved": True}


@mcp_tool("queue_archive")
def queue_archive(dry_run: bool = False,
                  idempotency_key: str = "") -> dict:
    """Archivuje vstupní frontu do 03_Archive/RRRR_MM jako úlohu.

    Přesune obrázky i doprovodné .txt/.json z _To_Edit (jako GUI)
    a odebere jejich témata. dry_run=True vrátí plán (počet
    souborů, velikost, cílovou složku) bez přesunu; prázdnou frontu
    živé spuštění odmítne.
    """
    from gui import core, tasks

    _validate_allowed_path(str(core.TO_EDIT_DIR), core.TO_EDIT_DIR,
                           "Vstupní fronta")
    _validate_allowed_path(str(core.ARCHIVE_DIR), core.ARCHIVE_DIR,
                           "Archiv fronty")
    files: list[str] = []
    total_bytes = 0
    base = Path(core.TO_EDIT_DIR)
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in (
                    ".png", ".jpg", ".jpeg", ".txt", ".json"):
                files.append(path.relative_to(base).as_posix())
                total_bytes += path.stat().st_size
    month = datetime.now().strftime("%Y_%m")
    blockers = [] if files else [("vstupní fronta je prázdná, není "
                                   "co archivovat")]
    plan = _plan("queue_archive", blockers, files=files,
                 file_count=len(files),
                 total_mb=round(total_bytes / 1048576, 2),
                 archive_dir=str(Path(core.ARCHIVE_DIR) / month))
    if dry_run:
        return {**plan, "dry_run": True}
    _require_ready(plan)
    job_id = _submit_job("MCP: archivace vstupní fronty",
                         tasks.archive_queue)
    return {**plan, "dry_run": False, "job_id": job_id}


@mcp_tool("queue_delete")
def queue_delete(name: str, dry_run: bool = True,
                 confirm_token: str = "",
                 idempotency_key: str = "") -> dict:
    """Smaže jeden soubor ze vstupní fronty včetně jeho tématu (risk D).

    Dvoufázově: dry_run=True (výchozí) vrátí plán a confirm_token,
    živé smazání vyžaduje token ze stejného dry-runu a admin scope
    (vynutí dekorátor). Jméno musí být existující soubor fronty.
    """
    from gui import tasks

    clean = _validate_queue_name(name)
    item = next(i for i in _queue_items()
                if str(i["name"]).replace("\\", "/") == clean)
    plan = _plan("queue_delete", [], name=clean, mb=item["mb"],
                 topic=item["topic"])
    if dry_run:
        return {**plan, "dry_run": True}
    if not tasks.delete_queue_file(clean):
        raise RuntimeError(
            f"Soubor {clean!r} se nepodařilo smazat (možná mezitím "
            "zmizel z fronty).")
    return {**plan, "dry_run": False, "deleted": True}


@mcp_tool("queue_upload")
def queue_upload(filename: str, data_base64: str,
                 dry_run: bool = False,
                 idempotency_key: str = "") -> dict:
    """Nahraje obrázek (PNG/JPG, max 15 MB) v base64 do vstupní fronty.

    Obsah se ověří jako skutečný obrázek a formát musí odpovídat
    příponě; při kolizi jména se uloží s číselnou příponou jako
    v GUI. dry_run=True data jen zvaliduje, nic neuloží.
    """
    from gui import core, tasks

    name = str(filename or "").strip()
    if not name or "/" in name or "\\" in name \
            or Path(name).name != name:
        raise ValueError(
            "filename musí být prosté jméno souboru bez cesty.")
    ext = Path(name).suffix.lower()
    if ext not in tasks.UPLOAD_EXTS:
        raise ValueError("Povolené jsou jen obrázky PNG a JPG.")
    raw_text = str(data_base64 or "").strip()
    if not raw_text:
        raise ValueError("data_base64 nesmí být prázdné.")
    # Hrubý limit délky base64 před dekódováním (4/3 velikosti + rezerva).
    if len(raw_text) > (MAX_UPLOAD_BYTES * 4 // 3) + 1024:
        raise ValueError(
            f"Obrázek je příliš velký (max "
            f"{MAX_UPLOAD_BYTES // 1048576} MB).")
    try:
        data = base64.b64decode(raw_text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("data_base64 není platné base64.") from exc
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Obrázek je prázdný, nebo větší než "
            f"{MAX_UPLOAD_BYTES // 1048576} MB.")
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            image_format, (width, height) = img.format, img.size
            img.verify()
    except Exception as exc:
        raise ValueError(
            f"Data nejsou čtelný obrázek: {exc}") from exc
    expected = "PNG" if ext == ".png" else "JPEG"
    if image_format != expected:
        raise ValueError(
            f"Formát obrázku ({image_format}) neodpovídá příponě "
            f"{ext}.")
    if width * height > MAX_UPLOAD_PIXELS:
        raise ValueError(
            f"Obrázek má příliš mnoho pixelů ({width}×{height}).")
    plan = _plan("queue_upload", [], filename=name, format=image_format,
                 width=width, height=height, size_bytes=len(data),
                 name_exists=name in _queue_names())
    if dry_run:
        return {**plan, "dry_run": True}
    _validate_allowed_path(str(core.TO_EDIT_DIR), core.TO_EDIT_DIR,
                           "Vstupní fronta")
    ok, message = tasks.save_upload(name, io.BytesIO(data))
    if not ok:
        raise ValueError(message)
    return {**plan, "dry_run": False, "saved_name": message}


@mcp_tool("mockup_backgrounds_list")
def mockup_backgrounds_list(limit: int = 8) -> dict:
    """Poslední AI pozadí mockupů (jméno, model, seed z dokladu původu)."""
    from gui import tasks

    if isinstance(limit, bool) or not isinstance(limit, int) \
            or not 1 <= limit <= 50:
        raise ValueError("limit musí být celé číslo 1–50.")
    items = tasks.mockup_backgrounds(limit=limit)
    return {"count": len(items), "items": items}


# ---------------------------------------------------------------------------
# Prompty a témata (CRUD)
# ---------------------------------------------------------------------------

@mcp_tool("prompts_get")
def prompts_get() -> dict:
    """Obsah data/prompts.json (text, souhrn, počty) pro generování ze seznamu."""
    from gui import tasks

    text = tasks.load_prompts_text()
    if text is None:
        return {"exists": tasks.PROMPTS_PATH.is_file(), "valid": False,
                "summary": None, "text": "", "counts": None}
    return {"exists": True, "valid": True,
            "summary": tasks.prompts_summary(), "text": text,
            "counts": _prompts_counts(json.loads(text))}


def _validate_prompts_data(data: Any) -> dict:
    """Struktura prompts.json podle run_list_mode; jinak ValueError.

    Přijímá bundles (definice s prompty), tasks (objekty s prompt)
    nebo prompts (texty); prázdné seznamy a cizí typy odmítne,
    aby se neuložil soubor, ze kterého se nic nevygeneruje.
    """
    if not isinstance(data, dict):
        raise ValueError(  # noqa: TRY004 - neplatný vstup klienta
            "JSON musí být objekt, např. {\"bundles\": [...]}.")
    known = [k for k in ("bundles", "tasks", "prompts") if k in data]
    if not known:
        raise ValueError(
            "JSON musí obsahovat klíč bundles, tasks, nebo prompts.")
    for key in known:
        if not isinstance(data[key], list) or not data[key]:
            raise ValueError(f"{key} musí být neprázdný seznam.")
    if len(data.get("bundles") or []) > 20:
        raise ValueError("Příliš mnoho definic bundlů (max 20).")
    for bundle in data.get("bundles") or []:
        if not isinstance(bundle, dict):
            raise ValueError(  # noqa: TRY004 - neplatný vstup klienta
                "Každá definice bundlu musí být objekt.")
        prompts = bundle.get("prompts")
        if not isinstance(prompts, list) or not prompts \
                or len(prompts) > 20 or not all(
                    isinstance(p, str) and p.strip()
                    and len(p) <= MAX_PROMPT_CHARS for p in prompts):
            raise ValueError(
                "Bundle musí mít prompts: 1–20 neprázdných textů "
                f"(max {MAX_PROMPT_CHARS} znaků).")
        for field in ("theme_name", "visual_style", "description"):
            if field in bundle and not isinstance(bundle[field], str):
                raise ValueError(f"{field} bundlu musí být text.")
    for item in data.get("tasks") or []:
        prompt = item.get("prompt") if isinstance(item, dict) else None
        if not isinstance(prompt, str) or not prompt.strip() \
                or len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError(
                "Každý task musí být objekt s neprázdným prompt "
                f"(max {MAX_PROMPT_CHARS} znaků).")
    for prompt in data.get("prompts") or []:
        if not isinstance(prompt, str) or not prompt.strip() \
                or len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError(
                "Každý prompt musí být neprázdný text "
                f"(max {MAX_PROMPT_CHARS} znaků).")
    counts = _prompts_counts(data)
    if counts["images"] > 100:
        raise ValueError(
            f"Celkem příliš mnoho promptů ({counts['images']}, "
            "max 100).")
    return counts


@mcp_tool("prompts_save")
def prompts_save(text: str, dry_run: bool = False,
                 idempotency_key: str = "") -> dict:
    """Zvaliduje a atomicky uloží data/prompts.json (jako editor v GUI).

    Struktura se validuje přísněji než v GUI editoru (bundles/tasks/
    prompts s neprázdnými prompty), aby se neuložil soubor, ze
    kterého generation_list_start nic nevygeneruje. dry_run=True
    jen zvaliduje a vrátí souhrn starého a nového obsahu.
    """
    from gui import tasks

    raw = str(text or "")
    if not raw.strip():
        raise ValueError("Text prompts.json nesmí být prázdný.")
    if len(raw) > MAX_PROMPTS_TEXT_CHARS:
        raise ValueError(
            f"Text je příliš dlouhý ({len(raw)} znaků, max "
            f"{MAX_PROMPTS_TEXT_CHARS}).")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"Neplatný JSON: {exc}") from exc
    counts = _validate_prompts_data(data)
    plan = _plan("prompts_save", [],
                 old_summary=tasks.prompts_summary(), counts=counts)
    if dry_run:
        return {**plan, "dry_run": True}
    errors = tasks.save_prompts_text(raw)
    if errors:
        raise ValueError("; ".join(errors))
    return {**plan, "dry_run": False, "saved": True,
            "summary": tasks.prompts_summary()}


@mcp_tool("topics_list")
def topics_list() -> dict:
    """Témata/klíčová slova k souborům fronty (vč. zastaralých záznamů)."""
    from gui import tasks

    topics = tasks.load_topics()
    queue = set(_queue_names())
    return {"count": len(topics), "topics": topics,
            "stale": sorted(k for k in topics if k not in queue)}


@mcp_tool("topics_save")
def topics_save(topics: dict[str, str], merge: bool = False,
                dry_run: bool = False,
                idempotency_key: str = "") -> dict:
    """Uloží témata k souborům fronty do topics.json (atomicky, jako GUI).

    Klíče musí být existující soubory fronty; prázdné téma záznam
    odebere. merge=False nahradí celou mapu (zastaralé záznamy
    zmizí), merge=True jen aktualizuje zadané soubory. dry_run=True
    vrátí plán změn bez zápisu.
    """
    from gui import tasks

    clean = _validate_topics(topics, require_text=False)
    current = tasks.load_topics()
    if merge:
        new_topics = {k: v for k, v in current.items()
                      if k in set(_queue_names())}
        for name, topic in clean.items():
            if topic:
                new_topics[name] = topic
            else:
                new_topics.pop(name, None)
    else:
        new_topics = {k: v for k, v in clean.items() if v}
    plan = _plan(
        "topics_save", [], merge=merge,
        added=sorted(k for k in new_topics if k not in current),
        changed=sorted(k for k in new_topics
                       if k in current
                       and current[k] != new_topics[k]),
        removed=sorted(k for k in current if k not in new_topics),
        count=len(new_topics))
    if dry_run:
        return {**plan, "dry_run": True}
    _save_topics(new_topics)
    return {**plan, "dry_run": False, "saved": True}


# ---------------------------------------------------------------------------
# Registr bodu 113 pro centrální integraci
# ---------------------------------------------------------------------------

TOOLS_113: dict[str, Any] = {
    "research_prompt": research_prompt,
    "research_start": research_start,
    "research_import": research_import,
    "research_build_bundle": research_build_bundle,
    "generation_bundle_start": generation_bundle_start,
    "generation_variants_start": generation_variants_start,
    "generation_solo_start": generation_solo_start,
    "generation_topics_start": generation_topics_start,
    "generation_list_start": generation_list_start,
    "queue_list": queue_list,
    "queue_thumbnail": queue_thumbnail,
    "queue_crops": queue_crops,
    "queue_crop_preview": queue_crop_preview,
    "queue_order_set": queue_order_set,
    "queue_archive": queue_archive,
    "queue_delete": queue_delete,
    "queue_upload": queue_upload,
    "mockup_backgrounds_list": mockup_backgrounds_list,
    "prompts_get": prompts_get,
    "prompts_save": prompts_save,
    "topics_list": topics_list,
    "topics_save": topics_save,
}

RISK_113: dict[str, str] = {
    # R — čtení
    "research_prompt": "R",
    "queue_list": "R",
    "queue_thumbnail": "R",
    "queue_crops": "R",
    "queue_crop_preview": "R",
    "mockup_backgrounds_list": "R",
    "prompts_get": "R",
    "topics_list": "R",
    # W — lokální zápis
    "research_import": "W",
    "queue_order_set": "W",
    "queue_archive": "W",
    "queue_upload": "W",
    "prompts_save": "W",
    "topics_save": "W",
    # X — AI/kvóta (úlohy sahající na externí API)
    "research_start": "X",
    "research_build_bundle": "X",
    "generation_bundle_start": "X",
    "generation_variants_start": "X",
    "generation_solo_start": "X",
    "generation_topics_start": "X",
    "generation_list_start": "X",
    # D — destruktivní
    "queue_delete": "D",
}

# Dvoufázové potvrzení (confirm_token z dry-runu) — jen mazání;
# generování je X bez živého Etsy zápisu, stačí dry-run plán.
CONFIRM_113 = frozenset({"queue_delete"})

# Nástroje sahající na síť / externí svět (openWorldHint).
OPEN_WORLD_113 = frozenset({
    "research_start",
    "research_build_bundle",
    "generation_bundle_start",
    "generation_variants_start",
    "generation_solo_start",
    "generation_topics_start",
    "generation_list_start",
})

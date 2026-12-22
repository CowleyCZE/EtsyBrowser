"""Úlohy GUI (běží na pozadí přes src/jobs.py) a pomocné funkce vstupní fronty obrázků.

`super_robot` se importuje líně až při první úloze, aby start GUI zůstal rychlý
(importuje Pillow, numpy, groq apod.).
"""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.progress import check_cancel, report  # průběh/rušení úloh (mimo GUI fronta nic nedělají)

from . import core
from manager.atomic_json import atomic_write_json

MAX_UPLOAD_BYTES = 80 * 1024 * 1024
UPLOAD_EXTS = (".png", ".jpg", ".jpeg")
PROMPTS_PATH = core.PROJECT_ROOT / "data" / "prompts.json"
RESEARCH_DIR = core.PROJECT_ROOT / "data" / "research"


# ---------------------------------------------------------------------------
# Úlohy (volá je fronta úloh ve vlákně na pozadí)
# ---------------------------------------------------------------------------
def _robot():
    from automation import super_robot as sr  # těžké importy až tady

    sr.reload_config()  # změny z Nastavení se projeví bez restartu GUI
    return sr


def _market():
    from automation import market_research  # lehký modul (bez Pillow/numpy)

    return market_research


def research_settings():
    """Nastavení průzkumu z config.json (výchozí cena, rozsah cen, kurzy)."""
    config = core.read_config()
    prices = config.get("prices") if isinstance(config.get("prices"), dict) else {}
    try:
        default_price = float(prices.get("bundle", 9.90))
    except (TypeError, ValueError):
        default_price = 9.90
    return _market().settings_from_config(config, default_price=default_price)


def generate_bundle(theme: str = "", research_id: str = ""):
    """Vygeneruje Bundle (automatický průzkum, nebo hotový uložený/importovaný průzkum). Vrací cestu, nebo vyhodí výjimku."""
    sr = _robot()
    research = None
    if research_id:
        try:
            research = _market().load_research(research_id, RESEARCH_DIR, research_settings())
        except _market().ResearchError as exc:
            raise RuntimeError(f"Průzkum nelze načíst: {exc}") from exc
    result = sr.run_generation_mode(theme=(theme or "").strip() or None, interactive=False, research=research)
    if not result:
        raise RuntimeError("Generování bundlu selhalo (chybějící klíče nebo se nevygeneroval žádný obrázek). Podrobnosti jsou v logu úlohy.")
    return result


def run_market_research(theme: str = ""):
    """Samotný průzkum trhu (bez generování obrazů): uloží ho do data/research a ukazuje se na stránce Generovat."""
    sr = _robot()
    client = sr.make_groq_client() if sr.GROQ_API_KEY else None
    research = sr.market_research(client, theme=(theme or "").strip() or None)
    if not research.get("research_id"):
        raise RuntimeError("Průzkum proběhl, ale nepodařilo se ho uložit. Podrobnosti jsou v logu úlohy.")
    return f"Průzkum je uložen (id {research['research_id']}): {_market().summary_line(research)}"


def process_queue(only_files=None):
    """Zpracuje obrázky z _To_Edit na Single produkty (při selhání všech vyhodí výjimku, ne "hotovo").

    only_files (V-11): jen vybrané soubory fronty, v uvedeném pořadí; None = celá fronta.
    """
    selected = None
    if only_files:
        in_queue = {item["name"] for item in queue_files()}
        selected = [f for f in only_files if f in in_queue]
        if not selected:
            raise RuntimeError("Vybrané soubory už nejsou ve frontě.")
    result = _robot().run_solo_mode(interactive=False, only_files=selected) or {}
    if result.get("failed") and not result.get("ok"):
        raise RuntimeError(f"Nepodařilo se zpracovat žádný obrázek ({result['failed']} selhalo). Podrobnosti jsou v logu úlohy.")
    return f"Vytvořeno: {core.pocet_produktu(result.get('ok', 0))}, selhalo {result.get('failed', 0)}."


def generate_variants(prompt: str, count: int = 3, purpose: str = "variant"):
    """Dávkové varianty návrhu (2–4 seedy) nebo pozadí mockupů přes Pollinations.

    Varianty jdou do vstupní fronty _To_Edit (galerie níže na stránce
    Generovat), pozadí do automation/1_Mockup_Sablony/pozadi_ai. Ke každému
    obrázku vznikne doklad původu .pollinations.json. Při nedostatku Pollen
    (402) úloha skončí českou chybou, nic se nedobíjí.
    """
    prompt = (prompt or "").strip()
    if not prompt:
        raise RuntimeError("Zadej prompt pro varianty.")
    count = max(2, min(4, int(count or 3)))
    sr = _robot()
    if purpose == "pozadi":
        results = sr.generate_mockup_backgrounds(prompt, n=count)
        where = "automation/1_Mockup_Sablony/pozadi_ai"
    else:
        results = sr.generate_image_variants(prompt, n=count)
        where = "frontě _To_Edit (galerie na stránce Generovat)"
    if not results:
        raise RuntimeError("Nepodařila se žádná varianta (zkontroluj klíč, zůstatek "
                           "Pollen a připojení). Podrobnosti jsou v logu úlohy.")
    names = ", ".join(os.path.basename(r["path"]) for r in results)
    return f"Vygenerováno {len(results)}/{count} variant v {where}: {names}"


def mockup_backgrounds(limit: int = 8) -> List[Dict[str, Any]]:
    """Poslední AI pozadí mockupů (název + seed/model z dokladu původu)."""
    folder = core.PROJECT_ROOT / "automation" / "1_Mockup_Sablony" / "pozadi_ai"
    if not folder.is_dir():
        return []
    items = []
    for path in sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        meta = {}
        sidecar = path.with_suffix(".pollinations.json")
        if sidecar.is_file():
            try:
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        items.append({"name": path.name, "model": meta.get("model", ""),
                      "seed": meta.get("seed", "")})
    return items


def generate_from_list():
    """Vygeneruje produkty podle data/prompts.json (při úplném neúspěchu vyhodí výjimku, ne "hotovo")."""
    result = _robot().run_list_mode() or {}
    if result.get("failed") and not result.get("ok"):
        raise RuntimeError(f"Generování ze seznamu selhalo ({result['failed']} chyb). Podrobnosti jsou v logu úlohy.")
    return f"Hotovo: {result.get('ok', 0)}, selhalo: {result.get('failed', 0)}."


def prepare_archive_zip(product_dir: str):
    """Zabalí tiskové soubory produktu do jednoho ZIPu k nahrání na Drive/Dropbox (doručení bundlu přes odkaz)."""
    path = _robot().prepare_download_archive(product_dir)
    if not path:
        raise RuntimeError("ZIP se nepodařilo vytvořit. Podrobnosti jsou v logu úlohy.")
    return f"ZIP je připraven: {path}"


def publish_draft(product_dir: str):
    """Nahraje produkt na Etsy jako draft (bez zveřejnění)."""
    if not _robot().publish_to_etsy(product_dir):
        raise RuntimeError("Nahrání draftu selhalo – podrobnosti jsou v logu úlohy "
                           "(možná duplicita, chybějící odkaz bundlu nebo chyba Etsy API).")
    return "Draft byl nahrán na Etsy."


def activate_listing(product_dir: str):
    """Zveřejní dříve nahraný draft."""
    return _robot().activate_etsy_listing(product_dir)


def sync_listings():
    """V-4: stáhne listingy z Etsy a aktualizuje lokální produkty (stav, titulek, cena)."""
    from . import sync

    core.reload_env()
    from automation.etsy_api import EtsyAuthError, EtsyClient

    try:
        client = EtsyClient.from_env()
    except EtsyAuthError as exc:
        raise RuntimeError(f"Etsy klient nelze vytvořit: {exc}") from exc
    return sync.run_sync(client)


# Bod 106: konzervativní limit hromadné akce (ZIP i draft) — větší
# dávku majitel rozdělí; limit chrání před omylem vybraným celým
# skladem a před dlouhou úlohou blokující frontu.
BULK_MAX_ITEMS = 20
BULK_ACTIONS = ("zip", "draft")


def bulk_action(items: List[str], action: str):
    """V-3: hromadná akce nad vybranými produkty ("kind|folder") jako jedna úloha.

    Chyba jednoho produktu nezastaví dávku; souhrn vrací zprávu, při úplném selhání
    vyhodí výjimku (úloha skončí jako failed). Neplatná akce a dávka
    nad limit (bod 106) se odmítnou rovnou; duplicitní výběr téhož
    produktu se zpracuje jen jednou.
    """
    from . import products

    fn = {"zip": prepare_archive_zip, "draft": publish_draft}.get(action)
    if fn is None:
        raise RuntimeError(f"Neznámá hromadná akce: {action}")
    items = list(dict.fromkeys(items))
    if len(items) > BULK_MAX_ITEMS:
        raise RuntimeError(
            f"Hromadná akce je omezená na {BULK_MAX_ITEMS} produktů "
            f"(vybráno {len(items)}); dávku rozděl.")
    total = len(items)
    ok, failed = 0, 0
    errors: List[str] = []
    for i, item in enumerate(items):
        check_cancel()
        report(100.0 * i / max(total, 1), f"Produkt {i + 1}/{total}: {item}")
        kind, _, folder = item.partition("|")
        try:
            fn(str(products.product_dir(kind, folder)))
            ok += 1
        except Exception as exc:  # noqa: BLE001 - selhání jednoho produktu nesmí zastavit dávku
            failed += 1
            errors.append(f"{folder or kind}: {exc}")
    if failed and not ok:
        raise RuntimeError(f"Selhalo vše ({core.pocet_produktu(failed)}). " + "; ".join(errors))
    summary = f"Hotovo {ok}, selhalo {failed}."
    if errors:
        summary += " Chyby: " + "; ".join(errors)
    return summary


def run_uploader(headless: bool = False):
    """Hromadný Selenium upload z products.csv. Vrací shrnutí; při úplném neúspěchu vyhodí výjimku."""
    os.chdir(core.PROJECT_ROOT)  # uploader a logger pracují s relativními cestami (logs/, ./images/...)
    core.reload_env()
    from src.uploader import EtsyUploader  # těžký import (selenium) až tady

    uploader = EtsyUploader(config_path=str(core.CONFIG_PATH),
                            selectors_file=str(core.PROJECT_ROOT / "src" / "selectors.json"))
    uploader.config["headless"] = bool(headless)
    try:
        results = uploader.run_bulk_upload(str(core.PROJECT_ROOT / "products.csv"))
    finally:  # i při zrušení nebo chybě zavřít okno prohlížeče
        driver = getattr(uploader, "driver", None)
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # noqa: BLE001 - už může být zavřený
                pass
    total, ok, failed = results.get("total", 0), results.get("success", 0), results.get("failed", 0)
    summary = f"Nahráno {ok} z {total}, selhalo {failed}."
    if total == 0 or ok == 0:
        raise RuntimeError(summary + " Podrobnosti jsou v logu úlohy a ve složce logs/.")
    return summary


def run_selector_recorder(url: str, headless: bool = False):
    """Spustí Selector Recorder (automatická detekce) a uloží nalezené selektory do src/selectors.json."""
    os.chdir(core.PROJECT_ROOT)
    from src.selector_recorder import SelectorRecorder  # těžký import (selenium) až tady

    recorder = SelectorRecorder(url=url, headless=headless)
    try:
        recorder.start()
        results = recorder.run_auto_mode()
        recorder.save_selectors(str(core.PROJECT_ROOT / "src" / "selectors.json"))
    finally:  # i při zrušení nebo chybě zavřít okno prohlížeče
        driver = getattr(recorder, "driver", None)
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # noqa: BLE001 - už může být zavřený
                pass
    found, total = len(results.get("found", [])), len(results.get("found", [])) + len(results.get("not_found", []))
    summary = f"Recorder: nalezeno {found} z {total} elementů, uloženo do src/selectors.json."
    if found == 0:
        raise RuntimeError(summary + " Zkontroluj, že jsi na stránce obchodu a je si přihlášený.")
    return summary


def run_migration(source: str):
    """Zmigruje staré produkty ze zdrojové složky do skladu (automation/02_Warehouse)."""
    from automation import migrate_products

    result = migrate_products.run_migration(source, dry_run=False)
    migrated = result["singles"] + result["bundles"]
    summary = (f"Zmigrováno {result['singles']} singles a {result['bundles']} bundlů, "
               f"přeskočeno {result['skipped']}, selhalo {result['failed']}.")
    if result["failed"] and not migrated:
        raise RuntimeError(summary)
    return summary


def archive_queue():
    """Přesune soubory z _To_Edit do 03_Archive/RRRR_MM."""
    _robot().archive_old_files()


# ---------------------------------------------------------------------------
# Pomocné funkce pro stránku Generovat
# ---------------------------------------------------------------------------
def missing_keys(keys: List[str]) -> List[str]:
    """Vrátí, které z klíčů nejsou nastavené (ani v .env, ani v prostředí)."""
    env = core.read_env(core.ENV_PATH)
    return [k for k in keys if not (env.get(k) or os.getenv(k))]


# V-6: orientační konstanty odhadu rozsahu a času generování bundlu
ESTIMATE_PRINTS_PER_IMAGE = 5
ESTIMATE_MOCKUPS = 8
ESTIMATE_SECONDS_PER_IMAGE = 60
ESTIMATE_SECONDS_PER_MOCKUP = 15
ESTIMATE_SECONDS_PER_GROQ = 15


def generation_estimate(image_count: int = 5, with_research: bool = True,
                        width: int = 1280, height: int = 1920) -> Dict[str, Any]:
    """Odhad rozsahu/času a Cloudflare neuronů (žádné síťové volání).

    Původní pole bundlu zůstávají; ``cloudflare`` navíc nese odhad
    pro povolený model bodu 124 při zadaném rozměru kandidátů.
    Denní ledger a zbývající strop vrací MCP nástroj
    manager_generation_quota_estimate.
    """
    try:
        image_count = max(1, min(100, int(image_count or 5)))
    except (TypeError, ValueError):
        image_count = 5
    try:
        width = int(width or 1280)
        height = int(height or 1920)
    except (TypeError, ValueError):
        width, height = 1280, 1920
    groq_calls = 1 + (1 if with_research else 0)
    seconds = (image_count * ESTIMATE_SECONDS_PER_IMAGE
               + ESTIMATE_MOCKUPS * ESTIMATE_SECONDS_PER_MOCKUP
               + groq_calls * ESTIMATE_SECONDS_PER_GROQ)
    from manager import cloudflare_quota

    try:
        cloudflare = cloudflare_quota.estimate_generation(
            image_count, width, height)
    except ValueError as exc:
        cloudflare = {"error": str(exc), "count": image_count,
                      "width": width, "height": height}
    return {
        "images": image_count,
        "prints": image_count * ESTIMATE_PRINTS_PER_IMAGE,
        "mockups": ESTIMATE_MOCKUPS,
        "groq_calls": groq_calls,
        "minutes": max(1, round(seconds / 60)),
        "cloudflare": cloudflare,
    }


def etsy_data_available() -> bool:
    """Je k dispozici ETSY_API_KEY pro měření skutečných dat (kořenový .env, prostředí i oauth/.env jako EtsyMarketClient)?"""
    return bool(core.read_env(core.ENV_PATH).get("ETSY_API_KEY") or os.getenv("ETSY_API_KEY")
                or core.read_env(core.OAUTH_ENV_PATH).get("ETSY_API_KEY"))


def list_researches(limit: int = 8) -> List[Dict[str, Any]]:
    """Poslední uložené průzkumy trhu (pro stránku Generovat)."""
    return _market().list_researches(RESEARCH_DIR, limit)


def get_research(research_id: str) -> Optional[Dict[str, Any]]:
    """Uložený průzkum, nebo None (neexistuje / neplatné id)."""
    try:
        return _market().load_research(research_id, RESEARCH_DIR, research_settings())
    except _market().ResearchError:
        return None


def import_research(text: str) -> str:
    """Zvaliduje JSON vložený z AI a uloží ho jako průzkum. Vrací id; při chybě vyhodí ResearchError s česky psaným důvodem."""
    market = _market()
    research = market.parse_research_text(text, research_settings())
    return market.save_research(research, RESEARCH_DIR)


def ai_prompt(theme: str = "") -> str:
    """Prompt pro libovolnou AI, jejíž JSON výstup se importuje do aplikace."""
    return _market().build_ai_prompt(theme)


def build_required_keys(research: Dict[str, Any]) -> List[str]:
    """Které klíče jsou potřeba k vytvoření bundlu z průzkumu (Groq jen když průzkum nemá všechny prompty a SEO)."""
    seo = research.get("seo") or {}
    complete = (len(research.get("prompts") or []) >= research["recommended_image_count"]
                and seo.get("title") and seo.get("description") and len(seo.get("tags") or []) >= 10)
    return ["POLLINATIONS_API_KEY"] if complete else ["GROQ_API_KEY", "POLLINATIONS_API_KEY"]


def topics_path() -> Path:
    """Soubor s tématy k obrázkům ve frontě (stejný jako `TOPICS_PATH` v super_robot)."""
    return core.TO_EDIT_DIR.parent / "topics.json"


def load_topics() -> Dict[str, str]:
    try:
        data = json.loads(topics_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save_topics_from_form(form) -> int:
    """Uloží témata/klíčová slova z formuláře fronty (pole file_N / topic_N). Vrací počet uložených témat.

    Přijímají se jen soubory, které skutečně jsou ve frontě (ochrana proti podvrženým cestám).
    """
    in_queue = {item["name"].replace("\\", "/") for item in queue_files()}
    topics = {k: v for k, v in load_topics().items() if k in in_queue}
    try:
        count = min(int(str(form.get("n", "0")) or 0), 500)
    except ValueError:
        count = 0
    for i in range(count):
        name = str(form.get(f"file_{i}", "")).replace("\\", "/")
        if name not in in_queue:
            continue
        topic = " ".join(str(form.get(f"topic_{i}", "")).split())[:300]
        if topic:
            topics[name] = topic
        else:
            topics.pop(name, None)
    target = topics_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, topics, indent=2)
    return len(topics)


def queue_files() -> List[Dict[str, Any]]:
    """Obrázky čekající ve vstupní frontě (včetně podsložek Batch_*) a jejich téma pro SEO.

    Pořadí respektuje uložené řazení (V-11, queue_order.json); nové soubory se zařadí na konec.
    """
    base = core.TO_EDIT_DIR
    topics = load_topics()
    items: List[Dict[str, Any]] = []
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in core.IMAGE_EXTS:
                rel = path.relative_to(base)
                items.append({"name": str(rel), "mb": round(path.stat().st_size / 1048576, 2),
                              "topic": topics.get(rel.as_posix(), "")})
    rank = {name: i for i, name in enumerate(load_queue_order())}
    items.sort(key=lambda it: (rank.get(it["name"], len(rank)), it["name"]))
    return items


def queue_order_path() -> Path:
    """Uložené pořadí fronty (V-11); leží vedle topics.json."""
    return core.TO_EDIT_DIR.parent / "queue_order.json"


def load_queue_order() -> List[str]:
    try:
        data = json.loads(queue_order_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x).replace("\\", "/") for x in data]


def save_queue_order(names: List[str]) -> None:
    target = queue_order_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, list(names), indent=2)


def move_queue_file(name: str, direction: str) -> bool:
    """V-11: posune soubor ve frontě o pozici výš/níž. Vrací True, pokud se posunul."""
    names = [item["name"] for item in queue_files()]
    if name not in names:
        return False
    i = names.index(name)
    j = i - 1 if direction == "up" else i + 1
    if not (0 <= j < len(names)):
        return False
    names[i], names[j] = names[j], names[i]
    save_queue_order(names)
    return True


def queue_thumbnail(name: str, max_side: int = 200) -> Optional[bytes]:
    """JPEG miniatura obrázku z fronty _To_Edit (None, pokud soubor neexistuje nebo není obrázek)."""
    base = core.TO_EDIT_DIR
    try:
        path = (base / name).resolve()
        path.relative_to(base.resolve())
    except (OSError, ValueError):
        return None
    if not path.is_file() or path.suffix.lower() not in core.IMAGE_EXTS:
        return None
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            return buf.getvalue()
    except Exception:  # noqa: BLE001 - poškozený obrázek = žádná miniatura
        return None


def _queue_image_path(name: str) -> Optional[Path]:
    """Bezpečně vyřeší obrázek z fronty _To_Edit (ochrana traversal); None pokud není obrázek."""
    base = core.TO_EDIT_DIR
    try:
        path = (base / name).resolve()
        path.relative_to(base.resolve())
    except (OSError, ValueError):
        return None
    if not path.is_file() or path.suffix.lower() not in core.IMAGE_EXTS:
        return None
    return path



def queue_crop_info(name: str) -> Optional[Dict[str, Any]]:
    """S-7: přehled tiskových velikostí obrázku z fronty (ztráta ořezu, varování) pro GUI nástěnku."""
    path = _queue_image_path(name)
    if path is None:
        return None
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as img:
            size = ImageOps.exif_transpose(img).size
    except Exception:  # noqa: BLE001 - poškozený obrázek = žádný přehled
        return None
    from src import print_sizes as ps

    sizes = []
    for size_def in ps.base_print_sizes_for(size):
        loss = ps.crop_loss_fraction(size, size_def["w"], size_def["h"])
        sizes.append({"token": ps.size_token(size_def), "loss_pct": round(loss * 100),
                      "warn": loss > ps.CROP_WARNING_FRACTION})
    return {"warnings": ps.crop_warnings_for(size), "sizes": sizes}


def queue_crop_preview(name: str, token: str) -> Optional[bytes]:
    """S-7: miniatura (JPEG ~320 px) středového ořezu obrázku z fronty pro danou tiskovou velikost."""
    path = _queue_image_path(name)
    if path is None:
        return None
    from PIL import Image, ImageOps

    from src import print_sizes as ps

    try:
        with Image.open(path) as src:
            img = ImageOps.exif_transpose(src)
            target = next((s for s in ps.base_print_sizes_for(img.size) if ps.size_token(s) == token), None)
            if target is None:
                return None
            src_w, src_h = img.size
            scale = max(target["w"] / src_w, target["h"] / src_h)
            new_w, new_h = round(src_w * scale), round(src_h * scale)
            left = (new_w - target["w"]) / 2
            top = (new_h - target["h"]) / 2
            box = (left / scale, top / scale, (left + target["w"]) / scale, (top + target["h"]) / scale)
            preview = img.crop(tuple(int(round(v)) for v in box))
            preview.thumbnail((320, 320))
            buf = io.BytesIO()
            preview.convert("RGB").save(buf, "JPEG", quality=85)
            return buf.getvalue()
    except Exception:  # noqa: BLE001 - poškozený obrázek = žádný náhled
        return None


def delete_queue_file(name: str) -> bool:
    """Smaže soubor z fronty _To_Edit včetně jeho tématu a prázdné rodičovské složky Batch_* (S-9)."""
    base = core.TO_EDIT_DIR
    try:
        path = (base / name).resolve()
        path.relative_to(base.resolve())
    except (OSError, ValueError):
        return False
    if not path.is_file() or path.suffix.lower() not in core.IMAGE_EXTS:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    rel = name.replace("\\", "/")
    topics = load_topics()
    if rel in topics:
        topics.pop(rel, None)
        target = topics_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, topics, indent=2)
    parent = path.parent
    try:
        if parent != base.resolve() and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass
    return True


def prompts_summary() -> Optional[str]:
    """Stručný popis obsahu data/prompts.json (nebo None, pokud chybí/je neplatný)."""
    try:
        data = json.loads(PROMPTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if "bundles" in data:
        return f"{len(data['bundles'])} definic bundlů"
    if "tasks" in data:
        return f"{len(data['tasks'])} promptů pro jednotlivé obrázky (uloží se do fronty _To_Edit)"
    if "prompts" in data:
        return f"{len(data['prompts'])} promptů pro jednotlivé obrázky (uloží se do fronty _To_Edit)"
    return None


def save_upload(filename: str, fileobj) -> Tuple[bool, str]:
    """Uloží nahraný obrázek do fronty _To_Edit. Vrací (ok, zpráva)."""
    name = Path(filename or "").name
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if ext not in UPLOAD_EXTS:
        return False, f"{name or '(bez názvu)'}: povolené jsou jen PNG a JPG."

    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "image"
    core.TO_EDIT_DIR.mkdir(parents=True, exist_ok=True)
    target = core.TO_EDIT_DIR / f"{safe_stem}{ext}"
    counter = 1
    while target.exists():
        target = core.TO_EDIT_DIR / f"{safe_stem}_{counter}{ext}"
        counter += 1

    written = 0
    try:
        with open(target, "wb") as out:
            while True:
                chunk = fileobj.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise ValueError(f"větší než {MAX_UPLOAD_BYTES // 1048576} MB")
                out.write(chunk)
        from PIL import Image  # ověření, že jde opravdu o obrázek

        with Image.open(target) as img:
            img.verify()
    except Exception as exc:  # noqa: BLE001 - uživateli ukážeme důvod
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"{name}: {exc}"
    return True, target.name


def load_prompts_text() -> Optional[str]:
    """Vrátí obsah data/prompts.json jako naformátovaný JSON (nebo None, pokud chybí/je neplatný)."""
    try:
        data = json.loads(PROMPTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return json.dumps(data, indent=2, ensure_ascii=False)


def save_prompts_text(text: str) -> List[str]:
    """Zvaliduje a uloží editor promptů. Vrací seznam chyb (prázdný = uloženo)."""
    try:
        data = json.loads(text)
    except ValueError as e:
        return [f"Neplatný JSON: {e}"]
    if not isinstance(data, dict):
        return ["JSON musí být objekt, např. {\"bundles\": [...]}."]
    PROMPTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(PROMPTS_PATH, data, indent=2)
    return []

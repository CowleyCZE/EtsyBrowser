import logging
import os
import time
import random
import requests
import urllib.parse
import json
import re
import subprocess
import sys
from groq import Groq
from PIL import Image, ImageDraw, ImageOps, ImageFilter, ImageEnhance
from datetime import datetime
import io
import numpy as np
from dotenv import load_dotenv

import zipfile
import contextlib
import tempfile

# Načtení environment proměnných (očekává POLLINATIONS_API_KEY, GROQ_API_KEY, ...)
load_dotenv()

# Import modulu Etsy a enumu (robustně nezávisle na pracovním adresáři)
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_THIS_DIR, os.path.dirname(_THIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from etsy_api import EtsyClient
except ImportError:
    try:
        from automation.etsy_api import EtsyClient
    except ImportError:
        EtsyClient = None

try:
    import market_research as mr
except ImportError:
    from automation import market_research as mr

from src.etsy_enums import WhoMade, WhenMade, ListingType, ListingState, AI_DISCLOSURE_TEXT
from src.progress import Cancelled, check_cancel, report  # průběh/rušení úloh (mimo GUI fronta nic nedělají)
from src.logger import emit  # print -> logging (úrovně, jediný rotační log, výstup zachytí i GUI úlohy)
from src.path_safety import resolve_inside_root, sanitize_filename_component

# --- 1. KONFIGURACE ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
GEMINI_GEN_API_KEY = os.getenv("GEMINI_GEN_API_KEY")

# Etsy konfigurace (tokeny řeší EtsyClient.from_env() z oauth/etsy_tokens.json)
ETSY_API_KEY = os.getenv("ETSY_API_KEY")
ETSY_SHOP_ID = os.getenv("ETSY_SHOP_ID")

# Cesty musí být definované PŘED načtením configu (jinak NameError při importu)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)        # .../EtsyBrowser/
DATA_DIR = os.path.join(PROJECT_ROOT, "data")

# --- CENY: jednotný zdroj pravdy (config.json -> sekce "prices") ---
def _load_project_config() -> dict:
    """Načte kořenový config.json (nebo data/config.json) jako jednotný zdroj nastavení."""
    for path in [os.path.join(PROJECT_ROOT, "config.json"), os.path.join(DATA_DIR, "config.json")]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return {}

# Config se kvuli vedlejsim efektum necte pri importu, az pri prvnim pouziti (_ensure_project_config)
_PROJECT_CONFIG = None
DEFAULT_PRICE_SINGLE = 5.90
DEFAULT_PRICE_BUNDLE = 9.90
MAX_ZIP_BYTES = 19.5 * 1024 * 1024  # rezerva pod limitem Etsy 20 MB na soubor

# --- GROQ: model, timeout a retry z config.json (sekce "groq") ---
_GROQ_CONFIG = {}
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_TIMEOUT = 60.0
GROQ_MAX_RETRIES = 3

# --- OPENROUTER: záloha textových úloh při výpadku/limitu Groqu (sekce "openrouter") ---
# Jen připnutý bezplatný model s příponou :free (ověřeno 21. 12. 2026:
# google/gemma-4-31b-it:free, kontext 262 144 tokenů, váhy Apache 2.0;
# alternativa z-ai/glm-5.3:free má vlastní GLM-5.3 licenci). Náhodný router
# openrouter/free se záměrně nepoužívá: práva k výstupu i datová politika
# se řídí podmínkami konkrétního modelu. Limity free modelů: 20 požadavků/min
# a 50/den bez nákupu kreditů (rozpočet 0 €, kredity se nekupují).
_OPENROUTER_CONFIG = {}
OPENROUTER_ENABLED = True
OPENROUTER_MODEL = "google/gemma-4-31b-it:free"
OPENROUTER_TIMEOUT = 60.0
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"


def _apply_paths(paths: dict) -> None:
    """Přebinduje cesty ke složkám podle config.json (sekce paths, GUI-3).

    Hodnota může být absolutní cesta nebo relativní k PROJECT_ROOT.
    Sklad (warehouse) = kořen 02_Warehouse, Singles/Bundles se odvozují.
    Vstupní fronta (input_queue) = kořen 00_Input_Queue, _To_Edit se odvozuje.
    """
    global INPUT_QUEUE_DIR, TO_EDIT_DIR, WAREHOUSE_DIR, SINGLES_DIR, BUNDLES_DIR, ARCHIVE_ROOT_DIR, OUTPUT_DIR, SOLO_INPUT_DIR

    if not any(str(v or "").strip() for v in paths.values()):
        return  # prazdna sekce paths = ponechat dosavadni cesty (neprepisovat napr. presmerovane v testech)

    def _resolve(key: str, default: str) -> str:
        raw = str(paths.get(key, "") or "").strip()
        if not raw:
            return default
        if os.path.isabs(raw):
            return os.path.normpath(raw)
        return os.path.normpath(os.path.join(PROJECT_ROOT, raw))

    INPUT_QUEUE_DIR = _resolve("input_queue", _DEFAULT_INPUT_QUEUE_DIR)
    TO_EDIT_DIR = os.path.join(INPUT_QUEUE_DIR, "_To_Edit")
    WAREHOUSE_DIR = _resolve("warehouse", _DEFAULT_WAREHOUSE_DIR)
    SINGLES_DIR = os.path.join(WAREHOUSE_DIR, "Singles")
    BUNDLES_DIR = os.path.join(WAREHOUSE_DIR, "Bundles")
    ARCHIVE_ROOT_DIR = _resolve("archive", _DEFAULT_ARCHIVE_ROOT_DIR)
    OUTPUT_DIR = SINGLES_DIR
    SOLO_INPUT_DIR = TO_EDIT_DIR


def _apply_project_config() -> None:
    """Nacte config.json a z nej ceny a Groq nastaveni (volano lazne nebo z reload_config)."""
    global _PROJECT_CONFIG, DEFAULT_PRICE_SINGLE, DEFAULT_PRICE_BUNDLE
    global _GROQ_CONFIG, GROQ_MODEL, GROQ_TIMEOUT, GROQ_MAX_RETRIES
    global _OPENROUTER_CONFIG, OPENROUTER_ENABLED, OPENROUTER_MODEL, OPENROUTER_TIMEOUT
    _PROJECT_CONFIG = _load_project_config()
    prices = _PROJECT_CONFIG.get("prices", {})
    DEFAULT_PRICE_SINGLE = float(prices.get("single", 5.90))
    DEFAULT_PRICE_BUNDLE = float(prices.get("bundle", 9.90))
    _GROQ_CONFIG = _PROJECT_CONFIG.get("groq", {})
    GROQ_MODEL = _GROQ_CONFIG.get("model", "openai/gpt-oss-120b")
    GROQ_TIMEOUT = float(_GROQ_CONFIG.get("timeout", 60))
    GROQ_MAX_RETRIES = int(_GROQ_CONFIG.get("max_retries", 3))
    _OPENROUTER_CONFIG = _PROJECT_CONFIG.get("openrouter", {})
    if not isinstance(_OPENROUTER_CONFIG, dict):
        _OPENROUTER_CONFIG = {}
    OPENROUTER_ENABLED = bool(_OPENROUTER_CONFIG.get("enabled", True))
    OPENROUTER_MODEL = str(_OPENROUTER_CONFIG.get("model") or "google/gemma-4-31b-it:free").strip()
    try:
        OPENROUTER_TIMEOUT = float(_OPENROUTER_CONFIG.get("timeout", 60))
    except (TypeError, ValueError):
        OPENROUTER_TIMEOUT = 60.0
    _apply_paths(_PROJECT_CONFIG.get("paths", {}) if isinstance(_PROJECT_CONFIG.get("paths", {}), dict) else {})


def _ensure_project_config() -> dict:
    """Vrati projektovy config; pri prvnim pouziti ho nacte z disku."""
    if _PROJECT_CONFIG is None:
        _apply_project_config()
    return _PROJECT_CONFIG


def make_groq_client():
    """Vytvoří Groq klienta s timeoutem a automatickým retry (backoff řeší SDK)."""
    _ensure_project_config()
    if not GROQ_API_KEY:
        raise RuntimeError("Chybí GROQ_API_KEY v .env souboru.")
    return Groq(api_key=GROQ_API_KEY, timeout=GROQ_TIMEOUT, max_retries=GROQ_MAX_RETRIES)


# Groq vyřadil llama-3.3-70b-versatile (16. 8. 2026); náhradní modely se zkouší, když ten z configu neexistuje
GROQ_FALLBACK_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.6-27b", "openai/gpt-oss-20b")


def _is_model_missing(exc) -> bool:
    text = str(exc).lower()
    return getattr(exc, "status_code", None) == 404 or "model_not_found" in text or "decommissioned" in text


def _groq_complete_direct(client, prompt: str) -> str:
    """Jedno chat volání Groq; když model z configu neexistuje, zkusí náhradní a zapamatuje si fungující."""
    global GROQ_MODEL
    if client is None:
        raise RuntimeError("Chybí GROQ_API_KEY v .env souboru.")
    candidates = [GROQ_MODEL] + [m for m in GROQ_FALLBACK_MODELS if m != GROQ_MODEL]
    last_error = None
    for model in candidates:
        try:
            completion = client.chat.completions.create(
                messages=[{"role": "user", "content": prompt}],
                model=model,
            )
        except Exception as e:  # noqa: BLE001
            if _is_model_missing(e):
                emit("super_robot", logging.WARNING, f"   ⚠️ Groq model '{model}' není dostupný, zkouším další. Nastav fungující v config.json → groq.model.")
                last_error = e
                continue
            raise
        if model != GROQ_MODEL:
            emit("super_robot", logging.INFO, f"   ℹ️ Použitý náhradní Groq model: {model}")
            GROQ_MODEL = model
        return completion.choices[0].message.content or ""
    raise last_error


def openrouter_available() -> bool:
    """True, když je záloha zapnutá a klíč je nastavený (bez ohledu na platnost modelu)."""
    return bool(OPENROUTER_ENABLED and str(OPENROUTER_API_KEY or "").strip())


def openrouter_complete(prompt: str) -> str:
    """Jeden záložní dotaz na připnutý bezplatný model OpenRouteru.

    Bezplatnost se vynucuje v kódu: povolený je jen model končící :free,
    žádné pole models s placeným fallbackem se neposílá. Požadavek jde jen
    na poskytovatele, kteří data nesbírají (provider.data_collection=deny).
    Do logu patří použitý poskytovatel a model (licenční evidence),
    nikdy prompt ani klíč.
    """
    _ensure_project_config()
    if not OPENROUTER_ENABLED:
        raise RuntimeError("OpenRouter záloha je v config.json (openrouter.enabled) vypnutá.")
    api_key = str(OPENROUTER_API_KEY or "").strip()
    if not api_key:
        raise RuntimeError("Chybí OPENROUTER_API_KEY v .env souboru.")
    model = str(OPENROUTER_MODEL or "").strip()
    if not model.endswith(":free"):
        emit("super_robot", logging.WARNING,
             f"   ⚠️ OpenRouter model '{model}' nekončí :free – záloha odmítnuta (rozpočet 0 €, žádné placené volání).")
        raise RuntimeError(f"OpenRouter model '{model}' není bezplatný (:free); záloha se nevolá.")
    response = requests.post(
        OPENROUTER_CHAT_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "provider": {"data_collection": "deny"},
        },
        timeout=OPENROUTER_TIMEOUT,
    )
    if response.status_code != 200:
        detail = ""
        try:
            detail = str((response.json().get("error") or {}).get("message") or "")[:200]
        except (ValueError, AttributeError):
            detail = ""
        raise RuntimeError(f"OpenRouter vrátil HTTP {response.status_code}" + (f": {detail}" if detail else "") + ".")
    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError("OpenRouter odpověď neobsahuje text (choices[0].message.content).") from e
    used_model = str(data.get("model") or model)
    provider = str(data.get("provider") or "").strip()
    emit("super_robot", logging.INFO,
         f"   ℹ️ Záloha OpenRouter: model {used_model}" + (f", poskytovatel {provider}" if provider else "") + ".")
    return content


def groq_complete(client, prompt: str) -> str:
    """Textová úloha: nejdřív Groq (včetně náhradních modelů), při selhání jeden pokus přes OpenRouter.

    Záloha se volá jen při chybě Groqu (limit 429, výpadek, timeout,
    chybějící klíč/klient) a jen když je nastavený OPENROUTER_API_KEY;
    jinak se vrátí původní chyba Groqu beze změny chování. Neúspěšné
    pokusy se u OpenRouteru počítají do denního limitu, proto přesně
    jeden pokus bez opakování.
    """
    try:
        return _groq_complete_direct(client, prompt)
    except Cancelled:
        raise
    except Exception as groq_error:  # noqa: BLE001
        if not openrouter_available():
            raise
        emit("super_robot", logging.WARNING,
             f"   ⚠️ Groq selhal ({groq_error}); zkouším zálohu OpenRouter ({OPENROUTER_MODEL}).")
        try:
            return openrouter_complete(prompt)
        except Cancelled:
            raise
        except Exception as openrouter_error:  # noqa: BLE001
            raise RuntimeError(
                f"Textová úloha selhala u obou poskytovatelů. Groq: {groq_error} | OpenRouter: {openrouter_error}"
            ) from groq_error

# === STRUKTURA ADRESÁŘŮ ===
# Data a konfigurace
CONFIGS_DIR = DATA_DIR  # Přesměrováno na data
TEMPLATES_JSON_PATH = os.path.join(DATA_DIR, "mockup_templates.json")
PROMPTS_JSON_PATH = os.path.join(DATA_DIR, "prompts.json")
SKU_REGISTRY_PATH = os.path.join(DATA_DIR, "sku_registry.json")  # perzistentní SKU čítač
RESEARCH_DIR = os.path.join(DATA_DIR, "research")  # uložené průzkumy trhu (data/research/<id>.json)

# 00_Input_Queue - Vstupní fronta
INPUT_QUEUE_DIR = os.path.join(PROJECT_ROOT, "automation", "00_Input_Queue") # Cesta uvnitř automation pro bot-specific data
# (pracovní složky se vytvářejí v ensure_dirs(), ne při importu modulu)
TO_EDIT_DIR = os.path.join(INPUT_QUEUE_DIR, "_To_Edit")
BATCH_LISTS_DIR = os.path.join(INPUT_QUEUE_DIR, "_Batch_Lists")
TOPICS_PATH = os.path.join(INPUT_QUEUE_DIR, "topics.json")  # téma/klíčová slova ke zdrojovým obrázkům (SEO pro SOLO)

# 01_System_Core - Systémové jádro (= tento skript)
SYSTEM_CORE_DIR = SCRIPT_DIR
ASSETS_DIR = os.path.join(PROJECT_ROOT, "images") # Použít složku images v kořenu

# Šablony mockupů: JEDINÝ zdroj pravdy je MOCKUP_TEMPLATES_DIR, ostatní názvy jsou aliasy.
MOCKUP_TEMPLATES_DIR = os.path.join(SCRIPT_DIR, "1_Mockup_Sablony")
MOCKUP_DIR = MOCKUP_TEMPLATES_DIR            # alias (zpětná kompatibilita)
TEMPLATES_MOCKUP_DIR = MOCKUP_TEMPLATES_DIR  # alias (zpětná kompatibilita)

# 02_Warehouse - Hotové produkty
WAREHOUSE_DIR = os.path.join(PROJECT_ROOT, "automation", "02_Warehouse")
# viz ensure_dirs()
SINGLES_DIR = os.path.join(WAREHOUSE_DIR, "Singles")
BUNDLES_DIR = os.path.join(WAREHOUSE_DIR, "Bundles")

# 03_Archive - Archiv
ARCHIVE_ROOT_DIR = os.path.join(PROJECT_ROOT, "automation", "03_Archive")
# viz ensure_dirs()

# Legacy aliases (zpětná kompatibilita)
OUTPUT_DIR = SINGLES_DIR  # Staré OUTPUT_DIR nyní ukazuje na Singles

# Výchozí cesty (config.json → sekce paths je může přepsat, viz _apply_paths)
_DEFAULT_INPUT_QUEUE_DIR = INPUT_QUEUE_DIR
_DEFAULT_TO_EDIT_DIR = TO_EDIT_DIR
_DEFAULT_WAREHOUSE_DIR = WAREHOUSE_DIR
_DEFAULT_ARCHIVE_ROOT_DIR = ARCHIVE_ROOT_DIR


def ensure_dirs() -> None:
    """Vytvoří pracovní složky. Volá se z CLI/GUI při startu úlohy, nikoli při importu modulu."""
    for directory in (INPUT_QUEUE_DIR, TO_EDIT_DIR, WAREHOUSE_DIR, SINGLES_DIR, BUNDLES_DIR, ARCHIVE_ROOT_DIR):
        os.makedirs(directory, exist_ok=True)


# --- Pollinations (bod 90): kanonický model, evidence původu, varianty ---
# Alias "flux" v katalogu gen.pollinations.ai/image/models (ověřeno
# 21. 12. 2026) míří na black-forest-labs/flux.1-schnell (0,002 Pollen/obraz,
# paid_only=false, tj. lze platit Quest Pollen). FLUX.1 [schnell] je pod
# Apache 2.0 (komerční použití modelu povoleno); podmínky Pollinations ale
# říkají "Model licences vary; verify before commercial use", proto se do
# evidence zapisuje kanonický model, ne alias. Přepsat lze POLLINATIONS_MODEL
# v .env / Nastavení; jiný model = před prodejem ověřit jeho licenci.
POLLINATIONS_DEFAULT_MODEL = "black-forest-labs/flux.1-schnell"
POLLINATIONS_TERMS_URL = "https://pollinations.ai/terms"
POLLINATIONS_MODEL_LICENSES = {
    "black-forest-labs/flux.1-schnell": "Apache 2.0 (FLUX.1 [schnell], Black Forest Labs)",
}
# Strop čekání podle Retry-After, aby úloha nevisela donekonečna.
POLLINATIONS_MAX_RETRY_WAIT = 180


class PollinationsInsufficientBalance(RuntimeError):
    """HTTP 402: nedostatek Pollen. Tvrdé zastavení, nikdy nedobíjet samo."""


def pollinations_model(model=None) -> str:
    """Kanonické ID modelu: parametr > POLLINATIONS_MODEL > výchozí schnell."""
    return str(model or os.getenv("POLLINATIONS_MODEL", "") or "").strip() or POLLINATIONS_DEFAULT_MODEL


def _pollinations_metadata(prompt, model, seed, width, height) -> dict:
    """Evidence původu výstupu pro licenční evidenci produktu (bod 90)."""
    from datetime import timezone

    return {
        "provider": "Pollinations (gen.pollinations.ai)",
        "model": model,
        "seed": seed,
        "prompt": prompt,
        "width": width,
        "height": height,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "terms_url": POLLINATIONS_TERMS_URL,
        "model_license": POLLINATIONS_MODEL_LICENSES.get(
            model, "neověřeno – před komerčním použitím ověř licenci modelu"),
    }


def write_provenance_sidecar(image_path, metadata) -> str:
    """Zapíše <obraz>.pollinations.json vedle obrázku; vrací cestu dokladu."""
    sidecar = os.path.splitext(str(image_path))[0] + ".pollinations.json"
    with open(sidecar, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)
    return sidecar


def _retry_after_seconds(headers) -> float | None:
    """Retry-After v sekundách (číslo i HTTP datum); None když chybí/nejde přečíst."""
    raw = ""
    try:
        raw = str((headers or {}).get("Retry-After") or (headers or {}).get("retry-after") or "").strip()
    except AttributeError:
        return None
    if not raw:
        return None
    if raw.isdigit():
        return float(raw)
    try:
        from email.utils import parsedate_to_datetime
        from datetime import timezone

        when = parsedate_to_datetime(raw)
        if when is not None:
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None
    return None


def _wait_cancellable(seconds) -> None:
    """Čeká po sekundách, aby šla úloha mezitím zrušit (check_cancel)."""
    remaining = float(seconds)
    while remaining > 0:
        check_cancel()
        step = min(1.0, remaining)
        time.sleep(step)
        remaining -= step


def generate_image(prompt, width=None, height=None, model=None, seed=None,
                   return_metadata=False):
    """Pollinations obrázek kanonickým modelem (výchozí FLUX.1 schnell).

    Výchozí 1536x2048 (poměr 3:4, config.json -> "image": {width, height}).
    Při chybě 429/5xx, timeoutu nebo vadném obrázku zkouší až 3x; u 429
    respektuje hlavičku Retry-After. HTTP 402 (nedostatek Pollen) je tvrdé
    zastavení: vyhodí PollinationsInsufficientBalance, aplikace nikdy sama
    nedobíjí ani nepřechází na placený model (rozpočet 0 €).
    S return_metadata=True vrací (obrázek, evidence původu) resp. (None, None).
    """
    # Klíč se čte z .env/proměnné prostředí - NIKDY ho nezapisuj do kódu!
    api_key = os.getenv("POLLINATIONS_API_KEY")
    if not api_key:
        emit("super_robot", logging.ERROR, "   ❌ Chybí POLLINATIONS_API_KEY v .env souboru - generování přeskočeno.")
        return (None, None) if return_metadata else None

    cfg = _ensure_project_config().get("image", {})
    cfg = cfg if isinstance(cfg, dict) else {}
    width = int(width or cfg.get("width", 1536))
    height = int(height or cfg.get("height", 2048))
    model = pollinations_model(model)
    emit("super_robot", logging.INFO, f"   Generování obrazu (Pollinations {model} {width}x{height})...")

    base_url = "https://gen.pollinations.ai/image"
    # Seed: parametr > POLLINATIONS_SEED v .env > náhodný (každá generace jiný obrázek).
    seed_env = os.getenv("POLLINATIONS_SEED", "").strip()
    fixed_seed = seed if seed is not None else (int(seed_env) if seed_env.isdigit() else None)
    headers = {"Authorization": f"Bearer {api_key}"}
    encoded_prompt = urllib.parse.quote(f"{prompt}, 8k, centered, masterpiece")
    url = f"{base_url}/{encoded_prompt}"

    delay = 0.0
    for attempt in range(1, 4):
        if delay:
            emit("super_robot", logging.INFO, f"   ⏳ Další pokus za {delay:.0f} s ({attempt}/3)")
            _wait_cancellable(delay)
        attempt_seed = fixed_seed if fixed_seed is not None else random.randint(1, 2**31 - 1)
        params = {"model": model, "width": width, "height": height,
                  "seed": attempt_seed, "nologo": "true"}
        try:
            r = requests.get(url, headers=headers, params=params, timeout=180)
        except requests.RequestException as e:
            emit("super_robot", logging.ERROR, f"   ❌ Chyba při generování: {e}")
            delay = (8, 20)[min(attempt - 1, 1)]
            continue
        if r.status_code == 200:
            try:
                img = Image.open(io.BytesIO(r.content))
                img.load()
            except Exception as e:  # noqa: BLE001 - vadný obrázek = zkusit znovu
                emit("super_robot", logging.ERROR, f"   ❌ Odpověď není platný obrázek: {e}")
                delay = (8, 20)[min(attempt - 1, 1)]
                continue
            metadata = _pollinations_metadata(prompt, model, attempt_seed, width, height)
            return (img, metadata) if return_metadata else img
        if r.status_code == 402:
            message = ("Pollinations: nedostatek Pollen (HTTP 402) – generování zastaveno. "
                       "Zkontroluj zůstatek Quest/Paid Pollen na enter.pollinations.ai, "
                       "případně uplatni Quest odměny. Aplikace sama nedobíjí (rozpočet 0 €); "
                       "do té doby použij lokální mockupy (render_mockup).")
            emit("super_robot", logging.ERROR, f"   ❌ {message}")
            raise PollinationsInsufficientBalance(message)
        emit("super_robot", logging.ERROR, f"   ❌ Chyba API: {r.status_code} - {r.text[:200]}")
        if r.status_code == 429:
            retry_after = _retry_after_seconds(getattr(r, "headers", None))
            delay = min(retry_after, POLLINATIONS_MAX_RETRY_WAIT) if retry_after is not None else (8, 20)[min(attempt - 1, 1)]
            continue
        if r.status_code < 500:
            break  # chyba klienta (např. 401/400) se opakováním nevyřeší
        delay = (8, 20)[min(attempt - 1, 1)]
    return (None, None) if return_metadata else None


def _unique_path(directory, filename) -> str:
    """Cesta, která nepřepíše existující soubor (přidá _2, _3, …)."""
    path = os.path.join(directory, filename)
    stem, ext = os.path.splitext(filename)
    n = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{stem}_{n}{ext}")
        n += 1
    return path


def generate_image_variants(prompt, n=3, width=None, height=None, model=None,
                            seed_base=None, output_dir=None, purpose="variant"):
    """Dávkové varianty návrhu: 2–4 obrázky sekvenčně, každý s jiným seedem.

    Sekvenční běh šetří RAM notebooku (8 GiB) i limity API. Ukládá PNG do
    output_dir (výchozí vstupní fronta _To_Edit) bez přepisování a ke každé
    variantě doklad původu <soubor>.pollinations.json. Průběh a zrušení jdou
    přes stávající job mechanismus (report/check_cancel). Při 402 se dávka
    tvrdě zastaví (PollinationsInsufficientBalance), hotové varianty zůstanou.
    Vrací seznam {"path", "evidence_path", "metadata"}.
    """
    if not 2 <= int(n) <= 4:
        raise ValueError("Počet variant musí být 2–4.")
    n = int(n)
    directory = str(output_dir or TO_EDIT_DIR)
    os.makedirs(directory, exist_ok=True)
    base = int(seed_base) if seed_base is not None else random.randint(1, 2**31 - 1 - n)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    results = []
    for i in range(1, n + 1):
        check_cancel()
        report(100 * (i - 1) / n, f"Generuji variantu {i}/{n} (Pollinations)")
        seed = base + i - 1
        img, metadata = generate_image(prompt, width, height, model=model, seed=seed,
                                       return_metadata=True)
        if img is None:
            emit("super_robot", logging.WARNING, f"   ⚠️ Varianta {i}/{n} se nepodařila, pokračuji další.")
            continue
        metadata = dict(metadata, purpose=purpose, variant=f"{i}/{n}")
        safe_purpose = sanitize_filename_component(purpose, fallback="variant")
        filename = f"pollinations_{safe_purpose}_{stamp}_v{i}_seed{seed}.png"
        path = _unique_path(directory, filename)
        img.save(path)
        evidence = write_provenance_sidecar(path, metadata)
        emit("super_robot", logging.INFO, f"   ✅ Varianta {i}/{n} uložena: {os.path.basename(path)}")
        results.append({"path": path, "evidence_path": evidence, "metadata": metadata})
    report(100, f"Hotovo: {len(results)}/{n} variant")
    return results


def generate_mockup_backgrounds(prompt, n=2, width=2048, height=1536, model=None,
                                output_dir=None):
    """Volitelná AI pozadí mockupů do samostatné složky (ne do fronty produktů).

    Lokální render_mockup z PNG šablon zůstává zálohou při výpadku/limitu;
    pozadí je jen podklad, prodejní soubor vzniká až složením mockupu.
    """
    directory = str(output_dir or os.path.join(MOCKUP_TEMPLATES_DIR, "pozadi_ai"))
    return generate_image_variants(prompt, n=n, width=width, height=height, model=model,
                                   output_dir=directory, purpose="pozadi")


def _generate_image_legacy(prompt):
    emit("super_robot", logging.INFO, f"   Generování obrazu (Pollinations.ai Flux)...")
    
    # Klíč se čte z .env/proměnné prostředí - NIKDY ho nezapisuj do kódu!
    api_key = os.getenv("POLLINATIONS_API_KEY")
    if not api_key:
        emit("super_robot", logging.ERROR, "   ❌ Chybí POLLINATIONS_API_KEY v .env souboru - generování přeskočeno.")
        return None
    
    # Format: https://gen.pollinations.ai/image/{prompt}?model=flux&width={width}&height={height}&seed={seed}
    base_url = "https://gen.pollinations.ai/image"

    # Seed: výchozí je náhodný (každá generace jiný obrázek).
    # Pro reprodukovatelnost nastav POLLINATIONS_SEED v .env.
    seed_env = os.getenv("POLLINATIONS_SEED", "").strip()
    seed = int(seed_env) if seed_env.isdigit() else random.randint(1, 2**31 - 1)
    
    params = {
        "model": pollinations_model(),
        "width": 1024,
        "height": 1024,
        "seed": seed,
        "nologo": "true"
    }
    
    headers = {
        "Authorization": f"Bearer {api_key}"
    }
    
    # Encode prompt for URL path
    encoded_prompt = urllib.parse.quote(f"{prompt}, 8k, centered, masterpiece")
    url = f"{base_url}/{encoded_prompt}"
    
    try:
        # Pollinations uses GET for simple image generation
        r = requests.get(url, headers=headers, params=params, timeout=120)
        
        if r.status_code == 200:
            return Image.open(io.BytesIO(r.content))
        else:
            emit("super_robot", logging.ERROR, f"   ❌ Chyba API ({url}): {r.status_code} - {r.text[:200]}")
            return None
            
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ❌ Chyba při generování: {e}")
        return None 


# === SKU GENERÁTOR dle pravidla.md ===
@contextlib.contextmanager
def _sku_lock():
    """Procesový zámek nad SKU registrem (brání duplicitním SKU při souběžných úlohách)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    lock_file = open(os.path.join(DATA_DIR, ".sku_registry.lock"), "a")
    try:
        try:
            import fcntl
            fcntl.flock(lock_file, fcntl.LOCK_EX)
        except ImportError:  # Windows
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        yield
    finally:
        lock_file.close()  # zavření souboru zámek uvolní


def generate_sku(product_type: str = "S") -> str:
    """Vygeneruje unikátní SKU (SP-YYMMDD-SEQ-TYPE) pod zámkem."""
    with _sku_lock():
        return _generate_sku_unlocked(product_type)


def _generate_sku_unlocked(product_type: str = "S") -> str:
    """Generuje unikátní SKU dle formátu SP-YYMMDD-SEQ-TYPE
    
    Args:
        product_type: 'S' pro Single, 'B' pro Bundle
    Returns:
        SKU string, např. 'SP-260208-01-S'
    """
    today = datetime.now().strftime("%y%m%d")
    prefix = f"SP-{today}-"

    # Perzistentní registr SKU - chrání proti kolizím po archivaci a při
    # paralelních bězích (SEQ se neztratí, i když složky zmizí do 03_Archive)
    registry = {}
    try:
        if os.path.exists(SKU_REGISTRY_PATH):
            with open(SKU_REGISTRY_PATH, "r", encoding="utf-8") as f:
                registry = json.load(f)
    except (OSError, ValueError) as e:
        emit("super_robot", logging.ERROR, f"   ⚠️ SKU registr nelze načíst ({e}), pokračuji skenem složek.")

    max_seq = int(registry.get(today, {}).get(product_type, 0))

    # Najdi nejvyšší SEQ pro dnešní den v obou složkách (sken jako pojistka)
    for wdir in [SINGLES_DIR, BUNDLES_DIR]:
        if os.path.exists(wdir):
            for folder in os.listdir(wdir):
                if folder.startswith(prefix):
                    try:
                        parts = folder.split("-")
                        if len(parts) >= 4 and parts[3].startswith(product_type):
                            seq = int(parts[2].split("_")[0])  # Handle SP-260208-01-S_Name
                            max_seq = max(max_seq, seq)
                    except (ValueError, IndexError):
                        pass

    new_seq = max_seq + 1

    # Uložit do registru pro příští běh
    registry.setdefault(today, {})[product_type] = new_seq
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SKU_REGISTRY_PATH, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2)
    except OSError as e:
        emit("super_robot", logging.ERROR, f"   ⚠️ SKU registr nelze uložit: {e}")

    new_seq_str = str(new_seq).zfill(2)
    return f"SP-{today}-{new_seq_str}-{product_type}"


def _ascii_slug(text: str) -> str:
    """Odstraní diakritiku a vše krom písmen/číslic ('Mělník' -> 'Melnik'; dřív se základní písmena ztrácela: 'Mlnk')."""
    import unicodedata
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r'[^a-zA-Z0-9]', '', folded)


def _title_from_filename(name: str) -> str:
    """Čitelný název z názvu souboru: 'mont_saint-michel2' -> 'Mont Saint Michel2'."""
    import unicodedata
    folded = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    folded = re.sub(r'([a-z])([A-Z])', r'\1 \2', folded)      # CamelCase -> Camel Case
    words = re.sub(r'[^a-zA-Z0-9]+', ' ', folded).split()
    return ' '.join(w.capitalize() if w.islower() else w for w in words) or 'Digital Art'


def create_product_folder(sku: str, keyword: str) -> str:
    """Vytvoří složku produktu s korektní strukturou dle pravidla.md
    
    Args:
        sku: Vygenerovaný SKU (např. 'SP-260208-01-S')
        keyword: Klíčové slovo produktu (např. 'AbstractGeometric')
    Returns:
        Cesta k vytvořené složce
    """
    product_type = sku.split("-")[-1]
    target_dir = SINGLES_DIR if product_type == "S" else BUNDLES_DIR
    
    # Očistit keyword od speciálních znaků
    safe_keyword = (_ascii_slug(keyword)[:40]) or "Product"
    folder_name = f"{sku}_{safe_keyword}"
    folder_path = os.path.join(target_dir, folder_name)
    
    # Vytvořit strukturu dle pravidel
    os.makedirs(folder_path, exist_ok=True)
    os.makedirs(os.path.join(folder_path, "01_Print_Files"), exist_ok=True)
    os.makedirs(os.path.join(folder_path, "02_Marketing_Assets"), exist_ok=True)
    os.makedirs(os.path.join(folder_path, "03_Metadata"), exist_ok=True)
    
    # Soubor 00_Master_Source.png bude přidán při generování
    
    emit("super_robot", logging.INFO, f"   📁 Vytvořena produktová složka: {folder_name}")
    return folder_path


def create_listing_data(sku: str, title: str, tags: list, price: float = None, description: str = "") -> dict:
    """Vytvoří metadata pro listing dle pravidla.md formátu"""
    if price is None:
        _ensure_project_config()
        price = DEFAULT_PRICE_BUNDLE if sku.endswith("-B") else DEFAULT_PRICE_SINGLE
    return {
        "sku": sku,
        "title": title,
        "description_generated": description or "",
        "seo_tags": tags,
        "pricing": {
            "currency": "EUR",
            "amount": price
        },
        "file_paths": {}
    }


# === LEGACY CESTY (zpětná kompatibilita) ===
# Vstupy pro SOLO - z Input Queue
SOLO_INPUT_DIR = TO_EDIT_DIR

# Cesty pro browsing mockupů
ETSY_ROOT = os.environ.get("ETSY_BROWSE_ROOT", os.path.join(os.path.expanduser("~"), "Pictures", "Etsy"))
ETSY_BROWSE_ROOT = ETSY_ROOT

# Požadované výstupní formáty pro Etsy (vysoká kvalita dle upravapic.md)
# Tiskové formáty podle orientace zdroje; katalog velikostí a logika ořezů je v src/print_sizes.py (S-7),
# odtud se jen re-exportuje kvůli zpětné kompatibilitě testů a staršího kódu.
from src import print_sizes as print_size_defs  # noqa: E402
from src.print_sizes import (  # noqa: E402,F401
    CROP_WARNING_FRACTION,
    LANDSCAPE_SIZES,
    PORTRAIT_SIZES,
    SQUARE_SIZES,
    crop_loss_fraction,
    crop_warnings_for,
)

PRINT_SIZES = PORTRAIT_SIZES  # zpětná kompatibilita (výchozí sada)


def _configured_print_sizes():
    """Vyráběné velikosti z config.json (S-7, výběr v Nastavení); None/prázdné = vše podle orientace."""
    cfg = _ensure_project_config().get("print_sizes")
    if not isinstance(cfg, list):
        return None
    tokens = {str(t).strip() for t in cfg if str(t).strip()}
    return tokens or None


def print_sizes_for(size):
    """Vrátí sadu tiskových velikostí podle orientace zdroje, omezenou na vyráběné velikosti (S-7)."""
    return print_size_defs.print_sizes_for(size, only=_configured_print_sizes())


def _all_size_tokens():
    return sorted({s["name"].split("-")[0] for group in (PORTRAIT_SIZES, LANDSCAPE_SIZES, SQUARE_SIZES) for s in group}
                  | {"15x20", "16x20", "16x9", "20x11", "24x13"})

# Cesta k testovacímu artu (lze přepsat přes TEST_ART_PATH v .env)
TEST_ART_PATH = os.environ.get("TEST_ART_PATH", "").strip() or os.path.join(PROJECT_ROOT, "images", "test_art.png")


def ensure_test_art() -> str:
    """Vrátí existující testovací obrázek: TEST_ART_PATH z .env, jinak vygenerovaný placeholder v images/."""
    env_value = os.environ.get("TEST_ART_PATH", "").strip()
    if env_value and os.path.isfile(env_value):
        return env_value
    if not os.path.isfile(TEST_ART_PATH):
        os.makedirs(os.path.dirname(TEST_ART_PATH), exist_ok=True)
        img = Image.new("RGB", (1536, 2048), "#8899aa")
        draw = ImageDraw.Draw(img)
        draw.rectangle([100, 100, 1436, 1948], outline="#334455", width=8)
        draw.text((130, 130), "TEST ART", fill="#334455")
        img.save(TEST_ART_PATH)
        emit("super_robot", logging.INFO, f"   🖼️ Vygenerován testovací obrázek: {TEST_ART_PATH}")
    return TEST_ART_PATH

def load_templates():
    if os.path.exists(TEMPLATES_JSON_PATH):
        with open(TEMPLATES_JSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_templates(templates):
    with open(TEMPLATES_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(templates, f, indent=4, ensure_ascii=False)

# Šablony se také načítají až při použití (_ensure_templates), ne při importu
MOCKUP_TEMPLATES = None


def _ensure_templates() -> dict:
    """Vrati mockup sablony; pri prvnim pouziti je nacte z mockup_templates.json."""
    global MOCKUP_TEMPLATES
    if MOCKUP_TEMPLATES is None:
        MOCKUP_TEMPLATES = load_templates()
    return MOCKUP_TEMPLATES


def reload_config() -> None:
    """Znovu načte .env, config.json a šablony mockupů.

    GUI ji volá před každou úlohou, aby se změny z Nastavení projevily bez restartu.
    """
    global _PROJECT_CONFIG, _GROQ_CONFIG, DEFAULT_PRICE_SINGLE, DEFAULT_PRICE_BUNDLE
    global GROQ_MODEL, GROQ_TIMEOUT, GROQ_MAX_RETRIES, GROQ_API_KEY, ETSY_API_KEY, ETSY_SHOP_ID
    global OPENROUTER_API_KEY, MOCKUP_TEMPLATES
    load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=True)
    OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
    GROQ_API_KEY = os.getenv("GROQ_API_KEY")
    ETSY_API_KEY = os.getenv("ETSY_API_KEY")
    ETSY_SHOP_ID = os.getenv("ETSY_SHOP_ID")
    _apply_project_config()
    MOCKUP_TEMPLATES = load_templates()


# --- 2. FUNKCE PRO KVALITU ---

def find_coeffs(pa, pb):
    matrix = []
    for p1, p2 in zip(pa, pb):
        matrix.append([p1[0], p1[1], 1, 0, 0, 0, -p2[0]*p1[0], -p2[0]*p1[1]])
        matrix.append([0, 0, 0, p1[0], p1[1], 1, -p2[1]*p1[0], -p2[1]*p1[1]])

    A = np.array(matrix, dtype=float)
    B = np.array(pb).reshape(8)

    res, *_ = np.linalg.lstsq(A, B, rcond=None)
    return np.asarray(res).reshape(8)

def _run_realesrgan_upscale(source_img, upscaler_path: str, model_name: str, timeout: float = 300.0, gpu_id=None) -> Image.Image:
    """Provede 4× AI upscale přes externí binárku realesrgan-ncnn-vulkan.

    Argumenty se předávají jako seznam bez shellu. Pravidelně se kontroluje check_cancel().
    Při chybě binárky, timeoutu nebo zrušení vyvolá výjimku.
    """
    check_cancel()
    # Relativní cesty řešíme vůči PROJECT_ROOT
    if not os.path.isabs(upscaler_path):
        resolved_bin = os.path.join(PROJECT_ROOT, upscaler_path)
    else:
        resolved_bin = upscaler_path

    if not os.path.isfile(resolved_bin):
        raise FileNotFoundError(f"Binárka upscaleru nenalezena: {resolved_bin}")
    if not os.access(resolved_bin, os.X_OK):
        raise PermissionError(f"Binárka upscaleru nemá práva ke spuštění (+x): {resolved_bin}")

    bin_dir = os.path.dirname(os.path.abspath(resolved_bin))
    models_dir = os.path.join(bin_dir, "models")
    if not os.path.isdir(models_dir):
        models_dir = "models"

    with tempfile.TemporaryDirectory() as tmp_dir:
        in_path = os.path.join(tmp_dir, "input.png")
        out_path = os.path.join(tmp_dir, "output.png")
        source_img.save(in_path, "PNG")

        cmd = [
            resolved_bin,
            "-i", in_path,
            "-o", out_path,
            "-n", model_name,
            "-m", models_dir,
            "-s", "4",
        ]
        if gpu_id not in (None, ""):
            cmd += ["-g", str(gpu_id)]  # u iGPU + llvmpipe (CPU) vynutí skutečné GPU, "auto" může vybrat CPU

        # stderr do souboru (ne do PIPE): plný buffer roury by jinak mohl proces zablokovat až do timeoutu
        err_path = os.path.join(tmp_dir, "stderr.txt")
        err_file = open(err_path, "w", encoding="utf-8")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=err_file,
            text=True,
            cwd=bin_dir if os.path.isdir(bin_dir) else None,
        )

        start_time = time.time()
        while True:
            # Kontrola rušení z GUI
            try:
                check_cancel()
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise

            ret = proc.poll()
            if ret is not None:
                break

            if time.time() - start_time > timeout:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

            time.sleep(0.5)

        err_file.close()
        try:
            with open(err_path, "r", encoding="utf-8", errors="replace") as f:
                stderr = f.read()
        except OSError:
            stderr = ""
        if ret != 0:
            err_msg = (stderr or "").strip()[-500:]
            raise RuntimeError(f"realesrgan-ncnn-vulkan skončil s kódem {ret}: {err_msg}")

        if not os.path.isfile(out_path):
            raise FileNotFoundError("realesrgan nevygeneroval výstupní soubor.")

        with Image.open(out_path) as res_img:
            upscaled = res_img.convert("RGB")
            upscaled.load()
            return upscaled


def process_high_quality_print(source_img, output_folder, base_name):
    """Vytvoří tiskové varianty (sada podle poměru stran zdroje) ze zdroje z Pollinations (výchozí 1536x2048).

    Vrací seznam varování S-7 (velikosti s orezem >30 % obrazu).
    Podporuje volitelný AI upscale (Real-ESRGAN) nastavitelný v config.json:
    "image": {
        "upscaler": "none|realesrgan",
        "upscaler_model": "realesrgan-x4plus",
        "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan"
    }
    Při chybě binárky, GPU nebo timeoutu se bezpečně vrátí na stávající metodu (Lanczos + DETAIL).
    """
    emit("super_robot", logging.INFO, f"   ⚙️  Extrémní upscaling a vylepšení detailů: {base_name}")
    
    if source_img.mode != "RGB":
        source_img = source_img.convert("RGB")

    image_cfg = _ensure_project_config().get("image", {})
    image_cfg = image_cfg if isinstance(image_cfg, dict) else {}
    upscaler_mode = image_cfg.get("upscaler", "none")
    upscaler_model = image_cfg.get("upscaler_model", "realesrgan-x4plus")
    upscaler_path = image_cfg.get("upscaler_path", "tools/realesrgan/realesrgan-ncnn-vulkan")

    use_ai_upscale = False
    ai_upscaled_img = None
    crop_warnings = []  # S-7: velikosti s orezem >30 % obrazu

    if upscaler_mode == "realesrgan":
        try:
            emit("super_robot", logging.INFO, f"   🤖 Spouštím AI upscale ({upscaler_model})...")
            ai_upscaled_img = _run_realesrgan_upscale(
                source_img,
                upscaler_path=upscaler_path,
                model_name=upscaler_model,
                timeout=float(image_cfg.get("upscaler_timeout", 900)),
                gpu_id=image_cfg.get("upscaler_gpu"),
            )
            use_ai_upscale = True
            emit("super_robot", logging.INFO, "   ✅ AI upscale dokončen.")
        except Cancelled:
            raise
        except Exception as e:
            emit("super_robot", logging.ERROR, f"   ⚠️ AI upscale selhal ({e}), vracím se ke standardní metodě (Lanczos + DETAIL).")
            use_ai_upscale = False
            ai_upscaled_img = None

    if use_ai_upscale and ai_upscaled_img is not None:
        # Režim AI upscale:
        # bez filtru DETAIL, jen mírné zvýšení kontrastu a sytosti
        proc_img = ImageEnhance.Contrast(ai_upscaled_img).enhance(1.05)
        proc_img = ImageEnhance.Color(proc_img).enhance(1.05)
        unsharp_radius = 1.0
        unsharp_percent = 70
        unsharp_threshold = 3
    else:
        # Stávající metoda:
        # 1. Před-zpracování: Mírné zvýraznění detailů v původním malém rozlišení
        proc_img = source_img.filter(ImageFilter.DETAIL)
        # Mírné zvýšení kontrastu a sytosti (vhodné pro tisk)
        proc_img = ImageEnhance.Contrast(proc_img).enhance(1.05)
        proc_img = ImageEnhance.Color(proc_img).enhance(1.05)
        unsharp_radius = 2.0
        unsharp_percent = 150
        unsharp_threshold = 1

    for size in print_sizes_for(proc_img.size):
        check_cancel()
        target_w = size["w"]
        target_h = size["h"]
        size_label = size["name"]
        
        src_w, src_h = proc_img.size
        src_aspect = src_w / src_h
        target_aspect = target_w / target_h
        
        if src_aspect > target_aspect:
            new_h = target_h
            new_w = int(src_aspect * new_h)
        else:
            new_w = target_w
            new_h = int(new_w / src_aspect)
            
        # 2. Resampling: LANCZOS na cílovou velikost
        img_resized = proc_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        
        # 3. Ořez na střed
        left = (new_w - target_w) / 2
        top = (new_h - target_h) / 2
        right = (new_w + target_w) / 2
        bottom = (new_h + target_h) / 2
        img_cropped = img_resized.crop((left, top, right, bottom))
        
        # 4. Finální zostření dle režimu
        img_final = img_cropped.filter(
            ImageFilter.UnsharpMask(radius=unsharp_radius, percent=unsharp_percent, threshold=unsharp_threshold)
        )
        
        out_path = os.path.join(output_folder, f"{base_name}-{size_label}.jpg")
        img_final.save(out_path, "JPEG", quality=95, dpi=(300, 300), subsampling=0)

        loss = crop_loss_fraction(proc_img.size, target_w, target_h)  # S-7
        if loss > CROP_WARNING_FRACTION:
            emit("super_robot", logging.WARNING, f"   ⚠️ {size_label}: středový orez ztratí ~{round(loss * 100)} % obrazu.")
            crop_warnings.append(f"{size_label}: ořez ztratí ~{round(loss * 100)} % obrazu.")

    return crop_warnings

# --- 3. LOGIKA AGENTA ---

def _market_search():
    """Klient pro čtení reálných dat z Etsy (None bez ETSY_API_KEY). Samostatná funkce kvůli testování."""
    return mr.EtsyMarketClient.from_env()


def research_settings():
    return mr.settings_from_config(_ensure_project_config(), default_price=DEFAULT_PRICE_BUNDLE)


def market_research(client, theme=None, save=True):
    """Průzkum trhu: se skutečnými daty z Etsy API (když je ETSY_API_KEY), jinak jen odhad AI (označen).

    Vrací normalizovaný průzkum (viz market_research.normalize_research): téma, styl, doporučený počet obrazů,
    doporučená cena, data o trhu, klíčová slova. Se zadaným `theme` měří jen toto téma.
    """
    emit("super_robot", logging.INFO, "\n🕵️  Průzkum trhu...")
    llm = (lambda prompt: groq_complete(client, prompt)) if client else None

    def step(message):
        check_cancel()
        report(None, message)

    research = mr.discover(llm, _market_search(), research_settings(), theme=theme, log=print, step=step)
    if save:
        try:
            rid = mr.save_research(research, RESEARCH_DIR)
            research["research_id"] = rid
            emit("super_robot", logging.INFO, f"   💾 Průzkum uložen: data/research/{rid}.json")
        except OSError as e:
            emit("super_robot", logging.WARNING, f"   ⚠️ Průzkum se nepodařilo uložit: {e}")
    return research


def _market_research_legacy(client):
    emit("super_robot", logging.INFO, "\n🕵️  Průzkum trhu...")
    prompt = """Act as a professional Art Market Trend Analyst for Etsy 2026.\nIdentify ONE specific, high-demand, low-competition art niche.\nFocus on styles like: Dark Academia, Moody Landscapes, Witchy Cottagecore, Japandi, or Abstract Organic.\n    
Output ONLY a raw JSON:\n{ \"bundle_theme\": \"Name of the theme\", \"visual_style\": \"Detailed visual description, colors, mood\", \"target_audience\": \"Who buys this\" }\n"""
    try:
        content = groq_complete(client, prompt).replace("```json", "").replace("```", "").strip()
        data = json.loads(content)
        if not str(data.get("bundle_theme", "")).strip():
            raise ValueError("odpověď nemá bundle_theme")
        data.setdefault("visual_style", "cohesive collection, rich detail")
        data.setdefault("target_audience", "")
        return data
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ⚠️ Průzkum trhu selhal ({e}), používám záložní téma.")
        return {"bundle_theme": "Dark Academia Botanical", "visual_style": "Vintage, moody, herbs", "target_audience": "Nature lovers"}

def get_prompts(client, trend, count=5):
    """Vrátí přesně `count` (výchozí 5) neprázdných promptů (LLM někdy vrátí jiný počet nebo položky, které nejsou text)."""
    raw = _get_prompts_raw(client, trend, count)
    prompts = [str(p).strip() for p in (raw if isinstance(raw, list) else []) if isinstance(p, (str, int, float)) and str(p).strip()]
    prompts = prompts[:count]
    while len(prompts) < count:  # doplň variantami, aby bundle měl vždy požadovaný počet různých obrazů
        base = prompts[len(prompts) % len(prompts)] if prompts else f"{trend['bundle_theme']} masterpiece"
        prompts.append(f"{base}, variation {len(prompts) + 1}")
    return prompts


def resolve_prompts(client, research):
    """Prompty pro bundle podle průzkumu: použije ty z průzkumu, chybějící dogeneruje Groq.

    Počet obrazů = `recommended_image_count`. Bez Groq se použijí jen dodané prompty (počet se sníží); bez promptu
    i bez Groq vyhodí RuntimeError (neplýtvat kredity na obrazy bez zadání).
    """
    count = int(research.get("recommended_image_count") or 5)
    given = [p for p in (research.get("prompts") or []) if str(p).strip()][:count]
    if len(given) >= count:
        return given
    if client:
        missing = count - len(given)
        extra = get_prompts(client, research, count=missing)
        if given:
            emit("super_robot", logging.INFO, f"   ℹ️ Průzkum obsahuje {len(given)} promptů, dogenerovávám dalších {missing}.")
        return given + extra
    if given:
        emit("super_robot", logging.WARNING, f"   ⚠️ Bez Groq klíče můžu použít jen {len(given)} dodaných promptů (doporučeno {count}).")
        return given
    raise RuntimeError("Průzkum neobsahuje prompty a chybí GROQ_API_KEY pro jejich vytvoření.")


def _get_prompts_raw(client, trend, count=5):
    emit("super_robot", logging.INFO, "🎨 Návrh kolekce...")
    existing = [str(p) for p in (trend.get("prompts") or [])][:12]
    avoid = (" The collection already contains these prompts, create DIFFERENT complementary ones: " + " | ".join(existing) + ".") if existing else ""
    placeholders = ", ".join(f"'p{i}'" for i in range(1, count + 1))
    prompt = (f"Create {count} prompts for '{trend['bundle_theme']}'. Style: {trend['visual_style']}. "
              "Composition MUST be a vertical 3:4 portrait, main subject centered with generous empty margins (nothing important near the edges). "
              f"No text, letters or logos in the image.{avoid} Return ONLY raw JSON: {{'prompts': [{placeholders}]}}")
    try:
        content = groq_complete(client, prompt).strip()
        # Odstranění Markdown kódování
        content = re.sub(r'```json\s*|\s*```', '', content)
        # Odstranění případného textu okolo (hledáme první { a poslední })
        start = content.find('{')
        end = content.rfind('}') + 1
        if start != -1 and end != -1:
            content = content[start:end]
            
        try:
            return json.loads(content)["prompts"]
        except json.JSONDecodeError:
            # Fallback pro situaci, kdy model použije jednoduché uvozovky (validní Python dict, ne JSON)
            import ast
            return ast.literal_eval(content)["prompts"]
            
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ❌ Prompty se nepodařilo získat: {e}")
        raise


# --- MOCKUPY: jedna implementace pro všechny režimy ---

DEFAULT_MOCKUP_CONFIG = {"x": 400, "y": 300, "w": 200, "h": 150}

def find_template_config(filename):
    """Vrátí konfiguraci šablony podle názvu souboru, nebo None."""
    for configs in _ensure_templates().values():
        for config in configs:
            if config.get("filename") == filename:
                return config
    return None

def _crop_to_aspect(img, aspect):
    """Veškerý obraz ořízne na střed tak, aby měl poměr stran `aspect` (šířka/výška) - místo deformace."""
    w, h = img.size
    if h == 0 or aspect <= 0 or abs(w / h - aspect) < 0.01:
        return img
    if w / h > aspect:
        new_w = int(round(h * aspect))
        left = (w - new_w) // 2
        return img.crop((left, 0, left + new_w, h))
    new_h = int(round(w / aspect))
    top = (h - new_h) // 2
    return img.crop((0, top, w, top + new_h))


def render_mockup(art, template_path, config):
    """Vloží art do šablony mockupu a vrátí hotový RGB obrázek.

    Pokud config obsahuje 'corners' (TL, TR, BR, BL), použije se perspektivní
    transformace; jinak se art zmenší na x/y/w/h a vloží na dané místo. Art se před
    vložením ořízne na poměr rámu (portrét ve širokém rámu se tedy nedeformuje).
    """
    bg = Image.open(template_path).convert("RGBA")

    if art.mode != "RGBA":
        art = art.convert("RGBA")

    if "corners" in config:
        tl, tr, br, bl = [tuple(map(float, c)) for c in config["corners"]]
        frame_w = (np.hypot(tr[0] - tl[0], tr[1] - tl[1]) + np.hypot(br[0] - bl[0], br[1] - bl[1])) / 2
        frame_h = (np.hypot(bl[0] - tl[0], bl[1] - tl[1]) + np.hypot(br[0] - tr[0], br[1] - tr[1])) / 2
        if frame_h > 0:
            art = _crop_to_aspect(art, frame_w / frame_h)
        width, height = art.size
        # Zdrojové rohy (celý art) - pořadí: TL, TR, BR, BL
        source_corners = [(0, 0), (width, 0), (width, height), (0, height)]
        coeffs = find_coeffs(config["corners"], source_corners)
        # Transformujeme do plné velikosti pozadí a vložíme přes alfa masku
        art_transformed = art.transform(bg.size, Image.PERSPECTIVE, coeffs, Image.BICUBIC)
        bg.paste(art_transformed, (0, 0), art_transformed)
    else:
        art = _crop_to_aspect(art, config["w"] / config["h"])
        art_resized = art.resize((config["w"], config["h"]), Image.Resampling.LANCZOS)
        bg.paste(art_resized, (config["x"], config["y"]))

    return bg.convert("RGB")

def create_mockup(art, output_path, cat, used=None):
    """Vytvoří mockup ze šablony kategorie `cat` (MOCKUP_TEMPLATES[cat]). Vrací True/False.

    `used` je množina názvů již použitých šablon v tomto produktu: šablony se nemění na opakování, dokud
    jsou jiné k dispozici. Když kategorie neexistuje nebo je prázdná, použije se libovolná jiná (s varováním).
    """
    used = used if used is not None else set()
    templates = _ensure_templates()
    configs = list(templates.get(cat, []))
    if not configs:
        configs = [c for group in templates.values() for c in group]
        if configs:
            emit("super_robot", logging.WARNING, f"   ⚠️ Kategorie '{cat}' nemá žádné šablony, použiji jinou.")
    configs = [c for c in configs if os.path.exists(os.path.join(MOCKUP_TEMPLATES_DIR, c.get("filename", "")))]
    if not configs:
        emit("super_robot", logging.ERROR, f"   ❌ Mockup '{os.path.basename(output_path)}' nevznikl: žádná použitelná šablona (kategorie '{cat}').")
        return False
    fresh = [c for c in configs if c["filename"] not in used]
    config = random.choice(fresh or configs)
    tmpl_path = os.path.join(MOCKUP_TEMPLATES_DIR, config["filename"])
    try:
        render_mockup(art, tmpl_path, config).save(output_path, quality=93)
        used.add(config["filename"])
        emit("super_robot", logging.INFO, f"   ✅ Mockup hotov: {cat} ({config['filename']})")
        return True
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ❌ Chyba mockupu: {e}")
        return False


def _load_font(size: int):
    from PIL import ImageFont
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
                 "C:\\Windows\\Fonts\\arialbd.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


def _overview_layout(images, canvas_w, canvas_h, gap):
    """Rozložení koláže pro libovolný počet obrazů (2-12): ([řádky obrazů], šířka a výška rámu 3:4)."""
    n = len(images)
    cols = n if n <= 3 else (3 if n <= 6 else 4)
    row_count = -(-n // cols)
    base, extra = divmod(n, row_count)
    rows, start = [], 0
    for r in range(row_count):
        size = base + (1 if r < extra else 0)
        rows.append(images[start:start + size])
        start += size
    widest = max(len(r) for r in rows)
    max_w = (canvas_w - 200 - gap * (widest - 1)) / widest
    max_h = (canvas_h - 340 - gap * (row_count - 1)) / row_count  # místo pro popisek dole
    frame_h = int(min(max_h, max_w * 4 / 3))
    return rows, int(frame_h * 3 / 4), frame_h


def create_bundle_overview(images, output_path, caption="Set of 5 Printable Wall Art"):
    """Přehledový obrázek bundlu: všech obrazů (2-12) pohromadě v řádcích (hlavní obrázek listingu)."""
    from PIL import ImageDraw
    if not images:
        return False
    try:
        canvas_w, canvas_h = 3000, 2250  # 4:3 doporučený pro Etsy
        canvas = Image.new("RGB", (canvas_w, canvas_h), (236, 232, 226))
        gap = 70
        rows, frame_w, frame_h = _overview_layout(images, canvas_w, canvas_h, gap)
        total_h = frame_h * len(rows) + gap * (len(rows) - 1)
        y = (canvas_h - total_h) // 2 - 60
        for row in rows:
            if not row:
                continue
            row_w = frame_w * len(row) + gap * (len(row) - 1)
            x = (canvas_w - row_w) // 2
            for art in row:
                tile = _crop_to_aspect(art.convert("RGB"), frame_w / frame_h).resize((frame_w, frame_h), Image.Resampling.LANCZOS)
                shadow = Image.new("RGBA", (frame_w + 80, frame_h + 80), (0, 0, 0, 0))
                ImageDraw.Draw(shadow).rectangle((40, 40, frame_w + 40, frame_h + 40), fill=(0, 0, 0, 90))
                shadow = shadow.filter(ImageFilter.GaussianBlur(18))
                canvas.paste(shadow, (x - 30, y - 20), shadow)
                border = Image.new("RGB", (frame_w + 24, frame_h + 24), (250, 250, 248))
                canvas.paste(border, (x - 12, y - 12))
                canvas.paste(tile, (x, y))
                x += frame_w + gap
            y += frame_h + gap
        draw = ImageDraw.Draw(canvas)
        font = _load_font(90)
        text_w = draw.textlength(caption, font=font)
        draw.text(((canvas_w - text_w) / 2, canvas_h - 190), caption, fill=(60, 56, 52), font=font)
        canvas.save(output_path, quality=93)
        emit("super_robot", logging.INFO, "   ✅ Přehledový obrázek bundlu hotov")
        return True
    except Exception as e:  # noqa: BLE001
        emit("super_robot", logging.ERROR, f"   ❌ Chyba přehledového obrázku: {e}")
        return False

def create_mockup_from_templates_dir(art, output_path):
    """Vytvoří mockup z náhodné šablony ze složky MOCKUP_TEMPLATES_DIR"""
    if not os.path.exists(MOCKUP_TEMPLATES_DIR):
        emit("super_robot", logging.ERROR, f"   ❌ Složka se šablonami neexistuje: {MOCKUP_TEMPLATES_DIR}")
        return False
    
    template_files = [f for f in os.listdir(MOCKUP_TEMPLATES_DIR) if f.lower().endswith('.png')]
    
    if not template_files:
        emit("super_robot", logging.ERROR, f"   ❌ Ve složce šablon nejsou žádné PNG soubory")
        return False
    
    random_template = random.choice(template_files)
    template_path = os.path.join(MOCKUP_TEMPLATES_DIR, random_template)
    
    emit("super_robot", logging.INFO, f"   🎲 Použita šablona: {random_template}")
    
    template_config = find_template_config(random_template)
    if not template_config:
        emit("super_robot", logging.WARNING, f"   ⚠️ Konfigurace pro šablonu {random_template} nebyla nalezena, používám výchozí rozměry")
        template_config = DEFAULT_MOCKUP_CONFIG
    
    try:
        render_mockup(art, template_path, template_config).save(output_path, quality=93)
        emit("super_robot", logging.INFO, f"   ✅ Mockup vytvořen: {output_path}")
        return True
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ❌ Chyba při vytváření mockupu: {e}")
        return False

def create_mockup_for_image(image_path, output_path=None):
    """Vytvoří mockup ze zdrojového obrázku přes šablony z MOCKUP_TEMPLATES_DIR (bez interakce s uživatelem).

    Vrací cestu k vytvořenému mockupu, nebo None při selhání. Volatelné z GUI i CLI.
    """
    if not output_path:
        output_path = os.path.splitext(image_path)[0] + "_mockup.jpg"
    try:
        with Image.open(image_path) as img:
            if create_mockup_from_templates_dir(img, output_path):
                return output_path
    except Exception as e:
        emit("super_robot", logging.ERROR, f"   ❌ Chyba při zpracování obrázku: {e}")
    return None

def generate_seo_text(client, trend_data, output_folder):
    """Vygeneruje SEO texty (title/description/tags) a uloží BUNDLE_INFO.txt.

    Returns:
        Dict {"title", "description", "tags"} (viz parse_seo_text) nebo None při selhání.
    """
    emit("super_robot", logging.INFO, "📝 Generování SEO textů...")
    count = trend_data.get("recommended_image_count")
    keywords = ", ".join(trend_data.get("keywords") or [])[:400]
    extra = ""
    if count:
        extra += f"The listing is a SET of {count} different printable prints sold together; say so in the title (e.g. 'Set of {count}') and in the description.\n"
    if trend_data.get("target_audience"):
        extra += f"Target audience: {trend_data['target_audience']}\n"
    if keywords:
        extra += f"Real high-performing keywords from competing Etsy listings (use the relevant ones in title and tags): {keywords}\n"
    prompt = f"""Write Etsy Listing Info for: {trend_data['bundle_theme']} (visual style: {trend_data.get('visual_style', '')})\n{extra}Output Structure:\nTITLE: (SEO friendly, plain text, max 140 characters, no emojis)\nDESCRIPTION: (Sales copy, plain text, 150-300 words, mention instant digital download and the included print sizes; do NOT mention AI)\nTAGS: (13 tags comma separated, each max 20 characters)\n"""
    last_error = None
    for attempt in range(SEO_ATTEMPTS):  # B-10: při selhání Groq dotaz zopakovat
        try:
            content = groq_complete(client, prompt)
            with open(os.path.join(output_folder, "BUNDLE_INFO.txt"), "w", encoding="utf-8") as f:
                f.write(content)
            seo = parse_seo_text(content)
            if seo["tags"] or seo["title"] or seo["description"]:
                return seo
            last_error = RuntimeError("prázdná odpověď")
        except Exception as e:  # noqa: BLE001
            last_error = e
        if attempt + 1 < SEO_ATTEMPTS:
            emit("super_robot", logging.WARNING, f"   ⚠️ SEO pokus {attempt + 1} selhal ({last_error}), opakuji...")
    emit("super_robot", logging.ERROR, f"   ⚠️ SEO generování jako celek selhalo: {last_error}")
    return None


ETSY_TITLE_MAX = 140
SEO_ATTEMPTS = 2  # opakování SEO dotazu při selhání Groq (B-10)


def _truncate_title(title: str, limit: int = ETSY_TITLE_MAX) -> str:
    """Ořízne titulek na limit Etsy po celém slově."""
    title = re.sub(r'\s+', ' ', title).strip(' "\'*#')
    if len(title) <= limit:
        return title
    cut = title[:limit]
    if ' ' in cut and title[limit] != ' ':
        cut = cut.rsplit(' ', 1)[0]
    return cut.rstrip(' ,;:-|')


def parse_seo_text(content: str) -> dict:
    """Vyparsuje TITLE / DESCRIPTION / TAGS z výstupu LLM.

    Returns:
        {"title": str (max 140 znaků), "description": str, "tags": list} - chybějící části jsou prázdné.
    """
    result = {"title": "", "description": "", "tags": parse_seo_tags(content)}
    if not content:
        return result

    title_match = re.search(r'^[\s*#>\-]*TITLE\s*\**\s*:\s*\**\s*(.+)$', content, re.IGNORECASE | re.MULTILINE)
    if title_match:
        result["title"] = _truncate_title(title_match.group(1))

    desc_match = re.search(
        r'^[\s*#>\-]*DESCRIPTION\s*\**\s*:\s*\**\s*(.+?)(?=^[\s*#>\-]*TAGS?\s*\**\s*:|\Z)',
        content, re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    if desc_match:
        description = desc_match.group(1).replace('**', '').strip()
        result["description"] = re.sub(r'\n{3,}', '\n\n', description)
    return result


def parse_seo_tags(content: str) -> list:
    """Vytáhne TAGS řádek z výstupu LLM a vrátí max. 13 tagů o max. 20 znacích."""
    if not content:
        return []
    match = re.search(r'^[\s*#>\-]*TAGS?\s*\**\s*:\s*\**\s*(.+)', content, re.IGNORECASE | re.MULTILINE)
    if not match:
        return []
    tags = []
    for raw in match.group(1).split(','):
        tag = raw.strip().strip('.,;"\'* ').strip()
        if tag and tag.lower() not in [t.lower() for t in tags]:
            tags.append(tag[:20])  # Etsy limit je 20 znaků na tag
        if len(tags) >= 13:
            break
    return tags

# --- BROWSE A MOCKUP ---

IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.bmp', '.gif')

def is_source_image(filename):
    """Kontrola, zda je soubor zdrojový obrázek (neobsahuje rozlišení v názvu)"""
    # Rozlišení, která chceme ignorovat
    resolution_patterns = _all_size_tokens()
    
    filename_lower = filename.lower()
    for pattern in resolution_patterns:
        if pattern in filename_lower:
            return False
    
    # Kontrola, zda už není mockup
    if '_mockup' in filename_lower:
        return False
    
    return True

def process_folder_automatically(folder_path):
    """Automaticky zpracuje složku - najde zdrojový obrázek a vytvoří mockup"""
    try:
        items = os.listdir(folder_path)
        image_files = [item for item in items if os.path.isfile(os.path.join(folder_path, item)) 
                      and item.lower().endswith(IMAGE_EXTENSIONS)]
        
        # Najdi zdrojový obrázek
        source_images = [img for img in image_files if is_source_image(img)]
        
        if not source_images:
            emit("super_robot", logging.WARNING, f"  ⚠️  Žádný zdrojový obrázek nenalezen ve složce")
            return False
        
        # Vezmi první nalezený zdrojový obrázek
        source_image = source_images[0]
        image_path = os.path.join(folder_path, source_image)
        
        emit("super_robot", logging.INFO, f"\n✅ Vybrán obrázek: {source_image}")
        emit("super_robot", logging.INFO, f"📍 Cesta: {image_path}")
        
        # Vytvoř mockup
        emit("super_robot", logging.INFO, "\n🎨 Vytvářím mockup...")
        with Image.open(image_path) as img:
            base_name = os.path.splitext(source_image)[0]
            mockup_filename = f"{base_name}_mockup.jpg"
            mockup_path = os.path.join(folder_path, mockup_filename)
            
            success = create_mockup_from_templates_dir(img, mockup_path)
            
            if success:
                emit("super_robot", logging.INFO, f"\n✨ Mockup úspěšně vytvořen!")
                emit("super_robot", logging.INFO, f"💾 Uložen do: {mockup_path}")
                return True
            else:
                emit("super_robot", logging.ERROR, f"\n❌ Nepodařilo se vytvořit mockup")
                return False
                
    except Exception as e:
        emit("super_robot", logging.ERROR, f"❌ Chyba při zpracování složky: {e}")
        return False

def automate_folder_processing(base_path):
    """Automaticky projde všechny podsložky a vytvoří mockupy.

    Skutečný průběh zpracování, žádné simulované menu.
    """
    total = 0
    processed = 0
    try:
        items = os.listdir(base_path)
        # Exclude Archive folder
        folders = sorted([item for item in items if os.path.isdir(os.path.join(base_path, item)) and item != "Archive"])

        if not folders:
            emit("super_robot", logging.WARNING, "  ⚠️  Žádné podsložky k zpracování")
            return {"processed": 0, "total": 0}

        emit("super_robot", logging.INFO, f"\n📂 Automatizace složky: {base_path}")
        emit("super_robot", logging.INFO, f"   Nalezeno {len(folders)} podsložek k zpracování.")

        total = len(folders)
        for i, folder in enumerate(folders, 1):
            folder_path = os.path.join(base_path, folder)
            emit("super_robot", logging.INFO, f"\n[{i}/{len(folders)}] 📂 Zpracovávám složku: {folder}")

            items = os.listdir(folder_path)
            image_files = sorted([item for item in items if os.path.isfile(os.path.join(folder_path, item))
                                 and item.lower().endswith(IMAGE_EXTENSIONS)])

            if not image_files:
                emit("super_robot", logging.WARNING, "  ⚠️  Složka neobsahuje žádné obrázky, přeskakuji.")
                continue

            source_images = [img for img in image_files if is_source_image(img)]
            if not source_images:
                emit("super_robot", logging.WARNING, "  ⚠️  Žádný zdrojový obrázek nenalezen, přeskakuji.")
                continue

            emit("super_robot", logging.INFO, f"   🖼️  Zdrojový obrázek: {source_images[0]}")
            if process_folder_automatically(folder_path):
                processed += 1

        emit("super_robot", logging.INFO, f"\n✨ Automatizace dokončena: zpracováno {processed}/{len(folders)} složek.")

        return {"processed": processed, "total": total}

    except Exception as e:
        emit("super_robot", logging.ERROR, f"❌ Chyba při automatizaci: {e}")
        return {"processed": processed, "total": total}

def browse_and_create_mockup():
    """Procházení složek a vytváření mockupu z vybraného obrázku"""
    emit("super_robot", logging.INFO, f"\n🔍 PROCHÁZENÍ SLOŽEK A VYTVÁŘENÍ MOCKUPU")
    emit("super_robot", logging.INFO, f"Výchozí složka: {ETSY_BROWSE_ROOT}")
    
    if not os.path.exists(ETSY_BROWSE_ROOT):
        emit("super_robot", logging.ERROR, f"❌ Složka neexistuje: {ETSY_BROWSE_ROOT}")
        return
    
    current_path = ETSY_BROWSE_ROOT
    
    while True:
        emit("super_robot", logging.INFO, f"\n📂 Aktuální cesta: {current_path}")
        emit("super_robot", logging.INFO, "="*60)
        
        try:
            items = os.listdir(current_path)
            
            # Rozděl na složky a soubory
            folders = sorted([item for item in items if os.path.isdir(os.path.join(current_path, item))])
            image_files = sorted([item for item in items if os.path.isfile(os.path.join(current_path, item)) 
                                 and item.lower().endswith(IMAGE_EXTENSIONS)])
            
            # Zobraz složky
            if folders:
                emit("super_robot", logging.INFO, "\n📁 SLOŽKY:")
                for i, folder in enumerate(folders, 1):
                    emit("super_robot", logging.INFO, f"  {i}. 📁 {folder}")
            
            # Zobraz obrázky
            if image_files:
                emit("super_robot", logging.INFO, "\n🖼️  OBRÁZKY:")
                folder_count = len(folders)
                for i, img in enumerate(image_files, folder_count + 1):
                    file_size = os.path.getsize(os.path.join(current_path, img))
                    size_mb = file_size / (1024 * 1024)
                    emit("super_robot", logging.INFO, f"  {i}. 🖼️  {img} ({size_mb:.2f} MB)")
            
            if not folders and not image_files:
                emit("super_robot", logging.WARNING, "⚠️  Složka je prázdná")
            
            emit("super_robot", logging.INFO, "\n" + "="*60)
            emit("super_robot", logging.INFO, "Volby:")
            emit("super_robot", logging.INFO, "  Zadej číslo pro výběr složky nebo obrázku")
            emit("super_robot", logging.INFO, "  '..' pro návrat o úroveň výš")
            emit("super_robot", logging.INFO, "  'g' pro výběr složky (nová volba)")
            emit("super_robot", logging.INFO, "  'q' pro ukončení")
            
            choice = input("\nTvá volba: ").strip()
            
            if choice.lower() == 'q':
                emit("super_robot", logging.INFO, "👋 Ukončuji...")
                break
            
            if choice.lower() == 'g':
                # Spustit automatizaci pro aktuální složku
                automate_folder_processing(current_path)
                
                # Po dokončení automatizace se vrátit zpět do browseru
                emit("super_robot", logging.INFO, f"\n📂 Návrat do prohlížeče složek...")
                continue
            
            if choice == '..':
                # Jdi o úroveň výš
                parent = os.path.dirname(current_path)
                if parent and os.path.exists(parent):
                    current_path = parent
                else:
                    emit("super_robot", logging.WARNING, "⚠️  Jsi již v kořenové složce")
                continue
            
            try:
                index = int(choice) - 1
                
                # Kontrola, zda je to složka
                if 0 <= index < len(folders):
                    selected_folder = folders[index]
                    current_path = os.path.join(current_path, selected_folder)
                
                # Kontrola, zda je to obrázek
                elif len(folders) <= index < len(folders) + len(image_files):
                    image_index = index - len(folders)
                    selected_image = image_files[image_index]
                    image_path = os.path.join(current_path, selected_image)
                    
                    emit("super_robot", logging.INFO, f"\n✅ Vybrán obrázek: {selected_image}")
                    emit("super_robot", logging.INFO, f"📍 Cesta: {image_path}")
                    
                    # Vytvoř mockup
                    emit("super_robot", logging.INFO, "\n🎨 Vytvářím mockup...")
                    mockup_path = create_mockup_for_image(image_path)
                    if mockup_path:
                        emit("super_robot", logging.INFO, f"\n✨ Mockup úspěšně vytvořen!")
                        emit("super_robot", logging.INFO, f"💾 Uložen do: {mockup_path}")
                    else:
                        emit("super_robot", logging.ERROR, f"\n❌ Nepodařilo se vytvořit mockup")
                    
                    # Zeptej se, zda pokračovat
                    cont = input("\nChceš vybrat další obrázek? (a/n): ").strip().lower()
                    if cont != 'a':
                        break
                
                else:
                    emit("super_robot", logging.ERROR, "❌ Neplatný výběr")
                    
            except ValueError:
                emit("super_robot", logging.ERROR, "❌ Zadej platné číslo, '..' , 'g' nebo 'q'")
                
        except PermissionError:
            emit("super_robot", logging.ERROR, f"❌ Nemáš oprávnění přistupovat k této složce")
            current_path = os.path.dirname(current_path)
        except Exception as e:
            emit("super_robot", logging.ERROR, f"❌ Chyba: {e}")
            break

# --- HLAVNÍ REŽIMY ---

BUNDLE_MOCKUP_NAMES = [
    ("01_Main_Thumbnail", "Obyčejný byt"),
    ("02_Bundle_Overview", "Střední třída"),
    ("03_Living_Room", "Luxusní sídlo"),
    ("04_Bedroom", "Obyčejný byt"),
    ("05_Office_Space", "Střední třída"),
    ("06_Detail_View", "Luxusní sídlo"),
    ("07_Size_Comparison", "Obyčejný byt"),
    ("08_Lifestyle", "Střední třída"),
]

SINGLE_MOCKUP_NAMES = [
    ("01_Main_Thumbnail", "Obyčejný byt"),
    ("02_Living_Room", "Střední třída"),
    ("03_Bedroom", "Luxusní sídlo"),
    ("04_Office", "Obyčejný byt"),
    ("05_Detail_Close", "Střední třída"),
    ("06_Size_Guide", "Luxusní sídlo"),
    ("07_Lifestyle_1", "Obyčejný byt"),
    ("08_Lifestyle_2", "Střední třída"),
]


# --- MOCKUPY SADY (B-7 přehledová koláž, B-9 hlášení selhání) ---

def make_mockups(images, names, marketing_dir, overview_caption=None):
    """Vyrobí sadu mockupů a vrátí (počet hotových, [názvy selhaných]).

    Každý mockup dostane jiný obraz (cyklicky) a jinou šablonu (bez opakování, dokud jsou k dispozici jiné).
    Je-li zadán `overview_caption`, je první obrázek sady přehledová koláž všech obrazů (hlavní obrázek
    listingu bundlu); když se koláž nepovede, použije se běžný mockup.
    """
    os.makedirs(marketing_dir, exist_ok=True)
    used, failed, done = set(), [], 0
    for index, (name, category) in enumerate(names):
        out_path = os.path.join(marketing_dir, f"{name}.jpg")
        ok = False
        if index == 0 and overview_caption:
            ok = create_bundle_overview(images, out_path, overview_caption)
        if not ok:
            ok = create_mockup(images[index % len(images)], out_path, category, used)
        if ok:
            done += 1
        else:
            failed.append(name)
    if failed:
        emit("super_robot", logging.WARNING, f"   ⚠️ Nevznikly mockupy ({len(failed)}/{len(names)}): {', '.join(failed)}. Listing bude mít méně obrázků.")
    return done, failed


def _bundle_price(trend):
    """Cena bundlu: doporučená z průzkumu (EUR), jinak výchozí z config.json."""
    price = mr.to_number(trend.get("recommended_price"))
    _ensure_project_config()
    return round(price, 2) if price and price > 0 else DEFAULT_PRICE_BUNDLE


def _bundle_seo(client, trend, image_count, metadata_dir):
    """SEO bundlu: texty dodané průzkumem se použijí; chybějící části doplní Groq (s počtem obrazů a reálnými klíčovými slovy).

    Když průzkum obsahuje kompletní titulek, popis i tagy, Groq se vůbec nevolá (bundle lze vytvořit i bez GROQ_API_KEY).
    """
    given = trend.get("seo") or {}
    title, description, tags = given.get("title", ""), given.get("description", ""), list(given.get("tags") or [])
    generated = {}
    if client and not (title and description and len(tags) >= 10):
        generated = generate_seo_text(client, dict(trend, recommended_image_count=image_count), metadata_dir) or {}
    tags = mr.merge_tags(tags or generated.get("tags") or [], trend.get("keywords") or [])
    return {"title": title or generated.get("title", ""), "description": description or generated.get("description", ""), "tags": tags}


def _fallback_tags(theme: str, keywords) -> list:
    """Tagy z tématu a klíčových slov, když Groq selže (B-10); obecné tagy jen jako doplnění."""
    words = [w for w in re.split(r"[^\w]+", theme or "", flags=re.UNICODE) if len(w) >= 3]
    tags = mr.merge_tags(words, list(keywords or []))
    if len(tags) < 5:
        tags = mr.merge_tags(tags, ["wall art", "printable", "digital download", "wall decor", "home decor"])
    return tags


def _research_summary(trend):
    """Stručná stopa průzkumu v listing_data.json (zobrazí se u produktu, odkud sada a cena pochází)."""
    if not trend.get("data_source"):
        return None
    keys = ("data_source", "confidence", "researched_at", "research_id", "recommended_image_count", "recommended_price",
            "price_range", "market", "rationale", "sources", "warnings", "notes")
    return {k: trend[k] for k in keys if k in trend}


def build_bundle(client, trend, prompts, progress=(10, 100)):
    """Jediná implementace sestavení bundlu (generování, tisky, mockupy, SEO, metadata).

    Args:
        client: Groq klient pro SEO texty (None = SEO se přeskočí a použijí se obecné texty).
        trend: {"bundle_theme", "visual_style", ...}
        prompts: seznam promptů (jeden obraz na prompt).
        progress: rozsah procent (od, do) pro hlášení průběhu.
    Returns:
        Cesta ke složce bundlu, nebo None, když se nevygeneroval žádný obraz. Při chybě nebo zrušení se
        rozpracovaná složka smaže (SKU se přesto spotřebuje, aby zůstalo unikátní).
    """
    import shutil

    lo, hi = progress

    def step(fraction, message):
        report(lo + (hi - lo) * fraction, message)

    theme = trend["bundle_theme"]
    total = len(prompts)
    sku = generate_sku("B")
    bundle_dir = create_product_folder(sku, theme)
    masters_dir = os.path.join(bundle_dir, "00_Masters")
    os.makedirs(masters_dir, exist_ok=True)
    old_print = os.path.join(bundle_dir, "01_Print_Files")
    print_dir = os.path.join(bundle_dir, "01_Print_Files_Ready")
    if os.path.exists(old_print):
        os.rename(old_print, print_dir)

    images = []
    try:
        emit("super_robot", logging.INFO, f"\n🖼️  Začínám produkci {total} Art Printů do: {bundle_dir}")
        warnings = []  # S-7 ořez + neúplnost + mockupy → listing_data.json
        ai_provenance = []  # evidence původu AI obrazů (bod 90) → listing_data.json
        for i, prompt in enumerate(prompts, 1):
            check_cancel()
            step(0.6 * (i - 1) / max(total, 1), f"Generuji obraz {i}/{total}")
            emit("super_robot", logging.INFO, f"\n--- Obraz {i}/{total} ---")
            img, provenance = generate_image(prompt, return_metadata=True)
            if not img:
                emit("super_robot", logging.WARNING, f"   ⚠️ Obraz {i}/{total} se nepodařilo vygenerovat, přeskakuji.")
                continue
            art_name = f"Art_{chr(65 + len(images))}"  # souvislé Art_A, Art_B, ... i při vynechaném obrazu
            master_path = os.path.join(masters_dir, f"{art_name}.png")
            img.save(master_path)
            if provenance:
                provenance = dict(provenance, file=f"00_Masters/{art_name}.png")
                write_provenance_sidecar(master_path, provenance)
                ai_provenance.append(provenance)
            images.append(img)
            art_print_dir = os.path.join(print_dir, art_name)
            os.makedirs(art_print_dir, exist_ok=True)
            warnings.extend(process_high_quality_print(img, art_print_dir, art_name) or [])

        if not images:
            emit("super_robot", logging.ERROR, "❌ Nepodařilo se vygenerovat žádný obrázek (zkontroluj POLLINATIONS_API_KEY a připojení) - bundle nebude dokončen.")
            shutil.rmtree(bundle_dir, ignore_errors=True)
            return None

        incomplete = len(images) < total
        if incomplete:
            warnings.append(f"Bundle je neúplný: vygenerováno {len(images)} z {total} obrazů.")
            emit("super_robot", logging.WARNING, f"⚠️ {warnings[-1]}")

        check_cancel()
        step(0.65, "Tvorba mockupů")
        emit("super_robot", logging.INFO, f"\n🎨 Tvorba prezentačních materiálů ({len(BUNDLE_MOCKUP_NAMES)} obrázků, první je přehled sady)...")
        _done, failed_mockups = make_mockups(images, BUNDLE_MOCKUP_NAMES, os.path.join(bundle_dir, "02_Marketing_Assets"),
                                             overview_caption=f"Set of {len(images)} Printable Wall Art")
        if failed_mockups:
            warnings.append("Nevznikly mockupy: " + ", ".join(failed_mockups))

        check_cancel()
        step(0.9, "SEO texty a metadata")
        metadata_dir = os.path.join(bundle_dir, "03_Metadata")
        seo = _bundle_seo(client, trend, len(images), metadata_dir)
        seo_complete = bool(seo.get("title") and seo.get("description") and len(seo.get("tags") or []) >= 10)
        tags = list(seo.get("tags") or [])
        if not seo_complete:
            tags = mr.merge_tags(tags, _fallback_tags(theme, trend.get("keywords")))  # B-10: doplnit z tématu
        listing_data = create_listing_data(
            sku=sku,
            title=seo.get("title") or f"{theme} Wall Art Bundle - Set of {len(images)} Printable Art"[:ETSY_TITLE_MAX],
            tags=tags,
            price=_bundle_price(trend),
            description=seo.get("description", ""),
        )
        listing_data["seo_generated"] = seo_complete
        if not seo_complete:
            warnings.append("SEO nebylo kompletně vygenerováno (selhalo Groq?) — před publikací zkontroluj titulek, popis a tagy.")
        summary = _research_summary(trend)
        if summary:
            listing_data["research"] = summary
            with open(os.path.join(metadata_dir, "market_research.json"), "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in trend.items() if k != "prompts"}, f, indent=2, ensure_ascii=False)
        if ai_provenance:
            listing_data["ai_provenance"] = ai_provenance
            with open(os.path.join(metadata_dir, "pollinations_evidence.json"), "w", encoding="utf-8") as f:
                json.dump(ai_provenance, f, indent=2, ensure_ascii=False)
        listing_data["images_generated"] = len(images)
        listing_data["images_planned"] = total
        if incomplete:
            listing_data["incomplete"] = True
        if warnings:
            listing_data["warnings"] = warnings
        with open(os.path.join(metadata_dir, "listing_data.json"), "w", encoding="utf-8") as f:
            json.dump(listing_data, f, indent=2, ensure_ascii=False)
    except BaseException:  # včetně zrušení úlohy: nenech ve skladu rozpracovaný bundle
        shutil.rmtree(bundle_dir, ignore_errors=True)
        raise

    emit("super_robot", logging.INFO, f"\n✨ Bundle {sku} dokončen v: {bundle_dir}")
    return bundle_dir


# --- DORUČENÍ BUNDLU PŘES ODKAZ (B-4): Etsy dovolí max. 5 souborů á 20 MB ---

def _pdf_text(value):
    """Text do PDF (Helvetica, Latin-1): odstraní diakritiku a escapuje závorky a zpětná lomítka."""
    import unicodedata
    folded = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    return folded.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_link_pdf(path, title, url, notes=()):
    """Zapíše jednostránkové PDF s klikací adresou ke stažení (PDF se sestaví ručně, bez dalších závislostí)."""
    if not re.match(r"^https?://\S+$", url or ""):
        raise ValueError("Odkaz ke stažení musí začínat http:// nebo https:// a nesmí obsahovat mezery.")
    ops = [f"BT /F1 22 Tf 60 770 Td ({_pdf_text(title)}) Tj ET"]
    y = 730
    for note in notes:
        ops.append(f"BT /F1 12 Tf 60 {y} Td ({_pdf_text(note)}) Tj ET")
        y -= 18
    y -= 14
    top = y + 14
    for start in range(0, len(url), 75):
        ops.append(f"BT /F1 11 Tf 60 {y} Td 0 0 0.8 rg ({_pdf_text(url[start:start + 75])}) Tj ET")
        y -= 15
    bottom = y + 8
    stream = "\n".join(ops)
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> "
        "/Contents 5 0 R /Annots [6 0 R] >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        f"<< /Type /Annot /Subtype /Link /Rect [55 {bottom} 545 {top}] /Border [0 0 0] "
        f"/A << /S /URI /URI ({_pdf_text(url)}) >> >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("latin-1")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode("latin-1")
    with open(path, "wb") as f:
        f.write(out)


def _find_print_files(product_dir):
    """Vrátí (složka s tiskovými soubory, seřazený seznam [(cesta, velikost)]) nebo (None, [])."""
    for name in ("01_Print_Files_Ready", "01_Print_Files"):
        candidate = os.path.join(product_dir, name)
        if os.path.isdir(candidate):
            files = []
            for root, _dirs, names in os.walk(candidate):
                for n in sorted(names):
                    if n.lower().endswith(('.jpg', '.jpeg', '.png', '.pdf')):
                        full = os.path.join(root, n)
                        files.append((full, os.path.getsize(full)))
            return candidate, sorted(files)
    return None, []


def _read_listing_data(product_dir):
    try:
        with open(os.path.join(product_dir, "03_Metadata", "listing_data.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get_download_url(product_dir):
    """Odkaz na plnou kvalitu (Drive/Dropbox), který uživatel uložil k bundlu; prázdný řetězec, když chybí."""
    return str((_read_listing_data(product_dir).get("delivery") or {}).get("download_url", "")).strip()


def prepare_download_archive(product_dir):
    """Zabalí všechny tiskové soubory v plné kvalitě do jednoho ZIPu (04_Delivery/<sku>_Full_Print_Files.zip).

    Tento ZIP uživatel nahraje na externí úložiště (Drive, Dropbox) a odkaz uloží u produktu.
    """
    sku = _read_listing_data(product_dir).get("sku") or os.path.basename(product_dir).split("_")[0]
    src_dir, files = _find_print_files(product_dir)
    if not files:
        emit("super_robot", logging.ERROR, "❌ Ve složce produktu nejsou žádné tiskové soubory.")
        return None
    report(10, f"Balím {len(files)} souborů do ZIPu")
    out_dir = os.path.join(product_dir, "04_Delivery")
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, f"{sku}_Full_Print_Files.zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:  # JPEG je již komprimovaný
        for index, (full, _size) in enumerate(files, 1):
            check_cancel()
            zf.write(full, arcname=os.path.relpath(full, src_dir))
            report(10 + 85 * index / len(files), f"Balím soubor {index}/{len(files)}")
    size_mb = os.path.getsize(zip_path) / 1024 / 1024
    emit("super_robot", logging.INFO, f"📦 Hotovo: {zip_path} ({size_mb:.0f} MB). Nahraj ho na Drive/Dropbox a vlož odkaz u produktu ve Skladu.")
    report(100, "Hotovo")
    return zip_path


def build_external_delivery(product_dir, sku):
    """Doručení přes odkaz: vytvoří PDF s odkazem ke stažení plné kvality (jediný soubor pro Etsy).

    Returns:
        [cesta k PDF], nebo None, když u produktu chybí platný odkaz.
    """
    url = get_download_url(product_dir)
    if not url:
        emit("super_robot", logging.ERROR, "❌ Bundle se nevejde do limitu Etsy (5 souborů x 20 MB) a doručuje se přes odkaz, ale u produktu chybí "
              "odkaz ke stažení. Připrav ZIP (tlačítko u produktu), nahraj ho na Drive/Dropbox a vlož odkaz.")
        return None
    out_dir = os.path.join(product_dir, "04_Delivery")
    os.makedirs(out_dir, exist_ok=True)
    pdf_path = os.path.join(out_dir, f"{sku}_Download_Your_Files.pdf")
    try:
        write_link_pdf(pdf_path, "Your printable wall art files", url, notes=(
            "Thank you for your purchase!",
            "Click the link below to download all print files in full quality (300 DPI).",
            "If the link does not open, copy it into your browser.",
        ))
    except ValueError as e:
        emit("super_robot", logging.ERROR, f"❌ {e}")
        return None
    emit("super_robot", logging.INFO, f"📄 Připraveno PDF s odkazem ke stažení: {pdf_path}")
    return [pdf_path]


# --- SOLO: SEO z tématu (S-5) a archivace zdroje (S-6) ---

def load_topics():
    """Téma/klíčová slova k obrázkům ve frontě: {relativní cesta s '/': text}."""
    try:
        with open(TOPICS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save_topics(topics):
    os.makedirs(os.path.dirname(TOPICS_PATH), exist_ok=True)
    tmp = TOPICS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(topics, f, indent=2, ensure_ascii=False)
    os.replace(tmp, TOPICS_PATH)


def generate_solo_seo(client, title_hint, topic):
    """Titulek, popis a až 13 tagů pro jeden obraz z jeho názvu a tématu/klíčových slov (bez vision modelu).

    Returns:
        {"title", "description", "tags"} (viz parse_seo_text) nebo None.
    """
    prompt = (
        "Write Etsy Listing Info for ONE printable wall art print (instant digital download).\n"
        f"Artwork name: {title_hint}\n"
        f"Subject / keywords from the seller: {topic.strip() or '(none - rely only on the artwork name)'}\n"
        "Use only what the name and keywords say; do not invent details about the image.\n"
        "Output Structure:\n"
        "TITLE: (SEO friendly, plain text, max 140 characters, no emojis)\n"
        "DESCRIPTION: (Sales copy, plain text, 100-200 words, mention instant digital download and the included "
        "print sizes; do NOT mention AI)\n"
        "TAGS: (13 tags comma separated, each max 20 characters)\n"
    )
    seo = parse_seo_text(groq_complete(client, prompt))
    return seo if (seo["title"] or seo["description"] or seo["tags"]) else None


def archive_queue_file(rel_path):
    """Přesune jeden zdrojový obrázek z fronty do 03_Archive/RRRR_MM.

    Podsložky se zploští (Batch__x.png). Cesta musí zůstat uvnitř
    fronty (bod 99): ``../`` ani absolutní cesta se odmítne a soubor
    mimo frontu se nedotkne.
    """
    import shutil
    src_path = resolve_inside_root(SOLO_INPUT_DIR, rel_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Soubor ve frontě neexistuje: {rel_path}")
    target_dir = os.path.join(ARCHIVE_ROOT_DIR, datetime.now().strftime("%Y_%m"))
    os.makedirs(target_dir, exist_ok=True)
    from pathlib import Path as _Path
    relative = src_path.relative_to(_Path(SOLO_INPUT_DIR).resolve())
    flat = "__".join(
        sanitize_filename_component(part, fallback="soubor", max_length=120)
        if "." not in part else
        sanitize_filename_component(part.rsplit(".", 1)[0], fallback="soubor",
                                    max_length=120)
        + "." + sanitize_filename_component(part.rsplit(".", 1)[1],
                                            fallback="bin", max_length=16)
        for part in relative.parts)
    dst = str(resolve_inside_root(target_dir, flat))
    if os.path.exists(dst):
        base, ext = os.path.splitext(dst)
        dst = f"{base}_{datetime.now().strftime('%H%M%S')}{ext}"
    shutil.move(str(src_path), dst)  # funguje i mezi souborovými systémy (os.rename ne)
    return dst


def _remove_empty_queue_dirs():
    """Smaže prázdné podsložky (Batch_*) ve frontě."""
    for entry in os.listdir(SOLO_INPUT_DIR):
        sub = os.path.join(SOLO_INPUT_DIR, entry)
        if os.path.isdir(sub) and not os.listdir(sub):
            os.rmdir(sub)


ETSY_TAXONOMY_PATH = ["Art & Collectibles", "Prints", "Digital Prints"]
ETSY_MAX_FILES = 5


def _find_node_by_name(nodes, name):
    """Hledá do hloubky uzel taxonomie podle názvu (case-insensitive)."""
    for node in nodes or []:
        if str(node.get("name", "")).lower() == name.lower():
            return node
        found = _find_node_by_name(node.get("children"), name)
        if found:
            return found
    return None


def resolve_taxonomy_id(client):
    """Zjistí taxonomy_id pro digitální tisky: ENV ETSY_TAXONOMY_ID > cesta v taxonomii > hledání názvu."""
    env_value = os.getenv("ETSY_TAXONOMY_ID", "").strip()
    if env_value.isdigit():
        return int(env_value)
    tax_id = client.find_taxonomy_id(ETSY_TAXONOMY_PATH)
    if tax_id:
        return tax_id
    node = _find_node_by_name(client.get_taxonomy_nodes(), ETSY_TAXONOMY_PATH[-1])
    return node.get("id") if node else None


def build_listing_payload(data: dict, taxonomy_id: int) -> dict:
    _ensure_project_config()
    """Sestaví payload pro createDraftListing (titulek max 140, max 13 tagů, AI disclosure v popisu)."""
    title = _truncate_title(data.get("title") or "Digital Printable Wall Art")
    description = (data.get("description_generated") or "").strip() or "Digital printable wall art. Instant download."
    if AI_DISCLOSURE_TEXT.strip() not in description:
        description += AI_DISCLOSURE_TEXT

    tags = []
    for raw in data.get("seo_tags", []):
        tag = str(raw).strip()[:20]
        if tag and tag.lower() not in [t.lower() for t in tags]:
            tags.append(tag)
    tags = tags[:13]

    return {
        "quantity": 999,
        "title": title,
        "description": description,
        "price": data.get("pricing", {}).get("amount", DEFAULT_PRICE_SINGLE),
        "who_made": WhoMade.I_DID.value,
        "when_made": WhenMade.YEARS_2020_2026.value,
        "taxonomy_id": taxonomy_id,
        "type": ListingType.DOWNLOAD.value,
        "is_supply": "false",
        "tags": ",".join(tags),
    }


def build_delivery_zips(product_dir: str, sku: str):
    """Zabalí tiskové soubory do ZIPů pro Etsy (max 5 souborů á 20 MB) do 04_Delivery/.

    Returns:
        Seznam cest k ZIPům, nebo None pokud se soubory do limitů Etsy nevejdou / chybí.
    """
    src_dir = None
    for name in ("01_Print_Files_Ready", "01_Print_Files"):
        candidate = os.path.join(product_dir, name)
        if os.path.isdir(candidate):
            src_dir = candidate
            break
    if not src_dir:
        emit("super_robot", logging.ERROR, "❌ Nenalezena složka s tiskovými soubory (01_Print_Files / 01_Print_Files_Ready).")
        return None

    files = []
    for root, _dirs, names in os.walk(src_dir):
        for n in sorted(names):
            if n.lower().endswith(('.jpg', '.jpeg', '.png', '.pdf')):
                full = os.path.join(root, n)
                files.append((full, os.path.getsize(full)))
    files.sort(key=lambda item: item[0])
    if not files:
        emit("super_robot", logging.ERROR, f"❌ Ve složce {src_dir} nejsou žádné tiskové soubory.")
        return None

    limit = int(MAX_ZIP_BYTES)
    parts, current, current_size = [], [], 0
    for full, size in files:
        if size > limit:
            emit("super_robot", logging.ERROR, f"❌ Soubor {os.path.basename(full)} ({size / 1024 / 1024:.1f} MB) se nevejde do limitu Etsy (20 MB).")
            return None
        if current and current_size + size > limit:
            parts.append(current)
            current, current_size = [], 0
        current.append((full, size))
        current_size += size
    if current:
        parts.append(current)

    if len(parts) > ETSY_MAX_FILES:
        total_mb = sum(s for _f, s in files) / 1024 / 1024
        emit("super_robot", logging.ERROR, f"❌ Tiskové soubory mají {total_mb:.0f} MB a vyžadovaly by {len(parts)} ZIPů; Etsy povoluje max. "
              f"{ETSY_MAX_FILES} souborů á 20 MB. Sniž počet/velikost tiskových souborů nebo doručuj přes odkaz.")
        return None

    out_dir = os.path.join(product_dir, "04_Delivery")
    os.makedirs(out_dir, exist_ok=True)
    for old in os.listdir(out_dir):
        if old.lower().endswith(".zip"):
            os.remove(os.path.join(out_dir, old))

    zip_paths = []
    for idx, group in enumerate(parts, 1):
        suffix = "" if len(parts) == 1 else f"_Part{idx}"
        zip_path = os.path.join(out_dir, f"{sku}_Print_Files{suffix}.zip")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:  # JPEG je již komprimovaný
            for full, _size in group:
                zf.write(full, arcname=os.path.relpath(full, src_dir))
        zip_paths.append(zip_path)
    emit("super_robot", logging.INFO, f"📦 Připraveno {len(zip_paths)} ZIP(ů) k doručení ({len(files)} souborů).")
    return zip_paths


def _record_listing_state(sku, listing_id, state) -> None:
    """Centrální evidence nasazených listingů (SKU -> listing_id, stav) proti duplicitám (P4)."""
    if not sku or not listing_id:
        return
    registry_path = os.path.join(DATA_DIR, "listing_registry.json")
    try:
        os.makedirs(os.path.dirname(registry_path), exist_ok=True)
        try:
            with open(registry_path, "r", encoding="utf-8") as f:
                registry = json.load(f)
        except (OSError, ValueError):
            registry = {}
        entries = registry.get("listings", {}) if isinstance(registry, dict) else {}
        entries[str(sku)] = {"listing_id": listing_id, "state": state,
                             "updated": datetime.now().isoformat(timespec="seconds")}
        registry["listings"] = entries
        tmp = registry_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2, ensure_ascii=False)
        os.replace(tmp, registry_path)
    except OSError as e:
        emit("super_robot", logging.WARNING, f"   ⚠️ Evidenci listingů se nepodařilo uložit ({e}).")


def registry_listing_id(sku) -> object:
    """listing_id z centrálního registru podle SKU (ochrana proti duplicitě)."""
    if not sku:
        return None
    try:
        with open(os.path.join(DATA_DIR, "listing_registry.json"), "r", encoding="utf-8") as f:
            registry = json.load(f)
    except (OSError, ValueError):
        return None
    entry = (registry.get("listings") or {}).get(str(sku)) if isinstance(registry, dict) else None
    return entry.get("listing_id") if isinstance(entry, dict) else None


def db_listing_id(sku) -> object:
    """listing_id z databáze řídicí vrstvy podle SKU (ochrana proti duplicitě).

    I neověřená vazba z importu metadat blokuje nahrání. Existující,
    ale nečitelná databáze vrací sentinel "db_error" – volající má
    nahrání zablokovat, protože vazbu nelze ověřit.
    """
    if not sku:
        return None
    try:
        from manager import listing_links

        link = listing_links.lookup_db_link(sku=str(sku))
    except Exception:  # noqa: BLE001 - bez DB vazbu drží metadata/registr
        return None
    if link and link.get("db_error"):
        return "db_error"
    return link.get("etsy_listing_id") if link else None


def _sync_etsy_state_db(sku, listing_id, state, files_uploaded) -> None:
    """Best-effort synchronizace stavu/files_uploaded do DB (body 96/103)."""
    if not sku:
        return
    try:
        from manager import backup as _backup, db as _db
        db_path = _backup.manager_db_path()
        if not db_path.is_file() or db_path.stat().st_size == 0:
            return
        _db.migrate(db_path)
        conn = _db.connect(db_path)
        try:
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(listings)")}
            if "files_uploaded" in columns:
                conn.execute(
                    "UPDATE listings SET state = ?, files_uploaded = ?, "
                    "updated_at = datetime('now') WHERE product_id = "
                    "(SELECT id FROM products WHERE sku = ?)",
                    (state, 1 if files_uploaded else 0, str(sku)))
            else:
                conn.execute(
                    "UPDATE listings SET state = ?, "
                    "updated_at = datetime('now') WHERE product_id = "
                    "(SELECT id FROM products WHERE sku = ?)",
                    (state, str(sku)))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - metadata/registr drží vazbu
        emit("super_robot", logging.WARNING,
             f"   ⚠️ Stav listingu se nepodařilo zapsat do databáze ({exc}).")


def _save_etsy_state(metadata_path: str, data: dict, listing_id, state: str,
                     files_uploaded: bool, needs_completion: bool = False) -> bool:
    """Atomicky zapíše stav na Etsy; False = vazba se neuložila (draft přesto existuje).

    needs_completion=True označí draft k ručnímu dokončení (bod 97:
    selhaný obrázek/soubor), aby nevypadal jako hotový.
    """
    data["etsy"] = {"listing_id": listing_id, "state": state,
                    "files_uploaded": files_uploaded}
    if needs_completion:
        data["etsy"]["needs_completion"] = True
    _record_listing_state(data.get("sku"), listing_id, state)
    _sync_etsy_state_db(data.get("sku"), listing_id, state, files_uploaded)
    try:
        tmp = metadata_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, metadata_path)
        return True
    except OSError as e:
        emit("super_robot", logging.ERROR, f"   ❌ Stav listingu se nepodařilo uložit do {metadata_path}: {e}")
        return False


def activate_etsy_listing(product_dir: str) -> bool:
    """Zveřejní (state=active) dříve nahraný draft - jen pokud jsou nahrané digitální soubory."""
    if not EtsyClient:
        emit("super_robot", logging.ERROR, "❌ Chyba: Modul etsy_api není dostupný.")
        return False
    metadata_path = os.path.join(product_dir, "03_Metadata", "listing_data.json")
    try:
        with open(metadata_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        emit("super_robot", logging.ERROR, f"❌ Metadata nelze načíst: {e}")
        return False

    etsy_state = data.get("etsy") or {}
    listing_id = etsy_state.get("listing_id")
    if not listing_id:
        emit("super_robot", logging.ERROR, "❌ Produkt nemá draft na Etsy - nejdřív ho nahraj.")
        return False
    if etsy_state.get("state") == "active":
        emit("super_robot", logging.INFO, f"ℹ️ Listing {listing_id} je již zveřejněn.")
        return True
    if not etsy_state.get("files_uploaded"):
        emit("super_robot", logging.ERROR, "❌ Digitální soubory nejsou nahrané - zveřejnění by vytvořilo nedoručivý listing.")
        return False
    # Ověřená vazba (bod 103, stejná cesta jako GUI): neověřené ID
    # z metadat se neaktivuje, dokud ho synchronizace nepotvrdí.
    sku = data.get("sku") or os.path.basename(
        os.path.normpath(product_dir)).split("_")[0]
    try:
        from manager import listing_links
        link = listing_links.lookup_db_link(sku=str(sku))
    except Exception:  # noqa: BLE001 - bez DB rozhodne brána v etsy_api
        link = None
    if link and link.get("db_error"):
        emit("super_robot", logging.ERROR,
             "❌ Databázi řídicí vrstvy nelze přečíst, vazbu na Etsy "
             "nelze ověřit - zveřejnění zablokováno.")
        return False
    if link and link.get("etsy_listing_id") is not None:
        if str(link["etsy_listing_id"]) != str(listing_id):
            emit("super_robot", logging.ERROR,
                 f"❌ Metadata drží listing {listing_id}, databáze "
                 f"{link['etsy_listing_id']} - zveřejnění zablokováno, "
                 "nejdřív srovnej evidenci synchronizací.")
            return False
        if not link.get("verified"):
            emit("super_robot", logging.ERROR,
                 "❌ Vazba na Etsy není ověřená synchronizací/API "
                 "(jen tvrzení metadat) - nejdřív spusť synchronizaci "
                 "s Etsy, pak zveřejňuj.")
            return False
    try:
        client = EtsyClient.from_env()
    except RuntimeError as e:
        emit("super_robot", logging.ERROR, f"❌ Etsy autorizace: {e}")
        return False
    if client.update_listing_state(listing_id, ListingState.ACTIVE.value):
        _save_etsy_state(metadata_path, data, listing_id, "active", True)
        return True
    return False


def offer_publish_cli(product_dir: str, sku: str) -> None:
    """CLI dialog: nahrát draft na Etsy a poté (odděleně potvrzené) zveřejnit."""
    choice = input(f"\n❓ Chceš tento produkt ({sku}) nahrát na Etsy jako draft? (y/n): ").strip().lower()
    if choice != 'y':
        return
    if not publish_to_etsy(product_dir):
        return
    choice = input(f"\n❓ Zveřejnit listing {sku} (Etsy účtuje poplatek za zveřejnění)? Zkontroluj draft v Etsy. (y/n): ").strip().lower()
    if choice == 'y':
        activate_etsy_listing(product_dir)


def validate_draft_metadata(data: dict, product_dir: str) -> list:
    """Validace metadat před vytvořením draftu (bod 97).

    Vrací seznam českých problémů; prázdný = smí se pokračovat.
    Incomplete bundle, neplatné SKU/cena/titulek/tagy a chybějící
    mockup obrázky zastaví nahrání dřív, než draft vůbec vznikne.
    """
    problems = []
    sku = str(data.get("sku") or "").strip()
    if not re.fullmatch(r"SP-\d{6}-\d{2}-[SB]", sku):
        problems.append(
            f"SKU {sku!r} nemá platný formát SP-RRMMDD-ČČ-S/B")
    if data.get("incomplete"):
        problems.append(
            "bundle je označen jako neúplný (méně obrazů, než bylo "
            "plánováno) - draft se nevytváří, nejdřív produkt dokonči")
    title = str(data.get("title") or "").strip()
    if not title:
        problems.append("chybí titulek listingu")
    elif len(title) > 140:
        problems.append(f"titulek má {len(title)} znaků, max. je 140")
    tags = data.get("seo_tags") or data.get("tags") or []
    if isinstance(tags, str):
        tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
    if not tags:
        problems.append("chybí tagy (SEO)")
    elif len(tags) > 13:
        problems.append(f"tagů je {len(tags)}, max. je 13")
    elif any(len(str(tag)) > 20 for tag in tags):
        problems.append("některý tag má víc než 20 znaků")
    pricing = data.get("pricing") or {}
    if pricing.get("amount") is not None:
        try:
            price = float(pricing["amount"])
        except (TypeError, ValueError):
            problems.append(f"cena není číslo: {pricing['amount']!r}")
        else:
            if price != price or price in (float("inf"), float("-inf")) \
                    or price < 0.2:
                problems.append(f"cena musí být alespoň 0.20 (zadáno {price})")
    marketing_dir = os.path.join(product_dir, "02_Marketing_Assets")
    images = []
    if os.path.isdir(marketing_dir):
        images = [f for f in os.listdir(marketing_dir)
                  if f.lower().endswith((".jpg", ".jpeg"))]
    if not images:
        problems.append(
            "produkt nemá žádné mockup obrázky (02_Marketing_Assets)")
    return problems


def publish_to_etsy(product_dir):
    """Nahraje produkt (draft) na Etsy na základě dat ve složce produktu.

    Úspěch (True) hlásí jen s aspoň jedním obrázkem a všemi
    úspěšnými uploady souborů i obrázků (bod 97); jinak draft
    označí needs_completion a vrátí False.
    """
    if not EtsyClient:
        emit("super_robot", logging.ERROR, "❌ Chyba: Modul etsy_api není dostupný.")
        return False

    if not ETSY_SHOP_ID:  # ETSY_API_KEY může být i jen v oauth/.env (kontroluje EtsyClient.from_env)
        emit("super_robot", logging.WARNING, "⚠️ Chybí ETSY_API_KEY nebo ETSY_SHOP_ID v .env souboru.")
        return False

    metadata_path = os.path.join(product_dir, "03_Metadata", "listing_data.json")
    if not os.path.exists(metadata_path):
        emit("super_robot", logging.ERROR, f"❌ Metadata nenalezena: {metadata_path}")
        return False

    with open(metadata_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    emit("super_robot", logging.INFO, f"\n📤 NAHRÁVÁNÍ NA ETSY: {data.get('title')}")
    problems = validate_draft_metadata(data, product_dir)
    if problems:
        for problem in problems:
            emit("super_robot", logging.ERROR, f"❌ {problem}")
        emit("super_robot", logging.ERROR,
             "Nahrání draftu zastaveno validací metadat; na Etsy nic nevzniklo.")
        return False

    # 1. Příprava dat pro listing
    existing_id = (data.get("etsy") or {}).get("listing_id") or registry_listing_id(data.get("sku")) \
        or db_listing_id(data.get("sku"))
    if existing_id == "db_error":
        emit("super_robot", logging.WARNING, "⚠️ Databázi řídicí vrstvy nelze přečíst, takže nelze "
              "ověřit, zda produkt už nemá vazbu na Etsy - nahrání zablokováno.")
        return False
    if existing_id:
        emit("super_robot", logging.WARNING, f"⚠️ Produkt už má evidovanou vazbu na Etsy (listing_id {existing_id}, "
              "metadata/registr/databáze; i neověřená vazba blokuje) - duplicitní nahrání zablokováno. "
              f"Ověř draft na Etsy; pro nový pokus smaž draft na Etsy a klíč 'etsy' v {metadata_path}.")
        return False

    try:
        # Tokeny se načítají z oauth/etsy_tokens.json a automaticky se obnovují
        client = EtsyClient.from_env()
    except RuntimeError as e:
        emit("super_robot", logging.ERROR, f"❌ Etsy autorizace: {e}")
        return False

    report(5, "Zjišťuji kategorii na Etsy")
    taxonomy_id = resolve_taxonomy_id(client)
    if not taxonomy_id:
        emit("super_robot", logging.ERROR, "❌ Nepodařilo se zjistit taxonomy_id (kategorii). Nastav ETSY_TAXONOMY_ID v .env.")
        return False

    # Digitální soubory připravíme předem - když se nevejdou do limitů Etsy, nevytváříme zbytečný draft
    report(15, "Připravuji ZIP soubory")
    sku_value = data.get("sku", "product")
    if sku_value.endswith("-B"):  # bundle se do limitu Etsy nevejde: kupující dostane PDF s odkazem na plné soubory
        delivery_files = build_external_delivery(product_dir, sku_value)
    else:
        delivery_files = build_delivery_zips(product_dir, sku_value)
    if not delivery_files:
        return False

    listing_payload = build_listing_payload(data, taxonomy_id)

    # 2. Vytvoření listingu
    report(35, "Vytvářím draft na Etsy")
    listing_id = client.create_listing(listing_payload, sku=data.get("sku"))
    if not listing_id:
        return False
    if not _save_etsy_state(metadata_path, data, listing_id, "draft", False,
                            needs_completion=True):
        emit("super_robot", logging.ERROR, f"❌ Draft {listing_id} na Etsy vznikl, ale lokální vazbu se "
             "nepodařilo uložit. NENAHRÁVEJ produkt znovu (vznikla by duplicita); vazbu obnov ručně "
             f"z data/listing_registry.json do {metadata_path}.")
        return False

    # 2b. Digitální soubory (to, co kupující dostane po nákupu)
    files_ok = True
    report(45, "Nahrávám digitální soubory")
    for i, zip_path in enumerate(delivery_files, 1):
        if not client.upload_listing_file(listing_id, zip_path, rank=i, sku=data.get("sku")):
            files_ok = False
    _save_etsy_state(metadata_path, data, listing_id, "draft", files_ok,
                     needs_completion=not files_ok)

    # 3. Nahrání obrázků z 02_Marketing_Assets
    marketing_dir = os.path.join(product_dir, "02_Marketing_Assets")
    images = sorted([f for f in os.listdir(marketing_dir)
                     if f.lower().endswith(('.jpg', '.jpeg'))]) \
        if os.path.isdir(marketing_dir) else []
    images_ok = 0
    emit("super_robot", logging.INFO, f"🖼️ Nahrávám {len(images)} obrázků k listingu {listing_id}...")
    for i, img_name in enumerate(images, 1):
        report(70 + 28 * i / max(len(images), 1), f"Nahrávám obrázek {i}/{len(images)}")
        img_path = os.path.join(marketing_dir, img_name)
        if client.upload_listing_image(listing_id, img_path, rank=i, sku=data.get("sku")):
            images_ok += 1

    if not files_ok or images_ok < 1 or images_ok < len(images):
        _save_etsy_state(metadata_path, data, listing_id, "draft", files_ok,
                         needs_completion=True)
        emit("super_robot", logging.WARNING,
             f"⚠️ Draft {listing_id} vznikl, ale není kompletní "
             f"(digitální soubory: {'OK' if files_ok else 'SELHALY'}, "
             f"obrázky {images_ok}/{len(images)}) - je označen "
             "needs_completion, NEZVEŘEJŇUJ ho; dokonči ho ručně na "
             "Etsy nebo ho smaž.")
        return False

    _save_etsy_state(metadata_path, data, listing_id, "draft", True)
    emit("super_robot", logging.INFO, f"✅ Produkt {data.get('sku')} byl úspěšně nahrán na Etsy jako draft (listing_id {listing_id}).")
    return True

def run_generation_mode(theme=None, interactive=True, research=None):
    """Vygeneruje Bundle podle průzkumu trhu (počet obrazů, cena, styl, SEO).

    Args:
        theme: vlastní téma (průzkum změří jen ho); bez něj se vybere nejlepší nika.
        research: hotový normalizovaný průzkum (uložený nebo importovaný z AI) - průzkum se pak nespouští.
    """
    emit("super_robot", logging.INFO, f"\n🚀 SPUŠTĚNÍ AUTOMATICKÉHO GENERÁTORU {datetime.now().strftime('%H:%M')}")
    if not GROQ_API_KEY and research is None:
        emit("super_robot", logging.ERROR, "❌ Chybí GROQ_API_KEY v .env souboru - generátor nelze spustit.")
        return False
    client = make_groq_client() if GROQ_API_KEY else None

    ensure_dirs()
    report(3, "Průzkum trhu")
    if research is not None:
        trend = research
        emit("super_robot", logging.INFO, f"📋 Používám hotový průzkum: {mr.summary_line(trend)}")
    else:
        trend = market_research(client, theme=theme)
        emit("super_robot", logging.INFO, f"📊 Výsledek průzkumu: {mr.summary_line(trend)}")
    for warning in trend.get("warnings") or []:
        emit("super_robot", logging.WARNING, f"   ⚠️ {warning}")
    check_cancel()

    report(8, "Návrh promptů")
    try:
        prompts = resolve_prompts(client, trend)
    except Exception as e:  # noqa: BLE001 - bez promptů by se plýtvalo kredity na 5 stejných obrazů
        emit("super_robot", logging.ERROR, f"❌ Generování zastaveno: nelze získat prompty od Groq ({e}).")
        return False
    check_cancel()

    bundle_dir = build_bundle(client, trend, prompts, progress=(10, 100))
    if not bundle_dir:
        return False
    report(100, "Hotovo")

    # Dotaz na nahrání na Etsy
    if EtsyClient and interactive:
        offer_publish_cli(bundle_dir, os.path.basename(bundle_dir).split("_")[0])
    return bundle_dir

def run_solo_mode(interactive=True, only_files=None):
    """Zpracuje obrázky z 00_Input_Queue/_To_Edit/ a vytvoří Singles produkty.

    only_files (V-11): volitelný seznam relativních cest — zpracují se jen tyto soubory
    v uvedeném pořadí (neznámé cesty se přeskočí); None = celá fronta.
    """
    emit("super_robot", logging.INFO, f"\n🛠️ SPUŠTĚNÍ SOLO ÚPRAV")
    ensure_dirs()
    _ensure_project_config()
    emit("super_robot", logging.INFO, f"Hledám obrázky ve složce: {SOLO_INPUT_DIR}")
    
    # Zajistit existenci vstupní složky
    if not os.path.exists(SOLO_INPUT_DIR):
        emit("super_robot", logging.ERROR, f"❌ Složka '_To_Edit' neexistuje! Vytvářím ji...")
        os.makedirs(SOLO_INPUT_DIR, exist_ok=True)
        emit("super_robot", logging.INFO, "📁 Složka vytvořena. Vložte do ní obrázky a spusťte skript znovu.")
        return
        
    # Obrázky i z podsložek (např. Batch_* z generování ze seznamu)
    files = sorted(
        os.path.relpath(os.path.join(root, name), SOLO_INPUT_DIR)
        for root, _dirs, names in os.walk(SOLO_INPUT_DIR)
        for name in names
        if name.lower().endswith(('.png', '.jpg', '.jpeg'))
    )

    if only_files is not None:
        allowed = set(files)
        files = [rel for rel in dict.fromkeys(str(f).replace("\\", "/") for f in only_files) if rel in allowed]

    if not files:
        emit("super_robot", logging.WARNING, "⚠️ Ve složce nejsou žádné obrázky.")
        return {"ok": 0, "failed": 0}
        
    emit("super_robot", logging.INFO, f"Nalezeno {len(files)} obrázků ke zpracování.")
    ok_count = failed_count = 0
    client = None
    if GROQ_API_KEY:
        try:
            client = make_groq_client()
        except Exception as e:  # noqa: BLE001
            emit("super_robot", logging.ERROR, f"   ⚠️ Groq klient nelze vytvořit ({e}) - SEO texty se nevygenerují.")
    else:
        emit("super_robot", logging.WARNING, "   ⚠️ Chybí GROQ_API_KEY - SEO texty se nevygenerují, použije se obecný titulek a tagy.")
    topics = load_topics()

    for file_index, filename in enumerate(files):
        check_cancel()
        slot = 100.0 / len(files)
        base = 100.0 * file_index / len(files)  # S-8: průběh i po krocích uvnitř souboru

        def _step(fraction, message):
            report(base + slot * fraction, f"{filename}: {message}")

        report(base, f"Zpracovávám {filename} ({file_index + 1}/{len(files)})")
        emit("super_robot", logging.INFO, f"\n--- Zpracovávám: {filename} ---")
        file_path = os.path.join(SOLO_INPUT_DIR, filename)
        base_name = os.path.splitext(os.path.basename(filename))[0]
        safe_name = _ascii_slug(base_name) or "Image"
        product_dir = None
        topic_key = filename.replace(os.sep, "/")
        
        try:
            with Image.open(file_path) as img:
                img = ImageOps.exif_transpose(img)  # fotky z telefonu: respektovat orientaci z EXIF
                if min(img.size) < 1500:
                    emit("super_robot", logging.WARNING, f"   ⚠️ Nízké rozlišení {img.size[0]}x{img.size[1]} px - velké tiskové formáty budou rozmazané.")
                # 1. Generování SKU pro Single produkt
                sku = generate_sku("S")
                product_dir = create_product_folder(sku, safe_name)
                
                # 2. Uložit Master Source (záloha originálu)
                master_path = os.path.join(product_dir, "00_Master_Source.png")
                img.save(master_path)
                
                # 3. HQ Printy do 01_Print_Files
                print_dir = os.path.join(product_dir, "01_Print_Files")
                _step(0.15, "tiskové soubory")
                print_warnings = process_high_quality_print(img, print_dir, sku) or []
                
                # 4. Mockupy do 02_Marketing_Assets (8 mockupů pro Etsy listing)
                marketing_dir = os.path.join(product_dir, "02_Marketing_Assets")
                _step(0.5, "mockupy")
                emit("super_robot", logging.INFO, f"   🎨 Generuji {len(SINGLE_MOCKUP_NAMES)} mockupů...")
                _done, failed_mockups = make_mockups([img], SINGLE_MOCKUP_NAMES, marketing_dir)
                
                # 5. Metadata do 03_Metadata
                metadata_dir = os.path.join(product_dir, "03_Metadata")
                _step(0.85, "metadata a SEO")
                seo = {}
                if client:
                    try:
                        seo = generate_solo_seo(client, _title_from_filename(base_name), topics.get(topic_key, "")) or {}
                    except Exception as e:  # noqa: BLE001 - SEO nesmí shodit celý produkt
                        emit("super_robot", logging.ERROR, f"   ⚠️ SEO pro {filename} selhalo ({e}), použiji obecné texty.")
                listing_data = create_listing_data(
                    sku=sku,
                    title=seo.get("title") or f"{_title_from_filename(base_name)} Wall Art - Digital Download Printable"[:ETSY_TITLE_MAX],
                    tags=seo.get("tags") or ["wall art", "printable", "digital download"],
                    price=DEFAULT_PRICE_SINGLE,
                    description=seo.get("description", ""),
                )
                listing_data["seo_generated"] = bool(seo)
                with open(os.path.join(metadata_dir, "listing_data.json"), "w", encoding="utf-8") as f:
                    json.dump(listing_data, f, indent=2, ensure_ascii=False)
                
                product_warnings = list(print_warnings)
                if failed_mockups:
                    product_warnings.append("Nevznikly mockupy: " + ", ".join(failed_mockups))
                if product_warnings:
                    listing_data["warnings"] = product_warnings
                    with open(os.path.join(metadata_dir, "listing_data.json"), "w", encoding="utf-8") as f:
                        json.dump(listing_data, f, indent=2, ensure_ascii=False)
                emit("super_robot", logging.INFO, f"   ✅ Single {sku} vytvořen!")

        except Exception as e:
            failed_count += 1
            emit("super_robot", logging.ERROR, f"❌ Chyba při zpracování {filename}: {e}")
            if product_dir and os.path.isdir(product_dir):  # nenech ve skladu rozpracovaný produkt
                import shutil
                shutil.rmtree(product_dir, ignore_errors=True)
        else:
            ok_count += 1
            # S-6: zpracovaný zdroj přesunout do archivu, ať se při dalším běhu nezpracuje znovu (duplicitní produkt)
            try:
                archive_queue_file(filename)
                if topics.pop(topic_key, None) is not None:
                    save_topics(topics)
            except Exception as e:  # noqa: BLE001 - produkt je hotový, archivace je jen údržba
                emit("super_robot", logging.WARNING, f"   ⚠️ Zdroj {filename} se nepodařilo archivovat ({e}), zůstal ve frontě.")
            if EtsyClient and interactive:
                offer_publish_cli(product_dir, sku)

    try:
        _remove_empty_queue_dirs()
    except OSError:
        pass
    report(100, "Hotovo")
    emit("super_robot", logging.ERROR, f"\n✨ Hotovo: {ok_count} produktů, selhalo {failed_count}. Produkty jsou v: {SINGLES_DIR}")
    return {"ok": ok_count, "failed": failed_count}

def _open_file_crossplatform(path: str) -> None:
    """Otevře soubor v defaultní aplikaci na Win/mac/Linux (nahrazuje Windows-only os.startfile)."""
    try:
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        emit("super_robot", logging.INFO, f"   👁️  Otevřeno pro kontrolu: {path}")
    except Exception as e:
        emit("super_robot", logging.WARNING, f"   ⚠️  Nepodařilo se otevřít {path}: {e}")


def run_mockup_test_mode():
    emit("super_robot", logging.INFO, f"\n🧪 SPUŠTĚNÍ TESTOVÁNÍ MOCKUPŮ")
    
    # 1. Testovací obrázek (TEST_ART_PATH z .env, jinak vygenerovaný placeholder)
    try:
        test_art_path = ensure_test_art()
    except Exception as e:
        emit("super_robot", logging.ERROR, f"❌ Testovací obrázek nelze připravit ({e}). Nastav cestu přes TEST_ART_PATH v .env souboru.")
        return

    # 2. Načtení šablon
    if not os.path.exists(MOCKUP_TEMPLATES_DIR):
        emit("super_robot", logging.ERROR, f"❌ Složka šablon neexistuje: {MOCKUP_TEMPLATES_DIR}")
        return

    templates = [f for f in os.listdir(MOCKUP_TEMPLATES_DIR) if f.lower().endswith('.png')]
    if not templates:
        emit("super_robot", logging.ERROR, "❌ Žádné šablony nenalezeny.")
        return

    emit("super_robot", logging.INFO, "\nDostupné šablony:")
    for i, t in enumerate(templates, 1):
        status = "✅ Konfigurováno" if find_template_config(t) else "⚠️ Bez konfigurace"
        emit("super_robot", logging.INFO, f"  {i}. {t} ({status})")
    
    # 3. Výběr šablony
    try:
        choice_input = input("\nVyber číslo šablony (nebo 'q' pro konec): ").strip()
        if choice_input.lower() == 'q':
            return
        
        choice = int(choice_input)
        if 1 <= choice <= len(templates):
            selected_template = templates[choice-1]
        else:
            emit("super_robot", logging.ERROR, "❌ Neplatná volba.")
            return
    except ValueError:
        emit("super_robot", logging.ERROR, "❌ Neplatný vstup.")
        return

    # 4. Zpracování
    template_path = os.path.join(MOCKUP_TEMPLATES_DIR, selected_template)
    output_filename = f"TEST_MOCKUP_{os.path.splitext(selected_template)[0]}.jpg"
    output_path = os.path.join(SCRIPT_DIR, output_filename)
    
    emit("super_robot", logging.INFO, f"\nGeneruji test: {selected_template}...")
    
    template_config = find_template_config(selected_template)
    if not template_config:
        emit("super_robot", logging.WARNING, f"⚠️ Konfigurace pro {selected_template} nenalezena. Použiji default 400x300.")
        template_config = DEFAULT_MOCKUP_CONFIG
    
    try:
        with Image.open(test_art_path) as art:
            render_mockup(art, template_path, template_config).save(output_path, quality=95)
        emit("super_robot", logging.INFO, f"✅ Hotovo! Uloženo jako: {output_path}")
        
        # Otevření pro kontrolu (multiplatformní)
        _open_file_crossplatform(output_path)
        
    except Exception as e:
        emit("super_robot", logging.ERROR, f"❌ Chyba: {e}")

def run_list_mode():
    """Načte prompts.json a vygeneruje buď singly nebo bundles dle obsahu"""
    json_path = PROMPTS_JSON_PATH

    emit("super_robot", logging.INFO, f"\n📋 SPUŠTĚNÍ GENERACE ZE SEZNAMU")
    emit("super_robot", logging.INFO, f"Hledám soubor: {json_path}")
    result = {"ok": 0, "failed": 0}

    if not os.path.exists(json_path):
        emit("super_robot", logging.ERROR, f"❌ Soubor 'prompts.json' nebyl nalezen!")
        return

    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            
            # A. NOVÝ REŽIM: Bundles
            if "bundles" in data:
                emit("super_robot", logging.INFO, f"📦 Nalezeno {len(data['bundles'])} definic pro BUNDLES.")
                
                for i, bundle_def in enumerate(data["bundles"], 1):
                    theme = bundle_def.get("theme_name", f"Bundle_{i}")
                    style = bundle_def.get("visual_style", "")
                    prompts = bundle_def.get("prompts", [])
                    
                    if not prompts:
                        emit("super_robot", logging.WARNING, f"⚠️ Bundle '{theme}' nemá žádné prompty, přeskakuji.")
                        continue
                        
                    check_cancel()
                    emit("super_robot", logging.INFO, f"\n🚀 Generuji Bundle {i}/{len(data['bundles'])}: '{theme}'")
                    emit("super_robot", logging.INFO, f"🎨 Styl: {style}")

                    seo_client = None
                    try:
                        seo_client = make_groq_client()
                    except Exception as e:  # noqa: BLE001
                        emit("super_robot", logging.WARNING, f"   ⚠️ SEO generování bude přeskočeno (Groq není dostupný): {e}")
                    n_bundles = len(data["bundles"])
                    bundle_dir = build_bundle(
                        seo_client,
                        {"bundle_theme": theme, "visual_style": style, "target_audience": ""},
                        prompts,
                        progress=(100 * (i - 1) / n_bundles, 100 * i / n_bundles),
                    )
                    result["ok" if bundle_dir else "failed"] += 1

            # B. STARÝ REŽIM: Singles (tasks/prompts)
            elif "tasks" in data or "prompts" in data:
                if "tasks" in data:
                    tasks = data["tasks"]
                else:
                    tasks = [{"prompt": p, "filename": None} for p in data["prompts"]]
                
                emit("super_robot", logging.INFO, f"🖼️ Nalezeno {len(tasks)} úkolů pro SINGLE obrazy.")
                
                # Vytvoříme batch složku v Input Queue
                timestamp_batch = int(time.time())
                batch_date = datetime.now().strftime("%Y-%m-%d_%H-%M")
                batch_dir = os.path.join(TO_EDIT_DIR, f"Batch_{batch_date}") # Ukládáme do _To_Edit
                os.makedirs(batch_dir, exist_ok=True)
                
                emit("super_robot", logging.INFO, f"   Generuji do: {batch_dir}")

                for i, item in enumerate(tasks, 1):
                    prompt = item.get("prompt")
                    custom_name = item.get("filename")
                    
                    if not prompt:
                        continue

                    check_cancel()
                    report(100 * (i - 1) / len(tasks), f"Generuji obraz {i}/{len(tasks)}")
                    emit("super_robot", logging.INFO, f"\n--- Generuji {i}/{len(tasks)} ---")
                    emit("super_robot", logging.INFO, f"📝 Prompt: {prompt[:60]}...")
                    
                    img, provenance = generate_image(prompt, return_metadata=True)

                    if img:
                        if custom_name:
                            safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', custom_name)
                            filename = f"{safe_name}.png"
                        else:
                            safe_prompt = re.sub(r'[^a-zA-Z0-9]', '', prompt)[:20]
                            filename = f"Batch_{timestamp_batch}_{i}_{safe_prompt}.png"
                            
                        save_path = os.path.join(batch_dir, filename)
                        img.save(save_path)
                        if provenance:
                            write_provenance_sidecar(save_path, provenance)
                        emit("super_robot", logging.INFO, f"   ✅ Uloženo: {filename}")
                        result["ok"] += 1
                    else:
                        result["failed"] += 1
                
                emit("super_robot", logging.INFO, "\n✨ Hotovo! Obrázky jsou v '00_Input_Queue/_To_Edit'.")
                emit("super_robot", logging.INFO, "👉 Spusťte volbu 2 (SOLO) pro jejich zpracování na produkty.")
            
            else:
                emit("super_robot", logging.WARNING, "⚠️ JSON neobsahuje klíče 'bundles', 'tasks' ani 'prompts'.")

    except Exception as e:
        emit("super_robot", logging.ERROR, f"❌ Chyba při zpracování JSON: {e}")
        result["failed"] += 1
    return result

def archive_old_files():
    """Přesune zpracované soubory z _To_Edit do 03_Archive/YYYY_MM"""
    # Cílová složka archivu dle pravidla.md: 03_Archive/YYYY_MM
    month_folder = datetime.now().strftime("%Y_%m")
    archive_target = os.path.join(ARCHIVE_ROOT_DIR, month_folder)
    os.makedirs(archive_target, exist_ok=True)
        
    emit("super_robot", logging.INFO, f"\n📦 ARCHIVACE STARÝCH SOUBORŮ")
    emit("super_robot", logging.INFO, f"Zdroj: {SOLO_INPUT_DIR}")
    emit("super_robot", logging.INFO, f"Cíl: {archive_target}")
    
    # Soubory z kořene i z podsložek (Batch_*) - jako je zobrazuje fronta v GUI
    files = []
    for root, _dirs, names in os.walk(SOLO_INPUT_DIR):
        for n in names:
            if n.lower().endswith(('.png', '.jpg', '.jpeg', '.txt', '.json')):
                files.append(os.path.relpath(os.path.join(root, n), SOLO_INPUT_DIR))
    
    if not files:
        emit("super_robot", logging.WARNING, "⚠️  Žádné soubory k archivaci ve vstupní složce.")
        return

    emit("super_robot", logging.INFO, f"Přesouvám {len(files)} souborů do: {archive_target}...")
    
    count = 0
    topics = load_topics()
    for f in files:
        try:
            archive_queue_file(f)
            topics.pop(f.replace(os.sep, "/"), None)
            count += 1
        except Exception as e:
            emit("super_robot", logging.ERROR, f"❌ Chyba při přesunu {f}: {e}")
    try:
        save_topics(topics)
    except OSError as e:
        emit("super_robot", logging.WARNING, f"⚠️ Témata se nepodařilo uložit: {e}")

    # prázdné Batch_* složky po přesunu uklidit
    _remove_empty_queue_dirs()
            
    emit("super_robot", logging.INFO, f"✅ Hotovo! Archivováno {count} souborů do {month_folder}.")

def main():
    """Hlavní nabídka (jediná; dříve existovala duplicitní nepoužitá verze)."""
    ensure_dirs()
    while True:
        emit("super_robot", logging.INFO, "\n" + "="*40)
        emit("super_robot", logging.INFO, "  SUPER ROBOT GENERATOR - ENTRY MENU")
        emit("super_robot", logging.INFO, "="*40)
        emit("super_robot", logging.INFO, "1. Spustit Generátor (Flow: Market -> Prompts -> Art -> Mockups -> SEO)")
        emit("super_robot", logging.INFO, "2. Spustit SOLO úpravy (Složka 00_Input_Queue/_To_Edit -> Hotovo)")
        emit("super_robot", logging.INFO, "3. Generovat ze seznamu (prompts.json -> Art -> Mockups)")
        emit("super_robot", logging.INFO, "4. Procházet složky a tvořit mockupy (Browser Mode)")
        emit("super_robot", logging.INFO, "5. Testování mockup (jeden obrázek + výběr šablony)")
        emit("super_robot", logging.INFO, "6. Archivovat staré soubory (v _To_Edit)  (kalibrace šablon: GUI editor /mockups/editor)")
        emit("super_robot", logging.INFO, "q. Ukončit")
        emit("super_robot", logging.INFO, "-" * 40)
        
        choice = input("Tvá volba: ").strip().lower()
        
        if choice == '1':
            run_generation_mode()
        elif choice == '2':
            run_solo_mode()
        elif choice == '3':
            run_list_mode()
        elif choice == '4':
            browse_and_create_mockup()
        elif choice == '5':
            run_mockup_test_mode()
        elif choice == '6':
            archive_old_files()
        elif choice == 'q':
            emit("super_robot", logging.INFO, "👋 Ahoj!")
            break
        else:
            emit("super_robot", logging.ERROR, "❌ Neplatná volba. Zkus to znovu.")


if __name__ == "__main__":
    main()

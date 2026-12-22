"""Jádro GUI: práce s konfigurací, .env, stavem tokenu a skladem produktů.

Záměrně NEimportuje super_robot (ten při importu vytváří složky a načítá těžké
knihovny). GUI tak zůstane rychlé a bezpečně importovatelné.
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from manager.atomic_json import atomic_write_json

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"
CONFIG_PATH = PROJECT_ROOT / "config.json"
OAUTH_DIR = PROJECT_ROOT / "oauth"
OAUTH_ENV_PATH = OAUTH_DIR / ".env"
TOKEN_FILE = OAUTH_DIR / "etsy_tokens.json"

WAREHOUSE_DIR = PROJECT_ROOT / "automation" / "02_Warehouse"
SINGLES_DIR = WAREHOUSE_DIR / "Singles"
BUNDLES_DIR = WAREHOUSE_DIR / "Bundles"
TO_EDIT_DIR = PROJECT_ROOT / "automation" / "00_Input_Queue" / "_To_Edit"
ARCHIVE_DIR = PROJECT_ROOT / "automation" / "03_Archive"
# Cesty naposledy aplikované z config.json (bod 102): refresh pozná
# změnu nastavení na disku a nepřepíše ručně přesměrované cesty.
_applied_paths: Optional[Dict[str, Path]] = None

IMAGE_EXTS = (".png", ".jpg", ".jpeg")

# (soubor, klíč, popisek, tajné?)
ENV_FIELDS = [
    ("env", "ETSY_EMAIL", "E-mail k Etsy účtu (Selenium upload)", False),
    ("env", "ETSY_PASSWORD", "Heslo k Etsy účtu (Selenium upload)", True),
    ("env", "GROQ_API_KEY", "Groq API klíč", True),
    ("env", "OPENROUTER_API_KEY", "OpenRouter API klíč (záloha textů, jen modely :free)", True),
    ("env", "POLLINATIONS_API_KEY", "Pollinations API klíč", True),
    ("env", "POLLINATIONS_SEED", "Seed obrázků (prázdné = náhodný)", False),
    ("env", "POLLINATIONS_MODEL", "Pollinations model (prázdné = black-forest-labs/flux.1-schnell)", False),
    ("env", "CLOUDFLARE_ACCOUNT_ID", "Cloudflare Account ID (Workers AI)", True),
    ("env", "CLOUDFLARE_API_TOKEN", "Cloudflare API token (Workers AI Read + Edit)", True),
    ("env", "ETSY_API_KEY", "Etsy API klíč (keystring)", True),
    ("env", "ETSY_SHOP_ID", "Etsy shop_id", False),
    ("env", "ETSY_TAXONOMY_ID", "Etsy taxonomy_id (prázdné = zjistí se automaticky)", False),
    ("env", "TEST_ART_PATH", "Testovací obrázek pro mockupy", False),
    ("oauth", "ETSY_SHARED_SECRET", "Etsy shared secret (oauth/.env)", True),
]
ENV_FILES = {"env": ENV_PATH, "oauth": OAUTH_ENV_PATH}


# ---------------------------------------------------------------------------
# .env
# ---------------------------------------------------------------------------
def read_env(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key.strip()] = value
    except OSError:
        pass
    return values


def _format_env_value(value: str) -> str:
    if value == "" or not any(c in value for c in " #\"'"):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_env_updates(path: Path, updates: Dict[str, str]) -> None:
    """Změní/přidá klíče v .env a zachová komentáře i ostatní řádky. Zápis je atomický (práva 600)."""
    if not updates:
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []

    remaining = dict(updates)
    out: List[str] = []
    for raw in lines:
        stripped = raw.strip()
        key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].replace("export ", "").strip()
        if key in updates:
            if key in remaining:
                out.append(f"{key}={_format_env_value(remaining.pop(key))}")
            # další duplicity téhož klíče se zahodí: účinná musí být nová hodnota
        else:
            out.append(raw)
    for key, value in remaining.items():
        out.append(f"{key}={_format_env_value(value)}")

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    tmp.replace(path)


def reload_env() -> None:
    """Znovu načte .env do os.environ (po změně nastavení)."""
    load_dotenv(ENV_PATH, override=True)


def mask_secret(value: str) -> str:
    """Úplné maskování: z tajemství se nezobrazuje žádná část hodnoty."""
    return "nastaveno" if value else "nenastaveno"


def cloudflare_env_values() -> Dict[str, Any]:
    """Lokální Cloudflare hodnoty + zdroje; volající je nesmí zobrazit.

    Neprázdná hodnota z kořenového .env (kam ukládá Nastavení) má
    přednost před prostředím procesu, aby MCP po změně v GUI nemusel
    čekat na restart. Diagnostika z výsledku bere jen ano/ne a zdroj.
    """
    file_values = read_env(ENV_PATH)
    values: Dict[str, str] = {}
    sources: Dict[str, str] = {}
    for key in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
        file_value = str(file_values.get(key) or "").strip()
        process_value = str(os.environ.get(key) or "").strip()
        if file_value:
            values[key] = file_value
            sources[key] = "env_file"
        elif process_value:
            values[key] = process_value
            sources[key] = "process_environment"
        else:
            values[key] = ""
            sources[key] = "missing"
    try:
        mode = ENV_PATH.stat().st_mode & 0o777 if ENV_PATH.exists() else None
    except OSError:
        mode = None
    return {"values": values, "sources": sources, "env_file_mode": mode}


def pocet_produktu(n: int) -> str:
    """České skloňování: 1 produkt / 2–4 produkty / jinak produktů."""
    if n == 1:
        return "1 produkt"
    if 2 <= n <= 4:
        return f"{n} produkty"
    return f"{n} produktů"


# ---------------------------------------------------------------------------
# config.json
# ---------------------------------------------------------------------------
def read_config() -> Dict[str, Any]:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_config(cfg: Dict[str, Any]) -> None:
    atomic_write_json(CONFIG_PATH, cfg, indent=2)


PATH_FIELDS = [
    ("input_queue", "Vstupní fronta (kořen 00_Input_Queue, _To_Edit se odvozuje)"),
    ("warehouse", "Sklad produktů (kořen 02_Warehouse, Singles/Bundles se odvozují)"),
    ("archive", "Archiv (03_Archive)"),
]
FX_CODES = ["USD", "GBP", "CAD", "AUD", "CHF"]


def print_sizes_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """S-7: katalog tiskových velikostí a aktuálně vybrané vyráběné velikosti (config print_sizes)."""
    from src.print_sizes import catalogue

    raw = cfg.get("print_sizes")
    selected = [str(t) for t in raw] if isinstance(raw, list) else []
    return {"selected": selected, "catalogue": catalogue()}


def configured_paths(cfg: Dict[str, Any]) -> Dict[str, Path]:
    """Efektivní cesty skladu/fronty/archivu podle config.json (bod 102)."""
    paths = cfg.get("paths", {}) if isinstance(cfg, dict) else {}
    if not isinstance(paths, dict):
        paths = {}

    def _resolve(key: str, default: Path) -> Path:
        raw = str(paths.get(key, "") or "").strip()
        if not raw:
            return default
        p = Path(raw)
        return p if p.is_absolute() else PROJECT_ROOT / p

    warehouse = _resolve("warehouse", PROJECT_ROOT / "automation" / "02_Warehouse")
    return {
        "warehouse": warehouse,
        "singles": warehouse / "Singles",
        "bundles": warehouse / "Bundles",
        "to_edit": _resolve(
            "input_queue", PROJECT_ROOT / "automation" / "00_Input_Queue")
        / "_To_Edit",
        "archive": _resolve(
            "archive", PROJECT_ROOT / "automation" / "03_Archive"),
    }


def apply_paths(cfg: Dict[str, Any]) -> Dict[str, Path]:
    """Přebinduje cesty GUI podle config.json (sekce paths, GUI-3, bod 102).

    Relativní cesty k PROJECT_ROOT. Aktualizuje i gui.products.KINDS,
    pokud je modul načtený, aby sklad/detail/sync po změně nastavení
    bez restartu ukazovaly nový sklad, ne starý zachycený při importu.
    """
    global WAREHOUSE_DIR, SINGLES_DIR, BUNDLES_DIR, TO_EDIT_DIR, ARCHIVE_DIR
    global _applied_paths
    resolved = configured_paths(cfg)
    WAREHOUSE_DIR = resolved["warehouse"]
    SINGLES_DIR = resolved["singles"]
    BUNDLES_DIR = resolved["bundles"]
    TO_EDIT_DIR = resolved["to_edit"]
    ARCHIVE_DIR = resolved["archive"]
    _applied_paths = dict(resolved)
    import sys
    products_mod = sys.modules.get("gui.products")
    if products_mod is not None:
        products_mod.KINDS = {
            "single": ("Single", SINGLES_DIR),
            "bundle": ("Bundle", BUNDLES_DIR),
        }
        products_mod._KINDS_SYNCED = (SINGLES_DIR, BUNDLES_DIR)
    return resolved


def refresh_paths() -> bool:
    """Znovu načte cesty z config.json, když se nastavení změnilo (bod 102).

    MCP server tak vidí stejný sklad/frontu jako GUI i po změně cest
    v Nastavení, bez restartu. Ručně přesměrované cesty (testy) se
    nepřepisují: refresh aplikuje jen tehdy, když současné cesty
    odpovídají výchozím nebo naposledy aplikovaným z configu.
    """
    resolved = configured_paths(read_config())
    current = {"warehouse": WAREHOUSE_DIR, "singles": SINGLES_DIR,
               "bundles": BUNDLES_DIR, "to_edit": TO_EDIT_DIR,
               "archive": ARCHIVE_DIR}
    if resolved == current:
        return False
    defaults = configured_paths({})
    if _applied_paths is None and current != defaults:
        return False
    if _applied_paths is not None and current != _applied_paths:
        return False
    apply_paths(read_config())
    return True


def settings_view() -> Dict[str, Any]:
    """Data pro stránku Nastavení (tajné hodnoty jen maskovaně)."""
    cfg = read_config()
    env_values = {name: read_env(path) for name, path in ENV_FILES.items()}
    fields = []
    for file_key, key, label, secret in ENV_FIELDS:
        value = env_values[file_key].get(key, "")
        fields.append(
            {
                "name": f"{file_key}__{key}",
                "label": label,
                "secret": secret,
                "value": "" if secret else value,
                "masked": mask_secret(value) if secret else "",
                "is_set": bool(value),
            }
        )
    saved_paths = cfg.get("paths", {})
    if not isinstance(saved_paths, dict):
        saved_paths = {}
    path_rows = []
    for key, label in PATH_FIELDS:
        raw = str(saved_paths.get(key, "") or "").strip()
        p = Path(raw) if raw else _default_path(key)
        path_rows.append(
            {
                "name": f"paths__{key}",
                "label": label,
                "value": raw,
                "effective": str(p if p.is_absolute() else PROJECT_ROOT / p),
            }
        )
    return {
        "fields": fields,
        "prices": cfg.get("prices", {}),
        "groq": cfg.get("groq", {}),
        "openrouter": cfg.get("openrouter", {}) if isinstance(cfg.get("openrouter"), dict) else {},
        "paths": path_rows,
        "cfg": cfg,
        "auto_queue": bool(cfg.get("auto_queue", False)),
        "mcp_health": bool(cfg.get("mcp_health", False)),
        "image": cfg.get("image", {}) if isinstance(cfg.get("image"), dict) else {},
        "research": cfg.get("research", {}) if isinstance(cfg.get("research"), dict) else {},
        "print_sizes": print_sizes_settings(cfg),
        "cloudflare": cfg.get("cloudflare", {})
        if isinstance(cfg.get("cloudflare"), dict) else {},
    }


def _default_path(key: str) -> Path:
    defaults = {
        "input_queue": PROJECT_ROOT / "automation" / "00_Input_Queue",
        "warehouse": PROJECT_ROOT / "automation" / "02_Warehouse",
        "archive": PROJECT_ROOT / "automation" / "03_Archive",
    }
    return defaults.get(key, PROJECT_ROOT)


def _num(form, name: str, kind, minimum, errors: List[str], label: str):
    raw = str(form.get(name, "")).strip().replace(",", ".")
    if raw == "":
        return None
    try:
        value = kind(raw)
    except ValueError:
        errors.append(f"{label}: '{raw}' není platné číslo.")
        return None
    if value < minimum:
        errors.append(f"{label}: hodnota musí být alespoň {minimum}.")
        return None
    return value


def _present_empty(form, name: str) -> bool:
    """Pole formulář skutečně poslal a je prázdné (bod 106).

    Rozlišuje „vyčistit hodnotu“ (prázdné pole z Nastavení) od
    „pole ve formuláři vůbec není“ (starší/částečný formulář),
    které uloženou hodnotu nesmí tiše smazat.
    """
    value = form.get(name)
    return value is not None and str(value).strip() == ""


def apply_settings(form) -> List[str]:
    """Zvaliduje a uloží formulář Nastavení. Vrací seznam chyb (prázdný = uloženo)."""
    errors: List[str] = []
    cfg = read_config()

    price_single = _num(form, "price_single", float, 0.2, errors, "Cena Single")
    price_bundle = _num(form, "price_bundle", float, 0.2, errors, "Cena Bundle")
    delay_min = _num(form, "delay_min", float, 0, errors, "Zpoždění min")
    delay_max = _num(form, "delay_max", float, 0, errors, "Zpoždění max")
    max_per_hour = _num(form, "max_products_per_hour", int, 1, errors, "Limit produktů za hodinu")
    groq_timeout = _num(form, "groq_timeout", float, 5, errors, "Groq timeout")
    groq_retries = _num(form, "groq_max_retries", int, 0, errors, "Groq opakování")
    openrouter_timeout = _num(form, "openrouter_timeout", float, 5, errors, "OpenRouter timeout")
    openrouter_model = str(form.get("openrouter_model", "")).strip()
    if openrouter_model and not openrouter_model.endswith(":free"):
        errors.append("OpenRouter model musí končit :free (záloha smí volat jen bezplatné modely).")
    if delay_min is not None and delay_max is not None and delay_min > delay_max:
        errors.append("Zpoždění: minimum nesmí být větší než maximum.")

    image_width = _num(form, "image_width", int, 256, errors, "Šířka obrázku")
    image_height = _num(form, "image_height", int, 256, errors, "Výška obrázku")
    upscaler_timeout = _num(form, "image_upscaler_timeout", float, 1, errors, "Upscaler timeout")
    gpu_raw = str(form.get("image_upscaler_gpu", "")).strip()
    upscaler_gpu: Optional[int] = None
    if gpu_raw:
        if gpu_raw.isdigit():
            upscaler_gpu = int(gpu_raw)
        else:
            errors.append("Upscaler GPU ID musí být celé číslo (nebo prázdné).")
    upscaler_hashes = {}
    for field, suffix, label in (
            ("image_upscaler_expected_param_sha256", ".param",
             "Očekávaný SHA-256 modelu .param"),
            ("image_upscaler_expected_bin_sha256", ".bin",
             "Očekávaný SHA-256 modelu .bin")):
        raw_hash = str(form.get(field, "")).strip().lower()
        if raw_hash:
            if len(raw_hash) != 64 or any(
                    char not in "0123456789abcdef" for char in raw_hash):
                errors.append(f"{label} musí být 64 hex znaků SHA-256.")
            else:
                upscaler_hashes[suffix] = raw_hash
    research_min = _num(form, "research_min_price", float, 0.01, errors, "Průzkum: minimální cena")
    research_max = _num(form, "research_max_price", float, 0.01, errors, "Průzkum: maximální cena")
    research_candidates = _num(form, "research_candidates", int, 1, errors, "Průzkum: počet nik")
    if research_min is not None and research_max is not None and research_min > research_max:
        errors.append("Průzkum: minimální cena nesmí být větší než maximální.")
    fx_rates: Dict[str, float] = {}
    for code in FX_CODES:
        raw = str(form.get(f"research_fx_{code}", "")).strip().replace(",", ".")
        if not raw:
            continue
        try:
            rate = float(raw)
        except ValueError:
            errors.append(f"Kurz {code}: '{raw}' není platné číslo.")
            continue
        if rate <= 0:
            errors.append(f"Kurz {code}: hodnota musí být kladná.")
            continue
        fx_rates[code] = rate

    seed = str(form.get("env__POLLINATIONS_SEED", "")).strip()
    if seed and not seed.isdigit():
        errors.append("Seed obrázků musí být celé číslo (nebo prázdné).")
    poll_model = str(form.get("env__POLLINATIONS_MODEL", "")).strip()
    if poll_model and (any(c.isspace() for c in poll_model) or poll_model == "flux"):
        errors.append("Pollinations model musí být kanonické ID bez mezer "
                      "(např. black-forest-labs/flux.1-schnell), ne alias flux.")
    shop_id = str(form.get("env__ETSY_SHOP_ID", "")).strip()
    if shop_id and not shop_id.isdigit():
        errors.append("Etsy shop_id musí být číslo.")
    tax_id = str(form.get("env__ETSY_TAXONOMY_ID", "")).strip()
    if tax_id and not tax_id.isdigit():
        errors.append("Etsy taxonomy_id musí být číslo.")
    cloudflare_account = str(
        form.get("env__CLOUDFLARE_ACCOUNT_ID", "")).strip()
    if cloudflare_account and (
            len(cloudflare_account) < 8
            or len(cloudflare_account) > 128
            or any(not (char.isalnum() or char in "_-")
                   for char in cloudflare_account)):
        errors.append(
            "Cloudflare Account ID musí mít 8–128 znaků "
            "A–Z, a–z, 0–9, _ nebo -.")
    cloudflare_token = str(
        form.get("env__CLOUDFLARE_API_TOKEN", "")).strip()
    if cloudflare_token and any(
            char.isspace() for char in cloudflare_token):
        errors.append("Cloudflare API token nesmí obsahovat mezery.")
    cloudflare_cap = _num(
        form, "cloudflare_daily_internal_cap_neurons", float, 0,
        errors, "Cloudflare interní denní strop")
    if cloudflare_cap is not None and cloudflare_cap > 10000:
        errors.append(
            "Cloudflare interní denní strop nesmí překročit "
            "10 000 neuronů Workers Free.")
    cloudflare_timeout = _num(
        form, "cloudflare_timeout_seconds", float, 10,
        errors, "Cloudflare timeout")
    if cloudflare_timeout is not None and cloudflare_timeout > 600:
        errors.append("Cloudflare timeout musí být nejvýše 600 s.")
    cloudflare_attempts = _num(
        form, "cloudflare_max_attempts", int, 1,
        errors, "Cloudflare počet pokusů")
    if cloudflare_attempts is not None and cloudflare_attempts > 5:
        errors.append("Cloudflare počet pokusů musí být nejvýše 5.")

    if errors:
        return errors

    saved_paths = cfg.get("paths", {})
    if not isinstance(saved_paths, dict):
        saved_paths = {}
    for key, label in PATH_FIELDS:
        raw = str(form.get(f"paths__{key}", "")).strip().replace("\\", "/")
        if raw:
            saved_paths[key] = raw
        else:
            saved_paths.pop(key, None)  # prázdné pole = výchozí cesta
    if saved_paths:
        cfg["paths"] = saved_paths
    else:
        cfg.pop("paths", None)

    image = cfg.setdefault("image", {})
    if not isinstance(image, dict):
        image = {}
        cfg["image"] = image
    # Prázdné pole = vyčistit uloženou hodnotu zpět na výchozí (bod 106);
    # chybějící pole hodnotu ponechá (částečný formulář).
    if image_width is not None:
        image["width"] = int(image_width)
    elif _present_empty(form, "image_width"):
        image.pop("width", None)
    if image_height is not None:
        image["height"] = int(image_height)
    elif _present_empty(form, "image_height"):
        image.pop("height", None)
    if upscaler_timeout is not None:
        image["upscaler_timeout"] = upscaler_timeout
    elif _present_empty(form, "image_upscaler_timeout"):
        image.pop("upscaler_timeout", None)
    if upscaler_gpu is not None:
        image["upscaler_gpu"] = upscaler_gpu
    else:
        image.pop("upscaler_gpu", None)
    for key in ("upscaler", "upscaler_model", "upscaler_path",
                "upscaler_license_proof_path"):
        raw = str(form.get(f"image_{key}", "")).strip()
        if raw:
            image[key] = raw
        else:
            image.pop(key, None)  # prázdné pole = výchozí hodnota v automatizaci
    if upscaler_hashes:
        image["upscaler_expected_sha256"] = upscaler_hashes
    elif _present_empty(form, "image_upscaler_expected_param_sha256") \
            and _present_empty(form, "image_upscaler_expected_bin_sha256"):
        image.pop("upscaler_expected_sha256", None)

    research = cfg.setdefault("research", {})
    if not isinstance(research, dict):
        research = {}
        cfg["research"] = research
    if research_min is not None:
        research["min_price"] = research_min
    elif _present_empty(form, "research_min_price"):
        research.pop("min_price", None)
    if research_max is not None:
        research["max_price"] = research_max
    elif _present_empty(form, "research_max_price"):
        research.pop("max_price", None)
    if research_candidates is not None:
        research["candidates"] = int(research_candidates)
    elif _present_empty(form, "research_candidates"):
        research.pop("candidates", None)
    fx = research.get("fx_to_eur")
    fx = fx if isinstance(fx, dict) else {}
    fx.update(fx_rates)
    for code in FX_CODES:
        if code not in fx_rates and str(form.get(f"research_fx_{code}", "")).strip() == "":
            fx.pop(code, None)  # prázdné pole = výchozí kurz
    if fx:
        research["fx_to_eur"] = fx
    else:
        research.pop("fx_to_eur", None)

    valid_tokens = {row["token"] for row in print_sizes_settings(cfg)["catalogue"]}
    chosen = list(dict.fromkeys(str(v).strip() for v in form.getlist("print_size") if str(v).strip() in valid_tokens))
    if chosen and len(chosen) < len(valid_tokens):
        cfg["print_sizes"] = chosen
    else:
        cfg.pop("print_sizes", None)  # nic (nebo vše) vybráno = výchozí sada podle orientace

    prices = cfg.setdefault("prices", {})
    if not isinstance(prices, dict):
        prices = {}
        cfg["prices"] = prices
    if price_single is not None:
        prices["single"] = price_single
    elif _present_empty(form, "price_single"):
        prices.pop("single", None)  # prázdné pole = výchozí cena
    if price_bundle is not None:
        prices["bundle"] = price_bundle
    elif _present_empty(form, "price_bundle"):
        prices.pop("bundle", None)
    if not prices:
        cfg.pop("prices", None)
    if delay_min is not None:
        cfg["delay_min"] = delay_min
    elif _present_empty(form, "delay_min"):
        cfg.pop("delay_min", None)
    if delay_max is not None:
        cfg["delay_max"] = delay_max
    elif _present_empty(form, "delay_max"):
        cfg.pop("delay_max", None)
    if max_per_hour is not None:
        cfg["max_products_per_hour"] = max_per_hour
    elif _present_empty(form, "max_products_per_hour"):
        cfg.pop("max_products_per_hour", None)
    cfg["headless"] = form.get("headless") == "on"
    cfg["auto_queue"] = form.get("auto_queue") == "on"
    # Dohled MCP serveru (bod 106): přepínač v Nastavení posílá skrytý
    # marker, aby částečný formulář bez pole hodnotu tiše nevypnul
    # (nezaškrtnutý checkbox se totiž vůbec neposílá).
    if form.get("mcp_health_present") is not None:
        cfg["mcp_health"] = form.get("mcp_health") == "on"
    etsy_url = str(form.get("etsy_url", "")).strip()
    if etsy_url:
        cfg["etsy_url"] = etsy_url
    elif _present_empty(form, "etsy_url"):
        cfg.pop("etsy_url", None)  # prázdné pole = výchozí URL
    groq = cfg.setdefault("groq", {})
    if not isinstance(groq, dict):
        groq = {}
        cfg["groq"] = groq
    model = str(form.get("groq_model", "")).strip()
    if model:
        groq["model"] = model
    elif _present_empty(form, "groq_model"):
        groq.pop("model", None)  # prázdné pole = výchozí model
    if groq_timeout is not None:
        groq["timeout"] = groq_timeout
    elif _present_empty(form, "groq_timeout"):
        groq.pop("timeout", None)
    if groq_retries is not None:
        groq["max_retries"] = groq_retries
    elif _present_empty(form, "groq_max_retries"):
        groq.pop("max_retries", None)
    # Sekci openrouter měníme jen když ji formulář skutečně poslal (starší
    # formuláře/testy bez těchto polí zálohu nesmějí tiše vypnout).
    try:
        form_keys = set(form.keys())
    except AttributeError:
        form_keys = set()
    if any(key.startswith("openrouter_") for key in form_keys):
        openrouter = cfg.setdefault("openrouter", {})
        if not isinstance(openrouter, dict):
            openrouter = {}
            cfg["openrouter"] = openrouter
        openrouter["enabled"] = form.get("openrouter_enabled") == "on"
        if openrouter_model:
            openrouter["model"] = openrouter_model
        elif _present_empty(form, "openrouter_model"):
            openrouter.pop("model", None)  # prázdné pole = výchozí model
        if openrouter_timeout is not None:
            openrouter["timeout"] = openrouter_timeout
        elif _present_empty(form, "openrouter_timeout"):
            openrouter.pop("timeout", None)
    try:
        form_keys = set(form.keys())
    except AttributeError:
        form_keys = set()
    if any(key.startswith("cloudflare_") for key in form_keys):
        cloudflare = cfg.setdefault("cloudflare", {})
        if not isinstance(cloudflare, dict):
            cloudflare = {}
            cfg["cloudflare"] = cloudflare
        if cloudflare_cap is not None:
            cloudflare["daily_internal_cap_neurons"] = cloudflare_cap
        elif _present_empty(
                form, "cloudflare_daily_internal_cap_neurons"):
            cloudflare.pop("daily_internal_cap_neurons", None)
        if cloudflare_timeout is not None:
            cloudflare["timeout_seconds"] = cloudflare_timeout
        elif _present_empty(form, "cloudflare_timeout_seconds"):
            cloudflare.pop("timeout_seconds", None)
        if cloudflare_attempts is not None:
            cloudflare["max_attempts"] = int(cloudflare_attempts)
        elif _present_empty(form, "cloudflare_max_attempts"):
            cloudflare.pop("max_attempts", None)
    write_config(cfg)
    apply_paths(cfg)

    updates: Dict[str, Dict[str, str]] = {"env": {}, "oauth": {}}
    for file_key, key, _label, secret in ENV_FIELDS:
        raw = form.get(f"{file_key}__{key}")
        if raw is None:
            continue
        value = str(raw).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1].strip()
        if secret and value == "":
            continue  # prázdné tajné pole = beze změny
        updates[file_key][key] = value
    for file_key, items in updates.items():
        write_env_updates(ENV_FILES[file_key], items)
    reload_env()
    return []


# ---------------------------------------------------------------------------
# Stav Etsy tokenu
# ---------------------------------------------------------------------------
def token_status() -> Dict[str, Any]:
    """Stav připojení k Etsy podle oauth/etsy_tokens.json (bez volání API)."""
    try:
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "missing", "label": "Nepřipojeno", "kind": "bad",
                "detail": "Chybí soubor s tokeny. Klikni na „Připojit k Etsy“."}
    if not data.get("access_token") or not data.get("refresh_token"):
        return {"state": "missing", "label": "Nepřipojeno", "kind": "bad",
                "detail": "Soubor s tokeny je neúplný. Připoj se k Etsy znovu."}

    expires_at = data.get("expires_at_unix")
    if isinstance(expires_at, (int, float)):
        remaining = int(expires_at - time.time())
        until = datetime.fromtimestamp(expires_at, tz=timezone.utc).astimezone().strftime("%d.%m.%Y %H:%M")
        if remaining > 120:
            return {"state": "valid", "label": "Připojeno", "kind": "ok",
                    "detail": f"Přístupový token platí do {until} (poté se sám obnoví)."}
        return {"state": "refreshable", "label": "Token vypršel (obnoví se při volání API)", "kind": "warn",
                "detail": f"Přístupový token vypršel ({until}), při dalším volání API se automaticky obnoví. "
                          "Pokud jsi aplikaci déle než ~90 dní nepoužíval, refresh token mohl vypršet "
                          "a bude potřeba nové připojení."}
    return {"state": "unknown", "label": "Připojeno (platnost neznámá)", "kind": "warn",
            "detail": "Platnost tokenu není známa; ověří ji až volání API (tlačítko Otestovat spojení)."}


# ---------------------------------------------------------------------------
# Test spojení a OAuth na pozadí
# ---------------------------------------------------------------------------
def test_etsy_connection() -> Dict[str, Any]:
    """Zavolá Etsy API (get_shop_info). Vrací {'ok': bool, 'message': str, 'shop_name', 'shop_id'}."""
    reload_env()
    from automation.etsy_api import EtsyClient, EtsyAuthError  # lokální import: až když je potřeba

    try:
        client = EtsyClient.from_env()
    except EtsyAuthError as exc:
        return {"ok": False, "message": str(exc)}
    info = client.get_shop_info()
    if not info:
        return {"ok": False, "message": "Etsy nevrátilo informace o obchodě. Zkontroluj klíče, shop_id a připojení "
                                         "(podrobnosti jsou v konzoli, kde běží GUI)."}
    return {"ok": True, "message": "Spojení s Etsy funguje.",
            "shop_name": info.get("shop_name"), "shop_id": info.get("shop_id")}


_oauth_lock = threading.Lock()
oauth_state: Dict[str, Any] = {"running": False, "log": [], "error": None, "done": False, "result": None}


def _load_oauth_module():
    spec = importlib.util.spec_from_file_location("get_etsy_token", OAUTH_DIR / "get_etsy_token.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _oauth_worker() -> None:
    def log(message: str) -> None:
        with _oauth_lock:
            oauth_state["log"].append(str(message))

    try:
        reload_env()  # ETSY_API_KEY může být jen v kořenovém .env (Nastavení ho ukládá tam)
        # prázdné hodnoty z kořenového .env nesmějí zastínit klíč uložený v oauth/.env
        for key in ("ETSY_API_KEY", "ETSY_SHARED_SECRET", "ETSY_REDIRECT_URI", "ETSY_SCOPES"):
            if not os.environ.get(key):
                os.environ.pop(key, None)
        module = _load_oauth_module()
        result = module.authorize(log)
        if result.get("shop_id") and not read_env(ENV_PATH).get("ETSY_SHOP_ID"):
            write_env_updates(ENV_PATH, {"ETSY_SHOP_ID": str(result["shop_id"])})
            reload_env()
        with _oauth_lock:
            oauth_state["result"] = result
    except Exception as exc:  # noqa: BLE001 - chybu zobrazíme uživateli
        with _oauth_lock:
            oauth_state["error"] = str(exc)
    finally:
        with _oauth_lock:
            oauth_state["running"] = False
            oauth_state["done"] = True


def start_oauth() -> bool:
    """Spustí autorizaci na pozadí. Vrací False, pokud už jedna běží."""
    with _oauth_lock:
        if oauth_state["running"]:
            return False
        oauth_state.update({"running": True, "log": [], "error": None, "done": False, "result": None})
    threading.Thread(target=_oauth_worker, daemon=True).start()
    return True


def oauth_snapshot() -> Dict[str, Any]:
    with _oauth_lock:
        return {**oauth_state, "log": list(oauth_state["log"])}


# ---------------------------------------------------------------------------
# Sklad produktů
# ---------------------------------------------------------------------------
STATUS_LABELS = {"active": "publikováno", "draft": "draft na Etsy", "inactive": "neaktivní (Etsy)"}
UNVERIFIED_LINK_WARNING = "neověřená vazba na Etsy – ověřit proti Etsy, nenahrávat znovu"
MISMATCH_DB_REGISTRY = "nesrovnalost (vazba jen v databázi/registru)"


def registry_listing_id(sku: str) -> Optional[Any]:
    """listing_id z centrálního registru data/listing_registry.json podle SKU."""
    if not sku:
        return None
    try:
        registry = json.loads((PROJECT_ROOT / "data" / "listing_registry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = (registry.get("listings") or {}).get(str(sku)) if isinstance(registry, dict) else None
    return entry.get("listing_id") if isinstance(entry, dict) else None


def db_links() -> Dict[str, Any]:
    """Vazby z databáze řídicí vrstvy (jen čtení); bez DB prázdné mapy."""
    try:
        from manager import listing_links

        return listing_links.all_db_links()
    except Exception:  # noqa: BLE001 - sklad nesmí spadnout kvůli DB
        return {"by_sku": {}, "by_folder": {}, "db_error": True}


def db_link_for(links: Dict[str, Any], sku: str, folder: str) -> Optional[Dict[str, Any]]:
    """Vazba z přednačtených map db_links() podle SKU/složky."""
    if sku and str(sku) in links.get("by_sku", {}):
        return links["by_sku"][str(sku)]
    if folder and str(folder) in links.get("by_folder", {}):
        return links["by_folder"][str(folder)]
    if folder:
        return links.get("by_sku", {}).get(str(folder).split("_")[0])
    return None


def status_label(etsy: Dict[str, Any], db_link: Optional[Dict[str, Any]] = None,
                 registry_id: Any = None) -> str:
    """Stav produktu sjednocený přes metadata, databázi a registr.

    listing_id bez stavu = nesrovnalost, ne „nový“. Produkt, jehož
    vazbu zná jen databáze/registr (v metadatech ID chybí), také
    nesmí vypadat jako nový – nahrání by vytvořilo duplicitní draft.
    """
    label = STATUS_LABELS.get(etsy.get("state"))
    if label:
        return label
    if etsy.get("listing_id"):
        return "nesrovnalost (listing_id bez stavu)"
    if (db_link and db_link.get("etsy_listing_id")) or registry_id:
        return MISMATCH_DB_REGISTRY
    return "nový"


def link_warning(etsy: Dict[str, Any], db_link: Optional[Dict[str, Any]] = None,
                 registry_id: Any = None) -> str:
    """Varování, když vazba na Etsy není ověřená synchronizací/API.

    Ověřená je jen vazba se stejným ID a link_verified_at v databázi;
    samotná metadata/registr ověření nedokazují.
    """
    effective_id = etsy.get("listing_id") or registry_id or (
        db_link.get("etsy_listing_id") if db_link else None)
    if not effective_id:
        return ""
    if db_link and db_link.get("verified") and str(
            db_link.get("etsy_listing_id")) == str(effective_id):
        return ""
    return UNVERIFIED_LINK_WARNING


def list_products() -> List[Dict[str, Any]]:
    """Produkty skladu pro dashboard (bod 106: jedna implementace).

    Jediná implementace výpisu skladu je gui.products.list_products;
    tady se jen přizpůsobí tvar pro dashboard (kind = popisek
    Single/Bundle, listing_id = efektivní vazba přes metadata,
    registr i databázi) a doplní kind_key pro odkazy na detail.
    Import je líný, protože gui.products importuje tento modul.
    """
    from . import products as warehouse

    items = []
    for item in warehouse.list_products():
        adapted = dict(item)
        adapted["kind_key"] = item["kind"]
        adapted["kind"] = item["kind_label"]
        adapted["listing_id"] = item["effective_listing_id"]
        items.append(adapted)
    return items


def dashboard_data() -> Dict[str, Any]:
    products = list_products()
    queue = 0
    if TO_EDIT_DIR.is_dir():
        queue = sum(1 for f in TO_EDIT_DIR.rglob("*") if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
    for p in products:
        p["date"] = datetime.fromtimestamp(p["mtime"]).strftime("%d.%m.%Y %H:%M")
    return {
        "token": token_status(),
        "singles": sum(1 for p in products if p["kind"] == "Single"),
        "bundles": sum(1 for p in products if p["kind"] == "Bundle"),
        "drafts": sum(1 for p in products if p["status"] in ("draft na Etsy", "nesrovnalost (listing_id bez stavu)", MISMATCH_DB_REGISTRY)),
        "published": sum(1 for p in products if p["status"] == "publikováno"),
        "queue": queue,
        "recent": products[:8],
    }

"""Lokální kompozice, tisk a mockupy přímého generování (bod 127).

Modul bere kandidáta vybraného majitelem a bez Canvy z něj vyrobí
master, prodejní tiskové velikosti, delivery ZIP, náhledy a mockupy.
Text se sází jen fontem z registru s doloženou licencí. Real-ESRGAN
se použije jen tehdy, když binárka i soubory modelu existují a jejich
SHA-256 sedí s očekávanými hashi v konfiguraci; jinak se použije
poctivě označený Lanczos fallback. Po upscale běží QC brána
(bod 131): artwork se porovná se zdrojem (rozměry, téměř
černý/bílý/prázdný výstup, extrémní ztráta barevné variance,
podezřelé dlaždicování a hrubá barevná odchylka). V režimu auto
QC selhání, timeout i chyba Real-ESRGANu vedou na evidovaný
Lanczos fallback; explicitní režim realesrgan místo toho jasně
odmítne. Mockup vznikne buď jako vlastní syntetická scéna
vykreslená kódem EtsyBrowseru, nebo ze šablony s explicitní
licenční evidencí a hashem. Šablony uložené v editoru mockupů
(``automation/1_Mockup_Sablony`` + rám z ``data/mockup_templates.json``,
bod 143) se při vytváření vybírají jménem přes
``stored_mockup_templates``; použitelné jsou až s licenční evidencí
v ``data/mockup_template_licenses.json`` kryjící aktuální SHA-256
šablony, takže šablony neznámého původu dál fail-closed odmítnou.

Všechny výstupy se registrují do ``product_files`` a licenční
evidence fontu/upscaleru/mockupu kryje SHA-256 finálních, resp.
marketingových souborů. Provenance se po výrobě exportuje znovu.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from PIL import (
    Image,
    ImageChops,
    ImageCms,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
    ImageStat,
    UnidentifiedImageError,
)

from manager import generation_evidence, publication
from src import print_sizes as print_size_defs

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FONT_REGISTRY_PATH = PROJECT_ROOT / "data" / "font_registry.json"
FONT_REGISTRY_SCHEMA_VERSION = 1
# Uložené šablony editoru mockupů (bod 143): PNG + kalibrace rámu
# z GUI editoru a samostatný registr licenční evidence, aby uložení
# rámu v editoru evidenci nikdy nepřepsalo.
MOCKUP_TEMPLATES_DIR = PROJECT_ROOT / "automation" / "1_Mockup_Sablony"
MOCKUP_TEMPLATES_JSON = PROJECT_ROOT / "data" / "mockup_templates.json"
MOCKUP_TEMPLATE_LICENSES_PATH = (
    PROJECT_ROOT / "data" / "mockup_template_licenses.json")
MOCKUP_TEMPLATE_LICENSES_SCHEMA_VERSION = 1
MAX_TEMPLATE_MOCKUPS = 8
COMPOSITION_SCHEMA_VERSION = 1
QUALITY_CONTROL_SCHEMA_VERSION = 1
# QC prahy (bod 131) jsou záměrně konzervativní a zdrojově relativní:
# legitimní minimalistický poster (téměř bílý/černý, opakující se
# vzor, nízká variance) nesmí selhat jen proto, že tak vypadá už
# zdroj. Selhání nastane až při hrubé změně proti zdroji.
_QC_COMMON_MAX = 256
_QC_TILING_MAX = 128
_QC_THRESHOLDS = {
    "near_black_luminance_max": 10,
    "near_white_luminance_min": 245,
    "near_solid_fraction": 0.985,
    "source_near_solid_fraction_max": 0.90,
    "flat_output_color_std_max": 1.5,
    "flat_source_color_std_min": 12.0,
    "variance_source_min": 100.0,
    "variance_ratio_min": 0.10,
    "mean_abs_color_error_max": 40.0,
    "tiling_output_shift_mad_max": 4.0,
    "tiling_source_shift_mad_min": 16.0,
    "tiling_mad_ratio_max": 0.25,
    "aspect_ratio_relative_diff_max": 0.02,
}
REAL_ESRGAN_LICENSE = "BSD-3-Clause"
REAL_ESRGAN_LICENSE_URL = (
    "https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE")
REAL_ESRGAN_VERIFIED_ON = "2026-12-22"
PILLOW_LICENSE = "MIT-CMU (HPND)"
PILLOW_LICENSE_URL = "https://github.com/python-pillow/Pillow/blob/main/LICENSE"
ALLOWED_USE = "prodej digitálního wall-art produktu"
_FONT_EXTS = {".ttf", ".otf", ".ttc"}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_FONT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _clean(value) -> str:
    return str(value or "").strip()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, document: dict) -> None:
    _atomic_write_bytes(
        path, (json.dumps(document, ensure_ascii=False, indent=2)
               + "\n").encode("utf-8"))


def _in_roots(path: Path, roots) -> bool:
    if not roots:
        return True
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(Path(root).resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def _existing_allowed_file(raw, label: str, roots=None) -> Path:
    text = _clean(raw)
    if not text:
        raise ValueError(f"{label} chybí.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"{label} neexistuje: {path}")
    if not _in_roots(path, roots):
        raise ValueError(
            f"{label} je mimo povolené kořeny: {path}. Ulož soubor do "
            "skladu produktu, data/ projektu nebo archivu.")
    return path


def _validate_evidence_fields(entry: dict, label: str) -> dict:
    if not isinstance(entry, dict):
        raise ValueError(f"{label} musí být objekt licenční evidence.")
    result = {}
    for field in ("source", "license", "proof_path", "allowed_use"):
        value = _clean(entry.get(field) or entry.get(
            "license_name" if field == "license" else field))
        if not value:
            raise ValueError(f"{label} chybí pole {field}.")
        result[field] = value
    if not publication.allowed_use_ok(result["allowed_use"]):
        raise ValueError(
            f"{label} allowed_use musí být povolená hodnota "
            f"komerčního prodeje, ne {result['allowed_use']!r}.")
    for field in ("author", "license_url", "verified_on", "restrictions"):
        value = _clean(entry.get(field))
        if value:
            result[field] = value
    return result


# ---------------------------------------------------------------------------
# Registr licencovaných fontů
# ---------------------------------------------------------------------------

def _load_font_registry(registry_path=None) -> dict:
    path = Path(registry_path or FONT_REGISTRY_PATH)
    if not path.is_file():
        return {"schema_version": FONT_REGISTRY_SCHEMA_VERSION, "fonts": []}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Registr fontů nelze přečíst: {path} ({exc})") from exc
    if not isinstance(document, dict) \
            or not isinstance(document.get("fonts"), list):
        raise ValueError(f"Registr fontů má neplatný formát: {path}")
    return document


def validate_font_entry(entry: dict, *, allowed_roots=None) -> dict:
    """Ověří font, doklad licence, komerční použití a SHA-256."""
    if not isinstance(entry, dict):
        raise ValueError("Záznam fontu musí být objekt.")
    font_id = _clean(entry.get("id")).lower()
    if not _FONT_ID_RE.fullmatch(font_id):
        raise ValueError(
            "id fontu musí mít 2–64 znaků a-z, 0-9, pomlčku nebo "
            "podtržítko.")
    name = _clean(entry.get("name"))
    if not name:
        raise ValueError("Záznam fontu chybí name.")
    evidence = _validate_evidence_fields(entry, f"Font {font_id}")
    font_path = _existing_allowed_file(
        entry.get("path"), f"Soubor fontu {font_id}", allowed_roots)
    if font_path.suffix.lower() not in _FONT_EXTS:
        raise ValueError(
            f"Font {font_id} musí být TTF/OTF/TTC, ne "
            f"{font_path.suffix or 'bez přípony'}.")
    proof_path = _existing_allowed_file(
        evidence["proof_path"], f"Doklad licence fontu {font_id}",
        allowed_roots)
    digest = publication.sha256_file(font_path)
    expected = _clean(entry.get("sha256")).lower()
    if expected and expected != digest:
        raise ValueError(
            f"SHA-256 fontu {font_id} nesedí s registrem: "
            f"{digest} != {expected}.")
    try:
        ImageFont.truetype(str(font_path), 32)
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Font {font_id} nelze načíst přes Pillow: {exc}") from exc
    return {
        "id": font_id,
        "name": name,
        "path": str(font_path),
        "sha256": digest,
        **evidence,
        "proof_path": str(proof_path),
    }


def list_fonts(*, registry_path=None, allowed_roots=None) -> dict:
    """Seznam registrovaných fontů včetně chyb neplatných záznamů."""
    document = _load_font_registry(registry_path)
    fonts = []
    errors = []
    for entry in document["fonts"]:
        try:
            fonts.append(validate_font_entry(
                entry, allowed_roots=allowed_roots))
        except ValueError as exc:
            errors.append({
                "id": _clean((entry or {}).get("id")) or None,
                "error": str(exc),
            })
    return {
        "registry_path": str(Path(registry_path or FONT_REGISTRY_PATH)),
        "schema_version": document.get("schema_version"),
        "count": len(fonts),
        "fonts": fonts,
        "errors": errors,
    }


def get_font(font_id: str, *, registry_path=None,
             allowed_roots=None) -> dict:
    wanted = _clean(font_id).lower()
    document = _load_font_registry(registry_path)
    for entry in document["fonts"]:
        if _clean((entry or {}).get("id")).lower() == wanted:
            return validate_font_entry(
                entry, allowed_roots=allowed_roots)
    raise ValueError(
        f"Font {wanted!r} není v registru licencovaných fontů. "
        "Nejdřív ho zaregistruj s dokladem licence.")


def register_font(entry: dict, *, registry_path=None,
                  allowed_roots=None) -> dict:
    """Zaregistruje/aktualizuje font v data/font_registry.json."""
    validated = validate_font_entry(entry, allowed_roots=allowed_roots)
    path = Path(registry_path or FONT_REGISTRY_PATH)
    document = _load_font_registry(path)
    fonts = [item for item in document["fonts"]
             if _clean((item or {}).get("id")).lower()
             != validated["id"]]
    fonts.append(validated)
    fonts.sort(key=lambda item: item["id"])
    _atomic_write_json(path, {
        "schema_version": FONT_REGISTRY_SCHEMA_VERSION,
        "fonts": fonts,
    })
    return {"font": validated, "registry_path": str(path),
            "count": len(fonts)}



# ---------------------------------------------------------------------------
# Uložené šablony editoru mockupů (bod 143)
# ---------------------------------------------------------------------------

def _mockup_paths(templates_dir=None, templates_json=None,
                  license_registry_path=None) -> tuple:
    return (
        Path(templates_dir or MOCKUP_TEMPLATES_DIR),
        Path(templates_json or MOCKUP_TEMPLATES_JSON),
        Path(license_registry_path or MOCKUP_TEMPLATE_LICENSES_PATH),
    )


def _stored_template_file(name, templates_dir=None) -> Path:
    """Bezpečně vyřeší PNG šablonu editoru; jen holé jméno souboru."""
    clean = _clean(name)
    if (not clean or clean in (".", "..") or "/" in clean
            or "\\" in clean or Path(clean).suffix.lower() != ".png"):
        raise ValueError(
            f"Neplatné jméno uložené šablony mockupu: {clean!r}. "
            "Použij jméno z mockup_templates, např. sablona_byt_1.png.")
    base = Path(templates_dir or MOCKUP_TEMPLATES_DIR).resolve()
    path = (base / clean).resolve()
    if path.parent != base or not path.is_file():
        raise ValueError(
            f"Uložená šablona mockupu {clean} neexistuje v {base}. "
            "Seznam je v mockup_templates.")
    return path


def _load_mockup_template_configs(templates_json=None) -> dict:
    """filename -> {category, config} z data/mockup_templates.json."""
    _dir, json_path, _licenses = _mockup_paths(
        templates_json=templates_json)
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Konfiguraci šablon mockupů nelze přečíst: "
            f"{json_path} ({exc})") from exc
    index = {}
    if isinstance(data, dict):
        for category, configs in data.items():
            if not isinstance(configs, list):
                continue
            for cfg in configs:
                if isinstance(cfg, dict) and cfg.get("filename"):
                    index[str(cfg["filename"])] = {
                        "category": str(category), "config": cfg}
    return index


def _load_mockup_template_licenses(license_registry_path=None) -> dict:
    _dir, _json, path = _mockup_paths(
        license_registry_path=license_registry_path)
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Registr licencí šablon mockupů nelze přečíst: "
            f"{path} ({exc})") from exc
    templates = document.get("templates") if isinstance(
        document, dict) else None
    if not isinstance(templates, dict):
        raise ValueError(
            f"Registr licencí šablon mockupů má neplatný formát: {path}")
    return templates


def _template_ratio(config) -> float | None:
    if not isinstance(config, dict):
        return None
    try:
        if (config.get("w") or config.get("width")) and (
                config.get("h") or config.get("height")):
            return (float(config.get("w") or config["width"])
                    / float(config.get("h") or config["height"]))
        corners = config.get("corners")
        if corners:
            xs = [float(point[0]) for point in corners]
            ys = [float(point[1]) for point in corners]
            return (max(xs) - min(xs)) / max(max(ys) - min(ys), 1)
    except (TypeError, ValueError, ZeroDivisionError, IndexError):
        return None
    return None


def validate_stored_mockup_template_license(
        name, entry, *, templates_dir=None, templates_json=None,
        allowed_roots=None) -> dict:
    """Ověří licenční evidenci uložené šablony bez zápisu.

    Šablona musí existovat a mít v editoru uložený rám; evidence musí
    mít zdroj, licenci, existující doklad v povolených kořenech a
    komerční allowed_use. SHA-256 se spočítá z aktuálního souboru a
    případný evidovaný hash s ním musí sedět.
    """
    path = _stored_template_file(name, templates_dir)
    configs = _load_mockup_template_configs(templates_json)
    if path.name not in configs:
        raise ValueError(
            f"Šablona {path.name} nemá v editoru uložený rám "
            "(data/mockup_templates.json); nejdřív ho kalibruj "
            "v editoru mockupů.")
    if not isinstance(entry, dict):
        raise ValueError(
            "Licenční evidence šablony musí být objekt se source, "
            "license, proof_path a allowed_use.")
    evidence = _validate_evidence_fields(
        entry, f"Licence šablony {path.name}")
    proof_path = _existing_allowed_file(
        evidence["proof_path"],
        f"Doklad licence šablony {path.name}", allowed_roots)
    digest = publication.sha256_file(path)
    expected = _clean(entry.get("sha256")).lower()
    if expected and expected != digest:
        raise ValueError(
            f"SHA-256 šablony {path.name} nesedí s evidencí: "
            f"{digest} != {expected}.")
    return {
        **evidence,
        "proof_path": str(proof_path),
        "sha256": digest,
    }


def register_stored_mockup_template_license(
        name, entry, *, templates_dir=None, templates_json=None,
        license_registry_path=None, allowed_roots=None) -> dict:
    """Zaregistruje/aktualizuje licenci uložené šablony (bod 143)."""
    validated = validate_stored_mockup_template_license(
        name, entry, templates_dir=templates_dir,
        templates_json=templates_json, allowed_roots=allowed_roots)
    _dir, _json, path = _mockup_paths(
        license_registry_path=license_registry_path)
    templates = _load_mockup_template_licenses(path)
    templates[_clean(name)] = validated
    _atomic_write_json(path, {
        "schema_version": MOCKUP_TEMPLATE_LICENSES_SCHEMA_VERSION,
        "templates": dict(sorted(templates.items())),
    })
    return {
        "template": _clean(name),
        "license": validated,
        "registry_path": str(path),
        "count": len(templates),
    }


def _stored_template_entry(name, path, configs, licenses, *,
                           templates_json=None,
                           allowed_roots=None) -> dict:
    entry = configs.get(name)
    config = entry["config"] if entry else None
    category = entry["category"] if entry else ""
    mode = ("none" if config is None else
            "perspective" if "corners" in config else "rect")
    ratio = _template_ratio(config)
    blockers = []
    if config is None:
        blockers.append(
            "chybí rám uložený v editoru mockupů "
            "(data/mockup_templates.json)")
    raw_license = licenses.get(name)
    license_evidence = None
    if not isinstance(raw_license, dict):
        license_status = "missing"
        blockers.append(
            "chybí licenční evidence v "
            "data/mockup_template_licenses.json (původ/licence "
            "šablony nejsou doložené)")
    else:
        try:
            license_evidence = validate_stored_mockup_template_license(
                name, raw_license, templates_dir=path.parent,
                templates_json=templates_json,
                allowed_roots=allowed_roots)
        except ValueError as exc:
            license_status = "invalid"
            blockers.append(str(exc))
        else:
            license_status = "verified"
    return {
        "name": name,
        "category": category,
        "mode": mode,
        "mode_label": {
            "none": "bez konfigurace",
            "perspective": "perspektiva (4 rohy)",
            "rect": "obdélník",
        }[mode],
        "configured": config is not None,
        "config": config,
        "ratio": round(ratio, 2) if ratio else None,
        "panorama": bool(ratio and ratio >= 1.6),
        "sha256": publication.sha256_file(path),
        "license_status": license_status,
        "license": license_evidence,
        "usable_for_creation": not blockers,
        "blockers": blockers,
    }


def list_stored_mockup_templates(
        *, templates_dir=None, templates_json=None,
        license_registry_path=None, allowed_roots=None) -> dict:
    """Šablony editoru mockupů vč. stavu licence a použitelnosti.

    ``usable_for_creation`` je True jen pro šablonu s rámem uloženým
    v editoru a ověřenou licenční evidencí kryjící aktuální SHA-256;
    ostatní se při vytváření fail-closed odmítnou a důvod je
    v ``blockers``.
    """
    base, json_path, licenses_path = _mockup_paths(
        templates_dir, templates_json, license_registry_path)
    configs = _load_mockup_template_configs(json_path)
    licenses = _load_mockup_template_licenses(licenses_path)
    templates = []
    if base.is_dir():
        for path in sorted(base.iterdir()):
            if not path.is_file() or path.suffix.lower() != ".png":
                continue
            templates.append(_stored_template_entry(
                path.name, path, configs, licenses,
                templates_json=json_path,
                allowed_roots=allowed_roots))
    return {
        "templates_dir": str(base),
        "templates_json": str(json_path),
        "license_registry_path": str(licenses_path),
        "count": len(templates),
        "usable_count": sum(
            1 for item in templates if item["usable_for_creation"]),
        "templates": templates,
    }


def get_stored_mockup_template(
        name, *, templates_dir=None, templates_json=None,
        license_registry_path=None, allowed_roots=None) -> dict:
    """Detail jedné uložené šablony vč. licence a blockerů."""
    path = _stored_template_file(name, templates_dir)
    _base, json_path, licenses_path = _mockup_paths(
        templates_dir, templates_json, license_registry_path)
    return _stored_template_entry(
        path.name, path,
        _load_mockup_template_configs(json_path),
        _load_mockup_template_licenses(licenses_path),
        templates_json=json_path, allowed_roots=allowed_roots)


def resolve_stored_mockup_template(
        name, *, templates_dir=None, templates_json=None,
        license_registry_path=None, allowed_roots=None) -> dict:
    """Uložená šablona jako normalizovaná šablona kompozice.

    Rám se bere z editoru (data/mockup_templates.json), licence
    z registru bodu 143. Bez rámu nebo ověřené licence ValueError
    s přesným důvodem; nic se tiše nenahradí syntetickou scénou.
    """
    detail = get_stored_mockup_template(
        name, templates_dir=templates_dir,
        templates_json=templates_json,
        license_registry_path=license_registry_path,
        allowed_roots=allowed_roots)
    if not detail["usable_for_creation"]:
        raise ValueError(
            f"Uloženou šablonu {detail['name']} nelze při vytváření "
            "použít: " + "; ".join(detail["blockers"])
            + ". Doplň evidenci v editoru mockupů (licence šablony), "
            "nebo vyber jinou šablonu z mockup_templates.")
    path = _stored_template_file(detail["name"], templates_dir)
    evidence = detail["license"]
    return {
        "stored_template": detail["name"],
        "category": detail["category"],
        "template_path": str(path),
        "sha256": detail["sha256"],
        "config": detail["config"],
        **evidence,
    }

# ---------------------------------------------------------------------------
# Upscaler: ověřený Real-ESRGAN nebo poctivý Lanczos fallback
# ---------------------------------------------------------------------------

def _upscaler_config(config=None) -> dict:
    raw = config if isinstance(config, dict) else {}
    image = raw.get("image") if isinstance(raw.get("image"), dict) else raw
    return image if isinstance(image, dict) else {}


def _expected_hashes(config: dict) -> dict:
    raw = config.get("upscaler_expected_sha256") \
        or config.get("expected_sha256") or {}
    if isinstance(raw, dict):
        return {_clean(key): _clean(value).lower()
                for key, value in raw.items() if _clean(key)}
    if isinstance(raw, list):
        result = {}
        for item in raw:
            if isinstance(item, dict) and item.get("name"):
                result[_clean(item["name"])] = _clean(
                    item.get("sha256")).lower()
        return result
    return {}


def upscaler_diagnostics(config=None, *, allowed_roots=None,
                         benchmark: bool = False) -> dict:
    """Diagnostika Real-ESRGAN bez generování kandidátů.

    ``verified`` je True jen s existující spustitelnou binárkou,
    oběma soubory modelu a očekávanými SHA-256 v konfiguraci, které
    sedí. Bez toho kompozice v režimu auto použije Lanczos a režim
    realesrgan odmítne, místo aby předstíral AI upscale.
    """
    cfg = _upscaler_config(config)
    if allowed_roots:
        allowed_roots = [*allowed_roots, PROJECT_ROOT / "tools"]
    configured_mode = _clean(
        cfg.get("upscaler") or cfg.get("mode") or "none").lower()
    model = _clean(cfg.get("upscaler_model") or cfg.get("model")
                   or "realesrgan-x4plus")
    raw_path = _clean(cfg.get("upscaler_path") or cfg.get("path")
                      or "tools/realesrgan/realesrgan-ncnn-vulkan")
    binary = Path(raw_path).expanduser()
    if not binary.is_absolute():
        binary = PROJECT_ROOT / binary
    binary = binary.resolve()
    blockers = []
    if configured_mode not in {"none", "lanczos", "realesrgan", "auto"}:
        blockers.append(
            f"neznámý režim upscaleru v konfiguraci: {configured_mode}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", model):
        blockers.append(f"neplatný název modelu Real-ESRGAN: {model}")
    binary_exists = binary.is_file()
    binary_executable = binary_exists and os.access(binary, os.X_OK)
    if not binary_exists:
        blockers.append(f"binárka Real-ESRGAN neexistuje: {binary}")
    elif not binary_executable:
        blockers.append(f"binárka Real-ESRGAN není spustitelná: {binary}")
    if binary_exists and allowed_roots \
            and not _in_roots(binary, allowed_roots):
        blockers.append(f"binárka Real-ESRGAN je mimo povolené kořeny: {binary}")
    models_dir = binary.parent / "models"
    model_files = []
    expected = _expected_hashes(cfg)
    for suffix in (".param", ".bin"):
        path = models_dir / f"{model}{suffix}"
        exists = path.is_file()
        digest = publication.sha256_file(path) if exists else None
        expected_digest = expected.get(path.name) or expected.get(suffix)
        matches = bool(
            exists and expected_digest
            and _SHA256_RE.fullmatch(expected_digest)
            and digest == expected_digest)
        model_files.append({
            "name": path.name,
            "path": str(path),
            "exists": exists,
            "size_bytes": path.stat().st_size if exists else None,
            "sha256": digest,
            "expected_sha256": expected_digest or None,
            "hash_matches_expected": matches,
        })
        if not exists:
            blockers.append(f"soubor modelu Real-ESRGAN chybí: {path}")
        elif not expected_digest:
            blockers.append(
                f"konfigurace nemá očekávaný SHA-256 pro {path.name}")
        elif not matches:
            blockers.append(
                f"SHA-256 modelu {path.name} nesedí s konfigurací")
        if exists and allowed_roots and not _in_roots(path, allowed_roots):
            blockers.append(
                f"soubor modelu Real-ESRGAN je mimo povolené kořeny: {path}")
    proof_raw = _clean(cfg.get("upscaler_license_proof_path")
                       or cfg.get("license_proof_path"))
    proof_path = None
    if proof_raw:
        try:
            proof_path = str(_existing_allowed_file(
                proof_raw, "Doklad licence Real-ESRGAN", allowed_roots))
        except ValueError as exc:
            blockers.append(str(exc))
    verified = not blockers
    result = {
        "configured_mode": configured_mode,
        "model": model,
        "binary_path": str(binary),
        "binary_exists": binary_exists,
        "binary_executable": binary_executable,
        "binary_sha256": (publication.sha256_file(binary)
                          if binary_exists else None),
        "binary_size_bytes": binary.stat().st_size if binary_exists else None,
        "models_dir": str(models_dir),
        "model_files": model_files,
        "license": REAL_ESRGAN_LICENSE,
        "license_url": REAL_ESRGAN_LICENSE_URL,
        "license_verified_on": REAL_ESRGAN_VERIFIED_ON,
        "license_proof_path": proof_path,
        "verified": verified,
        "ready": verified,
        "blockers": blockers,
        "fallback": {
            "method": "lanczos",
            "label": "Lanczos (Pillow), ne AI upscale",
            "license": PILLOW_LICENSE,
            "license_url": PILLOW_LICENSE_URL,
        },
        "timeout_seconds": cfg.get("upscaler_timeout") or cfg.get("timeout")
        or 900,
        "gpu_id": cfg.get("upscaler_gpu", cfg.get("gpu_id")),
    }
    if benchmark:
        if not verified:
            result["benchmark"] = {
                "ok": False,
                "error": "Benchmark běží jen pro ověřený Real-ESRGAN.",
            }
        else:
            started = time.monotonic()
            try:
                output = _run_realesrgan(
                    Image.new("RGB", (64, 64), (120, 130, 140)), result)
                result["benchmark"] = {
                    "ok": True,
                    "input_size": [64, 64],
                    "output_size": list(output.size),
                    "elapsed_seconds": round(
                        time.monotonic() - started, 3),
                    "memory": "neměřeno; model a binárka viz velikosti výše",
                }
            except Exception as exc:  # noqa: BLE001 - diagnostika hlásí důvod
                result["benchmark"] = {"ok": False, "error": str(exc)}
    return result


def _run_realesrgan(image: Image.Image, diagnostics: dict) -> Image.Image:
    binary = Path(diagnostics["binary_path"])
    model = diagnostics["model"]
    timeout = float(diagnostics.get("timeout_seconds") or 900)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 3600:
        raise ValueError("Timeout Real-ESRGAN musí být 1–3600 sekund.")
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        input_path = tmp / "input.png"
        output_path = tmp / "output.png"
        image.convert("RGB").save(input_path, "PNG")
        command = [
            str(binary), "-i", str(input_path), "-o", str(output_path),
            "-n", model, "-m", diagnostics["models_dir"], "-s", "4",
            "-t", "256",
        ]
        gpu_id = diagnostics.get("gpu_id")
        if gpu_id not in (None, ""):
            command += ["-g", str(gpu_id)]
        try:
            completed = subprocess.run(
                command, cwd=str(binary.parent), stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, timeout=timeout,
                check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"Real-ESRGAN překročil timeout {timeout:g} s.") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()[-500:]
            raise RuntimeError(
                f"Real-ESRGAN skončil s kódem {completed.returncode}: "
                f"{detail}")
        if not output_path.is_file():
            raise RuntimeError("Real-ESRGAN nevytvořil výstupní soubor.")
        with Image.open(output_path) as output:
            output.load()
            result = output.convert("RGB")
    expected = (image.width * 4, image.height * 4)
    if result.size != expected:
        raise RuntimeError(
            f"Real-ESRGAN vrátil {result.width}x{result.height}, "
            f"očekáváno {expected[0]}x{expected[1]}.")
    return result


def _qc_fit_size(size: tuple, max_dimension: int) -> tuple:
    width, height = int(size[0]), int(size[1])
    scale = min(1.0, max_dimension / max(width, height))
    return (max(1, round(width * scale)),
            max(1, round(height * scale)))


def _qc_image_stats(small: Image.Image) -> dict:
    """Statistiky zmenšeniny pro QC; všechny hodnoty JSON-serializovatelné."""
    stat = ImageStat.Stat(small)
    luminance = small.convert("L")
    lum_stat = ImageStat.Stat(luminance)
    histogram = luminance.histogram()
    pixels = max(1, small.width * small.height)
    near_black = sum(
        histogram[:_QC_THRESHOLDS["near_black_luminance_max"] + 1])
    near_white = sum(
        histogram[_QC_THRESHOLDS["near_white_luminance_min"]:])
    color_variance = sum(stat.var) / len(stat.var)
    return {
        "mean_rgb": [round(value, 3) for value in stat.mean],
        "std_rgb": [round(value, 3) for value in stat.stddev],
        "color_variance": round(color_variance, 3),
        "color_std": round(math.sqrt(color_variance), 3),
        "luminance_mean": round(lum_stat.mean[0], 3),
        "luminance_std": round(lum_stat.stddev[0], 3),
        "near_black_fraction": round(near_black / pixels, 6),
        "near_white_fraction": round(near_white / pixels, 6),
    }


def _qc_mean_abs_diff(first: Image.Image, second: Image.Image) -> float:
    """Průměrná absolutní odchylka na kanál (0–255), počítaná přes histogram."""
    histogram = ImageChops.difference(first, second).histogram()
    channels = len(first.getbands())
    total = sum(
        (index % 256) * count for index, count in enumerate(histogram))
    return total / max(1, first.width * first.height * channels)


def _qc_tiling(source: Image.Image, output: Image.Image) -> dict:
    """Hledá podezřelé opakování: posun, po kterém je výstup téměř
    totožný sám se sebou, zatímco zdroj při stejném posunu totožný
    není. Zdrojově relativní porovnání chrání legitimní opakující
    se vzory i hladké minimalistické plochy před falešným poplachem.
    """
    size = _qc_fit_size(source.size, _QC_TILING_MAX)
    source_gray = source.resize(size, Image.Resampling.LANCZOS) \
        .convert("L")
    output_gray = output.resize(size, Image.Resampling.LANCZOS) \
        .convert("L")
    width, height = size
    best = None
    shifts = [(dx, 0) for dx in range(4, width // 2 + 1)]
    shifts += [(0, dy) for dy in range(4, height // 2 + 1)]
    for dx, dy in shifts:
        box_first = (0, 0, width - dx, height - dy)
        box_second = (dx, dy, width, height)
        source_mad = _qc_mean_abs_diff(
            source_gray.crop(box_first), source_gray.crop(box_second))
        if source_mad < _QC_THRESHOLDS["tiling_source_shift_mad_min"]:
            continue
        output_mad = _qc_mean_abs_diff(
            output_gray.crop(box_first), output_gray.crop(box_second))
        candidate = {
            "shift": [dx, dy],
            "output_shift_mad": round(output_mad, 3),
            "source_shift_mad": round(source_mad, 3),
            "mad_ratio": round(output_mad / source_mad, 6),
            "overlap_fraction": round(
                (width - dx) * (height - dy) / (width * height), 6),
        }
        if best is None or (
                candidate["output_shift_mad"], candidate["mad_ratio"]) < (
                best["output_shift_mad"], best["mad_ratio"]):
            best = candidate
    suspected = bool(best) and (
        best["output_shift_mad"]
        <= _QC_THRESHOLDS["tiling_output_shift_mad_max"]
        and best["mad_ratio"] <= _QC_THRESHOLDS["tiling_mad_ratio_max"])
    return {
        "suspected": suspected,
        "sample_size": list(size),
        "shift": best["shift"] if best else None,
        "output_shift_mad": best["output_shift_mad"] if best else None,
        "source_shift_mad": best["source_shift_mad"] if best else None,
        "mad_ratio": best["mad_ratio"] if best else None,
        "overlap_fraction": best["overlap_fraction"] if best else None,
    }


def quality_control_upscale(source: Image.Image, output: Image.Image, *,
                            expected_size=None) -> dict:
    """QC artworku po upscale proti zdroji (bod 131).

    Porovnává se na společné zmenšené velikosti, takže legitimní
    vyhlazení při zvětšení samo o sobě nevadí. Kontroly: rozměry
    (resp. poměr stran bez ``expected_size``), téměř černý/bílý/
    prázdný výstup, extrémní ztráta barevné variance, podezřelé
    dlaždicování/opakování a hrubá barevná odchylka. Všechny
    prahy jsou konzervativní a relativní vůči zdroji, aby
    minimalistický poster neprošel jen proto, že je minimalistický
    už zdroj. Vrací JSON-serializovatelné metriky včetně selhání;
    sama o sobě nic neodmítá — rozhodnutí dělá ``_upscale_image``.
    """
    source_rgb = source.convert("RGB")
    output_rgb = output.convert("RGB")
    expected = (tuple(int(value) for value in expected_size)
                if expected_size else None)
    common_size = _qc_fit_size(source_rgb.size, _QC_COMMON_MAX)
    source_small = source_rgb.resize(
        common_size, Image.Resampling.LANCZOS)
    output_small = output_rgb.resize(
        common_size, Image.Resampling.LANCZOS)
    source_stats = _qc_image_stats(source_small)
    output_stats = _qc_image_stats(output_small)
    mean_abs_error = _qc_mean_abs_diff(source_small, output_small)
    mean_rgb_delta = [
        round(output_stats["mean_rgb"][index]
              - source_stats["mean_rgb"][index], 3)
        for index in range(3)]
    variance_ratio = (
        round(output_stats["color_variance"]
              / source_stats["color_variance"], 6)
        if source_stats["color_variance"] > 0 else None)
    luminance_std_ratio = (
        round(output_stats["luminance_std"]
              / source_stats["luminance_std"], 6)
        if source_stats["luminance_std"] > 0 else None)
    tiling = _qc_tiling(source_rgb, output_rgb)
    thresholds = _QC_THRESHOLDS
    if output_stats["color_std"] \
            <= thresholds["flat_output_color_std_max"]:
        # Plochý výstup je triviálně totožný po každém posunu; to
        # není důkaz dlaždicování a kryjí ho near_black/near_white/
        # empty_or_flat, takže dlaždicování zvlášť nehlásíme.
        tiling = {**tiling, "suspected": False}
    failures = []

    def fail(code: str, message: str, value, threshold) -> None:
        failures.append({
            "code": code, "message": message,
            "value": value, "threshold": threshold,
        })

    if expected is not None and output_rgb.size != expected:
        fail("dimensions",
             f"Rozměry výstupu {output_rgb.width}x{output_rgb.height} "
             f"nesedí s očekávanými {expected[0]}x{expected[1]}.",
             list(output_rgb.size), list(expected))
    elif expected is None:
        source_aspect = source_rgb.width / source_rgb.height
        output_aspect = output_rgb.width / output_rgb.height
        aspect_diff = abs(output_aspect - source_aspect) / source_aspect
        if aspect_diff > thresholds["aspect_ratio_relative_diff_max"]:
            fail("dimensions",
                 "Poměr stran výstupu se hrubě liší od zdroje "
                 f"({output_rgb.width}x{output_rgb.height} proti "
                 f"{source_rgb.width}x{source_rgb.height}).",
                 round(aspect_diff, 6),
                 thresholds["aspect_ratio_relative_diff_max"])
    if output_stats["near_black_fraction"] \
            >= thresholds["near_solid_fraction"] \
            and source_stats["near_black_fraction"] \
            < thresholds["source_near_solid_fraction_max"]:
        fail("near_black",
             "Výstup je téměř celý černý, zdroj černý není "
             f"(podíl téměř černých pixelů "
             f"{output_stats['near_black_fraction']:.3f} proti "
             f"{source_stats['near_black_fraction']:.3f} ve zdroji).",
             output_stats["near_black_fraction"],
             thresholds["near_solid_fraction"])
    if output_stats["near_white_fraction"] \
            >= thresholds["near_solid_fraction"] \
            and source_stats["near_white_fraction"] \
            < thresholds["source_near_solid_fraction_max"]:
        fail("near_white",
             "Výstup je téměř celý bílý, zdroj bílý není "
             f"(podíl téměř bílých pixelů "
             f"{output_stats['near_white_fraction']:.3f} proti "
             f"{source_stats['near_white_fraction']:.3f} ve zdroji).",
             output_stats["near_white_fraction"],
             thresholds["near_solid_fraction"])
    if output_stats["color_std"] <= thresholds["flat_output_color_std_max"] \
            and source_stats["color_std"] \
            >= thresholds["flat_source_color_std_min"]:
        fail("empty_or_flat",
             "Výstup je prázdný/jednobarevný, zdroj má barevnou "
             f"variaci (color_std {output_stats['color_std']} proti "
             f"{source_stats['color_std']} ve zdroji).",
             output_stats["color_std"],
             thresholds["flat_output_color_std_max"])
    if source_stats["color_variance"] >= thresholds["variance_source_min"] \
            and variance_ratio is not None \
            and variance_ratio < thresholds["variance_ratio_min"]:
        fail("color_variance_loss",
             "Extrémní ztráta barevné variance proti zdroji "
             f"(poměr variancí {variance_ratio}).",
             variance_ratio, thresholds["variance_ratio_min"])
    if tiling["suspected"]:
        fail("suspected_tiling",
             "Podezřelé dlaždicování/opakování: po posunu "
             f"{tiling['shift']} je výstup téměř totožný sám se "
             f"sebou (MAD {tiling['output_shift_mad']}), zdroj při "
             f"stejném posunu totožný není "
             f"(MAD {tiling['source_shift_mad']}).",
             tiling["output_shift_mad"],
             thresholds["tiling_output_shift_mad_max"])
    if mean_abs_error > thresholds["mean_abs_color_error_max"]:
        fail("color_deviation",
             "Hrubá barevná odchylka od zdroje po zmenšení na "
             f"společnou velikost (průměrná absolutní odchylka "
             f"{round(mean_abs_error, 3)} z 255).",
             round(mean_abs_error, 3),
             thresholds["mean_abs_color_error_max"])
    return {
        "schema_version": QUALITY_CONTROL_SCHEMA_VERSION,
        "status": "fail" if failures else "pass",
        "passed": not failures,
        "source_size": list(source_rgb.size),
        "output_size": list(output_rgb.size),
        "expected_size": list(expected) if expected else None,
        "common_size": list(common_size),
        "source": source_stats,
        "output": output_stats,
        "comparison": {
            "mean_abs_color_error": round(mean_abs_error, 3),
            "mean_rgb_delta": mean_rgb_delta,
            "max_abs_mean_rgb_delta": max(
                abs(value) for value in mean_rgb_delta),
            "color_variance_ratio": variance_ratio,
            "luminance_std_ratio": luminance_std_ratio,
            "tiling": tiling,
        },
        "thresholds": dict(thresholds),
        "failures": failures,
    }


def _qc_failure_summary(quality_control: dict) -> str:
    return "; ".join(
        f"{failure['code']}: {failure['message']}"
        for failure in quality_control.get("failures") or [])


def _lanczos_upscale(image: Image.Image, target: tuple, *,
                     requested_mode: str, diagnostics: dict,
                     needs_upscale: bool, fallback_reason=None,
                     real_esrgan_attempt=None) -> tuple:
    """Lanczos na cílovou velikost + QC; QC selhání je tvrdá chyba,
    protože Lanczos proti zdroji hrubě selhat nesmí (jinak je
    poškozený už vstup nebo samotná kompozice)."""
    result = image.resize(target, Image.Resampling.LANCZOS)
    if needs_upscale:
        result = result.filter(ImageFilter.DETAIL).filter(
            ImageFilter.UnsharpMask(radius=2.0, percent=120, threshold=2))
    quality_control = quality_control_upscale(
        image, result, expected_size=target)
    if not quality_control["passed"]:
        prefix = f"{fallback_reason} " if fallback_reason else ""
        raise RuntimeError(
            prefix + "QC brána selhala i pro Lanczos výstup, "
            "kompozice se nevyrobí: "
            + _qc_failure_summary(quality_control))
    return result, {
        "method": "lanczos",
        "label": "Lanczos (Pillow), ne AI upscale",
        "used": True,
        "requested_mode": requested_mode,
        "license": PILLOW_LICENSE,
        "license_url": PILLOW_LICENSE_URL,
        "fallback_reason": fallback_reason,
        "real_esrgan_verified": diagnostics["verified"],
        "real_esrgan_blockers": diagnostics["blockers"],
        "real_esrgan_attempt": real_esrgan_attempt,
        "quality_control": quality_control,
    }


def _upscale_image(image: Image.Image, target_size, *,
                   requested_mode: str, diagnostics: dict) -> tuple:
    """Zvětší/zmenší na cílovou velikost a vrátí (obrázek, evidence).

    Po upscale vždy běží QC brána proti zdroji (bod 131). Režim
    auto: QC selhání, timeout i chyba ověřeného Real-ESRGANu vedou
    na Lanczos fallback s evidovaným důvodem a QC metrikami
    neúspěšného pokusu. Explicitní režim realesrgan při QC
    selhání/timeoutu/chybě jasně odmítne a fallback nepoužije.
    """
    target = (int(target_size[0]), int(target_size[1]))
    if image.size == target:
        quality_control = quality_control_upscale(
            image, image, expected_size=target)
        return image.copy(), {
            "method": "none",
            "label": "bez zvětšení, zdroj už má cílovou velikost",
            "used": False,
            "requested_mode": requested_mode,
            "fallback_reason": None,
            "real_esrgan_attempt": None,
            "quality_control": quality_control,
        }
    needs_upscale = target[0] > image.width or target[1] > image.height
    if needs_upscale and requested_mode in {"auto", "realesrgan"} \
            and diagnostics["verified"]:
        started = time.monotonic()
        try:
            upscaled = _run_realesrgan(image, diagnostics)
        except (RuntimeError, OSError, ValueError,
                subprocess.TimeoutExpired) as exc:
            if requested_mode == "realesrgan":
                message = (
                    "Real-ESRGAN v explicitním režimu selhal "
                    f"({type(exc).__name__}: {exc}); Lanczos fallback "
                    "se v explicitním režimu nepoužije a kompozice "
                    "se nevyrobí.")
                if isinstance(exc, ValueError):
                    raise ValueError(message) from exc
                raise RuntimeError(message) from exc
            fallback_reason = (
                "Real-ESRGAN v režimu auto selhal "
                f"({type(exc).__name__}: {exc}); použit Lanczos "
                "fallback (Pillow), ne AI upscale.")
            return _lanczos_upscale(
                image, target, requested_mode=requested_mode,
                diagnostics=diagnostics, needs_upscale=needs_upscale,
                fallback_reason=fallback_reason,
                real_esrgan_attempt={
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "quality_control": None,
                })
        result = upscaled.resize(target, Image.Resampling.LANCZOS)
        quality_control = quality_control_upscale(
            image, result, expected_size=target)
        if not quality_control["passed"]:
            summary = _qc_failure_summary(quality_control)
            if requested_mode == "realesrgan":
                raise RuntimeError(
                    "Real-ESRGAN v explicitním režimu neprošel QC "
                    f"bránou ({summary}); Lanczos fallback se "
                    "v explicitním režimu nepoužije a kompozice se "
                    "nevyrobí.")
            fallback_reason = (
                "Real-ESRGAN v režimu auto neprošel QC bránou "
                f"({summary}); použit Lanczos fallback (Pillow), "
                "ne AI upscale.")
            return _lanczos_upscale(
                image, target, requested_mode=requested_mode,
                diagnostics=diagnostics, needs_upscale=needs_upscale,
                fallback_reason=fallback_reason,
                real_esrgan_attempt={
                    "status": "qc_failed",
                    "error_type": None,
                    "error": summary,
                    "quality_control": quality_control,
                })
        return result, {
            "method": "realesrgan",
            "label": f"Real-ESRGAN {diagnostics['model']} 4x + Lanczos "
                     "na přesnou velikost",
            "used": True,
            "requested_mode": requested_mode,
            "model": diagnostics["model"],
            "binary_sha256": diagnostics["binary_sha256"],
            "model_files": diagnostics["model_files"],
            "license": REAL_ESRGAN_LICENSE,
            "license_url": REAL_ESRGAN_LICENSE_URL,
            "license_verified_on": REAL_ESRGAN_VERIFIED_ON,
            "license_proof_path": diagnostics["license_proof_path"],
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "fallback_reason": None,
            "real_esrgan_attempt": None,
            "quality_control": quality_control,
        }
    if requested_mode == "realesrgan" and needs_upscale:
        raise ValueError(
            "Real-ESRGAN není ověřený: "
            + "; ".join(diagnostics["blockers"]))
    fallback_reason = None
    if requested_mode == "auto" and needs_upscale:
        fallback_reason = (
            "Real-ESRGAN není ověřený: "
            + "; ".join(diagnostics["blockers"]))
    return _lanczos_upscale(
        image, target, requested_mode=requested_mode,
        diagnostics=diagnostics, needs_upscale=needs_upscale,
        fallback_reason=fallback_reason)


# ---------------------------------------------------------------------------
# Normalizace voleb a obrazové operace
# ---------------------------------------------------------------------------

def _color(value, label: str, default: str) -> str:
    text = _clean(value or default)
    if not _COLOR_RE.fullmatch(text):
        raise ValueError(f"{label} musí být barva #RRGGBB, ne {text!r}.")
    return text.lower()


def _rgb(value: str) -> tuple:
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))


def _number(value, label: str, minimum: float, maximum: float,
            default: float) -> float:
    if value is None:
        return float(default)
    if isinstance(value, bool):
        raise ValueError(f"{label} musí být číslo {minimum}–{maximum}.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{label} musí být číslo {minimum}–{maximum}.") from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(f"{label} musí být číslo {minimum}–{maximum}.")
    return number


def _normalize_options(options=None, *, image_config=None,
                       allowed_roots=None, registry_path=None,
                       mockup_templates_dir=None,
                       mockup_templates_json=None,
                       mockup_license_registry_path=None) -> dict:
    raw = options if isinstance(options, dict) else {}
    title = _clean(raw.get("text_title") or raw.get("title"))
    subtitle = _clean(raw.get("text_subtitle") or raw.get("subtitle"))
    if len(title) > 120 or len(subtitle) > 160:
        raise ValueError("Text kompozice je příliš dlouhý (120/160 znaků).")
    font = None
    if title or subtitle:
        if raw.get("font_id"):
            font = get_font(
                str(raw["font_id"]), registry_path=registry_path,
                allowed_roots=allowed_roots)
        elif isinstance(raw.get("font"), dict):
            font = validate_font_entry(
                raw["font"], allowed_roots=allowed_roots)
        else:
            raise ValueError(
                "Text kompozice vyžaduje font_id z registru "
                "licencovaných fontů nebo font s licenční evidencí.")
    text_position = _clean(raw.get("text_position") or "bottom").lower()
    if text_position not in {"bottom", "top", "center"}:
        raise ValueError("text_position musí být bottom, top nebo center.")
    master_width = raw.get("master_width")
    master_height = raw.get("master_height")
    if (master_width is None) != (master_height is None):
        raise ValueError(
            "master_width a master_height musí být zadané společně.")
    if master_width is not None:
        for label, value in (("master_width", master_width),
                             ("master_height", master_height)):
            if isinstance(value, bool) or int(value) != value \
                    or not 600 <= int(value) <= 7200:
                raise ValueError(f"{label} musí být celé číslo 600–7200.")
        master_width = int(master_width)
        master_height = int(master_height)
        if master_width * master_height > 40_000_000:
            raise ValueError("Master nesmí přesáhnout 40 megapixelů.")
    tokens = raw.get("print_size_tokens")
    if tokens is None:
        cfg = image_config if isinstance(image_config, dict) else {}
        configured = cfg.get("print_sizes") if isinstance(
            cfg.get("print_sizes"), list) else None
        tokens = configured
    if tokens is not None:
        if not isinstance(tokens, (list, tuple)) or not tokens:
            raise ValueError(
                "print_size_tokens musí být neprázdný seznam tokenů.")
        tokens = sorted({_clean(token) for token in tokens if _clean(token)})
        if not tokens or len(tokens) > 12:
            raise ValueError("print_size_tokens má neplatný počet tokenů.")
    upscaler_mode = _clean(raw.get("upscaler_mode") or "auto").lower()
    if upscaler_mode not in {"auto", "lanczos", "realesrgan"}:
        raise ValueError(
            "upscaler_mode musí být auto, lanczos nebo realesrgan.")
    template_mockups = raw.get("template_mockups") or []
    if not isinstance(template_mockups, list):
        raise ValueError("template_mockups musí být seznam šablon.")
    # Uložené šablony editoru mockupů (bod 143): jména souborů
    # z mockup_templates; rám i licence se doplní z editoru/registru.
    stored_raw = raw.get("stored_mockup_templates") or []
    if isinstance(stored_raw, str):
        stored_raw = [stored_raw]
    if not isinstance(stored_raw, list):
        raise ValueError(
            "stored_mockup_templates musí být seznam jmen šablon "
            "z editoru mockupů (mockup_templates).")
    stored_names = []
    for item in stored_raw:
        if isinstance(item, dict):
            name = _clean(item.get("stored_template")
                          or item.get("name") or item.get("template"))
        else:
            name = _clean(item)
        if not name:
            raise ValueError(
                "stored_mockup_templates obsahuje prázdné jméno šablony.")
        if name not in stored_names:
            stored_names.append(name)
    if len(template_mockups) + len(stored_names) > MAX_TEMPLATE_MOCKUPS:
        raise ValueError(
            f"Celkem nejvýš {MAX_TEMPLATE_MOCKUPS} šablon mockupů "
            "(template_mockups + stored_mockup_templates).")
    templates = []
    for name in stored_names:
        templates.append(resolve_stored_mockup_template(
            name, templates_dir=mockup_templates_dir,
            templates_json=mockup_templates_json,
            license_registry_path=mockup_license_registry_path,
            allowed_roots=allowed_roots))
    for index, item in enumerate(template_mockups, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Šablona mockupu {index} musí být objekt.")
        stored_name = _clean(item.get("stored_template"))
        if stored_name and not (item.get("template_path")
                                or item.get("path")):
            resolved = resolve_stored_mockup_template(
                stored_name, templates_dir=mockup_templates_dir,
                templates_json=mockup_templates_json,
                license_registry_path=mockup_license_registry_path,
                allowed_roots=allowed_roots)
            if stored_name not in stored_names:
                stored_names.append(stored_name)
            templates.append(resolved)
            continue
        evidence = _validate_evidence_fields(
            item, f"Šablona mockupu {index}")
        template_path = _existing_allowed_file(
            item.get("template_path") or item.get("path"),
            f"Soubor šablony mockupu {index}", allowed_roots)
        proof_path = _existing_allowed_file(
            evidence["proof_path"],
            f"Doklad licence šablony mockupu {index}", allowed_roots)
        digest = publication.sha256_file(template_path)
        expected = _clean(item.get("sha256")).lower()
        if expected and expected != digest:
            raise ValueError(
                f"SHA-256 šablony mockupu {index} nesedí s evidencí.")
        config = item.get("config")
        if not isinstance(config, dict) or not config:
            raise ValueError(
                f"Šablona mockupu {index} vyžaduje config rámu "
                "(x/y/w/h nebo corners).")
        templates.append({
            "template_path": str(template_path),
            "sha256": digest,
            "config": config,
            **evidence,
            "proof_path": str(proof_path),
        })
    return {
        "text_title": title or None,
        "text_subtitle": subtitle or None,
        "font": font,
        "text_position": text_position,
        "text_color": _color(
            raw.get("text_color"), "text_color", "#2f2a24"),
        "background_color": _color(
            raw.get("background_color"), "background_color", "#f7f2e9"),
        "border_fraction": _number(
            raw.get("border_fraction"), "border_fraction", 0, 0.2, 0.035),
        "border_color": _color(
            raw.get("border_color"), "border_color", "#ffffff"),
        "focal_x": _number(raw.get("focal_x"), "focal_x", 0, 1, 0.5),
        "focal_y": _number(raw.get("focal_y"), "focal_y", 0, 1, 0.5),
        "brightness": _number(
            raw.get("brightness"), "brightness", 0.5, 1.5, 1.0),
        "contrast": _number(raw.get("contrast"), "contrast", 0.5, 1.5, 1.0),
        "color": _number(raw.get("color"), "color", 0.5, 1.5, 1.0),
        "sharpness": _number(
            raw.get("sharpness"), "sharpness", 0.5, 2.0, 1.0),
        "master_width": master_width,
        "master_height": master_height,
        "print_size_tokens": tokens,
        "upscaler_mode": upscaler_mode,
        "mockups": bool(raw.get("mockups", True)),
        "stored_mockup_templates": stored_names,
        "template_mockups": templates,
    }


def _master_size(candidate: dict, options: dict) -> tuple:
    if options["master_width"]:
        return options["master_width"], options["master_height"]
    width = int(candidate["width"])
    height = int(candidate["height"])
    longest = 5400
    if width >= height:
        return longest, max(600, round(longest * height / width))
    return max(600, round(longest * width / height)), longest


def _print_sizes(master_size: tuple, tokens) -> list:
    base = print_size_defs.base_print_sizes_for(master_size)
    if not tokens:
        return base
    wanted = set(tokens)
    selected = [item for item in base
                if print_size_defs.size_token(item) in wanted]
    found = {print_size_defs.size_token(item) for item in selected}
    missing = sorted(wanted - found)
    if missing:
        raise ValueError(
            "Tiskové velikosti nepatří k orientaci masteru: "
            + ", ".join(missing)
            + "; dostupné: " + ", ".join(
                print_size_defs.size_token(item) for item in base))
    return selected


def _crop_to_aspect(image: Image.Image, aspect: float,
                    focal_x: float, focal_y: float) -> Image.Image:
    width, height = image.size
    current = width / height
    if abs(current - aspect) < 0.001:
        return image.copy()
    if current > aspect:
        crop_width = max(1, round(height * aspect))
        left = round((width - crop_width) * focal_x)
        return image.crop((left, 0, left + crop_width, height))
    crop_height = max(1, round(width / aspect))
    top = round((height - crop_height) * focal_y)
    return image.crop((0, top, width, top + crop_height))


def _adjust(image: Image.Image, options: dict) -> Image.Image:
    result = image.convert("RGB")
    for enhancer, key in (
            (ImageEnhance.Brightness, "brightness"),
            (ImageEnhance.Contrast, "contrast"),
            (ImageEnhance.Color, "color"),
            (ImageEnhance.Sharpness, "sharpness")):
        if options[key] != 1.0:
            result = enhancer(result).enhance(options[key])
    return result


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font,
               max_width: int, max_lines: int = 3) -> list:
    words = text.split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        box = draw.textbbox((0, 0), candidate, font=font)
        if box[2] - box[0] <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines


def _draw_text(canvas: Image.Image, options: dict, band_box) -> None:
    title = options["text_title"]
    subtitle = options["text_subtitle"]
    if not title and not subtitle:
        return
    font_path = options["font"]["path"]
    left, top, right, bottom = band_box
    max_width = max(100, int((right - left) * 0.88))
    band_height = max(80, bottom - top)
    draw = ImageDraw.Draw(canvas)
    title_size = max(28, int(canvas.width * 0.055))
    while title_size > 24:
        title_font = ImageFont.truetype(font_path, title_size)
        subtitle_font = ImageFont.truetype(
            font_path, max(20, int(title_size * 0.48)))
        title_lines = _wrap_text(
            draw, title, title_font, max_width) if title else []
        subtitle_lines = _wrap_text(
            draw, subtitle, subtitle_font, max_width, 2) if subtitle else []
        title_height = sum(
            draw.textbbox((0, 0), line, font=title_font)[3]
            - draw.textbbox((0, 0), line, font=title_font)[1]
            for line in title_lines)
        subtitle_height = sum(
            draw.textbbox((0, 0), line, font=subtitle_font)[3]
            - draw.textbbox((0, 0), line, font=subtitle_font)[1]
            for line in subtitle_lines)
        spacing = int(title_size * 0.28) if title_lines and subtitle_lines else 0
        if title_height + subtitle_height + spacing <= band_height * 0.92:
            break
        title_size = int(title_size * 0.9)
    total = title_height + subtitle_height + spacing
    y = top + max(0, (band_height - total) // 2)
    color = _rgb(options["text_color"])
    for line in title_lines:
        box = draw.textbbox((0, 0), line, font=title_font)
        x = left + ((right - left) - (box[2] - box[0])) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=title_font, fill=color)
        y += box[3] - box[1]
    y += spacing
    for line in subtitle_lines:
        box = draw.textbbox((0, 0), line, font=subtitle_font)
        x = left + ((right - left) - (box[2] - box[0])) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=subtitle_font, fill=color)
        y += box[3] - box[1]


def _compose_master(source: Image.Image, master_size: tuple,
                    options: dict, diagnostics: dict) -> tuple:
    width, height = master_size
    border = round(min(width, height) * options["border_fraction"])
    has_text = bool(options["text_title"] or options["text_subtitle"])
    text_band = round(height * 0.18) if has_text \
        and options["text_position"] in {"bottom", "top"} else 0
    art_width = max(100, width - 2 * border)
    art_height = max(100, height - 2 * border - text_band)
    cropped = _crop_to_aspect(
        source, art_width / art_height,
        options["focal_x"], options["focal_y"])
    artwork, upscaler = _upscale_image(
        cropped, (art_width, art_height),
        requested_mode=options["upscaler_mode"], diagnostics=diagnostics)
    artwork = _adjust(artwork, options)
    canvas = Image.new(
        "RGB", master_size, _rgb(options["background_color"]))
    art_y = border + (text_band if options["text_position"] == "top" else 0)
    canvas.paste(artwork, (border, art_y))
    if border:
        draw = ImageDraw.Draw(canvas)
        draw.rectangle(
            (border // 2, border // 2, width - border // 2 - 1,
             height - border // 2 - 1),
            outline=_rgb(options["border_color"]),
            width=max(2, border // 8))
    if has_text:
        if options["text_position"] == "bottom":
            band = (border, height - border - text_band,
                    width - border, height - border)
        elif options["text_position"] == "top":
            band = (border, border, width - border, border + text_band)
        else:
            band_height = round(height * 0.22)
            band = (border, (height - band_height) // 2,
                    width - border, (height + band_height) // 2)
            overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            overlay_draw = ImageDraw.Draw(overlay)
            bg = _rgb(options["background_color"])
            overlay_draw.rounded_rectangle(
                band, radius=max(12, border),
                fill=(*bg, 205))
            canvas = Image.alpha_composite(
                canvas.convert("RGBA"), overlay).convert("RGB")
        _draw_text(canvas, options, band)
    return canvas, upscaler, {
        "border_px": border,
        "text_band_px": text_band,
        "artwork_size": [art_width, art_height],
        "source_crop_size": list(cropped.size),
    }


def _srgb_profile() -> bytes:
    return ImageCms.ImageCmsProfile(
        ImageCms.createProfile("sRGB")).tobytes()


def _image_bytes(image: Image.Image, format_name: str, **kwargs) -> bytes:
    buffer = io.BytesIO()
    params = dict(kwargs)
    if format_name in {"JPEG", "PNG"}:
        params.setdefault("icc_profile", _srgb_profile())
    image.convert("RGB").save(buffer, format_name, **params)
    return buffer.getvalue()


def _sharpness(image: Image.Image) -> float:
    gray = image.convert("L").resize(
        (min(800, image.width), min(800, image.height)),
        Image.Resampling.LANCZOS)
    pixels = gray.tobytes()
    width, height = gray.size
    total = 0.0
    count = 0
    for y in range(1, height - 1):
        row = y * width
        for x in range(1, width - 1):
            index = row + x
            laplacian = (4 * pixels[index] - pixels[index - 1]
                         - pixels[index + 1] - pixels[index - width]
                         - pixels[index + width])
            total += laplacian * laplacian
            count += 1
    return round(total / count, 3) if count else 0.0


def _fit_image(image: Image.Image, box_size: tuple) -> Image.Image:
    result = image.copy()
    result.thumbnail(box_size, Image.Resampling.LANCZOS)
    return result


def _synthetic_room_mockup(art: Image.Image, *, dark: bool = False) -> Image.Image:
    """Vlastní scéna bez externích assetů: stěna, podlaha, rám, rostlina."""
    width, height = 2000, 1500
    wall_top = (72, 76, 82) if dark else (238, 233, 224)
    wall_bottom = (48, 52, 58) if dark else (218, 208, 194)
    canvas = Image.new("RGB", (width, height), wall_top)
    draw = ImageDraw.Draw(canvas)
    for y in range(1050):
        ratio = y / 1049
        color = tuple(round(wall_top[i] + (wall_bottom[i] - wall_top[i])
                            * ratio) for i in range(3))
        draw.line((0, y, width, y), fill=color)
    floor_top = (92, 70, 52) if dark else (176, 139, 103)
    floor_bottom = (58, 43, 32) if dark else (132, 99, 70)
    for y in range(1050, height):
        ratio = (y - 1050) / (height - 1051)
        color = tuple(round(floor_top[i]
                            + (floor_bottom[i] - floor_top[i]) * ratio)
                      for i in range(3))
        draw.line((0, y, width, y), fill=color)
    for x in range(-300, width + 300, 220):
        draw.line((x, 1050, x - 180, height),
                  fill=(70, 52, 38) if dark else (150, 116, 82), width=3)
    draw.rectangle((0, 1038, width, 1062),
                   fill=(35, 38, 42) if dark else (246, 242, 235))
    # Rám zarovnaný na poměr masteru, s paspartou a stínem.
    max_w, max_h = 820, 900
    scale = min(max_w / art.width, max_h / art.height)
    art_w, art_h = round(art.width * scale), round(art.height * scale)
    frame_pad, mat_pad = 34, 54
    frame_w = art_w + 2 * (frame_pad + mat_pad)
    frame_h = art_h + 2 * (frame_pad + mat_pad)
    frame_x = (width - frame_w) // 2 - 120
    frame_y = max(70, (1050 - frame_h) // 2)
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle(
        (frame_x + 28, frame_y + 34, frame_x + frame_w + 28,
         frame_y + frame_h + 34), radius=8, fill=(0, 0, 0, 90))
    canvas = Image.alpha_composite(
        canvas.convert("RGBA"), shadow.filter(
            ImageFilter.GaussianBlur(18))).convert("RGB")
    draw = ImageDraw.Draw(canvas)
    frame_color = (24, 24, 26) if dark else (74, 58, 44)
    draw.rounded_rectangle(
        (frame_x, frame_y, frame_x + frame_w, frame_y + frame_h),
        radius=6, fill=frame_color)
    draw.rectangle(
        (frame_x + frame_pad, frame_y + frame_pad,
         frame_x + frame_w - frame_pad, frame_y + frame_h - frame_pad),
        fill=(248, 246, 240))
    resized = art.resize((art_w, art_h), Image.Resampling.LANCZOS)
    canvas.paste(resized, (frame_x + frame_pad + mat_pad,
                           frame_y + frame_pad + mat_pad))
    # Jednoduchá vlastní rostlina a váza vpravo.
    vase_x, vase_y = 1580, 930
    draw.polygon(
        [(vase_x - 70, vase_y), (vase_x + 70, vase_y),
         (vase_x + 48, vase_y + 210), (vase_x - 48, vase_y + 210)],
        fill=(96, 104, 102) if dark else (126, 143, 138))
    leaf = (52, 96, 66) if dark else (74, 122, 82)
    for offset, length in ((-130, 330), (-70, 430), (0, 500),
                           (75, 420), (135, 320)):
        end = (vase_x + offset, vase_y - length)
        draw.line((vase_x, vase_y, *end), fill=leaf, width=9)
        draw.ellipse((end[0] - 58, end[1] - 28, end[0] + 58,
                      end[1] + 28), fill=leaf)
    return canvas


def _find_coeffs(target, source):
    import numpy as np

    matrix = []
    for (x, y), (u, v) in zip(source, target):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    coeffs = np.linalg.solve(
        np.asarray(matrix, dtype=float),
        np.asarray([coord for point in target for coord in point],
                   dtype=float))
    return coeffs


def _render_template_mockup(art: Image.Image, template: dict) -> Image.Image:
    path = Path(template["template_path"])
    if publication.sha256_file(path) != template["sha256"]:
        raise ValueError(f"SHA-256 šablony mockupu se změnil: {path}")
    try:
        with Image.open(path) as opened:
            opened.load()
            background = ImageOps.exif_transpose(opened).convert("RGBA")
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError(f"Šablonu mockupu nelze načíst: {path}") from exc
    config = template["config"]
    artwork = art.convert("RGBA")
    if "corners" in config:
        corners = config["corners"]
        if not isinstance(corners, list) or len(corners) != 4:
            raise ValueError("Config šablony corners musí mít 4 body.")
        points = []
        for point in corners:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("Config šablony corners musí mít body [x,y].")
            x, y = float(point[0]), float(point[1])
            if not (0 <= x <= background.width
                    and 0 <= y <= background.height):
                raise ValueError("Roh šablony mockupu je mimo obrázek.")
            points.append((x, y))
        frame_w = (math.hypot(points[1][0] - points[0][0],
                              points[1][1] - points[0][1])
                   + math.hypot(points[2][0] - points[3][0],
                                points[2][1] - points[3][1])) / 2
        frame_h = (math.hypot(points[3][0] - points[0][0],
                              points[3][1] - points[0][1])
                   + math.hypot(points[2][0] - points[1][0],
                                points[2][1] - points[1][1])) / 2
        if frame_w <= 0 or frame_h <= 0:
            raise ValueError("Rám šablony mockupu má nulovou velikost.")
        artwork = _crop_to_aspect(artwork, frame_w / frame_h, 0.5, 0.5)
        source = [(0, 0), (artwork.width, 0),
                  (artwork.width, artwork.height), (0, artwork.height)]
        coeffs = _find_coeffs(source, points)
        transformed = artwork.transform(
            background.size, Image.Transform.PERSPECTIVE, coeffs,
            Image.Resampling.BICUBIC)
        background.paste(transformed, (0, 0), transformed)
    else:
        try:
            x, y = int(config["x"]), int(config["y"])
            width, height = int(config["w"]), int(config["h"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                "Config šablony musí mít x/y/w/h nebo corners.") from exc
        if x < 0 or y < 0 or width <= 0 or height <= 0 \
                or x + width > background.width \
                or y + height > background.height:
            raise ValueError("Rám šablony mockupu je mimo obrázek.")
        artwork = _crop_to_aspect(artwork, width / height, 0.5, 0.5)
        background.paste(
            artwork.resize((width, height), Image.Resampling.LANCZOS),
            (x, y))
    return background.convert("RGB")


# ---------------------------------------------------------------------------
# Výstupy produktu, evidence a hlavní tok
# ---------------------------------------------------------------------------

def _candidate_and_product(conn, candidate_id: int) -> tuple:
    candidate = generation_evidence._candidate(conn, int(candidate_id))
    if candidate["status"] != "selected":
        raise ValueError(
            "Kompozici lze vyrobit jen z kandidáta vybraného majitelem "
            f"(status=selected), kandidát {candidate_id} má "
            f"{candidate['status']}.")
    if not candidate.get("product_id"):
        raise ValueError("Vybraný kandidát není navázaný na produkt.")
    product = generation_evidence._product(
        conn, int(candidate["product_id"]))
    folder_raw = _clean(product.get("product_folder_path"))
    if not folder_raw:
        raise ValueError("Produkt nemá složku ve skladu.")
    folder = Path(folder_raw).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"Složka produktu neexistuje: {folder}")
    source = publication.resolve_asset_path(
        candidate["file_path"], str(folder))
    if source is None:
        raise ValueError(
            f"Soubor vybraného kandidáta chybí: {candidate['file_path']}")
    if publication.sha256_file(source) != candidate["sha256"]:
        raise ValueError(
            "SHA-256 vybraného kandidáta se liší od evidence; "
            "kompozice se nevyrobí.")
    return candidate, product, folder, source


def _stored_path(folder: Path, path: Path) -> str:
    if folder.parent.name in {"Singles", "Bundles"}:
        try:
            return str(path.resolve().relative_to(folder.parent.parent))
        except ValueError:
            pass
    try:
        return str(path.resolve().relative_to(folder))
    except ValueError:
        return str(path.resolve())


def _output_detail(folder: Path, path: Path, kind: str,
                   image: Image.Image | None = None) -> dict:
    detail = {
        "kind": kind,
        "path": _stored_path(folder, path),
        "file_name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": publication.sha256_file(path),
    }
    if image is not None:
        detail["width"] = image.width
        detail["height"] = image.height
    return detail


def _register_product_file(conn, product_id: int, folder: Path,
                           path: Path, kind: str) -> dict:
    detail = _output_detail(folder, path, kind)
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(product_files)")}
    is_final = 1 if kind in {"print", "delivery"} else 0
    existing = conn.execute(
        "SELECT id FROM product_files WHERE product_id = ? AND path = ?",
        (int(product_id), detail["path"])).fetchone()
    values = {
        "product_id": int(product_id),
        "file_name": path.name,
        "file_type": kind,
        "path": detail["path"],
        "size_bytes": detail["size_bytes"],
        "version": "1",
        "is_final": is_final,
        "sha256": detail["sha256"],
    }
    values = {key: value for key, value in values.items()
              if key in columns}
    if existing:
        assignments = ", ".join(
            f"{key} = ?" for key in values if key != "product_id")
        conn.execute(
            f"UPDATE product_files SET {assignments}, "
            "updated_at = datetime('now') WHERE id = ?",
            (*[value for key, value in values.items()
               if key != "product_id"], existing[0]))
    else:
        keys = list(values)
        conn.execute(
            f"INSERT INTO product_files ({', '.join(keys)}) "
            f"VALUES ({', '.join('?' for _ in keys)})",
            [values[key] for key in keys])
    conn.commit()
    return detail


def _previous_composition(candidate: dict) -> dict:
    try:
        value = json.loads(candidate.get("composition_json") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _cleanup_stale_outputs(conn, product_id: int, folder: Path,
                           previous: dict, current_paths: set,
                           *, kinds=None) -> list:
    removed = []
    for output in previous.get("outputs") or []:
        if not isinstance(output, dict):
            continue
        if kinds and output.get("kind") not in kinds:
            continue
        stored = _clean(output.get("path"))
        if not stored or stored in current_paths:
            continue
        resolved = publication.resolve_asset_path(stored, str(folder))
        if resolved is None:
            conn.execute(
                "DELETE FROM product_files WHERE product_id = ? "
                "AND path = ?", (int(product_id), stored))
            continue
        try:
            resolved.resolve().relative_to(folder)
        except ValueError:
            continue
        if output.get("sha256") \
                and publication.sha256_file(resolved) != output["sha256"]:
            continue
        resolved.unlink()
        conn.execute(
            "DELETE FROM product_files WHERE product_id = ? AND path = ?",
            (int(product_id), stored))
        removed.append(stored)
    conn.commit()
    return removed


def _options_hash(options: dict, diagnostics: dict) -> str:
    material = {
        "options": options,
        "upscaler": {
            "verified": diagnostics["verified"],
            "model": diagnostics["model"],
            "binary_sha256": diagnostics["binary_sha256"],
            "model_files": [
                {key: item.get(key) for key in (
                    "name", "sha256", "expected_sha256")}
                for item in diagnostics["model_files"]],
        },
    }
    return _sha256_bytes(json.dumps(
        material, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def plan_composition(conn, candidate_id: int, options=None, *,
                     image_config=None, allowed_roots=None,
                     registry_path=None, mockup_templates_dir=None,
                     mockup_templates_json=None,
                     mockup_license_registry_path=None) -> dict:
    """Dry-run plán kompozice bez zápisu souborů."""
    try:
        candidate, product, folder, _source = _candidate_and_product(
            conn, candidate_id)
        cfg = image_config if isinstance(image_config, dict) else {}
        normalized = _normalize_options(
            options, image_config=cfg, allowed_roots=allowed_roots,
            registry_path=registry_path,
            mockup_templates_dir=mockup_templates_dir,
            mockup_templates_json=mockup_templates_json,
            mockup_license_registry_path=mockup_license_registry_path)
        master_size = _master_size(candidate, normalized)
        sizes = _print_sizes(master_size, normalized["print_size_tokens"])
        diagnostics = upscaler_diagnostics(
            cfg, allowed_roots=allowed_roots)
        blockers = []
        if normalized["upscaler_mode"] == "realesrgan" \
                and not diagnostics["verified"]:
            blockers.extend(diagnostics["blockers"])
        sku = _clean(product.get("sku")) or f"product-{product['id']}"
        outputs = [
            f"00_Masters/candidate-{candidate_id}-master.png",
            *[f"01_Print_Files/{sku}-candidate-{candidate_id}-"
              f"{item['name']}.jpg" for item in sizes],
            f"04_Delivery/{sku}-candidate-{candidate_id}_Print_Files.zip",
        ]
        if normalized["mockups"]:
            outputs.extend([
                f"02_Marketing_Assets/candidate-{candidate_id}-01-main.jpg",
                f"02_Marketing_Assets/candidate-{candidate_id}-02-detail.jpg",
                f"02_Marketing_Assets/candidate-{candidate_id}-03-room-light.jpg",
                f"02_Marketing_Assets/candidate-{candidate_id}-04-room-dark.jpg",
            ])
        outputs.extend(
            f"02_Marketing_Assets/candidate-{candidate_id}-"
            f"template-{index}.jpg"
            for index in range(1, len(normalized["template_mockups"]) + 1))
        return {
            "dry_run": True,
            "action": "generation_compose_candidate",
            "ready": not blockers,
            "blockers": blockers,
            "candidate_id": int(candidate_id),
            "product_id": int(product["id"]),
            "sku": product.get("sku"),
            "master_size": list(master_size),
            "print_sizes": sizes,
            "outputs": outputs,
            "options": normalized,
            "upscaler": diagnostics,
            "quality_control": {
                "enabled": True,
                "schema_version": QUALITY_CONTROL_SCHEMA_VERSION,
                "on_real_esrgan_failure": (
                    "lanczos_fallback"
                    if normalized["upscaler_mode"] == "auto"
                    else "reject"
                    if normalized["upscaler_mode"] == "realesrgan"
                    else "not_applicable"),
            },
        }
    except (ValueError, PermissionError) as exc:
        return {
            "dry_run": True,
            "action": "generation_compose_candidate",
            "ready": False,
            "blockers": [str(exc)],
            "candidate_id": int(candidate_id),
        }


def _write_image_output(folder: Path, relative: str, image: Image.Image,
                        kind: str, format_name: str, **kwargs) -> tuple:
    path = folder / relative
    _atomic_write_bytes(path, _image_bytes(image, format_name, **kwargs))
    return path, _output_detail(folder, path, kind, image)


def _delivery_zip(folder: Path, relative: str, print_outputs: list,
                  product: dict, candidate: dict,
                  upscaler: dict) -> tuple:
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    readme = (
        f"{product.get('name') or product.get('sku') or 'Printable wall art'}\n"
        f"SKU: {product.get('sku') or ''}\n"
        f"Candidate: {candidate['id']}\n"
        f"Upscale: {upscaler.get('label')}\n\n"
        + generation_evidence.AI_DISCLOSURE + "\n\n"
        "Print files are JPEG, sRGB, 300 DPI. Choose the file matching "
        "your frame size; do not stretch the image.\n")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        with zipfile.ZipFile(
                tmp_name, "w", compression=zipfile.ZIP_DEFLATED,
                compresslevel=6) as archive:
            for output in print_outputs:
                source = publication.resolve_asset_path(
                    output["path"], str(folder))
                info = zipfile.ZipInfo(
                    output["file_name"], date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, source.read_bytes())
            info = zipfile.ZipInfo(
                "README.txt", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, readme.encode("utf-8"))
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    with zipfile.ZipFile(path) as archive:
        bad = archive.testzip()
        members = archive.namelist()
    if bad:
        raise RuntimeError(f"Delivery ZIP je poškozený: {bad}")
    detail = _output_detail(folder, path, "delivery")
    detail["members"] = members
    return path, detail


def _mockup_outputs(folder: Path, candidate_id: int, master: Image.Image,
                    *, own_scenes: bool, templates: list,
                    include_previews: bool) -> list:
    outputs = []
    if include_previews:
        main = _fit_image(master, (2000, 2000))
        _path, detail = _write_image_output(
            folder,
            f"02_Marketing_Assets/candidate-{candidate_id}-01-main.jpg",
            main, "marketing", "JPEG", quality=92)
        outputs.append(detail)
        crop_w = max(100, master.width // 2)
        crop_h = max(100, master.height // 2)
        left = (master.width - crop_w) // 2
        top = (master.height - crop_h) // 2
        detail_image = _fit_image(
            master.crop((left, top, left + crop_w, top + crop_h)),
            (1600, 1600))
        _path, detail = _write_image_output(
            folder,
            f"02_Marketing_Assets/candidate-{candidate_id}-02-detail.jpg",
            detail_image, "marketing", "JPEG", quality=92)
        outputs.append(detail)
    if own_scenes:
        for suffix, dark in (("03-room-light", False),
                             ("04-room-dark", True)):
            scene = _synthetic_room_mockup(master, dark=dark)
            _path, detail = _write_image_output(
                folder,
                f"02_Marketing_Assets/candidate-{candidate_id}-{suffix}.jpg",
                scene, "marketing", "JPEG", quality=92)
            outputs.append(detail)
    for index, template in enumerate(templates, start=1):
        scene = _render_template_mockup(master, template)
        scene = _fit_image(scene, (2400, 2400))
        _path, detail = _write_image_output(
            folder,
            f"02_Marketing_Assets/candidate-{candidate_id}-"
            f"template-{index}.jpg",
            scene, "marketing", "JPEG", quality=92)
        outputs.append(detail)
    return outputs


def _sync_composition_licenses(conn, product: dict, candidate: dict,
                               folder: Path, composition: dict,
                               metadata_path: Path) -> dict:
    product_id = int(product["id"])
    candidate_id = int(candidate["id"])
    outputs = composition.get("outputs") or []
    final = [item for item in outputs
             if item.get("kind") in {"print", "delivery"}]
    marketing = [item for item in outputs
                 if item.get("kind") == "marketing"]
    evidence_ids = {}
    font = (composition.get("options") or {}).get("font")
    if font:
        covered = final + marketing
        result = generation_evidence.add_asset_evidence(
            conn, product_id, asset_kind="font",
            source=font["source"], author=font.get("author"),
            license_name=font["license"], proof_path=font["proof_path"],
            allowed_use=font["allowed_use"],
            restrictions=(
                f"font={font['name']}; id={font['id']}; "
                f"font_sha256={font['sha256']}; "
                f"{font.get('restrictions') or ''}").strip(),
            covered_assets=[item["path"] for item in covered],
            covered_sha256=[item["sha256"] for item in covered],
            license_url=font.get("license_url"),
            verified_on=font.get("verified_on"),
            evidence_key=f"composition:candidate:{candidate_id}:font",
            generation_candidate_id=candidate_id)
        evidence_ids["font"] = result["evidence_id"]
    upscaler = composition.get("upscaler") or {}
    covered = final + marketing
    if upscaler.get("method") == "realesrgan":
        proof = upscaler.get("license_proof_path") or str(metadata_path)
        result = generation_evidence.add_asset_evidence(
            conn, product_id, asset_kind="upscaler",
            source="Real-ESRGAN (xinntao)",
            author="Xintao Wang and contributors",
            license_name=REAL_ESRGAN_LICENSE, proof_path=proof,
            allowed_use=ALLOWED_USE,
            restrictions=(
                f"model={upscaler.get('model')}; "
                f"binary_sha256={upscaler.get('binary_sha256')}; "
                "model_files=" + json.dumps(
                    upscaler.get("model_files") or [],
                    ensure_ascii=False)),
            covered_assets=[item["path"] for item in covered],
            covered_sha256=[item["sha256"] for item in covered],
            license_url=REAL_ESRGAN_LICENSE_URL,
            verified_on=REAL_ESRGAN_VERIFIED_ON,
            evidence_key=f"composition:candidate:{candidate_id}:upscaler",
            generation_candidate_id=candidate_id)
    else:
        result = generation_evidence.add_asset_evidence(
            conn, product_id, asset_kind="upscaler",
            source="Pillow Lanczos resampling",
            author="Pillow contributors",
            license_name=PILLOW_LICENSE, proof_path=str(metadata_path),
            allowed_use=ALLOWED_USE,
            restrictions=(
                "method=lanczos; ne AI upscale; "
                f"fallback_reason={upscaler.get('fallback_reason') or ''}"),
            covered_assets=[item["path"] for item in covered],
            covered_sha256=[item["sha256"] for item in covered],
            license_url=PILLOW_LICENSE_URL,
            verified_on=REAL_ESRGAN_VERIFIED_ON,
            evidence_key=f"composition:candidate:{candidate_id}:upscaler",
            generation_candidate_id=candidate_id)
    evidence_ids["upscaler"] = result["evidence_id"]
    if marketing:
        templates = (composition.get("options") or {}).get(
            "template_mockups") or []
        if composition.get("mockups_used") and not templates:
            result = generation_evidence.add_asset_evidence(
                conn, product_id, asset_kind="mockup",
                source="EtsyBrowser vlastní syntetická scéna",
                author="StorkVisionArt / EtsyBrowser",
                license_name="vlastní scéna vytvořená kódem EtsyBrowseru",
                proof_path=str(metadata_path), allowed_use=ALLOWED_USE,
                restrictions=(
                    "bez externích mockup šablon; scéna, rám a rostlina "
                    "jsou vykreslené lokálně přes Pillow"),
                covered_assets=[item["path"] for item in marketing],
                covered_sha256=[item["sha256"] for item in marketing],
                evidence_key=f"composition:candidate:{candidate_id}:mockup",
                generation_candidate_id=candidate_id)
            evidence_ids["mockup"] = result["evidence_id"]
        elif templates:
            # Vlastní náhledy/scény kryje záznam vlastního mockupu,
            # každá externí šablona má navíc vlastní záznam.
            result = generation_evidence.add_asset_evidence(
                conn, product_id, asset_kind="mockup",
                source="EtsyBrowser vlastní náhledy a syntetická scéna",
                author="StorkVisionArt / EtsyBrowser",
                license_name="vlastní scéna vytvořená kódem EtsyBrowseru",
                proof_path=str(metadata_path), allowed_use=ALLOWED_USE,
                restrictions="náhledy ze skutečného masteru a vlastní scény",
                covered_assets=[item["path"] for item in marketing],
                covered_sha256=[item["sha256"] for item in marketing],
                evidence_key=f"composition:candidate:{candidate_id}:mockup",
                generation_candidate_id=candidate_id)
            evidence_ids["mockup"] = result["evidence_id"]
            template_ids = []
            for index, template in enumerate(templates, start=1):
                template_outputs = [
                    item for item in marketing
                    if item["file_name"].endswith(f"template-{index}.jpg")]
                if not template_outputs:
                    continue
                result = generation_evidence.add_asset_evidence(
                    conn, product_id, asset_kind="mockup",
                    source=template["source"],
                    author=template.get("author"),
                    license_name=template["license"],
                    proof_path=template["proof_path"],
                    allowed_use=template["allowed_use"],
                    restrictions=(
                        f"template={template['template_path']}; "
                        + (f"stored_template="
                           f"{template['stored_template']}; "
                           f"category={template.get('category') or ''}; "
                           if template.get("stored_template") else "")
                        + f"template_sha256={template['sha256']}; "
                        f"{template.get('restrictions') or ''}").strip(),
                    covered_assets=[
                        item["path"] for item in template_outputs],
                    covered_sha256=[
                        item["sha256"] for item in template_outputs],
                    license_url=template.get("license_url"),
                    verified_on=template.get("verified_on"),
                    evidence_key=(
                        f"composition:candidate:{candidate_id}:"
                        f"mockup-template-{index}"),
                    generation_candidate_id=candidate_id)
                template_ids.append(result["evidence_id"])
            evidence_ids["mockup_templates"] = template_ids
    return evidence_ids


def compose_candidate(conn, candidate_id: int, options=None, *,
                      image_config=None, allowed_roots=None,
                      registry_path=None, mockup_templates_dir=None,
                      mockup_templates_json=None,
                      mockup_license_registry_path=None) -> dict:
    """Vyrobí master, tisky, ZIP, náhledy/mockupy a licenční evidenci."""
    plan = plan_composition(
        conn, candidate_id, options, image_config=image_config,
        allowed_roots=allowed_roots, registry_path=registry_path,
        mockup_templates_dir=mockup_templates_dir,
        mockup_templates_json=mockup_templates_json,
        mockup_license_registry_path=mockup_license_registry_path)
    if not plan["ready"]:
        raise ValueError("; ".join(plan["blockers"]))
    candidate, product, folder, source_path = _candidate_and_product(
        conn, candidate_id)
    normalized = plan["options"]
    diagnostics = plan["upscaler"]
    options_hash = _options_hash(normalized, diagnostics)
    previous = _previous_composition(candidate)
    # Kompozice z doby před QC bránou (bod 131) nemá quality_control;
    # taková se nepovažuje za idempotentní a vyrobí se znovu s QC.
    previous_qc = previous.get("quality_control") or (
        previous.get("upscaler") or {}).get("quality_control")
    if previous.get("options_hash") == options_hash \
            and previous.get("outputs") and previous_qc:
        current = []
        for output in previous["outputs"]:
            resolved = publication.resolve_asset_path(
                output.get("path"), str(folder))
            if resolved is None or publication.sha256_file(resolved) \
                    != output.get("sha256"):
                current = []
                break
            current.append(output)
        if current:
            return {
                "candidate_id": int(candidate_id),
                "product_id": int(product["id"]),
                "idempotent": True,
                "quality_control": previous_qc,
                "composition": previous,
                "evidence": generation_evidence.generation_evidence_status(
                    conn, int(product["id"])),
            }
    try:
        with Image.open(source_path) as opened:
            opened.load()
            source = ImageOps.exif_transpose(opened).convert("RGB")
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError(
            f"Kandidáta nelze načíst jako obrázek: {source_path}") from exc
    master_size = tuple(plan["master_size"])
    master, upscaler, geometry = _compose_master(
        source, master_size, normalized, diagnostics)
    sku = _clean(product.get("sku")) or f"product-{product['id']}"
    outputs = []
    master_relative = f"00_Masters/candidate-{candidate_id}-master.png"
    master_path, master_detail = _write_image_output(
        folder, master_relative, master, "master", "PNG",
        dpi=(300, 300))
    outputs.append(master_detail)
    print_outputs = []
    warnings = []
    for size in plan["print_sizes"]:
        target = (int(size["w"]), int(size["h"]))
        cropped = _crop_to_aspect(
            master, target[0] / target[1],
            normalized["focal_x"], normalized["focal_y"])
        resized = cropped.resize(target, Image.Resampling.LANCZOS)
        resized = resized.filter(ImageFilter.UnsharpMask(
            radius=1.2, percent=70, threshold=3))
        relative = (
            f"01_Print_Files/{sku}-candidate-{candidate_id}-"
            f"{size['name']}.jpg")
        _path, detail = _write_image_output(
            folder, relative, resized, "print", "JPEG", quality=95,
            dpi=(300, 300), subsampling=0)
        detail["print_size"] = size["name"]
        detail["dpi"] = 300
        detail["color_space"] = "sRGB"
        detail["crop_loss_fraction"] = round(
            print_size_defs.crop_loss_fraction(
                master.size, target[0], target[1]), 4)
        if detail["crop_loss_fraction"] > print_size_defs.CROP_WARNING_FRACTION:
            warnings.append(
                f"{size['name']}: středový ořez ztratí "
                f"~{round(detail['crop_loss_fraction'] * 100)} % obrazu.")
        outputs.append(detail)
        print_outputs.append(detail)
    _zip_path, zip_detail = _delivery_zip(
        folder,
        f"04_Delivery/{sku}-candidate-{candidate_id}_Print_Files.zip",
        print_outputs, product, candidate, upscaler)
    outputs.append(zip_detail)
    marketing_outputs = _mockup_outputs(
        folder, int(candidate_id), master,
        own_scenes=bool(normalized["mockups"]),
        templates=normalized["template_mockups"],
        include_previews=bool(normalized["mockups"]))
    outputs.extend(marketing_outputs)
    for output in outputs:
        resolved = publication.resolve_asset_path(output["path"], str(folder))
        registered = _register_product_file(
            conn, int(product["id"]), folder, resolved, output["kind"])
        output.update({
            "path": registered["path"],
            "size_bytes": registered["size_bytes"],
            "sha256": registered["sha256"],
        })
    removed_stale = _cleanup_stale_outputs(
        conn, int(product["id"]), folder, previous,
        {item["path"] for item in outputs})
    quality_control = upscaler.get("quality_control")
    checks = {
        "master_dimensions": list(master.size),
        "quality_control_status": (quality_control or {}).get("status"),
        "quality_control_passed": (quality_control or {}).get("passed"),
        "master_mode": master.mode,
        "color_space": "sRGB",
        "dpi": 300,
        "sharpness_laplacian_variance": _sharpness(master),
        "print_count": len(print_outputs),
        "marketing_count": len(marketing_outputs),
        "zip_members": zip_detail.get("members") or [],
        "warnings": warnings,
    }
    composition = {
        "schema_version": COMPOSITION_SCHEMA_VERSION,
        "created_at": _now(),
        "candidate_id": int(candidate_id),
        "candidate_sha256": candidate["sha256"],
        "product_id": int(product["id"]),
        "options": normalized,
        "options_hash": options_hash,
        "geometry": geometry,
        "text_used": bool(normalized["text_title"]
                          or normalized["text_subtitle"]),
        "font_used": normalized["font"]["id"] if normalized["font"] else None,
        "upscaler_used": upscaler.get("method"),
        "upscaler": upscaler,
        "quality_control": quality_control,
        "mockups_used": bool(marketing_outputs),
        "required_asset_kinds": sorted({
            "generated_image", "upscaler",
            *(["font"] if normalized["font"] else []),
            *(["mockup"] if marketing_outputs else []),
        }),
        "outputs": outputs,
        "checks": checks,
        "removed_stale_outputs": removed_stale,
    }
    metadata_path = folder / "03_Metadata" / (
        f"composition-candidate-{candidate_id}.json")
    _atomic_write_json(metadata_path, composition)
    _register_product_file(
        conn, int(product["id"]), folder, metadata_path, "metadata")
    generation_evidence.set_candidate_composition(
        conn, int(candidate_id), composition)
    evidence_ids = _sync_composition_licenses(
        conn, product, candidate, folder, composition, metadata_path)
    composition["license_evidence_ids"] = evidence_ids
    _atomic_write_json(metadata_path, composition)
    generation_evidence.set_candidate_composition(
        conn, int(candidate_id), composition)
    provenance = generation_evidence.export_provenance(
        conn, int(product["id"]))
    return {
        "candidate_id": int(candidate_id),
        "product_id": int(product["id"]),
        "idempotent": False,
        "master_path": str(master_path),
        "quality_control": quality_control,
        "composition": composition,
        "provenance": provenance,
        "evidence": generation_evidence.generation_evidence_status(
            conn, int(product["id"])),
    }


def create_candidate_mockups(conn, candidate_id: int, *,
                             own_scenes: bool = True,
                             template_mockups=None,
                             stored_mockup_templates=None,
                             replace_mockups: bool = False,
                             allowed_roots=None,
                             mockup_templates_dir=None,
                             mockup_templates_json=None,
                             mockup_license_registry_path=None) -> dict:
    """Přidá/nahradí mockupy z existujícího masteru kandidáta."""
    candidate, product, folder, _source = _candidate_and_product(
        conn, candidate_id)
    composition = _previous_composition(candidate)
    if not composition.get("outputs"):
        raise ValueError(
            "Kandidát zatím nemá kompozici/master; nejdřív spusť "
            "kompozici bodu 127.")
    master_output = next((
        item for item in composition["outputs"]
        if item.get("kind") == "master"), None)
    if not master_output:
        raise ValueError("Kompozice kandidáta nemá evidovaný master.")
    master_path = publication.resolve_asset_path(
        master_output["path"], str(folder))
    if master_path is None or publication.sha256_file(master_path) \
            != master_output.get("sha256"):
        raise ValueError("Master kandidáta chybí nebo nesedí jeho SHA-256.")
    normalized_options = _normalize_options(
        {"template_mockups": template_mockups or [],
         "stored_mockup_templates": stored_mockup_templates or []},
        allowed_roots=allowed_roots,
        mockup_templates_dir=mockup_templates_dir,
        mockup_templates_json=mockup_templates_json,
        mockup_license_registry_path=mockup_license_registry_path)
    normalized_templates = normalized_options["template_mockups"]
    normalized_stored = normalized_options["stored_mockup_templates"]
    if not own_scenes and not normalized_templates:
        raise ValueError(
            "Vyber vlastní syntetické scény nebo evidovanou šablonu.")
    with Image.open(master_path) as opened:
        opened.load()
        master = opened.convert("RGB")
    new_outputs = _mockup_outputs(
        folder, int(candidate_id), master, own_scenes=own_scenes,
        templates=normalized_templates, include_previews=False)
    for output in new_outputs:
        resolved = publication.resolve_asset_path(output["path"], str(folder))
        registered = _register_product_file(
            conn, int(product["id"]), folder, resolved, "marketing")
        output.update({
            "path": registered["path"],
            "size_bytes": registered["size_bytes"],
            "sha256": registered["sha256"],
        })
    previous_outputs = composition.get("outputs") or []
    if replace_mockups:
        keep = [item for item in previous_outputs
                if item.get("kind") != "marketing"
                or item.get("file_name", "").endswith(
                    ("01-main.jpg", "02-detail.jpg"))]
        removed = _cleanup_stale_outputs(
            conn, int(product["id"]), folder, composition,
            {item["path"] for item in keep + new_outputs},
            kinds={"marketing"})
        composition["outputs"] = keep + new_outputs
        composition["removed_stale_outputs"] = removed
    else:
        by_path = {item["path"]: item for item in previous_outputs}
        for output in new_outputs:
            by_path[output["path"]] = output
        composition["outputs"] = list(by_path.values())
    options = composition.setdefault("options", {})
    if normalized_templates:
        if replace_mockups:
            options["template_mockups"] = normalized_templates
            options["stored_mockup_templates"] = normalized_stored
        else:
            existing = options.get("template_mockups") or []
            known = {item.get("sha256") for item in existing}
            options["template_mockups"] = existing + [
                item for item in normalized_templates
                if item["sha256"] not in known]
            stored = list(options.get("stored_mockup_templates") or [])
            for name in normalized_stored:
                if name not in stored:
                    stored.append(name)
            options["stored_mockup_templates"] = stored
    elif replace_mockups:
        options["template_mockups"] = []
        options["stored_mockup_templates"] = []
    composition["mockups_used"] = True
    composition["required_asset_kinds"] = sorted(set(
        composition.get("required_asset_kinds") or [])
        | {"generated_image", "upscaler", "mockup"})
    composition["mockups_updated_at"] = _now()
    metadata_path = folder / "03_Metadata" / (
        f"composition-candidate-{candidate_id}.json")
    _atomic_write_json(metadata_path, composition)
    _register_product_file(
        conn, int(product["id"]), folder, metadata_path, "metadata")
    generation_evidence.set_candidate_composition(
        conn, int(candidate_id), composition)
    evidence_ids = _sync_composition_licenses(
        conn, product, candidate, folder, composition, metadata_path)
    composition["license_evidence_ids"] = evidence_ids
    _atomic_write_json(metadata_path, composition)
    generation_evidence.set_candidate_composition(
        conn, int(candidate_id), composition)
    provenance = generation_evidence.export_provenance(
        conn, int(product["id"]))
    return {
        "candidate_id": int(candidate_id),
        "product_id": int(product["id"]),
        "mockups": new_outputs,
        "quality_control": composition.get("quality_control") or (
            composition.get("upscaler") or {}).get("quality_control"),
        "composition": composition,
        "provenance": provenance,
        "evidence": generation_evidence.generation_evidence_status(
            conn, int(product["id"])),
    }

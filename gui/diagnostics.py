"""V-7: diagnostika prostředí — lehké kontroly klíčů, Etsy tokenu, upscaleru a disku.

Kontroly jsou krátké (ping s 5s timeoutem) a nikdy nevyhodí výjimku — výsledek
je vždy řádek se stavem ✓/✗, detailem a tipem, co doplnit v Nastavení.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import core

PING_TIMEOUT = 5.0
MIN_FREE_GB = 1.0
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
POLLINATIONS_URL = "https://gen.pollinations.ai/image/ping?width=64&height=64"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
POLLINATIONS_BALANCE_URL = "https://gen.pollinations.ai/account/balance"
POLLINATIONS_DEFAULT_MODEL = "black-forest-labs/flux.1-schnell"


def _ping(url: str, headers: Optional[Dict[str, str]] = None) -> Tuple[bool, str]:
    """Vrací (ok, detail); ok=True jen pro HTTP 2xx/3xx."""
    try:
        req = urllib.request.Request(url, headers=headers or {}, method="GET")
        with urllib.request.urlopen(req, timeout=PING_TIMEOUT) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except Exception as exc:  # noqa: BLE001 - diagnostika nesmí spadnout na síti
        return False, str(exc) or type(exc).__name__
    if 200 <= code < 400:
        return True, f"HTTP {code}"
    return False, f"HTTP {code}"


def _openrouter_key_check(api_key: str) -> Tuple[bool, str]:
    """GET /api/v1/key: ověří klíč a vrátí zbývající denní limit free modelů.

    Klíč se nikam nevypisuje; detail obsahuje jen počty dotazů.
    """
    req = urllib.request.Request(
        OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {api_key}"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=PING_TIMEOUT) as resp:
            code = resp.status
            payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        return False, f"OpenRouter: {_http_detail(f'HTTP {exc.code}')}"
    except Exception as exc:  # noqa: BLE001 - diagnostika nesmí spadnout na síti
        return False, f"OpenRouter: {str(exc) or type(exc).__name__}"
    if not (200 <= code < 400):
        return False, f"OpenRouter: {_http_detail(f'HTTP {code}')}"
    data = payload.get("data") if isinstance(payload, dict) else None
    daily = data.get("free_model_daily_requests") if isinstance(data, dict) else None
    if isinstance(daily, dict) and daily.get("remaining") is not None:
        return True, (f"Klíč platí; zbývá {daily.get('remaining')} z {daily.get('limit')} "
                      f"bezplatných dotazů na dnešek (použito {daily.get('used')}).")
    return True, "Klíč platí, API odpovídá (denní limit free modelů se nepodařilo přečíst)."
def _fetch_json(url: str, headers: Optional[Dict[str, str]] = None):
    """GET JSON; vrací (data|None, detail). Nikdy nevyhodí výjimku."""
    try:
        req = urllib.request.Request(url, headers=headers or {}, method="GET")
        with urllib.request.urlopen(req, timeout=PING_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace")), f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - diagnostika nesmí spadnout na síti
        return None, str(exc) or type(exc).__name__


def _balance_value(data) -> Optional[float]:
    """Zůstatek Pollen z odpovědi /account/balance (různé tvary pole)."""
    if not isinstance(data, dict):
        return None
    for key in ("balance", "pollen", "amount", "credits", "total"):
        value = data.get(key)
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                pass
        if isinstance(value, dict):
            nested = _balance_value(value)
            if nested is not None:
                return nested
    return None


def _row(name: str, ok: bool, detail: str, tip: str = "") -> Dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail, "tip": tip}


def _http_detail(code_detail: str) -> str:
    """Srozumitelný význam HTTP kódu z detailu _ping."""
    if "401" in code_detail:
        return "klíč odmítnut (401) – zkontroluj, že je v Nastavení uložený aktuální klíč"
    if "403" in code_detail:
        return "přístup zakázán (403) – oprávnění/blokace, ne nutně špatný klíč; ověř skutečným generováním"
    if "429" in code_detail:
        return "limit požadavků (429) – zkus to později"
    return code_detail


def run_checks() -> List[Dict[str, Any]]:
    core.reload_env()  # diagnostika musí testovat právě uložené klíče, ne stav při startu
    cfg = core.read_config()
    checks: List[Dict[str, Any]] = []

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not groq_key:
        checks.append(_row("Groq API klíč", False, "Není nastaven (SEO texty nebudou generovány).",
                           "Doplň klíč v Nastavení."))
    else:
        ok, detail = _ping(GROQ_MODELS_URL, {"Authorization": f"Bearer {groq_key}"})
        checks.append(_row("Groq API klíč", ok, "Klíč platí, API odpovídá." if ok else f"Groq: {_http_detail(detail)}.",
                           "" if ok else "Zkontroluj klíč v Nastavení (po uložení restart GUI není potřeba)."))

    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not openrouter_key:
        checks.append(_row("OpenRouter API klíč (záloha textů)", True,
                           "Není nastaven — záloha při výpadku Groqu neběží, vše funguje jako dosud.",
                           "Pro zálohu doplň klíč v Nastavení (účet zdarma, bez nákupu kreditů)."))
    else:
        ok, detail = _openrouter_key_check(openrouter_key)
        checks.append(_row("OpenRouter API klíč (záloha textů)", ok, detail,
                           "" if ok else "Zkontroluj klíč v Nastavení (po uložení restart GUI není potřeba)."))

    poll_key = os.getenv("POLLINATIONS_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {poll_key}"} if poll_key else None
    ok, detail = _ping(POLLINATIONS_URL, headers)
    if poll_key:
        checks.append(_row("Pollinations API klíč", ok,
                           "Klíč platí, API odpovídá." if ok else f"Pollinations: {_http_detail(detail)}.",
                           "" if ok else "Zkontroluj klíč v Nastavení (po uložení restart GUI není potřeba)."))
    else:
        checks.append(_row("Pollinations API klíč", False,
                           "Není nastaven — gen.pollinations.ai vyžaduje sk_ klíč "
                           "a kladný Quest/placený zůstatek Pollen.",
                           "Doplň klíč v Nastavení (enter.pollinations.ai/keys)."))
    model = os.getenv("POLLINATIONS_MODEL", "").strip() or POLLINATIONS_DEFAULT_MODEL
    if poll_key:
        data, balance_detail = _fetch_json(POLLINATIONS_BALANCE_URL, headers)
        balance = _balance_value(data)
        if balance is not None:
            checks.append(_row(
                "Pollinations zůstatek (Pollen)", balance > 0,
                f"Model {model}; zůstatek {balance:g} Pollen "
                f"(FLUX.1 schnell cca 0,002 Pollen/obraz dle katalogu 21. 12. 2026).",
                "" if balance > 0 else
                "Zůstatek je nulový: uplatni Quest odměny na enter.pollinations.ai; "
                "aplikace sama nedobíjí (rozpočet 0 €)."))
        else:
            # Klíč nemusí mít oprávnění číst zůstatek; to samo o sobě není chyba.
            checks.append(_row(
                "Pollinations zůstatek (Pollen)", True,
                f"Model {model}; zůstatek se nepodařilo zjistit ({balance_detail}) "
                "— klíč k tomu nemusí mít oprávnění.",
                "Zůstatek ověř na enter.pollinations.ai."))

    etsy_key = os.getenv("ETSY_API_KEY", "").strip()
    checks.append(_row("Etsy API klíč", bool(etsy_key), "Nastaven." if etsy_key else "Není nastaven.",
                       "" if etsy_key else "Doplň klíč v Nastavení (potřebný pro API publikaci i token)."))

    token = core.token_status()
    checks.append(_row("Etsy připojení (token)", token["kind"] in ("ok", "warn"), token["detail"],
                       "Připoj se na stránce Etsy." if token["kind"] != "ok" else ""))

    image_cfg = cfg.get("image")
    image_cfg = image_cfg if isinstance(image_cfg, dict) else {}
    mode = str(image_cfg.get("upscaler", "none") or "none").strip()
    if mode in ("", "none"):
        checks.append(_row("Upscaler", True, "Nepoužívá se (upscaler=none)."))
    else:
        raw = str(image_cfg.get("upscaler_path", "")).strip()
        path = Path(raw) if Path(raw).is_absolute() else core.PROJECT_ROOT / raw
        if raw and path.exists():
            checks.append(_row("Upscaler", True, f"Binárka nalezena ({mode}): {path}"))
        else:
            checks.append(_row("Upscaler", False, f"Binárka nenalezena: {path or '(není nastavena)'}",
                               "Doplň cestu v Nastavení, nebo vypni upscaler (upscaler=none)."))

    free_gb = shutil.disk_usage(core.PROJECT_ROOT).free / 1024 ** 3
    checks.append(_row("Volné místo na disku", free_gb >= MIN_FREE_GB, f"{free_gb:.1f} GB volných.",
                       "" if free_gb >= MIN_FREE_GB else "Uvolni místo — generování obrázků potřebuje GB."))
    return checks

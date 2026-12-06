"""V-7: diagnostika prostředí — lehké kontroly klíčů, Etsy tokenu, upscaleru a disku.

Kontroly jsou krátké (ping s 5s timeoutem) a nikdy nevyhodí výjimku — výsledek
je vždy řádek se stavem ✓/✗, detailem a tipem, co doplnit v Nastavení.
"""

from __future__ import annotations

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


def _row(name: str, ok: bool, detail: str, tip: str = "") -> Dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail, "tip": tip}


def run_checks() -> List[Dict[str, Any]]:
    cfg = core.read_config()
    checks: List[Dict[str, Any]] = []

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not groq_key:
        checks.append(_row("Groq API klíč", False, "Není nastaven (SEO texty nebudou generovány).",
                           "Doplň klíč v Nastavení."))
    else:
        ok, detail = _ping(GROQ_MODELS_URL, {"Authorization": f"Bearer {groq_key}"})
        checks.append(_row("Groq API klíč", ok, "Klíč platí, API odpovídá." if ok else f"Klíč odmítnut ({detail}).",
                           "" if ok else "Zkontroluj klíč v Nastavení."))

    ok, detail = _ping(POLLINATIONS_URL)
    checks.append(_row("Pollinations dostupnost", ok, "API je dostupné." if ok else f"Nedostupné ({detail}).",
                       "" if ok else "Zkontroluj připojení k internetu (případně firewall)."))
    if os.getenv("POLLINATIONS_API_KEY", "").strip():
        checks.append(_row("Pollinations API klíč", True, "Nastaven."))
    else:
        checks.append(_row("Pollinations API klíč", True, "Není nastaven — generování funguje i bez klíče, ale s limity.",
                           "Pro vyšší limity doplň klíč v Nastavení."))

    etsy_key = os.getenv("ETSY_API_KEY", "").strip()
    checks.append(_row("Etsy API klíč", bool(etsy_key), "Nastaven." if etsy_key else "Není nastaven.",
                       "" if etsy_key else "Doplň klíč v Nastavení (potřebný pro API publikaci i token)."))

    token = core.token_status()
    checks.append(_row("Etsy připojení (token)", token["kind"] == "ok", token["detail"],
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

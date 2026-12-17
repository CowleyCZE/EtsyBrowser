"""V-2: watchdog vstupní fronty _To_Edit — při nových obrázcích sám spustí zpracování.

Opt-in přes `auto_queue: true` v config.json (přepínač v Nastavení). Běží jako
démon-vlákno MIMO frontu úloh (ta má jen jednoho pracovníka a watchdog by ji
zablokoval); nové soubory zpracuje odesláním běžné úlohy `tasks.process_queue`.
"""

from __future__ import annotations

import threading
from typing import Optional

from src import jobs
from src.logger import setup_logger

from . import core, tasks

logger = setup_logger("etsy_uploader")

INTERVAL_SECONDS = 30.0

_lock = threading.Lock()
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def enabled() -> bool:
    """Je auto-mód zapnutý v Nastavení? (čte se z config.json při každém tiku)."""
    return bool(core.read_config().get("auto_queue", False))


def running() -> bool:
    with _lock:
        return _thread is not None and _thread.is_alive()


def start() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="watchdog-queue", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()


def restart() -> None:
    """Zapne/vypne watchdog podle aktuálního nastavení (volá se po uložení Nastavení)."""
    if enabled():
        start()
    else:
        stop()


def _loop() -> None:
    while not _stop.wait(INTERVAL_SECONDS):
        try:
            _tick()
            _mcp_health_tick()
        except Exception:  # noqa: BLE001 - jedna chyba nesmí watchdog zabít
            pass


def _tick() -> None:
    """Jedna kontrola fronty: něco čeká a nic neběží → odeslat úlohu zpracování."""
    if not enabled() or not tasks.queue_files():
        return
    manager = jobs.get_manager()
    if manager.active_count():
        return
    manager.submit("Auto: zpracování fronty obrázků (watchdog)", tasks.process_queue)


def mcp_health_url() -> str:
    """URL /health MCP serveru (port z MCP_SERVER_PORT, výchozí 8765)."""
    import os

    port = os.environ.get("MCP_SERVER_PORT", "8765").strip() or "8765"
    try:
        port = str(int(port))
    except ValueError:
        port = "8765"
    return f"http://127.0.0.1:{port}/health"


def mcp_health_status(fetch=None) -> dict:
    """Dohled /health MCP serveru (MCP-2); vrací {'ok': bool, 'detail': str}.

    Volá se jen když je v config.json `mcp_health: true`; nikdy nevyhodí
    výjimku a nezastaví watchdog.
    """
    import urllib.request

    url = mcp_health_url()
    if fetch is None:
        def fetch(req):
            return urllib.request.urlopen(req, timeout=3)  # noqa: S310 - lokální adresa

    try:
        with fetch(urllib.request.Request(url)) as resp:
            ok = getattr(resp, "status", 200) == 200
            return {"ok": ok,
                    "detail": "MCP server odpovídá." if ok else f"MCP server vrátil {resp.status}"}
    except Exception as exc:  # noqa: BLE001 - dohled nesmí shodit watchdog
        return {"ok": False, "detail": f"MCP server neodpovídá ({type(exc).__name__}: {exc})"}


def _mcp_health_tick() -> None:
    """Opt-in kontrola MCP serveru (config.json: mcp_health)."""
    if not core.read_config().get("mcp_health", False):
        return
    status = mcp_health_status()
    if not status["ok"]:
        logger.warning("Watchdog: %s", status["detail"])

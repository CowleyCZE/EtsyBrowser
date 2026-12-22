"""V-2: watchdog vstupní fronty _To_Edit — při nových obrázcích sám spustí zpracování.

Opt-in přes `auto_queue: true` v config.json (přepínač v Nastavení). Běží jako
démon-vlákno MIMO frontu úloh (ta má jen jednoho pracovníka a watchdog by ji
zablokoval); nové soubory zpracuje odesláním běžné úlohy `tasks.process_queue`.
Stejné vlákno hlídá i MCP server (`mcp_health: true`, bod 106) — běží proto,
když je zapnutá aspoň jedna z obou voleb, ne jen auto-fronta.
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
# Každé vlákno má vlastní stop-event (bod 106): dřív sdílený event
# způsobil restart race — stop() event nastavil, start() viděl ještě
# živé vlákno a vrátil se, vlákno pak skončilo a watchdog zůstal
# vypnutý, i když nastavení říkalo zapnuto.
_stop_event: Optional[threading.Event] = None
_thread: Optional[threading.Thread] = None


def enabled() -> bool:
    """Je auto-mód zapnutý v Nastavení? (čte se z config.json při každém tiku)."""
    return bool(core.read_config().get("auto_queue", False))


def mcp_health_enabled() -> bool:
    """Je zapnutý dohled MCP serveru? (přepínač v Nastavení, bod 106)."""
    return bool(core.read_config().get("mcp_health", False))


def _should_run() -> bool:
    cfg = core.read_config()
    return bool(cfg.get("auto_queue", False) or cfg.get("mcp_health", False))


def running() -> bool:
    with _lock:
        return _thread is not None and _thread.is_alive()


def start() -> None:
    global _thread, _stop_event
    with _lock:
        if (_thread is not None and _thread.is_alive()
                and _stop_event is not None and not _stop_event.is_set()):
            return
        # Předchozí vlákno může ještě dobíhat po stop(); nové dostane
        # vlastní event, staré skončí podle svého.
        _stop_event = threading.Event()
        _thread = threading.Thread(target=_loop, args=(_stop_event,),
                                   name="watchdog-queue", daemon=True)
        _thread.start()


def stop() -> None:
    with _lock:
        if _stop_event is not None:
            _stop_event.set()


def restart() -> None:
    """Zapne/vypne watchdog podle aktuálního nastavení (volá se po uložení Nastavení).

    Vlákno běží, když je zapnutá auto-fronta, dohled MCP serveru,
    nebo obojí (bod 106).
    """
    if _should_run():
        start()
    else:
        stop()


def _loop(stop_event: threading.Event) -> None:
    while not stop_event.wait(INTERVAL_SECONDS):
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
    if not mcp_health_enabled():
        return
    status = mcp_health_status()
    if not status["ok"]:
        logger.warning("Watchdog: %s", status["detail"])

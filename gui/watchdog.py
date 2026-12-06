"""V-2: watchdog vstupní fronty _To_Edit — při nových obrázcích sám spustí zpracování.

Opt-in přes `auto_queue: true` v config.json (přepínač v Nastavení). Běží jako
démon-vlákno MIMO frontu úloh (ta má jen jednoho pracovníka a watchdog by ji
zablokoval); nové soubory zpracuje odesláním běžné úlohy `tasks.process_queue`.
"""

from __future__ import annotations

import threading
from typing import Optional

from src import jobs

from . import core, tasks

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

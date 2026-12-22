"""Spuštění GUI jedním příkazem: python -m gui  ->  http://127.0.0.1:8080"""

import logging
import os
import re
import sys
import webbrowser

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class _PollingAccessFilter(logging.Filter):
    """Potlačí uvicorn access log pro polling endpointy úloh (úspěšné GET).

    Stránky se na stav úloh ptají každé 2–3 s; bez filtru terminál zaplaví
    řádky GET /jobs/api a GET /jobs/<id>/api. Ostatní requesty i chyby
    (status != 200) se logují dál.
    """

    _POLLING_PATH = re.compile(r"^/jobs(/[^/]+)?/api$")

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args if isinstance(record.args, tuple) else ()
        if len(args) >= 5:
            _client, method, path, _version, status = args[:5]
            if method == "GET" and status == 200 and self._POLLING_PATH.match(str(path)):
                return False
        return True


def _is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return False
        except OSError:
            return True


def _find_available_port(preferred_port: int, host: str = "127.0.0.1") -> int:
    if not _is_port_in_use(preferred_port, host):
        return preferred_port
    # Pokud je výchozí port obsazen, zkusíme další volné porty
    for candidate in range(preferred_port + 1, preferred_port + 50):
        if not _is_port_in_use(candidate, host):
            return candidate
    return preferred_port


def main() -> None:
    try:
        import uvicorn
    except ImportError:
        print("Chybí závislosti GUI. Spusť: pip install -r requirements.txt")
        raise SystemExit(1)

    from gui import core, watchdog

    core.apply_paths(core.read_config())  # cesty ze sekce paths v config.json (GUI-3)
    core.reload_env()
    watchdog.restart()  # V-2: auto-mód fronty podle nastavení (opt-in)

    preferred_port = int(os.getenv("GUI_PORT", "8080"))
    port = _find_available_port(preferred_port, "127.0.0.1")
    if port != preferred_port:
        print(f"Upozornění: Port {preferred_port} je obsazen, používám port {port}.")
    url = f"http://127.0.0.1:{port}"
    print(f"EtsyBrowser GUI běží na {url} (ukončení: Ctrl+C)")
    # Skutečný port pro etsybrowser_health: při obsazeném 8080 běží
    # GUI na fallback portu a health nesmí hlásit cizí službu.
    try:
        import json
        from datetime import datetime, timezone
        from pathlib import Path

        runtime_path = Path(PROJECT_ROOT) / "data" / "gui-runtime.json"
        runtime_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = runtime_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps({
            "port": port, "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }), encoding="utf-8")
        tmp_path.replace(runtime_path)
    except OSError:
        pass  # health si port najde fallback skenem s ověřením identity
    if os.getenv("GUI_NO_BROWSER", "") != "1":
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    logging.getLogger("uvicorn.access").addFilter(_PollingAccessFilter())
    # Jen localhost: klíče a hesla nesmí být dostupné z jiných počítačů
    uvicorn.run("gui.app:app", host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()

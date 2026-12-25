"""Jednorázový tick scheduleru/watchdogu bodu 138.

Spouští ho systemd timer každých 15 minut, ale jednotlivé úlohy jsou
v DB výchozí vypnuté a externí úlohy navíc potřebují allow aktivní
autonomní politiky. Tick proto sám o sobě nic živého nezapíná.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path


def run_tick() -> dict:
    from manager import db as manager_db
    from manager import queries, scheduler
    from mcp_server.tools_autonomy import (
        _scheduler_evaluator,
        _scheduler_handlers,
    )

    db_path = queries.manager_db_path()
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return {"ok": False, "error": "databáze řídicí vrstvy chybí"}
    manager_db.migrate(db_path)
    conn = manager_db.connect(db_path)
    try:
        scheduler.ensure_default_tasks(conn)
        runs = scheduler.run_due_tasks(
            conn, _scheduler_handlers(conn),
            evaluator=_scheduler_evaluator(conn))
        disk = shutil.disk_usage(Path.home())
        checks = scheduler.watchdog_checks(
            conn, disk_free_bytes=disk.free,
            services={"gui": True, "mcp": True})
        watchdog = scheduler.record_watchdog(conn, checks)
        conn.commit()
        return {"ok": True, "runs": runs, "watchdog": watchdog}
    finally:
        conn.close()


def main() -> int:
    print(json.dumps(run_tick(), ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

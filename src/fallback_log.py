"""Měření využití Selenium fallbacku (body 13 a 60).

Selenium uploader je jen omezený fallback; každé jeho skutečné použití
se zapíše do JSONL logu, aby šlo rozhodnout o vyřazení podle dat, ne
odhadu. Log neobsahuje přihlašovací údaje ani obsah produktů.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG_PATH = Path("logs/selenium_fallback_usage.jsonl")


def record_fallback_use(action: str, *, reason: str,
                        log_path: Path | str = DEFAULT_LOG_PATH) -> dict:
    """Zapíše jedno použití fallbacku; důvod je povinný."""
    if not (reason or "").strip():
        raise ValueError("Použití Selenium fallbacku vyžaduje důvod.")
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": action,
        "reason": reason.strip(),
    }
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def fallback_usage_summary(
        log_path: Path | str = DEFAULT_LOG_PATH) -> dict:
    """Souhrn využití fallbacku pro rozhodnutí o útlumu (bod 60)."""
    path = Path(log_path)
    if not path.is_file():
        return {"total": 0, "by_action": {}, "last_used_at": None}
    by_action: dict[str, int] = {}
    total = 0
    last_used_at = None
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        total += 1
        action = entry.get("action", "unknown")
        by_action[action] = by_action.get(action, 0) + 1
        last_used_at = entry.get("timestamp", last_used_at)
    return {"total": total, "by_action": by_action,
            "last_used_at": last_used_at}

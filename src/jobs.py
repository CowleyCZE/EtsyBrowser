"""Fronta úloh na pozadí pro GUI i MCP (bod 101).

- stav úloh je sdílený přes SQLite (data/jobs.db): úloha z MCP je
  vidět a rušitelná v GUI a naopak, globální zámek v DB serializuje
  běh napříč procesy (sdílené API limity a SKU registr),
- výkonná funkce běží v procesu, který úlohu zadal; sdílený je stav,
  zámek, heartbeat a cancel příznak,
- každá úloha má stav, průběh v %, zprávu, log a historii
  (data/jobs_history.json se dál píše jako snapshot z DB),
- výstup `print()` a `sys.stderr` z vlákna úlohy se zachytává do logu úlohy a zároveň
  se dál vypisuje do konzole (stávající kód tak funguje beze změny),
- log každé úlohy se ukládá do logs/jobs/<id>.log (jde stáhnout z GUI),
- zrušení je kooperativní: úloha se zastaví při nejbližším `check_cancel()`
  (viz src/progress.py), čekající úloha se zruší ihned.

Import modulu nemá vedlejší efekty; zachytávání výstupu se zapne až při vytvoření JobManageru.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import progress

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HISTORY_PATH = PROJECT_ROOT / "data" / "jobs_history.json"
DB_PATH = PROJECT_ROOT / "data" / "jobs.db"
LOG_DIR = PROJECT_ROOT / "logs" / "jobs"
DEFAULT_TIMEOUT_SECONDS = 3600.0   # per-úloha limit běhu (kooperativní zrušení)
STUCK_HEARTBEAT_SECONDS = 120.0    # running bez heartbeatu déle = zaseknutá
LOG_RETENTION_DAYS = 30
LOG_RETENTION_MAX_FILES = 200

MAX_LOG_LINES = 3000      # v paměti; úplný log je v souboru
MAX_HISTORY = 100

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
ACTIVE_STATES = (QUEUED, RUNNING)
STATUS_LABELS = {
    QUEUED: "ve frontě",
    RUNNING: "běží",
    DONE: "hotovo",
    FAILED: "chyba",
    CANCELLED: "zrušeno",
}


def _fmt(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S") if ts else ""


class Job:
    def __init__(self, job_id: str, name: str, log_dir: Path):
        self.id = job_id
        self.name = name
        self.status = QUEUED
        self.progress = 0.0
        self.message = ""
        self.error: Optional[str] = None
        self.result: Optional[Any] = None
        self.created = time.time()
        self.started: Optional[float] = None
        self.finished: Optional[float] = None
        self.cancel_event = threading.Event()
        self.timeout_seconds: Optional[float] = DEFAULT_TIMEOUT_SECONDS
        self.heartbeat: Optional[float] = None
        self.timed_out = False
        self.owner = ""
        self.log: List[str] = []
        self.log_total = 0
        self.log_path = log_dir / f"{job_id}.log"
        self._fh = None
        self._lock = threading.Lock()

    # -- log --------------------------------------------------------------
    def add_log(self, line: str) -> None:
        stamped = f"{datetime.now().strftime('%H:%M:%S')}  {line}"
        with self._lock:
            self.log.append(stamped)
            self.log_total += 1
            if len(self.log) > MAX_LOG_LINES:
                del self.log[: len(self.log) - MAX_LOG_LINES]
            try:
                if self._fh is None:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    self._fh = open(self.log_path, "a", encoding="utf-8")
                self._fh.write(stamped + "\n")
                self._fh.flush()
            except OSError:
                pass

    def close_log(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None

    # -- průběh -----------------------------------------------------------
    def set_progress(self, percent: Optional[float], message: Optional[str]) -> None:
        if percent is not None:
            try:
                self.progress = max(0.0, min(100.0, float(percent)))
            except (TypeError, ValueError):
                pass
        if message:
            self.message = str(message)

    # -- serializace ------------------------------------------------------
    def to_dict(self, with_log: bool = False, log_tail: int = 400) -> Dict[str, Any]:
        end = self.finished or time.time()
        duration = int(end - self.started) if self.started else 0
        data: Dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "status_label": STATUS_LABELS.get(self.status, self.status),
            "active": self.status in ACTIVE_STATES,
            "progress": int(round(self.progress)),
            "message": self.message,
            "error": self.error,
            "result": self.result,
            "created": self.created,
            "created_str": _fmt(self.created),
            "started_str": _fmt(self.started),
            "finished_str": _fmt(self.finished),
            "duration": duration,
            "cancel_requested": self.cancel_event.is_set(),
            "timeout_seconds": self.timeout_seconds,
            "heartbeat": self.heartbeat,
            "stuck": bool(
                self.status == RUNNING and self.heartbeat
                and time.time() - self.heartbeat > STUCK_HEARTBEAT_SECONDS),
        }
        if with_log:
            with self._lock:
                lines = list(self.log[-log_tail:])
            if not lines and self.log_path.is_file():
                # Úloha z jiného procesu: log čteme ze sdíleného souboru.
                try:
                    lines = self.log_path.read_text(
                        encoding="utf-8", errors="replace").splitlines()[-log_tail:]
                except OSError:
                    lines = []
            data["log"] = lines
            data["log_truncated"] = self.log_total > len(lines)
        return data

    def to_history(self) -> Dict[str, Any]:
        d = self.to_dict()
        d["log_path"] = str(self.log_path)
        d["started"] = self.started
        d["finished"] = self.finished
        return d

    @classmethod
    def from_history(cls, d: Dict[str, Any], log_dir: Path) -> "Job":
        job = cls(str(d.get("id", "")), str(d.get("name", "")), log_dir)
        job.status = d.get("status", FAILED)
        job.progress = float(d.get("progress", 0) or 0)
        job.message = d.get("message") or ""
        job.error = d.get("error")
        job.result = d.get("result")
        job.created = float(d.get("created") or time.time())
        job.started = d.get("started")
        job.finished = d.get("finished")
        job.timeout_seconds = d.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        job.heartbeat = d.get("heartbeat")
        if d.get("log_path"):
            job.log_path = Path(d["log_path"])
        return job


# ---------------------------------------------------------------------------
# Zachytávání stdout/stderr podle vlákna
# ---------------------------------------------------------------------------
_sinks: Dict[int, Job] = {}
_sinks_lock = threading.Lock()


class _ThreadRouter:
    """Náhrada sys.stdout/sys.stderr: výstup vláken úloh jde do logu úlohy a zároveň do původního proudu."""

    def __init__(self, original):
        self._original = original
        self._buffers: Dict[int, str] = {}
        self._buf_lock = threading.Lock()

    def write(self, text):
        ident = threading.get_ident()
        with _sinks_lock:
            job = _sinks.get(ident)
        if job is not None and text:
            with self._buf_lock:
                buf = self._buffers.get(ident, "") + text
                *lines, rest = buf.split("\n")
                self._buffers[ident] = rest
            for line in lines:
                job.add_log(line.rstrip("\r"))
        if self._original is not None:
            try:
                return self._original.write(text)
            except (OSError, ValueError):
                return len(text)
        return len(text)

    def flush_thread(self, ident: int) -> None:
        with self._buf_lock:
            rest = self._buffers.pop(ident, "")
        if rest.strip():
            with _sinks_lock:
                job = _sinks.get(ident)
            if job is not None:
                job.add_log(rest.rstrip("\r"))

    def flush(self):
        if self._original is not None:
            try:
                self._original.flush()
            except (OSError, ValueError):
                pass

    def isatty(self):
        return False

    def __getattr__(self, name):
        return getattr(self._original, name)


_routers: Dict[str, _ThreadRouter] = {}


def install_capture() -> None:
    """Zajistí, že sys.stdout a sys.stderr jsou směrovače podle vlákna.

    Je idempotentní; volá se při každém spuštění úlohy, takže přežije i situaci, kdy někdo jiný
    (např. pytest) proudy mezitím vyměnil.
    """
    for stream_name in ("stdout", "stderr"):
        current = getattr(sys, stream_name)
        if isinstance(current, _ThreadRouter):
            _routers[stream_name] = current
        else:
            router = _ThreadRouter(current)
            setattr(sys, stream_name, router)
            _routers[stream_name] = router


def _flush_routers(ident: int) -> None:
    for router in list(_routers.values()):
        router.flush_thread(ident)


# ---------------------------------------------------------------------------
# Správce úloh (bod 101: sdílený stav přes SQLite)
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    error TEXT,
    result_json TEXT,
    created REAL NOT NULL,
    started REAL,
    finished REAL,
    heartbeat REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    timeout_seconds REAL,
    owner TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS job_lock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    owner_job_id TEXT
);
INSERT OR IGNORE INTO job_lock (id, owner_job_id) VALUES (1, NULL);
"""


def _result_to_json(result: Any) -> Optional[str]:
    if result is None:
        return None
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(str(result), ensure_ascii=False)


def _result_from_json(raw: Optional[str]) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


class JobManager:
    """Fronta úloh se sdíleným stavem v SQLite (GUI + MCP, bod 101).

    Výkonná funkce běží v procesu, který úlohu zadal. Sdílené přes DB
    jsou: seznam/stav úloh (viditelnost napříč procesy), globální zámek
    běhu (serializace napříč procesy), cancel příznak a heartbeat
    (detekce zaseknutých úloh). Historie se ukládá per-úloha do DB a
    navíc jako snapshot jobs_history.json (unikátní tmp soubor); při
    startu se z JSONu importují záznamy, které v DB chybí (migrace bez
    ztráty historie).
    """

    def __init__(self, max_workers: int = 1, history_path: Path = HISTORY_PATH,
                 log_dir: Path = LOG_DIR, db_path: Optional[Path] = None):
        self._history_path = Path(history_path)
        self._log_dir = Path(log_dir)
        if db_path is not None:
            self._db_path = Path(db_path)
        elif os.environ.get("JOBS_DB_PATH"):
            self._db_path = Path(os.environ["JOBS_DB_PATH"])
        elif self._history_path == HISTORY_PATH:
            self._db_path = DB_PATH
        else:  # testy / vlastní umístění: DB vedle historie
            self._db_path = self._history_path.with_suffix(".db")
        self._owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._lock = threading.RLock()
        self._jobs: Dict[str, Job] = {}      # jen úlohy tohoto procesu
        self._futures: Dict[str, Future] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="job")
        self._init_db()
        self._import_history_json()
        self._reap_stale()
        self._prune_logs()
        install_capture()
        self._monitor_stop = threading.Event()
        self._monitor = threading.Thread(target=self._monitor_loop,
                                         name="jobs-monitor", daemon=True)
        self._monitor.start()

    # -- DB ---------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _db_write(self, sql: str, params: tuple = ()) -> None:
        conn = self._connect()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        job = Job(row["id"], row["name"], self._log_dir)
        job.status = row["status"]
        job.progress = float(row["progress"] or 0)
        job.message = row["message"] or ""
        job.error = row["error"]
        job.result = _result_from_json(row["result_json"])
        job.created = float(row["created"])
        job.started = row["started"]
        job.finished = row["finished"]
        job.heartbeat = row["heartbeat"]
        job.timeout_seconds = row["timeout_seconds"]
        job.owner = row["owner"] or ""
        if row["cancel_requested"]:
            job.cancel_event.set()
        if row["log_path"]:
            job.log_path = Path(row["log_path"])
        return job

    def _persist(self, job: Job, status: Optional[str] = None) -> None:
        self._db_write(
            "INSERT INTO jobs (id, name, status, progress, message, error, "
            "result_json, created, started, finished, heartbeat, "
            "cancel_requested, timeout_seconds, owner, log_path) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
            "status=excluded.status, progress=excluded.progress, "
            "message=excluded.message, error=excluded.error, "
            "result_json=excluded.result_json, started=excluded.started, "
            "finished=excluded.finished, heartbeat=excluded.heartbeat, "
            "cancel_requested=MAX(jobs.cancel_requested, excluded.cancel_requested), "
            "timeout_seconds=excluded.timeout_seconds, owner=excluded.owner, "
            "log_path=excluded.log_path",
            (job.id, job.name, status or job.status, job.progress, job.message,
             job.error, _result_to_json(job.result), job.created, job.started,
             job.finished, job.heartbeat,
             1 if job.cancel_event.is_set() else 0, job.timeout_seconds,
             job.owner or self._owner, str(job.log_path)))
        self._write_history_snapshot()

    def _write_history_snapshot(self) -> None:
        """Snapshot historie do JSONu (kompatibilita); unikátní tmp soubor."""
        try:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created DESC LIMIT ?",
                    (MAX_HISTORY,)).fetchall()
            finally:
                conn.close()
            payload = [self._row_to_job(r).to_history() for r in reversed(rows)]
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._history_path.with_name(
                f"{self._history_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                           encoding="utf-8")
            tmp.replace(self._history_path)
        except (OSError, sqlite3.Error):
            pass

    def _import_history_json(self) -> None:
        """Migrace: záznamy z jobs_history.json chybějící v DB se importují."""
        try:
            items = json.loads(self._history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(items, list):
            return
        conn = self._connect()
        try:
            for d in items:
                if not isinstance(d, dict) or not d.get("id"):
                    continue
                job = Job.from_history(d, self._log_dir)
                if job.status in ACTIVE_STATES:  # zůstalo z předchozího běhu
                    job.status = FAILED
                    job.error = "Úloha byla přerušena ukončením aplikace."
                    job.finished = job.finished or time.time()
                conn.execute(
                    "INSERT OR IGNORE INTO jobs (id, name, status, progress, "
                    "message, error, result_json, created, started, finished, "
                    "heartbeat, cancel_requested, timeout_seconds, owner, log_path) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job.id, job.name, job.status, job.progress, job.message,
                     job.error, _result_to_json(job.result), job.created,
                     job.started, job.finished, job.heartbeat, 0,
                     job.timeout_seconds, "", str(job.log_path)))
            conn.commit()
        finally:
            conn.close()

    def _reap_stale(self) -> None:
        """Running úlohy bez heartbeatu (proces spadl) označ jako přerušené."""
        cutoff = time.time() - STUCK_HEARTBEAT_SECONDS
        conn = self._connect()
        try:
            stale = [r["id"] for r in conn.execute(
                "SELECT id FROM jobs WHERE status = ? AND "
                "(heartbeat IS NULL OR heartbeat < ?)", (RUNNING, cutoff))]
            for job_id in stale:
                conn.execute(
                    "UPDATE jobs SET status = ?, error = ?, finished = ? WHERE id = ?",
                    (FAILED, "Úloha byla přerušena ukončením aplikace.",
                     time.time(), job_id))
                conn.execute(
                    "UPDATE job_lock SET owner_job_id = NULL WHERE owner_job_id = ?",
                    (job_id,))
            conn.commit()
        finally:
            conn.close()

    def _prune_logs(self) -> None:
        """Retence logů: max LOG_RETENTION_MAX_FILES a LOG_RETENTION_DAYS dní.

        Logy aktivních úloh se nemažou.
        """
        try:
            files = sorted(self._log_dir.glob("*.log"),
                           key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return
        active_ids = set()
        try:
            conn = self._connect()
            try:
                active_ids = {r["id"] for r in conn.execute(
                    "SELECT id FROM jobs WHERE status IN (?, ?)", ACTIVE_STATES)}
            finally:
                conn.close()
        except sqlite3.Error:
            pass
        cutoff = time.time() - LOG_RETENTION_DAYS * 86400
        for index, path in enumerate(files):
            if path.stem in active_ids:
                continue
            try:
                if index >= LOG_RETENTION_MAX_FILES or path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass

    # -- monitor: cancel z jiného procesu, heartbeat, timeout ------------
    def _monitor_loop(self) -> None:
        while not self._monitor_stop.wait(0.25):
            try:
                self._monitor_tick()
            except Exception:  # noqa: BLE001 - monitor nesmí zemřít
                pass

    def _monitor_tick(self) -> None:
        with self._lock:
            own = [j for j in self._jobs.values() if j.status in ACTIVE_STATES]
        if not own:
            return
        conn = self._connect()
        try:
            for job in own:
                row = conn.execute(
                    "SELECT cancel_requested FROM jobs WHERE id = ?",
                    (job.id,)).fetchone()
                if row is not None and row["cancel_requested"]:
                    job.cancel_event.set()
                if job.status == RUNNING:
                    job.heartbeat = time.time()
                    conn.execute("UPDATE jobs SET heartbeat = ? WHERE id = ?",
                                 (job.heartbeat, job.id))
                    if (job.timeout_seconds and job.started
                            and time.time() - job.started > job.timeout_seconds
                            and not job.timed_out):
                        job.timed_out = True
                        job.cancel_event.set()
                        job.add_log(
                            f"Úloha překročila časový limit "
                            f"{job.timeout_seconds:g} s, požadováno zrušení…")
            conn.commit()
        finally:
            conn.close()

    # -- globální zámek běhu ----------------------------------------------
    def _acquire_run_lock(self, job: Job) -> bool:
        """Čeká na globální zámek; False, když byla úloha mezitím zrušena."""
        while True:
            if job.cancel_event.is_set():
                return False
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT owner_job_id FROM job_lock WHERE id = 1").fetchone()
                owner = row["owner_job_id"] if row else None
                free = owner is None or owner == job.id
                if not free:
                    owner_row = conn.execute(
                        "SELECT status FROM jobs WHERE id = ?", (owner,)).fetchone()
                    free = owner_row is None or owner_row["status"] not in ACTIVE_STATES
                if free:
                    conn.execute(
                        "UPDATE job_lock SET owner_job_id = ? WHERE id = 1",
                        (job.id,))
                    conn.commit()
                    return True
                conn.rollback()
            finally:
                conn.close()
            # Cancel mohl přijít z jiného procesu přes DB.
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT cancel_requested FROM jobs WHERE id = ?",
                    (job.id,)).fetchone()
                if row is not None and row["cancel_requested"]:
                    job.cancel_event.set()
            finally:
                conn.close()
            time.sleep(0.1)

    def _release_run_lock(self, job: Job) -> None:
        try:
            self._db_write(
                "UPDATE job_lock SET owner_job_id = NULL WHERE owner_job_id = ?",
                (job.id,))
        except sqlite3.Error:
            pass

    # -- veřejné API ------------------------------------------------------
    def submit(self, name: str, func: Callable[..., Any], args: tuple = (),
               kwargs: Optional[dict] = None,
               timeout_seconds: Optional[float] = DEFAULT_TIMEOUT_SECONDS) -> Job:
        job_id = (datetime.now().strftime("%y%m%d-%H%M%S")
                  + "-" + uuid.uuid4().hex[:12])  # delší ID (bod 101)
        job = Job(job_id, name, self._log_dir)
        job.timeout_seconds = timeout_seconds
        job.owner = self._owner
        with self._lock:
            self._jobs[job_id] = job
        self._persist(job)
        with self._lock:
            self._futures[job_id] = self._executor.submit(
                self._run, job, func, args, kwargs or {})
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            own = self._jobs.get(job_id)
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?",
                               (job_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return own
        if own is not None:
            if row["cancel_requested"]:
                own.cancel_event.set()
            return own
        return self._row_to_job(row)

    def list(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created DESC LIMIT ?",
                (limit or MAX_HISTORY,)).fetchall()
        finally:
            conn.close()
        result = []
        for row in rows:
            with self._lock:
                own = self._jobs.get(row["id"])
            if own is not None:
                if row["cancel_requested"]:
                    own.cancel_event.set()
                result.append(own.to_dict())
            else:
                result.append(self._row_to_job(row).to_dict())
        return result

    def active_count(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status IN (?, ?)",
                ACTIVE_STATES).fetchone()
            return int(row["n"])
        finally:
            conn.close()

    def cancel(self, job_id: str) -> bool:
        """Zruší úlohu (i z jiného procesu přes DB příznak).

        Čekající ihned, běžící při nejbližším bezpečném bodě. Vrací
        False, pokud už skončila nebo neexistuje.
        """
        conn = self._connect()
        try:
            row = conn.execute("SELECT status, owner FROM jobs WHERE id = ?",
                               (job_id,)).fetchone()
            if row is None or row["status"] not in ACTIVE_STATES:
                return False
            conn.execute(
                "UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (job_id,))
            conn.commit()
        finally:
            conn.close()
        with self._lock:
            job = self._jobs.get(job_id)
            future = self._futures.get(job_id)
        if job is not None:
            job.cancel_event.set()
            if future is not None and future.cancel():   # ještě nezačala
                self._finish(job, CANCELLED, message="Zrušeno před spuštěním.")
            elif job.status == QUEUED:
                # Vlákno čeká na globální zámek; _acquire_run_lock cancel
                # uvidí a úlohu ukončí jako zrušenou.
                job.add_log("Zrušení požadováno před spuštěním…")
            else:
                job.add_log("Zrušení požadováno, úloha se zastaví při nejbližším kroku…")
        return True

    # -- běh úlohy --------------------------------------------------------
    def _finish(self, job: Job, status: str, error: Optional[str] = None,
                message: Optional[str] = None) -> None:
        if job.timed_out and status in (DONE, CANCELLED):
            status = FAILED
            error = (f"Úloha překročila časový limit "
                     f"{job.timeout_seconds:g} s a byla zrušena.")
        job.finished = time.time()
        if error:
            job.error = error
        if message:
            job.message = message
        if status == DONE:
            job.progress = 100.0
        job.close_log()
        self._release_run_lock(job)
        # Finální stav zveřejni až po zápisu do DB a snapshotu historie.
        # Jinak může jiné vlákno vidět hotovou úlohu, zatímco cancel/list
        # ještě pracují se starým aktivním záznamem.
        self._persist(job, status=status)
        job.status = status
        self._prune_logs()

    def _run(self, job: Job, func: Callable[..., Any], args: tuple, kwargs: dict) -> None:
        ident = threading.get_ident()
        if job.cancel_event.is_set() or not self._acquire_run_lock(job):
            self._finish(job, CANCELLED, message="Zrušeno před spuštěním.")
            return
        install_capture()
        job.status = RUNNING
        job.started = time.time()
        job.heartbeat = job.started
        with _sinks_lock:
            _sinks[ident] = job
        self._persist(job)

        def _report(percent: Optional[float], message: Optional[str]) -> None:
            job.set_progress(percent, message)
            try:
                self._db_write(
                    "UPDATE jobs SET progress = ?, message = ?, heartbeat = ? "
                    "WHERE id = ?",
                    (job.progress, job.message, time.time(), job.id))
            except sqlite3.Error:
                pass

        progress.bind(_report, job.cancel_event)
        status, error = DONE, None
        try:
            result = func(*args, **kwargs)
            if result is False:
                status, error = FAILED, "Úloha skončila neúspěchem (podrobnosti jsou v logu)."
            elif result is not None:
                # Strukturovaný JSON výsledek (dict/list/primitivum, bod 101).
                job.result = result
        except progress.Cancelled:
            status = CANCELLED
            job.add_log("Úloha byla zrušena.")
        except Exception as exc:  # noqa: BLE001 - chybu ukážeme uživateli a zapíšeme do logu
            status, error = FAILED, f"{type(exc).__name__}: {exc}"
            job.add_log(traceback.format_exc())
        finally:
            progress.unbind()
            _flush_routers(ident)
            with _sinks_lock:
                _sinks.pop(ident, None)
        self._finish(job, status, error=error)


_manager: Optional[JobManager] = None
_manager_lock = threading.Lock()


def get_manager() -> JobManager:
    """Líně vytvořený singleton (import modulu nemá vedlejší efekty)."""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = JobManager()
        return _manager

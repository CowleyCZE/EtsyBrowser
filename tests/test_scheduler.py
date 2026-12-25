"""Offline testy plánovaných úloh a watchdogu (bod 138).

Žádné živé timery, Etsy ani síť: handlery, evaluátor i notifier
jsou mocky a čas se všude předává explicitně.
"""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from manager import scheduler

NOW = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)  # 07:00 Europe/Prague


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.executescript(scheduler.SCHEMA_V15_SCHEDULER_SQL)
    scheduler.ensure_default_tasks(connection, NOW)
    yield connection
    connection.close()


def _task(conn, task_key):
    return next(task for task in scheduler.list_tasks(conn)
                if task["task_key"] == task_key)


def _enable_due(conn, task_key, when=NOW,
                scheduled_for="2026-12-25T05:35:00+00:00"):
    """Zapne úlohu a nastaví splatný výskyt na scheduled_for (UTC)."""
    scheduler.set_task_enabled(conn, task_key, True, "owner", when)
    conn.execute(
        "UPDATE scheduled_tasks SET next_run_at = ? WHERE task_key = ?",
        (scheduled_for, task_key))
    conn.commit()


# ---------------------------------------------------------------------------
# Schéma a seed
# ---------------------------------------------------------------------------

def test_schema_tables_columns_and_checks(conn):
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"scheduled_tasks", "scheduled_task_runs",
            "watchdog_events"} <= tables
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(scheduled_tasks)")}
    assert columns == {
        "id", "task_key", "title", "cadence", "enabled", "run_at_time",
        "weekday", "day_of_month", "action", "risk", "last_run_at",
        "last_status", "last_error", "next_run_at", "created_at",
        "updated_at"}
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO scheduled_tasks (task_key, title, cadence, "
            "action, risk) VALUES ('x', 'X', 'hourly', 'a', 'local')")
    conn.rollback()


def test_seed_default_tasks_all_disabled_and_idempotent(conn):
    tasks = scheduler.list_tasks(conn)
    assert [task["task_key"] for task in tasks] == [
        "daily_api_snapshot", "daily_etsy_sync", "daily_listing_health",
        "weekly_cloud_backup", "weekly_report",
        "monthly_terms_fees_review"]
    assert all(task["enabled"] is False for task in tasks)
    assert all(task["next_run_at"] for task in tasks)
    by_key = {task["task_key"]: task for task in tasks}
    assert by_key["daily_api_snapshot"]["risk"] == "read_only"
    assert by_key["daily_etsy_sync"]["risk"] == "read_only"
    assert by_key["weekly_cloud_backup"]["risk"] == "external"
    assert by_key["weekly_report"]["risk"] == "local"
    assert by_key["monthly_terms_fees_review"]["risk"] == "owner_only"

    # Opakovaný seed nepřepíše nastavení majitele.
    scheduler.set_task_enabled(conn, "daily_etsy_sync", True, "owner", NOW)
    again = scheduler.ensure_default_tasks(conn, NOW)
    assert again["created"] == []
    assert _task(conn, "daily_etsy_sync")["enabled"] is True
    assert len(scheduler.list_tasks(conn)) == 6


def test_set_task_enabled_recomputes_next_and_requires_actor(conn):
    enabled = scheduler.set_task_enabled(
        conn, "daily_api_snapshot", True, "owner",
        datetime(2026, 12, 25, 12, 0, tzinfo=UTC))
    # 07:35 Prague už dnes bylo; další běh zítra, žádný catch-up.
    assert enabled["enabled"] is True
    assert enabled["next_run_at"] == "2026-12-26T06:35:00+00:00"
    assert enabled["actor"] == "owner"
    with pytest.raises(ValueError, match="actor"):
        scheduler.set_task_enabled(conn, "daily_api_snapshot", False, "")
    with pytest.raises(ValueError, match="Neznámá úloha"):
        scheduler.set_task_enabled(conn, "nope", True, "owner", NOW)


# ---------------------------------------------------------------------------
# Výpočet příštího běhu
# ---------------------------------------------------------------------------

def test_compute_next_run_daily_weekly_monthly():
    daily = {"cadence": "daily", "run_at_time": "07:35"}
    # 06:00 UTC = 07:00 Prague, dnes 07:35 Prague = 06:35 UTC.
    assert scheduler.compute_next_run(daily, NOW) == datetime(
        2026, 12, 25, 6, 35, tzinfo=UTC)
    # Přesně v čase běhu je příští běh až zítra (striktně po now).
    assert scheduler.compute_next_run(
        daily, datetime(2026, 12, 25, 6, 35, tzinfo=UTC)) == datetime(
        2026, 12, 26, 6, 35, tzinfo=UTC)

    weekly = {"cadence": "weekly", "run_at_time": "08:15", "weekday": 0}
    # 25. 12. 2026 je pátek; příští pondělí 28. 12. 08:15 Prague.
    assert scheduler.compute_next_run(weekly, NOW) == datetime(
        2026, 12, 28, 7, 15, tzinfo=UTC)

    monthly = {"cadence": "monthly", "run_at_time": "09:00",
               "day_of_month": 31}
    # Kratší měsíc: únor 2026 má 28 dní, březen se vrací na 31.
    assert scheduler.compute_next_run(
        monthly, datetime(2026, 1, 31, 9, 0, tzinfo=UTC)) == datetime(
        2026, 2, 28, 8, 0, tzinfo=UTC)
    assert scheduler.compute_next_run(
        monthly, datetime(2026, 2, 28, 8, 0, tzinfo=UTC)) == datetime(
        2026, 3, 31, 7, 0, tzinfo=UTC)


def test_compute_next_run_dst_and_timezone_parameter():
    daily = {"cadence": "daily", "run_at_time": "07:30"}
    # Jarní posun 29. 3. 2026: 07:30 Prague je nově 05:30 UTC.
    assert scheduler.compute_next_run(
        daily, datetime(2026, 3, 28, 8, 0, tzinfo=UTC)) == datetime(
        2026, 3, 29, 5, 30, tzinfo=UTC)
    # Podzimní posun 25. 10. 2026: 07:30 Prague je nově 06:30 UTC.
    assert scheduler.compute_next_run(
        daily, datetime(2026, 10, 24, 8, 0, tzinfo=UTC)) == datetime(
        2026, 10, 25, 6, 30, tzinfo=UTC)
    # Jiné pásmo se respektuje.
    assert scheduler.compute_next_run(
        daily, NOW, timezone_name="UTC") == datetime(
        2026, 12, 25, 7, 30, tzinfo=UTC)
    with pytest.raises(ValueError, match="weekday"):
        scheduler.compute_next_run({"cadence": "weekly"}, NOW)


# ---------------------------------------------------------------------------
# Splatnost, idempotence, vypnuté úlohy
# ---------------------------------------------------------------------------

def test_due_tasks_only_enabled_and_past(conn):
    _enable_due(conn, "daily_api_snapshot")
    due = scheduler.due_tasks(conn, NOW)
    assert [task["task_key"] for task in due] == ["daily_api_snapshot"]
    assert due[0]["scheduled_for"] == "2026-12-25T05:35:00+00:00"
    # Zapnutá úloha v budoucnosti splatná není.
    scheduler.set_task_enabled(conn, "daily_etsy_sync", True, "owner", NOW)
    assert [task["task_key"] for task in scheduler.due_tasks(conn, NOW)] \
        == ["daily_api_snapshot"]


def test_run_due_success_idempotent_and_no_notify(conn):
    # Reálný výskyt 07:35 Prague = 06:35 UTC, tick o 5 minut později.
    tick = datetime(2026, 12, 25, 6, 40, tzinfo=UTC)
    _enable_due(conn, "daily_api_snapshot",
                scheduled_for="2026-12-25T06:35:00+00:00")
    calls, notifications = [], []

    def handler(task):
        calls.append(task["task_key"])
        return {"snapshots": 3}

    handlers = {"daily_api_snapshot": handler}
    first = scheduler.run_due_tasks(
        conn, handlers, now=tick, notifier=notifications.append)
    assert first["counts"] == {"completed": 1}
    run = first["results"][0]
    assert run["status"] == "completed"
    assert run["attempts"] == 1
    assert run["result"]["handler_result"] == {"snapshots": 3}
    assert run["idempotency_key"] == \
        "daily_api_snapshot:2026-12-25T06:35:00+00:00"
    task = _task(conn, "daily_api_snapshot")
    assert task["last_status"] == "completed"
    assert task["next_run_at"] == "2026-12-26T06:35:00+00:00"
    assert notifications == []

    # Druhý tick ve stejný čas nic znovu nespustí.
    second = scheduler.run_due_tasks(
        conn, handlers, now=tick, notifier=notifications.append)
    assert second["due"] == 0
    assert calls == ["daily_api_snapshot"]

    # Ani ruční vrácení next_run_at na tentýž výskyt handler nezavolá.
    conn.execute("UPDATE scheduled_tasks SET next_run_at = ? "
                 "WHERE task_key = 'daily_api_snapshot'",
                 ("2026-12-25T06:35:00+00:00",))
    conn.commit()
    third = scheduler.run_due_tasks(conn, handlers, now=tick)
    assert third["results"][0]["idempotent"] is True
    assert third["results"][0]["executed"] is False
    assert calls == ["daily_api_snapshot"]
    assert len(scheduler.list_runs(conn)) == 1


def test_run_due_disabled_task_skipped_without_run_record(conn):
    conn.execute("UPDATE scheduled_tasks SET next_run_at = ?",
                 ("2026-12-25T05:00:00+00:00",))
    conn.commit()
    report = scheduler.run_due_tasks(
        conn, {"daily_api_snapshot": lambda task: {"ok": True}}, now=NOW)
    assert report["due"] == 0
    assert report["skipped_disabled"] == 6
    assert scheduler.list_runs(conn) == []


# ---------------------------------------------------------------------------
# Evaluátor pro externí akce
# ---------------------------------------------------------------------------

def test_external_task_without_evaluator_needs_owner(conn):
    _enable_due(conn, "weekly_cloud_backup")
    calls, notifications = [], []
    report = scheduler.run_due_tasks(
        conn, {"weekly_cloud_backup": lambda task: calls.append(1)},
        now=NOW, notifier=lambda payload: notifications.append(payload)
        or True)
    run = report["results"][0]
    assert run["status"] == "needs_owner"
    assert run["attempts"] == 0
    assert calls == []  # handler se bez allow vůbec nevolá
    assert len(notifications) == 1
    assert notifications[0]["status"] == "needs_owner"
    assert _task(conn, "weekly_cloud_backup")["last_status"] == \
        "needs_owner"


def test_external_task_evaluator_allow_deny_and_failure(conn):
    _enable_due(conn, "weekly_cloud_backup")
    handlers = {"weekly_cloud_backup": lambda task: {"uploaded": True}}
    allowed = scheduler.run_due_tasks(
        conn, handlers, evaluator=lambda task: {"allow": True,
                                                "reason": "schváleno"},
        now=NOW)
    assert allowed["results"][0]["status"] == "completed"

    _enable_due(conn, "monthly_terms_fees_review")
    denied = scheduler.run_due_tasks(
        conn, {"monthly_terms_fees_review": lambda task: {}},
        evaluator=lambda task: False, now=NOW)
    assert denied["results"][0]["status"] == "needs_owner"

    def broken_evaluator(task):
        raise RuntimeError("policy nedostupná")

    _enable_due(conn, "weekly_cloud_backup",
                scheduled_for="2027-01-01T02:30:00+00:00")
    failed = scheduler.run_due_tasks(
        conn, handlers, evaluator=broken_evaluator,
        now=NOW + timedelta(days=7))
    # Fail-closed: chyba evaluátoru není povolení.
    assert failed["results"][0]["status"] == "needs_owner"
    assert "evaluátor selhal" in failed["results"][0]["error_message"]


def test_read_only_task_runs_without_evaluator(conn):
    _enable_due(conn, "daily_etsy_sync")
    report = scheduler.run_due_tasks(
        conn, {"daily_etsy_sync": lambda task: {"listings": 5}}, now=NOW)
    assert report["results"][0]["status"] == "completed"


# ---------------------------------------------------------------------------
# Selhání, retry/backoff, chybějící handler, notifikace
# ---------------------------------------------------------------------------

def test_handler_failure_retry_backoff_then_success(conn):
    # Reálný výskyt 08:00 Prague = 07:00 UTC, tick 07:05 UTC.
    tick = datetime(2026, 12, 25, 7, 5, tzinfo=UTC)
    _enable_due(conn, "daily_listing_health",
                scheduled_for="2026-12-25T07:00:00+00:00")
    attempts, notifications = [], []

    def flaky(task):
        attempts.append(task["attempt"])
        if len(attempts) < 3:
            raise RuntimeError("dočasná chyba")
        return {"healthy": True}

    handlers = {"daily_listing_health": flaky}
    notifier = lambda payload: notifications.append(payload) or True
    first = scheduler.run_due_tasks(conn, handlers, now=tick,
                                    notifier=notifier)
    run = first["results"][0]
    assert run["status"] == "failed"
    assert run["attempts"] == 1
    assert run["result"]["retry_pending"] is True
    assert run["result"]["backoff_seconds"] == 300
    assert _task(conn, "daily_listing_health")["next_run_at"] == \
        "2026-12-25T07:10:00+00:00"
    assert notifications == []  # mezilehlé selhání neruší

    # Před backoffem úloha splatná není.
    early = scheduler.run_due_tasks(
        conn, handlers, now=tick + timedelta(minutes=4), notifier=notifier)
    assert early["due"] == 0

    second = scheduler.run_due_tasks(
        conn, handlers, now=tick + timedelta(minutes=5), notifier=notifier)
    assert second["results"][0]["attempts"] == 2
    assert second["results"][0]["result"]["backoff_seconds"] == 1800
    assert _task(conn, "daily_listing_health")["next_run_at"] == \
        "2026-12-25T07:40:00+00:00"

    third = scheduler.run_due_tasks(
        conn, handlers, now=tick + timedelta(minutes=35), notifier=notifier)
    run = third["results"][0]
    assert run["status"] == "completed"
    assert run["attempts"] == 3
    # Celou dobu jeden řádek běhu pro jeden plánovaný výskyt.
    runs = scheduler.list_runs(conn, "daily_listing_health")
    assert len(runs) == 1
    assert runs[0]["scheduled_for"] == "2026-12-25T07:00:00+00:00"
    assert attempts == [1, 2, 3]
    assert notifications == []


def test_handler_failure_exhausts_attempts_and_notifies_once(conn):
    tick = datetime(2026, 12, 25, 7, 5, tzinfo=UTC)
    _enable_due(conn, "daily_listing_health",
                scheduled_for="2026-12-25T07:00:00+00:00")
    notifications = []

    def always_fails(task):
        raise ValueError("trvalá chyba")

    handlers = {"daily_listing_health": always_fails}
    notifier = lambda payload: notifications.append(payload) or True
    scheduler.run_due_tasks(conn, handlers, now=tick, notifier=notifier)
    scheduler.run_due_tasks(conn, handlers,
                            now=tick + timedelta(minutes=5),
                            notifier=notifier)
    final = scheduler.run_due_tasks(conn, handlers,
                                    now=tick + timedelta(minutes=35),
                                    notifier=notifier)
    run = final["results"][0]
    assert run["status"] == "failed"
    assert run["attempts"] == 3
    assert run["result"]["retry_pending"] is False
    assert len(notifications) == 1
    assert notifications[0]["severity"] == "critical"
    # Po vyčerpání pokusů plán pokračuje další den, ne retry smyčkou.
    assert _task(conn, "daily_listing_health")["next_run_at"] == \
        "2026-12-26T07:00:00+00:00"


def test_missing_handler_and_notifier_failure_are_evidence(conn):
    _enable_due(conn, "daily_api_snapshot")

    def broken_notifier(payload):
        raise RuntimeError("kanál nedostupný")

    report = scheduler.run_due_tasks(conn, {}, now=NOW,
                                     notifier=broken_notifier)
    run = report["results"][0]
    assert run["status"] == "failed"
    assert "chybí handler" in run["error_message"]
    # Chyba notifikace běh neshodí a je evidovaná.
    assert run["result"]["notification"]["status"] == "failed"
    assert "kanál nedostupný" in run["result"]["notification"]["error"]


# ---------------------------------------------------------------------------
# Ruční spuštění
# ---------------------------------------------------------------------------

def test_run_task_now_disabled_manual_idempotent_keeps_schedule(conn):
    before = _task(conn, "weekly_report")
    calls = []
    handlers = {"weekly_report": lambda task: calls.append(task) or
                {"pages": 1}}
    run = scheduler.run_task_now(conn, "weekly_report", handlers, now=NOW,
                                 idempotency_key="manual-1")
    assert run["status"] == "completed"
    assert calls[0]["manual"] is True
    after = _task(conn, "weekly_report")
    assert after["enabled"] is False
    assert after["next_run_at"] == before["next_run_at"]
    assert after["last_status"] == "completed"

    again = scheduler.run_task_now(conn, "weekly_report", handlers,
                                   now=NOW + timedelta(hours=1),
                                   idempotency_key="manual-1")
    assert again["id"] == run["id"]
    assert again["idempotent"] is True
    assert len(calls) == 1
    with pytest.raises(ValueError, match="Neznámá úloha"):
        scheduler.run_task_now(conn, "nope", handlers, now=NOW)


def test_run_task_now_external_still_needs_evaluator(conn):
    calls = []
    run = scheduler.run_task_now(
        conn, "weekly_cloud_backup",
        {"weekly_cloud_backup": lambda task: calls.append(1)}, now=NOW)
    assert run["status"] == "needs_owner"
    assert calls == []


# ---------------------------------------------------------------------------
# Watchdog
# ---------------------------------------------------------------------------

def test_watchdog_checks_pure_evaluation(conn):
    conn.execute(
        "CREATE TABLE approvals (id INTEGER PRIMARY KEY, "
        "decision TEXT, created_at TEXT)")
    conn.execute("INSERT INTO approvals VALUES (1, 'pending', ?)",
                 ("2026-12-20T06:00:00+00:00",))
    conn.execute("INSERT INTO approvals VALUES (2, 'approved', ?)",
                 ("2026-12-01T06:00:00+00:00",))
    conn.commit()
    checks = scheduler.watchdog_checks(
        conn, NOW,
        disk_free_bytes=512 * 1024 ** 2,
        jobs=[{"id": 7, "status": "running",
               "started_at": "2026-12-24T00:00:00+00:00"},
              {"id": 8, "status": "completed",
               "started_at": "2026-12-01T00:00:00+00:00"}],
        token_expires_at="2026-12-28T06:00:00+00:00",
        services={"gui": "up", "mcp": False},
        last_backup_at="2026-12-10T06:00:00+00:00")
    by_key = {check["check_key"]: check for check in checks}
    assert by_key["disk_free"]["severity"] == "critical"
    assert by_key["stuck_jobs"]["severity"] == "critical"
    assert by_key["stuck_jobs"]["stuck_job_ids"] == [7]
    assert by_key["token_expiry"]["severity"] == "warn"
    assert by_key["service:gui"]["severity"] == "ok"
    assert by_key["service:mcp"]["severity"] == "critical"
    assert by_key["pending_approvals"]["severity"] == "warn"
    assert by_key["pending_approvals"]["pending_count"] == 1
    assert by_key["backup_age"]["severity"] == "warn"
    # Čistá funkce nic nezapsala.
    assert scheduler.list_watchdog_events(conn) == []


def test_watchdog_checks_missing_inputs_emit_nothing(conn):
    assert scheduler.watchdog_checks(conn, NOW) == []
    no_backup = scheduler.watchdog_checks(None, NOW, last_backup_at=False)
    assert no_backup[0]["severity"] == "critical"
    ok = scheduler.watchdog_checks(
        None, NOW, disk_free_bytes=50 * 1024 ** 3, jobs=[],
        token_expires_at="2027-06-01T00:00:00+00:00",
        services={"gui": True}, pending_approvals=[],
        last_backup_at="2026-12-24T06:00:00+00:00")
    assert all(check["severity"] == "ok" for check in ok)


def test_record_watchdog_dedupe_worsen_resolve_and_notify(conn):
    notifications = []
    notifier = lambda payload: notifications.append(payload) or True
    warn = [{"check_key": "disk_free", "severity": "warn",
             "detail": "málo místa"}]
    first = scheduler.record_watchdog(conn, warn, notifier=notifier,
                                      now=NOW)
    assert first["counts"] == {"created": 1, "updated": 0, "resolved": 0,
                               "ok": 0, "notified": 1}
    # Stejný stav znovu: žádná nová událost ani opakovaná notifikace.
    second = scheduler.record_watchdog(
        conn, warn, notifier=notifier, now=NOW + timedelta(hours=1))
    assert second["counts"]["updated"] == 1
    assert second["counts"]["notified"] == 0
    assert len(notifications) == 1
    open_events = scheduler.list_watchdog_events(conn, "open")
    assert len(open_events) == 1
    assert open_events[0]["notification_status"] == "sent"
    assert open_events[0]["last_seen_at"] == "2026-12-25T07:00:00+00:00"

    # Zhoršení warn -> critical notifikuje znovu.
    critical = [{"check_key": "disk_free", "severity": "critical",
                  "detail": "skoro plno"}]
    third = scheduler.record_watchdog(
        conn, critical, notifier=notifier, now=NOW + timedelta(hours=2))
    assert third["counts"]["notified"] == 1
    assert notifications[-1]["severity"] == "critical"

    # Chybějící kontrola ve vstupu událost neuzavře; ok ano.
    scheduler.record_watchdog(conn, [], notifier=notifier,
                              now=NOW + timedelta(hours=3))
    assert len(scheduler.list_watchdog_events(conn, "open")) == 1
    resolved = scheduler.record_watchdog(
        conn, [{"check_key": "disk_free", "severity": "ok",
                "detail": "místa dost"}],
        notifier=notifier, now=NOW + timedelta(hours=4))
    assert resolved["counts"]["resolved"] == 1
    assert scheduler.list_watchdog_events(conn, "open") == []
    event = scheduler.list_watchdog_events(conn, "resolved")[0]
    assert event["resolved_at"] == "2026-12-25T10:00:00+00:00"
    assert len(notifications) == 2  # resolve nenotifikuje


def test_record_watchdog_notifier_failure_evidence_and_retry(conn):
    check = [{"check_key": "service:mcp", "severity": "critical",
              "detail": "mcp neběží"}]

    def broken(payload):
        raise RuntimeError("kanál nedostupný")

    first = scheduler.record_watchdog(conn, check, notifier=broken,
                                      now=NOW)
    assert first["events"][0]["notification"]["status"] == "failed"
    event = scheduler.list_watchdog_events(conn, "open")[0]
    assert event["notification_status"].startswith("failed:")
    assert "kanál nedostupný" in event["notification_status"]

    # Nedodaná notifikace se příště zkusí znovu, dodaná už ne.
    notifications = []
    notifier = lambda payload: notifications.append(payload) or True
    scheduler.record_watchdog(conn, check, notifier=notifier,
                              now=NOW + timedelta(hours=1))
    assert len(notifications) == 1
    scheduler.record_watchdog(conn, check, notifier=notifier,
                              now=NOW + timedelta(hours=2))
    assert len(notifications) == 1
    assert scheduler.list_watchdog_events(conn, "open")[0][
        "notification_status"] == "sent"

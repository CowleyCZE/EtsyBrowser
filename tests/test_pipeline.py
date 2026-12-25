"""Offline testy pipeline stavového automatu (bod 136).

Všechny handlery jsou mocky; žádná síť, Etsy ani generování.
Schéma se aplikuje přímo z SCHEMA_V15_PIPELINE_SQL do in-memory DB.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from manager.pipeline import (
    EXTERNAL_STEP_KEYS,
    SCHEMA_V15_PIPELINE_SQL,
    STEP_KEYS,
    PipelineFatalError,
    PipelineNeedsOwner,
    PipelineNotFoundError,
    PipelineRetryableError,
    PipelineStateError,
    advance_run,
    cancel_run,
    create_handler_registry,
    create_run,
    default_handlers,
    get_run,
    list_runs,
    register_handler,
    retry_run,
)

NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
NOW_ISO = "2026-12-25T12:00:00Z"


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA_V15_PIPELINE_SQL)
    yield connection
    connection.close()


def step_of(run, step_key):
    return next(step for step in run["steps"]
                if step["step_key"] == step_key)


def ok_handlers(calls=None, **overrides):
    """Handlery dokončující každý krok; overrides nahradí konkrétní krok."""
    handlers = {}
    for step_key in STEP_KEYS:
        def handler(payload, step_key=step_key):
            if calls is not None:
                calls.append(step_key)
            return {"done": step_key,
                    "context": {f"{step_key}_ok": True}}
        handlers[step_key] = handler
    handlers.update(overrides)
    return handlers


def allow_all(action, context, run, step):
    return True


def canonical_hash(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Schéma a vytvoření běhu
# ---------------------------------------------------------------------------

def test_schema_has_expected_tables_columns_and_constraints(conn):
    run_columns = {row[1] for row in
                   conn.execute("PRAGMA table_info(pipeline_runs)")}
    assert run_columns == {
        "id", "product_id", "idea_id", "sku", "title", "status",
        "current_step", "context_json", "idempotency_key", "created_by",
        "created_at", "updated_at", "completed_at", "cancelled_at",
        "last_error",
    }
    step_columns = {row[1] for row in
                    conn.execute("PRAGMA table_info(pipeline_steps)")}
    assert step_columns == {
        "id", "run_id", "step_key", "position", "status", "attempts",
        "max_attempts", "next_retry_at", "input_json", "input_hash",
        "output_json", "output_hash", "error_code", "error_message",
        "started_at", "completed_at", "created_at", "updated_at",
    }
    fk = conn.execute("PRAGMA foreign_key_list(pipeline_steps)").fetchall()
    assert [(row[2], row[3], row[4]) for row in fk] == [
        ("pipeline_runs", "run_id", "id")]

    run = create_run(conn, {}, idempotency_key="unique-key", now=NOW)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO pipeline_runs (idempotency_key) VALUES (?)",
            ("unique-key",))
    conn.rollback()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO pipeline_steps (run_id, step_key, position) "
            "VALUES (?, 'research', 99)", (run["id"],))
    conn.rollback()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO pipeline_runs (status) VALUES ('bogus')")
    conn.rollback()


def test_create_run_steps_in_order_and_defaults(conn):
    run = create_run(conn, {"theme": "Japandi"}, sku="SP-261225-01-S",
                     title="Japandi Trio", now=NOW)
    assert run["status"] == "pending"
    assert run["current_step"] == "research"
    assert run["created_by"] == "muse"
    assert run["created_at"] == NOW_ISO
    assert run["updated_at"] == NOW_ISO
    assert run["completed_at"] is None
    assert run["cancelled_at"] is None
    assert run["idempotency_key"] is None
    assert [step["step_key"] for step in run["steps"]] == list(STEP_KEYS)
    assert [step["position"] for step in run["steps"]] == list(
        range(1, len(STEP_KEYS) + 1))
    assert all(step["status"] == "pending" for step in run["steps"])
    assert all(step["attempts"] == 0 for step in run["steps"])
    assert all(step["max_attempts"] == 3 for step in run["steps"])


def test_create_run_is_idempotent_by_key(conn):
    first = create_run(conn, {"theme": "A"}, idempotency_key="run-1",
                       now=NOW)
    second = create_run(conn, {"theme": "B"}, idempotency_key="run-1",
                        now=NOW + timedelta(hours=1))
    assert second["id"] == first["id"]
    assert second["context"] == {"theme": "A"}
    assert conn.execute(
        "SELECT COUNT(*) FROM pipeline_runs").fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM pipeline_steps").fetchone()[0] == len(
            STEP_KEYS)
    # Bez klíče (prázdný řetězec = NULL) vzniká pokaždé nový běh.
    third = create_run(conn, {}, now=NOW)
    fourth = create_run(conn, {}, idempotency_key="", now=NOW)
    assert len({first["id"], third["id"], fourth["id"]}) == 3


def test_create_run_sanitizes_and_limits_context(conn):
    context = {
        "theme": "Japandi",
        "api_key": "SECRET-VALUE-1",
        "nested": {"accessToken": "SECRET-VALUE-2", "note": "ok"},
        "authorization": "Bearer SECRET-VALUE-3",
        "long": "x" * 5000,
        "items": list(range(500)),
        "author": "Cowley",
    }
    run = create_run(conn, context, now=NOW)
    raw = conn.execute(
        "SELECT context_json FROM pipeline_runs WHERE id = ?",
        (run["id"],)).fetchone()[0]
    assert "SECRET-VALUE" not in raw
    assert run["context"]["api_key"] == "[redacted]"
    assert run["context"]["nested"]["accessToken"] == "[redacted]"
    assert run["context"]["nested"]["note"] == "ok"
    assert run["context"]["author"] == "Cowley"
    assert len(run["context"]["long"]) <= 2000
    assert len(run["context"]["items"]) == 100
    with pytest.raises(ValueError):
        create_run(conn, ["not", "a", "dict"])
    with pytest.raises(ValueError):
        create_run(conn, {}, max_attempts=0)


def test_get_and_list_runs(conn):
    first = create_run(conn, {}, sku="A", now=NOW)
    second = create_run(conn, {}, sku="B", now=NOW)
    cancel_run(conn, second["id"], now=NOW)
    assert get_run(conn, first["id"])["sku"] == "A"
    assert [run["id"] for run in list_runs(conn)] == [
        second["id"], first["id"]]
    assert [run["id"] for run in list_runs(conn, status="pending")] == [
        first["id"]]
    assert [run["id"] for run in list_runs(conn, limit=1)] == [second["id"]]
    with pytest.raises(PipelineNotFoundError):
        get_run(conn, 9999)
    with pytest.raises(ValueError):
        list_runs(conn, status="bogus")


# ---------------------------------------------------------------------------
# Advance: pořadí, hash, context merge
# ---------------------------------------------------------------------------

def test_advance_runs_local_steps_in_order_until_external_gate(conn):
    calls = []
    run = create_run(conn, {"theme": "Japandi"}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(calls), now=NOW)
    assert calls == ["research", "idea", "prompt"]
    assert result["executed_steps"] == ["research", "idea", "prompt"]
    assert result["status"] == "needs_owner"
    assert result["current_step"] == "generation"
    generation = step_of(result, "generation")
    assert generation["status"] == "needs_owner"
    assert generation["attempts"] == 0  # brána nespotřebuje pokus
    assert generation["error_code"] == "owner_approval_required"
    assert result["context"]["research_ok"] is True
    assert result["context"]["prompt_ok"] is True
    # needs_owner běh se sám nerozběhne ani s evaluatorem; nutný retry.
    again = advance_run(conn, run["id"], ok_handlers(calls),
                        evaluator=allow_all, now=NOW)
    assert again["status"] == "needs_owner"
    assert calls == ["research", "idea", "prompt"]


def test_advance_max_steps_and_completed_not_repeated(conn):
    calls = []
    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(calls), now=NOW,
                         max_steps=2)
    assert result["executed_steps"] == ["research", "idea"]
    assert result["status"] == "pending"
    assert result["current_step"] == "prompt"
    result = advance_run(conn, run["id"], ok_handlers(calls), now=NOW,
                         max_steps=1)
    assert result["executed_steps"] == ["prompt"]
    assert calls == ["research", "idea", "prompt"]


def test_input_output_hash_and_context_merge(conn):
    def research(payload):
        assert payload["step"]["step_key"] == "research"
        assert payload["step"]["status"] == "running"
        assert payload["step"]["attempts"] == 1
        assert payload["context"] == {"theme": "Japandi"}
        return {"findings": ["a", "b"],
                "context": {"product_id": 42, "sku": "SP-1",
                            "theme": "Japandi Trio",
                            "secret_token": "SECRET-VALUE"}}

    run = create_run(conn, {"theme": "Japandi"}, now=NOW)
    result = advance_run(conn, run["id"],
                         ok_handlers(research=research), now=NOW,
                         max_steps=1)
    step = step_of(result, "research")
    assert step["status"] == "completed"
    assert step["completed_at"] == NOW_ISO
    assert step["input"] == {
        "step_key": "research", "position": 1,
        "context": {"theme": "Japandi"}}
    assert step["input_hash"] == canonical_hash(step["input"])
    assert step["output_hash"] == canonical_hash(step["output"])
    assert step["output"]["findings"] == ["a", "b"]
    # Context merge: přepis, doplnění vazeb, redakce tajemství.
    assert result["context"]["theme"] == "Japandi Trio"
    assert result["context"]["secret_token"] == "[redacted]"
    assert result["product_id"] == 42
    assert result["sku"] == "SP-1"
    raw = conn.execute(
        "SELECT context_json FROM pipeline_runs WHERE id = ?",
        (run["id"],)).fetchone()[0]
    assert "SECRET-VALUE" not in raw


def test_full_run_completes_with_evaluator(conn):
    calls = []
    seen_actions = []

    def evaluator(action, context, run, step):
        seen_actions.append(action)
        assert step["step_key"] == action
        return {"allowed": True}

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(calls),
                         evaluator=evaluator, now=NOW)
    assert result["status"] == "completed"
    assert result["current_step"] is None
    assert result["completed_at"] == NOW_ISO
    assert calls == list(STEP_KEYS)
    assert seen_actions == [key for key in STEP_KEYS
                            if key in EXTERNAL_STEP_KEYS]
    assert all(step["status"] == "completed" for step in result["steps"])
    # Dokončený běh už nic nespustí.
    again = advance_run(conn, run["id"], ok_handlers(calls),
                        evaluator=evaluator, now=NOW)
    assert again["executed_steps"] == []
    assert calls == list(STEP_KEYS)


def test_skipped_step_continues(conn):
    handlers = ok_handlers(
        research=lambda payload: {"status": "skipped", "reason": "hotovo"})
    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], handlers, now=NOW, max_steps=2)
    assert step_of(result, "research")["status"] == "skipped"
    assert step_of(result, "idea")["status"] == "completed"


# ---------------------------------------------------------------------------
# Evaluator brána
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("decision,code", [
    (False, "evaluator_denied"),
    ("deny", "evaluator_denied"),
    ({"allowed": False, "reasons": ["rozpočet"]}, "evaluator_denied"),
    ("needs_owner", "evaluator_needs_owner"),
    ({"status": "needs_owner", "reasons": ["vyber kandidáta"]},
     "evaluator_needs_owner"),
    (None, "evaluator_invalid_response"),
    ("maybe", "evaluator_invalid_response"),
])
def test_evaluator_deny_or_needs_owner_blocks_external_step(
        conn, decision, code):
    calls = []
    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(calls),
                         evaluator=lambda *args: decision, now=NOW)
    assert "generation" not in calls
    assert result["status"] == "needs_owner"
    generation = step_of(result, "generation")
    assert generation["status"] == "needs_owner"
    assert generation["attempts"] == 0
    assert generation["error_code"] == code
    if isinstance(decision, dict) and decision.get("reasons"):
        assert decision["reasons"][0] in generation["error_message"]


def test_evaluator_exception_is_fail_closed(conn):
    calls = []

    def evaluator(action, context, run, step):
        raise RuntimeError("token=SECRET-VALUE")

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(calls),
                         evaluator=evaluator, now=NOW)
    assert "generation" not in calls
    generation = step_of(result, "generation")
    assert generation["error_code"] == "evaluator_error"
    assert "SECRET-VALUE" not in generation["error_message"]


def test_retry_after_gate_then_evaluator_allows(conn):
    calls = []
    run = create_run(conn, {}, now=NOW)
    blocked = advance_run(conn, run["id"], ok_handlers(calls), now=NOW)
    assert blocked["status"] == "needs_owner"
    retried = retry_run(conn, run["id"], now=NOW)
    assert retried["status"] == "pending"
    assert step_of(retried, "generation")["status"] == "pending"
    assert step_of(retried, "generation")["attempts"] == 0
    result = advance_run(conn, run["id"], ok_handlers(calls),
                         evaluator=allow_all, now=NOW)
    assert result["status"] == "completed"
    assert calls == list(STEP_KEYS)


# ---------------------------------------------------------------------------
# Handler outcomes: needs_owner / retry / dead-letter / fatal
# ---------------------------------------------------------------------------

def test_handler_needs_owner_dict_and_exception(conn):
    run = create_run(conn, {}, now=NOW)
    handlers = ok_handlers(research=lambda payload: {
        "status": "needs_owner", "reasons": ["vyber téma"],
        "context": {"candidates": [1, 2]}})
    result = advance_run(conn, run["id"], handlers, now=NOW)
    assert result["status"] == "needs_owner"
    step = step_of(result, "research")
    assert step["attempts"] == 1
    assert step["error_code"] == "needs_owner"
    assert "vyber téma" in step["error_message"]
    assert result["context"]["candidates"] == [1, 2]

    other = create_run(conn, {}, now=NOW)

    def pick(payload):
        raise PipelineNeedsOwner(["vyber kandidáta"])

    result = advance_run(conn, other["id"],
                         ok_handlers(research=pick), now=NOW)
    assert result["status"] == "needs_owner"
    assert "vyber kandidáta" in result["last_error"]


def test_retryable_backoff_and_waiting(conn):
    attempts = {"count": 0}

    def flaky(payload):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PipelineRetryableError("síť nedostupná")
        return {"ok": True}

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(research=flaky),
                         now=NOW)
    step = step_of(result, "research")
    assert result["status"] == "pending"
    assert step["status"] == "pending"
    assert step["attempts"] == 1
    assert step["next_retry_at"] == "2026-12-25T12:01:00Z"  # +60 s
    assert step["error_code"] == "retryable_error"

    # Před časem retry se krok nespustí a nepřeskočí se na další.
    early = advance_run(conn, run["id"], ok_handlers(research=flaky),
                        now=NOW + timedelta(seconds=30))
    assert early["executed_steps"] == []
    assert attempts["count"] == 1

    ready = advance_run(conn, run["id"], ok_handlers(research=flaky),
                        now=NOW + timedelta(seconds=60), max_steps=1)
    assert ready["executed_steps"] == ["research"]
    step = step_of(ready, "research")
    assert step["status"] == "completed"
    assert step["attempts"] == 2
    assert step["next_retry_at"] is None
    assert step["error_code"] is None


def test_backoff_is_exponential_and_capped(conn):
    def always_fail(payload):
        raise PipelineRetryableError("pořád", retry_after_seconds=99999)

    run = create_run(conn, {}, max_attempts=5, now=NOW)
    result = advance_run(conn, run["id"],
                         ok_handlers(research=always_fail), now=NOW,
                         backoff_base_seconds=60, backoff_cap_seconds=300)
    # retry_after nad strop se ořízne na cap.
    assert step_of(result, "research")["next_retry_at"] == \
        "2026-12-25T12:05:00Z"

    other = create_run(conn, {}, max_attempts=5, now=NOW)
    handlers = ok_handlers(
        research=lambda payload: (_ for _ in ()).throw(
            PipelineRetryableError("x")))
    first = advance_run(conn, other["id"], handlers, now=NOW,
                        backoff_base_seconds=60, backoff_cap_seconds=300)
    assert step_of(first, "research")["next_retry_at"] == \
        "2026-12-25T12:01:00Z"
    second = advance_run(conn, other["id"], handlers,
                         now=NOW + timedelta(seconds=60),
                         backoff_base_seconds=60, backoff_cap_seconds=300)
    assert step_of(second, "research")["next_retry_at"] == \
        "2026-12-25T12:03:00Z"  # +120 s od druhého pokusu


def test_dead_letter_after_max_attempts_and_retry_preserves_attempts(conn):
    state = {"fail": True}

    def handler(payload):
        if state["fail"]:
            raise PipelineRetryableError("nejde")
        return {"ok": True}

    run = create_run(conn, {}, max_attempts=2, now=NOW)
    handlers = ok_handlers(research=handler)
    advance_run(conn, run["id"], handlers, now=NOW)
    result = advance_run(conn, run["id"], handlers,
                         now=NOW + timedelta(seconds=60))
    assert result["status"] == "dead_letter"
    step = step_of(result, "research")
    assert step["status"] == "dead_letter"
    assert step["attempts"] == 2
    assert step["next_retry_at"] is None
    # Dead-letter se sám nerozběhne.
    assert advance_run(conn, run["id"], handlers,
                       now=NOW + timedelta(hours=1))["executed_steps"] == []

    state["fail"] = False
    retried = retry_run(conn, run["id"], now=NOW)
    assert retried["status"] == "pending"
    assert step_of(retried, "research")["attempts"] == 2  # zachováno
    result = advance_run(conn, run["id"], handlers, now=NOW, max_steps=1)
    assert step_of(result, "research")["status"] == "completed"
    assert step_of(result, "research")["attempts"] == 3


def test_retry_reset_attempts(conn):
    def handler(payload):
        raise PipelineFatalError("špatný vstup", code="bad_input")

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(research=handler),
                         now=NOW)
    assert result["status"] == "failed"
    step = step_of(result, "research")
    assert step["status"] == "dead_letter"
    assert step["error_code"] == "bad_input"
    assert step["attempts"] == 1

    retried = retry_run(conn, run["id"], step_key="research",
                        reset_attempts=True, now=NOW)
    assert retried["status"] == "pending"
    assert step_of(retried, "research")["attempts"] == 0
    assert step_of(retried, "research")["error_code"] is None
    assert retried["last_error"] is None


def test_generic_handler_exception_is_retryable_and_sanitized(conn):
    def handler(payload):
        raise RuntimeError("Authorization: Bearer SECRET-VALUE")

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], ok_handlers(research=handler),
                         now=NOW)
    step = step_of(result, "research")
    assert step["status"] == "pending"
    assert step["error_code"] == "handler_error"
    assert "SECRET-VALUE" not in step["error_message"]
    assert "SECRET-VALUE" not in (result["last_error"] or "")


def test_invalid_handler_output_is_fatal(conn):
    run = create_run(conn, {}, now=NOW)
    result = advance_run(
        conn, run["id"],
        ok_handlers(research=lambda payload: ["not", "dict"]), now=NOW)
    assert result["status"] == "failed"
    assert step_of(result, "research")["error_code"] == "invalid_output"


def test_missing_handler_and_default_handlers_are_needs_owner(conn):
    assert default_handlers() == {}
    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], default_handlers(), now=NOW)
    assert result["status"] == "needs_owner"
    assert result["current_step"] == "research"
    step = step_of(result, "research")
    assert step["error_code"] == "handler_missing"
    assert step["attempts"] == 0


# ---------------------------------------------------------------------------
# Resume, cancel, retry pravidla
# ---------------------------------------------------------------------------

def test_resume_stale_running_without_repeating_completed(conn):
    calls = []
    run = create_run(conn, {}, now=NOW)
    advance_run(conn, run["id"], ok_handlers(calls), now=NOW, max_steps=1)
    assert calls == ["research"]
    research_hash = step_of(get_run(conn, run["id"]),
                            "research")["output_hash"]
    # Simulace restartu uprostřed kroku idea (pokus už byl spotřebován).
    conn.execute(
        "UPDATE pipeline_steps SET status = 'running', attempts = 1, "
        "started_at = ? WHERE run_id = ? AND step_key = 'idea'",
        (NOW_ISO, run["id"]))
    conn.execute(
        "UPDATE pipeline_runs SET status = 'running', "
        "current_step = 'idea' WHERE id = ?", (run["id"],))
    conn.commit()

    result = advance_run(conn, run["id"], ok_handlers(calls), now=NOW,
                         max_steps=1)
    assert result["executed_steps"] == ["idea"]
    assert calls == ["research", "idea"]
    assert step_of(result, "idea")["status"] == "completed"
    assert step_of(result, "idea")["attempts"] == 2
    assert step_of(result, "research")["output_hash"] == research_hash
    assert step_of(result, "research")["attempts"] == 1


def test_stale_running_with_exhausted_attempts_dead_letters(conn):
    run = create_run(conn, {}, max_attempts=1, now=NOW)
    conn.execute(
        "UPDATE pipeline_steps SET status = 'running', attempts = 1 "
        "WHERE run_id = ? AND step_key = 'research'", (run["id"],))
    conn.execute(
        "UPDATE pipeline_runs SET status = 'running' WHERE id = ?",
        (run["id"],))
    conn.commit()
    calls = []
    result = advance_run(conn, run["id"], ok_handlers(calls), now=NOW)
    assert calls == []
    assert result["status"] == "dead_letter"
    assert step_of(result, "research")["error_code"] == \
        "stale_running_exhausted"


def test_cancel_run_is_terminal_and_respected(conn):
    calls = []
    run = create_run(conn, {}, now=NOW)
    advance_run(conn, run["id"], ok_handlers(calls), now=NOW, max_steps=1)
    cancelled = cancel_run(conn, run["id"], reason="majitel zrušil",
                           now=NOW)
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancelled_at"] == NOW_ISO
    assert step_of(cancelled, "research")["status"] == "completed"
    assert step_of(cancelled, "idea")["status"] == "cancelled"
    # Idempotentní opakované zrušení.
    assert cancel_run(conn, run["id"], now=NOW)["status"] == "cancelled"
    result = advance_run(conn, run["id"], ok_handlers(calls),
                         evaluator=allow_all, now=NOW)
    assert result["executed_steps"] == []
    assert calls == ["research"]
    with pytest.raises(PipelineStateError):
        retry_run(conn, run["id"], now=NOW)


def test_cancel_during_handler_is_respected(conn):
    calls = []
    run = create_run(conn, {}, now=NOW)

    def research(payload):
        calls.append("research")
        cancel_run(conn, run["id"], reason="stop", now=NOW)
        return {"done": True}

    result = advance_run(conn, run["id"],
                         ok_handlers(calls, research=research),
                         evaluator=allow_all, now=NOW)
    assert result["status"] == "cancelled"
    assert calls == ["research"]
    step = step_of(result, "research")
    assert step["status"] == "cancelled"
    assert step["output"] == {"done": True}  # jen pro audit


def test_cancel_completed_run_rejected(conn):
    run = create_run(conn, {}, now=NOW)
    advance_run(conn, run["id"], ok_handlers(), evaluator=allow_all,
                now=NOW)
    with pytest.raises(PipelineStateError):
        cancel_run(conn, run["id"], now=NOW)
    with pytest.raises(PipelineStateError):
        retry_run(conn, run["id"], now=NOW)


def test_retry_rules_for_step_key(conn):
    run = create_run(conn, {}, now=NOW)
    advance_run(conn, run["id"], ok_handlers(), now=NOW, max_steps=1)
    with pytest.raises(PipelineStateError):
        retry_run(conn, run["id"], step_key="research", now=NOW)
    with pytest.raises(PipelineStateError):
        retry_run(conn, run["id"], step_key="prompt", now=NOW)
    with pytest.raises(ValueError):
        retry_run(conn, run["id"], step_key="bogus", now=NOW)
    # Pending krok s budoucím retry lze vynutit.
    conn.execute(
        "UPDATE pipeline_steps SET next_retry_at = ? "
        "WHERE run_id = ? AND step_key = 'idea'",
        ("2026-12-25T13:00:00Z", run["id"]))
    conn.commit()
    retried = retry_run(conn, run["id"], step_key="idea", now=NOW)
    assert step_of(retried, "idea")["next_retry_at"] is None


# ---------------------------------------------------------------------------
# Handler registry
# ---------------------------------------------------------------------------

def test_handler_registry(conn):
    registry = create_handler_registry()
    assert registry.missing() == list(STEP_KEYS)

    @registry.register("research")
    def research(payload):
        return {"ok": True}

    register_handler(registry, "idea", lambda payload: {"ok": True})
    plain = {}
    register_handler(plain, "prompt", lambda payload: {"ok": True})
    assert "research" in registry
    assert registry["idea"] is not None
    assert set(plain) == {"prompt"}
    assert "research" not in registry.missing()
    with pytest.raises(ValueError):
        registry.register("bogus", lambda payload: {})
    with pytest.raises(ValueError):
        registry.register("prompt", "not-callable")
    with pytest.raises(ValueError):
        advance_run(conn, create_run(conn, {}, now=NOW)["id"],
                    {"bogus": lambda payload: {}}, now=NOW)

    run = create_run(conn, {}, now=NOW)
    result = advance_run(conn, run["id"], registry, now=NOW)
    assert result["executed_steps"] == ["research", "idea"]
    assert result["status"] == "needs_owner"
    assert step_of(result, "prompt")["error_code"] == "handler_missing"

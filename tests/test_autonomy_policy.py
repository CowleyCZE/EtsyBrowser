"""Offline testy autonomní politiky (bod 135).

Tabulky si testy vytvářejí přes SCHEMA_V15_POLICY_SQL; žádná síť,
žádné živé akce, žádné tajemství. Aktivace/kill-switch release jen
přes OwnerAuthority z manager.audit.
"""

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from manager import autonomy
from manager.audit import owner_authority

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.executescript(autonomy.SCHEMA_V15_POLICY_SQL)
    yield connection
    connection.close()


def _permissive_policy(**overrides):
    policy = {
        "enabled": True,
        "auto_draft": True,
        "auto_publish": True,
        "auto_price_change": True,
        "allowed_actions": list(autonomy.ACTIONS),
        "allowed_categories": ["wall art"],
        "allowed_themes": ["botanical"],
        "forbidden_terms": ["disney"],
        "daily_neuron_cap": 8000,
        "weekly_neuron_cap": 20000,
        "financial_cap_eur": 10.0,
        "min_opportunity_score": 50,
        "min_margin_percent": 20,
        "min_qc_score": 70,
        "price_min_eur": 3.0,
        "price_max_eur": 20.0,
        "price_max_change_percent": 10,
        "valid_days": 30,
    }
    policy.update(overrides)
    return policy


def _activate(conn, policy=None, now=NOW):
    proposed = autonomy.propose_policy(conn, policy or _permissive_policy(),
                                       now=now)
    return autonomy.activate_policy(conn, proposed["policy_id"],
                                    owner_authority(), now=now)


def _publish_context(**overrides):
    context = {
        "category": "wall art", "theme": "botanical",
        "title": "Botanical poster", "price_eur": 7.9,
        "margin_percent": 60, "qc_score": 95, "opportunity_score": 80,
        "license_complete": True, "delivery_verified": True,
        "ai_disclosure": True, "no_blockers": True, "blockers": [],
    }
    context.update(overrides)
    return context


# --- Default a validace -----------------------------------------------------

def test_default_policy_is_fail_closed():
    default = autonomy.DEFAULT_POLICY
    assert default["enabled"] is False
    assert default["auto_draft"] is False
    assert default["auto_publish"] is False
    assert default["daily_neuron_cap"] == 0
    assert default["weekly_neuron_cap"] == 0
    assert default["financial_cap_eur"] == 0
    assert default["allowed_categories"] == []
    assert default["allowed_themes"] == []
    assert default["allowed_actions"] == []
    assert default["require_license_complete"] is True
    assert default["require_delivery_verified"] is True
    assert default["require_ai_disclosure"] is True
    assert default["require_no_blockers"] is True
    # Normalizace prázdného návrhu = bezpečný default, vstup se nemění.
    assert autonomy.validate_policy({}) == default
    assert autonomy.validate_policy({}) is not default


@pytest.mark.parametrize("policy", [
    {"neznamy_klic": 1},
    {"daily_neuron_cap": 8001},
    {"daily_neuron_cap": -1},
    {"daily_neuron_cap": math.nan},
    {"financial_cap_eur": math.inf},
    {"daily_neuron_cap": 100, "weekly_neuron_cap": 50},
    {"price_min_eur": 10, "price_max_eur": 5},
    {"min_qc_score": 101},
    {"min_margin_percent": -5},
    {"price_max_change_percent": 150},
    {"enabled": "ano"},
    {"valid_days": 0},
    {"valid_days": 365},
    {"allowed_categories": ["x"] * 51},
    {"allowed_categories": ["x" * 81]},
    {"allowed_actions": ["delete_everything"]},
    {"api_key": "cokoliv"},
    {"allowed_themes": ["my secret theme"]},
    {"forbidden_terms": ["password123"]},
    "nejsem dict",
])
def test_validate_policy_rejects_unsafe(policy):
    with pytest.raises(ValueError):
        autonomy.validate_policy(policy)


def test_validate_policy_normalizes_and_dedupes():
    normalized = autonomy.validate_policy({
        "allowed_categories": [" Wall Art ", "wall art", "planner"],
        "daily_neuron_cap": 8000, "weekly_neuron_cap": 8000})
    assert normalized["allowed_categories"] == ["Wall Art", "planner"]
    assert normalized["enabled"] is False  # chybějící klíč = default


# --- Návrh, aktivace, expirace ----------------------------------------------

def test_propose_never_activates(conn):
    proposed = autonomy.propose_policy(
        conn, _permissive_policy(), actor="muse", now=NOW)
    assert proposed["status"] == "draft"
    assert proposed["version"] == 1
    assert proposed["usable"] is False
    current = autonomy.get_policy(conn, now=NOW)
    assert current["status"] == "none"
    assert current["usable"] is False
    result = autonomy.evaluate(conn, "publish", _publish_context(),
                               entity_type="listings", entity_id=1, now=NOW)
    assert result["decision"] == "needs_owner"
    assert "no_active_policy" in result["reasons"]


def test_propose_idempotency_and_conflict(conn):
    first = autonomy.propose_policy(conn, _permissive_policy(),
                                    idempotency_key="navrh-1", now=NOW)
    again = autonomy.propose_policy(conn, _permissive_policy(),
                                    idempotency_key="navrh-1", now=NOW)
    assert again["policy_id"] == first["policy_id"]
    assert again["version"] == first["version"]
    with pytest.raises(ValueError, match="Idempotency konflikt"):
        autonomy.propose_policy(conn, _permissive_policy(valid_days=7),
                                idempotency_key="navrh-1", now=NOW)
    rows = conn.execute("SELECT COUNT(*) FROM autonomy_policies").fetchone()
    assert rows[0] == 1


def test_activation_requires_owner_authority(conn):
    proposed = autonomy.propose_policy(conn, _permissive_policy(), now=NOW)
    for authority in (None, "owner", "muse"):
        with pytest.raises(PermissionError):
            autonomy.activate_policy(conn, proposed["policy_id"], authority,
                                     now=NOW)
    assert autonomy.get_policy(conn, now=NOW)["status"] == "none"
    active = autonomy.activate_policy(conn, version=proposed["version"],
                                      authority=owner_authority(), now=NOW)
    assert active["status"] == "active"
    assert active["usable"] is True
    assert active["activated_by"] == "owner"
    assert active["expires_at"] == "2027-01-24 12:00:00"


def test_activation_supersedes_previous_and_expires(conn):
    first = _activate(conn)
    second_proposed = autonomy.propose_policy(
        conn, _permissive_policy(valid_days=7), now=NOW)
    second = autonomy.activate_policy(
        conn, second_proposed["policy_id"], owner_authority(), now=NOW)
    assert second["version"] == first["version"] + 1
    statuses = dict(conn.execute(
        "SELECT version, status FROM autonomy_policies").fetchall())
    assert statuses[first["version"]] == "superseded"
    assert statuses[second["version"]] == "active"
    # Superseded politiku nelze znovu aktivovat.
    with pytest.raises(ValueError):
        autonomy.activate_policy(conn, first["policy_id"],
                                 owner_authority(), now=NOW)
    # Po expiraci není politika použitelná a akce čeká na majitele.
    later = NOW + timedelta(days=8)
    current = autonomy.get_policy(conn, now=later)
    assert current["status"] == "expired"
    assert current["usable"] is False
    result = autonomy.evaluate(conn, "sync", {}, now=later)
    assert result["decision"] == "needs_owner"
    assert "policy_expired" in result["reasons"]


def test_disabled_and_not_enabled_policy_needs_owner(conn):
    _activate(conn, _permissive_policy(enabled=False))
    result = autonomy.evaluate(conn, "publish", _publish_context(), now=NOW)
    assert result["decision"] == "needs_owner"
    assert "policy_not_enabled" in result["reasons"]
    current = autonomy.get_policy(conn, now=NOW)
    with pytest.raises(PermissionError):
        autonomy.disable_policy(conn, current["policy_id"], "muse", now=NOW)
    disabled = autonomy.disable_policy(conn, current["policy_id"],
                                       owner_authority(), now=NOW)
    assert disabled["status"] == "disabled"
    assert autonomy.get_policy(conn, now=NOW)["status"] == "none"


# --- Kill switch --------------------------------------------------------------

def test_kill_switch_without_policy_and_release_only_owner(conn):
    state = autonomy.engage_kill_switch(conn, "podezřelá aktivita",
                                        actor="muse", now=NOW)
    assert state["kill_switch"] is True
    result = autonomy.evaluate(conn, "sync", {}, now=NOW)
    assert result["decision"] == "needs_owner"
    assert "kill_switch_engaged" in result["reasons"]
    for authority in (None, "owner"):
        with pytest.raises(PermissionError):
            autonomy.release_kill_switch(conn, authority, now=NOW)
    state = autonomy.release_kill_switch(conn, owner_authority(), now=NOW)
    assert state["kill_switch"] is False


def test_kill_switch_blocks_active_policy_until_owner_release(conn):
    _activate(conn)
    assert autonomy.evaluate(conn, "sync", {}, now=NOW)["decision"] == "allow"
    autonomy.engage_kill_switch(conn, "stop", actor="system", now=NOW)
    current = autonomy.get_policy(conn, now=NOW)
    assert current["usable"] is False
    assert current["kill_switch"] is True
    for action in ("generation", "draft", "publish", "price_change",
                   "delivery", "sync", "snapshot"):
        result = autonomy.evaluate(conn, action, _publish_context(), now=NOW)
        assert result["decision"] == "needs_owner", action
    autonomy.release_kill_switch(conn, owner_authority(), now=NOW)
    assert autonomy.evaluate(conn, "sync", {}, now=NOW)["decision"] == "allow"


def test_kill_switch_reason_required_without_secrets(conn):
    with pytest.raises(ValueError):
        autonomy.engage_kill_switch(conn, "", now=NOW)
    with pytest.raises(ValueError):
        autonomy.engage_kill_switch(conn, "token=abc", now=NOW)


# --- Evaluate: rozsah, limity, podmínky --------------------------------------

def test_no_policy_needs_owner_for_all_actions(conn):
    for action in autonomy.ACTIONS:
        result = autonomy.evaluate(conn, action, _publish_context(), now=NOW)
        assert result["decision"] == "needs_owner", action
        assert result["policy_version"] is None


def test_readonly_sync_snapshot_need_explicit_allowance(conn):
    _activate(conn, _permissive_policy(allowed_actions=["sync"]))
    assert autonomy.evaluate(conn, "sync", {}, now=NOW)["decision"] == "allow"
    snapshot = autonomy.evaluate(conn, "snapshot", {}, now=NOW)
    assert snapshot["decision"] == "needs_owner"
    assert "action_not_allowed:snapshot" in snapshot["reasons"]
    scheduler = autonomy.evaluate(
        conn, "scheduler", {"scheduled_action": "publish"}, now=NOW)
    assert scheduler["decision"] == "needs_owner"


def test_category_theme_scope_and_missing(conn):
    _activate(conn)
    ok = autonomy.evaluate(conn, "generation",
                           {"category": "Wall Art", "neuron_estimate": 100},
                           now=NOW)
    assert ok["decision"] == "allow"
    outside = autonomy.evaluate(
        conn, "generation",
        {"category": "mugs", "neuron_estimate": 100}, now=NOW)
    assert outside["decision"] == "needs_owner"
    assert any(r.startswith("category_not_allowed") for r in outside["reasons"])
    missing = autonomy.evaluate(conn, "publish", _publish_context(
        category=None, theme=None), now=NOW)
    assert missing["decision"] == "needs_owner"
    assert "category_or_theme_missing" in missing["reasons"]


def test_forbidden_term_denies(conn):
    _activate(conn)
    result = autonomy.evaluate(
        conn, "publish",
        _publish_context(title="Disney style poster"), now=NOW)
    assert result["decision"] == "deny"
    assert "forbidden_term:disney" in result["reasons"]
    tagged = autonomy.evaluate(
        conn, "draft", _publish_context(tags=["botanical", "DISNEY"]),
        now=NOW)
    assert tagged["decision"] == "deny"


def test_neuron_and_financial_caps(conn):
    _activate(conn)
    base = {"category": "wall art"}
    over_daily = autonomy.evaluate(
        conn, "generation",
        {**base, "neuron_estimate": 100, "used_today": 7950}, now=NOW)
    assert over_daily["decision"] == "deny"
    assert "neuron_daily_cap_exceeded" in over_daily["reasons"]
    over_weekly = autonomy.evaluate(
        conn, "generation",
        {**base, "neuron_estimate": 100, "used_week": 19950}, now=NOW)
    assert over_weekly["decision"] == "deny"
    assert "neuron_weekly_cap_exceeded" in over_weekly["reasons"]
    missing = autonomy.evaluate(conn, "generation", base, now=NOW)
    assert missing["decision"] == "needs_owner"
    assert "neuron_estimate_missing" in missing["reasons"]
    over_cost = autonomy.evaluate(
        conn, "generation",
        {**base, "neuron_estimate": 10, "cost_eur": 3,
         "financial_used_eur": 8}, now=NOW)
    assert over_cost["decision"] == "deny"
    assert "financial_cap_exceeded" in over_cost["reasons"]


def test_score_margin_qc_minima(conn):
    _activate(conn)
    low_qc = autonomy.evaluate(conn, "publish",
                               _publish_context(qc_score=10), now=NOW)
    assert low_qc["decision"] == "deny"
    assert "qc_score_below_min" in low_qc["reasons"]
    low_margin = autonomy.evaluate(conn, "publish",
                                   _publish_context(margin_percent=5),
                                   now=NOW)
    assert low_margin["decision"] == "deny"
    missing_qc = autonomy.evaluate(
        conn, "publish",
        {k: v for k, v in _publish_context().items() if k != "qc_score"},
        now=NOW)
    assert missing_qc["decision"] == "needs_owner"
    assert "qc_score_missing" in missing_qc["reasons"]
    low_opportunity = autonomy.evaluate(
        conn, "candidate_select",
        {"category": "wall art", "opportunity_score": 10}, now=NOW)
    assert low_opportunity["decision"] == "deny"


def test_price_band_and_change(conn):
    _activate(conn)
    out_of_band = autonomy.evaluate(conn, "publish",
                                    _publish_context(price_eur=99), now=NOW)
    assert out_of_band["decision"] == "deny"
    assert "price_out_of_band" in out_of_band["reasons"]
    ok_change = autonomy.evaluate(
        conn, "price_change",
        {"price_eur": 8.5, "old_price_eur": 8.0}, now=NOW)
    assert ok_change["decision"] == "allow"
    big_change = autonomy.evaluate(
        conn, "price_change",
        {"price_eur": 10.0, "old_price_eur": 8.0}, now=NOW)
    assert big_change["decision"] == "deny"
    assert "price_change_exceeds_max_percent" in big_change["reasons"]
    missing_old = autonomy.evaluate(conn, "price_change",
                                    {"price_eur": 8.5}, now=NOW)
    assert missing_old["decision"] == "needs_owner"


def test_auto_flags_gate_draft_publish_price(conn):
    _activate(conn, _permissive_policy(auto_publish=False,
                                       auto_draft=False,
                                       auto_price_change=False))
    publish = autonomy.evaluate(conn, "publish", _publish_context(), now=NOW)
    assert publish["decision"] == "needs_owner"
    assert "auto_publish_disabled" in publish["reasons"]
    draft = autonomy.evaluate(conn, "draft", _publish_context(), now=NOW)
    assert "auto_draft_disabled" in draft["reasons"]


@pytest.mark.parametrize("field", ["license_complete", "delivery_verified",
                                   "ai_disclosure", "no_blockers"])
def test_publish_conditions_missing_vs_false(conn, field):
    _activate(conn)
    context = _publish_context()
    del context[field]
    if field == "no_blockers":
        del context["blockers"]
    missing = autonomy.evaluate(conn, "publish", context, now=NOW)
    assert missing["decision"] == "needs_owner"
    assert f"{field}_missing" in missing["reasons"]
    false_context = _publish_context(**{field: False})
    if field == "no_blockers":
        false_context["blockers"] = ["chybí licence"]
    denied = autonomy.evaluate(conn, "publish", false_context, now=NOW)
    assert denied["decision"] == "deny"


def test_publish_allow_happy_path(conn):
    active = _activate(conn)
    result = autonomy.evaluate(conn, "publish", _publish_context(),
                               entity_type="listings", entity_id=42, now=NOW)
    assert result["decision"] == "allow"
    assert result["policy_version"] == active["version"]
    assert result["decision_id"] is not None
    assert len(result["inputs_hash"]) == 64


def test_unknown_action_and_actor_rejected(conn):
    with pytest.raises(ValueError):
        autonomy.evaluate(conn, "delete", {}, now=NOW)
    with pytest.raises(ValueError):
        autonomy.evaluate(conn, "sync", {}, actor="hacker", now=NOW)


# --- Audit, idempotence, sanitizace ------------------------------------------

def test_evaluate_audits_and_sanitizes_inputs(conn):
    _activate(conn)
    context = _publish_context(api_key="test-api-key-value",
                               note="password=hunter2",
                               nested={"token": "abc", "ok": "viditelné"})
    result = autonomy.evaluate(conn, "publish", context,
                               entity_type="listings", entity_id=7, now=NOW)
    assert result["decision"] == "allow"
    decisions = autonomy.list_decisions(conn, limit=5)
    latest = decisions[0]
    assert latest["id"] == result["decision_id"]
    assert latest["decision"] == "allow"
    stored = json.dumps(latest["inputs"], ensure_ascii=False)
    assert "test-api-key-value" not in stored
    assert "hunter2" not in stored
    assert "api_key" not in stored
    assert latest["inputs"]["nested"] == {"ok": "viditelné"}


def test_evaluate_idempotent_replay_and_conflict(conn):
    _activate(conn)
    first = autonomy.evaluate(conn, "sync", {"source": "scheduler"},
                              idempotency_key="sync-1", now=NOW)
    replay = autonomy.evaluate(conn, "sync", {"source": "scheduler"},
                               idempotency_key="sync-1", now=NOW)
    assert replay["decision_id"] == first["decision_id"]
    assert replay["idempotent_replay"] is True
    count = conn.execute(
        "SELECT COUNT(*) FROM autonomy_decisions"
        " WHERE idempotency_key = 'sync-1'").fetchone()[0]
    assert count == 1
    with pytest.raises(ValueError, match="Idempotency konflikt"):
        autonomy.evaluate(conn, "sync", {"source": "jiny"},
                          idempotency_key="sync-1", now=NOW)


def test_evaluate_hash_deterministic_and_record_false(conn):
    _activate(conn)
    one = autonomy.evaluate(conn, "sync", {"b": 2, "a": 1},
                            record=False, now=NOW)
    two = autonomy.evaluate(conn, "sync", {"a": 1, "b": 2},
                            record=False, now=NOW)
    assert one["inputs_hash"] == two["inputs_hash"]
    assert one["decision_id"] is None
    recorded = [d for d in autonomy.list_decisions(conn)
                if d["action"] == "sync"]
    assert recorded == []


def test_list_decisions_newest_first(conn):
    autonomy.propose_policy(conn, _permissive_policy(), now=NOW)
    autonomy.evaluate(conn, "sync", {}, now=NOW)
    decisions = autonomy.list_decisions(conn, limit=2)
    assert [d["action"] for d in decisions] == ["sync", "policy_propose"]
    assert decisions[1]["decision"] == "needs_owner"


# --- Evidence autonomního schválení ------------------------------------------

def test_record_policy_approval_without_fake_owner_approval(conn):
    conn.execute(
        "CREATE TABLE approvals (id INTEGER PRIMARY KEY, decided_by TEXT)")
    _activate(conn)
    evaluation = autonomy.evaluate(conn, "publish", _publish_context(),
                                   entity_type="listings", entity_id=42,
                                   record=False, now=NOW)
    assert evaluation["decision"] == "allow"
    recorded = autonomy.record_policy_approval(conn, 42, evaluation, now=NOW)
    assert recorded["already_recorded"] is False
    again = autonomy.record_policy_approval(conn, 42, evaluation, now=NOW)
    assert again["decision_id"] == recorded["decision_id"]
    assert again["already_recorded"] is True
    # Žádné falešné schválení majitele nevzniklo.
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    verified = autonomy.verify_policy_decision(
        conn, recorded["decision_id"], action="publish", listing_id=42,
        inputs_hash=evaluation["inputs_hash"], now=NOW)
    assert verified is not None
    assert verified["decision"] == "allow"
    # Kill switch bránu znovu zavře.
    autonomy.engage_kill_switch(conn, "stop", now=NOW)
    assert autonomy.verify_policy_decision(
        conn, recorded["decision_id"], action="publish", listing_id=42,
        now=NOW) is None


def test_record_policy_approval_rejects_non_allow_and_stale(conn):
    _activate(conn)
    denied = autonomy.evaluate(conn, "publish",
                               _publish_context(license_complete=False),
                               entity_type="listings", entity_id=42, now=NOW)
    assert denied["decision"] == "deny"
    with pytest.raises(PermissionError):
        autonomy.record_policy_approval(conn, 42, denied, now=NOW)
    allowed = autonomy.evaluate(conn, "publish", _publish_context(),
                                entity_type="listings", entity_id=42,
                                record=False, now=NOW)
    autonomy.engage_kill_switch(conn, "stop", now=NOW)
    with pytest.raises(PermissionError):
        autonomy.record_policy_approval(conn, 42, allowed, now=NOW)


def test_recorded_evaluation_approval_reuses_decision(conn):
    _activate(conn)
    evaluation = autonomy.evaluate(conn, "draft", _publish_context(),
                                   entity_type="listings", entity_id=9,
                                   now=NOW)
    recorded = autonomy.record_policy_approval(conn, 9, evaluation, now=NOW)
    assert recorded["decision_id"] == evaluation["decision_id"]
    assert recorded["already_recorded"] is True
    with pytest.raises(PermissionError):
        autonomy.record_policy_approval(conn, 10, evaluation, now=NOW)

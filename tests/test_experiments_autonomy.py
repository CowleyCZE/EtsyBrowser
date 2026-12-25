"""Offline testy autonomních experimentů s listingy (bod 141).

Modul sám Etsy nevolá: testy ověřují metriky, validaci návrhu,
fail-closed plán podle politiky, evidenci aplikace/vyhodnocení/
rollbacku a limity návrhu přecenění nad in-memory DB.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from manager import experiments_autonomy as exp

START = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

# Kumulativní čítače při startu + přírůstky za výchozí 14denní období:
# 700 zobrazení, 35 oblíbených, 7 objednávek (konverze 1 %), 55,30 EUR.
BASELINE_METRICS = {
    "views": 1000, "num_favorers": 50, "orders": 10, "revenue": 79.0,
    "period": {"days": 14, "views": 700, "favorites": 35,
               "orders": 7, "revenue": 55.30},
}
# Po 14 dnech: +700 zobrazení, +70 oblíbených, +14 objednávek
# (konverze 2 %), +110,60 EUR — materiální zlepšení.
CURRENT_BETTER = {"views": 1700, "favorites": 120, "orders": 24,
                  "revenue": 189.60}
# Po 14 dnech: +700 zobrazení, ale jen +2 objednávky a +15,80 EUR —
# konverze i tržby/den materiálně padají.
CURRENT_WORSE = {"views": 1700, "favorites": 60, "orders": 12,
                 "revenue": 94.80}
# Po 14 dnech prakticky stejné sazby jako výchozí období.
CURRENT_SAME = {"views": 1700, "favorites": 85, "orders": 17,
                "revenue": 134.30}

ALLOW = {"decision": "allow", "policy_version": 3, "policy_id": 1,
         "decision_id": 42, "action": "price_change",
         "entity_type": "listings", "entity_id": 1,
         "reasons": ["policy_allows_action"]}


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE listings (
            id INTEGER PRIMARY KEY,
            etsy_listing_id INTEGER UNIQUE,
            title TEXT, tags TEXT, price REAL, currency TEXT,
            state TEXT NOT NULL DEFAULT 'active',
            version INTEGER NOT NULL DEFAULT 1
        );
        INSERT INTO listings (id, etsy_listing_id, title, tags, price,
                              currency)
        VALUES (1, 4646411443, 'Winter Botanical Poster',
                'botanical poster, winter wall art', 7.90, 'EUR');
        """)
    connection.executescript(exp.SCHEMA_V15_EXPERIMENTS_SQL)
    yield connection
    connection.close()


def _propose_price(conn, **overrides):
    kwargs = {
        "proposed": {"price": 6.90, "currency": "EUR"},
        "baseline": {"price": 7.90, "currency": "EUR",
                     "metrics": BASELINE_METRICS},
    }
    kwargs.update(overrides)
    return exp.propose_experiment(conn, 1, "price", **kwargs)


def _running_price(conn):
    experiment = _propose_price(conn)
    plan = exp.plan_experiment_action(conn, experiment["id"], ALLOW)
    assert plan["decision"] == "allow"
    applied = exp.record_applied(
        conn, experiment["id"],
        {"price": 6.90, "currency": "EUR", "listing_version": 2,
         "tool": "price_change"},
        policy_version=3, now=START)
    assert applied["status"] == "running"
    return applied


# --- Metriky ---------------------------------------------------------------

def test_evaluate_metrics_keep_with_conversion():
    result = exp.evaluate_metrics(
        BASELINE_METRICS, CURRENT_BETTER, 14, experiment_type="price")

    assert result["decision"] == "keep"
    assert result["increments"] == {"views": 700, "favorites": 70,
                                    "orders": 14, "revenue": 110.6}
    assert result["conversion_rate"] == pytest.approx(0.02)
    assert result["favorite_rate"] == pytest.approx(0.10)
    assert result["unknown"] == []
    assert result["reset"] == []
    assert any(reason.startswith("material_gain:")
               for reason in result["reasons"])


def test_evaluate_metrics_rollback_on_material_drop():
    result = exp.evaluate_metrics(
        BASELINE_METRICS, CURRENT_WORSE, 14, experiment_type="price")

    assert result["decision"] == "rollback"
    assert any(reason.startswith("material_drop:")
               for reason in result["reasons"])


def test_evaluate_metrics_inconclusive_no_material_change():
    result = exp.evaluate_metrics(
        BASELINE_METRICS, CURRENT_SAME, 14, experiment_type="price")

    assert result["decision"] == "inconclusive"
    assert "mixed_or_no_material_change" in result["reasons"]


def test_evaluate_metrics_title_uses_views_and_favorites():
    result = exp.evaluate_metrics(
        BASELINE_METRICS, CURRENT_BETTER, 14, experiment_type="title")

    assert result["decision"] == "keep"
    assert {signal["metric"] for signal in result["signals"]} == {
        "views_per_day", "favorite_rate"}


def test_evaluate_metrics_minimum_duration_and_sample():
    early = exp.evaluate_metrics(
        BASELINE_METRICS, CURRENT_BETTER, 3, experiment_type="price")
    assert early["decision"] == "inconclusive"
    assert "minimum_duration_not_reached" in early["reasons"]

    small = exp.evaluate_metrics(
        BASELINE_METRICS,
        {"views": 1050, "favorites": 55, "orders": 11, "revenue": 86.9},
        14, experiment_type="price")
    assert small["decision"] == "inconclusive"
    assert "insufficient_sample:views" in small["reasons"]


def test_evaluate_metrics_unknown_and_reset_counters():
    unknown = exp.evaluate_metrics(
        BASELINE_METRICS,
        {"views": 1700, "favorites": None, "revenue": 189.60},
        14, experiment_type="price")
    assert unknown["decision"] == "inconclusive"
    assert "orders" in unknown["unknown"]
    assert unknown["increments"]["orders"] is None
    assert unknown["conversion_rate"] is None

    reset = exp.evaluate_metrics(
        BASELINE_METRICS,
        {"views": 20, "favorites": 120, "orders": 24,
         "revenue": 189.60},
        14, experiment_type="price")
    assert reset["decision"] == "inconclusive"
    assert reset["reset"] == ["views"]
    assert reset["increments"]["views"] is None
    assert any(reason.startswith("counter_reset:")
               for reason in reset["reasons"])


def test_evaluate_metrics_without_baseline_period_is_inconclusive():
    baseline = {key: value for key, value in BASELINE_METRICS.items()
                if key != "period"}
    result = exp.evaluate_metrics(
        baseline, CURRENT_BETTER, 14, experiment_type="price")

    assert result["decision"] == "inconclusive"
    assert "baseline_period_missing" in result["reasons"]
    # Přírůstky a konverze se přesto vykážou, jen se netvrdí zlepšení.
    assert result["increments"]["views"] == 700
    assert result["conversion_rate"] == pytest.approx(0.02)


def test_evaluate_metrics_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="days"):
        exp.evaluate_metrics(BASELINE_METRICS, CURRENT_BETTER, -1)
    with pytest.raises(ValueError, match="views"):
        exp.evaluate_metrics({"views": -5}, CURRENT_BETTER, 14)
    with pytest.raises(ValueError, match="typ experimentu"):
        exp.evaluate_metrics(BASELINE_METRICS, CURRENT_BETTER, 14,
                             experiment_type="description")


# --- Návrh: validace a idempotence ------------------------------------------

def test_propose_experiment_stores_baseline_and_proposed(conn):
    experiment = _propose_price(conn, idempotency_key="exp-1")

    assert experiment["status"] == "proposed"
    assert experiment["listing_id"] == 1
    assert experiment["etsy_listing_id"] == 4646411443
    assert experiment["proposed"] == {"price": 6.90, "currency": "EUR"}
    assert experiment["baseline"]["price"] == 7.90
    assert experiment["baseline"]["metrics"]["views"] == 1000
    assert experiment["evaluate_after_days"] == 14
    assert experiment["idempotent_replay"] is False


def test_propose_experiment_idempotence_and_conflict(conn):
    first = _propose_price(conn, idempotency_key="exp-1")
    again = _propose_price(conn, idempotency_key="exp-1")
    assert again["id"] == first["id"]
    assert again["idempotent_replay"] is True
    assert len(exp.list_experiments(conn)) == 1

    with pytest.raises(ValueError, match="Idempotency konflikt"):
        _propose_price(conn, proposed={"price": 5.90},
                       idempotency_key="exp-1")


def test_propose_title_and_tags_validation(conn):
    title = exp.propose_experiment(
        conn, 1, "title",
        proposed={"title": "Winter Botanical Wall Art Poster"},
        baseline={"metrics": BASELINE_METRICS})
    # Baseline titulek se doplnil z řádku listings.
    assert title["baseline"]["title"] == "Winter Botanical Poster"

    with pytest.raises(ValueError, match="140"):
        exp.propose_experiment(conn, 1, "title", proposed="x" * 141,
                               baseline="Old title")
    with pytest.raises(ValueError, match="shodná"):
        exp.propose_experiment(conn, 1, "title",
                               proposed="Winter Botanical Poster",
                               baseline="Winter Botanical Poster")

    tags = exp.propose_experiment(
        conn, 1, "tags",
        proposed=["botanical poster", "christmas wall art"],
        baseline={"metrics": BASELINE_METRICS})
    assert tags["baseline"]["tags"] == ["botanical poster",
                                        "winter wall art"]
    with pytest.raises(ValueError, match="13"):
        exp.propose_experiment(
            conn, 1, "tags",
            proposed=[f"tag {index}" for index in range(14)],
            baseline=["old tag"])
    with pytest.raises(ValueError, match="20"):
        exp.propose_experiment(conn, 1, "tags",
                               proposed=["x" * 21], baseline=["old"])
    with pytest.raises(ValueError, match="Duplicitní"):
        exp.propose_experiment(conn, 1, "tags",
                               proposed=["Poster", "poster"],
                               baseline=["old"])


def test_propose_price_validation(conn):
    for bad in (0, -1, "abc", 7.999, True):
        with pytest.raises(ValueError, match="[Cc]ena"):
            _propose_price(conn, proposed={"price": bad})
    with pytest.raises(ValueError, match="shodná"):
        _propose_price(conn, proposed={"price": 7.90})
    with pytest.raises(ValueError, match="Měna"):
        _propose_price(conn, proposed={"price": 6.90, "currency": "USD"})
    with pytest.raises(ValueError, match="nepovolené klíče"):
        _propose_price(conn, proposed={"price": 6.90, "title": "Nový"})
    with pytest.raises(ValueError, match="neexistuje"):
        exp.propose_experiment(conn, 999, "price", proposed=6.90,
                               baseline=7.90)
    with pytest.raises(ValueError, match="evaluate_after_days"):
        _propose_price(conn, evaluate_after_days=0)


def test_propose_rejected_while_another_experiment_running(conn):
    _running_price(conn)
    with pytest.raises(ValueError, match="běžící experiment"):
        exp.propose_experiment(conn, 1, "title", proposed="Nový titulek",
                               baseline="Winter Botanical Poster")


# --- Plán podle politiky ------------------------------------------------------

def test_plan_without_allow_is_needs_owner_only(conn):
    experiment = _propose_price(conn)
    for evaluation in (None, {}, {"decision": "needs_owner",
                                  "policy_version": 3},
                       {"decision": "deny", "policy_version": 3,
                        "reasons": ["price_out_of_band"]},
                       {"decision": "allow"}):  # allow bez verze
        plan = exp.plan_experiment_action(
            conn, experiment["id"], evaluation)
        assert plan["decision"] == "needs_owner"
        assert plan["plan"] is None
        assert plan["applied_to_etsy"] is False
        stored = exp.get_experiment(conn, experiment["id"])
        assert stored["status"] == "needs_owner"
        assert stored["applied"] is None
        assert stored["started_at"] is None
    # Každá evaluace je auditovně zapsaná.
    evaluations = stored["result"]["policy_evaluations"]
    assert len(evaluations) == 5


def test_plan_with_allow_returns_exact_change_and_rollback(conn):
    experiment = _propose_price(conn)
    exp.plan_experiment_action(conn, experiment["id"], None)

    plan = exp.plan_experiment_action(conn, experiment["id"], ALLOW)

    assert plan["decision"] == "allow"
    assert plan["changes"] == {"price": 6.90, "currency": "EUR"}
    assert plan["rollback_values"] == {"price": 7.90, "currency": "EUR"}
    assert plan["coordinator_tool"] == "price_change"
    assert plan["policy_version"] == 3
    assert plan["applied_to_etsy"] is False
    # Plán sám nic neprovedl: experiment dál neběží.
    stored = exp.get_experiment(conn, experiment["id"])
    assert stored["status"] == "needs_owner"
    assert stored["started_at"] is None


def test_plan_allow_with_mismatched_entity_or_action_is_needs_owner(conn):
    experiment = _propose_price(conn)
    wrong_entity = {**ALLOW, "entity_id": 999}
    plan = exp.plan_experiment_action(conn, experiment["id"], wrong_entity)
    assert plan["decision"] == "needs_owner"
    assert "policy_entity_mismatch" in plan["reasons"]

    wrong_action = {**ALLOW, "action": "publish"}
    plan = exp.plan_experiment_action(conn, experiment["id"], wrong_action)
    assert plan["decision"] == "needs_owner"
    assert any(reason.startswith("policy_action_mismatch:")
               for reason in plan["reasons"])


# --- Aplikace, vyhodnocení, rollback -------------------------------------------

def test_record_applied_requires_policy_version_and_exact_value(conn):
    experiment = _propose_price(conn)
    with pytest.raises(PermissionError, match="verzí politiky"):
        exp.record_applied(conn, experiment["id"], {"price": 6.90},
                           policy_version=None)
    with pytest.raises(ValueError, match="neodpovídá návrhu"):
        exp.record_applied(conn, experiment["id"], {"price": 5.90},
                           policy_version=3, now=START)

    applied = exp.record_applied(conn, experiment["id"], {"price": 6.90},
                                 policy_version=3, now=START)
    assert applied["status"] == "running"
    assert applied["policy_version"] == 3
    assert applied["started_at"] == "2026-12-01 08:00:00"
    assert applied["applied"]["price"] == 6.90

    replay = exp.record_applied(conn, experiment["id"], {"price": 6.90},
                                policy_version=3,
                                now=START + timedelta(days=1))
    assert replay["idempotent_replay"] is True
    assert replay["started_at"] == "2026-12-01 08:00:00"


def test_record_evaluation_keep_completes_experiment(conn):
    experiment = _running_price(conn)
    result = exp.record_evaluation(
        conn, experiment["id"], CURRENT_BETTER,
        now=START + timedelta(days=14))

    assert result["decision"] == "keep"
    assert result["status"] == "completed"
    assert result["evaluated_at"] == "2026-12-15 08:00:00"
    assert result["result"]["decision"] == "keep"
    assert result["result"]["current_metrics"] == CURRENT_BETTER
    assert result["result"]["days_elapsed"] == 14
    # Audit politiky z plánu zůstal zachovaný.
    assert result["result"]["policy_evaluations"]


def test_record_evaluation_early_is_inconclusive_and_keeps_running(conn):
    experiment = _running_price(conn)
    result = exp.record_evaluation(
        conn, experiment["id"], CURRENT_BETTER,
        now=START + timedelta(days=3))

    assert result["decision"] == "inconclusive"
    assert result["status"] == "running"
    assert "minimum_duration_not_reached" \
        in result["evaluation"]["reasons"]


def test_record_evaluation_unknown_data_needs_owner(conn):
    experiment = _running_price(conn)
    result = exp.record_evaluation(
        conn, experiment["id"],
        {"views": 1700, "favorites": 120, "revenue": 189.60},
        now=START + timedelta(days=14))

    assert result["decision"] == "inconclusive"
    assert result["status"] == "needs_owner"
    assert "orders" in result["evaluation"]["unknown"]


def test_rollback_flow_requires_policy_allow(conn):
    experiment = _running_price(conn)
    evaluated = exp.record_evaluation(
        conn, experiment["id"], CURRENT_WORSE,
        now=START + timedelta(days=14))
    assert evaluated["decision"] == "rollback"
    assert evaluated["status"] == "running"

    blocked = exp.plan_rollback(conn, experiment["id"], None)
    assert blocked["decision"] == "needs_owner"
    assert blocked["plan"] is None
    assert exp.get_experiment(conn, experiment["id"])["status"] \
        == "needs_owner"

    plan = exp.plan_rollback(conn, experiment["id"], ALLOW)
    assert plan["decision"] == "allow"
    assert plan["kind"] == "rollback"
    assert plan["changes"] == {"price": 7.90, "currency": "EUR"}
    assert plan["rollback_values"] == {"price": 6.90, "currency": "EUR"}

    with pytest.raises(PermissionError, match="verzí politiky"):
        exp.record_rolled_back(conn, experiment["id"],
                               {"price": 7.90, "currency": "EUR"})
    with pytest.raises(ValueError, match="neodpovídá baseline"):
        exp.record_rolled_back(
            conn, experiment["id"], {"price": 5.90, "currency": "EUR"},
            policy_version=3)

    rolled = exp.record_rolled_back(
        conn, experiment["id"],
        {"price": 7.90, "currency": "EUR", "listing_version": 3},
        policy_version=3, now=START + timedelta(days=15))
    assert rolled["status"] == "rolled_back"
    assert rolled["rollback"]["values"] == {"price": 7.90,
                                            "currency": "EUR"}
    assert rolled["rollback"]["policy_version"] == 3
    replay = exp.record_rolled_back(conn, experiment["id"],
                                    policy_version=3)
    assert replay["idempotent_replay"] is True


# --- Návrh přecenění -------------------------------------------------------------

LIMITS = {"price_min_eur": 4.90, "price_max_eur": 12.90,
          "price_max_change_percent": 20, "min_margin_percent": 30}


def test_repricing_proposal_median_within_limits():
    result = exp.repricing_proposal(
        7.90, [6.50, 6.90, 6.90, 7.50, 9.90], 45, LIMITS)

    assert result["decision"] == "propose"
    assert result["needs_owner"] is False
    assert result["median"] == 6.90
    assert result["proposed_price"] == 6.90
    assert result["sample_size"] == 5
    assert result["change_percent"] == pytest.approx(-12.6582, abs=1e-3)
    assert result["clamped"] == []
    assert any("Elasticita" in unknown
               for unknown in result["unknowns"])


def test_repricing_proposal_clamped_by_max_change_and_band():
    # Medián 5,00 je pod pásmem i pod maximální změnou -20 % z 7,90.
    result = exp.repricing_proposal(
        7.90, [4.90, 5.00, 5.10], 45, LIMITS)
    assert result["decision"] == "propose"
    assert result["proposed_price"] == pytest.approx(6.32)
    assert result["clamped"] == ["raised_to_policy_floor"]

    # Medián nad cenovým pásmem politiky.
    capped = exp.repricing_proposal(
        11.90, [13.90, 14.90, 15.90], 45, LIMITS)
    assert capped["proposed_price"] == 12.90
    assert capped["clamped"] == ["lowered_to_policy_ceiling"]


def test_repricing_proposal_needs_owner_cases():
    small = exp.repricing_proposal(7.90, [6.90, 7.10], 45, LIMITS)
    assert small["decision"] == "needs_owner"
    assert "insufficient_competitor_sample" in small["reasons"]
    assert small["proposed_price"] is None

    no_limits = exp.repricing_proposal(
        7.90, [6.50, 6.90, 7.50], 45, {})
    assert no_limits["decision"] == "needs_owner"
    assert "policy_limits_missing" in no_limits["reasons"]

    zero_band = exp.repricing_proposal(
        7.90, [6.50, 6.90, 7.50], 45,
        {"price_min_eur": 0, "price_max_eur": 0,
         "price_max_change_percent": 0})
    assert zero_band["decision"] == "needs_owner"
    assert "policy_limits_invalid" in zero_band["reasons"]

    low_margin = exp.repricing_proposal(
        7.90, [6.50, 6.90, 7.50], 20, LIMITS)
    assert low_margin["decision"] == "needs_owner"
    assert "margin_below_minimum" in low_margin["reasons"]

    unknown_margin = exp.repricing_proposal(
        7.90, [6.50, 6.90, 7.50], None, LIMITS)
    assert unknown_margin["decision"] == "needs_owner"
    assert "margin_unknown" in unknown_margin["reasons"]


def test_repricing_proposal_no_change_and_invalid_prices():
    result = exp.repricing_proposal(
        7.90, [7.50, 7.90, 8.50], 45, LIMITS)
    assert result["decision"] == "no_change"
    assert result["proposed_price"] == 7.90

    with pytest.raises(ValueError, match="[Cc]ena"):
        exp.repricing_proposal(7.90, [6.90, -1, 7.50], 45, LIMITS)
    with pytest.raises(ValueError, match="competitor_prices"):
        exp.repricing_proposal(7.90, "6.90", 45, LIMITS)

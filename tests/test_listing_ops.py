"""Bod 142: manager/listing_ops — sekce, inventář, média, renew, FX.

Vše offline: fetcher i client jsou mocky, DB je in-memory SQLite.
Žádné živé Etsy, žádná síť (conftest ji navíc blokuje).
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from manager import listing_ops as ops

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
ALLOW = {"decision": "allow", "reasons": ["policy_allows_action"],
         "policy_version": 3}
NEEDS = {"decision": "needs_owner", "reasons": ["x"], "policy_version": 3}
DENY = {"decision": "deny", "reasons": ["kill_switch"],
        "policy_version": 3}

ECB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
 <Cube><Cube time="2026-12-24">
  <Cube currency="USD" rate="1.0850"/>
  <Cube currency="GBP" rate="0.85610"/>
 </Cube></Cube>
</gesmes:Envelope>"""


@pytest.fixture()
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    ops.ensure_schema(connection)
    yield connection
    connection.close()


class FakeFetcher:
    """Zaznamenává volání; odpovědi podle (method, path) nebo default."""

    def __init__(self, responses=None, default=None):
        self.responses = responses or {}
        self.default = default if default is not None else {}
        self.calls = []

    def __call__(self, method, path, params=None, data=None):
        self.calls.append((method, path, params, data))
        return self.responses.get((method, path), self.default)


class FakeClient:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def upload_listing_image(self, listing_id, path, rank=1, sku=None):
        self.calls.append(("upload_image", listing_id, path, rank, sku))
        return self.result

    def upload_listing_file(self, listing_id, path, rank=1, sku=None):
        self.calls.append(("upload_file", listing_id, path, rank, sku))
        return self.result

    def rerank_listing_image(self, listing_id, image_id, rank):
        self.calls.append(("rerank", listing_id, image_id, rank))
        return self.result

    def delete_listing_image(self, listing_id, image_id):
        self.calls.append(("delete_image", listing_id, image_id))
        return self.result

    def delete_listing_file(self, listing_id, file_id):
        self.calls.append(("delete_file", listing_id, file_id))
        return self.result

    def update_listing_inventory(self, listing_id, payload):
        self.calls.append(("inventory", listing_id, payload))
        return self.result

    def update_listing_state(self, listing_id, state):
        self.calls.append(("state", listing_id, state))
        return self.result


# ---------------------------------------------------------------------------
# Schéma v15
# ---------------------------------------------------------------------------

def test_schema_creates_tables_with_constraints(conn):
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"fx_rates", "listing_media_operations"} <= tables
    # UNIQUE(base, quote, fetched_at) a UNIQUE idempotency_key
    conn.execute(
        "INSERT INTO fx_rates (base_currency, quote_currency, rate, "
        "source, fetched_at) VALUES ('EUR','USD',1.08,'ecb','t1')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO fx_rates (base_currency, quote_currency, rate, "
            "source, fetched_at) VALUES ('EUR','USD',1.09,'ecb','t1')")
    conn.execute(
        "INSERT INTO listing_media_operations (etsy_listing_id, "
        "operation, idempotency_key) VALUES (1,'rerank_image','k1')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO listing_media_operations (etsy_listing_id, "
            "operation, idempotency_key) VALUES (1,'rerank_image','k1')")
    # CHECK operation/status/rank
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO listing_media_operations (etsy_listing_id, "
            "operation) VALUES (1,'nuke_everything')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO listing_media_operations (etsy_listing_id, "
            "operation, status) VALUES (1,'rerank_image','done')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO listing_media_operations (etsy_listing_id, "
            "operation, rank) VALUES (1,'rerank_image',99)")
    # ensure_schema je idempotentní
    ops.ensure_schema(conn)


# ---------------------------------------------------------------------------
# Narrow scope
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("action", ["rerank_image", "assign_section",
                                    "renew_listing", "upload_image",
                                    "create_section",
                                    "update_inventory"])
def test_narrow_safe_actions_follow_policy(action):
    assert ops.narrow_scope_decision(action, ALLOW)["decision"] == "allow"
    assert ops.narrow_scope_decision(action, NEEDS)["decision"] == \
        "needs_owner"
    assert ops.narrow_scope_decision(action, None)["decision"] == \
        "needs_owner"
    assert ops.narrow_scope_decision(action, DENY)["decision"] == "deny"
    assert ops.narrow_scope_decision(
        action, DENY, owner_approved=True)["decision"] == "allow"


@pytest.mark.parametrize("action", ["delete_image", "delete_file",
                                    "delete_section"])
def test_destructive_always_needs_owner(action):
    # Ani politika allow destruktivní akci sama nepovolí.
    result = ops.narrow_scope_decision(action, ALLOW)
    assert result["decision"] == "needs_owner"
    assert result["destructive"] is True
    assert result["requires_owner"] is True
    assert ops.narrow_scope_decision(
        action, ALLOW, owner_approved=True)["decision"] == "allow"
    assert ops.narrow_scope_decision(
        action, None, owner_approved=True)["decision"] == "allow"


def test_unknown_action_denied_fail_closed():
    result = ops.narrow_scope_decision("publish_everything", ALLOW)
    assert result["decision"] == "deny"
    assert result["reason"] == "unknown_action_fail_closed"
    assert ops.narrow_scope_decision(
        "publish_everything", ALLOW,
        owner_approved=True)["decision"] == "deny"


# ---------------------------------------------------------------------------
# Sekce
# ---------------------------------------------------------------------------

def test_list_shop_sections_parsing():
    fetcher = FakeFetcher(default={"count": 2, "results": [
        {"shop_section_id": 11, "title": "Botanical", "rank": 1,
         "active_listing_count": 3},
        {"shop_section_id": 12, "title": "Japandi", "rank": 2,
         "active_listing_count": 1},
        "garbage",
    ]})
    result = ops.list_shop_sections(fetcher, 999)
    assert fetcher.calls == [
        ("GET", "/application/shops/999/sections", None, None)]
    assert result["count"] == 2
    assert result["sections"][0] == {
        "shop_section_id": 11, "title": "Botanical", "rank": 1,
        "active_listing_count": 3}


def test_section_plans_endpoints_and_validation():
    create = ops.section_plan("create_section", 9, title="  Botanical ")
    assert (create["method"], create["path"], create["payload"]) == (
        "POST", "/application/shops/9/sections", {"title": "Botanical"})
    update = ops.section_plan("update_section", 9, section_id=11,
                              title="Flora")
    assert (update["method"], update["path"]) == (
        "PUT", "/application/shops/9/sections/11")
    delete = ops.section_plan("delete_section", 9, section_id=11)
    assert (delete["method"], delete["destructive"],
            delete["requires_owner"]) == ("DELETE", True, True)
    assign = ops.section_plan("assign_section", 9, section_id=11,
                              listing_id=42)
    assert (assign["method"], assign["path"], assign["payload"]) == (
        "PATCH", "/application/shops/9/listings/42",
        {"shop_section_id": 11})
    with pytest.raises(ValueError):
        ops.section_plan("create_section", 9, title="  ")
    with pytest.raises(ValueError):
        ops.section_plan("create_section", 9, title="x" * 56)
    with pytest.raises(ValueError):
        ops.section_plan("delete_section", 9)
    with pytest.raises(ValueError):
        ops.section_plan("explode_section", 9)


def test_execute_section_delete_needs_owner_then_owner_calls():
    plan = ops.section_plan("delete_section", 9, section_id=11)
    fetcher = FakeFetcher()
    blocked = ops.execute_section_plan(fetcher, plan, ALLOW)
    assert blocked["executed"] is False
    assert blocked["status"] == "needs_owner"
    assert fetcher.calls == []
    done = ops.execute_section_plan(fetcher, plan, ALLOW,
                                    owner_approved=True)
    assert done["executed"] is True
    assert fetcher.calls[0][0:2] == ("DELETE",
                                      "/application/shops/9/sections/11")


def test_execute_section_assign_with_policy_allow():
    plan = ops.section_plan("assign_section", 9, section_id=11,
                            listing_id=42)
    fetcher = FakeFetcher()
    assert ops.execute_section_plan(
        fetcher, plan, None)["status"] == "needs_owner"
    assert fetcher.calls == []
    done = ops.execute_section_plan(fetcher, plan, ALLOW)
    assert done["status"] == "completed"
    assert fetcher.calls[0][3] == {"shop_section_id": 11}


def test_fetcher_http_error_is_sanitized():
    fetcher = FakeFetcher(default=(403, {"error": "token=abc123 denied"}))
    with pytest.raises(ops.ListingOpsError) as excinfo:
        ops.list_shop_sections(fetcher, 9)
    assert excinfo.value.status == 403
    assert "abc123" not in str(excinfo.value)


# ---------------------------------------------------------------------------
# Inventář
# ---------------------------------------------------------------------------

def test_get_listing_inventory_parsing():
    fetcher = FakeFetcher(default={
        "listing_id": 42, "price_on_property": [200],
        "products": [{
            "product_id": 7, "sku": "SP-1", "is_deleted": False,
            "property_values": [{"property_id": 200, "values": ["A4"]}],
            "offerings": [
                {"offering_id": 70, "quantity": 999, "is_enabled": True,
                 "price": {"amount": 790, "divisor": 100,
                           "currency_code": "EUR"}},
                {"offering_id": 71, "quantity": 5, "is_enabled": False,
                 "price": None},
            ]}]})
    result = ops.get_listing_inventory(fetcher, 42)
    assert fetcher.calls[0][1] == "/application/listings/42/inventory"
    offerings = result["products"][0]["offerings"]
    assert offerings[0]["price"] == 7.9
    assert offerings[0]["currency_code"] == "EUR"
    assert offerings[1]["price"] is None  # neznámá, ne nula


def test_inventory_plan_validation():
    plan = ops.update_listing_inventory_plan(42, [{
        "sku": "SP-1",
        "property_values": [{"property_id": 200, "values": ["A4"]}],
        "offerings": [{"price": {"amount": 790, "divisor": 100},
                       "quantity": 999, "is_enabled": True}],
    }], price_on_property=[200])
    assert (plan["method"], plan["path"]) == (
        "PUT", "/application/listings/42/inventory")
    assert plan["payload"]["products"][0]["offerings"][0]["price"] == 7.9
    assert plan["payload"]["price_on_property"] == [200]
    assert any("price_change" in w for w in plan["warnings"])

    bad_products = [
        [],
        [{"offerings": []}],
        [{"offerings": [{"price": 0.1, "quantity": 1}]}],
        [{"offerings": [{"price": 7.9, "quantity": -1}]}],
        [{"offerings": [{"price": 7.9, "quantity": 1000}]}],
        [{"offerings": [{"price": 7.9, "quantity": 1,
                         "is_enabled": "yes"}]}],
        [{"sku": "x" * 33,
          "offerings": [{"price": 7.9, "quantity": 1}]}],
        [{"property_values": [{"property_id": 200, "values": []}],
          "offerings": [{"price": 7.9, "quantity": 1}]}],
    ]
    for products in bad_products:
        with pytest.raises(ValueError):
            ops.update_listing_inventory_plan(42, products)


def test_execute_inventory_policy_and_missing_method():
    plan = ops.update_listing_inventory_plan(
        42, [{"offerings": [{"price": 7.9, "quantity": 999}]}])
    client = FakeClient()
    blocked = ops.execute_inventory_plan(plan, client, None)
    assert blocked["status"] == "needs_owner"
    assert client.calls == []
    done = ops.execute_inventory_plan(plan, client, ALLOW)
    assert done["status"] == "completed"
    assert client.calls[0][0:2] == ("inventory", 42)

    class BareClient:
        pass

    missing = ops.execute_inventory_plan(plan, BareClient(), ALLOW)
    assert missing["status"] == "needs_owner"
    assert missing["reason"] == "client_method_missing"
    # Callable callback funguje taky.
    seen = []
    callback = ops.execute_inventory_plan(
        plan, lambda p: seen.append(p) or True, ALLOW)
    assert callback["status"] == "completed"
    assert seen == [plan]


# ---------------------------------------------------------------------------
# Média: plány a provedení
# ---------------------------------------------------------------------------

def test_media_plan_validation(tmp_path):
    image = tmp_path / "poster.jpg"
    image.write_bytes(b"jpg")
    plan = ops.media_plan("upload_image", 42, file_path=str(image),
                          rank=2, sku="SP-1", shop_id=9)
    assert plan["path"] == "/application/shops/9/listings/42/images"
    assert plan["file_exists"] is True
    with pytest.raises(ValueError):
        ops.media_plan("upload_image", 42, file_path="x.bmp")
    with pytest.raises(ValueError):
        ops.media_plan("upload_image", 42, file_path="x.jpg", rank=21)
    with pytest.raises(ValueError):
        ops.media_plan("upload_image", 42)
    with pytest.raises(ValueError):
        ops.media_plan("upload_file", 42, file_path="a.zip", rank=6)
    with pytest.raises(ValueError):
        ops.media_plan("delete_image", 42)
    with pytest.raises(ValueError):
        ops.media_plan("delete_file", 42, target_id=5, rank=1)
    with pytest.raises(ValueError):
        ops.media_plan("rerank_image", 42, target_id=5, rank=0)
    with pytest.raises(ValueError):
        ops.media_plan("move_image", 42)
    rerank = ops.media_plan("rerank_image", 42, target_id=5, rank=1)
    assert rerank["payload"] == {"listing_image_id": 5, "rank": 1}
    delete = ops.media_plan("delete_file", 42, target_id=5, shop_id=9)
    assert delete["path"] == "/application/shops/9/listings/42/files/5"
    assert delete["destructive"] is True


def test_media_without_policy_needs_owner_and_evidence(conn):
    plan = ops.media_plan("rerank_image", 42, target_id=5, rank=1)
    client = FakeClient()
    record = ops.execute_media_operation(conn, plan, client, None,
                                         now=NOW)
    assert record["status"] == "needs_owner"
    assert record["executed"] is False
    assert client.calls == []
    row = conn.execute(
        "SELECT status, operation FROM listing_media_operations"
    ).fetchone()
    assert tuple(row) == ("needs_owner", "rerank_image")


def test_media_rerank_with_policy_allow(conn):
    plan = ops.media_plan("rerank_image", 42, target_id=5, rank=1)
    client = FakeClient()
    record = ops.execute_media_operation(
        conn, plan, client, ALLOW, idempotency_key="rerank-1", now=NOW)
    assert record["status"] == "completed"
    assert record["policy_version"] == 3
    assert client.calls == [("rerank", 42, 5, 1)]


def test_media_delete_policy_allow_is_not_enough(conn):
    plan = ops.media_plan("delete_image", 42, target_id=5)
    client = FakeClient()
    blocked = ops.execute_media_operation(conn, plan, client, ALLOW,
                                          now=NOW)
    assert blocked["status"] == "needs_owner"
    assert client.calls == []
    done = ops.execute_media_operation(
        conn, plan, client, ALLOW, owner_approved=True, now=NOW)
    assert done["status"] == "completed"
    assert client.calls == [("delete_image", 42, 5)]


def test_media_upload_uses_existing_client_signature(conn, tmp_path):
    image = tmp_path / "poster.png"
    image.write_bytes(b"png")
    plan = ops.media_plan("upload_image", 42, file_path=str(image),
                          rank=1, sku="SP-1")
    client = FakeClient()
    record = ops.execute_media_operation(conn, plan, client, ALLOW,
                                         now=NOW)
    assert record["status"] == "completed"
    assert client.calls == [("upload_image", 42, str(image), 1, "SP-1")]


def test_media_idempotence_replay_and_conflict(conn):
    plan = ops.media_plan("rerank_image", 42, target_id=5, rank=1)
    client = FakeClient()
    first = ops.execute_media_operation(
        conn, plan, client, ALLOW, idempotency_key="k-1", now=NOW)
    replay = ops.execute_media_operation(
        conn, plan, client, ALLOW, idempotency_key="k-1", now=NOW)
    assert replay["id"] == first["id"]
    assert replay["idempotent_replay"] is True
    assert len(client.calls) == 1  # druhé provedení nevolá clienta
    other = ops.media_plan("rerank_image", 42, target_id=6, rank=1)
    with pytest.raises(ValueError):
        ops.execute_media_operation(
            conn, other, client, ALLOW, idempotency_key="k-1", now=NOW)


def test_media_planned_then_executed_same_row(conn):
    plan = ops.media_plan("rerank_image", 42, target_id=5, rank=2)
    planned = ops.record_media_plan(conn, plan, idempotency_key="k-2",
                                    now=NOW)
    assert planned["status"] == "planned"
    client = FakeClient()
    done = ops.execute_media_operation(
        conn, plan, client, ALLOW, idempotency_key="k-2", now=NOW)
    assert done["id"] == planned["id"]
    assert done["status"] == "completed"
    count = conn.execute(
        "SELECT COUNT(*) FROM listing_media_operations").fetchone()[0]
    assert count == 1


def test_media_client_failure_and_missing_method(conn):
    plan = ops.media_plan("delete_file", 42, target_id=5)
    failing = FakeClient(result=False)
    record = ops.execute_media_operation(
        conn, plan, failing, ALLOW, owner_approved=True, now=NOW)
    assert record["status"] == "failed"

    class BareClient:
        pass

    missing = ops.execute_media_operation(
        conn, plan, BareClient(), ALLOW, owner_approved=True, now=NOW)
    assert missing["status"] == "needs_owner"
    assert missing["detail"]["reason"] == "client_method_missing"

    def boom(_plan):
        raise RuntimeError("token=secret123 boom")

    crashed = ops.execute_media_operation(
        conn, plan, boom, ALLOW, owner_approved=True, now=NOW)
    assert crashed["status"] == "failed"
    assert "secret123" not in json.dumps(crashed["detail"])


def test_media_deny_recorded_as_failed(conn):
    plan = ops.media_plan("upload_file", 42, file_path="a.zip", rank=1)
    client = FakeClient()
    record = ops.execute_media_operation(conn, plan, client, DENY,
                                         now=NOW)
    assert record["status"] == "failed"
    assert client.calls == []


# ---------------------------------------------------------------------------
# Renew
# ---------------------------------------------------------------------------

def _listing(state="active", days=3, auto=False):
    return {
        "etsy_listing_id": 42, "state": state,
        "ending_timestamp": int((NOW + timedelta(days=days)).timestamp()),
        "should_auto_renew": auto,
    }


def test_renew_plan_active_window_and_policy():
    far = ops.renew_plan(_listing(days=60), now=NOW,
                         policy={"allow_auto_renew": True})
    assert (far["action"], far["reason"]) == ("none", "not_due")

    auto = ops.renew_plan(_listing(days=3, auto=True), now=NOW)
    assert auto["action"] == "none"
    assert auto["reason"] == "auto_renew_enabled_on_etsy"

    allowed = ops.renew_plan(_listing(days=3), now=NOW,
                             policy={"allow_auto_renew": True})
    assert allowed["action"] == "renew"
    allowed2 = ops.renew_plan(
        _listing(days=3), now=NOW, policy={"policy_evaluation": ALLOW})
    assert allowed2["action"] == "renew"

    no_policy = ops.renew_plan(_listing(days=3), now=NOW)
    assert no_policy["action"] == "needs_owner"
    assert no_policy["requires_owner"] is True

    denied = ops.renew_plan(_listing(days=3), now=NOW,
                            policy={"policy_evaluation": DENY})
    assert denied["action"] == "none"


def test_renew_plan_expired_inactive_unknown_careful():
    expired = ops.renew_plan(_listing(state="expired", days=-2),
                             now=NOW, policy={"allow_auto_renew": True})
    assert expired["action"] == "needs_owner"
    assert expired["reason"] == "expired_reactivation_needs_owner"

    active_past = ops.renew_plan(_listing(days=-1), now=NOW,
                                 policy={"allow_auto_renew": True})
    assert active_past["action"] == "needs_owner"

    for state in ("draft", "inactive", "sold_out"):
        plan = ops.renew_plan(_listing(state=state), now=NOW,
                              policy={"allow_auto_renew": True})
        assert plan["action"] == "none", state

    unknown_expiry = ops.renew_plan(
        {"etsy_listing_id": 42, "state": "active"}, now=NOW)
    assert unknown_expiry["action"] == "needs_owner"
    assert unknown_expiry["blockers"]


def test_execute_renew_plan_policy_and_owner():
    plan = ops.renew_plan(_listing(days=3), now=NOW,
                          policy={"allow_auto_renew": True})
    client = FakeClient()
    blocked = ops.execute_renew_plan(plan, client, None)
    assert blocked["status"] == "needs_owner"
    assert client.calls == []
    done = ops.execute_renew_plan(plan, client, ALLOW)
    assert done["status"] == "completed"
    assert done["method"] == "update_listing_state"
    assert client.calls == [("state", "42", "active")]

    expired = ops.renew_plan(_listing(state="expired", days=-2),
                             now=NOW)
    client2 = FakeClient()
    assert ops.execute_renew_plan(
        expired, client2, ALLOW)["status"] == "needs_owner"
    assert client2.calls == []
    reactivated = ops.execute_renew_plan(
        expired, client2, ALLOW, owner_approved=True)
    assert reactivated["status"] == "completed"

    none_plan = ops.renew_plan(_listing(days=60), now=NOW)
    skipped = ops.execute_renew_plan(none_plan, FakeClient(), ALLOW)
    assert skipped["status"] == "skipped"


# ---------------------------------------------------------------------------
# FX
# ---------------------------------------------------------------------------

def test_fx_parse_ecb_and_frankfurter():
    ecb = ops.parse_ecb_xml(ECB_XML)
    assert ecb == {"rate": 1.085, "rate_date": "2026-12-24",
                   "source": "ecb_eurofxref_daily"}
    frank = ops.parse_frankfurter_json(
        {"base": "EUR", "date": "2026-12-24",
         "rates": {"USD": 1.09}})
    assert frank["rate"] == 1.09
    with pytest.raises(ValueError):
        ops.parse_ecb_xml("<Cube/>")
    with pytest.raises(ValueError):
        ops.parse_frankfurter_json({"rates": {}})


def test_fetch_fx_mock_xml_and_json():
    seen = []

    def xml_fetcher(url):
        seen.append(url)
        return ECB_XML

    record = ops.fetch_usd_eur_rate(fetcher=xml_fetcher, now=NOW)
    assert record["status"] == "ok"
    assert record["rate"] == 1.085
    assert record["base_currency"] == "EUR"
    assert record["quote_currency"] == "USD"
    assert record["eur_per_usd"] == pytest.approx(1 / 1.085)
    assert record["source"] == "ecb_eurofxref_daily"
    assert record["rate_date"] == "2026-12-24"
    assert record["fetched_at"] == "2026-12-25T12:00:00+00:00"
    assert record["expires_at"] == "2026-12-26T12:00:00+00:00"
    assert record["stale"] is False
    assert seen == [ops.ECB_DAILY_URL]

    def json_fetcher(url):
        if "ecb" in url:
            raise OSError("ecb down")
        return json.dumps({"base": "EUR", "date": "2026-12-24",
                           "rates": {"USD": 1.09}})

    fallback = ops.fetch_usd_eur_rate(fetcher=json_fetcher, now=NOW)
    assert fallback["status"] == "ok"
    assert fallback["source"] == "frankfurter"
    assert fallback["rate"] == 1.09


def test_fetch_fx_offline_unknown_never_invented():
    def offline(url):
        raise OSError("network unreachable token=abc")

    record = ops.fetch_usd_eur_rate(fetcher=offline, now=NOW)
    assert record["status"] == "unknown"
    assert record["rate"] is None
    assert record["eur_per_usd"] is None
    assert "abc" not in record["error"]


def test_fx_cache_store_fresh_and_stale(conn):
    assert ops.get_cached_fx(conn, now=NOW)["status"] == "unknown"
    fresh = ops.fetch_usd_eur_rate(fetcher=lambda url: ECB_XML, now=NOW)
    stored = ops.store_fx(conn, fresh)
    assert stored["status"] == "ok"
    assert stored["rate"] == 1.085
    assert stored["source"] == "ecb_eurofxref_daily"
    # Opakované uložení téhož fetched_at nevytvoří duplicitu.
    ops.store_fx(conn, fresh)
    assert conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0] == 1
    raw = conn.execute(
        "SELECT raw_json_sanitized FROM fx_rates").fetchone()[0]
    assert json.loads(raw)["rate_date"] == "2026-12-24"

    later = NOW + timedelta(hours=25)
    stale = ops.get_cached_fx(conn, now=later)
    assert stale["status"] == "stale"
    assert stale["stale"] is True
    assert stale["rate"] == 1.085  # evidovaný, ale označený stale
    assert stale["age_hours"] == 25.0

    with pytest.raises(ValueError):
        ops.store_fx(conn, {"rate": None, "fetched_at": "x"})


def test_get_usd_eur_rate_cache_hit_and_offline_stale(conn):
    calls = []

    def fetcher(url):
        calls.append(url)
        return ECB_XML

    first = ops.get_usd_eur_rate(conn=conn, fetcher=fetcher, now=NOW)
    assert first["status"] == "ok"
    assert first["from_cache"] is False
    second = ops.get_usd_eur_rate(
        conn=conn, fetcher=fetcher, now=NOW + timedelta(hours=2))
    assert second["from_cache"] is True
    assert len(calls) == 1  # čerstvá cache = žádná síť

    def offline(url):
        raise OSError("offline")

    stale = ops.get_usd_eur_rate(
        conn=conn, fetcher=offline, now=NOW + timedelta(hours=30))
    assert stale["status"] == "stale"
    assert stale["stale"] is True
    assert stale["rate"] == 1.085

    unknown = ops.get_usd_eur_rate(
        conn=conn, fetcher=offline, now=NOW + timedelta(hours=30),
        allow_stale=False)
    assert unknown["status"] == "unknown"
    assert unknown["rate"] is None
    assert unknown["stale_cached"]["stale"] is True


def test_get_usd_eur_rate_no_cache_offline_unknown(conn):
    def offline(url):
        raise OSError("offline")

    record = ops.get_usd_eur_rate(conn=conn, fetcher=offline, now=NOW)
    assert record["status"] == "unknown"
    assert record["rate"] is None

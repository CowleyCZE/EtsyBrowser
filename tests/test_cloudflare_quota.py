"""Offline testy kvóty, nastavení a diagnostiky Cloudflare (bod 128)."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from automation.cloudflare_ai import CloudflareAIError, CloudflareImageResult
from automation.model_registry import require_allowed_model
from manager import cloudflare_quota, db, generation_evidence

NOW = datetime(2026, 12, 22, 22, 0, tzinfo=UTC)
ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "account123",
    "CLOUDFLARE_API_TOKEN": "token-test-value",
}
PROMPT = "quiet botanical poster, no text, no letters, no logo, no watermark"


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def _batch(conn, tmp_path, requested=2):
    folder = tmp_path / "Singles" / "SP-TEST_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    sku = "SP-" + hashlib.sha256(
        str(folder).encode()).hexdigest()[:8].upper()
    cursor = conn.execute(
        "INSERT INTO products (sku, name, product_type, "
        "production_status, product_folder_path, evidence_profile) "
        "VALUES (?, 'Test', 'single', 'idea', ?, "
        "'direct_generation')", (sku, str(folder)))
    product_id = int(cursor.lastrowid)
    conn.commit()
    batch = generation_evidence.create_generation_batch(
        conn, product_id, original_prompt=PROMPT,
        requested_count=requested)
    return product_id, batch, folder


def _result(prompt, seed, width=1280, height=1920):
    image = Image.new("RGB", (width, height), (seed % 255, 80, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()
    spec = require_allowed_model()
    metadata = {
        "provider": "Cloudflare Workers AI",
        "provider_id": spec.provider,
        "model": spec.model_id,
        "model_license": spec.license_name,
        "model_license_url": spec.license_url,
        "model_card_url": spec.model_card_url,
        "provider_terms_url": spec.provider_terms_url,
        "provider_data_usage_url": spec.provider_data_usage_url,
        "registry_version": 1,
        "registry_verified_on": spec.verified_on,
        "prompt": prompt,
        "seed": seed,
        "guidance": None,
        "steps": spec.fixed_steps,
        "requested_width": width,
        "requested_height": height,
        "actual_width": width,
        "actual_height": height,
        "image_format": "PNG",
        "image_bytes": len(data),
        "image_sha256": hashlib.sha256(data).hexdigest(),
        "estimated_neurons": cloudflare_quota.estimate_generation(
            1, width, height)["estimated_neurons"],
        "attempts": 1,
        "response_format": "application/json;base64",
        "generated_at": "2026-12-22T22:00:00+00:00",
    }
    return CloudflareImageResult(
        image=image, image_bytes=data, metadata=metadata)


class FakeClient:
    def __init__(self, failures=None):
        self.calls = []
        self.failures = failures or {}

    def generate_image(self, prompt, *, width, height, seed, guidance):
        self.calls.append((prompt, width, height, seed, guidance))
        failure = self.failures.get(seed)
        if failure:
            raise failure
        return _result(prompt, seed, width, height)


def test_config_odhad_a_diagnostika_bez_tajemstvi(conn):
    estimate = cloudflare_quota.estimate_generation(8, 1280, 1920)
    assert estimate["estimated_neurons"] == 1953.76
    assert estimate["estimated_neurons_per_image"] == 244.22
    with pytest.raises(ValueError, match="není povolený"):
        cloudflare_quota.estimate_generation(
            1, model_id="@cf/black-forest-labs/flux-2-klein-9b")
    with pytest.raises(ValueError, match="Workers Free"):
        cloudflare_quota.cloudflare_config(
            {"cloudflare": {"daily_internal_cap_neurons": 10001}})

    diag = cloudflare_quota.diagnostics(
        ENV, env_sources={"CLOUDFLARE_ACCOUNT_ID": "env_file",
                          "CLOUDFLARE_API_TOKEN": "env_file"},
        conn=conn, env_file_mode=0o600, now=NOW)
    assert diag["ready"] is True
    assert diag["network_called"] is False
    assert diag["generation_started"] is False
    assert diag["quota"]["remaining_neurons"] == 8000
    rendered = json.dumps(diag)
    assert ENV["CLOUDFLARE_ACCOUNT_ID"] not in rendered
    assert ENV["CLOUDFLARE_API_TOKEN"] not in rendered

    missing = cloudflare_quota.diagnostics({}, conn=conn, now=NOW)
    assert missing["ready"] is False
    assert any("ACCOUNT_ID" in item for item in missing["blockers"])
    assert any("API_TOKEN" in item for item in missing["blockers"])


def test_rezervace_strop_idempotence_a_expirace(conn):
    config = {"cloudflare": {"daily_internal_cap_neurons": 500}}
    first = cloudflare_quota.reserve_quota(
        conn, count=2, config=config, now=NOW,
        idempotency_key="reserve-1")
    assert first["charged_neurons"] == 488.44
    replay = cloudflare_quota.reserve_quota(
        conn, count=2, config=config, now=NOW,
        idempotency_key="reserve-1")
    assert replay["id"] == first["id"]
    assert replay["idempotent_replay"] is True
    with pytest.raises(cloudflare_quota.QuotaExceededError) as exc:
        cloudflare_quota.reserve_quota(
            conn, count=1, config=config, now=NOW,
            idempotency_key="reserve-2")
    assert exc.value.details["remaining_neurons"] == 11.56
    assert conn.execute(
        "SELECT COUNT(*) FROM generation_quota_ledger").fetchone()[0] == 1

    later = NOW + timedelta(minutes=61)
    status = cloudflare_quota.quota_status(
        conn, config=config, now=later)
    assert status["used_neurons"] == 0
    assert status["today_entries"][0]["status"] == "expired"
    second = cloudflare_quota.reserve_quota(
        conn, count=1, config=config, now=later,
        idempotency_key="reserve-3")
    assert second["status"] == "reserved"


def test_status_pocita_neledgerovane_behy_bez_dvojiho_zapoctu(conn, tmp_path):
    product_id, batch, _folder = _batch(conn, tmp_path, requested=1)
    conn.execute(
        "INSERT INTO generation_runs (product_id, provider, provider_id, "
        "model_id, registry_version, license_name, license_url, "
        "model_card_url, provider_terms_url, provider_data_usage_url, "
        "terms_verified_on, original_prompt, submitted_prompt, seed, "
        "steps, width, height, estimated_neurons, status, generated_at, "
        "batch_id, batch_position) VALUES (?, 'Cloudflare Workers AI', "
        "'cloudflare_workers_ai', '@cf/black-forest-labs/flux-2-klein-4b', "
        "1, 'Apache License 2.0', 'https://example.test/license', "
        "'https://example.test/card', 'https://example.test/terms', "
        "'https://example.test/data', '2026-12-22', ?, ?, 1, 4, 1280, "
        "1920, 244.22, 'succeeded', '2026-12-22T21:00:00Z', ?, 1)",
        (product_id, PROMPT, PROMPT, batch["id"]))
    conn.commit()
    status = cloudflare_quota.quota_status(conn, now=NOW)
    assert status["unledgered_run_neurons"] == 244.22
    assert status["used_neurons"] == 244.22
    assert status["remaining_neurons"] == 7755.78


def test_hlidane_generovani_zapise_kandidaty_a_ledger(conn, tmp_path):
    _product_id, batch, folder = _batch(conn, tmp_path, requested=2)
    fake = FakeClient()
    result = cloudflare_quota.generate_batch_candidates(
        conn, batch_id=batch["id"], seeds=[101, 202], env_values=ENV,
        allowed_roots=[tmp_path], idempotency_key="generate-1",
        client_factory=lambda: fake, now=NOW)
    assert result["recorded_count"] == 2
    assert result["errors"] == []
    assert result["charged_neurons"] == 488.44
    assert result["ledger"]["status"] == "committed"
    assert len(fake.calls) == 2
    files = sorted((folder / "00_Candidates").rglob("*.png"))
    assert len(files) == 2
    rows = conn.execute(
        "SELECT quota_ledger_id FROM generation_runs ORDER BY id").fetchall()
    assert [row[0] for row in rows] == [result["ledger"]["id"]] * 2
    status = cloudflare_quota.quota_status(conn, now=NOW)
    assert status["used_neurons"] == 488.44
    assert status["unledgered_run_neurons"] == 0

    replay = cloudflare_quota.generate_batch_candidates(
        conn, batch_id=batch["id"], count=2, seeds=[101, 202],
        env_values=ENV, allowed_roots=[tmp_path],
        idempotency_key="generate-1",
        client_factory=lambda: (_ for _ in ()).throw(
            AssertionError("replay nesmí volat klienta")), now=NOW)
    assert replay["idempotent_replay"] is True
    assert len(fake.calls) == 2


def test_nad_strop_se_klient_ani_nevytvori(conn, tmp_path):
    _product_id, batch, _folder = _batch(conn, tmp_path, requested=2)
    called = []
    with pytest.raises(cloudflare_quota.QuotaExceededError):
        cloudflare_quota.generate_batch_candidates(
            conn, batch_id=batch["id"], seeds=[1, 2], env_values=ENV,
            config={"cloudflare": {"daily_internal_cap_neurons": 400}},
            allowed_roots=[tmp_path], idempotency_key="over-cap",
            client_factory=lambda: called.append(True), now=NOW)
    assert called == []
    assert conn.execute(
        "SELECT COUNT(*) FROM generation_quota_ledger").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM generation_candidates").fetchone()[0] == 0


def test_chyby_ucetuji_jen_nejednoznacnou_spotrebu(conn, tmp_path):
    _product_id, batch, _folder = _batch(conn, tmp_path, requested=2)
    auth = FakeClient({202: CloudflareAIError(
        "Cloudflare vrátil HTTP 401", status=401)})
    result = cloudflare_quota.generate_batch_candidates(
        conn, batch_id=batch["id"], seeds=[101, 202], env_values=ENV,
        allowed_roots=[tmp_path], idempotency_key="partial-auth",
        client_factory=lambda: auth, now=NOW)
    assert result["recorded_count"] == 1
    assert result["ledger"]["status"] == "partial"
    assert result["charged_neurons"] == 244.22
    assert result["errors"][0]["quota_charged_neurons"] == 0

    _product_id2, batch2, _folder2 = _batch(
        conn, tmp_path / "druhy", requested=1)
    ambiguous = FakeClient({303: CloudflareAIError(
        "Spojení selhalo po odeslání", retryable=False)})
    result2 = cloudflare_quota.generate_batch_candidates(
        conn, batch_id=batch2["id"], seeds=[303], env_values=ENV,
        allowed_roots=[tmp_path], idempotency_key="ambiguous",
        client_factory=lambda: ambiguous, now=NOW)
    assert result2["recorded_count"] == 0
    assert result2["ledger"]["status"] == "failed_unknown"
    assert result2["charged_neurons"] == 244.22
    assert result2["errors"][0]["quota_uncertain"] is True


def test_nastaveni_gui_a_mcp_tajemstvi_neodhaluji(tmp_path, monkeypatch):
    from gui import core
    from mcp_server import service_layer  # noqa: F401 - pořadí importů
    from mcp_server import tools_etsy

    env_path = tmp_path / ".env"
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(core, "ENV_PATH", env_path)
    monkeypatch.setattr(core, "CONFIG_PATH", config_path)
    monkeypatch.setitem(core.ENV_FILES, "env", env_path)
    errors = core.apply_settings(tools_etsy._SettingsForm({
        "env__CLOUDFLARE_ACCOUNT_ID": ENV["CLOUDFLARE_ACCOUNT_ID"],
        "env__CLOUDFLARE_API_TOKEN": ENV["CLOUDFLARE_API_TOKEN"],
        "cloudflare_daily_internal_cap_neurons": "7000",
        "cloudflare_timeout_seconds": "120",
        "cloudflare_max_attempts": "2",
    }))
    assert errors == []
    assert "CLOUDFLARE_API_TOKEN=token-test-value" in env_path.read_text()
    view = core.settings_view()
    fields = {field["name"]: field for field in view["fields"]}
    assert fields["env__CLOUDFLARE_ACCOUNT_ID"]["value"] == ""
    assert fields["env__CLOUDFLARE_API_TOKEN"]["masked"] == "nastaveno"
    assert view["cloudflare"]["daily_internal_cap_neurons"] == 7000

    settings_result = tools_etsy.settings_get()
    assert settings_result.ok, settings_result.error
    settings = settings_result.data
    rendered = json.dumps(settings)
    assert ENV["CLOUDFLARE_ACCOUNT_ID"] not in rendered
    assert ENV["CLOUDFLARE_API_TOKEN"] not in rendered
    assert settings["cloudflare"]["max_attempts"] == 2
    assert "cloudflare_daily_internal_cap_neurons" in settings[
        "allowed_update_fields"]
    secret_result = tools_etsy.settings_update(
        {"env__CLOUDFLARE_API_TOKEN": "jiny-token"})
    assert secret_result.ok is False
    assert "tajné" in secret_result.error
    updated_result = tools_etsy.settings_update(
        {"cloudflare_daily_internal_cap_neurons": 8000})
    assert updated_result.ok, updated_result.error
    assert updated_result.data["updated"] == [
        "cloudflare_daily_internal_cap_neurons"]


def test_mcp_diagnostika_odhad_a_dry_run_generovani(
        conn, tmp_path, monkeypatch):
    from gui import core
    from mcp_server import service_layer, tools_manager

    _product_id, batch, _folder = _batch(conn, tmp_path, requested=2)
    db_path = tmp_path / "manager.db"
    env_path = tmp_path / ".env"
    env_path.write_text(
        "CLOUDFLARE_ACCOUNT_ID=account123\n"
        "CLOUDFLARE_API_TOKEN=token-test-value\n", encoding="utf-8")
    monkeypatch.setattr(core, "ENV_PATH", env_path)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))

    diag_result = tools_manager.manager_generation_cloudflare_diagnostics()
    assert diag_result.ok, diag_result.error
    diag = diag_result.data
    assert diag["ready"] is True
    assert "token-test-value" not in json.dumps(diag)
    estimate_result = tools_manager.manager_generation_quota_estimate(8)
    assert estimate_result.ok, estimate_result.error
    estimate = estimate_result.data
    assert estimate["estimated_neurons"] == 1953.76
    assert estimate["fits_internal_cap"] is True
    plan_result = tools_manager.manager_generation_cloudflare_generate(
        batch["id"], seeds=[1, 2], owner_confirmed=False,
        dry_run=True, idempotency_key="mcp-dry")
    assert plan_result.ok, plan_result.error
    plan = plan_result.data
    assert plan["ready"] is False
    assert any("potvrzení majitele" in item for item in plan["blockers"])
    assert service_layer.TOOLS[
        "manager_generation_cloudflare_generate"] is (
            tools_manager.manager_generation_cloudflare_generate)

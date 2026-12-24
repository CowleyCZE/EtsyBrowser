"""Bod 126: dávky kandidátů, kontaktní list, výběr a retence."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from automation.model_registry import (
    REGISTRY_VERSION,
    estimate_neurons,
    require_allowed_model,
)
from manager import db, generation_evidence

PASS_CHECKS = {
    "brand_check": "pass",
    "character_check": "pass",
    "text_check": "pass",
    "similarity_check": "pass",
}
PROMPT = "quiet botanical poster, no text, no logo"


def png_bytes(color="teal", size=(64, 96)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def metadata_for(image: bytes, *, seed=42, prompt=PROMPT) -> dict:
    spec = require_allowed_model()
    return {
        "provider": "Cloudflare Workers AI",
        "provider_id": spec.provider,
        "model": spec.model_id,
        "license": spec.license_name,
        "license_url": spec.license_url,
        "model_card_url": spec.model_card_url,
        "provider_terms_url": spec.provider_terms_url,
        "provider_data_usage_url": spec.provider_data_usage_url,
        "registry_version": REGISTRY_VERSION,
        "registry_verified_on": spec.verified_on,
        "prompt": prompt,
        "seed": seed,
        "guidance": None,
        "steps": spec.fixed_steps,
        "width": 1280,
        "height": 1920,
        "actual_width": 64,
        "actual_height": 96,
        "image_format": "PNG",
        "image_size_bytes": len(image),
        "image_sha256": hashlib.sha256(image).hexdigest(),
        "estimated_neurons": estimate_neurons(spec, 1280, 1920),
        "generated_at": "2026-12-22T21:00:00Z",
    }


@pytest.fixture()
def env(tmp_path):
    folder = tmp_path / "Singles" / "SP-261222-02-S_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, name, product_folder_path) "
        "VALUES ('SP-261222-02-S', 'Test', ?)", (str(folder),)).lastrowid
    conn.commit()
    yield {"tmp": tmp_path, "folder": folder, "conn": conn,
           "product_id": product_id, "db_path": db_path}
    conn.close()


def make_batch(env, *, requested_count=3, retention_days=14):
    return generation_evidence.create_generation_batch(
        env["conn"], env["product_id"], original_prompt="botanical poster",
        submitted_prompt=PROMPT, negative_prompt="text, logo",
        title="Botanický motiv", theme="klidný botanický poster",
        requested_count=requested_count, retention_days=retention_days,
        idempotency_key="batch-test")


def candidate_item(env, index, color, *, checks=None):
    image = png_bytes(color)
    path = env["folder"] / f"candidate-{index}.png"
    path.write_bytes(image)
    return {
        "metadata": metadata_for(image, seed=40 + index),
        "candidate_path": str(path),
        "checks": PASS_CHECKS if checks is None else checks,
        "idempotency_key": f"candidate-{index}",
        "_path": path,
        "_image": image,
    }


def public_item(item):
    return {key: value for key, value in item.items()
            if not key.startswith("_")}


def record_three(env, batch):
    items = [candidate_item(env, 1, "teal"),
             candidate_item(env, 2, "orange"),
             candidate_item(env, 3, "purple")]
    result = generation_evidence.record_generation_batch_candidates(
        env["conn"], batch["id"], [public_item(item) for item in items])
    assert result["error_count"] == 0, result["errors"]
    return items, result


def test_schema_v12_davka_kontaktni_list_a_lidsky_vyber(env):
    assert db.current_version(env["conn"]) == 14
    batch = make_batch(env)
    again = make_batch(env)
    assert again["id"] == batch["id"]
    assert batch["status"] == "collecting"
    assert batch["counts"]["total"] == 0

    items, recorded = record_three(env, batch)
    assert recorded["batch"]["status"] == "awaiting_selection"
    assert recorded["batch"]["counts"] == {
        "deleted": 0, "pending": 3, "rejected": 0,
        "selected": 0, "total": 3}
    assert [item["batch_position"] for item in recorded["recorded"]] == [
        1, 2, 3]

    listed = generation_evidence.list_generation_candidates(
        env["conn"], batch_id=batch["id"])
    assert listed["total"] == 3
    assert listed["candidates"][0]["checks"] == PASS_CHECKS
    assert listed["candidates"][0]["file"]["exists"] is True

    detail = generation_evidence.get_generation_batch_detail(
        env["conn"], batch["id"])
    assert detail["retention"]["ready_count"] == 0
    thumbnail = generation_evidence.candidate_thumbnail_bytes(
        env["conn"], recorded["recorded"][0]["candidate_id"])
    assert thumbnail and thumbnail[:2] == b"\xff\xd8"

    sheet = generation_evidence.create_contact_sheet(
        env["conn"], batch_id=batch["id"], columns=3, thumb_width=160)
    sheet_path = env["folder"] / "03_Metadata" / "contact-sheets" \
        / f"generation-batch-{batch['id']}.jpg"
    assert sheet["path"] == str(sheet_path)
    assert sheet_path.is_file()
    assert sheet["candidate_ids"] == [
        item["candidate_id"] for item in recorded["recorded"]]
    assert sheet["missing_candidate_ids"] == []

    selected_id = recorded["recorded"][0]["candidate_id"]
    rejected_id = recorded["recorded"][1]["candidate_id"]
    selected = generation_evidence.select_candidate(
        env["conn"], selected_id, note="Majitel vybral první kandidát.",
        edits_note="přidat okraj a lokální text")
    rejected = generation_evidence.reject_candidate(
        env["conn"], rejected_id, reason="Příliš výrazné barvy.",
        edits_note="příště tlumenější paleta")
    assert selected["batch"]["status"] == "selected"
    assert rejected["batch"]["selected_candidate_ids"] == [selected_id]

    provenance = json.loads(
        (env["folder"] / "03_Metadata" / "provenance.json").read_text(
            encoding="utf-8"))
    assert provenance["generation_batches"][0]["id"] == batch["id"]
    by_id = {item["candidate_id"]: item
             for item in provenance["candidates"]}
    assert by_id[selected_id]["batch_position"] == 1
    assert by_id[selected_id]["decision_at"]
    assert by_id[rejected_id]["selection_note"] == "Příliš výrazné barvy."
    assert items[0]["_path"].is_file()


def test_davka_odmitne_jiny_prompt_pozici_a_uzavrenou_davku(env):
    batch = make_batch(env, requested_count=2, retention_days=0)
    item = candidate_item(env, 1, "teal")
    bad = public_item(item)
    bad["metadata"] = metadata_for(item["_image"], seed=41,
                                   prompt="jiný prompt")
    result = generation_evidence.record_generation_batch_candidates(
        env["conn"], batch["id"], [bad])
    assert result["recorded_count"] == 0
    assert "promptem dávky" in result["errors"][0]["error"]

    first = generation_evidence.record_generation_candidate(
        env["conn"], metadata=item["metadata"],
        candidate_path=item["candidate_path"], batch_id=batch["id"],
        batch_position=1, checks=PASS_CHECKS)
    second_item = candidate_item(env, 2, "orange")
    with pytest.raises(ValueError, match="Pozice 1"):
        generation_evidence.record_generation_candidate(
            env["conn"], metadata=second_item["metadata"],
            candidate_path=second_item["candidate_path"],
            batch_id=batch["id"], batch_position=1, checks=PASS_CHECKS)
    env["conn"].rollback()

    generation_evidence.select_candidate(
        env["conn"], first["candidate_id"], note="Majitel vybral.")
    generation_evidence.cleanup_retention(
        env["conn"], batch_id=batch["id"], dry_run=False, actor="owner")
    # Žádný nevybraný kandidát nezbyl, dávka se uzavře.
    closed = generation_evidence.get_generation_batch_detail(
        env["conn"], batch["id"])
    assert closed["status"] == "closed"
    with pytest.raises(ValueError, match="uzavřené dávky"):
        generation_evidence.record_generation_candidate(
            env["conn"], metadata=second_item["metadata"],
            candidate_path=second_item["candidate_path"],
            batch_id=batch["id"], batch_position=2, checks=PASS_CHECKS)


def test_retence_maze_jen_nevybrane_po_lhute_a_necha_metadata(env):
    batch = make_batch(env, retention_days=0)
    items, recorded = record_three(env, batch)
    selected_id = recorded["recorded"][0]["candidate_id"]
    rejected_id = recorded["recorded"][1]["candidate_id"]
    pending_id = recorded["recorded"][2]["candidate_id"]

    # Před výběrem majitele se pending kandidát nemaže ani při retenci 0.
    preview = generation_evidence.retention_preview(
        env["conn"], batch_id=batch["id"])
    assert preview["ready_count"] == 0

    generation_evidence.select_candidate(
        env["conn"], selected_id, note="Majitel vybral první.")
    generation_evidence.reject_candidate(
        env["conn"], rejected_id, reason="Majitel zamítl druhý.")
    preview = generation_evidence.retention_preview(
        env["conn"], batch_id=batch["id"])
    assert preview["ready_count"] == 2
    assert {item["id"] for item in preview["items"]
            if item["cleanup_ready"]} == {rejected_id, pending_id}

    dry = generation_evidence.cleanup_retention(
        env["conn"], batch_id=batch["id"], dry_run=True)
    assert dry["deleted_count"] == 0
    assert all(item["_path"].is_file() for item in items)
    with pytest.raises(PermissionError, match="potvrzení majitele"):
        generation_evidence.cleanup_retention(
            env["conn"], batch_id=batch["id"], dry_run=False,
            actor="muse")

    result = generation_evidence.cleanup_retention(
        env["conn"], batch_id=batch["id"], dry_run=False, actor="owner")
    assert result["deleted_count"] == 2
    assert items[0]["_path"].is_file()
    assert not items[1]["_path"].exists()
    assert not items[2]["_path"].exists()
    detail = generation_evidence.get_generation_batch_detail(
        env["conn"], batch["id"])
    assert detail["status"] == "closed"
    assert detail["counts"]["deleted"] == 2
    deleted = generation_evidence.get_generation_candidate_detail(
        env["conn"], rejected_id)
    assert deleted["status"] == "deleted"
    assert deleted["sha256"] == hashlib.sha256(
        items[1]["_image"]).hexdigest()
    assert deleted["selection_note"] == "Majitel zamítl druhý."
    provenance = json.loads(
        (env["folder"] / "03_Metadata" / "provenance.json").read_text(
            encoding="utf-8"))
    assert {item["status"] for item in provenance["candidates"]} == {
        "selected", "deleted"}


def test_retence_respektuje_lhutu_hash_a_povolene_koreny(env):
    batch = make_batch(env, requested_count=2, retention_days=14)
    items = [candidate_item(env, 1, "teal"),
             candidate_item(env, 2, "orange")]
    recorded = generation_evidence.record_generation_batch_candidates(
        env["conn"], batch["id"], [public_item(item) for item in items])
    selected_id = recorded["recorded"][0]["candidate_id"]
    rejected_id = recorded["recorded"][1]["candidate_id"]
    generation_evidence.select_candidate(
        env["conn"], selected_id, note="Majitel vybral.")
    generation_evidence.reject_candidate(
        env["conn"], rejected_id, reason="Majitel zamítl.")

    preview = generation_evidence.retention_preview(
        env["conn"], batch_id=batch["id"])
    assert preview["ready_count"] == 0
    future = datetime.now(UTC) + timedelta(days=15)
    preview = generation_evidence.retention_preview(
        env["conn"], batch_id=batch["id"], now=future)
    assert preview["ready_count"] == 1

    items[1]["_path"].write_bytes(png_bytes("black"))
    preview = generation_evidence.retention_preview(
        env["conn"], batch_id=batch["id"], now=future)
    assert preview["ready_count"] == 0
    assert preview["blocked_count"] == 1
    assert "SHA-256" in preview["items"][0]["cleanup_blockers"][0]
    result = generation_evidence.cleanup_retention(
        env["conn"], batch_id=batch["id"], now=future, dry_run=False,
        actor="owner")
    assert result["deleted_count"] == 0
    assert items[1]["_path"].is_file()


def test_mcp_davka_kontaktni_list_kontroly_a_retence(env, monkeypatch):
    from mcp_server import service_layer

    monkeypatch.setenv("MANAGER_DB_PATH", str(env["db_path"]))
    monkeypatch.setenv("MCP_AUDIT_PATH", str(env["tmp"] / "audit.jsonl"))

    def call(name, arguments=None):
        result = service_layer.call_tool(name, arguments or {})
        assert result.ok, result.error
        return result.data

    batch = call("manager_generation_batch_create", {
        "product_id": env["product_id"],
        "original_prompt": "botanical poster",
        "submitted_prompt": PROMPT,
        "negative_prompt": "text, logo",
        "title": "MCP dávka", "requested_count": 2,
        "retention_days": 0, "idempotency_key": "mcp-batch",
    })
    items = [candidate_item(env, 1, "teal"),
             candidate_item(env, 2, "orange")]
    recorded = call("manager_generation_batch_record", {
        "batch_id": batch["id"],
        "items": [public_item(item) for item in items],
    })
    assert recorded["recorded_count"] == 2
    selected_id = recorded["recorded"][0]["candidate_id"]
    rejected_id = recorded["recorded"][1]["candidate_id"]

    listed = call("manager_generation_candidates_list",
                  {"batch_id": batch["id"]})
    assert listed["total"] == 2
    detail = call("manager_generation_batch_detail",
                  {"batch_id": batch["id"]})
    assert detail["counts"]["pending"] == 2
    thumbnail = call("manager_generation_candidate_thumbnail",
                     {"candidate_id": selected_id})
    assert thumbnail["media_type"] == "image/jpeg"
    assert thumbnail["data_base64"]
    checks = call("manager_generation_candidate_checks_set", {
        "candidate_id": selected_id, "checks": PASS_CHECKS,
        "actor": "muse"})
    assert checks["checks"] == PASS_CHECKS
    sheet = call("manager_generation_contact_sheet_create",
                 {"batch_id": batch["id"], "columns": 2,
                  "thumb_width": 160})
    assert sheet["candidate_ids"] == [selected_id, rejected_id]

    call("manager_generation_candidate_select", {
        "candidate_id": selected_id, "note": "Majitel vybral v chatu.",
        "owner_confirmed": True})
    call("manager_generation_candidate_reject", {
        "candidate_id": rejected_id, "reason": "Majitel zamítl v chatu.",
        "owner_confirmed": True})
    preview = call("manager_generation_retention_preview",
                   {"batch_id": batch["id"]})
    assert preview["ready_count"] == 1

    denied = service_layer.call_tool(
        "manager_generation_retention_cleanup",
        {"batch_id": batch["id"], "dry_run": True})
    assert denied.ok is False
    dry = call("manager_generation_retention_cleanup", {
        "batch_id": batch["id"], "owner_confirmed": True,
        "dry_run": True})
    assert dry["ready_count"] == 1
    assert dry["confirm_token"]
    without_token = service_layer.call_tool(
        "manager_generation_retention_cleanup",
        {"batch_id": batch["id"], "owner_confirmed": True,
         "dry_run": False})
    assert without_token.ok is False
    cleaned = call("manager_generation_retention_cleanup", {
        "batch_id": batch["id"], "owner_confirmed": True,
        "dry_run": False, "confirm_token": dry["confirm_token"]})
    assert cleaned["deleted_count"] == 1
    assert items[0]["_path"].is_file()
    assert not items[1]["_path"].exists()


def test_gui_kandidati_vyber_kontaktni_list_a_retence(env, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from gui import app as gui_app, core

    monkeypatch.setenv("MANAGER_DB_PATH", str(env["db_path"]))
    monkeypatch.setattr(core, "WAREHOUSE_DIR", env["tmp"])
    batch = make_batch(env, requested_count=2, retention_days=0)
    items = [candidate_item(env, 1, "teal"),
             candidate_item(env, 2, "orange")]
    recorded = generation_evidence.record_generation_batch_candidates(
        env["conn"], batch["id"], [public_item(item) for item in items])
    selected_id = recorded["recorded"][0]["candidate_id"]
    env["conn"].close()

    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")
    page = client.get("/manager/candidates",
                      params={"batch_id": batch["id"]})
    assert page.status_code == 200
    assert "Botanický motiv" in page.text
    assert f"/manager/candidates/{selected_id}/thumbnail" in page.text
    assert "Kontaktní list" in page.text

    thumbnail = client.get(
        f"/manager/candidates/{selected_id}/thumbnail")
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"].startswith("image/jpeg")
    sheet = client.get("/manager/candidates/contact-sheet",
                       params={"batch_id": batch["id"]})
    assert sheet.status_code == 200
    assert sheet.headers["content-type"].startswith("image/jpeg")

    form = {key: "pass" for key in PASS_CHECKS}
    form.update({
        "decision": "select", "note": "Majitel vybral v GUI.",
        "edits_note": "přidat okraj", "batch_id": str(batch["id"]),
        "product_id": str(env["product_id"]), "status": ""})
    response = client.post(
        f"/manager/candidates/{selected_id}/decide", data=form,
        follow_redirects=False)
    assert response.status_code == 303

    conn = db.connect(env["db_path"])
    try:
        candidate = generation_evidence.get_generation_candidate_detail(
            conn, selected_id)
        assert candidate["status"] == "selected"
        assert candidate["selection_note"] == "Majitel vybral v GUI."
        assert candidate["checks_by"] == "owner"
    finally:
        conn.close()

    created = client.post("/manager/candidates/batches", data={
        "product_id": str(env["product_id"]), "title": "GUI dávka",
        "theme": "botanika", "original_prompt": "botanical poster",
        "submitted_prompt": PROMPT, "negative_prompt": "text, logo",
        "requested_count": "8", "retention_days": "14",
    }, follow_redirects=False)
    assert created.status_code == 303
    assert "batch_id=" in created.headers["location"]

    cleanup = client.post("/manager/candidates/retention-cleanup", data={
        "batch_id": str(batch["id"]),
        "product_id": str(env["product_id"]), "confirm": "on",
    }, follow_redirects=False)
    assert cleanup.status_code == 303
    assert items[0]["_path"].is_file()
    assert not items[1]["_path"].exists()

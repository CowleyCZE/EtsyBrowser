"""Bod 125: evidence generování, provenance.json a licenční brána."""

from __future__ import annotations

import hashlib
import io
import json

import pytest
from PIL import Image

from automation.model_registry import (
    REGISTRY_VERSION,
    estimate_neurons,
    require_allowed_model,
)
from manager import audit, db, generation_evidence, publication

PASS_CHECKS = {
    "brand_check": "pass",
    "character_check": "pass",
    "text_check": "pass",
    "similarity_check": "pass",
}


def png_bytes(color="teal", size=(64, 96)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def metadata_for(image: bytes, *, seed=42) -> dict:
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
        "prompt": "quiet botanical poster, no text, no logo",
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
    (folder / "01_Print_Files").mkdir()
    (folder / "04_Delivery").mkdir()
    candidate = folder / "candidate.png"
    image = png_bytes()
    candidate.write_bytes(image)
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, name, product_folder_path) "
        "VALUES ('SP-261222-02-S', 'Test', ?)", (str(folder),)).lastrowid
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, title, description, price, "
        "currency, files_uploaded) VALUES (?, 'Test', ?, 7.9, 'EUR', 1)",
        (product_id,
         "Popis. " + generation_evidence.AI_DISCLOSURE)).lastrowid
    conn.commit()
    yield {
        "tmp": tmp_path, "folder": folder, "candidate": candidate,
        "image": image, "conn": conn, "product_id": product_id,
        "listing_id": listing_id, "db_path": db_path,
    }
    conn.close()


def add_final(env, relative="01_Print_Files/poster.jpg",
              content=b"final-print", file_type="print", is_final=1):
    path = env["folder"] / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    env["conn"].execute(
        "INSERT INTO product_files (product_id, file_name, file_type, path, "
        "size_bytes, is_final, sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (env["product_id"], path.name, file_type, relative, len(content),
         is_final, hashlib.sha256(content).hexdigest()))
    env["conn"].commit()
    return path


def record_and_select(env, checks=None):
    result = generation_evidence.record_generation_candidate(
        env["conn"], metadata=metadata_for(env["image"]),
        candidate_path=str(env["candidate"]),
        product_id=env["product_id"],
        original_prompt="botanical poster",
        negative_prompt="text, logo",
        checks=PASS_CHECKS if checks is None else checks,
        idempotency_key="candidate-42")
    generation_evidence.select_candidate(
        env["conn"], result["candidate_id"],
        note="Majitel vybral kandidáta 1.", edits_note="ořez a okraj")
    return result


def test_schema_v11_a_zaznam_kandidata(env):
    conn = env["conn"]
    assert db.current_version(conn) == 12
    result = generation_evidence.record_generation_candidate(
        conn, metadata=metadata_for(env["image"]),
        candidate_path=str(env["candidate"]),
        product_id=env["product_id"], checks=PASS_CHECKS,
        idempotency_key="candidate-42")
    again = generation_evidence.record_generation_candidate(
        conn, metadata=metadata_for(env["image"]),
        candidate_path=str(env["candidate"]),
        product_id=env["product_id"], checks=PASS_CHECKS,
        idempotency_key="candidate-42")
    assert again["candidate_id"] == result["candidate_id"]
    assert conn.execute(
        "SELECT COUNT(*) FROM generation_runs").fetchone()[0] == 1
    assert conn.execute(
        "SELECT evidence_profile FROM products WHERE id = ?",
        (env["product_id"],)).fetchone()[0] == "direct_generation"
    provenance = env["folder"] / "03_Metadata" / "provenance.json"
    document = json.loads(provenance.read_text(encoding="utf-8"))
    assert document["generation_runs"][0]["model"] == \
        "@cf/black-forest-labs/flux-2-klein-4b"
    assert document["candidates"][0]["sha256"] == \
        hashlib.sha256(env["image"]).hexdigest()
    status = generation_evidence.generation_evidence_status(
        conn, env["product_id"])
    assert status["required"] is True
    assert status["complete"] is False
    assert any("vybraný majitelem" in b for b in status["blockers"])


def test_metadata_mimo_registr_a_vadny_hash_se_odmitnou(env):
    bad_model = metadata_for(env["image"])
    bad_model["model"] = "@cf/black-forest-labs/flux-2-klein-9b"
    with pytest.raises(ValueError):
        generation_evidence.record_generation_candidate(
            env["conn"], metadata=bad_model,
            candidate_path=str(env["candidate"]),
            product_id=env["product_id"])
    bad_license = metadata_for(env["image"])
    bad_license["license"] = "vymyšlená licence"
    with pytest.raises(ValueError, match="registrem"):
        generation_evidence.record_generation_candidate(
            env["conn"], metadata=bad_license,
            candidate_path=str(env["candidate"]),
            product_id=env["product_id"])
    bad_hash = metadata_for(env["image"])
    bad_hash["image_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SHA-256"):
        generation_evidence.record_generation_candidate(
            env["conn"], metadata=bad_hash,
            candidate_path=str(env["candidate"]),
            product_id=env["product_id"])


def test_vyber_vyzaduje_majitele_a_pass_kontroly(env):
    result = generation_evidence.record_generation_candidate(
        env["conn"], metadata=metadata_for(env["image"]),
        candidate_path=str(env["candidate"]),
        product_id=env["product_id"], checks={"brand_check": "pass"})
    with pytest.raises(PermissionError, match="kontroly"):
        generation_evidence.select_candidate(
            env["conn"], result["candidate_id"], note="vybráno")
    generation_evidence.set_candidate_checks(
        env["conn"], result["candidate_id"], PASS_CHECKS)
    with pytest.raises(PermissionError, match="jen majitel"):
        generation_evidence.select_candidate(
            env["conn"], result["candidate_id"], note="vybráno",
            actor="muse")
    selected = generation_evidence.select_candidate(
        env["conn"], result["candidate_id"], note="Majitel vybral.")
    assert selected["status"] == "selected"
    rejected = generation_evidence.reject_candidate(
        env["conn"], result["candidate_id"], reason="Majitel změnil výběr.")
    assert rejected["status"] == "rejected"


def test_uplna_evidence_kryje_hashe_finalnich_souboru(env):
    add_final(env)
    add_final(env, "04_Delivery/poster.zip", b"zip-content", "delivery")
    record_and_select(env)
    generation_evidence.export_provenance(env["conn"], env["product_id"])

    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"], listing_id=env["listing_id"])
    assert status["complete"] is True, status["blockers"]
    assert status["license"]["hash_coverage_complete"] is True
    assert status["license"]["valid_asset_kinds"] == ["generated_image"]
    assert generation_evidence.publishable_draft_blockers(
        env["conn"], env["product_id"],
        description="Popis. " + generation_evidence.AI_DISCLOSURE) == []

    approval_id = audit.request_approval(
        env["conn"], approval_type="publication", entity_type="listings",
        entity_id=env["listing_id"])
    audit.decide_approval(
        env["conn"], approval_id, decision="approved",
        authority=audit.owner_authority())
    assert publication.publication_blockers(
        env["conn"], env["listing_id"]) == []


def test_zmena_finalniho_souboru_zavre_branu_do_noveho_exportu(env):
    final = add_final(env)
    record_and_select(env)
    generation_evidence.export_provenance(env["conn"], env["product_id"])
    assert generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])["complete"] is True

    final.write_bytes(b"changed-final")
    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])
    assert status["complete"] is False
    assert any("SHA-256" in b for b in status["blockers"])
    assert generation_evidence.publishable_draft_blockers(
        env["conn"], env["product_id"],
        description=generation_evidence.AI_DISCLOSURE)

    # Explicitní nový export po výrobě finálu evidenci znovu sladí.
    env["conn"].execute(
        "UPDATE product_files SET sha256 = ?, size_bytes = ? "
        "WHERE product_id = ?",
        (hashlib.sha256(b"changed-final").hexdigest(),
         len(b"changed-final"), env["product_id"]))
    env["conn"].commit()
    generation_evidence.export_provenance(env["conn"], env["product_id"])
    assert generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])["complete"] is True


def test_font_a_mockup_evidence_jsou_povinne_podle_kompozice(env):
    add_final(env)
    add_final(env, "02_Marketing_Assets/mockup.jpg", b"mockup",
              "marketing", is_final=0)
    result = record_and_select(env)
    generation_evidence.set_candidate_composition(
        env["conn"], result["candidate_id"],
        {"text_used": True, "mockups_used": True,
         "edits": "lokální text a vlastní mockup"})
    generation_evidence.export_provenance(env["conn"], env["product_id"])
    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])
    assert status["complete"] is False
    assert any("font" in b and "mockup" in b for b in status["blockers"])

    font_proof = env["folder"] / "03_Metadata" / "font-license.txt"
    font_proof.write_text("font licence", encoding="utf-8")
    generation_evidence.add_asset_evidence(
        env["conn"], env["product_id"], asset_kind="font",
        source="Creative Fabrica", license_name="Subscription License",
        proof_path=str(font_proof), allowed_use="komerční prodej",
        covered_assets=["01_Print_Files/poster.jpg"])
    mockup_proof = env["folder"] / "03_Metadata" / "mockup-license.txt"
    mockup_proof.write_text("vlastní mockup", encoding="utf-8")
    generation_evidence.add_asset_evidence(
        env["conn"], env["product_id"], asset_kind="mockup",
        source="vlastní tvorba", license_name="vlastní",
        proof_path=str(mockup_proof), allowed_use="komerční prodej",
        covered_assets=["02_Marketing_Assets/mockup.jpg"])
    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])
    assert status["complete"] is True, status["blockers"]
    assert set(status["valid_asset_kinds"]) == {
        "generated_image", "font", "mockup"}


def test_chybejici_disclosure_a_poskozena_provenance_blokuji(env):
    add_final(env)
    record_and_select(env)
    generation_evidence.export_provenance(env["conn"], env["product_id"])
    env["conn"].execute(
        "UPDATE listings SET description = 'Popis bez disclosure' "
        "WHERE id = ?", (env["listing_id"],))
    env["conn"].commit()
    blockers = publication.publication_blockers(
        env["conn"], env["listing_id"])
    assert any("AI disclosure" in b for b in blockers)

    provenance = env["folder"] / "03_Metadata" / "provenance.json"
    document = json.loads(provenance.read_text(encoding="utf-8"))
    document["final_files"][0]["sha256"] = "f" * 64
    provenance.write_text(json.dumps(document), encoding="utf-8")
    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"],
        description=generation_evidence.AI_DISCLOSURE)
    assert status["complete"] is False
    assert any("provenance.json nekryje" in b for b in status["blockers"])


def test_legacy_draft_bod125_nemeni_ale_publikace_licenci_vyzaduje(env):
    legacy_id = env["conn"].execute(
        "INSERT INTO products (sku, name) VALUES ('SP-261222-03-S', 'Legacy')"
    ).lastrowid
    env["conn"].commit()
    assert generation_evidence.publishable_draft_blockers(
        env["conn"], legacy_id) == []
    status = generation_evidence.generation_evidence_status(
        env["conn"], legacy_id)
    assert status["required"] is False and status["complete"] is True
    assert publication.license_evidence_status(
        env["conn"], legacy_id)["complete"] is False


def test_mcp_nastroje_evidence(env, monkeypatch):
    from mcp_server import service_layer

    monkeypatch.setenv("MANAGER_DB_PATH", str(env["db_path"]))
    monkeypatch.setenv("MCP_AUDIT_PATH", str(env["tmp"] / "audit.jsonl"))
    add_final(env)

    def call(name, arguments):
        result = service_layer.call_tool(name, arguments)
        assert result.ok, result.error
        return result.data

    dry = call("manager_generation_evidence_record", {
        "metadata": metadata_for(env["image"]),
        "candidate_path": str(env["candidate"]),
        "product_id": env["product_id"], "checks": PASS_CHECKS,
        "dry_run": True,
    })
    assert dry["ready"] is True
    recorded = call("manager_generation_evidence_record", {
        "metadata": metadata_for(env["image"]),
        "candidate_path": str(env["candidate"]),
        "product_id": env["product_id"], "checks": PASS_CHECKS,
        "idempotency_key": "mcp-candidate-42",
    })
    denied = service_layer.call_tool(
        "manager_generation_candidate_select",
        {"candidate_id": recorded["candidate_id"], "note": "vybráno"})
    assert denied.ok is False
    selected = call("manager_generation_candidate_select", {
        "candidate_id": recorded["candidate_id"],
        "note": "Majitel vybral v chatu.", "owner_confirmed": True,
    })
    assert selected["status"] == "selected"
    exported = call("manager_generation_provenance_export", {
        "product_id": env["product_id"]})
    assert exported["evidence"]["complete"] is True
    verified = call("manager_generation_evidence_verify", {
        "product_id": env["product_id"]})
    assert verified["complete"] is True

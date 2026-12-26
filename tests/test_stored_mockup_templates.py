"""Bod 143: uložené šablony editoru mockupů při vytváření produktů."""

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
from manager import composition, db, generation_evidence

PASS_CHECKS = {
    "brand_check": "pass",
    "character_check": "pass",
    "text_check": "pass",
    "similarity_check": "pass",
}
ALLOWED_USE = "prodej digitálního wall-art produktu"


def _png(size=(128, 192), color=(48, 112, 96)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _metadata(image: bytes) -> dict:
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
        "seed": 42,
        "guidance": None,
        "steps": spec.fixed_steps,
        "width": 1280,
        "height": 1920,
        "actual_width": 128,
        "actual_height": 192,
        "image_format": "PNG",
        "image_size_bytes": len(image),
        "image_sha256": hashlib.sha256(image).hexdigest(),
        "estimated_neurons": estimate_neurons(spec, 1280, 1920),
        "generated_at": "2026-12-26T05:00:00Z",
    }


@pytest.fixture()
def stored(tmp_path):
    """Editor šablon v tmp: 1 kalibrovaná šablona + doklad licence."""
    templates_dir = tmp_path / "1_Mockup_Sablony"
    templates_dir.mkdir()
    template = templates_dir / "sablona_test_1.png"
    Image.new("RGB", (800, 600), (220, 215, 205)).save(template)
    templates_json = tmp_path / "mockup_templates.json"
    templates_json.write_text(json.dumps({
        "Obyčejný byt": [{
            "filename": "sablona_test_1.png",
            "x": 250, "y": 80, "w": 300, "h": 450,
        }],
    }), encoding="utf-8")
    proof = tmp_path / "license.txt"
    proof.write_text("Vlastní šablona, doklad licence.\n",
                     encoding="utf-8")
    return {
        "tmp": tmp_path,
        "dir": templates_dir,
        "json": templates_json,
        "licenses": tmp_path / "mockup_template_licenses.json",
        "proof": proof,
        "kwargs": {
            "templates_dir": templates_dir,
            "templates_json": templates_json,
            "license_registry_path":
                tmp_path / "mockup_template_licenses.json",
            "allowed_roots": [tmp_path],
        },
        "evidence": {
            "source": "Vlastní šablona",
            "author": "StorkVisionArt",
            "license": "vlastní šablona",
            "proof_path": str(proof),
            "allowed_use": ALLOWED_USE,
            "verified_on": "2026-12-26",
        },
    }


def _register(stored):
    return composition.register_stored_mockup_template_license(
        "sablona_test_1.png", stored["evidence"], **stored["kwargs"])


def test_sablona_bez_licence_neni_pouzitelna_a_odmitne_se(stored):
    listed = composition.list_stored_mockup_templates(**stored["kwargs"])
    assert listed["count"] == 1
    assert listed["usable_count"] == 0
    item = listed["templates"][0]
    assert item["configured"] is True
    assert item["category"] == "Obyčejný byt"
    assert item["ratio"] == 0.67
    assert item["license_status"] == "missing"
    assert item["usable_for_creation"] is False
    assert any("licenční evidence" in blocker
               for blocker in item["blockers"])
    with pytest.raises(ValueError, match="nelze při vytváření použít"):
        composition.resolve_stored_mockup_template(
            "sablona_test_1.png", **stored["kwargs"])
    with pytest.raises(ValueError, match="licenční evidence"):
        composition._normalize_options(
            {"stored_mockup_templates": ["sablona_test_1.png"]},
            allowed_roots=[stored["tmp"]],
            mockup_templates_dir=stored["dir"],
            mockup_templates_json=stored["json"],
            mockup_license_registry_path=stored["licenses"])


def test_registrace_licence_zpristupni_sablonu_pro_vytvareni(stored):
    result = _register(stored)
    assert result["license"]["sha256"]
    listed = composition.list_stored_mockup_templates(**stored["kwargs"])
    assert listed["usable_count"] == 1
    item = listed["templates"][0]
    assert item["license_status"] == "verified"
    assert item["usable_for_creation"] is True
    assert item["blockers"] == []

    normalized = composition._normalize_options(
        {"stored_mockup_templates": ["sablona_test_1.png"]},
        allowed_roots=[stored["tmp"]],
        mockup_templates_dir=stored["dir"],
        mockup_templates_json=stored["json"],
        mockup_license_registry_path=stored["licenses"])
    assert normalized["stored_mockup_templates"] == [
        "sablona_test_1.png"]
    template = normalized["template_mockups"][0]
    assert template["stored_template"] == "sablona_test_1.png"
    assert template["category"] == "Obyčejný byt"
    assert template["config"] == {
        "filename": "sablona_test_1.png",
        "x": 250, "y": 80, "w": 300, "h": 450,
    }
    assert template["license"] == "vlastní šablona"

    # Změna PNG po registraci licenci zneplatní (hash nesedí).
    Image.new("RGB", (800, 600), (200, 200, 200)).save(
        stored["dir"] / "sablona_test_1.png")
    listed = composition.list_stored_mockup_templates(**stored["kwargs"])
    assert listed["usable_count"] == 0
    assert listed["templates"][0]["license_status"] == "invalid"


def test_kompozice_a_mockupy_z_ulozene_sablony(stored):
    _register(stored)
    tmp = stored["tmp"]
    folder = tmp / "Singles" / "SP-261226-01-S_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    image = _png()
    candidate_path = folder / "candidate.png"
    candidate_path.write_bytes(image)
    conn = db.connect(tmp / "manager.db")
    db.migrate(tmp / "manager.db")
    product_id = conn.execute(
        "INSERT INTO products (sku, name, product_folder_path) "
        "VALUES ('SP-261226-01-S', 'Stored Template Test', ?)",
        (str(folder),)).lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, title, description, price, "
        "currency, files_uploaded) VALUES (?, 'Test', ?, 7.9, 'EUR', 1)",
        (product_id, "Popis. " + generation_evidence.AI_DISCLOSURE))
    conn.commit()
    recorded = generation_evidence.record_generation_candidate(
        conn, metadata=_metadata(image),
        candidate_path=str(candidate_path), product_id=product_id,
        original_prompt="botanical poster", checks=PASS_CHECKS,
        idempotency_key="stored-template-candidate")
    generation_evidence.select_candidate(
        conn, recorded["candidate_id"], note="Majitel vybral.",
        edits_note="mockup z uložené šablony")
    mockup_kwargs = {
        "mockup_templates_dir": stored["dir"],
        "mockup_templates_json": stored["json"],
        "mockup_license_registry_path": stored["licenses"],
    }
    result = composition.compose_candidate(
        conn, recorded["candidate_id"], {
            "master_width": 600,
            "master_height": 900,
            "print_size_tokens": ["12x18"],
            "mockups": False,
            "stored_mockup_templates": ["sablona_test_1.png"],
        }, allowed_roots=[tmp], **mockup_kwargs)
    comp = result["composition"]
    assert comp["options"]["stored_mockup_templates"] == [
        "sablona_test_1.png"]
    template_outputs = [
        item for item in comp["outputs"]
        if item["file_name"].endswith("template-1.jpg")]
    assert len(template_outputs) == 1
    assert (folder / "02_Marketing_Assets"
            / template_outputs[0]["file_name"]).is_file()
    assert result["evidence"]["complete"] is True, \
        result["evidence"]["blockers"]

    # Mockupy z masteru umí uloženou šablonu vybrat i dodatečně.
    added = composition.create_candidate_mockups(
        conn, recorded["candidate_id"], own_scenes=False,
        stored_mockup_templates=["sablona_test_1.png"],
        replace_mockups=True, allowed_roots=[tmp], **mockup_kwargs)
    assert len(added["mockups"]) == 1
    assert added["composition"]["options"][
        "stored_mockup_templates"] == ["sablona_test_1.png"]
    assert added["evidence"]["complete"] is True, \
        added["evidence"]["blockers"]
    conn.close()


def test_mcp_a_gui_editor_sablony_s_licenci(stored, monkeypatch):
    from gui import mockups

    monkeypatch.setattr(mockups, "TEMPLATES_DIR", stored["dir"])
    monkeypatch.setattr(mockups, "TEMPLATES_JSON", stored["json"])
    monkeypatch.setattr(mockups, "LICENSES_JSON", stored["licenses"])
    monkeypatch.setattr(
        mockups, "license_roots", lambda: [stored["tmp"]])
    monkeypatch.setenv("MCP_AUDIT_PATH",
                       str(stored["tmp"] / "audit.jsonl"))
    from mcp_server import service_layer

    def call(name, args=None):
        result = service_layer.call_tool(name, args or {})
        assert result.ok, result.error
        return result.data

    listed = call("mockup_templates")
    assert listed[0]["license_status"] == "missing"
    assert listed[0]["usable_for_creation"] is False

    saved = call("mockup_template_save", {
        "template": "sablona_test_1.png",
        "category": "Obyčejný byt",
        "mode": "rect",
        "points": [[250, 80], [550, 530]],
        "license_evidence": stored["evidence"],
    })
    assert saved["usable_for_creation"] is True
    detail = call("mockup_template_get",
                  {"template": "sablona_test_1.png"})
    assert detail["license_status"] == "verified"
    assert detail["usable_for_creation"] is True
    assert detail["blockers"] == []

    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from gui import app as gui_app

    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")
    page = client.get(
        "/mockups/editor?template=sablona_test_1.png")
    assert page.status_code == 200
    assert "Licence šablony" in page.text
    assert "Licence je ověřená" in page.text
    page = client.get("/mockups?template=sablona_test_1.png")
    assert "Licence ověřená" in page.text

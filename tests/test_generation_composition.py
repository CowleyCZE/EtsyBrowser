"""Bod 127: lokální kompozice, tisk, mockupy a licenční hashe."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path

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
SYSTEM_FONTS = [
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
]


def png_bytes(size=(128, 192)) -> bytes:
    image = Image.new("RGB", size, (48, 112, 96))
    for x in range(size[0]):
        for y in range(size[1]):
            if (x // 16 + y // 16) % 2:
                image.putpixel((x, y), (190, 170, 120))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def metadata_for(image: bytes) -> dict:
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
        "generated_at": "2026-12-22T21:00:00Z",
    }


@pytest.fixture()
def env(tmp_path):
    folder = tmp_path / "Singles" / "SP-261222-03-S_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    image = png_bytes()
    candidate_path = folder / "candidate.png"
    candidate_path.write_bytes(image)
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, name, product_folder_path) "
        "VALUES ('SP-261222-03-S', 'Botanical Test', ?)",
        (str(folder),)).lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, title, description, price, "
        "currency, files_uploaded) VALUES (?, 'Botanical Test', ?, "
        "7.9, 'EUR', 1)",
        (product_id, "Popis. " + generation_evidence.AI_DISCLOSURE))
    conn.commit()
    recorded = generation_evidence.record_generation_candidate(
        conn, metadata=metadata_for(image),
        candidate_path=str(candidate_path), product_id=product_id,
        original_prompt="botanical poster", checks=PASS_CHECKS,
        idempotency_key="composition-candidate")
    generation_evidence.select_candidate(
        conn, recorded["candidate_id"], note="Majitel vybral kandidáta.",
        edits_note="okraj, text a tiskové velikosti")
    yield {
        "tmp": tmp_path,
        "folder": folder,
        "conn": conn,
        "db_path": db_path,
        "product_id": product_id,
        "candidate_id": recorded["candidate_id"],
        "registry": tmp_path / "font_registry.json",
    }
    conn.close()


def register_test_font(env):
    source = next((path for path in SYSTEM_FONTS if path.is_file()), None)
    if source is None:
        pytest.skip("Systémový testovací font není dostupný.")
    font_dir = env["tmp"] / "fonts"
    font_dir.mkdir()
    font_path = font_dir / "TestSans.ttf"
    shutil.copyfile(source, font_path)
    proof = font_dir / "license.txt"
    proof.write_text("Test font licence proof.\n", encoding="utf-8")
    return composition.register_font({
        "id": "test-sans",
        "name": "Test Sans",
        "path": str(font_path),
        "source": "Testovací registr",
        "author": "Test",
        "license": "OFL-1.1",
        "license_url": "https://openfontlicense.org/",
        "proof_path": str(proof),
        "allowed_use": "prodej digitálního wall-art produktu",
        "verified_on": "2026-12-22",
    }, registry_path=env["registry"],
        allowed_roots=[env["tmp"]])["font"]


def test_font_registr_kompozice_tisk_zip_mockupy_a_licence(env):
    font = register_test_font(env)
    assert font["sha256"]
    listed = composition.list_fonts(
        registry_path=env["registry"], allowed_roots=[env["tmp"]])
    assert listed["count"] == 1
    assert listed["errors"] == []

    options = {
        "text_title": "Quiet Botanical",
        "text_subtitle": "Printable wall art",
        "font_id": "test-sans",
        "border_fraction": 0.04,
        "master_width": 1200,
        "master_height": 1800,
        "print_size_tokens": ["12x18", "11x14"],
        "upscaler_mode": "auto",
        "mockups": True,
    }
    plan = composition.plan_composition(
        env["conn"], env["candidate_id"], options,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    assert plan["ready"], plan["blockers"]
    assert plan["master_size"] == [1200, 1800]
    assert [item["name"] for item in plan["print_sizes"]] == [
        "12x18-4000x6000", "11x14-3300x4200"]
    assert plan["upscaler"]["verified"] is False

    result = composition.compose_candidate(
        env["conn"], env["candidate_id"], options,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    comp = result["composition"]
    assert result["idempotent"] is False
    assert comp["upscaler"]["method"] == "lanczos"
    assert "ne AI upscale" in comp["upscaler"]["label"]
    assert comp["checks"]["master_dimensions"] == [1200, 1800]
    assert comp["checks"]["print_count"] == 2
    assert comp["checks"]["marketing_count"] == 4
    assert set(comp["required_asset_kinds"]) == {
        "generated_image", "font", "upscaler", "mockup"}
    assert result["evidence"]["complete"] is True, \
        result["evidence"]["blockers"]

    outputs = {item["kind"]: [] for item in comp["outputs"]}
    for item in comp["outputs"]:
        outputs[item["kind"]].append(item)
        path = env["folder"] / Path(item["path"]).relative_to(
            Path("Singles") / env["folder"].name) \
            if item["path"].startswith("Singles/") else \
            env["folder"] / item["path"]
        assert path.is_file(), item
        assert hashlib.sha256(path.read_bytes()).hexdigest() == \
            item["sha256"]
    print_path = env["folder"] / "01_Print_Files" / \
        outputs["print"][0]["file_name"]
    with Image.open(print_path) as print_image:
        assert print_image.size == (4000, 6000)
        assert print_image.info.get("dpi")[0] == pytest.approx(300, abs=1)
        assert print_image.info.get("icc_profile")
    zip_path = env["folder"] / "04_Delivery" / \
        outputs["delivery"][0]["file_name"]
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.testzip() is None
        assert "README.txt" in archive.namelist()
        assert generation_evidence.AI_DISCLOSURE in archive.read(
            "README.txt").decode("utf-8")

    provenance = json.loads(
        (env["folder"] / "03_Metadata" / "provenance.json").read_text(
            encoding="utf-8"))
    # Delivery ZIP je jen obal, do provenance final_files nepatří (f7a8d0c).
    assert {item["sha256"] for item in provenance["final_files"]} == \
        {item["sha256"] for item in comp["outputs"]
         if item["kind"] == "print"}
    assert {item["sha256"] for item in provenance["marketing_files"]} == \
        {item["sha256"] for item in comp["outputs"]
         if item["kind"] == "marketing"}

    again = composition.compose_candidate(
        env["conn"], env["candidate_id"], options,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    assert again["idempotent"] is True

    # Změna finálního souboru po evidenci bránu znovu zavře.
    print_path.write_bytes(print_path.read_bytes() + b"tamper")
    status = generation_evidence.generation_evidence_status(
        env["conn"], env["product_id"])
    assert status["complete"] is False
    assert any("SHA-256" in blocker for blocker in status["blockers"])


def test_text_bez_fontu_a_neovereny_realesrgan_se_odmitnou(env):
    plan = composition.plan_composition(
        env["conn"], env["candidate_id"],
        {"text_title": "Bez fontu"}, allowed_roots=[env["tmp"]],
        registry_path=env["registry"])
    assert plan["ready"] is False
    assert "registru licencovaných fontů" in plan["blockers"][0]

    diagnostics = composition.upscaler_diagnostics(
        {}, allowed_roots=[env["tmp"]])
    assert diagnostics["verified"] is False
    assert diagnostics["fallback"]["method"] == "lanczos"
    plan = composition.plan_composition(
        env["conn"], env["candidate_id"],
        {"upscaler_mode": "realesrgan"}, allowed_roots=[env["tmp"]],
        registry_path=env["registry"])
    assert plan["ready"] is False
    assert any("Real-ESRGAN" in blocker for blocker in plan["blockers"])
    with pytest.raises(ValueError, match="Real-ESRGAN"):
        composition.compose_candidate(
            env["conn"], env["candidate_id"],
            {"upscaler_mode": "realesrgan"},
            allowed_roots=[env["tmp"]], registry_path=env["registry"])


def test_overeny_realesrgan_hash_modelu_a_benchmark(env):
    tools = env["tmp"] / "tools" / "realesrgan"
    models = tools / "models"
    models.mkdir(parents=True)
    binary = tools / "realesrgan-ncnn-vulkan"
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "from PIL import Image\n"
        "args = sys.argv[1:]\n"
        "inp = args[args.index('-i') + 1]\n"
        "out = args[args.index('-o') + 1]\n"
        "with Image.open(inp) as image:\n"
        "    image.resize((image.width * 4, image.height * 4)).save(out)\n",
        encoding="utf-8")
    binary.chmod(0o755)
    expected = {}
    for suffix in (".param", ".bin"):
        path = models / f"realesrgan-x4plus{suffix}"
        path.write_bytes(f"model{suffix}".encode())
        expected[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    proof = tools / "LICENSE.txt"
    proof.write_text("BSD-3-Clause\n", encoding="utf-8")
    config = {"image": {
        "upscaler": "realesrgan",
        "upscaler_model": "realesrgan-x4plus",
        "upscaler_path": str(binary),
        "upscaler_expected_sha256": expected,
        "upscaler_license_proof_path": str(proof),
        "upscaler_timeout": 30,
    }}
    diagnostics = composition.upscaler_diagnostics(
        config, allowed_roots=[env["tmp"]], benchmark=True)
    assert diagnostics["verified"] is True, diagnostics["blockers"]
    assert diagnostics["benchmark"]["ok"] is True
    assert diagnostics["benchmark"]["output_size"] == [256, 256]

    result = composition.compose_candidate(
        env["conn"], env["candidate_id"], {
            "master_width": 600,
            "master_height": 900,
            "print_size_tokens": ["12x18"],
            "upscaler_mode": "realesrgan",
            "mockups": False,
        }, image_config=config, allowed_roots=[env["tmp"]],
        registry_path=env["registry"])
    assert result["composition"]["upscaler"]["method"] == "realesrgan"
    assert result["composition"]["upscaler"]["license"] == "BSD-3-Clause"
    assert result["evidence"]["complete"] is True, \
        result["evidence"]["blockers"]


def test_evidovana_sablona_mockupu_a_nahrada(env):
    composition.compose_candidate(
        env["conn"], env["candidate_id"], {
            "master_width": 600,
            "master_height": 900,
            "print_size_tokens": ["12x18"],
            "mockups": True,
        }, allowed_roots=[env["tmp"]], registry_path=env["registry"])
    template_dir = env["tmp"] / "templates"
    template_dir.mkdir()
    template = template_dir / "room.png"
    Image.new("RGB", (800, 600), (220, 215, 205)).save(template)
    proof = template_dir / "license.txt"
    proof.write_text("Template licence proof.\n", encoding="utf-8")
    result = composition.create_candidate_mockups(
        env["conn"], env["candidate_id"], own_scenes=False,
        template_mockups=[{
            "template_path": str(template),
            "config": {"x": 250, "y": 80, "w": 300, "h": 450},
            "source": "Vlastní šablona",
            "author": "StorkVisionArt",
            "license": "vlastní šablona",
            "proof_path": str(proof),
            "allowed_use": "prodej digitálního wall-art produktu",
            "verified_on": "2026-12-22",
            "sha256": hashlib.sha256(template.read_bytes()).hexdigest(),
        }], allowed_roots=[env["tmp"]])
    assert len(result["mockups"]) == 1
    assert result["evidence"]["complete"] is True, \
        result["evidence"]["blockers"]
    template_output = env["folder"] / "02_Marketing_Assets" / \
        result["mockups"][0]["file_name"]
    assert template_output.is_file()

    replaced = composition.create_candidate_mockups(
        env["conn"], env["candidate_id"], own_scenes=True,
        template_mockups=[], replace_mockups=True,
        allowed_roots=[env["tmp"]])
    assert len(replaced["mockups"]) == 2
    assert not template_output.exists()
    assert replaced["evidence"]["complete"] is True, \
        replaced["evidence"]["blockers"]


def test_mcp_a_gui_kompozice(env, monkeypatch):
    register_test_font(env)
    monkeypatch.setenv("MANAGER_DB_PATH", str(env["db_path"]))
    monkeypatch.setenv("MCP_AUDIT_PATH", str(env["tmp"] / "audit.jsonl"))
    monkeypatch.setattr(composition, "FONT_REGISTRY_PATH", env["registry"])
    from mcp_server import service_layer

    def call(name, args=None):
        result = service_layer.call_tool(name, args or {})
        assert result.ok, result.error
        return result.data

    fonts = call("manager_generation_fonts_list")
    assert fonts["count"] == 1
    diagnostics = call("manager_generation_upscaler_diagnostics")
    assert diagnostics["verified"] is False
    assert diagnostics["fallback"]["method"] == "lanczos"
    dry = call("manager_generation_compose_candidate", {
        "candidate_id": env["candidate_id"],
        "options": {
            "text_title": "Quiet Botanical",
            "font_id": "test-sans",
            "master_width": 600,
            "master_height": 900,
            "print_size_tokens": ["12x18"],
        },
        "dry_run": True,
    })
    assert dry["ready"] is True, dry["blockers"]
    # MCP allowed roots neobsahují tmp fixture; živou kompozici proto
    # ověří GUI test níže s přesměrovaným skladem. Dry-run kandidáta
    # z tmp skladu může být blocker, pokud kořeny nesedí.
    if dry["blockers"]:
        pytest.skip("MCP allowed roots mimo tmp fixture: "
                    + "; ".join(dry["blockers"]))

    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from gui import app as gui_app, core

    monkeypatch.setattr(core, "WAREHOUSE_DIR", env["tmp"])
    env["conn"].close()
    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")
    page = client.get("/manager/candidates")
    assert page.status_code == 200
    assert "Lokální kompozice a tisk" in page.text
    assert "Lanczos fallback" in page.text
    assert "Vyrobit master, tisky, ZIP a mockupy" in page.text
    response = client.post(
        f"/manager/candidates/{env['candidate_id']}/compose",
        data={
            "product_id": str(env["product_id"]),
            "text_title": "Quiet Botanical",
            "font_id": "test-sans",
            "text_position": "bottom",
            "text_color": "#2f2a24",
            "background_color": "#f7f2e9",
            "border_color": "#ffffff",
            "border_fraction": "0.035",
            "focal_x": "0.5",
            "focal_y": "0.5",
            "brightness": "1",
            "contrast": "1",
            "color": "1",
            "sharpness": "1",
            "master_width": "600",
            "master_height": "900",
            "print_size_token": "12x18",
            "upscaler_mode": "auto",
            "mockups": "on",
        }, follow_redirects=False)
    assert response.status_code == 303
    assert "bad" not in response.headers["location"]
    assert list((env["folder"] / "04_Delivery").glob("*.zip"))

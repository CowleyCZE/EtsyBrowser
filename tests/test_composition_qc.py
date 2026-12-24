"""Bod 131: QC brána kompozice/upscaleru.

Syntetické černé/bílé/ploché/dlaždicované/platné výstupy a mock
timeoutu/chyby Real-ESRGANu. V režimu auto QC selhání i chyba
vedou na evidovaný Lanczos fallback, explicitní realesrgan jasně
odmítne. Prahy jsou zdrojově relativní, takže legitimní
minimalistický/opakující se/tmavý poster nesmí selhat.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess

import pytest
from PIL import Image, ImageDraw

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


def source_image(size=(256, 384)) -> Image.Image:
    """Barevný, neopakující se syntetický poster."""
    image = Image.new("RGB", size, (240, 235, 220))
    draw = ImageDraw.Draw(image)
    for index in range(24):
        x = (index * 47) % size[0]
        y = (index * 83) % size[1]
        radius = 18 + (index * 13) % 50
        draw.ellipse(
            (x - radius, y - radius, x + radius, y + radius),
            fill=((index * 67) % 220 + 20,
                  (index * 97) % 200 + 30,
                  (index * 41) % 180 + 40))
    draw.rectangle(
        (20, size[1] - 70, size[0] - 20, size[1] - 25),
        fill=(40, 90, 70))
    return image


def tiled_image(source: Image.Image, size=(512, 768)) -> Image.Image:
    """Poškozený výstup: jeden kvadrant opakovaný 2x2."""
    valid = source.resize(size, Image.Resampling.LANCZOS)
    tile = valid.crop((0, 0, size[0] // 2, size[1] // 2))
    result = Image.new("RGB", size)
    for x in (0, size[0] // 2):
        for y in (0, size[1] // 2):
            result.paste(tile, (x, y))
    return result


def verified_diagnostics() -> dict:
    return {
        "verified": True,
        "blockers": [],
        "model": "realesrgan-x4plus",
        "binary_sha256": "a" * 64,
        "model_files": [],
        "license_proof_path": None,
    }


def failure_codes(quality_control: dict) -> set:
    return {item["code"] for item in quality_control["failures"]}


# ---------------------------------------------------------------------------
# Samotná QC: metriky, selhání, falešná pozitiva
# ---------------------------------------------------------------------------

def test_qc_platny_upscale_projde_a_metriky_jsou_json():
    source = source_image()
    output = source.resize((512, 768), Image.Resampling.LANCZOS)
    qc = composition.quality_control_upscale(
        source, output, expected_size=(512, 768))
    assert qc["passed"] is True
    assert qc["status"] == "pass"
    assert qc["failures"] == []
    assert qc["source_size"] == [256, 384]
    assert qc["output_size"] == [512, 768]
    assert qc["expected_size"] == [512, 768]
    assert qc["comparison"]["mean_abs_color_error"] < 5
    assert qc["comparison"]["color_variance_ratio"] == pytest.approx(
        1.0, abs=0.05)
    assert qc["comparison"]["tiling"]["suspected"] is False
    assert qc["thresholds"]["mean_abs_color_error_max"] == 40.0
    json.dumps(qc)  # metriky musí jít uložit do composition JSON


@pytest.mark.parametrize("color,code", [
    ((0, 0, 0), "near_black"),
    ((255, 255, 255), "near_white"),
    ((150, 140, 120), "empty_or_flat"),
])
def test_qc_cerny_bily_a_plochy_vystup_selze(color, code):
    source = source_image()
    output = Image.new("RGB", (512, 768), color)
    qc = composition.quality_control_upscale(
        source, output, expected_size=(512, 768))
    assert qc["passed"] is False
    assert qc["status"] == "fail"
    codes = failure_codes(qc)
    assert code in codes
    assert "empty_or_flat" in codes
    assert "color_variance_loss" in codes
    # Plochý výstup se nehlásí navíc jako dlaždicování.
    assert "suspected_tiling" not in codes
    assert qc["output"]["color_std"] == 0
    assert qc["comparison"]["color_variance_ratio"] == 0


def test_qc_dlazdicovany_vystup_selze():
    source = source_image()
    qc = composition.quality_control_upscale(
        source, tiled_image(source), expected_size=(512, 768))
    assert qc["passed"] is False
    assert "suspected_tiling" in failure_codes(qc)
    tiling = qc["comparison"]["tiling"]
    assert tiling["suspected"] is True
    assert tiling["output_shift_mad"] <= 4.0
    assert tiling["source_shift_mad"] >= 16.0
    assert tiling["mad_ratio"] <= 0.25
    assert tiling["shift"] is not None


def test_qc_hruba_barevna_odchylka_a_rozmery_selzou():
    source = source_image()
    valid = source.resize((512, 768), Image.Resampling.LANCZOS)
    inverted = Image.eval(valid, lambda value: 255 - value)
    qc = composition.quality_control_upscale(
        source, inverted, expected_size=(512, 768))
    assert failure_codes(qc) == {"color_deviation"}
    assert qc["comparison"]["mean_abs_color_error"] > 40

    qc = composition.quality_control_upscale(
        source, valid.resize((400, 768)), expected_size=(512, 768))
    assert "dimensions" in failure_codes(qc)
    assert qc["output_size"] == [400, 768]


def test_qc_legitimni_minimalisticky_vzor_a_tmavy_poster_projdou():
    # Téměř bílý minimalistický poster s tenkou kresbou.
    minimalist = Image.new("RGB", (256, 384), (252, 250, 246))
    draw = ImageDraw.Draw(minimalist)
    draw.line((30, 340, 128, 60), fill=(45, 45, 45), width=5)
    draw.line((128, 60, 226, 340), fill=(45, 45, 45), width=5)
    draw.ellipse((88, 150, 168, 230), outline=(120, 90, 60), width=4)
    qc = composition.quality_control_upscale(
        minimalist,
        minimalist.resize((1024, 1536), Image.Resampling.LANCZOS),
        expected_size=(1024, 1536))
    assert qc["passed"] is True, qc["failures"]
    assert qc["source"]["near_white_fraction"] > 0.9

    # Legitimní opakující se vzor: opakování je už ve zdroji.
    pattern = Image.new("RGB", (256, 256), (240, 240, 230))
    draw = ImageDraw.Draw(pattern)
    for x in range(0, 256, 64):
        for y in range(0, 256, 64):
            draw.ellipse((x + 10, y + 10, x + 54, y + 54),
                         fill=(180, 60, 50))
    qc = composition.quality_control_upscale(
        pattern, pattern.resize((512, 512), Image.Resampling.LANCZOS),
        expected_size=(512, 512))
    assert qc["passed"] is True, qc["failures"]
    assert qc["comparison"]["tiling"]["suspected"] is False

    # Téměř černý noční poster: černá je už ve zdroji.
    night = Image.new("RGB", (256, 384), (5, 6, 12))
    ImageDraw.Draw(night).ellipse((170, 40, 220, 90),
                                  fill=(235, 230, 200))
    qc = composition.quality_control_upscale(
        night, night.resize((512, 768), Image.Resampling.LANCZOS),
        expected_size=(512, 768))
    assert qc["passed"] is True, qc["failures"]


# ---------------------------------------------------------------------------
# Režim auto: fallback Lanczos s evidovaným důvodem a QC metrikami
# ---------------------------------------------------------------------------

def _mock_realesrgan(monkeypatch, behaviour):
    calls = []

    def fake_run(image, diagnostics):
        calls.append(image.size)
        return behaviour(image)

    monkeypatch.setattr(composition, "_run_realesrgan", fake_run)
    return calls


def test_auto_cerny_realesrgan_fallback_lanczos(monkeypatch):
    source = source_image()
    calls = _mock_realesrgan(
        monkeypatch,
        lambda image: Image.new(
            "RGB", (image.width * 4, image.height * 4), (0, 0, 0)))
    result, evidence = composition._upscale_image(
        source, (512, 768), requested_mode="auto",
        diagnostics=verified_diagnostics())
    assert calls == [(256, 384)]
    assert result.size == (512, 768)
    assert evidence["method"] == "lanczos"
    assert "ne AI upscale" in evidence["label"]
    assert "QC bránou" in evidence["fallback_reason"]
    assert "near_black" in evidence["fallback_reason"]
    attempt = evidence["real_esrgan_attempt"]
    assert attempt["status"] == "qc_failed"
    assert attempt["quality_control"]["passed"] is False
    assert "near_black" in failure_codes(attempt["quality_control"])
    # Finální Lanczos artwork QC prošel a není černý.
    assert evidence["quality_control"]["passed"] is True
    assert evidence["quality_control"]["output"]["luminance_mean"] > 50
    json.dumps(evidence)


def test_auto_dlazdicovany_realesrgan_fallback_lanczos(monkeypatch):
    source = source_image()
    _mock_realesrgan(
        monkeypatch,
        lambda image: tiled_image(
            image, (image.width * 4, image.height * 4)))
    _result, evidence = composition._upscale_image(
        source, (512, 768), requested_mode="auto",
        diagnostics=verified_diagnostics())
    assert evidence["method"] == "lanczos"
    assert "suspected_tiling" in evidence["fallback_reason"]
    attempt_qc = evidence["real_esrgan_attempt"]["quality_control"]
    assert "suspected_tiling" in failure_codes(attempt_qc)
    assert evidence["quality_control"]["passed"] is True


@pytest.mark.parametrize("error", [
    RuntimeError("Real-ESRGAN překročil timeout 900 s."),
    subprocess.TimeoutExpired(cmd=["realesrgan"], timeout=900),
    OSError("binárka Real-ESRGAN zmizela"),
])
def test_auto_timeout_a_chyba_realesrgan_fallback_lanczos(
        monkeypatch, error):
    source = source_image()

    def explode(image):
        raise error

    _mock_realesrgan(monkeypatch, explode)
    result, evidence = composition._upscale_image(
        source, (512, 768), requested_mode="auto",
        diagnostics=verified_diagnostics())
    assert result.size == (512, 768)
    assert evidence["method"] == "lanczos"
    assert type(error).__name__ in evidence["fallback_reason"]
    attempt = evidence["real_esrgan_attempt"]
    assert attempt["status"] == "error"
    assert attempt["error_type"] == type(error).__name__
    assert attempt["quality_control"] is None
    assert evidence["quality_control"]["passed"] is True


def test_auto_a_explicitni_platny_realesrgan_bez_fallbacku(monkeypatch):
    source = source_image()
    _mock_realesrgan(
        monkeypatch,
        lambda image: image.resize(
            (image.width * 4, image.height * 4),
            Image.Resampling.LANCZOS))
    for mode in ("auto", "realesrgan"):
        result, evidence = composition._upscale_image(
            source, (512, 768), requested_mode=mode,
            diagnostics=verified_diagnostics())
        assert result.size == (512, 768)
        assert evidence["method"] == "realesrgan"
        assert evidence["fallback_reason"] is None
        assert evidence["real_esrgan_attempt"] is None
        assert evidence["quality_control"]["passed"] is True


# ---------------------------------------------------------------------------
# Explicitní realesrgan: QC/timeout jasně odmítne, žádný fallback
# ---------------------------------------------------------------------------

def test_explicitni_realesrgan_qc_selhani_odmitne_bez_fallbacku(
        monkeypatch):
    source = source_image()
    _mock_realesrgan(
        monkeypatch,
        lambda image: Image.new(
            "RGB", (image.width * 4, image.height * 4), (0, 0, 0)))

    def forbidden_fallback(*args, **kwargs):
        raise AssertionError("Lanczos fallback se nesmí použít.")

    monkeypatch.setattr(
        composition, "_lanczos_upscale", forbidden_fallback)
    with pytest.raises(RuntimeError, match="explicitním režimu") as exc:
        composition._upscale_image(
            source, (512, 768), requested_mode="realesrgan",
            diagnostics=verified_diagnostics())
    message = str(exc.value)
    assert "QC bránou" in message
    assert "near_black" in message
    assert "nepoužije" in message


@pytest.mark.parametrize("error", [
    RuntimeError("Real-ESRGAN překročil timeout 900 s."),
    subprocess.TimeoutExpired(cmd=["realesrgan"], timeout=900),
])
def test_explicitni_realesrgan_timeout_odmitne_bez_fallbacku(
        monkeypatch, error):
    source = source_image()

    def explode(image):
        raise error

    _mock_realesrgan(monkeypatch, explode)
    monkeypatch.setattr(
        composition, "_lanczos_upscale",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Lanczos fallback se nesmí použít.")))
    with pytest.raises(RuntimeError, match="explicitním režimu") as exc:
        composition._upscale_image(
            source, (512, 768), requested_mode="realesrgan",
            diagnostics=verified_diagnostics())
    assert "timeout" in str(exc.value).lower()
    assert "nepoužije" in str(exc.value)


def test_explicitni_lanczos_a_bez_zvetseni_maji_qc():
    source = source_image()
    _result, evidence = composition._upscale_image(
        source, (512, 768), requested_mode="lanczos",
        diagnostics=verified_diagnostics())
    assert evidence["method"] == "lanczos"
    assert evidence["fallback_reason"] is None
    assert evidence["quality_control"]["passed"] is True

    _result, evidence = composition._upscale_image(
        source, source.size, requested_mode="auto",
        diagnostics=verified_diagnostics())
    assert evidence["method"] == "none"
    assert evidence["quality_control"]["passed"] is True


# ---------------------------------------------------------------------------
# Integrace: QC v composition JSON, top-level odpovědi i na disku
# ---------------------------------------------------------------------------

def _metadata_for(image: bytes) -> dict:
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
    folder = tmp_path / "Singles" / "SP-261224-01-S_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    buffer = io.BytesIO()
    source_image((128, 192)).save(buffer, format="PNG")
    image = buffer.getvalue()
    candidate_path = folder / "candidate.png"
    candidate_path.write_bytes(image)
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, name, product_folder_path) "
        "VALUES ('SP-261224-01-S', 'QC Test', ?)",
        (str(folder),)).lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, title, description, price, "
        "currency, files_uploaded) VALUES (?, 'QC Test', ?, "
        "7.9, 'EUR', 1)",
        (product_id, "Popis. " + generation_evidence.AI_DISCLOSURE))
    conn.commit()
    recorded = generation_evidence.record_generation_candidate(
        conn, metadata=_metadata_for(image),
        candidate_path=str(candidate_path), product_id=product_id,
        original_prompt="botanical poster", checks=PASS_CHECKS,
        idempotency_key="composition-qc-candidate")
    generation_evidence.select_candidate(
        conn, recorded["candidate_id"], note="Majitel vybral kandidáta.",
        edits_note="QC brána bodu 131")
    yield {
        "tmp": tmp_path,
        "folder": folder,
        "conn": conn,
        "product_id": product_id,
        "candidate_id": recorded["candidate_id"],
        "registry": tmp_path / "font_registry.json",
    }
    conn.close()


def _black_realesrgan_config(env) -> dict:
    """Ověřený falešný Real-ESRGAN, který vrací černý 4x výstup."""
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
        "    Image.new('RGB', (image.width * 4, image.height * 4),"
        " (0, 0, 0)).save(out)\n",
        encoding="utf-8")
    binary.chmod(0o755)
    expected = {}
    for suffix in (".param", ".bin"):
        path = models / f"realesrgan-x4plus{suffix}"
        path.write_bytes(f"model{suffix}".encode())
        expected[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    proof = tools / "LICENSE.txt"
    proof.write_text("BSD-3-Clause\n", encoding="utf-8")
    return {"image": {
        "upscaler": "auto",
        "upscaler_model": "realesrgan-x4plus",
        "upscaler_path": str(binary),
        "upscaler_expected_sha256": expected,
        "upscaler_license_proof_path": str(proof),
        "upscaler_timeout": 30,
    }}


def test_kompozice_auto_qc_fallback_ulozi_qc_do_json_a_odpovedi(env):
    config = _black_realesrgan_config(env)
    options = {
        "master_width": 600,
        "master_height": 900,
        "print_size_tokens": ["12x18"],
        "upscaler_mode": "auto",
        "mockups": False,
    }
    plan = composition.plan_composition(
        env["conn"], env["candidate_id"], options, image_config=config,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    assert plan["ready"], plan["blockers"]
    assert plan["quality_control"]["enabled"] is True
    assert plan["quality_control"]["on_real_esrgan_failure"] == \
        "lanczos_fallback"
    explicit_plan = composition.plan_composition(
        env["conn"], env["candidate_id"],
        {**options, "upscaler_mode": "realesrgan"},
        image_config=config, allowed_roots=[env["tmp"]],
        registry_path=env["registry"])
    assert explicit_plan["quality_control"][
        "on_real_esrgan_failure"] == "reject"

    result = composition.compose_candidate(
        env["conn"], env["candidate_id"], options, image_config=config,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    comp = result["composition"]
    assert comp["upscaler"]["method"] == "lanczos"
    assert "near_black" in comp["upscaler"]["fallback_reason"]
    attempt_qc = comp["upscaler"]["real_esrgan_attempt"][
        "quality_control"]
    assert attempt_qc["passed"] is False
    assert "near_black" in failure_codes(attempt_qc)
    # QC finálního artworku je v upscaleru, v composition i top-level.
    assert comp["upscaler"]["quality_control"]["passed"] is True
    assert comp["quality_control"] == comp["upscaler"]["quality_control"]
    assert result["quality_control"] == comp["quality_control"]
    assert comp["checks"]["quality_control_status"] == "pass"
    assert comp["checks"]["quality_control_passed"] is True
    assert result["evidence"]["complete"] is True, \
        result["evidence"]["blockers"]

    metadata = json.loads((
        env["folder"] / "03_Metadata"
        / f"composition-candidate-{env['candidate_id']}.json"
    ).read_text(encoding="utf-8"))
    assert metadata["quality_control"]["passed"] is True
    assert metadata["upscaler"]["real_esrgan_attempt"][
        "status"] == "qc_failed"

    again = composition.compose_candidate(
        env["conn"], env["candidate_id"], options, image_config=config,
        allowed_roots=[env["tmp"]], registry_path=env["registry"])
    assert again["idempotent"] is True
    assert again["quality_control"]["passed"] is True


def test_kompozice_explicitni_realesrgan_cerny_vystup_odmitne(env):
    config = _black_realesrgan_config(env)
    with pytest.raises(RuntimeError, match="explicitním režimu"):
        composition.compose_candidate(
            env["conn"], env["candidate_id"], {
                "master_width": 600,
                "master_height": 900,
                "print_size_tokens": ["12x18"],
                "upscaler_mode": "realesrgan",
                "mockups": False,
            }, image_config=config, allowed_roots=[env["tmp"]],
            registry_path=env["registry"])
    # Žádný master ani delivery se při odmítnutí nevyrobil.
    assert not list((env["folder"] / "00_Masters").glob("*.png")) \
        if (env["folder"] / "00_Masters").exists() else True
    assert not list((env["folder"] / "04_Delivery").glob("*.zip")) \
        if (env["folder"] / "04_Delivery").exists() else True

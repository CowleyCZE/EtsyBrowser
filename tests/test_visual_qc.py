"""Bod 140: vizuální QC kandidátů (manager/visual_qc.py).

Syntetické obrázky přes Pillow: hash/duplicita, ostrý vs. rozmazaný,
černý/prázdný, zakázaný termín v názvu i v OCR (mock runner), chybějící
OCR = unknown (nikdy pass), ranking a provenance. Tesseract se v testech
nikdy nevolá doopravdy — buď se mockuje runner, nebo shutil.which.
"""

from __future__ import annotations

import json
import random
import subprocess

import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from manager import visual_qc

_GOOD_CACHE: dict = {}


def good_image(size=(800, 1000)) -> Image.Image:
    """Barevný, ostrý, kontrastní syntetický poster bez textu."""
    if size in _GOOD_CACHE:
        return _GOOD_CACHE[size].copy()
    if min(size) < 200:
        image = good_image().resize(size)
        _GOOD_CACHE[size] = image
        return image.copy()
    image = Image.new("RGB", size, (240, 235, 220))
    draw = ImageDraw.Draw(image)
    rng = random.Random(7)
    for index in range(120):
        x = rng.randrange(size[0] - 120)
        y = rng.randrange(size[1] - 120)
        w = rng.randrange(30, 140)
        h = rng.randrange(30, 140)
        color = tuple(rng.randrange(20, 235) for _ in range(3))
        shape = draw.ellipse if index % 2 else draw.rectangle
        shape([x, y, x + w, y + h], fill=color, outline=(20, 20, 20), width=3)
    for _ in range(40):
        draw.line([rng.randrange(size[0]), 0, rng.randrange(size[0]), size[1]],
                  fill=(30, 30, 90), width=2)
    _GOOD_CACHE[size] = image
    return image.copy()


def save(tmp_path, name, image):
    path = tmp_path / name
    image.save(path)
    return path


def empty_ocr(path, timeout):
    return {"text": "", "confidence": None}


def text_ocr(text, confidence=92.0):
    def runner(path, timeout):
        return {"text": text, "confidence": confidence}
    return runner


@pytest.fixture()
def no_tesseract(monkeypatch):
    monkeypatch.setattr(visual_qc.shutil, "which", lambda name: None)


# ---------------------------------------------------------------------------
# Diagnostika
# ---------------------------------------------------------------------------

def test_diagnostics_without_tesseract_is_unknown_not_pass(no_tesseract):
    result = visual_qc.diagnostics()
    assert result["pillow"]["available"] is True
    assert result["pillow"]["version"]
    assert result["tesseract"] == {
        "available": False, "path": None, "version": None}
    assert result["ocr"]["available"] is False
    assert result["ocr"]["status"] == "unknown"
    assert "text" in result["supported_checks"]
    assert "watermark" in result["supported_checks"]


def test_diagnostics_with_tesseract_uses_injected_version_runner(monkeypatch):
    monkeypatch.setattr(visual_qc.shutil, "which",
                        lambda name: "/usr/bin/tesseract")
    calls = []

    def version_runner(cmd, timeout):
        calls.append((cmd, timeout))
        return "tesseract 5.3.4\n leptonica-1.82.0\n"

    result = visual_qc.diagnostics(version_runner=version_runner)
    assert result["tesseract"]["available"] is True
    assert result["tesseract"]["version"] == "tesseract 5.3.4"
    assert result["ocr"]["status"] == "available"
    assert calls == [(["/usr/bin/tesseract", "--version"], 5.0)]


# ---------------------------------------------------------------------------
# Hash, vzdálenost, duplicity, podobnost
# ---------------------------------------------------------------------------

def test_perceptual_hash_stable_and_resize_tolerant(tmp_path):
    path = save(tmp_path, "good.png", good_image())
    resized = save(tmp_path, "small.png", good_image().resize((200, 250)))
    dhash = visual_qc.perceptual_hash(path)
    assert dhash == visual_qc.perceptual_hash(good_image())
    assert len(dhash) == 16  # 64 bitů hex
    assert visual_qc.hamming_distance(
        dhash, visual_qc.perceptual_hash(resized)) <= 5
    ahash = visual_qc.perceptual_hash(path, method="ahash")
    assert len(ahash) == 16 and ahash != dhash
    with pytest.raises(ValueError):
        visual_qc.perceptual_hash(path, method="phash")


def test_hamming_distance_and_length_guard():
    assert visual_qc.hamming_distance("00", "00") == 0
    assert visual_qc.hamming_distance("00", "ff") == 8
    assert visual_qc.hamming_distance("0f", "f0") == 8
    with pytest.raises(ValueError):
        visual_qc.hamming_distance("00", "0000")
    with pytest.raises(ValueError):
        visual_qc.hamming_distance("zz", "00")


def test_find_duplicates_pairs(tmp_path):
    good = save(tmp_path, "good.png", good_image())
    copy = save(tmp_path, "copy.png", good_image().resize((400, 500)))
    inverted = save(tmp_path, "inv.png",
                    Image.eval(good_image(), lambda value: 255 - value))
    pairs = visual_qc.find_duplicates([
        {"id": "a", "path": good},
        {"id": "b", "path": copy},
        {"id": "c", "path": inverted},
        {"id": "bez-hashe"},
    ], threshold=10)
    assert [(pair["a"], pair["b"]) for pair in pairs] == [("a", "b")]
    assert pairs[0]["distance"] <= 10
    assert pairs[0]["similarity"] > 0.8
    # Dvojice (id, hash) a holý hash také fungují.
    digest = visual_qc.perceptual_hash(good)
    assert visual_qc.find_duplicates([("x", digest), ("y", digest)]) == [
        {"a": "x", "b": "y", "distance": 0, "similarity": 1.0}]


def test_similarity_to_references(tmp_path):
    good = save(tmp_path, "good.png", good_image())
    digest = visual_qc.perceptual_hash(good)
    duplicate = visual_qc.similarity_to_references(good, [digest])
    assert duplicate["status"] == "duplicate"
    assert duplicate["is_duplicate"] is True
    assert duplicate["closest_distance"] == 0

    inverted = Image.eval(good_image(), lambda value: 255 - value)
    distinct = visual_qc.similarity_to_references(
        good, [{"id": "ref-1", "hash": visual_qc.perceptual_hash(inverted)}])
    assert distinct["status"] == "distinct"
    assert distinct["is_duplicate"] is False
    assert distinct["closest_reference"] == "ref-1"

    unknown = visual_qc.similarity_to_references(good, [])
    assert unknown["status"] == "unknown"
    assert unknown["similarity"] is None
    assert unknown["is_duplicate"] is False


# ---------------------------------------------------------------------------
# Analýza: kvalita obrazu
# ---------------------------------------------------------------------------

def test_sharp_image_passes_with_empty_ocr(tmp_path):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(
        path, forbidden_terms=["Nike", "Disney"], ocr_runner=empty_ocr)
    assert result["status"] == "pass"
    assert result["score"] >= 90
    assert result["metrics"]["width"] == 800
    assert result["metrics"]["height"] == 1000
    assert result["checks"]["sharpness"]["status"] == "pass"
    assert result["checks"]["text"]["status"] == "pass"
    assert result["checks"]["forbidden_terms"]["status"] == "pass"
    # Bez referencí se podobnost netvrdí, jen se nekontrolovala.
    assert result["checks"]["similarity"]["status"] == "unknown"
    assert result["checks"]["similarity"]["applicable"] is False
    assert result["perceptual_hash"] == visual_qc.perceptual_hash(path)
    json.dumps(result)  # celý výsledek je JSON-serializovatelný


def test_blurred_image_scores_lower_and_warns(tmp_path):
    sharp = save(tmp_path, "sharp.png", good_image())
    blurred = save(tmp_path, "blurred.png",
                   good_image().filter(ImageFilter.GaussianBlur(4)))
    sharp_result = visual_qc.analyze_image(sharp, ocr_runner=empty_ocr)
    blurred_result = visual_qc.analyze_image(blurred, ocr_runner=empty_ocr)
    assert (blurred_result["metrics"]["sharpness_laplacian_variance"]
            < sharp_result["metrics"]["sharpness_laplacian_variance"] / 10)
    assert blurred_result["checks"]["sharpness"]["status"] == "warn"
    assert blurred_result["status"] == "warn"
    assert blurred_result["score"] < sharp_result["score"]


@pytest.mark.parametrize("color", [(0, 0, 0), (255, 255, 255), (128, 128, 128)])
def test_blank_black_white_images_fail(tmp_path, color):
    path = save(tmp_path, "blank.png", Image.new("RGB", (800, 1000), color))
    result = visual_qc.analyze_image(path, ocr_runner=empty_ocr)
    assert result["status"] == "fail"
    assert result["checks"]["blank"]["status"] == "fail"
    assert result["score"] <= 20
    assert any(reason["code"] == "blank_image"
               for reason in result["reasons"])


def test_low_contrast_and_flat_thumbnail_warn(tmp_path):
    image = Image.new("RGB", (800, 1000), (205, 205, 205))
    draw = ImageDraw.Draw(image)
    for index in range(30):
        draw.ellipse([index * 20, index * 25, index * 20 + 150,
                      index * 25 + 150],
                     fill=(195, 195, 195), outline=(215, 215, 215), width=4)
    path = save(tmp_path, "lowcon.png", image)
    result = visual_qc.analyze_image(path, ocr_runner=empty_ocr)
    assert result["checks"]["contrast"]["status"] == "warn"
    assert result["checks"]["thumbnail"]["status"] == "warn"
    assert result["status"] in ("warn", "fail")


def test_blocky_artifact_heuristic_warns_only(tmp_path):
    rng = random.Random(3)
    image = Image.new("RGB", (512, 512))
    pixels = image.load()
    blocks = {(bx, by): tuple(rng.randrange(256) for _ in range(3))
              for bx in range(64) for by in range(64)}
    for y in range(512):
        for x in range(512):
            base = blocks[(x // 8, y // 8)]
            pixels[x, y] = tuple(
                max(0, min(255, channel + rng.randrange(-3, 4)))
                for channel in base)
    path = save(tmp_path, "blocky.png", image)
    result = visual_qc.analyze_image(path, ocr_runner=empty_ocr)
    assert result["metrics"]["blockiness_ratio"] > 1.8
    assert result["checks"]["artifacts"]["status"] == "warn"
    assert result["status"] == "warn"  # heuristika sama nikdy fail


def test_small_dimensions_and_unreadable_file(tmp_path):
    tiny = save(tmp_path, "tiny.png", good_image((64, 80)))
    result = visual_qc.analyze_image(tiny, ocr_runner=empty_ocr)
    assert result["checks"]["dimensions"]["status"] == "fail"
    assert result["status"] == "fail"

    broken = tmp_path / "broken.png"
    broken.write_text("tohle není obrázek", encoding="utf-8")
    result = visual_qc.analyze_image(broken, ocr_runner=empty_ocr)
    assert result["status"] == "fail"
    assert result["score"] == 0
    assert result["reasons"][0]["code"] == "unreadable_image"

    missing = visual_qc.analyze_image(tmp_path / "neni.png",
                                      ocr_runner=empty_ocr)
    assert missing["status"] == "fail" and missing["score"] == 0


# ---------------------------------------------------------------------------
# OCR a zakázané termíny
# ---------------------------------------------------------------------------

def test_missing_ocr_is_unknown_never_pass(tmp_path, no_tesseract):
    # I obrázek se syntetickým textem nesmí bez OCR projít textovou kontrolou.
    image = good_image()
    draw = ImageDraw.Draw(image)
    draw.rectangle([100, 400, 700, 600], fill=(255, 255, 255))
    draw.text((150, 460), "SALE NOW", fill=(0, 0, 0),
              font=ImageFont.load_default(size=80))
    path = save(tmp_path, "sale.png", image)
    result = visual_qc.analyze_image(path, forbidden_terms=["Nike"])
    assert result["checks"]["text"]["status"] == "unknown"
    assert result["checks"]["watermark"]["status"] == "unknown"
    assert result["checks"]["forbidden_terms"]["status"] == "unknown"
    assert result["status"] == "unknown"
    assert result["ocr"]["available"] is False
    assert result["ocr"]["error"] == "tesseract_not_found"
    assert result["diagnostics"]["tesseract_available"] is False


def test_missing_ocr_can_be_nonblocking_only_explicitly(tmp_path, no_tesseract):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(path, require_ocr=False)
    # Textová kontrola zůstává poctivě unknown, jen neblokuje celek.
    assert result["checks"]["text"]["status"] == "unknown"
    assert result["checks"]["text"]["applicable"] is False
    assert result["status"] == "pass"


def test_ocr_failure_and_timeout_are_unknown(tmp_path):
    path = save(tmp_path, "poster.png", good_image())

    def broken_runner(path_, timeout):
        raise RuntimeError("tesseract spadl")

    result = visual_qc.analyze_image(path, ocr_runner=broken_runner)
    assert result["checks"]["text"]["status"] == "unknown"
    assert result["status"] == "unknown"
    assert "ocr_error" in result["ocr"]["error"]

    def timeout_runner(path_, timeout):
        raise subprocess.TimeoutExpired(cmd="tesseract", timeout=timeout)

    result = visual_qc.analyze_image(path, ocr_runner=timeout_runner)
    assert result["checks"]["text"]["status"] == "unknown"
    assert result["ocr"]["error"] == "ocr_timeout"


def test_ocr_text_detected_warns_with_confidence(tmp_path):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(
        path, ocr_runner=text_ocr("Dream big little one", confidence=88.5))
    assert result["checks"]["text"]["status"] == "warn"
    assert result["checks"]["watermark"]["status"] == "warn"
    assert result["status"] == "warn"
    assert result["ocr"]["text"] == "Dream big little one"
    assert result["ocr"]["confidence"] == 88.5

    allowed = visual_qc.analyze_image(
        path, ocr_runner=text_ocr("Dream big"), allow_text=True)
    assert allowed["checks"]["text"]["status"] == "pass"
    assert allowed["status"] == "pass"


def test_forbidden_term_in_filename_fails_even_without_ocr(
        tmp_path, no_tesseract):
    path = save(tmp_path, "nike_poster_final.png", good_image())
    result = visual_qc.analyze_image(path, forbidden_terms=["Nike"])
    assert result["status"] == "fail"
    assert result["checks"]["forbidden_terms"]["status"] == "fail"
    assert result["forbidden_matches"] == [
        {"term": "Nike", "source": "filename"}]
    assert result["score"] <= 30
    # Textová kontrola přesto zůstává unknown, ne pass.
    assert result["checks"]["text"]["status"] == "unknown"


def test_forbidden_term_in_ocr_text_fails(tmp_path):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(
        path, forbidden_terms=["Disney", "Mickey Mouse"],
        ocr_runner=text_ocr("Official DISNEY poster"))
    assert result["status"] == "fail"
    assert result["forbidden_matches"] == [
        {"term": "Disney", "source": "ocr_text"}]


def test_forbidden_matching_is_whole_word_and_diacritics_insensitive(tmp_path):
    # "nike" uvnitř jiného slova nesmí matchovat.
    path = save(tmp_path, "anikelodeon_poster.png", good_image())
    result = visual_qc.analyze_image(
        path, forbidden_terms=["Nike"], ocr_runner=empty_ocr)
    assert result["forbidden_matches"] == []
    assert result["checks"]["forbidden_terms"]["status"] == "pass"

    path = save(tmp_path, "poster2.png", good_image())
    result = visual_qc.analyze_image(
        path, forbidden_terms=["Čáp"], ocr_runner=text_ocr("cap na strese"))
    assert result["forbidden_matches"] == [
        {"term": "Čáp", "source": "ocr_text"}]


def test_default_ocr_runner_calls_tesseract_without_shell(tmp_path, monkeypatch):
    """Výchozí runner: subprocess bez shellu, timeout, TSV text+confidence."""
    monkeypatch.setattr(visual_qc.shutil, "which",
                        lambda name: "/usr/bin/tesseract")
    calls = []
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext\n"
        "1\t1\t0\t0\t0\t0\t0\t0\t800\t1000\t-1\t\n"
        "5\t1\t1\t1\t1\t1\t10\t10\t100\t40\t96.5\tHello\n"
        "5\t1\t1\t1\t1\t2\t120\t10\t100\t40\t89.5\tworld\n"
    )

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout=tsv, stderr="")

    monkeypatch.setattr(visual_qc.subprocess, "run", fake_run)
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(path, ocr_timeout=7.5)
    assert result["ocr"]["status"] == "ok"
    assert result["ocr"]["engine"] == "tesseract"
    assert result["ocr"]["text"] == "Hello world"
    assert result["ocr"]["confidence"] == 93.0
    assert result["checks"]["text"]["status"] == "warn"
    cmd, kwargs = calls[0]
    assert cmd[0] == "/usr/bin/tesseract" and cmd[1] == str(path)
    assert kwargs["shell"] is False
    assert kwargs["timeout"] == 7.5


def test_no_forbidden_terms_supplied_is_not_a_pass_claim(tmp_path):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(path, ocr_runner=empty_ocr)
    assert result["checks"]["forbidden_terms"]["status"] == "unknown"
    assert result["checks"]["forbidden_terms"]["applicable"] is False
    assert result["forbidden_terms_count"] == 0


def test_duplicate_reference_fails_distinct_passes(tmp_path):
    path = save(tmp_path, "poster.png", good_image())
    digest = visual_qc.perceptual_hash(path)
    result = visual_qc.analyze_image(
        path, reference_hashes=[{"id": "published-1", "hash": digest}],
        ocr_runner=empty_ocr)
    assert result["checks"]["similarity"]["status"] == "fail"
    assert result["status"] == "fail"
    assert result["similarity"]["closest_reference"] == "published-1"

    inverted = Image.eval(good_image(), lambda value: 255 - value)
    result = visual_qc.analyze_image(
        path,
        reference_hashes=[visual_qc.perceptual_hash(inverted)],
        ocr_runner=empty_ocr)
    assert result["checks"]["similarity"]["status"] == "pass"
    assert result["status"] == "pass"


# ---------------------------------------------------------------------------
# Ranking a provenance
# ---------------------------------------------------------------------------

def precomputed(candidate_id, score, status="pass", digest=None):
    item = {"id": candidate_id, "score": score, "status": status,
            "reasons": [{"code": "ok", "status": status, "message": "x"}]}
    if digest:
        item["perceptual_hash"] = digest
    return item


def test_rank_recommends_clear_pass_winner():
    result = visual_qc.rank_candidates([
        precomputed("b", 80), precomputed("a", 95), precomputed("c", 60, "warn"),
    ])
    assert [entry["id"] for entry in result["ranked"]] == ["a", "b", "c"]
    assert [entry["rank"] for entry in result["ranked"]] == [1, 2, 3]
    assert result["recommended_id"] == "a"
    assert result["needs_owner"] is False
    assert result["decision"] == "recommended"


def test_rank_needs_owner_without_pass_or_lead():
    close = visual_qc.rank_candidates(
        [precomputed("a", 90), precomputed("b", 88)])
    assert close["recommended_id"] is None
    assert close["needs_owner"] is True
    assert close["reasons"][0]["code"] == "lead_too_small"

    no_pass = visual_qc.rank_candidates(
        [precomputed("a", 99, "warn"), precomputed("b", 10, "fail")])
    assert no_pass["needs_owner"] is True
    assert no_pass["reasons"][0]["code"] == "best_not_pass"

    unknown_best = visual_qc.rank_candidates(
        [precomputed("a", 90, "unknown")])
    assert unknown_best["needs_owner"] is True

    empty = visual_qc.rank_candidates([])
    assert empty["ranked"] == [] and empty["needs_owner"] is True


def test_rank_single_pass_candidate_is_recommended():
    result = visual_qc.rank_candidates([precomputed("only", 85)])
    assert result["recommended_id"] == "only"
    assert result["needs_owner"] is False


def test_rank_from_paths_and_duplicate_detection(tmp_path):
    sharp = save(tmp_path, "sharp.png", good_image())
    blurred = save(tmp_path, "blurred.png",
                   good_image().filter(ImageFilter.GaussianBlur(4)))
    result = visual_qc.rank_candidates(
        [{"id": "blurred", "path": blurred}, {"id": "sharp", "path": sharp}],
        ocr_runner=empty_ocr)
    assert result["ranked"][0]["id"] == "sharp"
    assert result["ranked"][0]["status"] == "pass"
    assert result["recommended_id"] == "sharp"

    digest = visual_qc.perceptual_hash(sharp)
    duplicates = visual_qc.rank_candidates([
        precomputed("a", 95, digest=digest),
        precomputed("b", 70, digest=digest),
    ])
    assert duplicates["duplicate_pairs"][0]["distance"] == 0
    assert duplicates["ranked"][0]["duplicate_with"] == ["b"]
    assert duplicates["ranked"][1]["duplicate_with"] == ["a"]


def test_rank_without_ocr_needs_owner(tmp_path, no_tesseract):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.rank_candidates([{"id": "a", "path": path}])
    assert result["ranked"][0]["status"] == "unknown"
    assert result["needs_owner"] is True
    assert result["recommended_id"] is None


def test_provenance_payload_is_json_serializable(tmp_path, no_tesseract):
    path = save(tmp_path, "poster.png", good_image())
    result = visual_qc.analyze_image(path, forbidden_terms=["Nike"])
    payload = visual_qc.provenance_payload(result, "cand-42")
    encoded = json.dumps(payload, ensure_ascii=False)
    decoded = json.loads(encoded)
    assert decoded["candidate_id"] == "cand-42"
    assert decoded["kind"] == "visual_qc"
    assert decoded["status"] == "unknown"
    assert decoded["checks"]["text"]["status"] == "unknown"
    assert decoded["ocr"]["available"] is False
    assert decoded["ocr"]["error"] == "tesseract_not_found"
    assert decoded["perceptual_hash"] == result["perceptual_hash"]
    assert decoded["metrics"]["width"] == 800
    assert decoded["forbidden_terms_count"] == 1
    assert decoded["recorded_at"]

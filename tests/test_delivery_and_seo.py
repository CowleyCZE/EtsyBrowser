"""Testy doru\u010den\u00ed bundlu p\u0159es odkaz (B-4), sad mockup\u016f (B-7, B-9), bundlu (B-8), SEO a archivace SOLO (S-5, S-6)."""

import io
import json
import os

import pytest

pytest.importorskip("numpy")

from automation import super_robot as sr  # noqa: E402

SEO_SAMPLE = """TITLE: Misty Forest Castle Wall Art Printable Digital Download
DESCRIPTION: Moody landscape print. Instant digital download.
TAGS: wall art, printable, forest, castle, misty, moody, landscape, river, decor, digital, download, nature, poster
"""


def _redirect_dirs(monkeypatch, root):
    """P\u0159esm\u011brov\u00e1n\u00ed v\u0161ech pracovn\u00edch slo\u017eek super_robot do do\u010dasn\u00e9 slo\u017eky."""
    queue = root / "in" / "_To_Edit"
    queue.mkdir(parents=True)
    paths = {
        "INPUT_QUEUE_DIR": root / "in", "TO_EDIT_DIR": queue, "SOLO_INPUT_DIR": queue,
        "WAREHOUSE_DIR": root / "w", "SINGLES_DIR": root / "w" / "Singles", "BUNDLES_DIR": root / "w" / "Bundles",
        "ARCHIVE_ROOT_DIR": root / "arch", "TOPICS_PATH": root / "in" / "topics.json",
        "DATA_DIR": root / "d", "SKU_REGISTRY_PATH": root / "d" / "sku.json", "RESEARCH_DIR": root / "r",
    }
    for name, value in paths.items():
        monkeypatch.setattr(sr, name, str(value))
    return queue


# --- B-4: PDF s odkazem a doru\u010den\u00ed p\u0159es odkaz ---

def test_link_pdf_is_wellformed(tmp_path):
    url = "https://drive.google.com/file/d/" + "a" * 100 + "/view?usp=sharing"
    path = tmp_path / "link.pdf"
    sr.write_link_pdf(str(path), "N\u00e1zev (test)", url, notes=("D\u00edky",))
    data = path.read_bytes()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    assert b"/S /URI" in data
    startxref = int(data.split(b"startxref\n")[1].split(b"\n")[0])
    lines = data[startxref:].split(b"\n")
    assert lines[0] == b"xref"
    for number, entry in enumerate(lines[3:9], 1):  # polo\u017eky xref ukazuj\u00ed p\u0159esn\u011b na "N 0 obj"
        assert data[int(entry[:10]):].startswith(f"{number} 0 obj".encode())


def test_link_pdf_rejects_bad_url(tmp_path):
    for bad in ("", "ftp://x", "https://a b"):
        with pytest.raises(ValueError):
            sr.write_link_pdf(str(tmp_path / "x.pdf"), "t", bad)


def _bundle_with_meta(tmp_path, delivery=None):
    product = tmp_path / "SP-1-B_X"
    (product / "03_Metadata").mkdir(parents=True)
    meta = {"sku": "SP-1-B", "title": "t"}
    if delivery:
        meta["delivery"] = delivery
    (product / "03_Metadata" / "listing_data.json").write_text(json.dumps(meta), encoding="utf-8")
    return str(product)


def test_external_delivery_needs_url_and_creates_pdf(tmp_path):
    missing = _bundle_with_meta(tmp_path)
    assert sr.build_external_delivery(missing, "SP-1-B") is None

    other = tmp_path / "other"
    other.mkdir()
    ok = _bundle_with_meta(other, {"download_url": "https://dropbox.example/s/abc?dl=1"})
    files = sr.build_external_delivery(ok, "SP-1-B")
    assert files and files[0].endswith("SP-1-B_Download_Your_Files.pdf") and os.path.getsize(files[0]) > 200

    broken = tmp_path / "broken"
    broken.mkdir()
    bad = _bundle_with_meta(broken, {"download_url": "not a url"})
    assert sr.build_external_delivery(bad, "SP-1-B") is None


def test_prepare_download_archive_zips_everything(tmp_path):
    import zipfile

    product = _bundle_with_meta(tmp_path)
    art = os.path.join(product, "01_Print_Files_Ready", "Art_A")
    os.makedirs(art)
    for name in ("a-1.jpg", "a-2.jpg"):
        with open(os.path.join(art, name), "wb") as f:
            f.write(b"jpg")
    zip_path = sr.prepare_download_archive(product)
    with zipfile.ZipFile(zip_path) as zf:
        assert sorted(zf.namelist()) == [os.path.join("Art_A", "a-1.jpg"), os.path.join("Art_A", "a-2.jpg")] or \
            sorted(zf.namelist()) == ["Art_A/a-1.jpg", "Art_A/a-2.jpg"]


# --- B-7 / B-9: sady mockup\u016f ---

def test_make_mockups_cycles_images_and_reports_failures(tmp_path, monkeypatch):
    seen = []

    def fake_create(art, out_path, category, used=None):
        seen.append(art)
        return not out_path.endswith("02.jpg")

    monkeypatch.setattr(sr, "create_mockup", fake_create)
    done, failed = sr.make_mockups(["a", "b"], [("01", "c"), ("02", "c"), ("03", "c")], str(tmp_path))
    assert (done, failed) == (2, ["02"])
    assert seen == ["a", "b", "a"]  # ka\u017ed\u00fd mockup dal\u0161\u00ed obraz, ne v\u017edy ten sam\u00fd


def test_make_mockups_first_is_overview_with_fallback(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sr, "create_bundle_overview", lambda images, path, caption: calls.append(caption) or False)
    monkeypatch.setattr(sr, "create_mockup", lambda art, out, cat, used=None: True)
    done, failed = sr.make_mockups(["a", "b"], [("01", "c"), ("02", "c")], str(tmp_path), overview_caption="Set of 2")
    assert calls == ["Set of 2"] and (done, failed) == (2, [])  # kol\u00e1\u017e selhala -> b\u011b\u017en\u00fd mockup


def test_bundle_overview_is_created(tmp_path):
    from PIL import Image

    out = tmp_path / "overview.jpg"
    images = [Image.new("RGB", (30, 40), color) for color in ("red", "green", "blue", "white", "black")]
    assert sr.create_bundle_overview(images, str(out), "Set of 5") is True
    with Image.open(out) as img:
        assert img.size == (3000, 2250)


# --- B-8 / sestaven\u00ed bundlu ---

def test_build_bundle_names_art_continuously_and_flags_incomplete(tmp_path, monkeypatch):
    from PIL import Image

    _redirect_dirs(monkeypatch, tmp_path)
    count = {"n": 0}

    def fake_image(prompt, **kwargs):
        count["n"] += 1
        img = None if count["n"] == 2 else Image.new("RGB", (30, 40), "red")
        if kwargs.get("return_metadata"):
            return img, ({"provider": "Pollinations (gen.pollinations.ai)", "model": sr.POLLINATIONS_DEFAULT_MODEL,
         "seed": 1, "prompt": prompt, "generated_at": "2026-12-21T00:00:00+00:00",
         "terms_url": sr.POLLINATIONS_TERMS_URL, "model_license": "Apache 2.0"} if img else None)
        return img

    def fake_print(img, folder, name):
        with open(os.path.join(folder, f"{name}-x.jpg"), "wb") as f:
            f.write(b"j")

    monkeypatch.setattr(sr, "generate_image", fake_image)
    monkeypatch.setattr(sr, "process_high_quality_print", fake_print)
    monkeypatch.setattr(sr, "make_mockups", lambda images, names, d, overview_caption=None: (7, ["02_Bundle_Overview"]))

    path = sr.build_bundle(None, {"bundle_theme": "M\u011bln\u00edk Test"}, ["a", "b", "c"], progress=(0, 100))
    assert "Melnik" in os.path.basename(path)
    masters = sorted(os.listdir(os.path.join(path, "00_Masters")))
    assert [m for m in masters if m.endswith(".png")] == ["Art_A.png", "Art_B.png"]
    assert [m for m in masters if m.endswith(".pollinations.json")] == ["Art_A.pollinations.json", "Art_B.pollinations.json"]  # bez mezery po vynechan\u00e9m obrazu
    meta = json.loads(open(os.path.join(path, "03_Metadata", "listing_data.json"), encoding="utf-8").read())
    assert meta["incomplete"] is True and meta["images_generated"] == 2 and meta["images_planned"] == 3
    assert meta["pricing"]["currency"] == "EUR"
    assert any("Nevznikly mockupy" in w for w in meta["warnings"])
    assert "Set of 2" in meta["title"]


def test_bundle_fallback_seo_uses_theme_and_flags_incomplete(tmp_path, monkeypatch):
    """B-10: bez Groq se tagy odvodí z tématu a produkt se označí jako neúplné SEO."""
    from PIL import Image

    _redirect_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(sr, "generate_image", lambda prompt, **kw: (Image.new("RGB", (30, 40), "red"), {"model": sr.POLLINATIONS_DEFAULT_MODEL, "seed": 1, "prompt": prompt}) if kw.get("return_metadata") else Image.new("RGB", (30, 40), "red"))

    def fake_print(img, folder, name):
        with open(os.path.join(folder, f"{name}-x.jpg"), "wb") as f:
            f.write(b"j")

    monkeypatch.setattr(sr, "process_high_quality_print", fake_print)
    monkeypatch.setattr(sr, "make_mockups", lambda images, names, d, overview_caption=None: (8, []))

    path = sr.build_bundle(None, {"bundle_theme": "Misty Forest Fog", "keywords": ["fog art"]}, ["a", "b", "c"], progress=(0, 100))
    meta = json.loads(open(os.path.join(path, "03_Metadata", "listing_data.json"), encoding="utf-8").read())
    assert meta["seo_generated"] is False
    assert any("SEO nebylo" in w for w in meta["warnings"])
    low = [t.lower() for t in meta["seo_tags"]]
    assert "misty" in low and "forest" in low and "fog art" in low
    assert len(meta["seo_tags"]) >= 5


def test_generate_seo_text_retries_on_error(tmp_path, monkeypatch):
    """B-10: při selhání Groq se SEO dotaz zopakuje."""
    calls = {"n": 0}

    def flaky(client, prompt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return "TITLE: T\nDESCRIPTION: D text.\nTAGS: a, b"

    monkeypatch.setattr(sr, "groq_complete", flaky)
    seo = sr.generate_seo_text(object(), {"bundle_theme": "X", "recommended_image_count": 2}, str(tmp_path))
    assert calls["n"] == 2 and seo["title"] == "T" and seo["tags"] == ["a", "b"]


def test_publish_preview_blocks_incomplete_seo(tmp_path):
    """B-10: neúplné SEO je kontrolou připravenosti zablokováno."""
    from gui import products

    meta = {"title": "T", "pricing": {"currency": "EUR", "amount": 5.9}, "seo_tags": ["a"], "seo_generated": False}
    preview = products._publish_preview("bundle", tmp_path, meta)
    assert preview["ready"] is False
    assert any("neúplné SEO" in i for i in preview["issues"])

    meta["seo_generated"] = True
    meta["delivery"] = {"download_url": "https://example.com"}
    assert "neúplné SEO" not in [i for i in products._publish_preview("bundle", tmp_path, meta)["issues"]]


def test_build_bundle_without_images_leaves_no_folder(tmp_path, monkeypatch):
    _redirect_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(sr, "generate_image", lambda prompt, **kw: (None, None) if kw.get("return_metadata") else None)
    assert sr.build_bundle(None, {"bundle_theme": "X"}, ["a", "b"]) is None
    assert not os.path.isdir(sr.BUNDLES_DIR) or os.listdir(sr.BUNDLES_DIR) == []


# --- S-5 / S-6: SOLO ---

@pytest.fixture
def solo(tmp_path, monkeypatch):
    from PIL import Image

    queue = _redirect_dirs(monkeypatch, tmp_path)
    Image.new("RGB", (1600, 2000), "blue").save(queue / "Melnik.png")
    monkeypatch.setattr(sr, "make_mockups", lambda *a, **k: (8, []))
    return queue


def test_solo_uses_topic_for_seo_and_archives_source(solo, tmp_path, monkeypatch):
    sr.save_topics({"Melnik.png": "castle, river"})
    prompts = []
    monkeypatch.setattr(sr, "GROQ_API_KEY", "x")
    monkeypatch.setattr(sr, "make_groq_client", lambda: object())
    monkeypatch.setattr(sr, "groq_complete", lambda client, prompt: prompts.append(prompt) or SEO_SAMPLE)
    monkeypatch.setattr(sr, "process_high_quality_print", lambda *a, **k: None)

    assert sr.run_solo_mode(interactive=False) == {"ok": 1, "failed": 0}
    assert "castle, river" in prompts[0] and "Melnik" in prompts[0]

    product = next((tmp_path / "w" / "Singles").iterdir())
    meta = json.loads((product / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    assert meta["title"].startswith("Misty Forest") and len(meta["seo_tags"]) == 13
    assert "Instant digital download" in meta["description_generated"] and meta["seo_generated"] is True
    assert meta["pricing"]["currency"] == "EUR"

    assert not (solo / "Melnik.png").exists()  # S-6: zdroj p\u0159esunut do archivu
    assert list((tmp_path / "arch").rglob("Melnik.png"))
    assert sr.load_topics() == {}  # t\u00e9ma se spot\u0159ebovalo
    assert sr.run_solo_mode(interactive=False) == {"ok": 0, "failed": 0}  # podruh\u00e9 se nic nezpracuje (\u017e\u00e1dn\u00e9 duplicity)
    assert len(list((tmp_path / "w" / "Singles").iterdir())) == 1


def test_solo_reports_step_progress(solo, monkeypatch):
    """S-8: průběh SOLO se hlásí i po krocích (tisky, mockupy, metadata), ne jen po souborech."""
    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    monkeypatch.setattr(sr, "process_high_quality_print", lambda *a, **k: None)
    seen = []
    monkeypatch.setattr(sr, "report", lambda pct, msg: seen.append((pct, msg)))

    assert sr.run_solo_mode(interactive=False) == {"ok": 1, "failed": 0}
    msgs = " | ".join(m for _p, m in seen)
    assert "tiskové soubory" in msgs and "mockupy" in msgs and "metadata a SEO" in msgs
    pcts = [p for p, _ in seen]
    assert pcts == sorted(pcts) and seen[-1][0] == 100


def test_solo_without_groq_falls_back_to_generic_seo(solo, tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    monkeypatch.setattr(sr, "process_high_quality_print", lambda *a, **k: None)
    assert sr.run_solo_mode(interactive=False) == {"ok": 1, "failed": 0}
    product = next((tmp_path / "w" / "Singles").iterdir())
    meta = json.loads((product / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    assert meta["title"].startswith("Melnik Wall Art") and meta["seo_generated"] is False


def test_solo_failure_keeps_source_and_removes_product(solo, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tisk selhal")

    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    monkeypatch.setattr(sr, "process_high_quality_print", boom)
    assert sr.run_solo_mode(interactive=False) == {"ok": 0, "failed": 1}
    assert (solo / "Melnik.png").exists()  # zdroj z\u016fst\u00e1v ve front\u011b pro dal\u0161\u00ed pokus
    assert list((tmp_path / "w" / "Singles").iterdir()) == []


def test_archive_queue_file_flattens_subfolders(tmp_path, monkeypatch):
    queue = _redirect_dirs(monkeypatch, tmp_path)
    (queue / "Batch_1").mkdir()
    (queue / "Batch_1" / "a.png").write_bytes(b"x")
    dst = sr.archive_queue_file("Batch_1/a.png")
    assert os.path.basename(dst) == "Batch_1__a.png" and os.path.isfile(dst)
    assert not (queue / "Batch_1" / "a.png").exists()
    sr._remove_empty_queue_dirs()
    assert not (queue / "Batch_1").exists()


def test_archive_old_files_moves_batch_subfolders(tmp_path, monkeypatch):
    """S-1: archivace fronty bere i podslozky Batch_* (jako je zobrazuje fronta v GUI)."""
    from PIL import Image

    queue = _redirect_dirs(monkeypatch, tmp_path)
    (queue / "Batch_7").mkdir()
    Image.new("RGB", (10, 10), "red").save(queue / "Batch_7" / "obrazek.png")
    (queue / "Batch_7" / "tema.txt").write_text("hrad", encoding="utf-8")
    sr.save_topics({"Batch_7/obrazek.png": "hrad, modra"})

    sr.archive_old_files()

    assert list((tmp_path / "arch").rglob("Batch_7__obrazek.png"))
    assert list((tmp_path / "arch").rglob("Batch_7__tema.txt"))
    assert not (queue / "Batch_7").exists()  # prazdna Batch_* slozka se uklidi
    assert sr.load_topics() == {}
    assert sr.run_solo_mode(interactive=False) == {"ok": 0, "failed": 0}  # uz nic nezbylo k duplicite


def test_solo_respects_exif_orientation(tmp_path, monkeypatch):
    """S-4: fotka z telefonu s EXIF orientaci 6 se do tisku ulozi spravne otocena."""
    from PIL import Image

    queue = _redirect_dirs(monkeypatch, tmp_path)
    img = Image.new("RGB", (2000, 1000), "green")  # nauchte lezici, EXIF rika: otocit o 90°
    exif = img.getexif()
    exif[0x0112] = 6
    img.save(queue / "Telefon.jpg", exif=exif.tobytes())
    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    monkeypatch.setattr(sr, "make_mockups", lambda *a, **k: (8, []))
    seen = []
    monkeypatch.setattr(sr, "process_high_quality_print", lambda im, *a, **k: seen.append(im.size))

    assert sr.run_solo_mode(interactive=False) == {"ok": 1, "failed": 0}
    assert seen == [(1000, 2000)]  # transpose aplikovan

    product = next((tmp_path / "w" / "Singles").iterdir())
    with Image.open(product / "00_Master_Source.png") as master:
        assert master.size == (1000, 2000)


def test_crop_loss_fraction_and_warnings():
    """S-7: podíl ztracené plochy pri orezu a varování nad 30 %."""
    assert sr.crop_loss_fraction((1024, 1024), 12, 12) == 0.0
    assert abs(sr.crop_loss_fraction((1536, 2048), 12, 12) - 0.25) < 0.01
    assert sr.crop_warnings_for((1536, 2048)) == []  # portret 3:4: sada portraitu ztrácí max 25 %
    warnings = sr.crop_warnings_for((3000, 1000))  # extrémne široký zdroj
    assert warnings and any(w.startswith("20x15") for w in warnings) and any(w.startswith("12x12") for w in warnings)


def test_process_high_quality_print_reports_crop_warnings(tmp_path):
    """S-7: tisky hlásí velikosti s orezem >30 % (varování se dostane do warnings produktu)."""
    from PIL import Image

    out = tmp_path / "print"
    out.mkdir()
    img = Image.new("RGB", (3000, 1000), "blue")
    warnings = sr.process_high_quality_print(img, str(out), "X")
    assert warnings and any("20x15" in w for w in warnings)
    assert len(list(out.glob("X-*.jpg"))) == len(sr.LANDSCAPE_SIZES)


def test_solo_stores_crop_warnings_in_listing_data(solo, tmp_path, monkeypatch):
    """S-7: varování orezu z tisku skoncí v listing_data.json (zobrazí se v GUI produktu)."""
    from PIL import Image

    queue = solo
    Image.new("RGB", (3000, 1000), "blue").save(queue / "siroky.png")
    (queue / "Melnik.png").unlink()
    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    monkeypatch.setattr(sr, "make_mockups", lambda *a, **k: (8, []))

    assert sr.run_solo_mode(interactive=False) == {"ok": 1, "failed": 0}
    product = next((tmp_path / "w" / "Singles").iterdir())
    meta = json.loads((product / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    assert any("ořez" in w for w in meta["warnings"])


def test_generate_image_retries_then_succeeds(monkeypatch):
    """B-8: vygenerovani zkusi az 3x (429/5xx/timeout/vadny obrazek), pak uspeje."""
    from PIL import Image

    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    calls = []

    class _Resp:
        headers = {}
        def __init__(self, status_code, content=b""):
            self.status_code, self.content, self.text = status_code, content, ""
        def iter_content(self, chunk_size=1):
            yield self.content

    def fake_get(url, headers=None, params=None, timeout=None, stream=False):
        calls.append(url)
        if len(calls) < 3:
            return _Resp(429)
        return _Resp(200, buf.getvalue())

    monkeypatch.setattr(sr.requests, "get", fake_get)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)  # bez cekani mezi pokusy

    out = sr.generate_image("hrad")
    assert out is not None and out.size == (4, 4)
    assert len(calls) == 3


def test_generate_image_client_error_does_not_retry(monkeypatch):
    """B-8: chyba klienta (401/400) se opakovanim nevyresi - jen 1 pokus."""
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    calls = []

    class _Resp:
        status_code, content, text, headers = 401, b"", "unauthorized", {}

    def fake_get(url, headers=None, params=None, timeout=None, stream=False):
        calls.append(url)
        return _Resp()

    monkeypatch.setattr(sr.requests, "get", fake_get)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)

    assert sr.generate_image("hrad") is None
    assert len(calls) == 1


# --- Groq: vyřazený model, zastavení bez promptů ---

class _FakeGroq:
    def __init__(self, working):
        self.working, self.tried = working, []
        self.chat = type("C", (), {"completions": self})()

    def create(self, messages, model):
        self.tried.append(model)
        if model != self.working:
            raise RuntimeError("Error code: 404 - model_not_found")
        msg = type("M", (), {"content": "ok"})()
        return type("R", (), {"choices": [type("Ch", (), {"message": msg})()]})()


def test_groq_complete_falls_back_when_model_is_gone(monkeypatch):
    monkeypatch.setattr(sr, "GROQ_MODEL", "llama-3.3-70b-versatile")
    client = _FakeGroq(working="qwen/qwen3.6-27b")
    assert sr.groq_complete(client, "hi") == "ok"
    assert client.tried == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "qwen/qwen3.6-27b"]
    assert sr.GROQ_MODEL == "qwen/qwen3.6-27b"  # fungující model se zapamatuje


def test_groq_complete_raises_when_no_model_exists(monkeypatch):
    monkeypatch.setattr(sr, "GROQ_MODEL", "x/y")
    with pytest.raises(RuntimeError):
        sr.groq_complete(_FakeGroq(working="none"), "hi")


def test_generation_stops_without_prompts_and_spends_no_images(tmp_path, monkeypatch):
    _redirect_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(sr, "GROQ_API_KEY", "x")
    monkeypatch.setattr(sr, "make_groq_client", lambda: object())
    monkeypatch.setattr(sr, "groq_complete", lambda c, p: (_ for _ in ()).throw(RuntimeError("404")))
    monkeypatch.setattr(sr, "generate_image", lambda p: pytest.fail("nesmí se generovat obraz"))
    assert sr.run_generation_mode(theme="Boho", interactive=False) is False


# --- GUI ---

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from gui import core, products, tasks  # noqa: E402
from src import jobs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json", log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def test_topics_saved_only_for_queued_files(client, tmp_path, monkeypatch):
    queue_dir = tmp_path / "in" / "_To_Edit"
    queue_dir.mkdir(parents=True)
    (queue_dir / "a.png").write_bytes(b"x")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)

    response = client.post("/generate/topics", follow_redirects=False, data={
        "n": "2", "file_0": "a.png", "topic_0": "  misty   forest ", "file_1": "../evil.png", "topic_1": "x"})
    assert response.status_code == 303
    assert json.loads((tmp_path / "in" / "topics.json").read_text(encoding="utf-8")) == {"a.png": "misty forest"}
    assert tasks.queue_files()[0]["topic"] == "misty forest"
    assert "misty forest" in client.get("/generate").text


def test_bundle_download_url_is_validated_and_saved(client, tmp_path, monkeypatch):
    base = tmp_path / "B"
    meta_dir = base / "SP-1-B_X" / "03_Metadata"
    meta_dir.mkdir(parents=True)
    meta_file = meta_dir / "listing_data.json"
    meta_file.write_text(json.dumps({"sku": "SP-1-B", "title": "t", "pricing": {"currency": "USD", "amount": 9.9}}), encoding="utf-8")
    monkeypatch.setitem(products.KINDS, "bundle", ("Bundle", base))

    assert "Doru\u010den\u00ed bundlu" in client.get("/products/bundle/SP-1-B_X").text
    bad = client.post("/products/bundle/SP-1-B_X/delivery-url", data={"download_url": "ftp://x"}, follow_redirects=False)
    assert bad.status_code == 303 and "kind=bad" in bad.headers["location"]
    good = client.post("/products/bundle/SP-1-B_X/delivery-url", data={"download_url": "https://drive.example/f"}, follow_redirects=False)
    assert good.status_code == 303 and "kind=bad" not in good.headers["location"]
    assert json.loads(meta_file.read_text(encoding="utf-8"))["delivery"]["download_url"] == "https://drive.example/f"

    monkeypatch.setattr(tasks, "prepare_archive_zip", lambda product_dir: "ok")
    started = client.post("/products/bundle/SP-1-B_X/archive-zip", follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")

    saved = client.post("/products/bundle/SP-1-B_X", follow_redirects=False,
                        data={"title": "t", "description": "", "tags": "a", "price": "9,90"})
    assert saved.status_code == 303
    assert json.loads(meta_file.read_text(encoding="utf-8"))["pricing"] == {"currency": "EUR", "amount": 9.9}  # X-1


# --- P3: TEST_ART_PATH fallback (placeholder v images/) ---

def test_ensure_test_art_generates_placeholder(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.delenv("TEST_ART_PATH", raising=False)
    target = tmp_path / "images" / "test_art.png"
    monkeypatch.setattr(sr, "TEST_ART_PATH", str(target))

    path = sr.ensure_test_art()
    assert path == str(target) and os.path.isfile(path)
    with Image.open(path) as img:
        assert img.size == (1536, 2048)
    assert sr.ensure_test_art() == path  # druhé volání nic negeneruje


def test_ensure_test_art_prefers_existing_env_path(tmp_path, monkeypatch):
    env_art = tmp_path / "muj_art.png"
    env_art.write_bytes(b"x")
    monkeypatch.setenv("TEST_ART_PATH", str(env_art))
    monkeypatch.setattr(sr, "TEST_ART_PATH", str(tmp_path / "images" / "test_art.png"))

    assert sr.ensure_test_art() == str(env_art)
    assert not (tmp_path / "images" / "test_art.png").exists()


# --- P2: oddělení logiky od CLI (automate_folder_processing, create_mockup_for_image) ---

def test_automate_folder_processing_returns_counts(tmp_path, monkeypatch):
    from PIL import Image

    queue = _redirect_dirs(monkeypatch, tmp_path)
    batch = queue / "Batch_1"
    batch.mkdir()
    Image.new("RGB", (100, 100), "red").save(batch / "Art.png")
    empty = queue / "Batch_2"
    empty.mkdir()
    monkeypatch.setattr(sr, "process_folder_automatically", lambda folder: True)

    assert sr.automate_folder_processing(str(queue)) == {"processed": 1, "total": 2}


def test_automate_folder_processing_empty_queue(tmp_path):
    assert sr.automate_folder_processing(str(tmp_path / "nic")) == {"processed": 0, "total": 0}


def test_create_mockup_for_image_uses_templates_dir(tmp_path, monkeypatch):
    from PIL import Image

    src = tmp_path / "Art.png"
    Image.new("RGB", (100, 100), "red").save(src)
    calls = []
    monkeypatch.setattr(sr, "create_mockup_from_templates_dir", lambda img, out: calls.append(out) or True)

    out = sr.create_mockup_for_image(str(src))
    assert out == str(tmp_path / "Art_mockup.jpg") and calls == [str(tmp_path / "Art_mockup.jpg")]

    explicit = sr.create_mockup_for_image(str(src), str(tmp_path / "vlastni.jpg"))
    assert explicit == str(tmp_path / "vlastni.jpg")


def test_create_mockup_for_image_returns_none_on_failure(tmp_path, monkeypatch):
    from PIL import Image

    src = tmp_path / "Art.png"
    Image.new("RGB", (100, 100), "red").save(src)
    monkeypatch.setattr(sr, "create_mockup_from_templates_dir", lambda img, out: False)

    assert sr.create_mockup_for_image(str(src)) is None


def test_create_mockup_for_image_handles_bad_file(tmp_path):
    bad = tmp_path / "neobrazek.png"
    bad.write_bytes(b"tohle neni obrazek")

    assert sr.create_mockup_for_image(str(bad)) is None


# --- P2: vedlejší efekty při importu (líný config.json a mockup_templates.json) ---

def test_lazy_project_config_reads_file_on_first_use(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"prices": {"single": 7.5, "bundle": 12.0}}), encoding="utf-8")
    monkeypatch.setattr(sr, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(sr, "_PROJECT_CONFIG", None)
    monkeypatch.setattr(sr, "DEFAULT_PRICE_SINGLE", 5.90)
    monkeypatch.setattr(sr, "DEFAULT_PRICE_BUNDLE", 9.90)

    cfg = sr._ensure_project_config()
    assert cfg["prices"]["single"] == 7.5
    assert sr.DEFAULT_PRICE_SINGLE == 7.5 and sr.DEFAULT_PRICE_BUNDLE == 12.0
    assert sr._ensure_project_config() is cfg  # druhé volání soubor znovu nečte


def test_lazy_templates_read_on_first_use(tmp_path, monkeypatch):
    templates_path = tmp_path / "mockup_templates.json"
    templates_path.write_text(json.dumps({"Kategorie": [{"filename": "a.png"}]}), encoding="utf-8")
    monkeypatch.setattr(sr, "TEMPLATES_JSON_PATH", str(templates_path))
    monkeypatch.setattr(sr, "MOCKUP_TEMPLATES", None)

    assert sr._ensure_templates() == {"Kategorie": [{"filename": "a.png"}]}
    assert sr.find_template_config("a.png") == {"filename": "a.png"}


def test_import_super_robot_has_no_config_side_effects():
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys;"
        f"sys.path.insert(0, {root!r});"
        "from automation import super_robot as sr;"
        "assert sr._PROJECT_CONFIG is None, 'config.json cten pri importu';"
        "assert sr.MOCKUP_TEMPLATES is None, 'sablony cteny pri importu';"
        "print('ok')"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")


def test_save_etsy_state_records_central_registry(tmp_path, monkeypatch):
    _redirect_dirs(monkeypatch, tmp_path)
    meta = tmp_path / "listing_data.json"
    data = {"sku": "SP-1-S"}
    sr._save_etsy_state(str(meta), data, 12345, "draft", True)
    reg_path = tmp_path / "d" / "listing_registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["listings"]["SP-1-S"]["listing_id"] == 12345
    assert reg["listings"]["SP-1-S"]["state"] == "draft"

    sr._save_etsy_state(str(meta), data, 12345, "active", True)
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["listings"]["SP-1-S"]["state"] == "active"
    assert len(reg["listings"]) == 1


def test_record_listing_state_ignores_missing_sku_or_id(tmp_path, monkeypatch):
    _redirect_dirs(monkeypatch, tmp_path)
    sr._record_listing_state(None, 123, "draft")
    sr._record_listing_state("SP-2-S", None, "draft")
    assert not (tmp_path / "d" / "listing_registry.json").exists()


# --- S-7: náhled ořezů (varování) ve frontě GUI ---

def test_queue_crop_warnings_endpoint(client, tmp_path, monkeypatch):
    """S-7: /generate/queue/crops vrací varování ořezu, 404 pro neznámý soubor, prázdné pro poškozený."""
    from PIL import Image

    queue_dir = tmp_path / "in" / "_To_Edit"
    queue_dir.mkdir(parents=True)
    Image.new("RGB", (3000, 1000), "blue").save(queue_dir / "siroky.png")
    (queue_dir / "poskozeny.png").write_bytes(b"not image")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)

    data = client.get("/generate/queue/crops", params={"name": "siroky.png"}).json()
    assert data["warnings"] and any(w.startswith("20x15") for w in data["warnings"])
    assert client.get("/generate/queue/crops", params={"name": "neexistuje.png"}).status_code == 404
    assert client.get("/generate/queue/crops", params={"name": "poskozeny.png"}).status_code == 404  # poškozený obrázek = bez varování


def test_print_sizes_follow_source_orientation_and_mockup_sets():
    """B-5/B-7: sada tisků podle orientace zdroje (čtvercové pro 1:1) a 8 mockupů pro single."""
    assert sr.print_sizes_for((1536, 2048)) == sr.PORTRAIT_SIZES
    assert sr.print_sizes_for((2048, 1536)) == sr.LANDSCAPE_SIZES
    assert sr.print_sizes_for((1536, 1536)) == sr.SQUARE_SIZES
    assert len(sr.SINGLE_MOCKUP_NAMES) == 8 and len(set(sr.SINGLE_MOCKUP_NAMES)) == 8
    assert len(sr.BUNDLE_MOCKUP_NAMES) >= 8


# --- S-7: výběr vyráběných velikostí a grafický náhled ořezů ---

def test_print_sizes_selection_and_config_filter():
    """S-7: výběr vyráběných velikostí (config print_sizes) omezuje sadu tisků."""
    from src import print_sizes as ps

    assert ps.print_sizes_for((1536, 2048)) == ps.PORTRAIT_SIZES
    filtered = ps.print_sizes_for((1536, 2048), only={"15x20", "12x12"})
    assert [s["name"] for s in filtered] == ["15x20-4500x6000", "12x12-3600x3600"]
    assert ps.print_sizes_for((1536, 2048), only=set()) == ps.PORTRAIT_SIZES
    assert ps.print_sizes_for((1536, 2048), only={"20x15"}) == ps.PORTRAIT_SIZES  # nic vhodného = celá sada
    tokens = [row["token"] for row in ps.catalogue()]
    assert tokens[:5] == ["15x20", "16x20", "12x18", "11x14", "12x12"] and "20x20" in tokens

    old_config = sr._PROJECT_CONFIG
    sr._PROJECT_CONFIG = {"print_sizes": ["15x20"]}
    try:
        assert [s["name"] for s in sr.print_sizes_for((1536, 2048))] == ["15x20-4500x6000"]
        assert sr.print_sizes_for((1536, 1536)) == sr.SQUARE_SIZES  # fallback, aby generování nezůstalo bez tisků
    finally:
        sr._PROJECT_CONFIG = old_config


def test_queue_crop_preview_endpoint(client, tmp_path, monkeypatch):
    """S-7: náhledy ořezů — /crops vrací velikosti se ztrátou, /crop-preview JPEG miniaturu."""
    import io

    from PIL import Image

    queue_dir = tmp_path / "in" / "_To_Edit"
    queue_dir.mkdir(parents=True)
    Image.new("RGB", (1536, 2048), "blue").save(queue_dir / "portret.png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)

    info = client.get("/generate/queue/crops", params={"name": "portret.png"}).json()
    assert [s["token"] for s in info["sizes"]] == ["15x20", "16x20", "12x18", "11x14", "12x12"]
    assert all(s["loss_pct"] <= 30 and not s["warn"] for s in info["sizes"])
    assert client.get("/generate/queue/crops", params={"name": "neexistuje.png"}).status_code == 404

    response = client.get("/generate/queue/crop-preview", params={"name": "portret.png", "size": "12x12"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("image/jpeg")
    preview = Image.open(io.BytesIO(response.content))
    assert max(preview.size) <= 320 and preview.size[0] == preview.size[1]
    assert client.get("/generate/queue/crop-preview", params={"name": "portret.png", "size": "20x15"}).status_code == 404
    assert client.get("/generate/queue/crop-preview", params={"name": "neexistuje.png", "size": "12x12"}).status_code == 404

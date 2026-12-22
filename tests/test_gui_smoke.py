"""Smoke testy GUI: stránky se vykreslí, ochrana localhostu, nahrávání do fronty (bez sítě a bez Etsy)."""

import io
import json
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from gui import core  # noqa: E402
from src import jobs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Historie a logy úloh patří do dočasné složky, ne do projektu
    manager = jobs.JobManager(history_path=tmp_path / "history.json", log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


@pytest.mark.parametrize("path", ["/", "/generate", "/jobs", "/products", "/mockups", "/uploader", "/migrate", "/etsy", "/settings"])
def test_pages_render(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text[:300]


def test_non_local_host_is_rejected(tmp_path):
    foreign = TestClient(gui_app.app, base_url="http://evil.example")
    assert foreign.get("/").status_code == 403


def test_foreign_origin_post_is_rejected(client):
    response = client.post("/jobs/x/cancel", headers={"origin": "http://evil.example"}, follow_redirects=False)
    assert response.status_code == 403


def test_unknown_job_and_product_return_404(client):
    assert client.get("/jobs/neexistuje").status_code == 404
    assert client.post("/products/single/neexistuje/publish", follow_redirects=False).status_code == 404


def _png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, "PNG")
    return buffer.getvalue()


def test_mockup_preview_and_download(client, tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("automation.super_robot")
    from PIL import Image

    from gui import mockups

    templates = tmp_path / "tpl"
    templates.mkdir()
    Image.new("RGB", (200, 120), "white").save(templates / "t1.png")
    config = tmp_path / "templates.json"
    config.write_text(json.dumps({"Test": [{"filename": "t1.png", "x": 20, "y": 20, "w": 100, "h": 60}]}))
    monkeypatch.setattr(mockups, "TEMPLATES_DIR", templates)
    monkeypatch.setattr(mockups, "TEMPLATES_JSON", config)
    monkeypatch.setattr(mockups, "PREVIEW_DIR", tmp_path / "preview")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")  # bez TEST_ART_PATH ze skutečného .env
    monkeypatch.delenv("TEST_ART_PATH", raising=False)

    assert "t1.png" in client.get("/mockups?template=t1.png").text
    assert client.get("/mockups/render?template=t1.png").status_code == 409  # zatím žádný obrázek

    upload = client.post("/mockups/art", files={"file": ("art.png", _png_bytes(), "image/png")},
                         data={"template": "t1.png"}, follow_redirects=False)
    assert upload.status_code == 303

    preview = client.get("/mockups/render?template=t1.png")
    assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"
    download = client.get("/mockups/render?template=t1.png&download=1")
    assert download.headers["content-disposition"].startswith("attachment")
    assert client.get("/mockups/render?template=nope.png").status_code == 404
    assert client.get("/mockups/template/nope.png").status_code == 404

    assert client.post("/mockups/art/clear", follow_redirects=False).status_code == 303
    assert client.get("/mockups/render?template=t1.png").status_code == 409


def test_mockup_queue_product_sources_and_save(client, tmp_path, monkeypatch):
    """GUI-8: obrázek z fronty/ze skladu a uložení mockupu přímo k produktu."""
    pytest.importorskip("numpy")
    pytest.importorskip("automation.super_robot")
    from PIL import Image

    from gui import mockups, products as warehouse

    templates = tmp_path / "tpl"
    templates.mkdir()
    Image.new("RGB", (200, 120), "white").save(templates / "t1.png")
    config = tmp_path / "templates.json"
    config.write_text(json.dumps({"Test": [{"filename": "t1.png", "x": 20, "y": 20, "w": 100, "h": 60}]}))
    monkeypatch.setattr(mockups, "TEMPLATES_DIR", templates)
    monkeypatch.setattr(mockups, "TEMPLATES_JSON", config)
    monkeypatch.setattr(mockups, "PREVIEW_DIR", tmp_path / "preview")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.delenv("TEST_ART_PATH", raising=False)

    queue = tmp_path / "queue"
    queue.mkdir()
    Image.new("RGB", (10, 10), "blue").save(queue / "fronta.png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)

    singles = tmp_path / "Singles"
    folder = singles / "SP-1_Test"
    (folder / "02_Marketing_Assets").mkdir(parents=True)
    (folder / "02_Marketing_Assets" / "01_Main_Thumbnail.jpg").write_bytes(b"jpg")
    Image.new("RGB", (12, 12), "green").save(folder / "00_Master_Source.png")
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})

    page = client.get("/mockups")
    assert page.status_code == 200
    assert "fronta.png" in page.text and "SP-1_Test" in page.text

    used = client.post("/mockups/art/from-queue", data={"name": "fronta.png"}, follow_redirects=False)
    assert used.status_code == 303
    assert (tmp_path / "preview" / "art.png").is_file()

    used = client.post("/mockups/art/from-product",
                       data={"kind": "single", "folder": "SP-1_Test", "filename": "00_Master_Source.png"},
                       follow_redirects=False)
    assert used.status_code == 303

    bad = client.post("/mockups/art/from-product",
                      data={"kind": "single", "folder": "../../x", "filename": "00_Master_Source.png"},
                      follow_redirects=False)
    assert bad.status_code == 303 and "kind=bad" in bad.headers["location"]

    saved = client.post("/mockups/save", data={"template": "t1.png", "dest": "single|SP-1_Test"},
                        follow_redirects=False)
    assert saved.status_code == 303 and saved.headers["location"].startswith("/products/single/SP-1_Test")
    assert (folder / "02_Marketing_Assets" / "02_Mockup_t1.jpg").is_file()

    (tmp_path / "preview" / "art.png").unlink()
    no_art = client.post("/mockups/save", data={"template": "t1.png", "dest": "single|SP-1_Test"},
                         follow_redirects=False)
    assert no_art.status_code == 303 and "kind=warn" in no_art.headers["location"]


def test_uploader_csv_editor_and_run(client, tmp_path, monkeypatch):
    import csv

    from gui import csvtools, tasks

    path = tmp_path / "products.csv"
    path.write_text('title,description,price,quantity\n"A","desc A",5.5,3\n"B","desc B",,7\n', encoding="utf-8")
    monkeypatch.setattr(csvtools, "CSV_PATH", path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "none.json")
    for key in ("ETSY_EMAIL", "ETSY_PASSWORD"):
        monkeypatch.delenv(key, raising=False)

    assert "desc A" in client.get("/uploader").text

    empty = {f"f2__{c}": "" for c in ("description", "tags", "category_path", "image_paths", "shop_section_id", "quantity")}
    form = {"row_count": "2", "f0__title": "A2", "f0__description": "desc A", "f0__price": "5,5",
            "f0__quantity": "3", "f1__title": "B", "del1": "on", "f2__title": "C", "f2__price": "7", **empty}
    bad = client.post("/uploader/csv", data={**form, "f2__price": "abc"}, follow_redirects=False)
    assert bad.status_code == 400
    assert "A2" not in path.read_text(encoding="utf-8")  # chybný formulář soubor nezmění

    assert client.post("/uploader/csv", data=form, follow_redirects=False).status_code == 303
    with open(path, encoding="utf-8", newline="") as handle:
        saved = list(csv.DictReader(handle))
    assert [r["title"] for r in saved] == ["A2", "C"]          # B smazán, C přidán
    assert saved[0]["price"] == "5.5" and saved[0]["quantity"] == "3"  # nezobrazený sloupec zůstal
    assert "tags" in saved[0]

    no_confirm = client.post("/uploader/run", data={"mode": "visible"}, follow_redirects=False)
    assert no_confirm.status_code == 303 and "kind=warn" in no_confirm.headers["location"]
    no_creds = client.post("/uploader/run", data={"confirm": "on"}, follow_redirects=False)
    assert no_creds.status_code == 303 and "kind=bad" in no_creds.headers["location"]

    monkeypatch.setenv("ETSY_EMAIL", "a@b.c")
    monkeypatch.setenv("ETSY_PASSWORD", "x")
    monkeypatch.setattr(tasks, "run_uploader", lambda headless=False: "ok")
    started = client.post("/uploader/run", data={"confirm": "on", "mode": "headless"}, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")


def test_uploader_warehouse_import_and_recorder(client, tmp_path, monkeypatch):
    import csv

    from gui import csvtools, products as warehouse, tasks

    csv_path = tmp_path / "products.csv"
    csv_path.write_text("title,price\n\"Jiny produkt\",4\n", encoding="utf-8")
    monkeypatch.setattr(csvtools, "CSV_PATH", csv_path)

    singles = tmp_path / "Singles"
    folder = singles / "S001_Test"
    (folder / "02_Marketing_Assets").mkdir(parents=True)
    (folder / "04_Delivery").mkdir()
    (folder / "03_Metadata").mkdir()
    (folder / "02_Marketing_Assets" / "thumb.jpg").write_bytes(b"jpg")
    (folder / "04_Delivery" / "print.pdf").write_bytes(b"pdf")
    (folder / "04_Delivery" / "virus.exe").write_bytes(b"x")
    (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "title": "Test Art Wall Print", "description_generated": "Popis", "seo_tags": ["wall art", "print"],
        "pricing": {"amount": 5.5, "currency": "EUR"}, "sku": "S001",
    }), encoding="utf-8")
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})

    assert "Digitální soubory" in client.get("/uploader").text

    first = client.post("/uploader/import", follow_redirects=False)
    assert first.status_code == 303 and "kind=ok" in first.headers["location"]
    with open(csv_path, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["title"] for r in rows] == ["Jiny produkt", "Test Art Wall Print"]
    assert rows[1]["image_paths"].endswith("thumb.jpg")
    assert rows[1]["digital_files"].endswith("print.pdf") and "exe" not in rows[1]["digital_files"]
    assert rows[1]["price"] == "5.5" and rows[1]["tags"] == "wall art, print"

    second = client.post("/uploader/import", follow_redirects=False)
    assert second.status_code == 303 and "kind=warn" in second.headers["location"]  # už v CSV je

    no_confirm = client.post("/uploader/recorder", data={"mode": "headless"}, follow_redirects=False)
    assert no_confirm.status_code == 303 and "kind=warn" in no_confirm.headers["location"]
    bad_url = client.post("/uploader/recorder", data={"confirm": "on", "url": "ftp://x"}, follow_redirects=False)
    assert bad_url.status_code == 303 and "kind=bad" in bad_url.headers["location"]

    monkeypatch.setattr(tasks, "run_selector_recorder", lambda url, headless=False: "ok")
    started = client.post("/uploader/recorder", data={"confirm": "on", "mode": "headless"}, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")


def test_migrate_page_and_run(client, tmp_path, monkeypatch):
    from gui import tasks

    source = tmp_path / "old"
    (source / "SeAForest").mkdir(parents=True)
    (source / "SeAForest" / "Art.png").write_bytes(b"png")

    page = client.get("/migrate", params={"source": str(source)})
    assert page.status_code == 200 and "SeAForest" in page.text
    missing = client.get("/migrate", params={"source": str(tmp_path / "neni")})
    assert missing.status_code == 200 and "neexistuje" in missing.text

    no_confirm = client.post("/migrate/run", data={"source": str(source)}, follow_redirects=False)
    assert no_confirm.status_code == 303 and "kind=warn" in no_confirm.headers["location"]
    bad_dir = client.post("/migrate/run", data={"source": str(tmp_path / "neni"), "confirm": "on"}, follow_redirects=False)
    assert "kind=bad" in bad_dir.headers["location"]

    monkeypatch.setattr(tasks, "run_migration", lambda source: "ok")
    started = client.post("/migrate/run", data={"source": str(source), "confirm": "on"}, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")


def test_template_editor_saves_validates_and_removes(client, tmp_path, monkeypatch):
    from PIL import Image

    from gui import mockups

    templates = tmp_path / "tpl"
    templates.mkdir()
    Image.new("RGB", (400, 300), "white").save(templates / "t1.png")
    config = tmp_path / "templates.json"
    config.write_text(json.dumps({"Stara": [{"filename": "jina.png", "x": 1, "y": 1, "w": 5, "h": 5}]}))
    monkeypatch.setattr(mockups, "TEMPLATES_DIR", templates)
    monkeypatch.setattr(mockups, "TEMPLATES_JSON", config)

    page = client.get("/mockups/editor?template=t1.png")
    assert page.status_code == 200 and "400" in page.text
    assert client.get("/mockups/editor?template=nope.png").status_code == 404

    def save(mode, points, category="Nova"):
        return client.post("/mockups/editor/save", follow_redirects=False,
                           data={"template": "t1.png", "mode": mode, "points": json.dumps(points),
                                 "category_select": "__new__", "category_new": category})

    assert save("perspective", [[50, 40], [350, 30], [350, 250], [50, 260]]).status_code == 303
    saved = json.loads(config.read_text())
    entry = saved["Nova"][0]
    assert entry["filename"] == "t1.png" and entry["corners"][1] == [350, 30]
    assert (entry["x"], entry["y"], entry["w"], entry["h"]) == (50, 30, 300, 230)
    assert saved["Stara"][0]["filename"] == "jina.png"  # cizi konfigurace zustava

    # špatné pořadí bodů (křížení), mimo obrázek a nesprávný počet bodů se neuloží
    assert save("perspective", [[50, 40], [350, 250], [350, 30], [50, 260]]).status_code == 400
    assert save("perspective", [[50, 40], [999, 30], [350, 250], [50, 260]]).status_code == 400
    assert save("rect", [[10, 10]]).status_code == 400
    assert json.loads(config.read_text()) == saved

    # přepnutí na obdélník přesune šablonu a ztratí corners
    assert save("rect", [[20, 20], [220, 170]], "Stara").status_code == 303
    saved = json.loads(config.read_text())
    assert saved["Nova"] == []
    assert [c for c in saved["Stara"] if c["filename"] == "t1.png"] == [
        {"filename": "t1.png", "x": 20, "y": 20, "w": 200, "h": 150}]

    removed = client.post("/mockups/editor/remove", data={"template": "t1.png"}, follow_redirects=False)
    assert removed.status_code == 303
    assert all(c["filename"] != "t1.png" for cs in json.loads(config.read_text()).values() for c in cs)


def test_upload_accepts_images_and_rejects_other_files(client, tmp_path, monkeypatch):
    queue_dir = tmp_path / "queue"
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)

    files = [
        ("files", ("../../evil name.png", _png_bytes(), "image/png")),
        ("files", ("notes.txt", b"text", "text/plain")),
        ("files", ("fake.png", b"not an image", "image/png")),
    ]
    response = client.post("/generate/upload", files=files, follow_redirects=False)
    assert response.status_code == 303

    saved = sorted(p.name for p in queue_dir.iterdir())
    assert saved == ["evil_name.png"]  # cesta v názvu je zahozena, text i falešný obrázek odmítnuty


def test_queue_thumbnails_and_dropzone(client, tmp_path, monkeypatch):
    """GUI-7: miniatury fronty (endpoint s ochranou cesty) a dropzone na stránce Generovat."""
    from PIL import Image

    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)
    Image.new("RGB", (600, 400), "green").save(queue_dir / "a.png")
    (queue_dir / "notes.txt").write_bytes(b"text")

    page = client.get("/generate")
    assert page.status_code == 200
    assert "queue-thumb" in page.text and "dropzone" in page.text

    ok = client.get("/generate/queue/thumbnail", params={"name": "a.png"})
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("image/jpeg")
    assert client.get("/generate/queue/thumbnail", params={"name": "notes.txt"}).status_code == 404
    assert client.get("/generate/queue/thumbnail", params={"name": "../a.png"}).status_code == 404
    assert client.get("/generate/queue/thumbnail", params={"name": "neexistuje.png"}).status_code == 404


def test_queue_delete_removes_file_topic_and_empty_batch_dir(client, tmp_path, monkeypatch):
    """S-9: tlačítko Odebrat maže soubor fronty, jeho téma i prázdnou složku Batch_*."""
    from PIL import Image

    from gui import tasks

    queue_dir = tmp_path / "queue"
    (queue_dir / "Batch_1").mkdir(parents=True)
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)
    Image.new("RGB", (300, 300), "red").save(queue_dir / "Batch_1" / "b.png")
    topics = tmp_path / "topics.json"
    topics.write_text(json.dumps({"Batch_1/b.png": "les"}), encoding="utf-8")
    monkeypatch.setattr(tasks, "topics_path", lambda: topics)

    assert client.get("/generate").text.count("Odebrat") >= 1

    response = client.post("/generate/queue/delete", data={"name": "Batch_1/b.png"}, follow_redirects=False)
    assert response.status_code == 303
    assert not (queue_dir / "Batch_1" / "b.png").exists()
    assert not (queue_dir / "Batch_1").exists()  # prázdná složka Batch_* se uklidí
    assert json.loads(topics.read_text()) == {}

    assert client.post("/generate/queue/delete", data={"name": "../../x.png"}, follow_redirects=False).status_code == 404
    assert client.post("/generate/queue/delete", data={"name": "neexistuje.png"}, follow_redirects=False).status_code == 404


def test_settings_paths_save_and_apply(client, tmp_path, monkeypatch):
    """GUI-3: cesty ke složkám se ukládají do config.json a přebindují GUI i super_robot."""
    warehouse = tmp_path / "sklad"
    queue = tmp_path / "fronta"
    response = client.post(
        "/settings",
        data={"paths__warehouse": str(warehouse), "paths__input_queue": str(queue)},
        follow_redirects=False,
    )
    assert response.status_code == 303

    cfg = core.read_config()
    assert cfg["paths"]["warehouse"] == str(warehouse)
    assert cfg["paths"]["input_queue"] == str(queue)
    assert core.WAREHOUSE_DIR == warehouse
    assert core.TO_EDIT_DIR == queue / "_To_Edit"

    page = client.get("/settings")
    assert "Cesty ke složkám" in page.text and str(warehouse) in page.text

    # super_robot aplikuje stejné cesty přes reload_config (GUI úlohy zůstávají konzistentní)
    from automation import super_robot as sr

    sr.reload_config()
    assert str(sr.WAREHOUSE_DIR) == str(warehouse)
    assert sr.TO_EDIT_DIR == str(queue / "_To_Edit")

    # prázdné pole = návrat na výchozí cestu
    response = client.post("/settings", data={"paths__warehouse": "", "paths__input_queue": ""}, follow_redirects=False)
    assert response.status_code == 303
    assert "paths" not in core.read_config()
    assert core.WAREHOUSE_DIR == core.PROJECT_ROOT / "automation" / "02_Warehouse"
    assert core.TO_EDIT_DIR == core.PROJECT_ROOT / "automation" / "00_Input_Queue" / "_To_Edit"
    assert "paths" not in sr._load_project_config()


def test_jobs_api_returns_items(client):
    response = client.get("/jobs/api")
    assert response.status_code == 200
    data = response.json()
    assert "items" in data and "active" in data

    def work():
        return "ok"

    job = jobs.get_manager().submit("api-test", work)
    import time as _time
    end = _time.time() + 30
    while job.status in jobs.ACTIVE_STATES and _time.time() < end:
        _time.sleep(0.02)
    item = next(i for i in client.get("/jobs/api").json()["items"] if i["id"] == job.id)
    assert item["status"] == "done"


def _make_product(tmp_path, monkeypatch, kind="single", name="SP-1-S", meta=True):
    from gui import products as products_mod
    base = tmp_path / ("singles" if kind == "single" else "bundles")
    (base / name / "03_Metadata").mkdir(parents=True)
    (base / name / "04_Delivery").mkdir(parents=True)
    if meta:
        (base / name / "03_Metadata" / "listing_data.json").write_text(
            json.dumps({"sku": name, "title": "Test", "pricing": {"amount": 5.9, "currency": "EUR"}}),
            encoding="utf-8")
    (base / name / "04_Delivery" / "SP-1-S_16x20_Full_Print_Files.zip").write_bytes(b"zip")
    monkeypatch.setitem(products_mod.KINDS, "single", ("Single", tmp_path / "singles"))
    monkeypatch.setitem(products_mod.KINDS, "bundle", ("Bundle", tmp_path / "bundles"))
    return base / name


def test_product_shows_delivery_files_and_download(client, tmp_path, monkeypatch):
    _make_product(tmp_path, monkeypatch)
    response = client.get("/products/single/SP-1-S")
    assert response.status_code == 200
    assert "Tiskové soubory" in response.text
    assert "SP-1-S_16x20_Full_Print_Files.zip" in response.text

    download = client.get("/delivery/single/SP-1-S/SP-1-S_16x20_Full_Print_Files.zip")
    assert download.status_code == 200
    assert download.content == b"zip"
    assert client.get("/delivery/single/SP-1-S/../../etc/passwd").status_code in (404, 400)
    assert client.get("/delivery/single/SP-1-S/chybi.zip").status_code == 404


def test_product_delete_requires_confirm_and_removes_dir(client, tmp_path, monkeypatch):
    path = _make_product(tmp_path, monkeypatch)
    no_confirm = client.post("/products/single/SP-1-S/delete", follow_redirects=False)
    assert no_confirm.status_code == 303
    assert path.exists()

    deleted = client.post("/products/single/SP-1-S/delete", data={"confirm": "on"}, follow_redirects=False)
    assert deleted.status_code == 303
    assert not path.exists()
    assert client.get("/products/single/SP-1-S").status_code == 404


def test_prompts_editor_load_save_and_validation(client, tmp_path, monkeypatch):
    from gui import tasks as gui_tasks
    prompts_path = tmp_path / "prompts.json"
    monkeypatch.setattr(gui_tasks, "PROMPTS_PATH", prompts_path)

    page = client.get("/generate/prompts")
    assert page.status_code == 200

    bad = client.post("/generate/prompts", data={"content": "{neplatny"}, follow_redirects=False)
    assert bad.status_code == 200
    assert "nebyl ulo" in bad.text
    assert not prompts_path.exists()

    saved = client.post("/generate/prompts", data={"content": json.dumps({"prompts": ["a", "b"]})},
                        follow_redirects=False)
    assert saved.status_code == 303
    assert json.loads(prompts_path.read_text(encoding="utf-8")) == {"prompts": ["a", "b"]}

    reloaded = client.get("/generate/prompts")
    assert reloaded.status_code == 200
    assert "prompt" in reloaded.text and "a" in reloaded.text


def test_product_publish_preview_shows_issues_and_ready(client, tmp_path, monkeypatch):
    path = _make_product(tmp_path, monkeypatch)
    meta_path = path / "03_Metadata" / "listing_data.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["sku"] = "SP-261212-01-S"
    meta["seo_tags"] = ["wall art", "digital download"]
    (path / "02_Marketing_Assets").mkdir()
    (path / "02_Marketing_Assets" / "mockup.png").write_bytes(b"img")
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    page = client.get("/products/single/SP-1-S")
    assert page.status_code == 200
    assert "Kontrolní náhled" in page.text
    assert "Vypadá to v pořádku" in page.text
    assert "Mockupy: 1" in page.text and "Digitální soubory: 1" in page.text

    meta_path.write_text(json.dumps({"sku": "SP-1-S", "pricing": {"amount": 5.9, "currency": "EUR"}}),
                         encoding="utf-8")
    incomplete = client.get("/products/single/SP-1-S")
    assert "Před odesláním doplň" in incomplete.text
    assert "Chybí titulek" in incomplete.text and "Chybí tagy" in incomplete.text


def test_jobs_page_has_error_filter_and_live_refresh(client):
    """GUI-13: stránka Úlohy obsahuje filtr chyb a živé obnovování přes /jobs/api (bez reloadu)."""
    html = client.get("/jobs").text
    assert 'data-filter="failed"' in html and 'data-filter="active"' in html
    assert "/jobs/api" in html and "setInterval" in html


def test_job_api_endpoint(client, tmp_path, monkeypatch):
    """V-1: JSON stav jedné úlohy včetně logu pro živé obnovování detailu."""
    from gui import csvtools, tasks

    csv_path = tmp_path / "products.csv"
    csv_path.write_text('title,description,price,quantity\n"A","d",5.5,3\n', encoding="utf-8")
    monkeypatch.setattr(csvtools, "CSV_PATH", csv_path)
    monkeypatch.setenv("ETSY_EMAIL", "a@b.c")
    monkeypatch.setenv("ETSY_PASSWORD", "x")
    monkeypatch.setattr(tasks, "run_uploader", lambda headless=False: "ok")
    started = client.post("/uploader/run", data={"confirm": "on", "mode": "headless"}, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")
    job_id = started.headers["location"].rsplit("/", 1)[-1]

    # Úloha běží ve vlastním vlákně — počkat, až skončí (na pomalém runneru
    # hned po submitu může být pořád 'running'; viz bod 88 vyvoj.md).
    import time as _time
    deadline = _time.time() + 30
    while True:
        data = client.get(f"/jobs/{job_id}/api").json()
        if data["status"] not in ("queued", "running") or _time.time() > deadline:
            break
        _time.sleep(0.05)
    assert data["id"] == job_id and data["status"] == "done"
    assert isinstance(data.get("log"), list)
    assert client.get("/jobs/neexistuje/api").status_code == 404


def test_products_export_csv(client, tmp_path, monkeypatch):
    """V-9: přehled produktů ke stažení jako CSV."""
    import csv

    from gui import products as warehouse

    singles = tmp_path / "Singles"
    folder = singles / "SP-1_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "title": "Test Art Wall Print", "sku": "SP-1", "seo_tags": ["wall art", "print"],
        "pricing": {"amount": 5.5, "currency": "EUR"}, "etsy": {"state": "draft", "listing_id": 123},
    }), encoding="utf-8")
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})

    response = client.get("/products/export.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0][0] == "typ" and ["Single", "SP-1_Test", "SP-1", "Test Art Wall Print", "5.5", "EUR", "draft na Etsy", "wall art, print", "123"] == rows[1][:9]


def test_similar_product_prefills_theme(client, tmp_path, monkeypatch):
    """V-10: tlačítko Vytvořit podobný produkt předvyplní téma na stránce Generovat."""
    from gui import products as warehouse

    singles = tmp_path / "Singles"
    folder = singles / "SP-1_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "title": "Melnik Wall Art", "research": {"bundle_theme": "Japandi minimalist botanicals"},
    }), encoding="utf-8")
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "none.json")

    page = client.get("/products/single/SP-1_Test")
    assert page.status_code == 200
    assert "/generate?theme=Japandi%20minimalist%20botanicals" in page.text

    generate = client.get("/generate", params={"theme": "Japandi minimalist botanicals"})
    assert generate.status_code == 200
    assert 'value="Japandi minimalist botanicals"' in generate.text


def test_generation_estimate_shown_on_generate_page(client, tmp_path, monkeypatch):
    """V-6: odhad rozsahu a času před spuštěním generování."""
    from gui import tasks

    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "none.json")

    estimate = tasks.generation_estimate(5)
    assert estimate["images"] == 5
    assert estimate["prints"] == 25
    assert estimate["mockups"] == 8
    assert estimate["groq_calls"] == 2
    assert estimate["cloudflare"]["estimated_neurons"] == 1221.1
    assert estimate["minutes"] >= 5
    assert tasks.generation_estimate("x")["images"] == 5

    page = client.get("/generate")
    assert page.status_code == 200 and "Odhad rozsahu" in page.text


def test_health_page_lists_incomplete_products(client, tmp_path, monkeypatch):
    """V-5: stránka Co doplnit agreguje varování a nekompletní produkty."""
    from gui import products as warehouse

    singles = tmp_path / "Singles"
    bad = singles / "SP-1_Bad"
    (bad / "03_Metadata").mkdir(parents=True)
    (bad / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "title": "Nekompletni", "seo_generated": False,
        "warnings": ["Ořez přesáhl 30 % obrazu."],
        "etsy": {"state": "draft", "files_uploaded": False},
    }), encoding="utf-8")
    good = singles / "SP-2_Good"
    (good / "03_Metadata").mkdir(parents=True)
    (good / "03_Metadata" / "listing_data.json").write_text(json.dumps({"title": "Dobry"}), encoding="utf-8")
    (good / "02_Marketing_Assets").mkdir()
    (good / "02_Marketing_Assets" / "01_Main_Thumbnail.jpg").write_bytes(b"jpg")
    bundles = tmp_path / "Bundles"
    no_url = bundles / "SP-3_Bundle"
    (no_url / "03_Metadata").mkdir(parents=True)
    (no_url / "03_Metadata" / "listing_data.json").write_text(json.dumps({"title": "Bundle bez odkazu"}), encoding="utf-8")
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", bundles)})

    page = client.get("/health")
    assert page.status_code == 200
    assert "Nekompletni" in page.text and "Ořez přesáhl 30 % obrazu." in page.text
    assert "nenahrály" in page.text and "Bundle bez odkazu" in page.text
    assert "Dobry" not in page.text


def test_queue_order_and_selected_solo(client, tmp_path, monkeypatch):
    """V-11: změna pořadí fronty a zpracování jen vybraných souborů."""
    from gui import tasks

    queue = tmp_path / "queue"
    queue.mkdir()
    for name in ("a.png", "b.png", "c.png"):
        (queue / name).write_bytes(b"png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)

    moved = client.post("/generate/queue/order", data={"name": "b.png", "dir": "up"}, follow_redirects=False)
    assert moved.status_code == 303
    assert [i["name"] for i in tasks.queue_files()] == ["b.png", "a.png", "c.png"]

    assert tasks.move_queue_file("c.png", "up") is True
    assert tasks.move_queue_file("neexistuje.png", "up") is False
    assert client.post("/generate/queue/order", data={"name": "c.png", "dir": "sideways"},
                       follow_redirects=False).status_code == 303

    calls = []

    class FakeRobot:
        def run_solo_mode(self, interactive=True, only_files=None):
            calls.append(only_files)
            return {"ok": 1, "failed": 0}

    monkeypatch.setattr(tasks, "_robot", lambda: FakeRobot())
    started = client.post("/generate/solo", data={
        "n": "2", "file_0": "b.png", "topic_0": "les", "sel_0": "on", "file_1": "a.png",
    }, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")
    for _ in range(100):
        if calls:
            break
        time.sleep(0.05)
    assert calls == [["b.png"]]

    client.post("/generate/solo", data={"n": "1", "file_0": "b.png"}, follow_redirects=False)
    for _ in range(100):
        if len(calls) > 1:
            break
        time.sleep(0.05)
    assert calls[-1] is None


def test_products_bulk_actions(client, tmp_path, monkeypatch):
    """V-3: hromadná akce (ZIP / draft) nad vybranými produkty jako jedna úloha."""
    from gui import products as warehouse
    from gui import tasks

    singles = tmp_path / "Singles"
    for name in ("SP-1_Test", "SP-2_Test"):
        (singles / name).mkdir(parents=True)
    monkeypatch.setattr(warehouse, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})

    calls = []

    def fake_zip(product_dir):
        calls.append(product_dir)
        return product_dir + ".zip"

    monkeypatch.setattr(tasks, "prepare_archive_zip", fake_zip)

    empty = client.post("/products/bulk", data={"action": "zip"}, follow_redirects=False)
    assert empty.status_code == 303 and empty.headers["location"].startswith("/products")

    missing = client.post("/products/bulk", data={"action": "zip", "pick": "single|Neexistuje"},
                          follow_redirects=False)
    assert missing.status_code == 404

    started = client.post("/products/bulk", data={"action": "zip", "pick": ["single|SP-1_Test", "single|SP-2_Test"]},
                          follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")
    for _ in range(600):
        if len(calls) >= 2:
            break
        time.sleep(0.05)
    assert len(calls) == 2
    assert all(d.endswith(("SP-1_Test", "SP-2_Test")) for d in calls)

    job_id = started.headers["location"].rsplit("/", 1)[-1]
    for _ in range(600):
        job = jobs.get_manager().get(job_id)
        if job and job.status in ("done", "failed", "cancelled"):
            break
        time.sleep(0.05)
    assert job.status == "done" and "Hotovo 2, selhalo 0" in job.result

    def fake_draft(product_dir):
        raise RuntimeError("chybí klíče")

    monkeypatch.setattr(tasks, "publish_draft", fake_draft)
    with pytest.raises(RuntimeError):
        tasks.bulk_action(["single|SP-1_Test", "single|SP-2_Test"], "draft")

    def flaky_draft(product_dir):
        if "SP-1" in product_dir:
            raise RuntimeError("chybí klíče")
        return "ok"

    monkeypatch.setattr(tasks, "publish_draft", flaky_draft)
    summary = tasks.bulk_action(["single|SP-1_Test", "single|SP-2_Test"], "draft")
    assert "Hotovo 1, selhalo 1" in summary and "SP-1_Test" in summary
    with pytest.raises(RuntimeError):
        tasks.bulk_action(["single|SP-1_Test"], "neznámá")


def test_settings_image_and_research_sections(client, tmp_path, monkeypatch):
    """V-8: velikost obrázků, upscaler a pravidla průzkumu se editují v Nastavení."""
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")

    saved = client.post("/settings", data={
        "image_width": "1024", "image_height": "1536", "image_upscaler": "realesrgan",
        "image_upscaler_timeout": "600", "image_upscaler_gpu": "0",
        "image_upscaler_expected_param_sha256": "a" * 64,
        "image_upscaler_expected_bin_sha256": "b" * 64,
        "image_upscaler_license_proof_path": "tools/realesrgan/LICENSE.txt",
        "research_min_price": "4,5", "research_max_price": "19.9", "research_candidates": "8",
        "research_fx_USD": "0.9", "research_fx_GBP": "",
    }, follow_redirects=False)
    assert saved.status_code == 303
    cfg = core.read_config()
    assert cfg["image"]["width"] == 1024 and cfg["image"]["height"] == 1536
    assert cfg["image"]["upscaler"] == "realesrgan" and cfg["image"]["upscaler_gpu"] == 0
    assert cfg["image"]["upscaler_expected_sha256"] == {
        ".param": "a" * 64, ".bin": "b" * 64}
    assert cfg["image"]["upscaler_license_proof_path"] == \
        "tools/realesrgan/LICENSE.txt"
    assert cfg["research"]["min_price"] == 4.5 and cfg["research"]["candidates"] == 8
    assert cfg["research"]["fx_to_eur"]["USD"] == 0.9 and "GBP" not in cfg["research"]["fx_to_eur"]

    page = client.get("/settings")
    assert "Obrázky a upscaler" in page.text and "Počet testovaných nik" in page.text

    bad = client.post("/settings", data={
        "image_width": "abc", "image_upscaler_gpu": "x", "research_min_price": "30", "research_max_price": "10",
        "research_fx_USD": "-1",
    })
    assert bad.status_code == 200 and "Nastavení nebylo uloženo" in bad.text
    assert core.read_config()["image"]["width"] == 1024

    client.post("/settings", data={"image_upscaler": ""}, follow_redirects=False)
    assert "upscaler" not in core.read_config()["image"]


def test_diagnostics_page_and_checks(client, tmp_path, monkeypatch):
    """V-7: stránka Diagnostika vykreslí výsledky kontrol (pingy jsou nahrazeny)."""
    from gui import diagnostics

    pings = []
    monkeypatch.setattr(diagnostics, "_ping", lambda url, headers=None: (pings.append(url), (True, "HTTP 200"))[1])
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test")
    monkeypatch.setenv("ETSY_API_KEY", "test")
    monkeypatch.setattr(core, "TOKEN_FILE", tmp_path / "tokens.json")
    (tmp_path / "tokens.json").write_text(json.dumps({
        "access_token": "a", "refresh_token": "r", "expires_at_unix": time.time() + 3600,
    }), encoding="utf-8")
    monkeypatch.setattr(diagnostics.core, "TOKEN_FILE", tmp_path / "tokens.json")

    checks = diagnostics.run_checks()
    assert {c["name"] for c in checks} >= {"Groq API klíč", "Pollinations API klíč", "Etsy API klíč",
                                           "Etsy připojení (token)", "Volné místo na disku"}
    assert all(c["ok"] for c in checks if c["name"] != "Upscaler")
    assert "https://api.groq.com" in pings[0] and "pollinations" in pings[1]

    page = client.get("/diagnostics")
    assert page.status_code == 200 and "Diagnostika" in page.text and "Groq API klíč" in page.text

    monkeypatch.setattr(diagnostics, "_ping", lambda url, headers=None: (False, "timeout"))
    page = client.get("/diagnostics")
    assert "✗ Groq API klíč" in page.text and "Zkontroluj klíč" in page.text


def test_sync_listings_from_etsy(client, tmp_path, monkeypatch):
    """V-4: synchronizace stavů/titulků/cen listingů z Etsy do listing_data.json."""
    from gui import sync

    singles = tmp_path / "Singles"
    for name, state, title, price in (
        ("SP-1_Test", "draft", "Starý titulek", 5.0),
        ("SP-2_Test", "draft", "Stejný titulek", 7.5),
        ("SP-3_Test", "active", "Smazaný na Etsy", 3.0),
    ):
        folder = singles / name
        (folder / "03_Metadata").mkdir(parents=True)
        (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps({
            "title": title, "pricing": {"amount": price, "currency": "EUR"},
            "etsy": {"state": state, "listing_id": {"SP-1_Test": 101, "SP-2_Test": 202, "SP-3_Test": 303}[name]},
        }), encoding="utf-8")
    monkeypatch.setattr(sync.products, "KINDS", {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(sync, "REPORT_PATH", tmp_path / "sync_report.json")
    listings = {
        "active": [{"listing_id": 101, "title": "Nový titulek", "state": "active",
                    "price": {"amount": 990, "divisor": 100, "currency_code": "EUR"}}],
        "draft": [{"listing_id": 202, "title": "Stejný titulek", "state": "draft",
                   "price": {"amount": 750, "divisor": 100, "currency_code": "EUR"}}],
        "inactive": [],
    }

    class FakeClient:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            return listings[state]

    report = sync.run_sync(FakeClient())
    assert report["updated"] == 1 and report["remote_listings"] == 2
    diff101 = [d for d in report["differences"] if d["listing_id"] == "101"]
    assert [d["pole"] for d in diff101] == ["state", "title", "amount"]
    assert diff101[0]["lokalne"] == "draft" and diff101[0]["etsy"] == "active"
    assert diff101[1]["etsy"] == "Nový titulek" and diff101[2]["etsy"] == "9.9"
    meta1 = json.loads((singles / "SP-1_Test" / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    assert meta1["etsy"]["state"] == "active" and meta1["title"] == "Nový titulek" and meta1["pricing"]["amount"] == 9.9
    meta2 = json.loads((singles / "SP-2_Test" / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    assert meta2["title"] == "Stejný titulek" and meta2["pricing"]["amount"] == 7.5
    assert (tmp_path / "sync_report.json").is_file()
    missing = [d for d in report["differences"] if d["listing_id"] == "303"]
    assert missing and "nenalezen" in missing[0]["etsy"]

    saved = client.get("/etsy")
    assert "Poslední synchronizace" in saved.text and "Nový titulek" in saved.text

    class BrokenClient:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            return None

    with pytest.raises(RuntimeError):
        sync.run_sync(BrokenClient())

    from automation.etsy_api import EtsyAuthError

    monkeypatch.setattr("automation.etsy_api.EtsyClient.from_env", classmethod(lambda cls: (_ for _ in ()).throw(EtsyAuthError("offline"))))
    started = client.post("/etsy/sync", follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")


def test_settings_print_sizes_selection(client, tmp_path, monkeypatch):
    """S-7: výběr vyráběných tiskových velikostí v Nastavení se ukládá do config.json."""
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")

    saved = client.post("/settings", content="print_size=15x20&print_size=12x12",
                        headers={"content-type": "application/x-www-form-urlencoded"}, follow_redirects=False)
    assert saved.status_code == 303
    assert core.read_config()["print_sizes"] == ["15x20", "12x12"]

    page = client.get("/settings")
    assert "Vyráběné tiskové velikosti" in page.text and "15x20 (Portrét)" in page.text

    all_tokens = "&".join(f"print_size={token}" for token in
                          ("15x20", "16x20", "12x18", "11x14", "12x12", "20x15", "20x16", "18x12",
                           "14x11", "12x12", "16x16", "20x20"))
    client.post("/settings", content=all_tokens,
                headers={"content-type": "application/x-www-form-urlencoded"}, follow_redirects=False)
    assert "print_sizes" not in core.read_config()

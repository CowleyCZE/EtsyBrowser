"""Smoke testy GUI: stránky se vykreslí, ochrana localhostu, nahrávání do fronty (bez sítě a bez Etsy)."""

import io
import json
from urllib.parse import unquote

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


def test_csv_generated_from_warehouse(client, tmp_path, monkeypatch):
    import csv

    from gui import csvtools, products as products_mod

    base = tmp_path / "singles"
    good = base / "SP-1-S_Melnik"
    (good / "03_Metadata").mkdir(parents=True)
    (good / "02_Marketing_Assets").mkdir()
    (good / "02_Marketing_Assets" / "01_Main_Thumbnail.jpg").write_bytes(b"img")
    (good / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "sku": "SP-1-S", "title": "Melnik Wall Art - Digital Download Printable",
        "description_generated": "Printable wall art.", "seo_tags": ["wall art", "melnik"],
        "pricing": {"currency": "EUR", "amount": 5.9}}), encoding="utf-8")
    uploaded = base / "SP-2-S_Uploaded"
    (uploaded / "03_Metadata").mkdir(parents=True)
    (uploaded / "03_Metadata" / "listing_data.json").write_text(json.dumps(
        {"sku": "SP-2-S", "title": "Uploaded", "etsy": {"listing_id": 123}}), encoding="utf-8")
    monkeypatch.setitem(products_mod.KINDS, "single", ("Single", base))
    path = tmp_path / "products.csv"
    path.write_text("title,digital_files\nold,x\n", encoding="utf-8")
    monkeypatch.setattr(csvtools, "CSV_PATH", path)

    response = client.post("/uploader/csv/generate", follow_redirects=False)
    assert response.status_code == 303 and "1" in response.headers["location"]
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["title"] for r in rows] == ["Melnik Wall Art - Digital Download Printable"]  # nahraný přeskočen
    assert rows[0]["price"] == "5.9" and rows[0]["tags"] == "wall art, melnik"
    assert rows[0]["digital_files"] == ""  # extra sloupec zachován
    assert (tmp_path / "singles" / "SP-1-S_Melnik" / "02_Marketing_Assets" / "01_Main_Thumbnail.jpg").as_posix() \
        in rows[0]["image_paths"]


def test_etsy_data_available_reads_all_env_sources(tmp_path, monkeypatch):
    from gui import tasks

    root_env = tmp_path / "root.env"
    oauth_env = tmp_path / "oauth.env"
    root_env.write_text("ETSY_API_KEY=root-key\n", encoding="utf-8")
    oauth_env.write_text("", encoding="utf-8")
    monkeypatch.setattr(core, "ENV_PATH", root_env)
    monkeypatch.setattr(core, "OAUTH_ENV_PATH", oauth_env)
    monkeypatch.delenv("ETSY_API_KEY", raising=False)

    assert tasks.etsy_data_available() is True  # kořenový .env

    root_env.write_text("", encoding="utf-8")
    oauth_env.write_text("ETSY_API_KEY=oauth-key\n", encoding="utf-8")
    assert tasks.etsy_data_available() is True  # oauth/.env

    oauth_env.write_text("", encoding="utf-8")
    assert tasks.etsy_data_available() is False

    monkeypatch.setenv("ETSY_API_KEY", "env-key")
    assert tasks.etsy_data_available() is True  # proměnná prostředí


def test_etsy_page_renders_and_test_connection(client, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "test_etsy_connection", lambda: {"ok": True, "message": "Připojeno", "shop": "test-shop"})

    page = client.get("/etsy")
    assert page.status_code == 200 and "Etsy" in page.text

    result = client.post("/etsy/test")
    assert result.status_code == 200 and "Připojeno" in result.text


def test_settings_paths_saved_and_applied(client, tmp_path, monkeypatch):
    from gui import core, products as products_mod

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"prices": {"single": 5.9}}), encoding="utf-8")
    monkeypatch.setattr(core, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "OAUTH_ENV_PATH", tmp_path / "oauth.env")

    warehouse = tmp_path / "wh"
    queue = tmp_path / "q"
    saved = client.post("/settings", data={"path__warehouse": str(warehouse), "path__input_queue": str(queue),
                                           "path__archive": ""}, follow_redirects=False)
    assert saved.status_code == 303 and "kind=ok" in saved.headers["location"]
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert cfg["paths"] == {"warehouse": str(warehouse), "input_queue": str(queue)}
    assert core.SINGLES_DIR == warehouse / "Singles" and core.BUNDLES_DIR == warehouse / "Bundles"
    assert core.TO_EDIT_DIR == queue / "_To_Edit"
    assert products_mod.KINDS["single"][1] == warehouse / "Singles"

    from automation import super_robot as sr
    assert sr.SINGLES_DIR == str(warehouse / "Singles") and sr.TO_EDIT_DIR == str(queue / "_To_Edit")

    empty = client.post("/settings", data={"path__warehouse": "", "path__input_queue": "", "path__archive": ""},
                        follow_redirects=False)
    assert empty.status_code == 303
    assert "paths" not in json.loads(cfg_path.read_text(encoding="utf-8"))  # prázdné = výchozí

    page = client.get("/settings")
    assert page.status_code == 200 and "Vstupní fronta" in page.text


def test_settings_rejects_path_outside_project(client, tmp_path, monkeypatch):
    from gui import core

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(core, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "OAUTH_ENV_PATH", tmp_path / "oauth.env")

    rejected = client.post("/settings", data={"path__warehouse": "../outside"}, follow_redirects=False)
    assert rejected.status_code == 200 and "mimo projekt" in rejected.text
    assert json.loads(cfg_path.read_text(encoding="utf-8")) == {}


def test_mockup_art_from_queue_and_save_to_product(client, tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("automation.super_robot")
    from PIL import Image

    from gui import mockups, products as products_mod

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
    Image.new("RGB", (40, 40), "blue").save(queue / "Batch_1_Art.png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)

    base = tmp_path / "singles"
    product = base / "SP-1-S_Melnik"
    (product / "03_Metadata").mkdir(parents=True)
    (product / "03_Metadata" / "listing_data.json").write_text(
        json.dumps({"sku": "SP-1-S", "title": "Melnik", "pricing": {"amount": 5.9, "currency": "EUR"}}),
        encoding="utf-8")
    monkeypatch.setitem(products_mod.KINDS, "single", ("Single", base))

    page = client.get("/mockups?template=t1.png")
    assert page.status_code == 200 and "Použít z fronty" in page.text and "Uložit mockup k produktu" in page.text

    bad = client.post("/mockups/art/queue", data={"name": "../etc/passwd", "template": "t1.png"},
                      follow_redirects=False)
    assert bad.status_code == 303 and "nenalezen" in unquote(bad.headers["location"])

    taken = client.post("/mockups/art/queue", data={"name": "Batch_1_Art.png", "template": "t1.png"},
                        follow_redirects=False)
    assert taken.status_code == 303 and (tmp_path / "preview" / "art.png").is_file()

    saved = client.post("/mockups/save-to-product",
                        data={"kind": "single", "folder": "SP-1-S_Melnik", "template": "t1.png"},
                        follow_redirects=False)
    assert saved.status_code == 303 and "99_Mockup_t1" in unquote(saved.headers["location"])
    saved_files = list((product / "02_Marketing_Assets").glob("99_Mockup_*.jpg"))
    assert len(saved_files) == 1 and saved_files[0].stat().st_size > 0

    again = client.post("/mockups/save-to-product",
                        data={"kind": "single", "folder": "SP-1-S_Melnik", "template": "t1.png"},
                        follow_redirects=False)
    assert again.status_code == 303
    assert len(list((product / "02_Marketing_Assets").glob("99_Mockup_*.jpg"))) == 2  # nepřepisuje

    missing = client.post("/mockups/save-to-product",
                          data={"kind": "single", "folder": "SP-9-S_Nope", "template": "t1.png"},
                          follow_redirects=False)
    assert missing.status_code == 303 and "Produkt nenalezen" in unquote(missing.headers["location"])


def test_generate_bundle_task_flow(client, monkeypatch):
    from gui import tasks

    monkeypatch.setattr(tasks, "missing_keys", lambda keys: [k for k in keys if k == "POLLINATIONS_API_KEY"])
    blocked = client.post("/generate/bundle", data={"theme": "Melnik"}, follow_redirects=False)
    assert blocked.status_code == 303 and "POLLINATIONS" in blocked.headers["location"]

    monkeypatch.setattr(tasks, "missing_keys", lambda keys: [])
    monkeypatch.setattr(tasks, "generate_bundle", lambda theme="": f"hotovo: {theme}")
    started = client.post("/generate/bundle", data={"theme": "Melnik"}, follow_redirects=False)
    assert started.status_code == 303
    job_id = started.headers["location"].rsplit("/", 1)[1]

    import time as _time
    from src import jobs
    end = _time.time() + 5
    page = None
    while _time.time() < end:
        page = client.get(f"/jobs/{job_id}")
        if "hotovo: Melnik" in page.text:
            break
        _time.sleep(0.02)
    assert page is not None and "hotovo: Melnik" in page.text


def test_solo_queue_task_flow_and_delete(client, tmp_path, monkeypatch):
    from gui import tasks

    queue_dir = tmp_path / "queue"
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)

    empty = client.post("/generate/solo", data={}, follow_redirects=False)
    assert empty.status_code == 303 and "prázdná" in unquote(empty.headers["location"])

    (queue_dir / "Batch_1").mkdir(parents=True)
    (queue_dir / "Batch_1" / "art1.png").write_bytes(b"img")
    (queue_dir / "art2.png").write_bytes(b"img")
    monkeypatch.setattr(tasks, "process_queue", lambda: "Vytvořeno 2 produktů, selhalo 0.")
    started = client.post("/generate/solo", data={"n": "2", "file_0": "art2.png", "topic_0": "misty forest",
                                                  "file_1": "Batch_1/art1.png", "topic_1": ""},
                          follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")
    job_id = started.headers["location"].rsplit("/", 1)[1]

    import time as _time
    from src import jobs
    end = _time.time() + 5
    page = None
    while _time.time() < end:
        page = client.get(f"/jobs/{job_id}")
        if "Vytvořeno 2 produktů" in page.text:
            break
        _time.sleep(0.02)
    assert page is not None and "Vytvořeno 2 produktů, selhalo 0." in page.text

    bad = client.post("/generate/queue/delete", data={"name": "../evil.png"}, follow_redirects=False)
    assert bad.status_code == 303 and "nenalezen" in unquote(bad.headers["location"])

    deleted = client.post("/generate/queue/delete", data={"name": "Batch_1/art1.png"}, follow_redirects=False)
    assert deleted.status_code == 303 and "odebrán z fronty" in unquote(deleted.headers["location"])
    assert not (queue_dir / "Batch_1" / "art1.png").exists()
    assert not (queue_dir / "Batch_1").exists()  # prázdná podsložka Batch_* uklizena
    assert "art1" not in tasks.load_topics()  # téma smazaného souboru odstraněno
    assert [i["name"] for i in tasks.queue_files()] == ["art2.png"]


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


def test_jobs_api_returns_items(client):
    response = client.get("/jobs/api")
    assert response.status_code == 200
    data = response.json()
    assert "items" in data and "active" in data

    def work():
        return "ok"

    job = jobs.get_manager().submit("api-test", work)
    import time as _time
    end = _time.time() + 5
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


def test_product_publish_preview_blocks_incomplete_seo(client, tmp_path, monkeypatch):
    path = _make_product(tmp_path, monkeypatch)
    meta_path = path / "03_Metadata" / "listing_data.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["seo_tags"] = ["wall art", "digital download"]
    meta["seo_generated"] = False
    (path / "02_Marketing_Assets").mkdir()
    (path / "02_Marketing_Assets" / "mockup.png").write_bytes(b"img")
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    page = client.get("/products/single/SP-1-S")
    assert page.status_code == 200
    assert "Neúplné SEO" in page.text
    assert "Vypadá to v pořádku" not in page.text


def test_queue_thumbnail_endpoint(client, tmp_path, monkeypatch):
    from PIL import Image

    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue_dir)
    Image.new("RGB", (400, 200), "red").save(queue_dir / "art.png")

    thumb = client.get("/generate/queue/thumb", params={"name": "art.png"})
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    assert thumb.content.startswith(b"\xff\xd8")  # JPEG

    missing = client.get("/generate/queue/thumb", params={"name": "../evil.png"})
    assert missing.status_code == 404


def test_settings_print_sizes_saved_and_validated(client, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")

    ok = client.post("/settings", data={"print_sizes": "12x12, 16x20"}, follow_redirects=False)
    assert ok.status_code == 303
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert cfg["image"]["print_sizes"] == ["12x12", "16x20"]

    page = client.get("/settings")
    assert 'value="12x12, 16x20"' in page.text

    bad = client.post("/settings", data={"print_sizes": "12 cm"})
    assert bad.status_code == 200 and "12x12" in bad.text  # chyba se zobrazí, config se nepřepíše

    cleared = client.post("/settings", data={"print_sizes": ""}, follow_redirects=False)
    assert cleared.status_code == 303
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert "print_sizes" not in cfg.get("image", {})

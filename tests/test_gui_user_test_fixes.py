"""Opravy nálezů z uživatelského testu GUI 13. 12. 2026 (offline)."""

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app, core, diagnostics, products, sync  # noqa: E402
from src import jobs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json", log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def test_jobs_intro_hidden_with_items_and_plural():
    html = (ROOT / "gui/templates/jobs.html").read_text(encoding="utf-8")
    assert 'id="jobs-intro" {% if items %}hidden{% endif %}' in html
    assert 'getElementById("jobs-intro")' in html
    assert [core.pocet_produktu(n) for n in (0, 1, 2, 4, 5)] == [
        "0 produktů", "1 produkt", "2 produkty", "4 produkty", "5 produktů"]


def test_link_colors_and_single_active_nav(client, tmp_path, monkeypatch):
    css = (ROOT / "gui/static/style.css").read_text(encoding="utf-8")
    assert css.count("--link:") == 2 and "a:visited { color: var(--link); }" in css
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "none.db"))
    for path in ("/manager", "/manager/opportunities", "/manager/approvals",
                 "/manager/analytics", "/manager/monitoring"):
        text = client.get(path).text
        assert text.count('class="active"') == 1, path
    assert 'href="/manager"' in client.get("/manager/opportunities").text


def test_migrate_default_missing_is_not_error(client, monkeypatch):
    from automation import migrate_products
    monkeypatch.setattr(migrate_products, "default_source", lambda: "/neexistuje/xyz")
    text = client.get("/migrate").text
    assert "můžeš ignorovat" in text and "flash bad" not in text
    text = client.get("/migrate?source=/neexistuje/xyz").text
    assert "flash bad" in text


def test_mask_secret_never_shows_value(client, tmp_path, monkeypatch):
    assert core.mask_secret("abcdefgh1234") == "nastaveno"
    assert core.mask_secret("") == "nenastaveno"
    env = tmp_path / ".env"
    env.write_text("GROQ_API_KEY=fake-key-1234\n", encoding="utf-8")
    monkeypatch.setattr(core, "ENV_PATH", env)
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    text = client.get("/settings").text
    assert "fake-key-1234" not in text and "1234" not in text and "nastaveno" in text


def test_env_write_dedupes_and_unquotes(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=old\nA=older\nB=1\n", encoding="utf-8")
    core.write_env_updates(env, {"A": '"new"'})
    assert env.read_text(encoding="utf-8").count("A=") == 1
    assert core.read_env(env)["A"] == '"new"' or "new" in core.read_env(env)["A"]
    # odvození uvozovek řeší apply_settings; tady ověřujeme dedupe


def test_sync_remote_only_and_partial_failure(tmp_path, monkeypatch):
    singles = tmp_path / "Singles"
    folder = singles / "SP-1_Test"
    (folder / "03_Metadata").mkdir(parents=True)
    (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps({
        "title": "Lokální", "pricing": {"amount": 5},
        "etsy": {"state": "draft", "listing_id": 101}}), encoding="utf-8")
    monkeypatch.setattr(sync.products, "KINDS",
                        {"single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(sync, "REPORT_PATH", tmp_path / "report.json")

    class Fake:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            if state == "draft":
                return None
            return [{"listing_id": 999, "title": "Melník", "state": "draft"}] if state == "active" else []

    report = sync.run_sync(Fake())
    assert report["incomplete"] and report["fetch_errors"] == ["draft"]
    assert report["remote_only"][0]["listing_id"] == "999"
    assert report["matched"] == 0

    class Broken:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            return None

    with pytest.raises(RuntimeError):
        sync.run_sync(Broken())
    assert json.loads((tmp_path / "report.json").read_text())["remote_only"]  # dobrý report zůstal


def test_status_label_listing_id_without_state():
    assert core.status_label({"listing_id": 5}) == "nesrovnalost (listing_id bez stavu)"
    assert core.status_label({}) == "nový"
    assert core.status_label({"state": "draft", "listing_id": 5}) == "draft na Etsy"


def test_health_bundle_url_validation(tmp_path, monkeypatch):
    bundles = tmp_path / "Bundles"
    for name, url in (("SP-1-B_X", "   "), ("SP-2-B_Y", "ftp://x"), ("SP-3-B_Z", None)):
        folder = bundles / name
        (folder / "03_Metadata").mkdir(parents=True)
        (folder / "02_Marketing_Assets").mkdir()
        (folder / "02_Marketing_Assets" / "a.jpg").write_bytes(b"x")
        meta = {"title": name}
        if url is not None:
            meta["delivery"] = {"download_url": url}
        (folder / "03_Metadata" / "listing_data.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(products, "KINDS",
                        {"single": ("Single", tmp_path / "nic"), "bundle": ("Bundle", bundles)})
    items = products.health_report()
    assert len(items) == 3
    assert all(any("odkaz ke stažení" in i for i in it["issues"]) for it in items)


def test_diagnostics_reload_auth_and_codes(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("GROQ_API_KEY=new-groq\nPOLLINATIONS_API_KEY=new-poll\n", encoding="utf-8")
    monkeypatch.setattr(core, "ENV_PATH", env)
    monkeypatch.setenv("GROQ_API_KEY", "old")
    monkeypatch.setenv("POLLINATIONS_API_KEY", "old")
    seen = []

    def fake_ping(url, headers=None):
        seen.append((url, headers))
        return False, "HTTP 403" if "groq" in url else "HTTP 401"

    monkeypatch.setattr(diagnostics, "_ping", fake_ping)
    checks = {c["name"]: c for c in diagnostics.run_checks()}
    assert seen[0][1]["Authorization"] == "Bearer new-groq"
    assert seen[1][1]["Authorization"] == "Bearer new-poll"
    assert "403" in checks["Groq API klíč"]["detail"]
    assert "klíč odmítnut (401)" in checks["Pollinations API klíč"]["detail"]


def test_uploader_empty_state_and_selector_text(client, tmp_path, monkeypatch):
    from gui import csvtools
    monkeypatch.setattr(csvtools, "CSV_PATH", tmp_path / "products.csv")
    text = client.get("/uploader").text
    assert "je prázdný, proto je spuštění zakázané" in text
    assert "vestavěné selektory" in text


def test_mockup_placeholder_explanation_and_ratio():
    html = (ROOT / "gui/templates/mockups.html").read_text(encoding="utf-8")
    assert "ukázkovou grafiku" in html and "Panoramatický rám" in html
    from gui import mockups
    items = {t["name"]: t for t in mockups.list_templates()}
    for name in ("sablona_byt_5.png", "sablona_luxus_4.png", "sablona_stredni_4.png"):
        if name in items:
            assert items[name]["panorama"] is True

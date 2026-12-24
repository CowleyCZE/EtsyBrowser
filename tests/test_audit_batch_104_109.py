"""Body 104–109: auditní dávka 22. 12. 2026 (offline, bez sítě).

104 diagnostika/monitoring po pravdě, 105 Selector Recorder,
106 serverová validace GUI, 107 datová odolnost,
108 limity generování/uploaderu, 109 konfigurace/závislosti/docs.
"""

# ======================================================================
# test_batch_104_105.py
# ======================================================================

import json
import os
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Bod 104: diagnostika offline vs. síťová
# ---------------------------------------------------------------------------

@pytest.fixture
def diag_env(tmp_path, monkeypatch):
    """Izolovaná diagnostika: prázdný .env/config/token, klíče v prostředí."""
    from gui import core, diagnostics

    monkeypatch.setattr(core, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "TOKEN_FILE", tmp_path / "tokens.json")
    for name in ("GROQ_API_KEY", "OPENROUTER_API_KEY",
                 "POLLINATIONS_API_KEY", "ETSY_API_KEY"):
        monkeypatch.setenv(name, "test-klic")
    monkeypatch.delenv("POLLINATIONS_MODEL", raising=False)
    return diagnostics


def _zakaz_sit(monkeypatch, diagnostics):
    def _boom(*args, **kwargs):
        raise AssertionError("offline diagnostika nesmí volat síť")

    monkeypatch.setattr(diagnostics, "_ping", _boom)
    monkeypatch.setattr(diagnostics, "_openrouter_key_check", _boom)
    monkeypatch.setattr(diagnostics, "_fetch_json", _boom)


def test_104_offline_diagnostika_bez_sitovych_volani(diag_env, monkeypatch):
    diagnostics = diag_env
    _zakaz_sit(monkeypatch, diagnostics)
    pred = dict(os.environ)

    checks = {c["name"]: c for c in diagnostics.run_checks(network=False)}

    assert all(c["network"] is False for c in checks.values())
    for name in ("Groq API klíč", "OpenRouter API klíč (záloha textů)",
                 "Pollinations API klíč"):
        assert checks[name]["ok"] is True
        assert "offline" in checks[name]["detail"]
        assert "platí" not in checks[name]["detail"]  # platnost se netvrdí
    zustatek = checks["Pollinations zůstatek (Pollen)"]
    assert "offline" in zustatek["detail"]
    # Čtecí operace nemění prostředí procesu.
    assert dict(os.environ) == pred


def test_104_mcp_gui_diagnostics_vychozi_offline(diag_env, monkeypatch,
                                                tmp_path):
    diagnostics = diag_env
    _zakaz_sit(monkeypatch, diagnostics)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "chybi.db"))
    from mcp_server import service_layer

    result = service_layer.call_tool("gui_diagnostics", {})

    assert result.ok, result.error
    assert result.data
    assert all(c["network"] is False for c in result.data)


def test_104_sitova_diagnostika_negeneruje(diag_env, monkeypatch):
    diagnostics = diag_env
    pingy = []
    monkeypatch.setattr(
        diagnostics, "_ping",
        lambda url, headers=None: (pingy.append(url), (True, "HTTP 200"))[1])
    monkeypatch.setattr(
        diagnostics, "_openrouter_key_check",
        lambda key: (True, "Klíč platí."))
    monkeypatch.setattr(
        diagnostics, "_fetch_json",
        lambda url, headers=None: ({"balance": 2.5}, "HTTP 200"))

    checks = {c["name"]: c for c in diagnostics.run_checks(network=True)}

    # Jen negenerující GET endpointy; generování obrázku nikdy.
    assert pingy == [diagnostics.GROQ_MODELS_URL,
                     diagnostics.POLLINATIONS_BALANCE_URL]
    assert all("/image/" not in url for url in pingy)
    assert not hasattr(diagnostics, "POLLINATIONS_URL")
    for name in ("Groq API klíč", "OpenRouter API klíč (záloha textů)",
                 "Pollinations API klíč", "Pollinations zůstatek (Pollen)"):
        assert checks[name]["network"] is True
        assert checks[name]["ok"] is True


def test_104_diagnostika_cte_ulozene_klice_bez_mutace_env(
        diag_env, monkeypatch, tmp_path):
    diagnostics = diag_env
    from gui import core

    (tmp_path / ".env").write_text("GROQ_API_KEY=ulozeny-klic\n",
                                   encoding="utf-8")
    monkeypatch.setenv("GROQ_API_KEY", "stary-klic")
    seen = []
    monkeypatch.setattr(
        diagnostics, "_ping",
        lambda url, headers=None: (seen.append(headers), (True, "HTTP 200"))[1])
    monkeypatch.setattr(diagnostics, "_openrouter_key_check",
                        lambda key: (True, "Klíč platí."))
    monkeypatch.setattr(diagnostics, "_fetch_json",
                        lambda url, headers=None: ({"balance": 1}, "HTTP 200"))

    diagnostics.run_checks(network=True)

    # Testuje právě uložený klíč z .env, ale os.environ nepřepíše.
    assert seen[0]["Authorization"] == "Bearer ulozeny-klic"
    assert os.environ["GROQ_API_KEY"] == "stary-klic"
    assert core.ENV_PATH == tmp_path / ".env"


def test_104_anotace_gui_diagnostics_readonly_openworld():
    import asyncio

    from mcp_server import server as mcp_server_mod

    mcp = mcp_server_mod.build_mcp()
    tool = asyncio.run(mcp.get_tool("gui_diagnostics"))
    # Výchozí offline + negenerující GET = read-only, ale open-world.
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.openWorldHint is True
    assert "gui_diagnostics" not in mcp_server_mod.WRITE_TOOLS


# ---------------------------------------------------------------------------
# Bod 104: monitoring klíčů a cloud exportu
# ---------------------------------------------------------------------------

@pytest.fixture
def manager_db(tmp_path):
    from manager import db

    path = tmp_path / "manager.db"
    db.migrate(path)
    return path


def _monitoring(manager_db, tmp_path, env, now=None):
    from manager import monitoring

    return monitoring.run_monitoring(
        manager_db, backup_dir=tmp_path / "backups", env=env,
        cloud_export_dir=tmp_path / "cloud-export", now=now)


def test_104_monitoring_nove_klice(manager_db, tmp_path):
    from manager import monitoring

    assert {"OPENROUTER_API_KEY", "ETSY_SHARED_SECRET",
            "ETSY_SHOP_ID"} <= set(monitoring.KEY_ENV_NAMES)

    chybi = _monitoring(manager_db, tmp_path, env={})
    severities = {c["name"]: c["severity"] for c in chybi["checks"]}
    for name in ("OPENROUTER_API_KEY", "ETSY_SHARED_SECRET", "ETSY_SHOP_ID"):
        assert severities[f"Klíč {name}"] == "warn"

    env = {name: "hodnota-klice" for name in monitoring.KEY_ENV_NAMES}
    plny = _monitoring(manager_db, tmp_path, env=env)
    severities = {c["name"]: c["severity"] for c in plny["checks"]}
    for name in monitoring.KEY_ENV_NAMES:
        assert severities[f"Klíč {name}"] == "ok"
    assert "hodnota-klice" not in json.dumps(plny)


def test_104_monitoring_bez_openrouter_a_stary_export_warn(
        manager_db, tmp_path):
    from manager import cloud_backup, monitoring

    now = datetime(2026, 12, 22, 12, 0, 0)
    cloud_backup.create_export_bundle(
        manager_db, tmp_path / "cloud-export",
        now=now - timedelta(days=10))
    env = {name: "x" for name in monitoring.KEY_ENV_NAMES
           if name != "OPENROUTER_API_KEY"}

    result = _monitoring(manager_db, tmp_path, env=env, now=now)

    severities = {c["name"]: c["severity"] for c in result["checks"]}
    assert severities["Klíč OPENROUTER_API_KEY"] == "warn"
    assert severities["Cloud export zálohy"] == "warn"
    cloud = next(c for c in result["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert "starý" in cloud["detail"] and "verify OK" in cloud["detail"]


def test_104_monitoring_cloud_export_chybi_cerstvy_poskozeny(
        manager_db, tmp_path):
    from manager import cloud_backup, monitoring

    env = {name: "x" for name in monitoring.KEY_ENV_NAMES}
    now = datetime(2026, 12, 22, 12, 0, 0)

    chybi = _monitoring(manager_db, tmp_path, env=env, now=now)
    cloud = next(c for c in chybi["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert cloud["severity"] == "warn"
    assert "Žádný cloud export" in cloud["detail"]

    bundle = cloud_backup.create_export_bundle(
        manager_db, tmp_path / "cloud-export", now=now - timedelta(days=1))
    # Monitoring vybírá balíček podle mtime; bez nastavení by skutečný
    # čas vytvoření souboru po poledni přebil poškozený balíček níže.
    stary = (now - timedelta(days=1)).timestamp()
    os.utime(bundle, (stary, stary))
    cerstvy = _monitoring(manager_db, tmp_path, env=env, now=now)
    cloud = next(c for c in cerstvy["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert cloud["severity"] == "ok"
    assert "verify OK" in cloud["detail"]

    # Poškozený (přepsaný) balíček: verify nesedí = WARN, ne pád.
    poskozeny = tmp_path / "cloud-export" / "etsybrowser-zaloha-20261222-120000.zip"
    with zipfile.ZipFile(bundle) as src, \
            zipfile.ZipFile(poskozeny, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            dst.writestr(name, data + b"x" if name == "manager.db" else data)
    os.utime(poskozeny, (now.timestamp(), now.timestamp()))
    vysledek = _monitoring(manager_db, tmp_path, env=env, now=now)
    cloud = next(c for c in vysledek["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert cloud["severity"] == "warn"
    assert "verify" in cloud["detail"]


def test_104_monitoring_sifrovany_cloud_export(manager_db, tmp_path):
    from manager import monitoring

    export = tmp_path / "cloud-export"
    export.mkdir()
    (export / "etsybrowser-zaloha-20261222-120000.zip.enc").write_bytes(b"x")
    env = {name: "x" for name in monitoring.KEY_ENV_NAMES}
    result = _monitoring(manager_db, tmp_path, env=env,
                         now=datetime(2026, 12, 22, 12, 0, 0))
    cloud = next(c for c in result["checks"]
                 if c["name"] == "Cloud export zálohy")
    # Šifrovaný balíček se pozná, ale bez hesla se netvrdí verify OK.
    assert cloud["severity"] == "warn"
    assert "šifrovaný" in cloud["detail"]


# ---------------------------------------------------------------------------
# Bod 105: zaznamenané selektory v uploaderu
# ---------------------------------------------------------------------------

def test_105_load_selectors_normalizace_a_fallback(tmp_path):
    from src import uploader

    soubor = tmp_path / "selectors.json"
    soubor.write_text(json.dumps({
        "_comment": "metadata",
        "title_input": {
            "primary": "#muj-titulek",
            "fallback": ["input[name='title']", "#muj-titulek",
                         "button:contains('Uložit')", "", 42],
            "xpath": "//input[@id='titulek']",
        },
        "price_input": "#moje-cena",
        "tags_input": ["#muj-tag", "#muj-tag"],
        "quantity_input": {"primary": "", "fallback": [], "xpath": ""},
        "save_draft_button": {"primary": None, "fallback": "rozbite"},
    }), encoding="utf-8")

    selectors = uploader.load_selectors(str(soubor))

    assert selectors["title_input"] == [
        "#muj-titulek", "input[name='title']", "//input[@id='titulek']"]
    assert selectors["price_input"] == ["#moje-cena"]
    assert selectors["tags_input"] == ["#muj-tag"]
    # Prázdné/neplatné záznamy se vynechají (platí vestavěné).
    assert "quantity_input" not in selectors
    assert "save_draft_button" not in selectors

    # Chybějící soubor, neplatný JSON i ne-objekt = prázdný výsledek.
    assert uploader.load_selectors(str(tmp_path / "neni.json")) == {}
    soubor.write_text("{neplatny", encoding="utf-8")
    assert uploader.load_selectors(str(soubor)) == {}
    soubor.write_text("[1, 2]", encoding="utf-8")
    assert uploader.load_selectors(str(soubor)) == {}


class _FakeElement:
    def is_displayed(self):
        return True


class _FakeDriver:
    """Driver, který prvky najde jen podle zadaných selektorů."""

    def __init__(self, nalezitelne):
        self.nalezitelne = nalezitelne  # selektor -> element
        self.dotazy = []

    def find_elements(self, by, selector):
        self.dotazy.append((by, selector))
        element = self.nalezitelne.get(selector)
        return [element] if element is not None else []


def _uploader(tmp_path, selectors_data):
    from src import uploader

    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    selectors = tmp_path / "selectors.json"
    selectors.write_text(json.dumps(selectors_data), encoding="utf-8")
    return uploader.EtsyUploader(config_path=str(config),
                                 selectors_file=str(selectors))


def test_105_upload_pouzije_zaznamenane_selektory(tmp_path):
    instance = _uploader(tmp_path, {
        "login_email": {"primary": "#muj-email", "fallback": [], "xpath": ""},
        "title_input": {"primary": "#muj-titulek", "fallback": [],
                        "xpath": "//input[@id='titulek']"},
        "save_draft_button": {"primary": "#muj-draft", "fallback": [],
                              "xpath": ""},
        "publish_button": {"primary": "#publikovat", "fallback": [],
                           "xpath": ""},
    })
    titulek, draft, email = _FakeElement(), _FakeElement(), _FakeElement()
    driver = _FakeDriver({"#muj-titulek": titulek, "#muj-draft": draft,
                          "#muj-email": email})
    instance.driver = driver

    # Zaznamenané kandidáty jdou před vestavěné, vestavěné zůstávají.
    assert instance.F_TITLE[0] == "#muj-titulek"
    assert "#listing-title-input" in instance.F_TITLE
    assert instance._wait_any(instance.F_TITLE, 0) is titulek
    assert driver.dotazy[0] == ("css selector", "#muj-titulek")
    assert instance._find_any(instance.F_SAVE_DRAFT) is draft
    assert instance._visible(instance._login_email_css) is email

    # publish_button se nikdy nepoužije (Selenium jen draft, bod 94).
    vsechny = (instance.F_TITLE + instance.F_DESC + instance.F_PRICE
               + instance.F_QTY + instance.F_TAGS + instance.F_PHOTO_INPUT
               + instance.F_SAVE_DRAFT + instance._login_email_css
               + instance._login_password_css + instance._login_button_css)
    assert "#publikovat" not in vsechny


def test_105_fallback_na_vestavene_kdyz_zaznamenany_nenajde(tmp_path):
    instance = _uploader(tmp_path, {
        "title_input": {"primary": "#neexistujici", "fallback": [],
                        "xpath": ""},
    })
    titulek = _FakeElement()
    driver = _FakeDriver({"#listing-title-input": titulek})
    instance.driver = driver

    assert instance._find_any(instance.F_TITLE) is titulek
    # Nejdřív zaznamenaný, pak vestavěné kandidáty.
    assert [s for _by, s in driver.dotazy] == [
        "#neexistujici", "#listing-title-input"]


def test_105_neplatne_zaznamy_nechaji_vestavene(tmp_path):
    from src import uploader

    instance = _uploader(tmp_path, {
        "title_input": {"primary": "button:contains('Titulek')",
                        "fallback": [], "xpath": "relativni/cesta"},
        "price_input": {"primary": "", "fallback": [], "xpath": ""},
    })

    assert instance.F_TITLE == uploader.EtsyUploader.F_TITLE
    assert instance.F_PRICE == uploader.EtsyUploader.F_PRICE
    assert instance._login_email_css == uploader.EtsyUploader.LOGIN_EMAIL_CSS


def test_105_selectors_status_a_dokumentace(tmp_path, monkeypatch):
    from gui import csvtools

    soubor = tmp_path / "selectors.json"
    soubor.write_text(json.dumps({
        "title_input": {"primary": "#titulek"},
        "price_input": {"primary": ""},
        "_version": "1.0",
    }), encoding="utf-8")
    monkeypatch.setattr(csvtools, "SELECTORS_PATH", soubor)
    status = csvtools.selectors_status()
    assert status == {"total": 2, "empty": 1, "filled": 1, "found": True}

    # UI/docs už netvrdí, že upload zaznamenané selektory nepoužívá.
    sablona = (ROOT / "gui/templates/uploader.html").read_text(
        encoding="utf-8")
    navod = (ROOT / "SELECTOR_RECORDER.md").read_text(encoding="utf-8")
    assert "zatím nepoužívá" not in sablona
    assert "ho neovlivňují" not in navod
    assert "přednostně" in sablona and "přednostně" in navod

# ======================================================================
# test_batch_106.py
# ======================================================================

import json
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from gui import core  # noqa: E402
from gui import csvtools  # noqa: E402
from gui import products as products_mod  # noqa: E402
from gui import sync  # noqa: E402
from gui import tasks  # noqa: E402
from gui import watchdog  # noqa: E402
from src import jobs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


@pytest.fixture
def started(monkeypatch):
    """Zachytí zakládání úloh místo skutečného spuštění."""
    calls = []

    def fake_start(name, func, args=()):
        calls.append((name, func, args))
        return SimpleNamespace(id="test-job")

    monkeypatch.setattr(gui_app, "_start_job", fake_start)
    return calls


@pytest.fixture
def no_db_links(monkeypatch):
    monkeypatch.setattr(core, "db_links",
                        lambda: {"by_sku": {}, "by_folder": {},
                                 "db_error": False})


def _make_product(tmp_path, monkeypatch, folder="SP-261212-01-S_Test",
                  kind="single", meta=None, ready=True):
    base = tmp_path / ("singles" if kind == "single" else "bundles")
    path = base / folder
    (path / "03_Metadata").mkdir(parents=True)
    if meta is None:
        meta = {"sku": "SP-261212-01-S", "title": "Test Art",
                "seo_tags": ["wall art"],
                "pricing": {"amount": 5.9, "currency": "EUR"}}
        if not ready:
            meta = {"sku": "SP-261212-01-S",
                    "pricing": {"amount": 5.9, "currency": "EUR"}}
    (path / "03_Metadata" / "listing_data.json").write_text(
        json.dumps(meta), encoding="utf-8")
    if ready:
        (path / "02_Marketing_Assets").mkdir()
        (path / "02_Marketing_Assets" / "mockup.png").write_bytes(b"img")
        (path / "04_Delivery").mkdir()
        (path / "04_Delivery" / "print.zip").write_bytes(b"zip")
    monkeypatch.setitem(products_mod.KINDS, "single",
                        ("Single", tmp_path / "singles"))
    monkeypatch.setitem(products_mod.KINDS, "bundle",
                        ("Bundle", tmp_path / "bundles"))
    return path


# --- Publish bez preview ready -------------------------------------------

def test_publish_bez_preview_ready_odmitnut_bez_ulohy(
        client, tmp_path, monkeypatch, started, no_db_links):
    _make_product(tmp_path, monkeypatch, ready=False)
    response = client.post("/products/single/SP-261212-01-S_Test/publish",
                           follow_redirects=False)
    assert response.status_code == 303
    assert "/jobs/" not in response.headers["location"]
    assert started == []
    page = client.get(response.headers["location"])
    assert "není připravený" in page.text
    assert "Chybí titulek" in page.text


def test_publish_ready_zalozi_ulohu(
        client, tmp_path, monkeypatch, started, no_db_links):
    _make_product(tmp_path, monkeypatch, ready=True)
    response = client.post("/products/single/SP-261212-01-S_Test/publish",
                           follow_redirects=False)
    assert response.headers["location"] == "/jobs/test-job"
    assert len(started) == 1


# --- Generování bez klíčů -------------------------------------------------

def test_generovani_bez_klicu_odmitnuto_bez_ulohy(
        client, tmp_path, monkeypatch, started):
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "OAUTH_ENV_PATH", tmp_path / "none-oauth.env")
    for key in ("GROQ_API_KEY", "POLLINATIONS_API_KEY", "ETSY_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for url, data in (
            ("/generate/bundle", {"theme": "les"}),
            ("/generate/list", {}),
            ("/generate/variants", {"prompt": "les", "count": "3"}),
            ("/generate/research", {"theme": "les"})):
        response = client.post(url, data=data, follow_redirects=False)
        assert response.status_code == 303, url
        assert "/jobs/" not in response.headers["location"], url
    assert started == []


# --- Uploader / Recorder / migrace bez potvrzení a podmínek ---------------

def test_uploader_bez_potvrzeni_a_bez_udaju_odmitnut(
        client, tmp_path, monkeypatch, started):
    csv_path = tmp_path / "products.csv"
    csv_path.write_text('title,description,price,quantity\n"A","d",5.5,3\n',
                        encoding="utf-8")
    monkeypatch.setattr(csvtools, "CSV_PATH", csv_path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    for key in ("ETSY_EMAIL", "ETSY_PASSWORD"):
        monkeypatch.delenv(key, raising=False)

    bez_potvrzeni = client.post("/uploader/run", data={"mode": "headless"},
                                follow_redirects=False)
    assert "/jobs/" not in bez_potvrzeni.headers["location"]

    # S potvrzením, ale bez přihlašovacích údajů (UI tlačítko zakazuje).
    bez_udaju = client.post(
        "/uploader/run", data={"confirm": "on", "mode": "headless"},
        follow_redirects=False)
    assert "/jobs/" not in bez_udaju.headers["location"]
    page = client.get(bez_udaju.headers["location"])
    assert "ETSY_EMAIL" in page.text

    assert started == []

    # Recorder uložené údaje nepotřebuje (ruční přihlášení
    # v prohlížeči): bez potvrzení odmítne, s potvrzením spustí
    # i bez údajů a tlačítko v UI není zakázané.
    recorder_bez = client.post(
        "/uploader/recorder", data={"url": "https://www.etsy.com/"},
        follow_redirects=False)
    assert "/jobs/" not in recorder_bez.headers["location"]
    recorder = client.post(
        "/uploader/recorder",
        data={"confirm": "on", "url": "https://www.etsy.com/"},
        follow_redirects=False)
    assert recorder.headers["location"] == "/jobs/test-job"
    assert len(started) == 1
    page = client.get("/uploader")
    assert "Spustit Recorder</button>" in page.text
    assert "disabled>Spustit Recorder" not in page.text


def test_migrace_bez_potvrzeni_a_bez_todo_odmitnuta(
        client, tmp_path, monkeypatch, started):
    source = tmp_path / "stare"
    source.mkdir()
    bez_potvrzeni = client.post("/migrate/run", data={"source": str(source)},
                                follow_redirects=False)
    assert "/jobs/" not in bez_potvrzeni.headers["location"]

    # Potvrzeno, ale není co migrovat (UI tlačítko zakazuje).
    prazdna = client.post(
        "/migrate/run", data={"source": str(source), "confirm": "on"},
        follow_redirects=False)
    assert "/jobs/" not in prazdna.headers["location"]
    page = client.get(prazdna.headers["location"])
    assert "Není co migrovat" in page.text
    assert started == []

    # S produktem k migraci úloha vznikne.
    (source / "produkt1").mkdir()
    (source / "produkt1" / "obraz.png").write_bytes(b"png")
    ok = client.post(
        "/migrate/run", data={"source": str(source), "confirm": "on"},
        follow_redirects=False)
    assert ok.headers["location"] == "/jobs/test-job"
    assert len(started) == 1


# --- Bulk: akce, limit, potvrzení, předkontrola vazeb ---------------------

def test_bulk_neplatna_akce_a_limit_odmitnuty(
        client, tmp_path, monkeypatch, started, no_db_links):
    _make_product(tmp_path, monkeypatch)
    neplatna = client.post(
        "/products/bulk",
        data={"action": "smazat", "pick": "single|SP-261212-01-S_Test"},
        follow_redirects=False)
    assert "/jobs/" not in neplatna.headers["location"]
    page = client.get(neplatna.headers["location"])
    assert "Neznámá hromadná akce" in page.text

    picks = [f"single|SP-{i}_Test" for i in range(tasks.BULK_MAX_ITEMS + 1)]
    nad_limit = client.post("/products/bulk",
                            data={"action": "zip", "pick": picks},
                            follow_redirects=False)
    assert "/jobs/" not in nad_limit.headers["location"]
    page = client.get(nad_limit.headers["location"])
    assert f"omezená na {tasks.BULK_MAX_ITEMS}" in page.text
    assert started == []


def test_bulk_draft_bez_potvrzeni_a_blokovane_produkty(
        client, tmp_path, monkeypatch, started, no_db_links):
    _make_product(tmp_path, monkeypatch, ready=True)
    _make_product(
        tmp_path, monkeypatch, folder="SP-261212-02-S_Vazba",
        meta={"sku": "SP-261212-02-S", "title": "Vazba",
              "seo_tags": ["wall art"],
              "pricing": {"amount": 5.9, "currency": "EUR"},
              "etsy": {"listing_id": 4242, "state": "draft"}})
    _make_product(tmp_path, monkeypatch, folder="SP-261212-03-S_Nehotovy",
                  ready=False)
    picks = ["single|SP-261212-01-S_Test", "single|SP-261212-02-S_Vazba",
             "single|SP-261212-03-S_Nehotovy"]

    bez_potvrzeni = client.post("/products/bulk",
                                data={"action": "draft", "pick": picks},
                                follow_redirects=False)
    assert "/jobs/" not in bez_potvrzeni.headers["location"]

    # S potvrzením předkontrola vypíše blokované a úlohu nezaloží
    # (žádné částečné nahrání připraveného produktu).
    blokovano = client.post(
        "/products/bulk",
        data={"action": "draft", "pick": picks, "confirm": "on"},
        follow_redirects=False)
    assert "/jobs/" not in blokovano.headers["location"]
    page = client.get(blokovano.headers["location"])
    assert "Blokované produkty" in page.text
    assert "SP-261212-02-S_Vazba" in page.text
    assert "už má listing_id 4242" in page.text
    assert "SP-261212-03-S_Nehotovy" in page.text
    assert started == []

    # Jen připravený produkt s potvrzením projde.
    ok = client.post(
        "/products/bulk",
        data={"action": "draft", "pick": picks[:1], "confirm": "on"},
        follow_redirects=False)
    assert ok.headers["location"] == "/jobs/test-job"
    assert len(started) == 1


def test_bulk_zip_duplicitni_vyber_jen_jednou(
        client, tmp_path, monkeypatch, started, no_db_links):
    _make_product(tmp_path, monkeypatch)
    response = client.post(
        "/products/bulk",
        data={"action": "zip",
              "pick": ["single|SP-261212-01-S_Test"] * 3},
        follow_redirects=False)
    assert response.headers["location"] == "/jobs/test-job"
    assert started[0][2][0] == ["single|SP-261212-01-S_Test"]


def test_bulk_action_validace_v_ulohach(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="Neznámá hromadná akce"):
        tasks.bulk_action(["single|X"], "smazat")
    with pytest.raises(RuntimeError, match="omezená na"):
        tasks.bulk_action([f"single|X{i}"
                           for i in range(tasks.BULK_MAX_ITEMS + 1)], "zip")
    calls = []
    monkeypatch.setattr(tasks, "prepare_archive_zip",
                        lambda path: calls.append(path) or path)
    _make_product(tmp_path, monkeypatch)
    summary = tasks.bulk_action(["single|SP-261212-01-S_Test"] * 2, "zip")
    assert "Hotovo 1, selhalo 0" in summary
    assert len(calls) == 1


# --- Aktivace bez nahraných souborů ---------------------------------------

def test_aktivace_bez_files_uploaded_odmitnuta(
        client, tmp_path, monkeypatch, started):
    _make_product(tmp_path, monkeypatch)
    monkeypatch.setattr(gui_app, "_publication_gate_error",
                        lambda path, folder: None)
    product = {"link_warning": "", "files_uploaded": False}
    monkeypatch.setattr(products_mod, "get_product",
                        lambda kind, folder: product)
    url = "/products/single/SP-261212-01-S_Test/activate"
    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert "/jobs/" not in response.headers["location"]
    assert started == []
    page = client.get(response.headers["location"])
    assert "files_uploaded" in page.text

    product["files_uploaded"] = True
    ok = client.post(url, data={"confirm": "on"}, follow_redirects=False)
    assert ok.headers["location"] == "/jobs/test-job"
    assert len(started) == 1


# --- Drobnosti: sync report, inactive label --------------------------------

def test_etsy_test_zachova_sync_report(client, tmp_path, monkeypatch):
    report_path = tmp_path / "sync_report.json"
    report_path.write_text(json.dumps({
        "synced_at": "2026-12-22 01:00", "local_with_listing": 2,
        "remote_listings": 3, "matched": 2, "remote_only": [],
        "updated": 1, "differences": []}), encoding="utf-8")
    monkeypatch.setattr(sync, "REPORT_PATH", report_path)
    monkeypatch.setattr(core, "test_etsy_connection",
                        lambda: {"ok": True, "message": "Spojení funguje.",
                                 "shop_name": "Test", "shop_id": 1})
    page = client.post("/etsy/test")
    assert page.status_code == 200
    assert "Poslední synchronizace" in page.text
    assert "2026-12-22 01:00" in page.text


def test_inactive_label_netvrdi_zverejneni(
        client, tmp_path, monkeypatch, no_db_links):
    _make_product(
        tmp_path, monkeypatch,
        meta={"sku": "SP-261212-01-S", "title": "Test Art",
              "seo_tags": ["wall art"],
              "pricing": {"amount": 5.9, "currency": "EUR"},
              "etsy": {"state": "inactive"}})
    page = client.get("/products/single/SP-261212-01-S_Test")
    assert "neaktivní (Etsy)" in page.text
    assert "není zveřejněný" in page.text
    assert "Listing je zveřejněn na Etsy" not in page.text

    listing = client.get("/products")
    assert "neaktivní (Etsy)" in listing.text  # i ve filtru stavů


# --- Drobnosti: vyčištění polí nastavení a mcp_health ----------------------

@pytest.fixture
def settings_env(tmp_path, monkeypatch):
    """Izolovaný config.json; cesty skladu se po testu vrátí."""
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(core, "OAUTH_ENV_PATH", tmp_path / "none-oauth.env")
    monkeypatch.setattr(watchdog, "restart", lambda: None)
    saved = (core.WAREHOUSE_DIR, core.SINGLES_DIR, core.BUNDLES_DIR,
             core.TO_EDIT_DIR, core.ARCHIVE_DIR, core._applied_paths)
    yield tmp_path / "config.json"
    (core.WAREHOUSE_DIR, core.SINGLES_DIR, core.BUNDLES_DIR,
     core.TO_EDIT_DIR, core.ARCHIVE_DIR, core._applied_paths) = saved


def test_nastaveni_prazdna_pole_vycisti_hodnoty(
        client, settings_env):
    settings_env.write_text(json.dumps({
        "prices": {"single": 5.9, "bundle": 9.9},
        "delay_min": 2, "delay_max": 5, "max_products_per_hour": 10,
        "etsy_url": "https://www.etsy.com/your/shops/me",
        "groq": {"model": "model-x", "timeout": 30, "max_retries": 2},
        "openrouter": {"enabled": True, "model": "m:free", "timeout": 20},
        "image": {"width": 1024, "height": 1536, "upscaler_timeout": 60},
        "research": {"min_price": 4.5, "max_price": 19.9, "candidates": 8},
    }), encoding="utf-8")

    response = client.post("/settings", data={
        "price_single": "", "delay_min": "", "max_products_per_hour": "",
        "etsy_url": "", "groq_model": "", "groq_timeout": "",
        "groq_max_retries": "", "openrouter_enabled": "on",
        "openrouter_model": "", "openrouter_timeout": "",
        "image_width": "", "image_upscaler_timeout": "",
        "research_min_price": "", "research_candidates": "",
    }, follow_redirects=False)
    assert response.status_code == 303
    cfg = core.read_config()
    assert cfg["prices"] == {"bundle": 9.9}  # chybějící pole ponechá
    assert "delay_min" not in cfg and cfg["delay_max"] == 5
    assert "max_products_per_hour" not in cfg
    assert "etsy_url" not in cfg
    assert cfg["groq"] == {}
    assert cfg["openrouter"] == {"enabled": True}
    assert cfg["image"] == {"height": 1536}
    assert cfg["research"] == {"max_price": 19.9}


def test_nastaveni_chybejici_pole_hodnoty_nemaze(client, settings_env):
    settings_env.write_text(json.dumps({
        "prices": {"single": 5.9}, "etsy_url": "https://example.test",
        "groq": {"model": "model-x"},
        "openrouter": {"enabled": True, "model": "m:free"},
    }), encoding="utf-8")
    response = client.post("/settings", data={}, follow_redirects=False)
    assert response.status_code == 303
    cfg = core.read_config()
    assert cfg["prices"] == {"single": 5.9}
    assert cfg["etsy_url"] == "https://example.test"
    assert cfg["groq"] == {"model": "model-x"}
    assert cfg["openrouter"]["model"] == "m:free"


def test_nastaveni_prepinac_mcp_health(client, settings_env):
    page = client.get("/settings")
    assert 'name="mcp_health"' in page.text

    client.post("/settings",
                data={"mcp_health_present": "1", "mcp_health": "on"},
                follow_redirects=False)
    assert core.read_config()["mcp_health"] is True
    assert core.settings_view()["mcp_health"] is True

    client.post("/settings", data={"mcp_health_present": "1"},
                follow_redirects=False)
    assert core.read_config()["mcp_health"] is False

    # Částečný formulář bez markeru hodnotu tiše nemění.
    client.post("/settings",
                data={"mcp_health_present": "1", "mcp_health": "on"},
                follow_redirects=False)
    client.post("/settings", data={}, follow_redirects=False)
    assert core.read_config()["mcp_health"] is True


# --- Drobnosti: watchdog restart race a mcp_health vlákno ------------------

def _wait_watchdog_stopped(timeout=2.0):
    deadline = time.time() + timeout
    while watchdog.running() and time.time() < deadline:
        time.sleep(0.02)
    assert not watchdog.running()


def test_watchdog_restart_race(client, monkeypatch):
    monkeypatch.setattr(watchdog, "INTERVAL_SECONDS", 60.0)
    watchdog.start()
    old_thread = watchdog._thread
    assert watchdog.running()
    watchdog.stop()
    # Restart dřív, než staré vlákno stihne skončit: watchdog musí
    # běžet dál (dřív start() viděl živé vlákno a tiše se vrátil).
    watchdog.start()
    assert watchdog.running()
    assert watchdog._thread is not old_thread
    assert not watchdog._stop_event.is_set()
    monkeypatch.setattr(watchdog, "INTERVAL_SECONDS", 0.05)
    watchdog.stop()
    _wait_watchdog_stopped()


def test_watchdog_mcp_health_bezi_i_bez_auto_queue(client, monkeypatch):
    monkeypatch.setattr(watchdog, "INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(core, "read_config", lambda: {"mcp_health": True})
    watchdog.restart()
    assert watchdog.running()
    assert watchdog.mcp_health_enabled()
    assert not watchdog.enabled()

    monkeypatch.setattr(core, "read_config", lambda: {})
    watchdog.restart()
    _wait_watchdog_stopped()


# --- Drobnosti: jedna implementace list_products ---------------------------

def test_list_products_jedna_implementace_a_dashboard_odkazy(
        client, tmp_path, monkeypatch, no_db_links):
    _make_product(tmp_path, monkeypatch)
    _make_product(
        tmp_path, monkeypatch, folder="SP-261212-02-B_Bundle", kind="bundle",
        meta={"sku": "SP-261212-02-B", "title": "Bundle Art",
              "seo_tags": ["wall art"],
              "pricing": {"amount": 9.9, "currency": "EUR"},
              "etsy": {"listing_id": 777, "state": "active"}})

    warehouse_items = products_mod.list_products()
    dashboard_items = core.list_products()
    assert [i["folder"] for i in dashboard_items] == \
        [i["folder"] for i in warehouse_items]
    by_folder = {i["folder"]: i for i in dashboard_items}
    assert by_folder["SP-261212-01-S_Test"]["kind"] == "Single"
    assert by_folder["SP-261212-01-S_Test"]["kind_key"] == "single"
    assert by_folder["SP-261212-02-B_Bundle"]["kind"] == "Bundle"
    assert by_folder["SP-261212-02-B_Bundle"]["listing_id"] == 777

    data = core.dashboard_data()
    assert data["singles"] == 1 and data["bundles"] == 1
    assert data["published"] == 1

    page = client.get("/")
    assert "/products/single/SP-261212-01-S_Test" in page.text
    assert "/products/bundle/SP-261212-02-B_Bundle" in page.text

# ======================================================================
# test_batch_107.py
# ======================================================================

import json
import sqlite3
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest

from manager import backup, cloud_backup, db, pending_sync
from manager.atomic_json import atomic_write_json


def _db_with_product(tmp_path, sku="SP-261222-01-S"):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO products (sku, name) VALUES (?, 'Botanical')",
                 (sku,))
    conn.commit()
    conn.close()
    return path


# --- atomický zápis JSON -------------------------------------------------

def test_107_atomic_write_json_pripad_padu_a_prava(tmp_path):
    target = tmp_path / "registr.json"
    atomic_write_json(target, {"a": 1})
    target.chmod(0o640)
    atomic_write_json(target, {"a": 2, "b": "č"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 2, "b": "č"}
    assert target.stat().st_mode & 0o777 == 0o640
    # Neserializovatelná data: původní soubor zůstane celý, bez tmp zbytků.
    with pytest.raises(TypeError):
        atomic_write_json(target, {"x": object()})
    assert json.loads(target.read_text(encoding="utf-8"))["a"] == 2
    assert [p.name for p in tmp_path.iterdir()] == ["registr.json"]


# --- restore DB ----------------------------------------------------------

def test_107_restore_maze_stale_wal_shm(tmp_path):
    path = _db_with_product(tmp_path)
    backup_path = backup.backup_database(path, tmp_path / "backups")
    conn = db.connect(path)
    conn.execute("INSERT INTO products (sku) VALUES ('SP-261222-02-B')")
    conn.commit()
    conn.close()
    # Zastaralé vedlejší soubory po staré DB nesmí obnovenou poškodit.
    (tmp_path / "manager.db-wal").write_bytes(b"stale-wal" * 100)
    (tmp_path / "manager.db-shm").write_bytes(b"stale-shm" * 100)
    result = backup.restore_database(backup_path, path)
    assert result["restored"]["counts"]["products"] == 1
    assert not (tmp_path / "manager.db-wal").exists()
    assert not (tmp_path / "manager.db-shm").exists()


def test_107_restore_odmitnut_pri_bezici_aplikaci(tmp_path):
    path = _db_with_product(tmp_path)
    backup_path = backup.backup_database(path, tmp_path / "backups")
    conn = db.connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO products (sku) VALUES ('SP-261222-03-B')")
        with pytest.raises(RuntimeError, match="zastavené aplikaci"):
            backup.restore_database(backup_path, path)
    finally:
        conn.rollback()
        conn.close()
    # Cílová DB se nezměnila (rollback testu + žádný přepis).
    assert backup.verify_database(path)["counts"]["products"] == 1


# --- WAL / busy_timeout ----------------------------------------------------

def test_107_wal_busy_timeout_a_soubezne_zapisy(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.close()

    errors = []

    def writer(prefix):
        try:
            own = db.connect(path)
            try:
                for i in range(30):
                    own.execute("INSERT INTO products (sku) VALUES (?)",
                                (f"{prefix}-{i:02d}",))
                    own.commit()
            finally:
                own.close()
        except sqlite3.Error as exc:  # „database is locked“ sem nesmí
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(p,))
               for p in ("SP-A", "SP-B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 60
    conn.close()


# --- cloud export: symlinky a denylist -----------------------------------

def test_107_export_symlink_na_env_odmitnut_a_hlasen(tmp_path):
    path = _db_with_product(tmp_path)
    outside = tmp_path / "mimo"
    outside.mkdir()
    (outside / ".env").write_text("TAJEMSTVI=1", encoding="utf-8")
    sklad = tmp_path / "sklad"
    (sklad / "SP-1").mkdir(parents=True)
    (sklad / "SP-1" / "listing_data.json").write_text("{}", encoding="utf-8")
    (sklad / "SP-1" / "nevinnny.txt").symlink_to(outside / ".env")
    (sklad / "odkaz_slozka").symlink_to(outside, target_is_directory=True)
    bundle = cloud_backup.create_export_bundle(
        path, tmp_path / "export", extra_paths=[sklad])
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
        contents = b"".join(zf.read(n) for n in names)
        manifest = json.loads(zf.read("manifest.json"))
    assert "sklad/SP-1/listing_data.json" in names
    assert not any("nevinnny" in n or "odkaz_slozka" in n for n in names)
    assert b"TAJEMSTVI" not in contents
    skipped = {item["path"]: item["reason"] for item in manifest["skipped"]}
    assert any(p.endswith("nevinnny.txt") and r == "symlink"
               for p, r in skipped.items())
    verified = cloud_backup.verify_export_bundle(bundle)
    assert verified["ok"] is True
    assert verified["skipped"] == manifest["skipped"]


@pytest.mark.parametrize("secret_name", [
    "secret.json", "my_secret_backup.txt", "prod.env.bak", "x.env",
    "manager.db-wal", "manager.db-shm", "api_key.txt", "heslo_password.txt",
    "credentials.yaml", "id_ed25519", "cert.pfx",
])
def test_107_export_rozsireny_denylist(tmp_path, secret_name):
    path = _db_with_product(tmp_path)
    sklad = tmp_path / "sklad"
    (sklad / "pod").mkdir(parents=True)
    (sklad / "pod" / secret_name).write_text("TAJEMSTVI", encoding="utf-8")
    (sklad / "pod" / "ok.txt").write_text("ok", encoding="utf-8")
    bundle = cloud_backup.create_export_bundle(
        path, tmp_path / "export", extra_paths=[sklad])
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
        contents = b"".join(zf.read(n) for n in names)
    assert not any(secret_name in n for n in names)
    assert b"TAJEMSTVI" not in contents
    assert "sklad/pod/ok.txt" in names


def test_107_export_denylist_i_pro_slozku(tmp_path):
    path = _db_with_product(tmp_path)
    sklad = tmp_path / "sklad"
    (sklad / "secrets").mkdir(parents=True)
    (sklad / "secrets" / "poznamka.txt").write_text("TAJEMSTVI",
                                                   encoding="utf-8")
    bundle = cloud_backup.create_export_bundle(
        path, tmp_path / "export", extra_paths=[sklad])
    with zipfile.ZipFile(bundle) as zf:
        assert not any("poznamka" in n for n in zf.namelist())


# --- verify: soubory navíc a zip bomba -----------------------------------

def test_107_verify_hlasi_soubor_navic(tmp_path):
    path = _db_with_product(tmp_path)
    bundle = cloud_backup.create_export_bundle(path, tmp_path / "export")
    tampered = tmp_path / "export" / "navic.zip"
    with zipfile.ZipFile(bundle) as src, \
            zipfile.ZipFile(tampered, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name))
        dst.writestr("podstrceny.txt", "x")
    verified = cloud_backup.verify_export_bundle(tampered)
    assert verified["ok"] is False
    assert any("soubor navíc mimo manifest: podstrceny.txt" in m
               for m in verified["mismatches"])


def test_107_verify_limituje_dekompresi(tmp_path):
    path = _db_with_product(tmp_path)
    bundle = cloud_backup.create_export_bundle(path, tmp_path / "export")
    bomb = tmp_path / "export" / "bomba.zip"
    with zipfile.ZipFile(bundle) as src, \
            zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name))
        dst.writestr("velky.bin", b"\0" * (3 * 1024 * 1024))
    verified = cloud_backup.verify_export_bundle(
        bomb, max_total_uncompressed=1024 * 1024,
        max_entry_uncompressed=1024 * 1024)
    assert verified["ok"] is False
    assert any("limit" in m for m in verified["mismatches"])


# --- šifrování balíčku -----------------------------------------------------

def test_107_sifrovany_balickek_roundtrip(tmp_path):
    pytest.importorskip("cryptography")
    path = _db_with_product(tmp_path)
    bundle = cloud_backup.create_export_bundle(
        path, tmp_path / "export", password="spravne-heslo")
    assert bundle.name.endswith(".zip.enc")
    assert b"manifest.json" not in bundle.read_bytes()
    with pytest.raises(ValueError, match="šifrovaný"):
        cloud_backup.verify_export_bundle(bundle)
    with pytest.raises(ValueError, match="špatné heslo"):
        cloud_backup.verify_export_bundle(bundle, password="spatne")
    verified = cloud_backup.verify_export_bundle(
        bundle, password="spravne-heslo")
    assert verified["ok"] is True and verified["encrypted"] is True
    assert verified["database"]["counts"]["products"] == 1


def test_107_prazdne_heslo_odmitnuto(tmp_path):
    path = _db_with_product(tmp_path)
    with pytest.raises(ValueError):
        cloud_backup.create_export_bundle(
            path, tmp_path / "export", password="")


# --- pending-sync ----------------------------------------------------------

def test_107_pending_sync_zapis_sanitizace_resolve(tmp_path):
    db_path = tmp_path / "manager.db"
    entry = pending_sync.record_pending_sync(
        "activate_listing_evidence",
        {"etsy_listing_id": 123, "access_token": "TAJEMSTVI",
         "nested": {"password": "TAJEMSTVI", "ok": 1}},
        error="db locked", db_path=db_path)
    entries = pending_sync.list_pending_sync(db_path=db_path)
    assert [e["id"] for e in entries] == [entry["id"]]
    raw = (tmp_path / "pending_sync.json").read_text(encoding="utf-8")
    assert "TAJEMSTVI" not in raw
    assert pending_sync.resolve_pending_sync(
        entry["id"], db_path=db_path, resolution="srovnáno") is True
    assert pending_sync.list_pending_sync(db_path=db_path) == []
    assert len(pending_sync.list_pending_sync(
        db_path=db_path, include_resolved=True)) == 1


def test_107_pending_sync_poskozeny_soubor_se_neztrati(tmp_path):
    target = tmp_path / "pending_sync.json"
    target.write_text("{poskozeno", encoding="utf-8")
    entries = pending_sync.list_pending_sync(path=target)
    assert entries[0]["action"] == "pending_sync_corrupt"
    pending_sync.record_pending_sync("x", {}, path=target)
    assert list(tmp_path.glob("pending_sync.json.corrupt-*"))
    assert pending_sync.list_pending_sync(path=target)[0]["action"] == "x"


def _etsy_client(tmp_path):
    from automation.etsy_api import EtsyClient

    token_file = tmp_path / "tokens.json"
    token_file.write_text(json.dumps({
        "access_token": "stary", "refresh_token": "refresh",
        "expires_at_unix": time.time() + 3600}), encoding="utf-8")
    return EtsyClient("klic", "123", token_file=token_file)


def test_107_selhani_evidence_po_api_akci_vytvori_pending(
        tmp_path, monkeypatch):
    """Aktivace na Etsy proběhne, evidence selže = reconciliační záznam."""
    from automation import etsy_api
    from manager import publication

    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    client = _etsy_client(tmp_path)
    conn = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(
        etsy_api, "_manager_lookup",
        lambda **kw: (conn, 5, 7, None, "SP-1"))
    monkeypatch.setattr(publication, "assert_can_publish",
                        lambda c, lid: None)

    def _fail(c, lid, final_state=None):
        raise RuntimeError("evidence selhala")

    monkeypatch.setattr(publication, "mark_listing_published", _fail)
    monkeypatch.setattr(
        client, "_request",
        lambda method, url, **kw: SimpleNamespace(
            status_code=200, text="{}", json=lambda: {}))
    assert client.update_listing_state("123456", "active") is True
    entries = pending_sync.list_pending_sync(db_path=tmp_path / "manager.db")
    assert len(entries) == 1
    assert entries[0]["action"] == "activate_listing_evidence"
    assert entries[0]["detail"]["etsy_listing_id"] == "123456"
    assert entries[0]["detail"]["internal_listing_id"] == 5


def test_107_nejisty_create_vytvori_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    client = _etsy_client(tmp_path)
    monkeypatch.setattr(
        client, "_request",
        lambda method, url, **kw: SimpleNamespace(
            status_code=500, text="{}", json=lambda: {}))
    monkeypatch.setattr(client, "get_shop_listings",
                        lambda state="draft", **kw: [])
    assert client.create_listing(
        {"title": "Obraz", "price": 9.9}, sku="SP-261222-01-S") is None
    entries = pending_sync.list_pending_sync(db_path=tmp_path / "manager.db")
    assert [e["action"] for e in entries] == ["create_listing_uncertain"]


def test_107_remove_unverified_castecne_selhani_pending(
        tmp_path, monkeypatch):
    """Metadata projdou, registr selže = pending-sync místo tichého stavu."""
    from manager import listing_links

    db_path = _db_with_product(tmp_path)
    conn = db.connect(db_path)
    product_id = conn.execute("SELECT id FROM products").fetchone()[0]
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, state) "
        "VALUES (?, 4623569757, 'draft')", (product_id,))
    conn.commit()
    conn.close()
    product_dir = tmp_path / "SP-261222-01-S_Test"
    (product_dir / "03_Metadata").mkdir(parents=True)
    (product_dir / "03_Metadata" / "listing_data.json").write_text(
        json.dumps({"sku": "SP-261222-01-S",
                    "etsy": {"listing_id": 4623569757, "state": "draft"}}),
        encoding="utf-8")
    registry_path = tmp_path / "listing_registry.json"
    registry_path.write_text(json.dumps(
        {"listings": {"SP-261222-01-S": {"listing_id": 4623569757}}}),
        encoding="utf-8")

    real_write = listing_links._atomic_write_json
    calls = []

    def flaky(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk plný")
        return real_write(path, data)

    monkeypatch.setattr(listing_links, "_atomic_write_json", flaky)
    with pytest.raises(OSError):
        listing_links.remove_unverified_link(
            product_dir, registry_path=registry_path, db_path=db_path)
    entries = pending_sync.list_pending_sync(db_path=db_path)
    assert len(entries) == 1
    assert entries[0]["action"] == "remove_unverified_link"
    assert entries[0]["detail"]["completed"]["metadata"] is True
    assert entries[0]["detail"]["completed"]["registry"] is False


def test_107_import_hlasi_pending_sync(tmp_path):
    from manager import importer

    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    pending_sync.record_pending_sync(
        "delete_draft_evidence", {"etsy_listing_id": 1}, db_path=db_path)
    warehouse = tmp_path / "sklad"
    (warehouse / "Singles").mkdir(parents=True)
    (warehouse / "Bundles").mkdir()
    conn = db.connect(db_path)
    try:
        report = importer.import_products(conn, warehouse)
    finally:
        conn.close()
    assert any(issue["kind"] == "pending_sync"
               for issue in report["issues"])

# ======================================================================
# Bod 108: limity generování a uploaderu
# ======================================================================

def test_108_obri_rozmer_odmitnut_bez_volani_api(monkeypatch):
    from automation import super_robot as sr
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    calls = []
    monkeypatch.setattr(sr.requests, "get",
                        lambda *a, **k: calls.append(1))
    with pytest.raises(ValueError, match="mimo povolené meze"):
        sr.generate_image("hrad", width=8192, height=8192)
    with pytest.raises(ValueError, match="mimo povolené meze"):
        sr.generate_image("hrad", width=100, height=100)
    assert calls == []
    assert sr.validate_image_dimensions(1536, 2048) == (1536, 2048)


def test_108_obri_odpoved_odmitnuta(monkeypatch):
    from automation import super_robot as sr
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)

    class _Big:
        status_code = 200
        headers = {"Content-Length": str(sr.POLLINATIONS_MAX_RESPONSE_BYTES + 1)}
        text = ""
        def iter_content(self, chunk_size=1):
            yield b"x" * 10
    monkeypatch.setattr(sr.requests, "get", lambda *a, **k: _Big())
    assert sr.generate_image("hrad") is None  # odmítnuto, retry vyčerpán


def test_108_prompt_quote_safe_prazdne(monkeypatch):
    import io as _io
    from PIL import Image as _Image
    from automation import super_robot as sr
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    buf = _io.BytesIO(); _Image.new("RGB", (4, 4)).save(buf, format="PNG")
    seen = {}

    class _Resp:
        status_code = 200
        headers = {}
        text = ""
        def iter_content(self, chunk_size=1):
            yield buf.getvalue()
    def fake_get(url, headers=None, params=None, timeout=None, stream=False):
        seen["url"] = url
        return _Resp()
    monkeypatch.setattr(sr.requests, "get", fake_get)
    assert sr.generate_image("a/b c") is not None
    assert "/a%2Fb%20c" in seen["url"]


def test_108_mrtvy_legacy_kod_pryc():
    from automation import super_robot as sr
    assert not hasattr(sr, "_generate_image_legacy")
    assert not hasattr(sr, "_market_research_legacy")
    assert not hasattr(sr, "GEMINI_GEN_API_KEY")
    from src.uploader import EtsyUploader
    assert not hasattr(EtsyUploader, "_choose_category_legacy")


def test_108_csv_formula_injection(tmp_path):
    from src.fill_csv import escape_csv_cell, generate_etsy_csv
    assert escape_csv_cell("=2+2") == "'=2+2"
    assert escape_csv_cell("+cmd") == "'+cmd"
    assert escape_csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert escape_csv_cell("  -2+2") == "'  -2+2"
    assert escape_csv_cell("Botanical print") == "Botanical print"
    assert escape_csv_cell(999) == 999
    out = tmp_path / "etsy.csv"
    generate_etsy_csv([{"title": "=HYPERLINK(x)", "description": "d",
                        "price": "5.90"}], str(out))
    assert "'=HYPERLINK(x)" in out.read_text(encoding="utf-8")


def _uploader108(tmp_path, monkeypatch):
    from src import uploader as up
    img = tmp_path / "a.jpg"; img.write_bytes(b"x")
    csv_file = tmp_path / "products.csv"
    csv_file.write_text(
        "title,description,price,tags,image_paths\n"
        f"Print,d,5.90,tag,{img}\n", encoding="utf-8")
    u = up.EtsyUploader.__new__(up.EtsyUploader)
    u.config = {"processed_rows_file": str(tmp_path / "processed.json"),
                "delay_min": 0, "delay_max": 0}
    u.success_count = 7; u.failed_count = 3
    u.driver = None
    return up, u, csv_file


def test_108_nevalidni_csv_bez_dry_runu_nula_uploadu(tmp_path, monkeypatch):
    up, u, _csv = _uploader108(tmp_path, monkeypatch)
    bad = tmp_path / "bad.csv"
    bad.write_text("title,description,price,tags,image_paths\n,d,-1,,\n",
                   encoding="utf-8")
    monkeypatch.setattr(up, "create_driver",
                        lambda **k: pytest.fail("driver se nesmí spustit"))
    result = u.run_bulk_upload(str(bad), dry_run=False)
    assert result["success"] == 0 and result["issues"]
    assert u.success_count == 0 and u.failed_count == 0  # čítače resetovány


def test_108_evidence_radku_a_driver_quit_ve_finally(tmp_path, monkeypatch):
    up, u, csv_file = _uploader108(tmp_path, monkeypatch)
    quits = []

    class _Driver:
        def quit(self): quits.append(1)
    monkeypatch.setattr(up, "create_driver", lambda **k: _Driver())
    monkeypatch.setattr(up, "record_fallback_use", lambda *a, **k: None)
    monkeypatch.setattr(u, "login", lambda: True)
    uploads = []
    monkeypatch.setattr(u, "upload_single_product",
                        lambda p: uploads.append(p["title"]) or True)
    first = u.run_bulk_upload(str(csv_file))
    assert first["success"] == 1 and uploads == ["Print"] and quits == [1]
    # druhý běh: evidovaný řádek se přeskočí, žádná duplicita
    second = u.run_bulk_upload(str(csv_file))
    assert second["success"] == 1 and uploads == ["Print"] and quits == [1, 1]
    # výjimka v uploadu: driver se přesto ukončí (finally)
    (tmp_path / "processed.json").unlink()
    def boom(p): raise RuntimeError("pád")
    monkeypatch.setattr(u, "upload_single_product", boom)
    with pytest.raises(RuntimeError):
        u.run_bulk_upload(str(csv_file))
    assert quits == [1, 1, 1]


# ======================================================================
# Bod 109: konfigurace, závislosti, dokumentace
# ======================================================================

def test_109_env_example_pokryva_vse_co_kod_cte():
    import re
    root = Path(__file__).resolve().parent.parent
    example = (root / ".env.example").read_text(encoding="utf-8")
    declared = set(re.findall(r"^([A-Z_][A-Z0-9_]*)=", example, re.M))
    read = set()
    for path in list(root.rglob("*.py")):
        if ".git" in path.parts or "tests" in path.parts:
            continue
        read |= set(re.findall(
            r'os\.(?:getenv|environ\.get)\(\s*"([A-Z_][A-Z0-9_]*)"',
            path.read_text(encoding="utf-8", errors="ignore")))
    read |= {"MCP_AUTOSTART"}  # čte start.sh
    assert read - declared == set(), f"chybí v .env.example: {read - declared}"


def test_109_config_example_a_zavislosti():
    root = Path(__file__).resolve().parent.parent
    cfg = json.loads((root / "config.example.json").read_text(encoding="utf-8"))
    for key in ("new_listing_url", "login_url", "mcp_health", "print_sizes",
                "auto_queue", "ai_generated"):
        assert key in cfg, key
    assert "publish_listings" not in cfg
    assert "publish_listings" in cfg["_comment"]
    req = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "pandas" not in req
    assert "pydantic>=" in req and "cryptography>=" in req
    assert not any(l.startswith(("pytest","ruff")) for l in req.splitlines())
    dev = (root / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "pytest" in dev and "ruff" in dev and "pip-audit" in dev
    for line in req.splitlines():
        if ">=" in line and not line.startswith("#"):
            assert ",<" in line, f"chybí horní mez: {line}"


def test_109_docs_neslibuji_neexistujici():
    root = Path(__file__).resolve().parent.parent
    assert "kilocode" not in (root / "AGENTS.md").read_text(
        encoding="utf-8").lower()
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "Využívá Flux, Groq, Gemini" not in readme
    assert "Pandas" not in readme
    slovnik = (root / "docs/datovy-slovnik.md").read_text(encoding="utf-8")
    assert "migrace v1–v14" in slovnik

"""Offline testy bodů 57–61: publikační brána, API úprava, fallback."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from manager import audit, db, product_types, publication
from src.fallback_log import fallback_usage_summary, record_fallback_use

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    # Bod 96: proof soubor musí existovat (relativně k CWD projektu).
    (tmp_path / "doklady").mkdir()
    (tmp_path / "doklady" / "licence.pdf").write_bytes(b"doklad")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def _listing(conn):
    product_id = conn.execute(
        "INSERT INTO products (sku, name) VALUES ('SP-261212-001-S', 'Test')"
    ).lastrowid
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, title, price, currency, "
        "files_uploaded) VALUES (?, 'Test', 9.9, 'EUR', 1)",
        (product_id,)).lastrowid
    conn.commit()
    return product_id, listing_id


def _approve(conn, listing_id):
    approval_id = audit.request_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())


def test_product_without_license_does_not_pass_publication_gate(conn):
    # Bod 57: ani schválení majitele nenahradí licenční evidenci.
    _, listing_id = _listing(conn)
    _approve(conn, listing_id)
    with pytest.raises(PermissionError, match="licenční evidence"):
        publication.assert_can_publish(conn, listing_id)
    with pytest.raises(PermissionError):
        publication.mark_listing_published(conn, listing_id)
    state = conn.execute(
        "SELECT state FROM listings WHERE id = ?", (listing_id,)).fetchone()[0]
    assert state == "draft"


def test_incomplete_license_record_still_blocks(conn):
    product_id, listing_id = _listing(conn)
    conn.execute(
        "INSERT INTO licenses_assets (product_id, source, license) "
        "VALUES (?, 'vlastní tvorba', 'vlastní')", (product_id,))
    conn.commit()
    _approve(conn, listing_id)
    status = publication.license_evidence_status(conn, product_id)
    assert status["complete"] is False
    assert set(status["missing"]) == {"proof_path", "allowed_use", "covered_assets"}
    with pytest.raises(PermissionError):
        publication.assert_can_publish(conn, listing_id)


def test_license_without_approval_still_blocks(conn):
    product_id, listing_id = _listing(conn)
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní",
        proof_path="doklady/licence.pdf", allowed_use="prodej na Etsy",
        covered_assets=["final.jpg"])
    with pytest.raises(PermissionError, match="schválení publikace"):
        publication.assert_can_publish(conn, listing_id)


def test_complete_license_and_approval_pass_and_mark_published(conn):
    product_id, listing_id = _listing(conn)
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní",
        proof_path="doklady/licence.pdf", allowed_use="prodej na Etsy",
        covered_assets=["final.jpg"])
    _approve(conn, listing_id)
    publication.assert_can_publish(conn, listing_id)
    result = publication.mark_listing_published(conn, listing_id)
    assert result["state"] == "published" and result["published_at"]
    # Opakovaná publikace je blokovaná.
    with pytest.raises(PermissionError, match="už je publikovaný"):
        publication.assert_can_publish(conn, listing_id)


def test_active_listing_is_publication_blocker(conn):
    product_id, listing_id = _listing(conn)
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní",
        proof_path="doklady/licence.pdf", allowed_use="prodej na Etsy",
        covered_assets=["final.jpg"])
    _approve(conn, listing_id)
    # Stav 'active' z Etsy znamená už publikovaný listing.
    conn.execute("UPDATE listings SET state = 'active' WHERE id = ?",
                 (listing_id,))
    conn.commit()
    blockers = publication.publication_blockers(conn, listing_id)
    assert any("active" in blocker for blocker in blockers)
    with pytest.raises(PermissionError, match="active"):
        publication.mark_listing_published(conn, listing_id)


def test_publication_approval_is_consumed(conn):
    product_id, listing_id = _listing(conn)
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní",
        proof_path="doklady/licence.pdf", allowed_use="prodej na Etsy",
        covered_assets=["final.jpg"])
    _approve(conn, listing_id)
    publication.mark_listing_published(conn, listing_id)
    # Ani po ručním vrácení stavu na draft nelze totéž schválení použít
    # podruhé; je potřeba nové schválení majitele.
    conn.execute("UPDATE listings SET state = 'draft' WHERE id = ?",
                 (listing_id,))
    conn.commit()
    blockers = publication.publication_blockers(conn, listing_id)
    assert any("už bylo použito" in blocker for blocker in blockers)
    with pytest.raises(PermissionError, match="už bylo použito"):
        publication.mark_listing_published(conn, listing_id)
    _approve(conn, listing_id)
    assert publication.mark_listing_published(conn, listing_id)["state"] == "published"


def test_update_listing_via_api_offline(monkeypatch):
    # Bod 59: úprava polí přes API, stav se touto cestou měnit nesmí.
    from automation.etsy_api import EtsyClient

    client = EtsyClient.__new__(EtsyClient)
    client.shop_id = "123"
    calls = []

    def fake_request(method, url, timeout=None, **kwargs):
        calls.append((method, url, kwargs.get("data")))
        return SimpleNamespace(status_code=200, text="{}")

    monkeypatch.setattr(client, "_request", fake_request)
    assert client.update_listing("999", {"title": "Nový", "price": 9.5})
    assert calls[0][0] == "PATCH" and calls[0][2] == {"title": "Nový", "price": 9.5}
    assert client.update_listing("999", {"state": "active"}) is False
    assert client.update_listing("999", {}) is False
    assert len(calls) == 1  # odmítnuté úpravy API vůbec nevolají


def test_fallback_usage_is_measured(tmp_path):
    # Bod 60: využití fallbacku se měří, důvod je povinný.
    log = tmp_path / "usage.jsonl"
    assert fallback_usage_summary(log)["total"] == 0
    with pytest.raises(ValueError):
        record_fallback_use("bulk_upload", reason=" ", log_path=log)
    record_fallback_use("bulk_upload", reason="API nedostupné", log_path=log)
    record_fallback_use("bulk_upload", reason="API nedostupné", log_path=log)
    summary = fallback_usage_summary(log)
    assert summary["total"] == 2
    assert summary["by_action"] == {"bulk_upload": 2}
    assert summary["last_used_at"]


def test_no_stealth_behavior_in_fallback_code():
    # Bod 60: stealth knihovna ani skrývání automatizace v kódu nejsou.
    for relative in ("src/browser_utils.py", "src/selector_recorder.py",
                     "src/uploader.py", "requirements.txt"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "selenium_stealth" not in text, relative
        assert "selenium-stealth" not in text, relative
        assert "AutomationControlled" not in text, relative
        assert "setUserAgentOverride" not in text, relative


class _FakeSingleUploader:
    """Zástupný uploader pro single režim (bez prohlížeče a sítě)."""

    def __init__(self, issues=()):
        self.config = {}
        self.driver = None
        self.issues = list(issues)
        self.logged_in = False
        self.uploaded = []

    def validate_products(self, products):
        return {"valid": not self.issues, "issues": self.issues}

    def login(self):
        self.logged_in = True
        return True

    def upload_single_product(self, product):
        self.uploaded.append(product)
        return True


def _single_setup(monkeypatch):
    from src import uploader as uploader_mod
    monkeypatch.setattr(
        uploader_mod, "read_products_csv",
        lambda _path: [{"title": "První"}, {"title": "Druhý"}])
    recorded = []
    monkeypatch.setattr(
        uploader_mod, "record_fallback_use",
        lambda action, reason=None: recorded.append((action, reason)))
    return uploader_mod, recorded


def test_single_dry_run_uploads_nothing(monkeypatch):
    uploader_mod, recorded = _single_setup(monkeypatch)

    def _no_driver(**_kwargs):
        raise AssertionError("dry-run nesmí spustit prohlížeč")
    monkeypatch.setattr(uploader_mod, "create_driver", _no_driver)

    fake = _FakeSingleUploader()
    assert uploader_mod.run_single_upload(
        fake, "products.csv", 2, dry_run=True) == 0
    assert fake.uploaded == [] and not fake.logged_in
    assert recorded == []  # dry-run se jako použití fallbacku nepočítá

    invalid = _FakeSingleUploader(issues=["Řádek 1: chybí cena"])
    assert uploader_mod.run_single_upload(
        invalid, "products.csv", 1, dry_run=True) == 1
    assert invalid.uploaded == [] and recorded == []


def test_single_upload_logs_fallback_use_like_bulk(monkeypatch):
    uploader_mod, recorded = _single_setup(monkeypatch)
    quit_calls = []
    driver = SimpleNamespace(quit=lambda: quit_calls.append(True))
    monkeypatch.setattr(uploader_mod, "create_driver",
                        lambda headless=False: driver)

    fake = _FakeSingleUploader()
    assert uploader_mod.run_single_upload(
        fake, "products.csv", 2, dry_run=False) == 0
    assert fake.uploaded == [{"title": "Druhý"}]
    assert quit_calls == [True]
    assert [action for action, _reason in recorded] == ["single_upload"]


def test_single_product_id_out_of_range(monkeypatch):
    uploader_mod, recorded = _single_setup(monkeypatch)
    fake = _FakeSingleUploader()
    assert uploader_mod.run_single_upload(
        fake, "products.csv", 99, dry_run=True) == 1
    assert uploader_mod.run_single_upload(
        fake, "products.csv", -1, dry_run=False) == 1
    assert fake.uploaded == [] and recorded == []

"""Bod 90: Pollinations — kanonický model, 402, Retry-After, varianty, evidence.

Vše offline s mockem requests (conftest blokuje síť); živé generování
ověřuje majitel ručně s malým počtem variant.
"""

import io
import json

import pytest
from PIL import Image

from automation import super_robot as sr


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    return buf.getvalue()


class _Resp:
    def __init__(self, status_code, content=b"", headers=None, text=""):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text
    def iter_content(self, chunk_size=1):
        yield self.content


@pytest.fixture
def pollinations(monkeypatch):
    monkeypatch.setenv("POLLINATIONS_API_KEY", "test-key")
    monkeypatch.delenv("POLLINATIONS_MODEL", raising=False)
    monkeypatch.delenv("POLLINATIONS_SEED", raising=False)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)
    return monkeypatch


def test_kanonicky_model_a_metadata(pollinations):
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None, stream=False):
        calls.append(params)
        return _Resp(200, _png_bytes())

    pollinations.setattr(sr.requests, "get", fake_get)
    img, meta = sr.generate_image("hrad", seed=42, return_metadata=True)
    assert img is not None and img.size == (4, 4)
    assert calls[0]["model"] == "black-forest-labs/flux.1-schnell"
    assert calls[0]["seed"] == 42
    assert meta["model"] == "black-forest-labs/flux.1-schnell"
    assert meta["seed"] == 42 and meta["prompt"] == "hrad"
    assert "Apache 2.0" in meta["model_license"]
    assert meta["terms_url"] and meta["generated_at"]


def test_model_z_env(pollinations):
    pollinations.setenv("POLLINATIONS_MODEL", "black-forest-labs/flux.2-klein-4b")
    calls = []
    pollinations.setattr(sr.requests, "get",
                         lambda url, headers=None, params=None, timeout=None, stream=False:
                         (calls.append(params), _Resp(200, _png_bytes()))[1])
    _img, meta = sr.generate_image("hrad", return_metadata=True)
    assert calls[0]["model"] == "black-forest-labs/flux.2-klein-4b"
    assert meta["model_license"].startswith("neověřeno")


def test_402_je_tvrde_zastaveni_bez_retry(pollinations):
    calls = []
    pollinations.setattr(sr.requests, "get",
                         lambda url, headers=None, params=None, timeout=None, stream=False:
                         (calls.append(1), _Resp(402, text="insufficient pollen"))[1])
    with pytest.raises(sr.PollinationsInsufficientBalance, match="nedostatek Pollen"):
        sr.generate_image("hrad")
    assert len(calls) == 1


def test_429_respektuje_retry_after(pollinations):
    waits = []
    pollinations.setattr(sr, "_wait_cancellable", lambda s: waits.append(s))
    responses = [_Resp(429, headers={"Retry-After": "37"}), _Resp(200, _png_bytes())]
    pollinations.setattr(sr.requests, "get",
                         lambda url, headers=None, params=None, timeout=None, stream=False: responses.pop(0))
    assert sr.generate_image("hrad") is not None
    assert waits == [37.0]


def test_5xx_retry_pak_uspech(pollinations):
    responses = [_Resp(503), _Resp(200, _png_bytes())]
    pollinations.setattr(sr.requests, "get",
                         lambda url, headers=None, params=None, timeout=None, stream=False: responses.pop(0))
    assert sr.generate_image("hrad") is not None


def test_varianty_seedy_soubory_a_evidence(pollinations, tmp_path):
    seeds = []

    def fake_get(url, headers=None, params=None, timeout=None, stream=False):
        seeds.append(params["seed"])
        return _Resp(200, _png_bytes())

    pollinations.setattr(sr.requests, "get", fake_get)
    results = sr.generate_image_variants("botanical", n=3, seed_base=100,
                                         output_dir=str(tmp_path))
    assert seeds == [100, 101, 102]
    assert len(results) == 3
    for item in results:
        assert item["path"].endswith(".png")
        evidence = json.loads(open(item["evidence_path"], encoding="utf-8").read())
        assert evidence["model"] == "black-forest-labs/flux.1-schnell"
        assert evidence["seed"] in (100, 101, 102)
        assert evidence["prompt"] == "botanical"
    # Druhý běh nepřepíše první (jiný timestamp nebo _2 přípona).
    again = sr.generate_image_variants("botanical", n=2, seed_base=100,
                                       output_dir=str(tmp_path))
    assert {r["path"] for r in again}.isdisjoint({r["path"] for r in results})


def test_varianty_pocet_mimo_rozsah(pollinations, tmp_path):
    with pytest.raises(ValueError):
        sr.generate_image_variants("x", n=1, output_dir=str(tmp_path))
    with pytest.raises(ValueError):
        sr.generate_image_variants("x", n=5, output_dir=str(tmp_path))


def test_varianty_402_zastavi_davku(pollinations, tmp_path):
    responses = [_Resp(200, _png_bytes()), _Resp(402)]
    pollinations.setattr(sr.requests, "get",
                         lambda url, headers=None, params=None, timeout=None, stream=False: responses.pop(0))
    with pytest.raises(sr.PollinationsInsufficientBalance):
        sr.generate_image_variants("botanical", n=3, output_dir=str(tmp_path))
    assert len(list(tmp_path.glob("*.png"))) == 1  # hotová varianta zůstává


def test_evidence_v_manageru(tmp_path):
    from manager import db, product_types, publication

    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    product_id = conn.execute("INSERT INTO products (sku) VALUES ('SP-1')").lastrowid
    conn.commit()
    meta = sr._pollinations_metadata("hrad", sr.POLLINATIONS_DEFAULT_MODEL, 42, 1536, 2048)
    proof = tmp_path / "Art_A.pollinations.json"
    proof.write_text("{}", encoding="utf-8")
    product_types.add_pollinations_evidence(
        conn, product_id, metadata=meta, proof_path=str(proof))
    status = publication.license_evidence_status(conn, product_id)
    assert status["complete"] is True
    row = conn.execute("SELECT source, license, restrictions FROM licenses_assets").fetchone()
    assert "Pollinations" in row[0] and "flux.1-schnell" in row[1]
    assert "seed=42" in row[2] and "prompt=hrad" in row[2]
    # Alias a nedoložená licence evidenci nevytvoří.
    with pytest.raises(ValueError):
        product_types.add_pollinations_evidence(
            conn, product_id, metadata=dict(meta, model="flux"), proof_path="x.json")
    with pytest.raises(ValueError):
        product_types.add_pollinations_evidence(
            conn, product_id,
            metadata=dict(meta, model="jiny/model", model_license="neověřeno"),
            proof_path="x.json")
    conn.close()


def test_diagnostika_zustatek(monkeypatch):
    from gui import diagnostics

    monkeypatch.setenv("POLLINATIONS_API_KEY", "test")
    monkeypatch.setattr(diagnostics, "_ping", lambda url, headers=None: (True, "HTTP 200"))
    monkeypatch.setattr(diagnostics, "_fetch_json",
                        lambda url, headers=None: ({"balance": 1.5}, "HTTP 200"))
    checks = {c["name"]: c for c in diagnostics.run_checks()}
    row = checks["Pollinations zůstatek (Pollen)"]
    assert row["ok"] is True and "1.5 Pollen" in row["detail"]
    assert "flux.1-schnell" in row["detail"]

    monkeypatch.setattr(diagnostics, "_fetch_json",
                        lambda url, headers=None: ({"balance": 0}, "HTTP 200"))
    checks = {c["name"]: c for c in diagnostics.run_checks()}
    assert checks["Pollinations zůstatek (Pollen)"]["ok"] is False

    # Klíč bez oprávnění číst zůstatek není chyba diagnostiky.
    monkeypatch.setattr(diagnostics, "_fetch_json",
                        lambda url, headers=None: (None, "HTTP 403"))
    checks = {c["name"]: c for c in diagnostics.run_checks()}
    assert checks["Pollinations zůstatek (Pollen)"]["ok"] is True


def test_gui_varianty_route_a_karta(monkeypatch):
    from fastapi.testclient import TestClient

    from gui import app as gui_app, tasks

    monkeypatch.setenv("POLLINATIONS_API_KEY", "test")
    started = {}

    class _Job:
        id = "job-1"

    def fake_start(name, func, args=()):
        started.update(name=name, func=func, args=args)
        return _Job()

    monkeypatch.setattr(gui_app, "_start_job", fake_start)
    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")
    page = client.get("/generate")
    assert page.status_code == 200
    assert "Varianty návrhu / pozadí mockupů" in page.text
    assert "black-forest-labs/flux.1-schnell" in page.text

    resp = client.post("/generate/variants",
                       data={"prompt": "botanical", "count": "4", "purpose": "pozadi"},
                       follow_redirects=False)
    assert resp.status_code == 303 and "/jobs/job-1" in resp.headers["location"]
    assert started["func"] is tasks.generate_variants
    assert started["args"] == ("botanical", 4, "pozadi")

    resp = client.post("/generate/variants", data={"prompt": "  "},
                       follow_redirects=False)
    assert resp.status_code == 303 and "kind=bad" in resp.headers["location"]

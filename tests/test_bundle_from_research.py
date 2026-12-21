"""Testy: bundle se vytvoří podle průzkumu trhu (počet obrazů, cena, SEO), import průzkumu z AI v GUI, koláž pro libovolný počet obrazů."""

import json
import os

import pytest

pytest.importorskip("numpy")

from automation import market_research as mr  # noqa: E402
from automation import super_robot as sr  # noqa: E402


def _redirect_dirs(monkeypatch, root):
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


def _research(**overrides):
    data = {"bundle_theme": "Hidden Gem", "visual_style": "gems, deep blue", "target_audience": "collectors",
            "recommended_image_count": 4, "recommended_price": 7.9, "data_source": "ai_web_research", "confidence": "medium",
            "keywords": ["gem art", "boho", "crystal"], "prompts": [f"gem prompt number {i}" for i in range(1, 5)],
            "seo": {"title": "Gem Wall Art Set of 4", "description": "Lovely gems. Instant digital download.",
                    "tags": [f"tag{i}" for i in range(13)]},
            "market": {"competition_count": 400, "sample_size": 30}, "sources": [{"title": "Etsy", "url": "https://etsy.com/x"}]}
    data.update(overrides)
    return mr.normalize_research(data)


@pytest.fixture
def fake_pipeline(tmp_path, monkeypatch):
    """Bez sítě a těžké grafiky: obrazy jsou malé čtverce, tisky a mockupy se jen zaznamenají."""
    from PIL import Image

    _redirect_dirs(monkeypatch, tmp_path)
    calls = {"prompts": [], "overview_caption": None}

    def fake_image(prompt, **kwargs):
        calls["prompts"].append(prompt)
        img = Image.new("RGB", (30, 40), "red")
        return (img, {"provider": "Pollinations (gen.pollinations.ai)", "model": sr.POLLINATIONS_DEFAULT_MODEL,
         "seed": 1, "prompt": prompt, "generated_at": "2026-12-21T00:00:00+00:00",
         "terms_url": sr.POLLINATIONS_TERMS_URL, "model_license": "Apache 2.0"}) if kwargs.get("return_metadata") else img

    def fake_mockups(images, names, d, overview_caption=None):
        calls["overview_caption"] = overview_caption
        return len(names), []

    monkeypatch.setattr(sr, "generate_image", fake_image)
    monkeypatch.setattr(sr, "process_high_quality_print", lambda img, folder, name: None)
    monkeypatch.setattr(sr, "make_mockups", fake_mockups)
    return calls


# --- prompty podle průzkumu ---

class _Client:
    pass


def test_resolve_prompts_uses_supplied_and_fills_missing(monkeypatch):
    research = _research(prompts=["only one prompt here"], recommended_image_count=3)
    asked = []
    monkeypatch.setattr(sr, "get_prompts", lambda client, trend, count=5: asked.append(count) or ["extra a", "extra b"])
    assert sr.resolve_prompts(_Client(), research) == ["only one prompt here", "extra a", "extra b"]
    assert asked == [2]  # dogeneruje se jen to, co chybí

    full = _research()
    assert sr.resolve_prompts(None, full) == full["prompts"]  # kompletní prompty: Groq netřeba
    assert sr.resolve_prompts(_Client(), _research(recommended_image_count=3)) == full["prompts"][:3]


def test_resolve_prompts_without_groq(monkeypatch):
    short = _research(prompts=["p one prompt", "p two prompt"], recommended_image_count=5)
    assert sr.resolve_prompts(None, short) == ["p one prompt", "p two prompt"]  # počet se sníží
    with pytest.raises(RuntimeError):
        sr.resolve_prompts(None, _research(prompts=[]))


def test_get_prompts_respects_count(monkeypatch):
    monkeypatch.setattr(sr, "groq_complete", lambda c, p: json.dumps({"prompts": ["a one", "b two"]}))
    assert len(sr.get_prompts(object(), {"bundle_theme": "X", "visual_style": "y"}, count=6)) == 6
    assert len(sr.get_prompts(object(), {"bundle_theme": "X", "visual_style": "y"})) == 5


# --- bundle podle průzkumu ---

def test_build_bundle_follows_research_price_count_seo_and_skips_groq(fake_pipeline, tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "groq_complete", lambda c, p: pytest.fail("SEO je v průzkumu kompletní, Groq se nesmí volat"))
    research = _research()
    path = sr.build_bundle(object(), research, sr.resolve_prompts(None, research), progress=(0, 100))
    assert len(fake_pipeline["prompts"]) == 4 and fake_pipeline["overview_caption"] == "Set of 4 Printable Wall Art"
    meta = json.loads(open(os.path.join(path, "03_Metadata", "listing_data.json"), encoding="utf-8").read())
    assert meta["pricing"] == {"currency": "EUR", "amount": 7.9}                   # cena z průzkumu, ne výchozí
    assert meta["title"] == "Gem Wall Art Set of 4" and meta["images_generated"] == 4
    assert meta["seo_tags"][:3] == ["tag0", "tag1", "tag2"] and len(meta["seo_tags"]) == 13
    assert meta["research"]["data_source"] == "ai_web_research" and meta["research"]["recommended_price"] == 7.9
    saved = json.loads(open(os.path.join(path, "03_Metadata", "market_research.json"), encoding="utf-8").read())
    assert saved["bundle_theme"] == "Hidden Gem" and "prompts" not in saved


def test_build_bundle_fills_missing_seo_with_groq_using_count_and_keywords(fake_pipeline, monkeypatch):
    seen = []
    answer = "TITLE: Gem Set of 4\nDESCRIPTION: Nice.\nTAGS: gems, stones\n"
    monkeypatch.setattr(sr, "groq_complete", lambda c, p: seen.append(p) or answer)
    research = _research(seo={})
    path = sr.build_bundle(object(), research, research["prompts"], progress=(0, 100))
    assert "SET of 4" in seen[0] and "gem art" in seen[0]
    meta = json.loads(open(os.path.join(path, "03_Metadata", "listing_data.json"), encoding="utf-8").read())
    assert meta["title"] == "Gem Set of 4"
    assert meta["seo_tags"][:5] == ["gems", "stones", "gem art", "boho", "crystal"]  # + reálná klíčová slova
    assert meta["seo_generated"] is False  # SEO nekompletní (5 tagů) → doplněno z tématu (B-10)
    assert "hidden" in [t.lower() for t in meta["seo_tags"]]


def test_build_bundle_without_research_keeps_default_price(fake_pipeline):
    path = sr.build_bundle(None, {"bundle_theme": "Plain"}, ["a prompt", "b prompt", "c prompt"], progress=(0, 100))
    meta = json.loads(open(os.path.join(path, "03_Metadata", "listing_data.json"), encoding="utf-8").read())
    assert meta["pricing"]["amount"] == sr.DEFAULT_PRICE_BUNDLE and "research" not in meta


def test_run_generation_mode_with_complete_research_needs_no_groq(fake_pipeline, monkeypatch):
    monkeypatch.setattr(sr, "GROQ_API_KEY", None)
    path = sr.run_generation_mode(interactive=False, research=_research(recommended_image_count=3))
    assert path and len(fake_pipeline["prompts"]) == 3
    assert sr.run_generation_mode(interactive=False) is False  # bez průzkumu a bez Groq se nespustí


def test_market_research_saves_result_and_uses_real_data(tmp_path, monkeypatch):
    _redirect_dirs(monkeypatch, tmp_path)

    class Search:
        def search(self, keywords, limit=100, sort_on="score"):
            listings = [{"listing_id": i, "title": f"Set of 3 gem prints {i}", "num_favorers": 50, "tags": ["gem"],
                         "listing_type": "download", "price": {"amount": 800, "divisor": 100, "currency_code": "EUR"}} for i in range(12)]
            return {"count": 123, "results": listings}

    monkeypatch.setattr(sr, "_market_search", lambda: Search())
    research = sr.market_research(None, theme="Gem")
    assert research["data_source"] == "etsy_api" and research["recommended_image_count"] == 3
    assert research["market"]["competition_count"] == 123 and research["research_id"]
    assert mr.load_research(research["research_id"], sr.RESEARCH_DIR)["bundle_theme"] == "Gem"


# --- koláž pro libovolný počet obrazů ---

@pytest.mark.parametrize("n", range(2, 13))
def test_overview_layout_fits_every_count(n):
    rows, fw, fh = sr._overview_layout(list(range(n)), 3000, 2250, 70)
    assert sum(len(r) for r in rows) == n and max(len(r) for r in rows) <= 4
    assert max(len(r) for r in rows) - min(len(r) for r in rows) <= 1
    assert max(len(r) for r in rows) * fw + 70 * (max(len(r) for r in rows) - 1) <= 3000
    assert fh * len(rows) + 70 * (len(rows) - 1) <= 2250 - 200 and abs(fh / fw - 4 / 3) < 0.01


@pytest.mark.parametrize("n", [2, 8, 12])
def test_bundle_overview_renders_many_images(tmp_path, n):
    from PIL import Image

    out = tmp_path / "o.jpg"
    assert sr.create_bundle_overview([Image.new("RGB", (30, 40), "blue") for _ in range(n)], str(out), f"Set of {n}") is True
    with Image.open(out) as img:
        assert img.size == (3000, 2250)


# --- GUI: import průzkumu z AI ---

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from gui import tasks  # noqa: E402
from src import jobs  # noqa: E402

AI_ANSWER = """Tady je výsledek průzkumu:
```json
{"bundle_theme": "Moody Forest", "visual_style": "fog, pines", "recommended_image_count": "6", "recommended_price": "8,90 €",
 "market": {"competition_count": 5000}, "confidence": "medium", "data_source": "ai_web_research",
 "sources": [{"title": "Etsy", "url": "https://www.etsy.com/search?q=forest"}],
 "rationale": {"niche": "Nízká konkurence."}}
```"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json", log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    monkeypatch.setattr(tasks, "RESEARCH_DIR", tmp_path / "research")
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def test_generate_page_shows_prompt_for_any_ai(client):
    page = client.get("/generate", params={"prompt_theme": "Dark Academia"})
    assert page.status_code == 200
    assert "Import průzkumu z libovolné AI" in page.text and "Dark Academia" in page.text and "recommended_image_count" in page.text
    download = client.get("/generate/research-prompt", params={"theme": "Boho"})
    assert download.status_code == 200 and "Boho" in download.text and "attachment" in download.headers["content-disposition"]


def test_import_preview_and_build_from_research(client, monkeypatch):
    started = {}
    monkeypatch.setattr(tasks, "missing_keys", lambda keys: [])
    monkeypatch.setattr(tasks, "generate_bundle", lambda theme="", research_id="": started.update(theme=theme, rid=research_id) or "ok")

    bad = client.post("/generate/research/import", data={"research_json": "to není json"}, follow_redirects=False)
    assert bad.status_code == 400 and "nenašel platný JSON" in bad.text and "to není json" in bad.text
    no_theme = client.post("/generate/research/import", data={"research_json": '{"recommended_price": 9}'}, follow_redirects=False)
    assert no_theme.status_code == 400 and "bundle_theme" in no_theme.text

    imported = client.post("/generate/research/import", data={"research_json": AI_ANSWER}, follow_redirects=False)
    assert imported.status_code == 303 and imported.headers["location"].startswith("/generate?research=")
    rid = imported.headers["location"].split("research=")[1].split("&")[0]

    page = client.get(f"/generate?research={rid}")
    assert page.status_code == 200
    for expected in ("Moody Forest", "6 obrazů", "8.90 EUR", "Vytvořit bundle podle tohoto průzkumu", "Uložené průzkumy"):
        assert expected in page.text, expected

    build = client.post(f"/generate/research/{rid}/build", follow_redirects=False)
    assert build.status_code == 303 and build.headers["location"].startswith("/jobs/")
    assert client.post("/generate/research/neexistuje/build", follow_redirects=False).headers["location"].startswith("/generate?")


def test_build_from_research_requires_keys(client, monkeypatch):
    rid = tasks.import_research(AI_ANSWER)
    monkeypatch.setattr(tasks, "missing_keys", lambda keys: [k for k in keys if k == "POLLINATIONS_API_KEY"])
    response = client.post(f"/generate/research/{rid}/build", follow_redirects=False)
    assert response.status_code == 303 and "kind=bad" in response.headers["location"] and "POLLINATIONS" in response.headers["location"]


def test_research_only_job_requires_a_data_source(client, monkeypatch):
    monkeypatch.setattr(tasks, "missing_keys", lambda keys: list(keys))
    monkeypatch.setattr(tasks, "etsy_data_available", lambda: False)
    response = client.post("/generate/research", data={"theme": ""}, follow_redirects=False)
    assert response.status_code == 303 and "kind=bad" in response.headers["location"]
    monkeypatch.setattr(tasks, "missing_keys", lambda keys: [])
    monkeypatch.setattr(tasks, "run_market_research", lambda theme="": "ok")
    started = client.post("/generate/research", data={"theme": "Boho"}, follow_redirects=False)
    assert started.status_code == 303 and started.headers["location"].startswith("/jobs/")


def test_required_keys_depend_on_research_completeness():
    assert tasks.build_required_keys(_research()) == ["POLLINATIONS_API_KEY"]
    assert tasks.build_required_keys(_research(seo={})) == ["GROQ_API_KEY", "POLLINATIONS_API_KEY"]
    assert tasks.build_required_keys(_research(prompts=[])) == ["GROQ_API_KEY", "POLLINATIONS_API_KEY"]

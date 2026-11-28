"""Testy průzkumu trhu: normalizace/import z AI, měření na (falešných) datech z Etsy, doporučení, ukládání."""

import json

import pytest

from automation import market_research as mr

SETTINGS = mr.Settings()


# --- čísla, JSON, normalizace ---

@pytest.mark.parametrize("raw, expected", [
    ("9,90 €", 9.9), ("€9.90", 9.9), (9.9, 9.9), ("1,250", 1250.0), ("1.250,50", 1250.5), ("1,250.50", 1250.5),
    ("12", 12.0), ("abc", None), (None, None), (True, None),
])
def test_to_number(raw, expected):
    assert mr.to_number(raw) == expected


def test_extract_json_from_chatty_markdown_answer():
    text = 'Tady je výsledek:\n```json\n{"bundle_theme": "Boho", "a": {"b": 1}}\n```\nHodně štěstí!'
    assert mr.extract_json(text)["bundle_theme"] == "Boho"
    with pytest.raises(mr.ResearchError):
        mr.extract_json("žádný json tady není")
    with pytest.raises(mr.ResearchError):
        mr.extract_json("")


def test_normalize_minimal_uses_defaults_and_warns():
    r = mr.normalize_research({"bundle_theme": "Boho Sun"}, SETTINGS)
    assert r["recommended_image_count"] == 5 and r["recommended_price"] == 9.9 and r["currency"] == "EUR"
    assert r["data_source"] == "ai_import" and r["confidence"] == "low" and r["prompts"] == []
    assert len(r["warnings"]) >= 3  # styl, počet obrazů, cena


def test_normalize_requires_theme_and_object():
    with pytest.raises(mr.ResearchError):
        mr.normalize_research({"recommended_price": 9}, SETTINGS)
    with pytest.raises(mr.ResearchError):
        mr.normalize_research([1, 2], SETTINGS)


def test_normalize_full_import_with_aliases_wrapper_and_conversion():
    data = {"research": {
        "theme": "Japandi Line Art", "style": "soft neutrals", "image_count": "7", "price": {"amount": 12.0, "currency": "USD"},
        "price_range": {"low": "€6", "median": 9, "high": 14},
        "market": {"competition": "12,345", "avg_favorites": 80.26, "sample_size": 40, "bundle_sizes": {"3": 10, "5": "20", "x": 1}},
        "seo": {"title": "T" * 200, "description": "Great.\n\n\n\nBuy.", "tags": "a, b, a, " + "x" * 30 + ",c"},
        "prompts": ["prompt one", {"prompt": "prompt two"}, "", "  "],
        "sources": ["https://etsy.com/x", {"title": "t", "url": "ftp://bad"}, {"title": "ok", "url": "https://a.b/c"}],
        "confidence": "HIGH", "rationale": "Proto.",
    }}
    r = mr.normalize_research(data, SETTINGS)
    assert r["recommended_image_count"] == 7
    assert r["recommended_price"] == pytest.approx(10.32)  # 12 USD * 0.86
    assert r["price_range"] == {"low": 6.0, "median": 9.0, "high": 14.0}
    assert r["market"]["competition_count"] == 12345 and r["market"]["avg_favorites"] == 80.3
    assert r["market"]["bundle_sizes"] == {"3": 10, "5": 20}
    assert len(r["seo"]["title"]) <= 140 and r["seo"]["tags"] == ["a", "b", "x" * 20, "c"]
    assert "\n\n\n" not in r["seo"]["description"]
    assert r["prompts"] == ["prompt one", "prompt two"]
    assert [s["url"] for s in r["sources"]] == ["https://etsy.com/x", "https://a.b/c"]
    assert r["confidence"] == "high" and r["rationale"] == {"summary": "Proto."}
    assert any("2 promptů" in w for w in r["warnings"])  # 2 prompty vs. 7 obrazů


def test_normalize_clamps_count_and_price_and_rejects_unknown_currency():
    r = mr.normalize_research({"bundle_theme": "X", "recommended_image_count": 40, "recommended_price": 0.5}, SETTINGS)
    assert r["recommended_image_count"] == 12 and r["recommended_price"] == SETTINGS.min_price
    r = mr.normalize_research({"bundle_theme": "X", "recommended_image_count": 1, "recommended_price": "500"}, SETTINGS)
    assert r["recommended_image_count"] == 3 and r["recommended_price"] == SETTINGS.max_price
    r = mr.normalize_research({"bundle_theme": "X", "recommended_price": "100 Kč", "currency": "CZK"}, SETTINGS)
    assert r["recommended_price"] == SETTINGS.default_price and any("CZK" in w for w in r["warnings"])


def test_parse_text_never_claims_etsy_api_source():
    r = mr.parse_research_text('{"bundle_theme": "X", "data_source": "etsy_api"}', SETTINGS)
    assert r["data_source"] == "ai_import"
    assert mr.parse_research_text('{"bundle_theme": "X", "data_source": "ai_web_research"}')["data_source"] == "ai_web_research"


def test_normalized_research_is_idempotent():
    once = mr.normalize_research({"bundle_theme": "X", "recommended_image_count": 6, "recommended_price": 8.9, "prompts": ["abcdef"] * 6}, SETTINGS)
    twice = mr.normalize_research(once, SETTINGS)
    assert {k: v for k, v in once.items() if k != "warnings"} == {k: v for k, v in twice.items() if k != "warnings"}


# --- titulky, ceny, statistiky ---

@pytest.mark.parametrize("title, size", [
    ("Set of 3 Botanical Prints", 3), ("6 Piece Wall Art Set", 6), ("Boho 5 prints digital", 5), ("Set Of 12 Posters", 12),
    ("8x10 print, instant download", None), ("Wall art 11 x 14 prints printable", None), ("Single Print", None),
    ("Set of 30 prints", None), ("3-piece gallery wall", 3),
])
def test_bundle_size_from_title(title, size):
    assert mr.bundle_size_from_title(title) == size


def _listing(i, title, price, favorers=10, tags=("wall art",), digital=True, currency="EUR"):
    return {"listing_id": i, "title": title, "num_favorers": favorers, "tags": list(tags),
            "listing_type": "download" if digital else "physical",
            "price": {"amount": int(price * 100), "divisor": 100, "currency_code": currency}}


def test_analyze_listings_dedupes_filters_physical_and_converts_currency():
    listings = [
        _listing(1, "Set of 3 Prints", 10, 50, tags=("boho", "Wall Art")),
        _listing(1, "Set of 3 Prints", 10, 50),  # duplicita
        _listing(2, "Framed print", 40, digital=False),
        _listing(3, "Set of 5 Prints", 10, 5, currency="USD", tags=("boho",)),
    ]
    stats = mr.analyze_listings(listings, SETTINGS)
    assert stats["sample_size"] == 2 and stats["prices"] == [10.0, 8.6]
    assert stats["bundles"][1] == {"size": 5, "price": 8.6, "favorites": 5}
    assert stats["tags"][0] == ("boho", 2)


def test_recommend_from_stats_picks_popular_size_and_price_below_median():
    bundles = [{"size": 5, "price": p, "favorites": 20} for p in (8, 9, 10, 11, 12)] + \
              [{"size": 3, "price": 5, "favorites": 1} for _ in range(3)]
    rec = mr.recommend_from_stats({"bundles": bundles, "prices": []}, SETTINGS)
    assert rec["count"] == 5
    assert rec["price"] == 9.9 and rec["price_range"]["median"] == 10.0  # p40 = 9.6 -> 9.90
    assert rec["bundle_sizes"] == {"3": 3, "5": 5}


def test_recommend_from_stats_defaults_with_little_data():
    rec = mr.recommend_from_stats({"bundles": [{"size": 3, "price": 4, "favorites": 0}], "prices": [5.0, 6.0]}, SETTINGS)
    assert rec["count"] == 5 and rec["price"] == SETTINGS.default_price
    assert "Málo" in rec["count_note"] and "Málo" in rec["price_note"]


# --- klient a automatický průzkum (bez sítě) ---

class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code, self._payload, self.text = status, payload or {}, "x"

    def json(self):
        return self._payload


class FakeHttp:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, headers, params, timeout):
        self.calls.append((headers, params))
        return self.responses.pop(0)


def test_client_sends_key_retries_and_flags_bad_key():
    http = FakeHttp([FakeResponse(429), FakeResponse(200, {"count": 3, "results": []})])
    client = mr.EtsyMarketClient("KEY", "SECRET", http=http, sleep=lambda s: None)
    assert client.search("boho")["count"] == 3
    assert http.calls[0][0] == {"x-api-key": "KEY:SECRET"} and http.calls[0][1]["limit"] == 100
    with pytest.raises(mr.MarketDataError) as err:
        mr.EtsyMarketClient("KEY", http=FakeHttp([FakeResponse(403)]), sleep=lambda s: None).search("x")
    assert err.value.fatal is True
    with pytest.raises(mr.MarketDataError) as err:
        mr.EtsyMarketClient("KEY", http=FakeHttp([FakeResponse(500)] * 3), sleep=lambda s: None).search("x")
    assert err.value.fatal is False


class FakeSearch:
    """Falešné Etsy: 'cheap' nika má velkou konkurenci, 'gem' nika malou a oblíbené sady po 6 kusech."""

    def __init__(self):
        self.queries = []

    def search(self, keywords, limit=100, sort_on="score"):
        self.queries.append(keywords)
        if "gem" in keywords:
            results = [_listing(i, f"Set of 6 gem prints {i}", 7 + i % 3, favorers=200, tags=("gem art", "boho")) for i in range(30)]
            return {"count": 400, "results": results}
        results = [_listing(100 + i, f"Set of 3 other prints {i}", 4, favorers=2) for i in range(30)]
        return {"count": 90000, "results": results}


CANDIDATES_JSON = json.dumps({"candidates": [
    {"theme": "Cheap Crowd", "search_query": "cheap", "visual_style": "plain", "audience": "all"},
    {"theme": "Hidden Gem", "search_query": "gem", "visual_style": "gem style", "audience": "collectors"},
]})


def test_discover_with_real_data_picks_best_niche_and_recommends_from_market():
    answers = iter([CANDIDATES_JSON, json.dumps({"visual_style": "glittering gems, deep blue", "target_audience": "gem fans",
                                                 "niche": "Nízká konkurence a vysoké oblíbení."})])
    logs = []
    r = mr.discover(lambda p: next(answers), FakeSearch(), mr.Settings(candidates=2), log=logs.append)
    assert r["bundle_theme"] == "Hidden Gem" and r["data_source"] == "etsy_api"
    assert r["recommended_image_count"] == 6                                  # z titulků konkurence
    assert 7 <= r["recommended_price"] <= 9.9 and str(r["recommended_price"]).endswith("9")  # .90 pod mediánem
    assert r["market"]["competition_count"] == 400 and r["market"]["sample_size"] == 30
    assert r["visual_style"] == "glittering gems, deep blue" and r["keywords"][0] == "gem art"
    assert [c["theme"] for c in r["candidates"]] == ["Hidden Gem", "Cheap Crowd"]
    assert r["confidence"] in ("medium", "high") and r["rationale"]["price"]


def test_discover_with_theme_measures_only_that_theme_without_llm():
    search = FakeSearch()
    r = mr.discover(None, search, SETTINGS, theme="Cheap Crowd", log=lambda m: None)
    assert r["bundle_theme"] == "Cheap Crowd" and r["data_source"] == "etsy_api"
    assert len(search.queries) == 2 and all("Cheap Crowd" in q for q in search.queries)
    assert r["visual_style"] == mr.DEFAULT_STYLE


def test_discover_falls_back_to_seed_niches_when_llm_fails():
    def broken(prompt):
        raise RuntimeError("404")

    search = FakeSearch()
    r = mr.discover(broken, search, mr.Settings(candidates=3), log=lambda m: None)
    assert r["data_source"] == "etsy_api" and len(search.queries) == 6  # 3 záložní niky x 2 dotazy


def test_discover_without_etsy_key_is_marked_as_estimate():
    r = mr.discover(None, None, SETTINGS, log=lambda m: None)
    assert r["data_source"] == "llm_estimate" and r["confidence"] == "low" and r["bundle_theme"]
    answer = json.dumps({"bundle_theme": "AI Pick", "recommended_image_count": 4, "recommended_price": 7.9})
    r = mr.discover(lambda p: answer, None, SETTINGS, log=lambda m: None)
    assert (r["bundle_theme"], r["recommended_image_count"], r["recommended_price"]) == ("AI Pick", 4, 7.9)
    assert r["data_source"] == "llm_estimate"
    r = mr.discover(None, None, SETTINGS, theme="Moje téma", log=lambda m: None)
    assert r["bundle_theme"] == "Moje téma"


def test_discover_bad_key_falls_back_to_estimate_and_reports_progress():
    class Denied:
        def search(self, *a, **k):
            raise mr.MarketDataError("klíč", fatal=True)

    steps = []
    r = mr.discover(None, Denied(), mr.Settings(candidates=2), step=steps.append, log=lambda m: None)
    assert r["data_source"] == "llm_estimate" and len(steps) == 1  # po fatální chybě se nepokračuje


# --- prompt pro AI, ukládání ---

def test_ai_prompt_contains_schema_theme_and_roundtrips_through_import():
    prompt = mr.build_ai_prompt("Dark Academia", today="2026-11-23")
    assert '"Dark Academia"' in prompt and "2026-11-23" in prompt and "NEVER invent" in prompt
    for key in ("bundle_theme", "recommended_image_count", "recommended_price", "price_range", "market", "seo", "prompts", "sources", "confidence"):
        assert f'"{key}"' in prompt
    assert "Pick the best niche yourself" in mr.build_ai_prompt("")
    # ukázkový JSON z promptu se musí dát načíst importem (po nahrazení zástupných hodnot platným JSON)
    example = prompt[prompt.index("{\n  \"bundle_theme\""):]
    assert mr.extract_json(example.replace("0.0", "1.0").replace("| medium | high", ""))["bundle_theme"]


def test_save_load_list_and_id_validation(tmp_path):
    r = mr.normalize_research({"bundle_theme": "Mělník & Co", "recommended_image_count": 4, "recommended_price": 8.9}, SETTINGS)
    rid = mr.save_research(r, tmp_path)
    assert rid.endswith("Melnik-Co") and (tmp_path / f"{rid}.json").is_file()
    assert mr.save_research(r, tmp_path) != rid  # stejné téma ve stejné vteřině nepřepíše soubor
    loaded = mr.load_research(rid, tmp_path)
    assert loaded["bundle_theme"] == "Mělník & Co" and loaded["recommended_image_count"] == 4
    listed = mr.list_researches(tmp_path)
    assert len(listed) == 2 and listed[0]["count"] == 4 and listed[0]["price"] == 8.9
    for bad in ("../x", "a/b", "", "x" * 200, None):
        with pytest.raises(mr.ResearchError):
            mr.load_research(bad, tmp_path)
    with pytest.raises(mr.ResearchError):
        mr.load_research("neexistuje", tmp_path)
    assert mr.list_researches(tmp_path / "none") == []


def test_settings_from_config():
    s = mr.settings_from_config({"research": {"min_price": 5, "max_price": "20", "candidates": 99, "fx_to_eur": {"czk": 0.04, "USD": "0.9"}}}, 7.5)
    assert (s.default_price, s.min_price, s.max_price, s.candidates) == (7.5, 5.0, 20.0, 10)
    assert s.fx_to_eur["CZK"] == 0.04 and s.fx_to_eur["USD"] == 0.9 and s.fx_to_eur["EUR"] == 1.0
    assert mr.settings_from_config(None).candidates == 6

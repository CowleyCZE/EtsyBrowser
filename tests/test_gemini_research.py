"""Offline testy Gemini Deep Research (bod 144).

Šablona zadání obsahuje trh/jazyk/datum/citace, import do research_runs
je idempotentní, prázdná/příliš velká zpráva se odmítne, zpráva bez
zdrojů se jen označí a GUI/MCP cesta funguje bez sítě (conftest síť
blokuje).
"""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from gui.app import app
from manager import db, gemini_research
from mcp_server import access, service_layer

REPORT = (
    "# Trendy japandi wall-artu\n\n"
    "Neutrální botanické motivy rostou "
    "([Etsy Seller Handbook](https://www.etsy.com/seller-handbook)).\n"
    "Další zdroj: https://example.com/trendy-2026.\n"
)


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


@pytest.mark.parametrize("kind", ["trend", "competition", "seo"])
def test_sablona_obsahuje_trh_jazyk_datum_a_citace(kind):
    prompt = gemini_research.build_prompt(
        kind, "japandi botanical wall art", today=date(2026, 12, 26))
    assert "japandi botanical wall art" in prompt
    assert "Evropa" in prompt
    assert "angličtina" in prompt
    assert "2026-12-26" in prompt
    assert "citaci zdroje" in prompt
    assert "URL" in prompt
    assert "EUR" in prompt
    assert "Nevymýšlej" in prompt


def test_sablona_odmitne_neznamou_a_prazdne_tema():
    with pytest.raises(ValueError, match="Neznámá šablona"):
        gemini_research.build_prompt("neznama", "téma")
    with pytest.raises(ValueError, match="nesmí být prázdné"):
        gemini_research.build_prompt("trend", "  ")


def test_import_ulozi_zdroj_datum_a_odkazy(conn):
    result = gemini_research.import_report(
        conn, query="japandi trendy", report_text=REPORT,
        run_at="2026-12-26", template_kind="trend")
    assert result["created"] is True
    assert result["duplicate"] is False
    assert result["source"] == "gemini_deep_research"
    assert result["sources_missing"] is False
    assert result["source_urls"] == [
        "https://www.etsy.com/seller-handbook",
        "https://example.com/trendy-2026",
    ]
    row = conn.execute(
        "SELECT query, parameters, source, run_at FROM research_runs "
        "WHERE id = ?", (result["research_run_id"],)).fetchone()
    assert row[0] == "japandi trendy"
    assert row[2] == "gemini_deep_research"
    assert row[3] == "2026-12-26"
    params = json.loads(row[1])
    assert params["report_text"] == REPORT.strip()
    assert params["template_kind"] == "trend"
    assert params["content_sha256"] == result["content_sha256"]


def test_import_je_idempotentni(conn):
    first = gemini_research.import_report(
        conn, query="japandi trendy", report_text=REPORT,
        run_at="2026-12-26")
    second = gemini_research.import_report(
        conn, query="japandi trendy", report_text=REPORT,
        run_at="2026-12-26")
    assert second["duplicate"] is True
    assert second["created"] is False
    assert second["research_run_id"] == first["research_run_id"]
    count = conn.execute(
        "SELECT COUNT(*) FROM research_runs "
        "WHERE source = 'gemini_deep_research'").fetchone()[0]
    assert count == 1


def test_import_odmitne_prazdnou_a_prilis_velkou_zpravu(conn):
    with pytest.raises(ValueError, match="nesmí být prázdná"):
        gemini_research.import_report(
            conn, query="téma", report_text="   ", run_at="2026-12-26")
    with pytest.raises(ValueError, match="příliš velká"):
        gemini_research.import_report(
            conn, query="téma",
            report_text="x" * (gemini_research.MAX_REPORT_CHARS + 1),
            run_at="2026-12-26")
    with pytest.raises(ValueError, match="nesmí být prázdný"):
        gemini_research.import_report(
            conn, query="", report_text=REPORT, run_at="2026-12-26")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        gemini_research.import_report(
            conn, query="téma", report_text=REPORT, run_at="26.12.2026")
    with pytest.raises(ValueError, match="budoucnosti"):
        gemini_research.import_report(
            conn, query="téma", report_text=REPORT, run_at="2999-01-01")
    assert conn.execute(
        "SELECT COUNT(*) FROM research_runs").fetchone()[0] == 0


def test_zprava_bez_zdroju_se_jen_oznaci(conn):
    result = gemini_research.import_report(
        conn, query="téma bez zdrojů",
        report_text="Zpráva bez jediné citace a odkazu.",
        run_at="2026-12-26")
    assert result["created"] is True
    assert result["sources_missing"] is True
    assert result["source_urls"] == []
    assert any("URL zdrojů" in warning for warning in result["warnings"])
    listed = gemini_research.list_reports(conn)
    assert listed[0]["sources_missing"] is True
    assert "report_text" not in listed[0]
    with_text = gemini_research.list_reports(conn, include_text=True)
    assert "bez jediné citace" in with_text[0]["report_text"]


def test_gui_stranka_zadani_a_import(tmp_path, monkeypatch):
    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    client = TestClient(app, base_url="http://127.0.0.1")

    page = client.get("/manager/research")
    assert page.status_code == 200
    assert "Gemini Deep Research" in page.text
    assert "Vygenerovat zadání" in page.text

    generated = client.get(
        "/manager/research",
        params={"template_kind": "seo", "topic": "botanical posters"})
    assert generated.status_code == 200
    assert "Zadání pro Gemini Deep Research" in generated.text
    assert "botanical posters" in generated.text
    assert "citaci zdroje" in generated.text

    imported = client.post(
        "/manager/research/import",
        data={"query": "botanical posters", "run_at": "2026-12-26",
              "template_kind": "seo", "report_text": REPORT},
        follow_redirects=True)
    assert imported.status_code == 200
    assert "Rešerše uložena" in imported.text
    assert "botanical posters" in imported.text

    duplicate = client.post(
        "/manager/research/import",
        data={"query": "botanical posters", "run_at": "2026-12-26",
              "template_kind": "seo", "report_text": REPORT},
        follow_redirects=True)
    assert "duplicita nevznikla" in duplicate.text

    empty = client.post(
        "/manager/research/import",
        data={"query": "x", "run_at": "2026-12-26", "report_text": ""},
        follow_redirects=True)
    assert "nesmí být prázdná" in empty.text


def test_gui_import_souboru_exportu(tmp_path, monkeypatch):
    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.post(
        "/manager/research/import",
        data={"query": "export z Docs", "run_at": "2026-12-26"},
        files={"report_file": ("zprava.md", REPORT.encode("utf-8"),
                               "text/markdown")},
        follow_redirects=True)
    assert response.status_code == 200
    assert "Rešerše uložena" in response.text


def test_mcp_nastroje_prompt_import_list(tmp_path, monkeypatch):
    path = tmp_path / "manager.db"
    db.migrate(path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))

    assert access.TOOL_RISK["manager_gemini_research_prompt"] == "R"
    assert access.TOOL_RISK["manager_gemini_research_import"] == "W"
    assert access.TOOL_RISK["manager_gemini_research_list"] == "R"

    prompt = service_layer.call_tool(
        "manager_gemini_research_prompt",
        {"template_kind": "competition", "topic": "vintage herb posters"})
    assert prompt.ok is True
    assert "vintage herb posters" in prompt.data["prompt"]

    dry = service_layer.call_tool(
        "manager_gemini_research_import",
        {"query": "vintage herb", "report_text": REPORT,
         "run_at": "2026-12-26", "dry_run": True})
    assert dry.ok is True
    assert dry.data["dry_run"] is True
    assert dry.data["sources_missing"] is False

    imported = service_layer.call_tool(
        "manager_gemini_research_import",
        {"query": "vintage herb", "report_text": REPORT,
         "run_at": "2026-12-26", "template_kind": "competition"})
    assert imported.ok is True
    assert imported.data["created"] is True

    listed = service_layer.call_tool("manager_gemini_research_list", {})
    assert listed.ok is True
    assert listed.data["count"] == 1
    assert listed.data["reports"][0]["query"] == "vintage herb"

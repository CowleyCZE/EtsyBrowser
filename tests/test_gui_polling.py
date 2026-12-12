"""Polling stránek úloh se zastaví po dokončení a access log je tišší."""

import logging
from pathlib import Path

from gui.__main__ import _PollingAccessFilter

TEMPLATES = Path(__file__).resolve().parent.parent / "gui" / "templates"


def _template(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


def test_dashboard_a_seznam_uloh_zastavi_polling_bez_aktivni_ulohy():
    for name in ("dashboard.html", "jobs.html"):
        html = _template(name)
        assert "var timer = setInterval(poll" in html
        assert "if (!data.active) clearInterval(timer);" in html


def test_detail_ulohy_se_po_dokonceni_nenacita_dokola():
    html = _template("job.html")
    assert "var timer = setInterval(poll" in html
    assert "clearInterval(timer)" in html
    # Reload jen při přechodu aktivní -> dokončená, ne při každém pollu.
    assert "if (wasActive) location.reload();" in html
    assert "if (!data.active) location.reload();" not in html


def _record(method: str, path: str, status: int) -> logging.LogRecord:
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                 '%s - "%s %s HTTP/%s" %d', None, None)
    record.args = ("127.0.0.1:1234", method, path, "1.1", status)
    return record


def test_access_log_potlaci_jen_uspesny_polling():
    filtr = _PollingAccessFilter()
    assert filtr.filter(_record("GET", "/jobs/api", 200)) is False
    assert filtr.filter(_record("GET", "/jobs/261212-224756-0029/api", 200)) is False
    assert filtr.filter(_record("GET", "/jobs/api", 500)) is True
    assert filtr.filter(_record("GET", "/jobs", 200)) is True
    assert filtr.filter(_record("POST", "/jobs/api", 200)) is True
    assert filtr.filter(_record("GET", "/", 200)) is True

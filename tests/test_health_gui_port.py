"""Health GUI detekce: identita odpovědi, fallback port, runtime soubor.

Na notebooku majitele drží port 8080 SearXNG a GUI běží na 8081;
původní TCP kontrola hlásila falešně reachable=true pro cizí službu.
Síť je v testech zakázaná, HTTPConnection se mockuje.
"""

import http.client
import json

from mcp_server import service_layer

GUI_HTML = '<html><head><title>EtsyBrowser</title></head><body>' \
           '<span class="brand">EtsyBrowser</span></body></html>'
FOREIGN_HTML = '<html><head><title>Football Analysis Engine Search' \
               '</title></head><body>SearXNG</body></html>'


def _mock_ports(monkeypatch, bodies: dict[int, str]):
    """HTTPConnection vrací tělo podle portu; neznámý port = odmítnuto."""
    class FakeResponse:
        status = 200

        def __init__(self, body):
            self._body = body.encode("utf-8")

        def read(self, _limit=-1):
            return self._body

    class FakeConnection:
        def __init__(self, _host, port, timeout=None):
            self._port = port

        def request(self, *_args, **_kwargs):
            if self._port not in bodies:
                raise OSError("connection refused")

        def getresponse(self):
            return FakeResponse(bodies[self._port])

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", FakeConnection)


def test_cizi_sluzba_neni_gui(tmp_path, monkeypatch):
    _mock_ports(monkeypatch, {8080: FOREIGN_HTML})
    monkeypatch.setenv("GUI_PORT", "8080")
    info = service_layer._gui_health(tmp_path)
    assert info["reachable"] is False
    assert info["identity_verified"] is False


def test_spravna_identita_je_gui(tmp_path, monkeypatch):
    _mock_ports(monkeypatch, {8080: GUI_HTML})
    monkeypatch.setenv("GUI_PORT", "8080")
    info = service_layer._gui_health(tmp_path)
    assert info == {"port": 8080, "preferred_port": 8080,
                    "reachable": True, "identity_verified": True}


def test_fallback_port_za_cizi_sluzbou(tmp_path, monkeypatch):
    # 8080 drží SearXNG, GUI běží na fallback portu 8081.
    _mock_ports(monkeypatch, {8080: FOREIGN_HTML, 8081: GUI_HTML})
    monkeypatch.setenv("GUI_PORT", "8080")
    info = service_layer._gui_health(tmp_path)
    assert info["reachable"] is True
    assert info["port"] == 8081
    assert info["preferred_port"] == 8080


def test_runtime_soubor_ma_prednost(tmp_path, monkeypatch):
    _mock_ports(monkeypatch, {9090: GUI_HTML})
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "gui-runtime.json").write_text(
        json.dumps({"port": 9090, "pid": 123}), encoding="utf-8")
    monkeypatch.setenv("GUI_PORT", "8080")
    info = service_layer._gui_health(tmp_path)
    assert info["port"] == 9090
    assert info["reachable"] is True


def test_poskozeny_runtime_soubor_nepada(tmp_path, monkeypatch):
    _mock_ports(monkeypatch, {})
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "gui-runtime.json").write_text(
        "není json", encoding="utf-8")
    monkeypatch.setenv("GUI_PORT", "8080")
    info = service_layer._gui_health(tmp_path)
    assert info["reachable"] is False

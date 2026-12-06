"""V-2: watchdog vstupní fronty _To_Edit (opt-in v Nastavení, offline testy)."""

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from gui import core  # noqa: E402
from gui import tasks  # noqa: E402
from gui import watchdog  # noqa: E402
from src import jobs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Historie a logy úloh patří do dočasné složky, ne do projektu."""
    manager = jobs.JobManager(history_path=tmp_path / "history.json", log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


class FakeManager:
    def __init__(self, active=0):
        self.active = active
        self.submitted = []

    def active_count(self):
        return self.active

    def submit(self, name, fn, args=()):
        self.submitted.append((name, fn, args))


def test_tick_submits_process_queue_when_enabled(client, tmp_path, monkeypatch):
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "a.png").write_bytes(b"png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)
    monkeypatch.setattr(core, "read_config", lambda: {"auto_queue": True})
    manager = FakeManager()
    monkeypatch.setattr(watchdog, "jobs", SimpleNamespace(get_manager=lambda: manager))

    watchdog._tick()
    assert len(manager.submitted) == 1
    assert manager.submitted[0][1] is tasks.process_queue


def test_tick_skips_when_disabled_or_busy_or_empty(client, tmp_path, monkeypatch):
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "a.png").write_bytes(b"png")
    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)
    manager = FakeManager()
    monkeypatch.setattr(watchdog, "jobs", SimpleNamespace(get_manager=lambda: manager))

    monkeypatch.setattr(core, "read_config", lambda: {})
    watchdog._tick()
    assert manager.submitted == []

    monkeypatch.setattr(core, "read_config", lambda: {"auto_queue": True})
    monkeypatch.setattr(core, "TO_EDIT_DIR", tmp_path / "nic")
    watchdog._tick()
    assert manager.submitted == []

    monkeypatch.setattr(core, "TO_EDIT_DIR", queue)
    manager.active = 1
    watchdog._tick()
    assert manager.submitted == []

    manager.active = 0
    watchdog._tick()
    assert len(manager.submitted) == 1


def test_watchdog_start_stop_and_restart(client, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "TO_EDIT_DIR", tmp_path)
    monkeypatch.setattr(core, "read_config", lambda: {"auto_queue": True})
    monkeypatch.setattr(watchdog, "INTERVAL_SECONDS", 0.05)

    watchdog.start()
    assert watchdog.running()
    watchdog.stop()
    deadline = time.time() + 2
    while watchdog.running() and time.time() < deadline:
        time.sleep(0.05)
    assert not watchdog.running()

    watchdog.restart()
    assert watchdog.running()
    watchdog.stop()

    monkeypatch.setattr(core, "read_config", lambda: {})
    watchdog.start()
    assert watchdog.running()
    watchdog.restart()
    deadline = time.time() + 2
    while watchdog.running() and time.time() < deadline:
        time.sleep(0.05)
    assert not watchdog.running()
    assert tasks.queue_files() == []


def test_settings_toggle_saves_and_restarts(client, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(watchdog, "restart", lambda: calls.append(True))
    monkeypatch.setattr(core, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / "none.env")

    response = client.post("/settings", data={"auto_queue": "on", "headless": "on"}, follow_redirects=False)
    assert response.status_code == 303
    assert core.read_config()["auto_queue"] is True
    assert calls == [True]

    client.post("/settings", data={}, follow_redirects=False)
    assert core.read_config()["auto_queue"] is False
    assert calls == [True, True]

    page = client.get("/settings")
    assert "Automaticky zpracovávat nové obrázky" in page.text

    page = client.get("/generate")
    assert "Auto-mód fronty" not in page.text


def test_generate_page_shows_watchdog_indicator(client, tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "running", lambda: True)
    page = client.get("/generate")
    assert "Auto-mód fronty běží" in page.text

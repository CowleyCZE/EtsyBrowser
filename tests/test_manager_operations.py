"""Body 75–77: provozní monitoring, export zálohy pro cloud, start GUI.

Offline: tmp_path, žádné síťové volání, žádný účet majitele.
"""

import os
import time
import zipfile
from datetime import datetime, timedelta

import pytest

from manager import backup, cloud_backup, db, monitoring


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    conn.execute(
        "INSERT INTO products (sku, name) VALUES ('SP-1', 'Test')")
    conn.commit()
    conn.close()
    return path


def test_monitoring_healthy_with_backup_and_keys(db_path, tmp_path, monkeypatch):
    import shutil
    from collections import namedtuple
    usage = namedtuple("usage", "total used free")(100, 10, 90 * 1024 ** 3)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage)
    backup.backup_database(db_path, tmp_path / "backups")
    env = {name: "x" for name in monitoring.KEY_ENV_NAMES}
    result = monitoring.run_monitoring(
        db_path, backup_dir=tmp_path / "backups", env=env,
        token_file=db_path)  # existující soubor jako zástupný token
    assert result["healthy"] is True
    assert result["summary"]["critical"] == 0
    # hodnoty klíčů se ve výstupu nikdy neobjeví
    assert all("x" != c["detail"] for c in result["checks"])


def test_monitoring_flags_missing_db_backup_and_failed_job(db_path, tmp_path):
    conn = db.connect(db_path)
    conn.execute(
        "INSERT INTO jobs (job_type, status) VALUES ('vyroba', 'failed')")
    conn.commit()
    conn.close()
    result = monitoring.run_monitoring(
        db_path, backup_dir=tmp_path / "prazdne", env={})
    assert result["healthy"] is False
    severities = {c["name"]: c["severity"] for c in result["checks"]}
    assert severities["Úlohy řídicí vrstvy"] == "critical"
    assert severities["Záloha databáze"] == "critical"
    assert severities["Klíč GROQ_API_KEY"] == "warn"

    missing = monitoring.run_monitoring(tmp_path / "neni.db", env={})
    assert any(c["severity"] == "warn" and "Databáze" in c["name"]
               for c in missing["checks"])


def test_monitoring_old_backup_warns(db_path, tmp_path):
    path = backup.backup_database(db_path, tmp_path / "backups")
    old = time.time() - 10 * 86400
    os.utime(path, (old, old))
    result = monitoring.run_monitoring(
        db_path, backup_dir=tmp_path / "backups", env={})
    check = next(c for c in result["checks"] if c["name"] == "Záloha databáze")
    assert check["severity"] == "warn"


def test_cloud_bundle_roundtrip_and_secrets_excluded(db_path, tmp_path):
    sklad = tmp_path / "sklad"
    (sklad / "SP-1").mkdir(parents=True)
    (sklad / "SP-1" / "listing_data.json").write_text("{}", encoding="utf-8")
    (sklad / ".env").write_text("TAJEMSTVI=1", encoding="utf-8")
    (sklad / "config.json").write_text("{}", encoding="utf-8")
    bundle = cloud_backup.create_export_bundle(
        db_path, tmp_path / "export", extra_paths=[sklad])
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
    assert "manager.db" in names and "manifest.json" in names
    assert "sklad/SP-1/listing_data.json" in names
    assert not any(".env" in n or n.endswith("config.json") for n in names)
    verified = cloud_backup.verify_export_bundle(bundle)
    assert verified["ok"] is True
    assert verified["database"]["counts"]["products"] == 1


def test_cloud_bundle_detects_tampering(db_path, tmp_path):
    bundle = cloud_backup.create_export_bundle(db_path, tmp_path / "export")
    tampered = tmp_path / "export" / "upraveny.zip"
    with zipfile.ZipFile(bundle) as src, \
            zipfile.ZipFile(tampered, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manager.db":
                data = data + b"x"
            dst.writestr(name, data)
    assert cloud_backup.verify_export_bundle(tampered)["ok"] is False


def test_prune_and_backup_due(tmp_path):
    export = tmp_path / "export"
    export.mkdir()
    for i in range(5):
        path = export / f"etsybrowser-zaloha-2026120{i}-000000.zip"
        path.write_bytes(b"zip")
        os.utime(path, (1000 + i, 1000 + i))
    removed = cloud_backup.prune_export_bundles(export, keep=2)
    assert len(removed) == 3
    assert len(list(export.glob("*.zip"))) == 2
    now = datetime(2026, 12, 12)
    assert cloud_backup.backup_due(None, now=now) is True
    assert cloud_backup.backup_due(now - timedelta(days=8), now=now) is True
    assert cloud_backup.backup_due(now - timedelta(days=1), now=now) is False


def test_gui_starts_and_monitoring_page_renders(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from gui import app as gui_app
    from src import jobs
    manager = jobs.JobManager(history_path=tmp_path / "h.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")
    for path in ("/", "/manager", "/manager/monitoring"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text[:300])
    assert "Provozní monitoring" in client.get("/manager/monitoring").text


@pytest.mark.parametrize("secret_name", [
    "etsy_tokens.json", "my_token.txt", "credentials.json",
    "credentials_backup.txt", "cert.p12", "key.pem", "id_rsa",
    "id_rsa.pub", ".env", ".env.local", "config.json", "private.key",
])
def test_cloud_bundle_never_includes_secrets(db_path, tmp_path, secret_name):
    sklad = tmp_path / "sklad"
    (sklad / "pod").mkdir(parents=True)
    (sklad / "pod" / secret_name).write_text("TAJEMSTVI", encoding="utf-8")
    (sklad / "pod" / "listing_data.json").write_text("{}", encoding="utf-8")
    bundle = cloud_backup.create_export_bundle(
        db_path, tmp_path / "export", extra_paths=[sklad])
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
        contents = b"".join(zf.read(n) for n in names)
    assert not any(secret_name in n for n in names)
    assert b"TAJEMSTVI" not in contents
    assert "sklad/pod/listing_data.json" in names


def test_manager_db_path_env_respected_everywhere(db_path, tmp_path, monkeypatch):
    # MANAGER_DB_PATH platí pro monitoring, zálohu, obnovu i cloud export
    # stejně jako pro GUI dotazy (manager.queries).
    from manager import queries
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    assert queries.manager_db_path() == db_path
    assert backup.manager_db_path() == db_path

    result = monitoring.run_monitoring(env={})
    db_check = next(c for c in result["checks"]
                    if c["name"] == "Databáze řídicí vrstvy")
    assert db_check["severity"] == "ok"

    backup_path = backup.backup_database()
    assert backup_path.parent == tmp_path / "backups"
    assert backup_path.is_file()

    bundle = cloud_backup.create_export_bundle(export_dir=tmp_path / "export")
    assert cloud_backup.verify_export_bundle(bundle)["ok"] is True

    restored = backup.restore_database(backup_path)
    assert restored["restored"]["integrity"] == "ok"


def test_monitoring_never_raises_on_corrupt_db_and_disk_error(
        tmp_path, monkeypatch):
    import shutil
    corrupt = tmp_path / "manager.db"
    corrupt.write_bytes(b"tohle neni sqlite databaze" * 10)

    def _disk_error(_path):
        raise OSError("disk nedostupný")
    monkeypatch.setattr(shutil, "disk_usage", _disk_error)

    result = monitoring.run_monitoring(
        corrupt, backup_dir=tmp_path / "neni-slozka", env={},
        token_file=tmp_path / "neni-token.json")
    severities = {c["name"]: c["severity"] for c in result["checks"]}
    assert severities["Databáze řídicí vrstvy"] == "critical"
    assert severities["Volné místo na disku"] == "warn"
    assert severities["Záloha databáze"] == "critical"
    assert result["healthy"] is False
    # text výjimky se do výstupu nedostane
    assert all("disk nedostupný" not in c["detail"]
               for c in result["checks"])


def test_monitoring_reads_keys_from_env_files(db_path, tmp_path):
    oauth_env = tmp_path / "oauth" / ".env"
    oauth_env.parent.mkdir()
    oauth_env.write_text("ETSY_API_KEY=tajny-klic\n", encoding="utf-8")
    root_env = tmp_path / ".env"
    root_env.write_text(
        "# komentar\nexport GROQ_API_KEY='tajny-groq'\n"
        "POLLINATIONS_API_KEY=\n", encoding="utf-8")
    result = monitoring.run_monitoring(
        db_path, backup_dir=tmp_path / "backups", env={},
        env_files=[oauth_env, root_env])
    severities = {c["name"]: c["severity"] for c in result["checks"]}
    assert severities["Klíč ETSY_API_KEY"] == "ok"
    assert severities["Klíč GROQ_API_KEY"] == "ok"
    # prázdná hodnota v .env klíč nenastavuje
    assert severities["Klíč POLLINATIONS_API_KEY"] == "warn"
    # hodnoty klíčů se ve výstupu nikdy neobjeví
    assert all("tajny" not in c["detail"] for c in result["checks"])


def test_network_blocked_including_dns_and_connect_ex():
    import socket
    with pytest.raises(OSError):
        socket.getaddrinfo("example.com", 443)
    sock = socket.socket()
    try:
        with pytest.raises(OSError):
            sock.connect_ex(("127.0.0.1", 9))
    finally:
        sock.close()

"""Body 19/76: šifrovaná záloha přes rclone, retence a obnova.

Offline testy s falešným rclone runnerem; žádný Google účet ani síť.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from manager import cloud_backup, cloud_backup_sync, db, monitoring

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)


class FakeRclone:
    """Minimální rclone: listremotes/copyto/lsjson/deletefile."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.commands: list[list[str]] = []
        self.corrupt_hash = False
        self.fail_delete = False

    def __call__(self, command, **_kwargs):
        command = [str(part) for part in command]
        self.commands.append(command)
        args = command[1:]
        if args == ["listremotes"]:
            return subprocess.CompletedProcess(
                command, 0, stdout="etsybrowser-drive:\n", stderr="")
        if args[0] == "copyto":
            positional = [arg for arg in args[1:]
                          if not arg.startswith("--")]
            source, target = positional
            if ":" in target and Path(source).is_file():
                self.files[Path(target).name] = Path(source).read_bytes()
                return subprocess.CompletedProcess(
                    command, 0, stdout="", stderr="")
            name = Path(source).name
            if name not in self.files:
                return subprocess.CompletedProcess(
                    command, 1, stdout="", stderr="not found")
            Path(target).write_bytes(self.files[name])
            return subprocess.CompletedProcess(
                command, 0, stdout="", stderr="")
        if args[0] == "lsjson" and "--stat" in args:
            name = Path(args[-1]).name
            data = self.files.get(name)
            if data is None:
                return subprocess.CompletedProcess(
                    command, 1, stdout="", stderr="not found")
            digest = hashlib.sha256(data).hexdigest()
            if self.corrupt_hash:
                digest = "0" * 64
            payload = {
                "Name": name,
                "Size": len(data),
                "Hashes": {"sha256": digest},
            }
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload), stderr="")
        if args[0] == "lsjson":
            payload = [
                {"Name": name, "Size": len(data),
                 "ModTime": "2026-12-22T20:00:00Z"}
                for name, data in sorted(self.files.items())
            ]
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload), stderr="")
        if args[0] == "deletefile":
            if self.fail_delete:
                return subprocess.CompletedProcess(
                    command, 1, stdout="", stderr="delete failed")
            self.files.pop(Path(args[-1]).name, None)
            return subprocess.CompletedProcess(
                command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            command, 2, stdout="", stderr=f"neznámý příkaz {args}")


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "projekt"
    warehouse = root / "automation" / "02_Warehouse"
    product = warehouse / "Singles" / "SP-1_Test" / "03_Metadata"
    product.mkdir(parents=True)
    (product / "listing_data.json").write_text(
        '{"title": "Test"}', encoding="utf-8")
    (warehouse / ".env").write_text("TAJEMSTVI=1", encoding="utf-8")
    (root / "data" / "research").mkdir(parents=True)
    (root / "data" / "research" / "r1.json").write_text(
        "{}", encoding="utf-8")
    (root / "data" / "prompts.json").write_text("[]", encoding="utf-8")
    (root / "config.json").write_text(json.dumps({
        "prices": {"single": 5.9},
        "email": "tajny@example.com",
        "password": "TAJEMSTVI",
        "groq": {"model": "x", "api_key": "TAJEMSTVI"},
    }), encoding="utf-8")
    db_path = root / "data" / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    conn.execute("INSERT INTO products (sku, name) VALUES ('SP-1', 'Test')")
    conn.commit()
    conn.close()

    fake_rclone = tmp_path / "rclone"
    fake_rclone.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_rclone.chmod(0o755)
    public_key = root / "data" / "cloud-backup-public-key.pem"
    private_key = tmp_path / "mimo-notebook" / "private.pem"
    cloud_backup.generate_backup_keypair(public_key, private_key)
    env = {
        "MANAGER_DB_PATH": str(db_path),
        "MANAGER_WAREHOUSE_DIR": str(warehouse),
        "ETSYBROWSER_BACKUP_PROJECT_ROOT": str(root),
        "ETSYBROWSER_BACKUP_EXPORT_DIR": str(root / "data" / "cloud-export"),
        "ETSYBROWSER_BACKUP_STATE_PATH":
            str(root / "data" / "cloud-backup-state.json"),
        "ETSYBROWSER_BACKUP_PUBLIC_KEY": str(public_key),
        "ETSYBROWSER_BACKUP_RCLONE": str(fake_rclone),
        "ETSYBROWSER_BACKUP_KEEP_WEEKLY": "2",
        "ETSYBROWSER_BACKUP_KEEP_MONTHLY": "2",
    }
    settings = cloud_backup_sync.backup_settings(env=env)
    return {
        "root": root,
        "warehouse": warehouse,
        "db_path": db_path,
        "public_key": public_key,
        "private_key": private_key,
        "env": env,
        "settings": settings,
    }


def test_keypair_permissions_and_no_overwrite(project):
    private_mode = stat.S_IMODE(project["private_key"].stat().st_mode)
    assert private_mode == 0o600
    with pytest.raises(FileExistsError):
        cloud_backup.generate_backup_keypair(
            project["public_key"], project["private_key"])


def test_public_key_bundle_roundtrip_and_wrong_key(project, tmp_path):
    bundle = cloud_backup.create_export_bundle(
        project["db_path"], tmp_path / "export",
        extra_items=[(project["warehouse"], "automation/02_Warehouse")],
        public_key_path=project["public_key"], now=NOW)
    assert bundle.name.endswith(".zip.enc")
    assert b"listing_data.json" not in bundle.read_bytes()
    verified = cloud_backup.verify_export_bundle(
        bundle, private_key_path=project["private_key"])
    assert verified["ok"] is True
    assert verified["encryption"]["algorithm"] == \
        "x25519-hkdf-sha256-aes-256-gcm"

    other_public = tmp_path / "other-public.pem"
    other_private = tmp_path / "other-private.pem"
    cloud_backup.generate_backup_keypair(other_public, other_private)
    with pytest.raises(ValueError, match="nepatří"):
        cloud_backup.verify_export_bundle(
            bundle, private_key_path=other_private)

    tampered = tmp_path / "tampered.zip.enc"
    data = bytearray(bundle.read_bytes())
    data[-1] ^= 1
    tampered.write_bytes(data)
    with pytest.raises(ValueError, match="Dešifrování selhalo"):
        cloud_backup.verify_export_bundle(
            tampered, private_key_path=project["private_key"])


def test_run_backup_uploads_warehouse_sanitized_config_and_state(project):
    runner = FakeRclone()
    preview = cloud_backup_sync.preview_backup(
        project["settings"], runner=runner)
    assert preview["ready"] is True
    assert "warehouse" in preview["sources"]
    assert preview["skipped_count"] >= 1  # .env ve skladu

    result = cloud_backup_sync.run_backup(
        project["settings"], runner=runner, now=NOW)
    assert result["ok"] is True
    assert result["bundle"] in runner.files
    assert result["sha256"] == hashlib.sha256(
        runner.files[result["bundle"]]).hexdigest()
    state = cloud_backup_sync.read_state(project["settings"])
    assert state["last_success_at"]
    assert state["last_bundle"] == result["bundle"]
    assert state["last_error"] == ""

    downloaded = project["root"] / "stazena.zip.enc"
    downloaded.write_bytes(runner.files[result["bundle"]])
    verified = cloud_backup.verify_export_bundle(
        downloaded, private_key_path=project["private_key"])
    assert verified["ok"] is True

    # Obsah ověříme po dešifrování do dočasného ZIPu přes verify API
    # nepřímo: znovu vytvoříme lokální bundle stejných zdrojů a
    # zkontrolujeme manifest/cesty i sanitizaci konfigurace.
    sources = cloud_backup_sync.backup_sources(project["settings"])
    local = cloud_backup.create_export_bundle(
        project["db_path"], project["root"] / "lokalni",
        extra_items=[(item["source"], item["arc_prefix"])
                     for item in sources["items"]],
        generated_files=sources["generated_files"], now=NOW)
    with zipfile.ZipFile(local) as zf:
        names = zf.namelist()
        contents = b"".join(zf.read(name) for name in names)
        sanitized = json.loads(zf.read("config.sanitized.json"))
    assert "automation/02_Warehouse/Singles/SP-1_Test/03_Metadata/listing_data.json" in names
    assert not any(name.endswith(".env") for name in names)
    assert b"TAJEMSTVI" not in contents
    assert b"tajny@example.com" not in contents
    assert sanitized == {"groq": {"model": "x"},
                         "prices": {"single": 5.9}}


def test_retention_keeps_weekly_and_monthly_anchors(project):
    names = [
        "etsybrowser-zaloha-20261222-200000.zip.enc",
        "etsybrowser-zaloha-20261220-200000.zip.enc",
        "etsybrowser-zaloha-20261213-200000.zip.enc",
        "etsybrowser-zaloha-20261129-200000.zip.enc",
        "etsybrowser-zaloha-20261025-200000.zip.enc",
        "etsybrowser-zaloha-20260927-200000.zip.enc",
    ]
    keep = cloud_backup_sync.retention_keep_names(names, 2, 2)
    assert keep == {names[0], names[1], names[3]}

    runner = FakeRclone()
    for name in names[1:]:
        runner.files[name] = b"stara-zaloha"
    result = cloud_backup_sync.run_backup(
        project["settings"], runner=runner, now=NOW)
    assert set(result["deleted_remote"]) == {names[2], names[4], names[5]}
    assert set(runner.files) == {result["bundle"], names[1], names[3]}


def test_hash_mismatch_fails_before_retention(project):
    runner = FakeRclone()
    runner.corrupt_hash = True
    old = "etsybrowser-zaloha-20260101-000000.zip.enc"
    runner.files[old] = b"stara"
    with pytest.raises(RuntimeError, match="SHA-256"):
        cloud_backup_sync.run_backup(
            project["settings"], runner=runner, now=NOW)
    assert old in runner.files
    state = cloud_backup_sync.read_state(project["settings"])
    assert state["last_failure_at"]
    assert "SHA-256" in state["last_error"]
    assert not state.get("last_success_at")


def test_retention_failure_does_not_hide_verified_backup(project):
    runner = FakeRclone()
    runner.fail_delete = True
    for day in ("20261220", "20261213", "20261129", "20261025"):
        runner.files[f"etsybrowser-zaloha-{day}-200000.zip.enc"] = b"x"
    result = cloud_backup_sync.run_backup(
        project["settings"], runner=runner, now=NOW)
    assert result["ok"] is True
    assert result["retention_error"]
    state = cloud_backup_sync.read_state(project["settings"])
    assert state["last_success_at"]
    assert state["last_retention_error"]


def test_restore_test_downloads_and_records_state(project):
    runner = FakeRclone()
    result = cloud_backup_sync.run_backup(
        project["settings"], runner=runner, now=NOW)
    restored = cloud_backup_sync.restore_test(
        project["settings"],
        private_key_path=project["private_key"],
        runner=runner)
    assert restored["ok"] is True
    assert restored["bundle"] == result["bundle"]
    assert restored["database"]["counts"]["products"] == 1
    state = cloud_backup_sync.read_state(project["settings"])
    assert state["last_restore_test_at"]
    assert state["last_restore_test_bundle"] == result["bundle"]


def test_monitoring_cloud_state(project):
    settings = project["settings"]
    cloud_backup_sync._write_state(settings, {
        "last_success_at": (NOW - timedelta(days=1)).isoformat(),
        "last_bundle": "etsybrowser-zaloha-20261221-200000.zip.enc",
        "last_remote_path": "Projekty/EtsyBrowser/Zálohy",
        "last_restore_test_at": (NOW - timedelta(days=10)).isoformat(),
    })
    result = monitoring.run_monitoring(
        project["db_path"], env={}, now=NOW.replace(tzinfo=None),
        cloud_export_dir=settings.export_dir,
        cloud_backup_state_path=settings.state_path)
    check = next(c for c in result["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert check["severity"] == "ok"
    assert "ověřená záloha" in check["detail"]
    assert "Test obnovy" in check["detail"]

    cloud_backup_sync._write_state(settings, {
        "last_success_at": (NOW - timedelta(days=10)).isoformat(),
        "last_restore_test_at": None,
    })
    result = monitoring.run_monitoring(
        project["db_path"], env={}, now=NOW.replace(tzinfo=None),
        cloud_export_dir=settings.export_dir,
        cloud_backup_state_path=settings.state_path)
    check = next(c for c in result["checks"]
                 if c["name"] == "Cloud export zálohy")
    assert check["severity"] == "warn"
    assert "Test obnovy zatím" in check["detail"]


def test_mcp_status_run_dry_and_confirm_gate(project, monkeypatch):
    for key, value in project["env"].items():
        monkeypatch.setenv(key, value)
    from mcp_server import service_layer

    status = service_layer.call_tool("manager_cloud_backup_status")
    assert status.ok, status.error
    assert status.data["public_key_configured"] is True

    dry = service_layer.call_tool(
        "manager_cloud_backup_run", {"dry_run": True})
    assert dry.ok, dry.error
    assert dry.data["confirm_token"]

    live_without_token = service_layer.call_tool(
        "manager_cloud_backup_run", {"dry_run": False})
    assert live_without_token.ok is False
    assert "confirm" in live_without_token.error.lower() or \
        "potvr" in live_without_token.error.lower()


def test_mcp_local_backup_includes_warehouse_and_encrypts(
        project, monkeypatch, tmp_path):
    for key, value in project["env"].items():
        monkeypatch.setenv(key, value)
    from mcp_server import service_layer

    result = service_layer.call_tool(
        "manager_cloud_backup", {"export_dir": str(project["root"] / "data" / "export")})
    assert result.ok, result.error
    assert result.data["bundle_path"].endswith(".zip.enc")
    assert result.data["complete"] is True
    assert result.data["encrypted"] is True
    verified = cloud_backup.verify_export_bundle(
        result.data["bundle_path"],
        private_key_path=project["private_key"])
    assert verified["ok"] is True


def test_setup_script_dry_run_creates_nothing(tmp_path):
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env["XDG_CONFIG_HOME"] = str(tmp_path / ".config")
    result = subprocess.run(
        ["bash", str(root / "deploy" / "cloud-backup-setup.sh"),
         "--dry-run"],
        cwd=root, env=env, capture_output=True, text=True, timeout=30,
        check=False)
    assert result.returncode == 0, result.stderr
    assert "DRY-RUN" in result.stdout
    assert "etsybrowser-cloud-backup.timer" in result.stdout
    assert not (tmp_path / ".config" / "systemd" / "user"
                / "etsybrowser-cloud-backup.timer").exists()

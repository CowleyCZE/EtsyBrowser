"""Bod 137: delivery ZIPy na Google Drive přes rclone.

Offline testy s falešným rclone runnerem; žádný Google účet, síť
ani živý rclone. Živé ověření příkazů link/--unlink na notebooku
zatím neproběhlo.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import zipfile
from pathlib import Path

import pytest

from manager import drive_delivery
from manager.drive_delivery import (
    DeliveryBlockedError,
    DeliveryConflictError,
    DeliveryError,
    DeliverySettings,
    SCHEMA_V15_DELIVERY_SQL,
    delivery_settings,
    preview_delivery,
    redact_rclone_output,
    revoke_delivery,
    rotate_delivery,
    upload_delivery,
    validate_delivery_base_path,
)

TOKEN = "ya29.tajny-token-ktery-nesmi-uniknout"


class FakeRclone:
    """Minimální rclone: listremotes/copyto/lsjson/link/--unlink."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.commands: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.remotes = ["etsybrowser-drive"]
        self.hash_mode = "sha256"  # sha256 | none | corrupt
        self.size_delta = 0
        self.fail_copyto = False
        self.fail_link = False
        self.fail_unlink = False
        self.link_url = (
            "https://drive.google.com/file/d/FILEID123/view?usp=sharing")

    def __call__(self, command, **kwargs):
        command = [str(part) for part in command]
        self.commands.append(command)
        self.kwargs.append(kwargs)
        args = command[1:]
        if args[:1] == ["--config"]:
            args = args[2:]
        if args == ["listremotes"]:
            stdout = "".join(f"{name}:\n" for name in self.remotes)
            return subprocess.CompletedProcess(
                command, 0, stdout=stdout, stderr="")
        if args[0] == "copyto":
            if self.fail_copyto:
                return subprocess.CompletedProcess(
                    command, 1, stdout="",
                    stderr=f"copy failed access_token={TOKEN}")
            positional = [arg for arg in args[1:]
                          if not arg.startswith("--")]
            source, target = positional
            self.files[target] = Path(source).read_bytes()
            return subprocess.CompletedProcess(
                command, 0, stdout="", stderr="")
        if args[0] == "lsjson":
            target = args[-1]
            data = self.files.get(target)
            if data is None:
                return subprocess.CompletedProcess(
                    command, 1, stdout="", stderr="not found")
            payload = {
                "Name": Path(target).name,
                "Size": len(data) + self.size_delta,
                "ID": "FILEID123",
            }
            if self.hash_mode == "sha256":
                payload["Hashes"] = {
                    "sha256": hashlib.sha256(data).hexdigest()}
            elif self.hash_mode == "corrupt":
                payload["Hashes"] = {"sha256": "0" * 64}
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload), stderr="")
        if args[0] == "link" and "--unlink" in args:
            if self.fail_unlink:
                return subprocess.CompletedProcess(
                    command, 1, stdout="",
                    stderr=f"unlink failed Bearer {TOKEN}")
            return subprocess.CompletedProcess(
                command, 0, stdout="", stderr="")
        if args[0] == "link":
            if self.fail_link:
                return subprocess.CompletedProcess(
                    command, 1, stdout="",
                    stderr=f"link failed refresh_token={TOKEN}")
            return subprocess.CompletedProcess(
                command, 0, stdout=self.link_url + "\n", stderr="")
        return subprocess.CompletedProcess(
            command, 2, stdout="", stderr=f"neznámý příkaz {args}")

    def verbs(self) -> list[str]:
        verbs = []
        for command in self.commands:
            args = command[1:]
            if args[:1] == ["--config"]:
                args = args[2:]
            verbs.append("link --unlink" if "--unlink" in args else args[0])
        return verbs


def make_zip(path: Path, payload: bytes = b"print-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("poster.txt", payload)
    return path


@pytest.fixture()
def env(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    product_dir = warehouse / "Singles" / "SP-1_Test"
    zip_path = make_zip(product_dir / "04_Delivery" / "SP-1_print.zip")
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        "CREATE TABLE products (id INTEGER PRIMARY KEY, "
        "sku TEXT NOT NULL UNIQUE, product_folder_path TEXT);"
        "CREATE TABLE listings (id INTEGER PRIMARY KEY, "
        "product_id INTEGER NOT NULL REFERENCES products(id), "
        "etsy_listing_id INTEGER);")
    conn.executescript(SCHEMA_V15_DELIVERY_SQL)
    conn.execute(
        "INSERT INTO products (id, sku, product_folder_path) "
        "VALUES (1, 'SP-1', ?)", (str(product_dir),))
    conn.execute(
        "INSERT INTO products (id, sku, product_folder_path) "
        "VALUES (2, 'SP-2', ?)", (str(warehouse / "Singles" / "SP-2"),))
    conn.execute(
        "INSERT INTO listings (id, product_id, etsy_listing_id) "
        "VALUES (10, 1, 4640000001)")
    conn.commit()
    return {
        "conn": conn,
        "warehouse": warehouse,
        "product_dir": product_dir,
        "zip_path": zip_path,
        "settings": DeliverySettings(),
        "runner": FakeRclone(),
    }


def rows(conn) -> list[dict]:
    cursor = conn.execute("SELECT * FROM delivery_uploads ORDER BY id")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


# --- schéma a nastavení ---

def test_schema_columns_and_unique_nullable_idempotency_key(env):
    conn = env["conn"]
    columns = {row[1] for row in
               conn.execute("PRAGMA table_info(delivery_uploads)")}
    assert columns == {
        "id", "product_id", "listing_id", "zip_path", "zip_name",
        "size_bytes", "sha256", "remote_path", "drive_file_id",
        "delivery_url", "sharing_status", "verification_status",
        "status", "idempotency_key", "error_message", "created_at",
        "updated_at", "revoked_at"}
    insert = (
        "INSERT INTO delivery_uploads (product_id, zip_path, zip_name, "
        "size_bytes, sha256, remote_path, idempotency_key) "
        "VALUES (1, '/x/a.zip', 'a.zip', 10, ?, 'r:Delivery/a.zip', ?)")
    conn.execute(insert, ("a" * 64, None))
    conn.execute(insert, ("b" * 64, None))  # více NULL je OK
    conn.execute(insert, ("c" * 64, "klic-1"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("d" * 64, "klic-1"))


def test_settings_defaults_and_env():
    settings = delivery_settings({})
    assert settings.remote == "etsybrowser-drive"
    assert settings.base_path == "Projekty/EtsyBrowser/Delivery"
    assert settings.rclone_path == "rclone"
    assert settings.rclone_config_path is None
    custom = delivery_settings({
        "ETSYBROWSER_DELIVERY_REMOTE": "muj-drive",
        "ETSYBROWSER_DELIVERY_BASE_PATH": "/Projekty/Delivery/",
        "ETSYBROWSER_DELIVERY_RCLONE": "/usr/bin/rclone",
        "RCLONE_CONFIG": "/tmp/rclone.conf",
    })
    assert custom.remote == "muj-drive"
    assert custom.base_path == "Projekty/Delivery"
    assert custom.rclone_config_path == Path("/tmp/rclone.conf")
    with pytest.raises(ValueError):
        delivery_settings({"ETSYBROWSER_DELIVERY_REMOTE": "zly remote!"})


@pytest.mark.parametrize("base_path", [
    "Projekty/EtsyBrowser/Zálohy",
    "Projekty/EtsyBrowser/Zalohy/Delivery",
    "Projekty/Backups",
    "Projekty/my-backup-delivery",
    "Projekty/backup",
])
def test_backup_base_path_is_forbidden(base_path):
    with pytest.raises(ValueError, match="zálohy se nikdy nesdílejí"):
        validate_delivery_base_path(base_path)
    with pytest.raises(ValueError):
        DeliverySettings(base_path=base_path)


@pytest.mark.parametrize("base_path", ["", "../Delivery", "a//b",
                                       "a:b", "a\\b", "a/./b"])
def test_invalid_base_path(base_path):
    with pytest.raises(ValueError):
        validate_delivery_base_path(base_path)


# --- preview ---

def test_preview_happy_is_deterministic_and_offline(env):
    preview = preview_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert preview["ready"] is True
    assert preview["blockers"] == []
    data = env["zip_path"].read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    assert preview["sha256"] == sha256
    assert preview["size_bytes"] == len(data)
    assert preview["remote_path"] == (
        "etsybrowser-drive:Projekty/EtsyBrowser/Delivery/SP-1/"
        f"{sha256[:16]}-SP-1_print.zip")
    assert preview["rclone_remote_configured"] is True
    # Jen lokální listremotes, žádný upload ani sdílení.
    assert env["runner"].verbs() == ["listremotes"]
    assert rows(env["conn"]) == []


def test_preview_blockers(env, tmp_path):
    conn, settings, runner = env["conn"], env["settings"], env["runner"]

    missing_product = preview_delivery(
        conn, 999, env["zip_path"], settings=settings, runner=runner,
        warehouse_root=env["warehouse"])
    assert not missing_product["ready"]
    assert any("neexistuje" in b for b in missing_product["blockers"])

    missing_zip = preview_delivery(
        conn, 1, env["product_dir"] / "chybi.zip", settings=settings,
        runner=runner, warehouse_root=env["warehouse"])
    assert any("ZIP neexistuje" in b for b in missing_zip["blockers"])

    not_zip = env["product_dir"] / "poster.txt"
    not_zip.write_text("x", encoding="utf-8")
    wrong_ext = preview_delivery(
        conn, 1, not_zip, settings=settings, runner=runner,
        warehouse_root=env["warehouse"])
    assert any("příponu .zip" in b for b in wrong_ext["blockers"])

    corrupt = env["product_dir"] / "corrupt.zip"
    corrupt.write_bytes(b"tohle neni zip")
    corrupt_preview = preview_delivery(
        conn, 1, corrupt, settings=settings, runner=runner,
        warehouse_root=env["warehouse"])
    assert any("není platný ZIP" in b for b in corrupt_preview["blockers"])

    outside = make_zip(tmp_path / "mimo" / "SP-1_print.zip")
    outside_preview = preview_delivery(
        conn, 1, outside, settings=settings, runner=runner,
        warehouse_root=env["warehouse"])
    assert any("mimo povolený sklad" in b
               for b in outside_preview["blockers"])

    backup_named = make_zip(env["product_dir"] / "etsybrowser-zaloha.zip")
    backup_preview = preview_delivery(
        conn, 1, backup_named, settings=settings, runner=runner,
        warehouse_root=env["warehouse"])
    assert any("záložní token" in b for b in backup_preview["blockers"])


def test_preview_missing_remote_and_missing_rclone(env):
    env["runner"].remotes = ["jiny-remote"]
    preview = preview_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert not preview["ready"]
    assert any("není nastavený" in b for b in preview["blockers"])

    # Reálný runner + neexistující binárka: nic se nespustí.
    settings = DeliverySettings(rclone_path="/neexistuje/rclone")
    preview = preview_delivery(
        env["conn"], 1, env["zip_path"], settings=settings,
        warehouse_root=env["warehouse"])
    assert preview["rclone_installed"] is False
    assert any("rclone není nainstalovaný" in b
               for b in preview["blockers"])


def test_preview_config_must_be_0600(env, tmp_path):
    config = tmp_path / "rclone.conf"
    config.write_text("[etsybrowser-drive]\n", encoding="utf-8")
    config.chmod(0o644)
    settings = DeliverySettings(rclone_config_path=config)
    preview = preview_delivery(
        env["conn"], 1, env["zip_path"], settings=settings,
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert any("0o600" in b for b in preview["blockers"])


def test_preview_conflict_with_active_different_hash(env):
    upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    other_zip = make_zip(
        env["product_dir"] / "04_Delivery" / "SP-1_v2.zip", b"jina-data")
    preview = preview_delivery(
        env["conn"], 1, other_zip, settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert not preview["ready"]
    assert any("jiným SHA-256" in b for b in preview["blockers"])
    assert len(preview["conflicting_uploads"]) == 1


# --- upload ---

def test_upload_happy_path_with_hash_and_callback(env):
    callbacks = []
    result = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"], listing_id=10,
        set_delivery_url_callback=callbacks.append)
    assert result["status"] == "active"
    assert result["sharing_status"] == "anyone_reader"
    assert result["verification_status"] == "size_hash_and_link"
    assert result["delivery_url"] == env["runner"].link_url
    assert result["drive_file_id"] == "FILEID123"
    assert result["listing_id"] == 10
    assert result["idempotent"] is False
    assert result["delivery_url_set"] is True
    assert callbacks == [{
        "upload_id": result["id"], "product_id": 1, "listing_id": 10,
        "sku": "SP-1", "delivery_url": env["runner"].link_url,
        "remote_path": result["remote_path"],
        "sha256": result["sha256"]}]
    assert env["runner"].verbs() == [
        "listremotes", "copyto", "lsjson", "link"]
    # Žádný shell, vždy timeout a capture.
    for kwargs in env["runner"].kwargs:
        assert kwargs["timeout"] > 0
        assert kwargs["capture_output"] is True
        assert "shell" not in kwargs
    stored = rows(env["conn"])
    assert len(stored) == 1
    assert stored[0]["status"] == "active"
    assert stored[0]["error_message"] is None


def test_upload_without_remote_hash_claims_only_size_and_link(env):
    env["runner"].hash_mode = "none"
    result = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert result["status"] == "active"
    assert result["verification_status"] == "size_and_link"


def test_upload_size_mismatch_never_shares(env):
    env["runner"].size_delta = 5
    with pytest.raises(DeliveryError, match="Velikost"):
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], warehouse_root=env["warehouse"])
    assert "link" not in env["runner"].verbs()
    stored = rows(env["conn"])
    assert stored[0]["status"] == "failed"
    assert stored[0]["sharing_status"] == "private"
    assert stored[0]["delivery_url"] is None


def test_upload_hash_mismatch_never_shares(env):
    env["runner"].hash_mode = "corrupt"
    with pytest.raises(DeliveryError, match="SHA-256"):
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], warehouse_root=env["warehouse"])
    assert "link" not in env["runner"].verbs()
    assert rows(env["conn"])[0]["status"] == "failed"


def test_upload_link_failure_is_sanitized_and_sharing_unknown(env):
    env["runner"].fail_link = True
    with pytest.raises(DeliveryError) as excinfo:
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], warehouse_root=env["warehouse"])
    assert TOKEN not in str(excinfo.value)
    stored = rows(env["conn"])[0]
    assert stored["status"] == "failed"
    # Link mohl sdílení nastavit před selháním: netvrdíme private.
    assert stored["sharing_status"] == "unknown"
    assert TOKEN not in (stored["error_message"] or "")


def test_upload_copyto_failure_is_sanitized(env):
    env["runner"].fail_copyto = True
    with pytest.raises(DeliveryError) as excinfo:
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], warehouse_root=env["warehouse"])
    assert TOKEN not in str(excinfo.value)
    assert rows(env["conn"])[0]["status"] == "failed"
    assert "link" not in env["runner"].verbs()


def test_upload_blocked_preview_writes_no_row(env):
    env["runner"].remotes = []
    with pytest.raises(DeliveryBlockedError):
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], idempotency_key="upload-1",
            warehouse_root=env["warehouse"])
    assert rows(env["conn"]) == []
    assert "copyto" not in env["runner"].verbs()


def test_upload_wrong_listing_is_blocked(env):
    env["conn"].execute(
        "INSERT INTO listings (id, product_id) VALUES (20, 2)")
    env["conn"].commit()
    with pytest.raises(DeliveryBlockedError, match="nepatří produktu"):
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], warehouse_root=env["warehouse"],
            listing_id=20)


def test_upload_passes_config_flag(env, tmp_path):
    config = tmp_path / "rclone.conf"
    config.write_text("[etsybrowser-drive]\n", encoding="utf-8")
    config.chmod(0o600)
    settings = DeliverySettings(rclone_config_path=config)
    upload_delivery(
        env["conn"], 1, env["zip_path"], settings=settings,
        runner=env["runner"], warehouse_root=env["warehouse"])
    for command in env["runner"].commands:
        assert command[1:3] == ["--config", str(config)]


# --- idempotence ---

def test_idempotent_same_key_same_hash_skips_upload(env):
    callbacks = []
    first = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"],
        set_delivery_url_callback=callbacks.append)
    command_count = len(env["runner"].commands)
    second = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"],
        set_delivery_url_callback=callbacks.append)
    assert second["id"] == first["id"]
    assert second["idempotent"] is True
    # Jen preview listremotes, žádný copyto/link znovu.
    assert env["runner"].verbs()[command_count:] == ["listremotes"]
    assert len(callbacks) == 2
    assert len(rows(env["conn"])) == 1


def test_idempotent_same_hash_without_key_skips_upload(env):
    first = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    second = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert second["id"] == first["id"]
    assert second["idempotent"] is True
    assert env["runner"].verbs().count("copyto") == 1


def test_same_key_different_hash_is_conflict(env):
    upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"])
    other_zip = make_zip(
        env["product_dir"] / "04_Delivery" / "SP-1_v2.zip", b"jina-data")
    with pytest.raises(DeliveryConflictError, match="jinému"):
        upload_delivery(
            env["conn"], 1, other_zip, settings=env["settings"],
            runner=env["runner"], idempotency_key="upload-1",
            warehouse_root=env["warehouse"])
    assert env["runner"].verbs().count("copyto") == 1


def test_different_hash_while_active_is_conflict(env):
    upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    other_zip = make_zip(
        env["product_dir"] / "04_Delivery" / "SP-1_v2.zip", b"jina-data")
    with pytest.raises(DeliveryBlockedError, match="jiným SHA-256"):
        upload_delivery(
            env["conn"], 1, other_zip, settings=env["settings"],
            runner=env["runner"], idempotency_key="upload-2",
            warehouse_root=env["warehouse"])


def test_failed_attempt_retries_with_same_key_and_row(env):
    env["runner"].fail_link = True
    with pytest.raises(DeliveryError):
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], idempotency_key="upload-1",
            warehouse_root=env["warehouse"])
    env["runner"].fail_link = False
    result = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"])
    assert result["status"] == "active"
    stored = rows(env["conn"])
    assert len(stored) == 1
    assert stored[0]["id"] == result["id"]


def test_callback_failure_keeps_active_and_retry_reapplies(env):
    def broken_callback(payload):
        raise RuntimeError(f"metadata selhala token={TOKEN}")

    with pytest.raises(DeliveryError, match="callback") as excinfo:
        upload_delivery(
            env["conn"], 1, env["zip_path"], settings=env["settings"],
            runner=env["runner"], idempotency_key="upload-1",
            warehouse_root=env["warehouse"],
            set_delivery_url_callback=broken_callback)
    assert TOKEN not in str(excinfo.value)
    stored = rows(env["conn"])[0]
    assert stored["status"] == "active"  # na Drive opravdu je
    callbacks = []
    result = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"],
        set_delivery_url_callback=callbacks.append)
    assert result["idempotent"] is True
    assert result["delivery_url_set"] is True
    assert env["runner"].verbs().count("copyto") == 1


# --- revoke / rotate ---

def test_revoke_happy_and_idempotent(env):
    uploaded = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    callbacks = []
    revoked = revoke_delivery(
        env["conn"], uploaded["id"], runner=env["runner"],
        settings=env["settings"],
        set_delivery_url_callback=callbacks.append)
    assert revoked["status"] == "revoked"
    assert revoked["sharing_status"] == "revoked"
    assert revoked["revoked_at"]
    assert callbacks[0]["delivery_url"] == ""
    assert "link --unlink" in env["runner"].verbs()
    assert "deletefile" not in env["runner"].verbs()
    command_count = len(env["runner"].commands)
    again = revoke_delivery(
        env["conn"], uploaded["id"], runner=env["runner"],
        settings=env["settings"])
    assert again["idempotent"] is True
    assert len(env["runner"].commands) == command_count


def test_revoke_failure_is_evidenced_and_sanitized(env):
    uploaded = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    env["runner"].fail_unlink = True
    with pytest.raises(DeliveryError) as excinfo:
        revoke_delivery(
            env["conn"], uploaded["id"], runner=env["runner"],
            settings=env["settings"])
    assert TOKEN not in str(excinfo.value)
    stored = rows(env["conn"])[0]
    assert stored["status"] == "revoke_failed"
    assert stored["sharing_status"] == "unknown"
    assert stored["revoked_at"] is None
    assert TOKEN not in (stored["error_message"] or "")
    # Opakování po opravě projde.
    env["runner"].fail_unlink = False
    revoked = revoke_delivery(
        env["conn"], uploaded["id"], runner=env["runner"],
        settings=env["settings"])
    assert revoked["status"] == "revoked"


@pytest.mark.parametrize("remote_path", [
    "etsybrowser-drive:Projekty/EtsyBrowser/Zálohy/zaloha.zip",
    "etsybrowser-drive:Projekty/Jinde/soubor.zip",
    "jiny-remote:Projekty/EtsyBrowser/Delivery/SP-1/soubor.zip",
])
def test_revoke_refuses_paths_outside_delivery(env, remote_path):
    cursor = env["conn"].execute(
        "INSERT INTO delivery_uploads (product_id, zip_path, zip_name, "
        "size_bytes, sha256, remote_path, sharing_status, "
        "verification_status, status) VALUES (1, '/x/a.zip', 'a.zip', "
        "10, ?, ?, 'anyone_reader', 'size_and_link', 'active')",
        ("a" * 64, remote_path))
    env["conn"].commit()
    with pytest.raises(DeliveryError):
        revoke_delivery(
            env["conn"], int(cursor.lastrowid), runner=env["runner"],
            settings=env["settings"])
    assert env["runner"].commands == []  # příkaz se vůbec nespustil
    assert rows(env["conn"])[0]["status"] == "active"


def test_rotate_uploads_new_then_revokes_old(env):
    callbacks = []
    first = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-1",
        warehouse_root=env["warehouse"],
        set_delivery_url_callback=callbacks.append)
    env["runner"].link_url = (
        "https://drive.google.com/file/d/FILEID456/view?usp=sharing")
    other_zip = make_zip(
        env["product_dir"] / "04_Delivery" / "SP-1_v2.zip", b"jina-data")
    result = rotate_delivery(
        env["conn"], first["id"], other_zip, settings=env["settings"],
        runner=env["runner"], idempotency_key="upload-2",
        warehouse_root=env["warehouse"],
        set_delivery_url_callback=callbacks.append)
    assert result["ok"] is True
    assert result["rotated"] is True
    assert result["new_upload"]["id"] != first["id"]
    assert result["new_upload"]["status"] == "active"
    assert result["old_upload"]["status"] == "revoked"
    # URL se přepnula na nový odkaz před odvoláním starého.
    assert callbacks[-1]["delivery_url"] == env["runner"].link_url
    verbs = env["runner"].verbs()
    assert verbs.index("link --unlink") > max(
        index for index, verb in enumerate(verbs) if verb == "link")


def test_rotate_same_hash_does_not_revoke(env):
    first = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    result = rotate_delivery(
        env["conn"], first["id"], env["zip_path"],
        settings=env["settings"], runner=env["runner"],
        warehouse_root=env["warehouse"])
    assert result["ok"] is True
    assert result["rotated"] is False
    assert rows(env["conn"])[0]["status"] == "active"
    assert "link --unlink" not in env["runner"].verbs()


def test_rotate_revoke_failure_keeps_new_active(env):
    first = upload_delivery(
        env["conn"], 1, env["zip_path"], settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    env["runner"].fail_unlink = True
    other_zip = make_zip(
        env["product_dir"] / "04_Delivery" / "SP-1_v2.zip", b"jina-data")
    result = rotate_delivery(
        env["conn"], first["id"], other_zip, settings=env["settings"],
        runner=env["runner"], warehouse_root=env["warehouse"])
    assert result["ok"] is False
    assert result["new_upload"]["status"] == "active"
    assert result["old_upload"]["status"] == "revoke_failed"
    assert TOKEN not in result["revoke_error"]


# --- sanitizace ---

def test_redact_rclone_output():
    dirty = (
        f"access_token={TOKEN} Bearer {TOKEN} "
        f'"refresh_token": "{TOKEN}" client_secret=test-client-secret-value '
        "https://example.com/?access_token=xyz&ok=1")
    cleaned = redact_rclone_output(dirty)
    assert TOKEN not in cleaned
    assert "test-client-secret-value" not in cleaned
    assert "access_token=xyz" not in cleaned
    assert "***" in cleaned


def test_module_never_uses_shell_or_delete():
    source = Path(drive_delivery.__file__).read_text(encoding="utf-8")
    assert "shell=True" not in source
    assert "deletefile" not in source
    assert "purge" not in source

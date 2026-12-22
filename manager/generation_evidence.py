"""Evidence přímého generování, kandidáti a licenční brána (125–126).

Modul spojuje tři vrstvy, které samy o sobě nestačí:

- ``generation_batches`` / ``generation_runs`` /
  ``generation_candidates`` v SQLite nesou dávku jednoho motivu,
  přesný model z registru bodu 124, původní i odeslaný prompt, seed,
  licenci/podmínky, odhad neuronů, kontroly motivu, výběr majitele
  a retenci nevybraných souborů;
- ``03_Metadata/provenance.json`` ve složce produktu je přenositelný
  doklad téhož původu včetně hashů finálních souborů;
- ``licenses_assets`` dostává automatické záznamy generated_image
  (a přes :func:`add_asset_evidence` font/upscaler/mockup), které
  kryjí cesty i SHA-256 finálních souborů.

Produkt přímého generování (``evidence_profile='direct_generation'``
nebo vazba na běh/kandidáta) bez úplného původu, výběru majitele,
kryjících hashů a AI disclosure neprojde jako publikovatelný draft
ani publikací. Legacy produkty se dál posuzují podle dosavadní
licenční evidence; explicitní draft legacy produktu bod 125 nemění.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from automation.model_registry import (
    REGISTRY_VERSION,
    estimate_neurons,
    require_allowed_model,
)
from manager import product_types, publication

AI_DISCLOSURE = (
    "This artwork was created with an AI image tool from my original "
    "prompt, then selected, composed and prepared for print by my shop."
)
PROVENANCE_SCHEMA_VERSION = 1
CHECK_KEYS = ("brand_check", "character_check", "text_check",
              "similarity_check")
CHECK_VALUES = {"pass", "fail", "unknown"}
ASSET_KINDS = {"generated_image", "font", "upscaler", "mockup", "other"}
DEFAULT_BATCH_CANDIDATES = 8
MAX_BATCH_CANDIDATES = 24
DEFAULT_RETENTION_DAYS = 14
BATCH_STATUSES = {"collecting", "awaiting_selection", "selected", "closed"}
CANDIDATE_STATUSES = {"pending", "selected", "rejected", "deleted"}


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _clean(value) -> str:
    return str(value or "").strip()


def _require_schema(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = {"generation_runs", "generation_candidates"} - tables
    if missing:
        raise ValueError(
            "Databáze nemá schéma bodu 125 (chybí "
            + ", ".join(sorted(missing))
            + "); nejdřív aplikuj migrace.")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _has_batch_schema(conn: sqlite3.Connection) -> bool:
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    return "generation_batches" in tables and {
        "batch_id", "batch_position", "decision_at", "deleted_at",
    } <= _columns(conn, "generation_candidates")


def _require_batch_schema(conn: sqlite3.Connection) -> None:
    _require_schema(conn)
    if not _has_batch_schema(conn):
        raise ValueError(
            "Databáze nemá schéma bodu 126 (generation_batches a "
            "retenční pole kandidátů); nejdřív aplikuj migrace.")


def _product(conn: sqlite3.Connection, product_id: int) -> dict:
    _require_schema(conn)
    row = conn.execute(
        "SELECT * FROM products WHERE id = ?", (int(product_id),)).fetchone()
    if row is None:
        raise ValueError(f"Produkt {product_id} neexistuje.")
    return dict(row)


def _candidate(conn: sqlite3.Connection, candidate_id: int) -> dict:
    _require_schema(conn)
    batch_sql = (
        "r.batch_id AS run_batch_id, "
        "r.batch_position AS run_batch_position "
        if "batch_id" in _columns(conn, "generation_runs")
        else "NULL AS run_batch_id, NULL AS run_batch_position ")
    row = conn.execute(
        "SELECT c.*, r.provider, r.provider_id, r.model_id, "
        "r.registry_version, r.license_name, r.license_url, "
        "r.model_card_url, r.provider_terms_url, "
        "r.provider_data_usage_url, r.terms_verified_on, "
        "r.original_prompt, r.submitted_prompt, r.negative_prompt, "
        "r.seed, r.guidance, r.steps, r.width AS requested_width, "
        "r.height AS requested_height, r.estimated_neurons, "
        "r.actual_neurons, r.status AS run_status, r.generated_at, "
        + batch_sql
        + "FROM generation_candidates c "
        "JOIN generation_runs r ON r.id = c.run_id WHERE c.id = ?",
        (int(candidate_id),)).fetchone()
    if row is None:
        raise ValueError(f"Kandidát generování {candidate_id} neexistuje.")
    return dict(row)


def _normalize_checks(checks) -> dict:
    if checks is None:
        checks = {}
    if not isinstance(checks, dict):
        raise TypeError("checks musí být objekt kontrol motivu.")
    unknown = sorted(set(checks) - set(CHECK_KEYS))
    if unknown:
        raise ValueError(
            "Neznámé kontroly motivu: " + ", ".join(unknown)
            + f"; povolené: {', '.join(CHECK_KEYS)}.")
    normalized = {}
    for key in CHECK_KEYS:
        value = _clean(checks.get(key) or "unknown").lower()
        if value not in CHECK_VALUES:
            raise ValueError(
                f"Kontrola {key} musí být pass/fail/unknown, ne {value!r}.")
        normalized[key] = value
    return normalized


def _validate_metadata(metadata: dict) -> dict:
    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("metadata musí být doklad z Cloudflare klienta.")
    provider_id = _clean(metadata.get("provider_id"))
    model_id = _clean(metadata.get("model"))
    spec = require_allowed_model(model_id, provider=provider_id)
    expected = {
        "provider": "Cloudflare Workers AI",
        "provider_id": spec.provider,
        "model": spec.model_id,
        "license": spec.license_name,
        "license_url": spec.license_url,
        "model_card_url": spec.model_card_url,
        "provider_terms_url": spec.provider_terms_url,
        "provider_data_usage_url": spec.provider_data_usage_url,
        "registry_version": REGISTRY_VERSION,
        "registry_verified_on": spec.verified_on,
        "steps": spec.fixed_steps,
    }
    # Klient bodu 124 vrací model_license; starší ruční doklady
    # používají license. Obě podoby musí nést stejnou hodnotu.
    metadata = dict(metadata)
    if metadata.get("license") is None:
        metadata["license"] = metadata.get("model_license")
    if metadata.get("license_url") is None:
        metadata["license_url"] = metadata.get("model_license_url")
    for field, value in expected.items():
        if metadata.get(field) != value:
            raise ValueError(
                f"Metadata generování nesedí s registrem modelu: "
                f"{field}={metadata.get(field)!r}, očekáváno {value!r}.")
    prompt = _clean(metadata.get("prompt"))
    if not prompt:
        raise ValueError("Metadata generování nemají přesný prompt.")
    try:
        seed = int(metadata["seed"])
        width = int(metadata.get("width")
                    or metadata["requested_width"])
        height = int(metadata.get("height")
                     or metadata["requested_height"])
        estimated = float(metadata["estimated_neurons"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "Metadata generování nemají platný seed/rozměry/odhad "
            "neuronů.") from exc
    if seed < 0 or width <= 0 or height <= 0 or estimated < 0:
        raise ValueError("Metadata generování mají neplatné číselné hodnoty.")
    expected_estimate = estimate_neurons(spec, width, height)
    if abs(estimated - expected_estimate) > 0.01:
        raise ValueError(
            f"Odhad neuronů {estimated} nesedí s registrem "
            f"({expected_estimate} pro {width}x{height}).")
    guidance = metadata.get("guidance")
    if guidance is not None:
        try:
            guidance = float(guidance)
        except (TypeError, ValueError) as exc:
            raise ValueError("Guidance v metadatech není číslo.") from exc
        if guidance <= 0:
            raise ValueError("Guidance v metadatech musí být kladná.")
    generated_at = _clean(metadata.get("generated_at"))
    if not generated_at:
        raise ValueError("Metadata generování nemají generated_at.")
    image_sha = _clean(metadata.get("image_sha256")).lower()
    if len(image_sha) != 64 or any(
            char not in "0123456789abcdef" for char in image_sha):
        raise ValueError("Metadata generování nemají platný image_sha256.")
    return {
        "spec": spec,
        "prompt": prompt,
        "seed": seed,
        "width": width,
        "height": height,
        "guidance": guidance,
        "estimated_neurons": estimated,
        "generated_at": generated_at,
        "image_sha256": image_sha,
    }


def _resolve_candidate_file(candidate_path, product: dict | None) -> Path:
    folder = product.get("product_folder_path") if product else None
    resolved = publication.resolve_asset_path(candidate_path, folder)
    if resolved is None:
        raise ValueError(
            f"Soubor kandidáta neexistuje: {candidate_path}")
    return resolved


def _mark_direct(conn: sqlite3.Connection, product_id: int) -> None:
    conn.execute(
        "UPDATE products SET evidence_profile = 'direct_generation', "
        "updated_at = datetime('now') WHERE id = ?", (int(product_id),))


def _batch(conn: sqlite3.Connection, batch_id: int) -> dict:
    _require_batch_schema(conn)
    row = conn.execute(
        "SELECT b.*, p.sku AS product_sku, p.name AS product_name, "
        "p.product_folder_path FROM generation_batches b "
        "JOIN products p ON p.id = b.product_id WHERE b.id = ?",
        (int(batch_id),)).fetchone()
    if row is None:
        raise ValueError(f"Dávka kandidátů {batch_id} neexistuje.")
    return dict(row)


def _validate_int(value, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or not minimum <= value <= maximum:
        raise ValueError(
            f"{label} musí být celé číslo {minimum}–{maximum}.")
    return int(value)


def _batch_counts(conn: sqlite3.Connection, batch_id: int) -> dict:
    counts = {status: 0 for status in sorted(CANDIDATE_STATUSES)}
    for status, count in conn.execute(
            "SELECT status, COUNT(*) FROM generation_candidates "
            "WHERE batch_id = ? GROUP BY status", (int(batch_id),)):
        counts[str(status)] = int(count)
    counts["total"] = sum(counts.values())
    return counts


def _public_batch(conn: sqlite3.Connection, batch: dict) -> dict:
    result = dict(batch)
    result["counts"] = _batch_counts(conn, int(batch["id"]))
    result["selected_candidate_ids"] = [
        int(row[0]) for row in conn.execute(
            "SELECT id FROM generation_candidates WHERE batch_id = ? "
            "AND status = 'selected' ORDER BY batch_position, id",
            (int(batch["id"]),))]
    return result


def _refresh_batch_status(conn: sqlite3.Connection, batch_id: int) -> dict:
    """Odvodí stav dávky z kandidátů; uzavřenou dávku znovu neotevírá."""
    batch = _batch(conn, batch_id)
    counts = _batch_counts(conn, int(batch_id))
    if batch["status"] == "closed":
        return _public_batch(conn, batch)
    if counts["selected"]:
        status = "selected"
        selection_at = batch.get("selection_completed_at") or _now()
    elif counts["total"] >= int(batch["requested_count"]):
        status = "awaiting_selection"
        selection_at = None
    else:
        status = "collecting"
        selection_at = None
    conn.execute(
        "UPDATE generation_batches SET status = ?, "
        "selection_completed_at = ?, updated_at = datetime('now') "
        "WHERE id = ?", (status, selection_at, int(batch_id)))
    return _public_batch(conn, _batch(conn, batch_id))


def create_generation_batch(
        conn: sqlite3.Connection, product_id: int, *,
        original_prompt: str, submitted_prompt: str | None = None,
        negative_prompt: str | None = None, title: str | None = None,
        theme: str | None = None,
        requested_count: int = DEFAULT_BATCH_CANDIDATES,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        created_by: str = "muse",
        idempotency_key: str | None = None) -> dict:
    """Založí dávku kandidátů jednoho motivu pro produkt (bod 126).

    Samotné založení nic negeneruje a nespotřebovává kvótu. Produkt se
    označí jako přímé generování, takže pro něj dál platí licenční
    brána bodu 125. Opakované volání se stejným idempotency_key a
    stejnými parametry vrátí existující dávku.
    """
    _require_batch_schema(conn)
    product = _product(conn, product_id)
    original = _clean(original_prompt)
    submitted = _clean(submitted_prompt) or original
    if not original:
        raise ValueError("Původní prompt dávky nesmí být prázdný.")
    if not submitted:
        raise ValueError("Odeslaný prompt dávky nesmí být prázdný.")
    requested = _validate_int(
        requested_count, "requested_count", 1, MAX_BATCH_CANDIDATES)
    retention = _validate_int(retention_days, "retention_days", 0, 365)
    creator = _clean(created_by).lower() or "muse"
    if creator not in {"owner", "muse", "system"}:
        raise ValueError("created_by musí být owner, muse nebo system.")
    clean_title = _clean(title) or _clean(theme) or _clean(
        product.get("name")) or f"Produkt {int(product_id)}"
    clean_theme = _clean(theme) or None
    negative = _clean(negative_prompt) or None
    key = _clean(idempotency_key) or None
    if key:
        row = conn.execute(
            "SELECT id FROM generation_batches WHERE idempotency_key = ?",
            (key,)).fetchone()
        if row:
            existing = _batch(conn, int(row[0]))
            expected = {
                "product_id": int(product_id), "title": clean_title,
                "theme": clean_theme, "original_prompt": original,
                "submitted_prompt": submitted,
                "negative_prompt": negative,
                "requested_count": requested,
                "retention_days": retention, "created_by": creator,
            }
            if any(existing.get(field) != value
                   for field, value in expected.items()):
                raise ValueError(
                    "idempotency_key už patří jiné dávce kandidátů.")
            return _public_batch(conn, existing)
    cursor = conn.execute(
        "INSERT INTO generation_batches (product_id, title, theme, "
        "original_prompt, submitted_prompt, negative_prompt, "
        "requested_count, retention_days, status, created_by, "
        "idempotency_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
        "'collecting', ?, ?)",
        (int(product_id), clean_title, clean_theme, original, submitted,
         negative, requested, retention, creator, key))
    batch_id = int(cursor.lastrowid)
    _mark_direct(conn, int(product_id))
    conn.commit()
    result = _public_batch(conn, _batch(conn, batch_id))
    if product.get("product_folder_path"):
        result["provenance"] = export_provenance(conn, int(product_id))
    return result


def list_generation_batches(
        conn: sqlite3.Connection, *, product_id: int | None = None,
        status: str | None = None, limit: int = 50) -> dict:
    """Seznam dávek kandidátů s počty stavů (bod 126)."""
    _require_batch_schema(conn)
    clean_status = _clean(status).lower() or None
    if clean_status and clean_status not in BATCH_STATUSES:
        raise ValueError(
            "status dávky musí být " + ", ".join(sorted(BATCH_STATUSES))
            + ".")
    clean_limit = _validate_int(limit, "limit", 1, 200)
    clauses = []
    params: list = []
    if product_id is not None:
        _product(conn, int(product_id))
        clauses.append("b.product_id = ?")
        params.append(int(product_id))
    if clean_status:
        clauses.append("b.status = ?")
        params.append(clean_status)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = conn.execute(
        "SELECT b.*, p.sku AS product_sku, p.name AS product_name, "
        "p.product_folder_path FROM generation_batches b "
        "JOIN products p ON p.id = b.product_id" + where
        + " ORDER BY b.id DESC LIMIT ?", (*params, clean_limit)).fetchall()
    batches = [_public_batch(conn, dict(row)) for row in rows]
    return {"count": len(batches), "batches": batches}


def record_generation_candidate(
        conn: sqlite3.Connection, *, metadata: dict, candidate_path: str,
        product_id: int | None = None, original_prompt: str | None = None,
        negative_prompt: str | None = None, checks: dict | None = None,
        actual_neurons: float | None = None,
        idempotency_key: str | None = None,
        batch_id: int | None = None,
        batch_position: int | None = None) -> dict:
    """Zapíše běh + kandidáta z metadat Cloudflare klienta.

    Soubor kandidáta musí existovat a jeho SHA-256, formát i rozměry
    musí sedět s metadaty. Model/licence/podmínky se porovnají
    s registrem bodu 124, takže evidenci nelze přepsat na jiný model.
    Opakovaný zápis téhož kandidáta (idempotency_key nebo stejný
    běh+hash) vrátí existující záznam.
    """
    _require_schema(conn)
    validated = _validate_metadata(metadata)
    spec = validated["spec"]
    batch = None
    position = None
    if batch_id is not None:
        batch = _batch(conn, int(batch_id))
        if batch["status"] == "closed":
            raise ValueError("Do uzavřené dávky nelze přidat kandidáta.")
        if product_id is not None \
                and int(product_id) != int(batch["product_id"]):
            raise ValueError("Dávka kandidátů patří jinému produktu.")
        product_id = int(batch["product_id"])
        if validated["prompt"] != batch["submitted_prompt"]:
            raise ValueError(
                "Prompt kandidáta nesedí s odeslaným promptem dávky.")
        if original_prompt is not None and _clean(original_prompt) \
                != batch["original_prompt"]:
            raise ValueError(
                "Původní prompt kandidáta nesedí s promptem dávky.")
        if negative_prompt is not None \
                and (_clean(negative_prompt) or None) \
                != batch.get("negative_prompt"):
            raise ValueError(
                "Negativní prompt kandidáta nesedí s dávkou.")
        original_prompt = batch["original_prompt"]
        negative_prompt = batch.get("negative_prompt")
        if batch_position is not None:
            position = _validate_int(
                batch_position, "batch_position", 1,
                MAX_BATCH_CANDIDATES)
    elif batch_position is not None:
        raise ValueError("batch_position vyžaduje batch_id.")
    product = _product(conn, product_id) if product_id is not None else None
    path = _resolve_candidate_file(candidate_path, product)
    actual_sha = publication.sha256_file(path)
    if actual_sha != validated["image_sha256"]:
        raise ValueError(
            "SHA-256 souboru kandidáta nesedí s metadaty generování.")
    try:
        with Image.open(path) as image:
            image.load()
            image_format = image.format
            image_width, image_height = image.size
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("Soubor kandidáta není platný obrázek.") from exc
    if _clean(metadata.get("image_format")).upper() != image_format:
        raise ValueError("Formát kandidáta nesedí s metadaty generování.")
    if int(metadata.get("actual_width") or image_width) != image_width \
            or int(metadata.get("actual_height") or image_height) != image_height:
        raise ValueError("Rozměry kandidáta nesedí s metadaty generování.")
    if actual_neurons is not None and float(actual_neurons) < 0:
        raise ValueError("actual_neurons nesmí být záporné.")
    normalized_checks = _normalize_checks(checks)
    original = _clean(original_prompt) or validated["prompt"]
    key = _clean(idempotency_key) or None

    existing_run = None
    if key:
        row = conn.execute(
            "SELECT * FROM generation_runs WHERE idempotency_key = ?",
            (key,)).fetchone()
        if row:
            existing_run = dict(row)
            if existing_run["model_id"] != spec.model_id \
                    or existing_run["submitted_prompt"] != validated["prompt"] \
                    or int(existing_run["seed"]) != validated["seed"]:
                raise ValueError(
                    "idempotency_key už patří jinému běhu generování.")
    if existing_run is None:
        row = conn.execute(
            "SELECT r.* FROM generation_runs r "
            "JOIN generation_candidates c ON c.run_id = r.id "
            "WHERE c.sha256 = ? AND r.model_id = ? "
            "AND r.submitted_prompt = ? AND r.seed = ? LIMIT 1",
            (actual_sha, spec.model_id, validated["prompt"],
             validated["seed"])).fetchone()
        if row:
            existing_run = dict(row)

    has_batch_schema = _has_batch_schema(conn)
    if batch is not None and position is not None:
        conflict = conn.execute(
            "SELECT id FROM generation_candidates WHERE batch_id = ? "
            "AND batch_position = ? AND sha256 <> ?",
            (int(batch["id"]), position, actual_sha)).fetchone()
        if conflict:
            raise ValueError(
                f"Pozice {position} v dávce už patří kandidátovi "
                f"{conflict[0]}.")
    if existing_run is not None and batch is not None:
        if existing_run.get("batch_id") not in (None, int(batch["id"])):
            raise ValueError("Běh generování už patří jiné dávce.")
        if position is not None and existing_run.get("batch_position") \
                not in (None, position):
            raise ValueError("Běh generování už má jinou pozici v dávce.")
        if position is None:
            position = existing_run.get("batch_position")

    if existing_run is None:
        run_values = (
            product_id, "Cloudflare Workers AI", spec.provider,
            spec.model_id, REGISTRY_VERSION, spec.license_name,
            spec.license_url, spec.model_card_url, spec.provider_terms_url,
            spec.provider_data_usage_url, spec.verified_on, original,
            validated["prompt"], _clean(negative_prompt) or None,
            validated["seed"], validated["guidance"], spec.fixed_steps,
            validated["width"], validated["height"],
            validated["estimated_neurons"],
            float(actual_neurons) if actual_neurons is not None else None,
            validated["generated_at"], key)
        if has_batch_schema:
            cursor = conn.execute(
                "INSERT INTO generation_runs (product_id, provider, "
                "provider_id, model_id, registry_version, license_name, "
                "license_url, model_card_url, provider_terms_url, "
                "provider_data_usage_url, terms_verified_on, "
                "original_prompt, submitted_prompt, negative_prompt, seed, "
                "guidance, steps, width, height, estimated_neurons, "
                "actual_neurons, status, generated_at, idempotency_key, "
                "batch_id, batch_position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'succeeded', ?, ?, "
                "?, ?)",
                (*run_values, int(batch["id"]) if batch else None,
                 position))
        else:
            cursor = conn.execute(
                "INSERT INTO generation_runs (product_id, provider, "
                "provider_id, model_id, registry_version, license_name, "
                "license_url, model_card_url, provider_terms_url, "
                "provider_data_usage_url, terms_verified_on, "
                "original_prompt, submitted_prompt, negative_prompt, seed, "
                "guidance, steps, width, height, estimated_neurons, "
                "actual_neurons, status, generated_at, idempotency_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, 'succeeded', ?, ?)", run_values)
        run_id = int(cursor.lastrowid)
    else:
        run_id = int(existing_run["id"])
        if product_id is not None and existing_run.get("product_id") is None:
            conn.execute(
                "UPDATE generation_runs SET product_id = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(product_id), run_id))
        if batch is not None and existing_run.get("batch_id") is None:
            conn.execute(
                "UPDATE generation_runs SET batch_id = ?, "
                "batch_position = ?, updated_at = datetime('now') "
                "WHERE id = ?", (int(batch["id"]), position, run_id))

    row = conn.execute(
        "SELECT * FROM generation_candidates WHERE run_id = ? AND sha256 = ?",
        (run_id, actual_sha)).fetchone()
    candidate_status = "pending"
    if row:
        candidate = dict(row)
        candidate_id = int(candidate["id"])
        candidate_status = str(candidate["status"])
        if candidate_status == "deleted":
            raise ValueError(
                "Kandidát už byl retenčně smazán; evidence zůstává a "
                "stejný běh nelze znovu aktivovat.")
        if product_id is not None \
                and candidate.get("product_id") not in (None, int(product_id)):
            raise ValueError("Kandidát už patří jinému produktu.")
        if batch is not None:
            if candidate.get("batch_id") not in (None, int(batch["id"])):
                raise ValueError("Kandidát už patří jiné dávce.")
            if position is not None \
                    and candidate.get("batch_position") not in (None, position):
                raise ValueError("Kandidát už má jinou pozici v dávce.")
            if position is None:
                position = candidate.get("batch_position")
        if batch is not None and position is None:
            position = int(conn.execute(
                "SELECT COALESCE(MAX(batch_position), 0) + 1 "
                "FROM generation_candidates WHERE batch_id = ?",
                (int(batch["id"]),)).fetchone()[0])
            if position > MAX_BATCH_CANDIDATES:
                raise ValueError(
                    f"Dávka už má maximum {MAX_BATCH_CANDIDATES} kandidátů.")
        if batch is not None:
            conflict = conn.execute(
                "SELECT id FROM generation_candidates WHERE batch_id = ? "
                "AND batch_position = ? AND id <> ?",
                (int(batch["id"]), position, candidate_id)).fetchone()
            if conflict:
                raise ValueError(
                    f"Pozice {position} v dávce už patří kandidátovi "
                    f"{conflict[0]}.")
            conn.execute(
                "UPDATE generation_candidates SET product_id = ?, "
                "batch_id = ?, batch_position = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(product_id), int(batch["id"]), position, candidate_id))
            conn.execute(
                "UPDATE generation_runs SET batch_position = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (position, run_id))
        elif product_id is not None and candidate.get("product_id") is None:
            conn.execute(
                "UPDATE generation_candidates SET product_id = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(product_id), candidate_id))
        if checks is not None:
            if has_batch_schema:
                conn.execute(
                    "UPDATE generation_candidates SET checks_json = ?, "
                    "checks_by = 'muse', checks_at = ?, "
                    "updated_at = datetime('now') WHERE id = ?",
                    (json.dumps(normalized_checks, ensure_ascii=False),
                     _now(), candidate_id))
            else:
                conn.execute(
                    "UPDATE generation_candidates SET checks_json = ?, "
                    "updated_at = datetime('now') WHERE id = ?",
                    (json.dumps(normalized_checks, ensure_ascii=False),
                     candidate_id))
    else:
        if batch is not None and position is None:
            position = int(conn.execute(
                "SELECT COALESCE(MAX(batch_position), 0) + 1 "
                "FROM generation_candidates WHERE batch_id = ?",
                (int(batch["id"]),)).fetchone()[0])
            if position > MAX_BATCH_CANDIDATES:
                raise ValueError(
                    f"Dávka už má maximum {MAX_BATCH_CANDIDATES} kandidátů.")
        if batch is not None:
            conflict = conn.execute(
                "SELECT id FROM generation_candidates WHERE batch_id = ? "
                "AND batch_position = ?",
                (int(batch["id"]), position)).fetchone()
            if conflict:
                raise ValueError(
                    f"Pozice {position} v dávce už patří kandidátovi "
                    f"{conflict[0]}.")
            conn.execute(
                "UPDATE generation_runs SET batch_position = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (position, run_id))
        if has_batch_schema:
            cursor = conn.execute(
                "INSERT INTO generation_candidates (run_id, product_id, "
                "file_path, sha256, image_format, width, height, size_bytes, "
                "status, checks_json, batch_id, batch_position, checks_by, "
                "checks_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, "
                "?, ?, ?, ?)",
                (run_id, product_id, str(path), actual_sha, image_format,
                 image_width, image_height, path.stat().st_size,
                 json.dumps(normalized_checks, ensure_ascii=False),
                 int(batch["id"]) if batch else None, position,
                 "muse" if checks is not None else None,
                 _now() if checks is not None else None))
        else:
            cursor = conn.execute(
                "INSERT INTO generation_candidates (run_id, product_id, "
                "file_path, sha256, image_format, width, height, size_bytes, "
                "status, checks_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
                "'pending', ?)",
                (run_id, product_id, str(path), actual_sha, image_format,
                 image_width, image_height, path.stat().st_size,
                 json.dumps(normalized_checks, ensure_ascii=False)))
        candidate_id = int(cursor.lastrowid)
    if product_id is not None:
        _mark_direct(conn, int(product_id))
    batch_result = None
    if batch is not None:
        batch_result = _refresh_batch_status(conn, int(batch["id"]))
    conn.commit()
    result = {"run_id": run_id, "candidate_id": candidate_id,
              "product_id": product_id, "sha256": actual_sha,
              "model": spec.model_id, "status": candidate_status,
              "batch_id": int(batch["id"]) if batch else None,
              "batch_position": position}
    if batch_result is not None:
        result["batch"] = batch_result
    if product_id is not None:
        result["provenance"] = export_provenance(conn, int(product_id))
    return result


def record_generation_batch_candidates(
        conn: sqlite3.Connection, batch_id: int, items: list[dict]) -> dict:
    """Zapíše dávku už vygenerovaných kandidátů po jednotlivých položkách.

    Každý kandidát se eviduje hned po ověření metadat a souboru; chyba
    jedné položky nezahodí předchozí úspěšné záznamy, protože kvóta za
    ně už mohla být spotřebovaná. Samotné generování funkce nespouští.
    """
    batch = _batch(conn, int(batch_id))
    if not isinstance(items, list) or not items:
        raise ValueError("items musí být neprázdný seznam kandidátů.")
    if len(items) > MAX_BATCH_CANDIDATES:
        raise ValueError(
            f"Najednou lze zapsat nejvýš {MAX_BATCH_CANDIDATES} kandidátů.")
    recorded = []
    errors = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append({"index": index,
                           "error": "položka kandidáta musí být objekt"})
            continue
        try:
            result = record_generation_candidate(
                conn, metadata=item.get("metadata") or {},
                candidate_path=str(item.get("candidate_path") or ""),
                product_id=int(batch["product_id"]),
                checks=item.get("checks"),
                actual_neurons=item.get("actual_neurons"),
                idempotency_key=item.get("idempotency_key"),
                batch_id=int(batch_id),
                batch_position=item.get("batch_position"))
            recorded.append({"index": index, **result})
        except Exception as exc:  # noqa: BLE001 - report per item
            conn.rollback()
            errors.append({"index": index,
                           "error": f"{type(exc).__name__}: {exc}"})
    return {"batch": _public_batch(conn, _batch(conn, int(batch_id))),
            "recorded": recorded, "errors": errors,
            "recorded_count": len(recorded), "error_count": len(errors)}


def link_candidate_to_product(conn: sqlite3.Connection, candidate_id: int,
                              product_id: int) -> dict:
    """Naváže kandidáta (a jeho běh) na produkt přímého generování."""
    _product(conn, product_id)
    candidate = _candidate(conn, candidate_id)
    if candidate.get("product_id") not in (None, int(product_id)):
        raise ValueError("Kandidát už patří jinému produktu.")
    conn.execute(
        "UPDATE generation_candidates SET product_id = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (int(product_id), int(candidate_id)))
    conn.execute(
        "UPDATE generation_runs SET product_id = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (int(product_id), int(candidate["run_id"])))
    _mark_direct(conn, int(product_id))
    conn.commit()
    return {"candidate_id": int(candidate_id), "product_id": int(product_id),
            "provenance": export_provenance(conn, int(product_id))}


def set_candidate_checks(conn: sqlite3.Connection, candidate_id: int,
                         checks: dict, *, actor: str = "muse") -> dict:
    """Zapíše kontroly značek/postav/textu/podobnosti kandidáta."""
    candidate = _candidate(conn, candidate_id)
    if candidate["status"] == "deleted":
        raise ValueError("Kontroly smazaného kandidáta nelze měnit.")
    clean_actor = _clean(actor).lower()
    if clean_actor not in {"owner", "muse", "system"}:
        raise ValueError("actor kontrol musí být owner, muse nebo system.")
    normalized = _normalize_checks(checks)
    checked_at = _now()
    if _has_batch_schema(conn):
        conn.execute(
            "UPDATE generation_candidates SET checks_json = ?, "
            "checks_by = ?, checks_at = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (json.dumps(normalized, ensure_ascii=False), clean_actor,
             checked_at, int(candidate_id)))
    else:
        conn.execute(
            "UPDATE generation_candidates SET checks_json = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (json.dumps(normalized, ensure_ascii=False), int(candidate_id)))
    conn.commit()
    candidate = _candidate(conn, candidate_id)
    result = {"candidate_id": int(candidate_id), "checks": normalized,
              "checks_by": clean_actor, "checks_at": checked_at}
    if candidate.get("product_id"):
        result["provenance"] = export_provenance(
            conn, int(candidate["product_id"]))
    return result


def set_candidate_composition(conn: sqlite3.Connection, candidate_id: int,
                              composition: dict) -> dict:
    """Zapíše kompozici/úpravy a požadované druhy assetů kandidáta.

    composition může nést např. text_used, upscaler_used,
    required_asset_kinds a popis lokálních úprav. Font/upscaler/
    mockup se pak musí doložit přes add_asset_evidence.
    """
    if not isinstance(composition, dict):
        raise TypeError("composition musí být objekt.")
    try:
        encoded = json.dumps(composition, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("composition musí být JSON serializovatelná.") from exc
    candidate = _candidate(conn, candidate_id)
    conn.execute(
        "UPDATE generation_candidates SET composition_json = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (encoded, int(candidate_id)))
    conn.commit()
    if candidate.get("product_id"):
        export_provenance(conn, int(candidate["product_id"]))
    return {"candidate_id": int(candidate_id), "composition": composition}


def select_candidate(conn: sqlite3.Connection, candidate_id: int, *,
                     note: str, edits_note: str | None = None,
                     actor: str = "owner") -> dict:
    """Výběr kandidáta majitelem; bez pass kontrol výběr neprojde."""
    if actor != "owner":
        raise PermissionError("Kandidáta může vybrat jen majitel.")
    if not _clean(note):
        raise ValueError("Výběr kandidáta vyžaduje poznámku majitele.")
    candidate = _candidate(conn, candidate_id)
    if candidate["status"] == "deleted":
        raise ValueError("Smazaného kandidáta nelze vybrat.")
    checks = _normalize_checks(json.loads(candidate["checks_json"] or "{}"))
    failed = [key for key, value in checks.items() if value != "pass"]
    if failed:
        raise PermissionError(
            "Kandidáta nelze vybrat, kontroly nejsou pass: "
            + ", ".join(failed))
    decided_at = _now()
    if _has_batch_schema(conn):
        conn.execute(
            "UPDATE generation_candidates SET status = 'selected', "
            "selection_note = ?, edits_note = ?, selected_by = 'owner', "
            "selected_at = ?, decision_at = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (_clean(note), _clean(edits_note) or None, decided_at,
             decided_at, int(candidate_id)))
    else:
        conn.execute(
            "UPDATE generation_candidates SET status = 'selected', "
            "selection_note = ?, edits_note = ?, selected_by = 'owner', "
            "selected_at = ?, updated_at = datetime('now') WHERE id = ?",
            (_clean(note), _clean(edits_note) or None, decided_at,
             int(candidate_id)))
    batch_result = None
    if candidate.get("batch_id"):
        batch_result = _refresh_batch_status(
            conn, int(candidate["batch_id"]))
    conn.commit()
    result = {"candidate_id": int(candidate_id), "status": "selected",
              "selected_by": "owner", "selected_at": decided_at,
              "batch_id": candidate.get("batch_id")}
    if batch_result is not None:
        result["batch"] = batch_result
    if candidate.get("product_id"):
        result["provenance"] = export_provenance(
            conn, int(candidate["product_id"]))
    return result


def reject_candidate(conn: sqlite3.Connection, candidate_id: int, *,
                     reason: str, edits_note: str | None = None,
                     actor: str = "owner") -> dict:
    """Zamítnutí kandidáta majitelem s povinným důvodem."""
    if actor != "owner":
        raise PermissionError("Kandidáta může zamítnout jen majitel.")
    if not _clean(reason):
        raise ValueError("Zamítnutí kandidáta vyžaduje důvod.")
    candidate = _candidate(conn, candidate_id)
    if candidate["status"] == "deleted":
        raise ValueError("Smazaného kandidáta nelze zamítnout.")
    decided_at = _now()
    if _has_batch_schema(conn):
        conn.execute(
            "UPDATE generation_candidates SET status = 'rejected', "
            "selection_note = ?, edits_note = ?, selected_by = NULL, "
            "selected_at = NULL, decision_at = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (_clean(reason), _clean(edits_note) or None, decided_at,
             int(candidate_id)))
    else:
        conn.execute(
            "UPDATE generation_candidates SET status = 'rejected', "
            "selection_note = ?, edits_note = ?, selected_by = NULL, "
            "selected_at = NULL, updated_at = datetime('now') WHERE id = ?",
            (_clean(reason), _clean(edits_note) or None,
             int(candidate_id)))
    batch_result = None
    if candidate.get("batch_id"):
        batch_result = _refresh_batch_status(
            conn, int(candidate["batch_id"]))
    conn.commit()
    result = {"candidate_id": int(candidate_id), "status": "rejected",
              "decision_at": decided_at,
              "batch_id": candidate.get("batch_id")}
    if batch_result is not None:
        result["batch"] = batch_result
    if candidate.get("product_id"):
        result["provenance"] = export_provenance(
            conn, int(candidate["product_id"]))
    return result


def _parse_datetime(value) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = _clean(value)
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _format_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _normalized_roots(roots, product_folder=None) -> list[Path]:
    values = []
    if product_folder:
        values.append(product_folder)
    if roots:
        values.extend(roots)
    resolved = []
    for value in values:
        try:
            path = Path(value).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if path not in resolved:
            resolved.append(path)
    return resolved


def _path_in_roots(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _candidate_file_state(candidate: dict, product_folder=None,
                          allowed_roots=None,
                          verify_hash: bool = False) -> dict:
    resolved = publication.resolve_asset_path(
        candidate.get("file_path"), product_folder)
    roots = _normalized_roots(allowed_roots, product_folder)
    in_roots = bool(resolved and roots and _path_in_roots(resolved, roots))
    hash_matches = None
    if resolved and verify_hash:
        hash_matches = publication.sha256_file(resolved) == candidate.get(
            "sha256")
    return {
        "resolved_path": str(resolved) if resolved else None,
        "exists": resolved is not None,
        "in_allowed_roots": in_roots,
        "hash_matches": hash_matches,
        "actual_size_bytes": resolved.stat().st_size if resolved else None,
    }


def _retention_info(conn: sqlite3.Connection, candidate: dict, *,
                    now: datetime | None = None,
                    retention_days: int | None = None) -> dict:
    current = now or datetime.now(UTC)
    batch = None
    if candidate.get("batch_id") and _has_batch_schema(conn):
        batch = _batch(conn, int(candidate["batch_id"]))
    days = retention_days
    if days is None:
        days = int(batch["retention_days"]) if batch \
            else DEFAULT_RETENTION_DAYS
    days = _validate_int(days, "retention_days", 0, 365)
    status = str(candidate.get("status") or "")
    if status == "selected":
        return {"eligible": False, "retention_days": days,
                "retention_until": None,
                "reason": "vybraný kandidát se retenčně nemaže"}
    if status == "deleted":
        return {"eligible": False, "retention_days": days,
                "retention_until": None,
                "reason": "soubor už byl retenčně smazán"}
    if status == "rejected":
        start = _parse_datetime(candidate.get("decision_at")) \
            or _parse_datetime(candidate.get("updated_at")) \
            or _parse_datetime(candidate.get("created_at"))
        until = start + timedelta(days=days) if start else None
        return {"eligible": bool(until and current >= until),
                "retention_days": days,
                "retention_until": _format_datetime(until),
                "reason": "zamítnutý kandidát po uplynutí retence"
                if until and current >= until
                else "zamítnutý kandidát zatím běží retence"}
    if status != "pending":
        return {"eligible": False, "retention_days": days,
                "retention_until": None,
                "reason": f"neznámý stav kandidáta {status!r}"}
    selected_at = None
    if batch:
        selected_at = _parse_datetime(batch.get("selection_completed_at"))
        if selected_at is None:
            row = conn.execute(
                "SELECT MAX(selected_at) FROM generation_candidates "
                "WHERE batch_id = ? AND status = 'selected'",
                (int(batch["id"]),)).fetchone()
            selected_at = _parse_datetime(row[0]) if row else None
    elif candidate.get("product_id"):
        row = conn.execute(
            "SELECT MAX(selected_at) FROM generation_candidates "
            "WHERE product_id = ? AND status = 'selected'",
            (int(candidate["product_id"]),)).fetchone()
        selected_at = _parse_datetime(row[0]) if row else None
    if selected_at is None:
        return {"eligible": False, "retention_days": days,
                "retention_until": None,
                "reason": "čeká na výběr majitele"}
    created = _parse_datetime(candidate.get("created_at")) or selected_at
    start = max(created, selected_at)
    until = start + timedelta(days=days)
    return {"eligible": current >= until, "retention_days": days,
            "retention_until": _format_datetime(until),
            "reason": "nevybraný kandidát po výběru a uplynutí retence"
            if current >= until
            else "nevybraný kandidát zatím běží retence po výběru"}


def _public_candidate(conn: sqlite3.Connection, candidate: dict, *,
                      allowed_roots=None, verify_hash: bool = False,
                      now: datetime | None = None,
                      retention_days: int | None = None) -> dict:
    result = dict(candidate)
    try:
        result["checks"] = _normalize_checks(
            json.loads(candidate.get("checks_json") or "{}"))
    except (TypeError, ValueError):
        result["checks"] = _normalize_checks({})
    try:
        composition = json.loads(candidate.get("composition_json") or "{}")
    except ValueError:
        composition = {}
    result["composition"] = composition if isinstance(
        composition, dict) else {}
    product_folder = None
    if candidate.get("product_id"):
        product = _product(conn, int(candidate["product_id"]))
        product_folder = product.get("product_folder_path")
        result["product_sku"] = product.get("sku")
        result["product_name"] = product.get("name")
        result["product_folder_path"] = product_folder
    else:
        result["product_sku"] = None
        result["product_name"] = None
        result["product_folder_path"] = None
    if candidate.get("batch_id") and _has_batch_schema(conn):
        batch = _batch(conn, int(candidate["batch_id"]))
        result["batch_title"] = batch.get("title")
        result["batch_status"] = batch.get("status")
        result["batch_retention_days"] = batch.get("retention_days")
    else:
        result["batch_title"] = None
        result["batch_status"] = None
        result["batch_retention_days"] = None
    result["file"] = _candidate_file_state(
        candidate, product_folder, allowed_roots,
        verify_hash=verify_hash)
    result["retention"] = _retention_info(
        conn, candidate, now=now, retention_days=retention_days)
    return result


def list_generation_candidates(
        conn: sqlite3.Connection, *, product_id: int | None = None,
        batch_id: int | None = None, status: str | None = None,
        limit: int = 100, offset: int = 0, allowed_roots=None) -> dict:
    """Kandidáti pro GUI/MCP kontaktní list a lidský výběr (bod 126)."""
    _require_schema(conn)
    clean_status = _clean(status).lower() or None
    if clean_status and clean_status not in CANDIDATE_STATUSES:
        raise ValueError(
            "status kandidáta musí být "
            + ", ".join(sorted(CANDIDATE_STATUSES)) + ".")
    clean_limit = _validate_int(limit, "limit", 1, 200)
    clean_offset = _validate_int(offset, "offset", 0, 100_000)
    clauses = []
    params: list = []
    if product_id is not None:
        _product(conn, int(product_id))
        clauses.append("product_id = ?")
        params.append(int(product_id))
    if batch_id is not None:
        _batch(conn, int(batch_id))
        clauses.append("batch_id = ?")
        params.append(int(batch_id))
    if clean_status:
        clauses.append("status = ?")
        params.append(clean_status)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = int(conn.execute(
        "SELECT COUNT(*) FROM generation_candidates" + where,
        params).fetchone()[0])
    order = ("batch_id IS NULL, batch_id DESC, batch_position IS NULL, "
             "batch_position, id" if _has_batch_schema(conn) else "id")
    rows = conn.execute(
        "SELECT id FROM generation_candidates" + where
        + f" ORDER BY {order} LIMIT ? OFFSET ?",
        (*params, clean_limit, clean_offset)).fetchall()
    candidates = [
        _public_candidate(conn, _candidate(conn, int(row[0])),
                          allowed_roots=allowed_roots)
        for row in rows]
    return {"count": len(candidates), "total": total,
            "limit": clean_limit, "offset": clean_offset,
            "candidates": candidates}


def get_generation_candidate_detail(
        conn: sqlite3.Connection, candidate_id: int, *,
        allowed_roots=None) -> dict:
    """Detail kandidáta včetně ověření hashe souboru."""
    return _public_candidate(
        conn, _candidate(conn, int(candidate_id)),
        allowed_roots=allowed_roots, verify_hash=True)


def get_generation_batch_detail(
        conn: sqlite3.Connection, batch_id: int, *,
        allowed_roots=None) -> dict:
    """Detail dávky a všech jejích kandidátů pro kontaktní list."""
    batch = _public_batch(conn, _batch(conn, int(batch_id)))
    listed = list_generation_candidates(
        conn, batch_id=int(batch_id), limit=MAX_BATCH_CANDIDATES,
        allowed_roots=allowed_roots)
    batch["candidates"] = listed["candidates"]
    batch["retention"] = retention_preview(
        conn, batch_id=int(batch_id), allowed_roots=allowed_roots)
    return batch


def candidate_thumbnail_bytes(
        conn: sqlite3.Connection, candidate_id: int, *,
        max_side: int = 512, allowed_roots=None) -> bytes | None:
    """JPEG miniatura kandidáta; None při chybějícím/změněném souboru."""
    clean_max = _validate_int(max_side, "max_side", 32, 1024)
    candidate = _candidate(conn, int(candidate_id))
    if candidate["status"] == "deleted":
        return None
    product_folder = None
    if candidate.get("product_id"):
        product_folder = _product(
            conn, int(candidate["product_id"])).get("product_folder_path")
    state = _candidate_file_state(
        candidate, product_folder, allowed_roots, verify_hash=True)
    if not state["exists"] or not state["in_allowed_roots"] \
            or state["hash_matches"] is not True:
        return None
    try:
        with Image.open(state["resolved_path"]) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((clean_max, clean_max),
                            Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, "JPEG", quality=82)
            return buffer.getvalue()
    except (OSError, UnidentifiedImageError):
        return None


def _contact_candidates(conn: sqlite3.Connection, *, batch_id=None,
                        product_id=None, candidate_ids=None) -> tuple[
                            list[dict], dict]:
    sources = sum(value is not None for value in (
        batch_id, product_id, candidate_ids))
    if sources != 1:
        raise ValueError(
            "Kontaktní list vyžaduje právě jeden zdroj: batch_id, "
            "product_id nebo candidate_ids.")
    if batch_id is not None:
        batch = _batch(conn, int(batch_id))
        listed = list_generation_candidates(
            conn, batch_id=int(batch_id), limit=MAX_BATCH_CANDIDATES)
        return listed["candidates"], {
            "batch_id": int(batch_id), "product_id": batch["product_id"],
            "title": batch["title"],
            "product_folder_path": batch.get("product_folder_path")}
    if product_id is not None:
        product = _product(conn, int(product_id))
        listed = list_generation_candidates(
            conn, product_id=int(product_id), limit=MAX_BATCH_CANDIDATES)
        return listed["candidates"], {
            "batch_id": None, "product_id": int(product_id),
            "title": product.get("name") or f"Produkt {int(product_id)}",
            "product_folder_path": product.get("product_folder_path")}
    if not isinstance(candidate_ids, list) or not candidate_ids:
        raise ValueError("candidate_ids musí být neprázdný seznam.")
    if len(candidate_ids) > MAX_BATCH_CANDIDATES:
        raise ValueError(
            f"Kontaktní list má nejvýš {MAX_BATCH_CANDIDATES} kandidátů.")
    ids = []
    for value in candidate_ids:
        candidate_id = _validate_int(value, "candidate_id", 1, 10**12)
        if candidate_id in ids:
            raise ValueError("candidate_ids obsahuje duplicity.")
        ids.append(candidate_id)
    candidates = [get_generation_candidate_detail(conn, item)
                  for item in ids]
    product_ids = {item.get("product_id") for item in candidates}
    product_id_value = next(iter(product_ids)) \
        if len(product_ids) == 1 else None
    folder = candidates[0].get("product_folder_path") \
        if product_id_value else None
    return candidates, {"batch_id": None, "product_id": product_id_value,
                        "title": "Vybraní kandidáti",
                        "product_folder_path": folder}


def _contact_font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_contact_sheet_bytes(
        conn: sqlite3.Connection, *, batch_id: int | None = None,
        product_id: int | None = None,
        candidate_ids: list[int] | None = None, columns: int = 4,
        thumb_width: int = 320, allowed_roots=None) -> tuple[bytes, dict]:
    """Vykreslí kontaktní list kandidátů jako JPEG (bod 126)."""
    clean_columns = _validate_int(columns, "columns", 1, 6)
    clean_width = _validate_int(thumb_width, "thumb_width", 160, 480)
    candidates, context = _contact_candidates(
        conn, batch_id=batch_id, product_id=product_id,
        candidate_ids=candidate_ids)
    if not candidates:
        raise ValueError("Kontaktní list nemá žádné kandidáty.")
    thumb_height = round(clean_width * 1.5)
    label_height = 58
    gap = 14
    header_height = 52
    rows = math.ceil(len(candidates) / clean_columns)
    width = clean_columns * clean_width + (clean_columns + 1) * gap
    height = header_height + rows * (thumb_height + label_height) \
        + (rows + 1) * gap
    sheet = Image.new("RGB", (width, height), (246, 247, 249))
    draw = ImageDraw.Draw(sheet)
    title = _clean(context.get("title")) or "Kandidáti"
    draw.text((gap, 14), f"{title} · {len(candidates)} kandidátů",
              fill=(28, 33, 40), font=_contact_font(22))
    status_colors = {
        "pending": (154, 103, 0), "selected": (26, 127, 55),
        "rejected": (207, 34, 46), "deleted": (102, 112, 133)}
    missing = []
    for index, candidate in enumerate(candidates):
        row, column = divmod(index, clean_columns)
        x = gap + column * (clean_width + gap)
        y = header_height + gap + row * (
            thumb_height + label_height + gap)
        draw.rectangle(
            (x, y, x + clean_width, y + thumb_height + label_height),
            fill=(255, 255, 255), outline=(225, 228, 232), width=1)
        data = candidate_thumbnail_bytes(
            conn, int(candidate["id"]), max_side=max(clean_width,
                                                     thumb_height),
            allowed_roots=allowed_roots)
        if data:
            try:
                with Image.open(io.BytesIO(data)) as image:
                    fitted = ImageOps.fit(
                        image.convert("RGB"), (clean_width, thumb_height),
                        method=Image.Resampling.LANCZOS)
                sheet.paste(fitted, (x, y))
            except (OSError, UnidentifiedImageError):
                data = None
        if not data:
            missing.append(int(candidate["id"]))
            draw.rectangle((x, y, x + clean_width, y + thumb_height),
                           fill=(234, 236, 240))
            draw.text((x + 14, y + thumb_height // 2 - 10),
                      "soubor chybí / smazán", fill=(102, 112, 133),
                      font=_contact_font(18))
        status = str(candidate.get("status") or "pending")
        draw.rectangle((x, y + thumb_height, x + clean_width,
                        y + thumb_height + 6),
                       fill=status_colors.get(status, (102, 112, 133)))
        position = candidate.get("batch_position")
        label = f"#{position} · ID {candidate['id']}" if position \
            else f"ID {candidate['id']}"
        draw.text((x + 10, y + thumb_height + 12),
                  f"{label} · {status}", fill=(28, 33, 40),
                  font=_contact_font(17))
        checks = candidate.get("checks") or {}
        passed = sum(value == "pass" for value in checks.values())
        draw.text((x + 10, y + thumb_height + 34),
                  f"seed {candidate.get('seed')} · kontroly {passed}/4",
                  fill=(102, 112, 133), font=_contact_font(15))
    buffer = io.BytesIO()
    sheet.save(buffer, "JPEG", quality=88)
    metadata = {
        **context, "candidate_ids": [int(item["id"])
                                     for item in candidates],
        "missing_candidate_ids": missing, "columns": clean_columns,
        "width": width, "height": height,
        "media_type": "image/jpeg",
    }
    return buffer.getvalue(), metadata


def create_contact_sheet(
        conn: sqlite3.Connection, *, batch_id: int | None = None,
        product_id: int | None = None,
        candidate_ids: list[int] | None = None, columns: int = 4,
        thumb_width: int = 320, output_path: str | Path | None = None,
        allowed_roots=None) -> dict:
    """Uloží kontaktní list do 03_Metadata produktu (bod 126)."""
    data, metadata = render_contact_sheet_bytes(
        conn, batch_id=batch_id, product_id=product_id,
        candidate_ids=candidate_ids, columns=columns,
        thumb_width=thumb_width, allowed_roots=allowed_roots)
    if output_path:
        target = Path(output_path).expanduser()
        if not target.is_absolute():
            folder = metadata.get("product_folder_path")
            target = (Path(folder) / target) if folder else target.resolve()
    else:
        folder = metadata.get("product_folder_path")
        if not folder:
            raise ValueError(
                "Kontaktní list nemá složku produktu; zadej output_path.")
        suffix = f"batch-{metadata['batch_id']}" \
            if metadata.get("batch_id") else \
            f"product-{metadata.get('product_id')}"
        target = Path(folder) / "03_Metadata" / "contact-sheets" \
            / f"generation-{suffix}.jpg"
    target = target.resolve()
    roots = _normalized_roots(
        allowed_roots, metadata.get("product_folder_path"))
    if roots and not _path_in_roots(target, roots):
        raise ValueError("Cíl kontaktního listu je mimo povolené kořeny.")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".contact-sheet-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {**metadata, "path": str(target), "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def _retention_scope_candidates(
        conn: sqlite3.Connection, *, batch_id=None, product_id=None
) -> list[dict]:
    clauses = ["status IN ('pending', 'rejected')"]
    params: list = []
    if batch_id is not None:
        _batch(conn, int(batch_id))
        clauses.append("batch_id = ?")
        params.append(int(batch_id))
    if product_id is not None:
        _product(conn, int(product_id))
        clauses.append("product_id = ?")
        params.append(int(product_id))
    rows = conn.execute(
        "SELECT id FROM generation_candidates WHERE "
        + " AND ".join(clauses) + " ORDER BY id", params).fetchall()
    return [_candidate(conn, int(row[0])) for row in rows]


def retention_preview(
        conn: sqlite3.Connection, *, batch_id: int | None = None,
        product_id: int | None = None, retention_days: int | None = None,
        now: datetime | str | None = None, allowed_roots=None) -> dict:
    """Náhled retenčního úklidu bez mazání souborů (bod 126)."""
    _require_batch_schema(conn)
    current = _parse_datetime(now) if now is not None \
        else datetime.now(UTC)
    if current is None:
        raise ValueError("now musí být platný čas ISO 8601.")
    if retention_days is not None:
        retention_days = _validate_int(
            retention_days, "retention_days", 0, 365)
    items = []
    for candidate in _retention_scope_candidates(
            conn, batch_id=batch_id, product_id=product_id):
        public = _public_candidate(
            conn, candidate, allowed_roots=allowed_roots,
            verify_hash=True, now=current, retention_days=retention_days)
        blockers = []
        if public["retention"]["eligible"]:
            if public["file"]["exists"] \
                    and not public["file"]["in_allowed_roots"]:
                blockers.append("soubor je mimo povolené kořeny")
            if public["file"]["exists"] \
                    and public["file"]["hash_matches"] is not True:
                blockers.append("SHA-256 souboru nesedí s evidencí")
        public["cleanup_blockers"] = blockers
        public["cleanup_ready"] = bool(
            public["retention"]["eligible"] and not blockers)
        items.append(public)
    ready = [item for item in items if item["cleanup_ready"]]
    return {
        "batch_id": int(batch_id) if batch_id is not None else None,
        "product_id": int(product_id) if product_id is not None else None,
        "checked_at": _format_datetime(current),
        "candidate_count": len(items),
        "eligible_count": sum(
            bool(item["retention"]["eligible"]) for item in items),
        "ready_count": len(ready),
        "ready_bytes": sum(
            int(item["file"].get("actual_size_bytes") or 0)
            for item in ready),
        "blocked_count": sum(bool(item["cleanup_blockers"])
                             for item in items),
        "items": items,
    }


def cleanup_retention(
        conn: sqlite3.Connection, *, batch_id: int | None = None,
        product_id: int | None = None, retention_days: int | None = None,
        now: datetime | str | None = None, allowed_roots=None,
        dry_run: bool = True, actor: str = "owner") -> dict:
    """Smaže jen retenčně způsobilé nevybrané soubory (bod 126).

    Metadata, prompt, seed, kontroly, rozhodnutí a SHA-256 zůstávají
    v DB i provenance.json. Vybraný kandidát, soubor mimo povolené
    kořeny a soubor se změněným hashem se nikdy nemaže.
    """
    preview = retention_preview(
        conn, batch_id=batch_id, product_id=product_id,
        retention_days=retention_days, now=now,
        allowed_roots=allowed_roots)
    if dry_run:
        return {**preview, "dry_run": True, "deleted": [],
                "deleted_count": 0, "deleted_bytes": 0}
    if actor != "owner":
        raise PermissionError(
            "Retenční smazání souborů vyžaduje potvrzení majitele.")
    deleted = []
    skipped = []
    affected_products = set()
    affected_batches = set()
    for item in preview["items"]:
        if not item["cleanup_ready"]:
            continue
        candidate = _candidate(conn, int(item["id"]))
        # Znovu ověřit těsně před smazáním; náhled mohl zastarat.
        current = _public_candidate(
            conn, candidate, allowed_roots=allowed_roots,
            verify_hash=True,
            now=_parse_datetime(preview["checked_at"]),
            retention_days=retention_days)
        if not current["retention"]["eligible"] \
                or (current["file"]["exists"] and (
                    not current["file"]["in_allowed_roots"]
                    or current["file"]["hash_matches"] is not True)):
            skipped.append({"candidate_id": int(item["id"]),
                            "reason": "stav se od náhledu změnil"})
            continue
        path = current["file"]["resolved_path"]
        size = int(current["file"].get("actual_size_bytes") or 0)
        try:
            if path:
                Path(path).unlink()
        except OSError as exc:
            skipped.append({"candidate_id": int(item["id"]),
                            "reason": f"soubor nelze smazat: {exc}"})
            continue
        deleted_at = _now()
        reason = "retention_missing_file" if not path \
            else "retention_expired_unselected"
        conn.execute(
            "UPDATE generation_candidates SET status = 'deleted', "
            "deleted_at = ?, deletion_reason = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (deleted_at, reason, int(item["id"])))
        conn.commit()
        deleted.append({"candidate_id": int(item["id"]),
                        "batch_id": candidate.get("batch_id"),
                        "product_id": candidate.get("product_id"),
                        "file_path": candidate.get("file_path"),
                        "sha256": candidate.get("sha256"),
                        "size_bytes": size, "deleted_at": deleted_at,
                        "deletion_reason": reason})
        if candidate.get("product_id"):
            affected_products.add(int(candidate["product_id"]))
        if candidate.get("batch_id"):
            affected_batches.add(int(candidate["batch_id"]))
    batch_clauses = ["status <> 'closed'"]
    batch_params: list = []
    if batch_id is not None:
        batch_clauses.append("id = ?")
        batch_params.append(int(batch_id))
    if product_id is not None:
        batch_clauses.append("product_id = ?")
        batch_params.append(int(product_id))
    scoped_batches = {int(row[0]) for row in conn.execute(
        "SELECT id FROM generation_batches WHERE "
        + " AND ".join(batch_clauses), batch_params)}
    for affected_batch in affected_batches | scoped_batches:
        refreshed = _refresh_batch_status(conn, affected_batch)
        if refreshed["counts"]["total"] and not (
                refreshed["counts"]["pending"]
                or refreshed["counts"]["rejected"]):
            conn.execute(
                "UPDATE generation_batches SET status = 'closed', "
                "closed_at = ?, updated_at = datetime('now') WHERE id = ?",
                (_now(), affected_batch))
    conn.commit()
    provenance = {}
    for affected_product in sorted(affected_products):
        product = _product(conn, affected_product)
        if product.get("product_folder_path"):
            provenance[str(affected_product)] = export_provenance(
                conn, affected_product)
    return {**preview, "dry_run": False, "deleted": deleted,
            "deleted_count": len(deleted),
            "deleted_bytes": sum(item["size_bytes"] for item in deleted),
            "skipped": skipped, "provenance": provenance}


def _provenance_path(product: dict, path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    folder = _clean(product.get("product_folder_path"))
    if not folder:
        raise ValueError(
            "Produkt nemá složku; provenance.json nelze uložit do "
            "03_Metadata.")
    return Path(folder) / "03_Metadata" / "provenance.json"


def _selected_candidates(conn: sqlite3.Connection,
                         product_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id FROM generation_candidates WHERE product_id = ? "
        "AND status = 'selected' ORDER BY id", (int(product_id),)).fetchall()
    return [_candidate(conn, int(row[0])) for row in rows]


def _sync_generated_image_licenses(conn: sqlite3.Connection, product: dict,
                                   proof_path: Path) -> list[int]:
    product_id = int(product["id"])
    final_details = publication.final_asset_details(
        conn, product_id, product.get("product_folder_path"))
    final_paths = [item["path"] for item in final_details]
    final_hashes = [item["sha256"] for item in final_details
                    if item["sha256"]]
    evidence_ids = []
    for candidate in _selected_candidates(conn, product_id):
        checks = _normalize_checks(
            json.loads(candidate["checks_json"] or "{}"))
        restrictions = (
            f"model={candidate['model_id']}; seed={candidate['seed']}; "
            f"prompt={candidate['submitted_prompt']}; "
            f"vygenerováno={candidate['generated_at']}; "
            f"podmínky={candidate['provider_terms_url']}; "
            f"kontroly={json.dumps(checks, ensure_ascii=False)}; "
            f"výběr majitele={candidate.get('selected_at')}")
        evidence_ids.append(product_types.add_license_evidence(
            conn, product_id,
            source="Cloudflare Workers AI",
            author=candidate["model_id"],
            license_name=(
                f"{candidate['license_name']}; model "
                f"{candidate['model_id']}"),
            proof_path=str(proof_path),
            allowed_use="prodej digitálního wall-art produktu",
            restrictions=restrictions,
            covered_assets=[candidate["file_path"], *final_paths],
            covered_sha256=[candidate["sha256"], *final_hashes],
            asset_kind="generated_image",
            license_url=candidate["license_url"],
            verified_on=candidate["terms_verified_on"],
            evidence_key=f"generation:candidate:{candidate['id']}:image",
            generation_run_id=int(candidate["run_id"]),
            generation_candidate_id=int(candidate["id"])))
    return evidence_ids


def add_asset_evidence(conn: sqlite3.Connection, product_id: int, *,
                       asset_kind: str, source: str, license_name: str,
                       proof_path: str, allowed_use: str,
                       covered_assets, covered_sha256=None,
                       author: str | None = None,
                       restrictions: str | None = None,
                       license_url: str | None = None,
                       verified_on: str | None = None,
                       evidence_key: str | None = None,
                       generation_candidate_id: int | None = None) -> dict:
    """Doloží font/upscaler/mockup/jiný asset včetně hashů.

    proof_path musí existovat. Když covered_sha256 chybí, spočítá se
    z existujících covered_assets; neexistující asset evidenci
    odmítne, aby se licence nevázala na vymyšlený soubor.
    """
    product = _product(conn, product_id)
    kind = _clean(asset_kind).lower()
    if kind not in ASSET_KINDS:
        raise ValueError(
            f"asset_kind musí být jeden z {sorted(ASSET_KINDS)}.")
    proof = publication.resolve_asset_path(
        proof_path, product.get("product_folder_path"))
    if proof is None:
        raise ValueError(f"Doklad licence neexistuje: {proof_path}")
    assets = publication.parse_covered_assets(covered_assets)
    if not assets:
        raise ValueError("covered_assets musí uvádět konkrétní soubory.")
    hashes = publication.parse_covered_sha256(covered_sha256)
    if not hashes:
        for asset in assets:
            resolved = publication.resolve_asset_path(
                asset, product.get("product_folder_path"))
            if resolved is None:
                raise ValueError(
                    f"Krytý asset neexistuje, hash nelze spočítat: {asset}")
            hashes.append(publication.sha256_file(resolved))
    if not _clean(evidence_key):
        key_material = json.dumps({
            "product_id": int(product_id), "kind": kind, "source": source,
            "license": license_name, "proof": str(proof),
            "assets": assets,
        }, ensure_ascii=False, sort_keys=True)
        evidence_key = "asset:" + hashlib.sha256(
            key_material.encode("utf-8")).hexdigest()
    candidate_run_id = None
    if generation_candidate_id is not None:
        candidate_run_id = int(_candidate(
            conn, int(generation_candidate_id))["run_id"])
    evidence_id = product_types.add_license_evidence(
        conn, int(product_id), source=source, author=author,
        license_name=license_name, proof_path=str(proof),
        allowed_use=allowed_use, restrictions=restrictions,
        covered_assets=assets, covered_sha256=hashes,
        asset_kind=kind, license_url=license_url,
        verified_on=verified_on, evidence_key=_clean(evidence_key),
        generation_run_id=candidate_run_id,
        generation_candidate_id=generation_candidate_id)
    result = {"evidence_id": evidence_id, "product_id": int(product_id),
              "asset_kind": kind, "covered_sha256": hashes}
    if product.get("product_folder_path"):
        result["provenance"] = export_provenance(conn, int(product_id))
    return result


def _license_records(conn: sqlite3.Connection, product_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM licenses_assets WHERE product_id = ? ORDER BY id",
        (int(product_id),)).fetchall()
    records = []
    for row in rows:
        item = dict(row)
        item["covered_assets"] = publication.parse_covered_assets(
            item.get("covered_assets"))
        item["covered_sha256"] = publication.parse_covered_sha256(
            item.get("covered_sha256"))
        records.append(item)
    return records


def build_provenance(conn: sqlite3.Connection, product_id: int) -> dict:
    """Sestaví provenance dokument produktu z DB a aktuálních souborů."""
    product = _product(conn, product_id)
    candidate_rows = conn.execute(
        "SELECT id FROM generation_candidates WHERE product_id = ? "
        "ORDER BY id", (int(product_id),)).fetchall()
    candidates = []
    runs = {}
    for row in candidate_rows:
        candidate = _candidate(conn, int(row[0]))
        runs[int(candidate["run_id"])] = {
            "run_id": int(candidate["run_id"]),
            "provider": candidate["provider"],
            "provider_id": candidate["provider_id"],
            "model": candidate["model_id"],
            "registry_version": candidate["registry_version"],
            "license": candidate["license_name"],
            "license_url": candidate["license_url"],
            "model_card_url": candidate["model_card_url"],
            "provider_terms_url": candidate["provider_terms_url"],
            "provider_data_usage_url":
                candidate["provider_data_usage_url"],
            "terms_verified_on": candidate["terms_verified_on"],
            "original_prompt": candidate["original_prompt"],
            "submitted_prompt": candidate["submitted_prompt"],
            "negative_prompt": candidate["negative_prompt"],
            "seed": candidate["seed"],
            "guidance": candidate["guidance"],
            "steps": candidate["steps"],
            "width": candidate["requested_width"],
            "height": candidate["requested_height"],
            "estimated_neurons": candidate["estimated_neurons"],
            "actual_neurons": candidate["actual_neurons"],
            "status": candidate["run_status"],
            "generated_at": candidate["generated_at"],
            "batch_id": candidate.get("run_batch_id"),
            "batch_position": candidate.get("run_batch_position"),
        }
        candidates.append({
            "candidate_id": int(candidate["id"]),
            "run_id": int(candidate["run_id"]),
            "file_path": candidate["file_path"],
            "sha256": candidate["sha256"],
            "image_format": candidate["image_format"],
            "width": candidate["width"],
            "height": candidate["height"],
            "size_bytes": candidate["size_bytes"],
            "status": candidate["status"],
            "checks": _normalize_checks(
                json.loads(candidate["checks_json"] or "{}")),
            "selection_note": candidate["selection_note"],
            "edits_note": candidate["edits_note"],
            "selected_by": candidate["selected_by"],
            "selected_at": candidate["selected_at"],
            "batch_id": candidate.get("batch_id"),
            "batch_position": candidate.get("batch_position"),
            "checks_by": candidate.get("checks_by"),
            "checks_at": candidate.get("checks_at"),
            "decision_at": candidate.get("decision_at"),
            "deleted_at": candidate.get("deleted_at"),
            "deletion_reason": candidate.get("deletion_reason"),
            "composition": json.loads(
                candidate["composition_json"] or "{}"),
        })
    final_details = publication.final_asset_details(
        conn, int(product_id), product.get("product_folder_path"))
    marketing_rows = conn.execute(
        "SELECT path, file_name, size_bytes, sha256 FROM product_files "
        "WHERE product_id = ? AND file_type = 'marketing' ORDER BY path",
        (int(product_id),)).fetchall() \
        if "sha256" in {row[1] for row in conn.execute(
            "PRAGMA table_info(product_files)")} else []
    marketing = []
    for path, file_name, size_bytes, stored_sha in marketing_rows:
        resolved = publication.resolve_asset_path(
            path, product.get("product_folder_path"))
        marketing.append({
            "path": path, "file_name": file_name,
            "size_bytes": resolved.stat().st_size if resolved else size_bytes,
            "sha256": (publication.sha256_file(resolved)
                       if resolved else stored_sha),
            "exists": resolved is not None,
        })
    batches = []
    if _has_batch_schema(conn):
        for row in conn.execute(
                "SELECT id FROM generation_batches WHERE product_id = ? "
                "ORDER BY id", (int(product_id),)):
            batch = _public_batch(conn, _batch(conn, int(row[0])))
            batches.append({
                key: batch.get(key) for key in (
                    "id", "product_id", "title", "theme",
                    "original_prompt", "submitted_prompt",
                    "negative_prompt", "requested_count",
                    "retention_days", "status", "created_by",
                    "selection_completed_at", "closed_at", "created_at",
                    "updated_at", "counts", "selected_candidate_ids")})
    return {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "exported_at": _now(),
        "product": {
            "product_id": int(product["id"]),
            "sku": product.get("sku"),
            "name": product.get("name"),
            "evidence_profile": product.get("evidence_profile"),
            "product_folder_path": product.get("product_folder_path"),
        },
        "ai_disclosure": AI_DISCLOSURE,
        "generation_batches": batches,
        "generation_runs": [runs[key] for key in sorted(runs)],
        "candidates": candidates,
        "final_files": final_details,
        "marketing_files": marketing,
        "licenses": _license_records(conn, int(product_id)),
    }


def export_provenance(conn: sqlite3.Connection, product_id: int,
                      path: str | Path | None = None) -> dict:
    """Synchronizuje automatické licence a atomicky zapíše provenance.json."""
    product = _product(conn, product_id)
    target = _provenance_path(product, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    evidence_ids = _sync_generated_image_licenses(conn, product, target)
    document = build_provenance(conn, int(product_id))
    encoded = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".provenance-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {"path": str(target),
            "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            "license_evidence_ids": evidence_ids}


def _required_asset_kinds(selected: list[dict], conn: sqlite3.Connection,
                          product_id: int) -> set[str]:
    required = {"generated_image"}
    for candidate in selected:
        try:
            composition = json.loads(candidate["composition_json"] or "{}")
        except ValueError:
            composition = {}
        for kind in composition.get("required_asset_kinds") or []:
            if _clean(kind).lower() in ASSET_KINDS:
                required.add(_clean(kind).lower())
        if composition.get("text_used"):
            required.add("font")
        if composition.get("upscaler_used"):
            required.add("upscaler")
        if composition.get("mockups_used"):
            required.add("mockup")
    marketing = conn.execute(
        "SELECT 1 FROM product_files WHERE product_id = ? "
        "AND file_type = 'marketing' LIMIT 1",
        (int(product_id),)).fetchone()
    if marketing:
        required.add("mockup")
    return required


def _disclosure_ok(description) -> bool:
    normalized = " ".join(_clean(description).lower().split())
    return " ".join(AI_DISCLOSURE.lower().split()) in normalized


def generation_evidence_status(
        conn: sqlite3.Connection, product_id: int, *,
        listing_id: int | None = None,
        description: str | None = None) -> dict:
    """Úplnost původu přímého generování pro draft/publikaci.

    Legacy produkt bez vazby na generování vrací required=False a
    complete=True; jeho licenci dál posuzuje license_evidence_status.
    """
    product = _product(conn, product_id)
    required = publication.direct_generation_required(conn, int(product_id))
    license_status = publication.license_evidence_status(
        conn, int(product_id))
    if not required:
        return {"required": False, "complete": True, "blockers": [],
                "product_id": int(product_id),
                "license": license_status,
                "ai_disclosure": AI_DISCLOSURE}
    blockers: list[str] = []
    selected = _selected_candidates(conn, int(product_id))
    if not selected:
        blockers.append(
            "chybí kandidát vybraný majitelem (generation_candidates "
            "status=selected)")
    for candidate in selected:
        try:
            spec = require_allowed_model(
                candidate["model_id"], provider=candidate["provider_id"])
        except ValueError as exc:
            blockers.append(str(exc))
            continue
        if candidate["license_name"] != spec.license_name \
                or candidate["license_url"] != spec.license_url \
                or candidate["provider_terms_url"] != spec.provider_terms_url:
            blockers.append(
                f"kandidát {candidate['id']}: licence/podmínky nesedí "
                "s registrem modelu")
        if candidate["run_status"] != "succeeded":
            blockers.append(
                f"kandidát {candidate['id']}: běh generování není succeeded")
        if candidate.get("selected_by") != "owner" \
                or not candidate.get("selected_at") \
                or not _clean(candidate.get("selection_note")):
            blockers.append(
                f"kandidát {candidate['id']}: chybí evidovaný výběr majitele")
        checks = _normalize_checks(
            json.loads(candidate["checks_json"] or "{}"))
        failed = [key for key, value in checks.items() if value != "pass"]
        if failed:
            blockers.append(
                f"kandidát {candidate['id']}: kontroly nejsou pass: "
                + ", ".join(failed))
        resolved = publication.resolve_asset_path(
            candidate["file_path"], product.get("product_folder_path"))
        if resolved is None:
            blockers.append(
                f"kandidát {candidate['id']}: soubor chybí na disku: "
                f"{candidate['file_path']}")
        elif publication.sha256_file(resolved) != candidate["sha256"]:
            blockers.append(
                f"kandidát {candidate['id']}: SHA-256 souboru se liší "
                "od evidence")
    if not license_status["complete"]:
        detail = "; ".join(license_status["problems"]) or (
            "chybí: " + ", ".join(license_status["missing"]))
        blockers.append(f"licenční evidence není úplná ({detail})")
    required_kinds = _required_asset_kinds(
        selected, conn, int(product_id))
    valid_kinds = set(license_status.get("valid_asset_kinds") or [])
    missing_kinds = sorted(required_kinds - valid_kinds)
    if missing_kinds:
        blockers.append(
            "chybí platná licenční evidence assetů: "
            + ", ".join(missing_kinds))
    # Bod 127: nestačí existence záznamu druhu assetu. Font a
    # upscaler musí krýt SHA-256 finálních souborů, mockup evidence
    # SHA-256 marketingových souborů; jinak by změna finálního
    # souboru po evidenci prošla bránou.
    valid_asset_hashes = {
        kind: set(hashes) for kind, hashes in (
            license_status.get("valid_asset_hashes") or {}).items()}
    final_hash_set = set(license_status.get("final_hashes") or [])
    marketing_hash_set = set(
        license_status.get("marketing_hashes") or [])
    for kind in sorted(required_kinds - {"generated_image"}):
        target_hashes = (
            marketing_hash_set if kind == "mockup" else final_hash_set)
        if kind == "mockup" and not marketing_hash_set:
            blockers.append(
                "mockupy jsou požadované, ale chybí evidované "
                "marketingové soubory s SHA-256")
            continue
        uncovered_kind_hashes = sorted(
            target_hashes - valid_asset_hashes.get(kind, set()))
        if uncovered_kind_hashes:
            label = ("marketingových" if kind == "mockup"
                     else "finálních")
            blockers.append(
                f"licenční evidence {kind} nekryje SHA-256 {label} "
                "souborů: " + ", ".join(uncovered_kind_hashes))

    provenance_path = None
    provenance = None
    try:
        provenance_path = _provenance_path(product)
    except ValueError as exc:
        blockers.append(str(exc))
    if provenance_path is not None:
        if not provenance_path.is_file():
            blockers.append(
                f"chybí provenance.json: {provenance_path}")
        else:
            try:
                provenance = json.loads(
                    provenance_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                blockers.append(
                    f"provenance.json nelze přečíst: {provenance_path}")
    if isinstance(provenance, dict):
        if provenance.get("schema_version") != PROVENANCE_SCHEMA_VERSION:
            blockers.append("provenance.json má nepodporovanou verzi schématu")
        prov_product = provenance.get("product") or {}
        if prov_product.get("product_id") != int(product_id) \
                or prov_product.get("sku") != product.get("sku"):
            blockers.append("provenance.json patří jinému produktu")
        if provenance.get("ai_disclosure") != AI_DISCLOSURE:
            blockers.append("provenance.json nemá povinné AI disclosure")
        prov_candidates = {
            item.get("candidate_id"): item
            for item in provenance.get("candidates") or []
            if isinstance(item, dict)}
        for candidate in selected:
            item = prov_candidates.get(int(candidate["id"]))
            if not item or item.get("status") != "selected" \
                    or item.get("sha256") != candidate["sha256"]:
                blockers.append(
                    f"provenance.json nekryje vybraného kandidáta "
                    f"{candidate['id']}")
        prov_final_hashes = {
            item.get("sha256")
            for item in provenance.get("final_files") or []
            if isinstance(item, dict) and item.get("sha256")}
        current_final_hashes = set(license_status.get("final_hashes") or [])
        if prov_final_hashes != current_final_hashes:
            blockers.append(
                "provenance.json nekryje aktuální SHA-256 finálních "
                "souborů; exportuj ho znovu po výrobě finálních souborů")
        prov_marketing_hashes = {
            item.get("sha256")
            for item in provenance.get("marketing_files") or []
            if isinstance(item, dict) and item.get("sha256")}
        if prov_marketing_hashes != marketing_hash_set:
            blockers.append(
                "provenance.json nekryje aktuální SHA-256 "
                "marketingových/mockup souborů; exportuj ho znovu "
                "po výrobě mockupů")

    descriptions = []
    if description is not None:
        descriptions.append(description)
    if listing_id is not None:
        row = conn.execute(
            "SELECT description FROM listings WHERE id = ?",
            (int(listing_id),)).fetchone()
        if row:
            descriptions.append(row[0])
    elif description is None:
        descriptions.extend(
            row[0] for row in conn.execute(
                "SELECT description FROM listings WHERE product_id = ?",
                (int(product_id),)).fetchall())
    if descriptions and not any(_disclosure_ok(item) for item in descriptions):
        blockers.append(
            "popis listingu nemá povinné AI disclosure: " + AI_DISCLOSURE)
    return {
        "required": True,
        "complete": not blockers,
        "blockers": blockers,
        "product_id": int(product_id),
        "selected_candidate_ids": [int(item["id"]) for item in selected],
        "required_asset_kinds": sorted(required_kinds),
        "valid_asset_kinds": sorted(valid_kinds),
        "provenance_path": str(provenance_path) if provenance_path else None,
        "ai_disclosure": AI_DISCLOSURE,
        "license": license_status,
    }


def publishable_draft_blockers(conn: sqlite3.Connection, product_id: int, *,
                               description: str | None = None) -> list[str]:
    """Blokery publikovatelného draftu přímého generování.

    Legacy produkt vrací prázdný seznam: bod 125 nemění explicitně
    objednaný draft legacy produktu, publikace dál vyžaduje licenci.
    """
    status = generation_evidence_status(
        conn, int(product_id), description=description)
    return list(status["blockers"]) if status["required"] else []

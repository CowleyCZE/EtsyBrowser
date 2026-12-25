"""Vizuální QC kandidátů obrázků (bod 140).

Modul hodnotí kandidátský obrázek před výběrem majitelem: rozměry,
ostrost (variance Laplacianu), kontrast/jas, prázdný/černý výstup,
heuristiky artefaktů (blokovost, extrémní komprese), čitelnost
v malém náhledu, perceptuální hash a podobnost/duplicity vůči
referencím a — pokud je k dispozici binárka ``tesseract`` — OCR text
včetně confidence.

Zásady (fail-closed):

* Bez OCR (chybí tesseract, timeout, chyba běhu) je kontrola textu
  i vodoznaku ``unknown`` a modul nikdy netvrdí ``pass``. Celkový
  status pak nemůže být ``pass``, pokud volající výslovně nenastaví
  ``require_ocr=False`` (i tehdy zůstává textová kontrola
  ``unknown``, jen neblokuje celek).
* Seznam zakázaných značek/postav dodává volající (politika obchodu)
  přes ``forbidden_terms``. Modul žádný právní seznam nevymýšlí;
  bez dodaného seznamu je kontrola ``unknown``/neaplikovatelná,
  nikoli ``pass``.
* Heuristiky artefaktů a textu jsou opatrné: samy o sobě vedou
  nejvýš na ``warn`` (legitimní mřížka/text na posteru nesmí
  automaticky selhat). ``fail`` dávají jen tvrdé nálezy: nečitelný
  soubor, prázdný/černý obraz, zakázaný termín, duplicita reference,
  příliš malé rozměry.

Závislosti: jen Pillow (už v requirements). NumPy se použije, pokud
je dostupné, jinak vlastní výpočet nad pixely. Tesseract se hledá
přes ``shutil.which`` a volá se subprocessem bez shellu s timeoutem;
runner je injektovatelný (``ocr_runner``), aby šel v testech mockovat.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

try:  # NumPy je v requirements, ale modul musí fungovat i bez něj.
    import numpy as _np
except ImportError:  # pragma: no cover - prostředí bez numpy
    _np = None

try:
    import PIL

    _PILLOW_VERSION: str | None = PIL.__version__
except ImportError:  # pragma: no cover - Pillow je tvrdá závislost
    _PILLOW_VERSION = None

SCHEMA_VERSION = 1

STATUSES = ("pass", "warn", "fail", "unknown")

# Prahy heuristik (dokumentované, konzervativní; viz docstring modulu).
_MIN_DIMENSION_FAIL = 128       # kratší strana pod tímto = fail
_MIN_DIMENSION_WARN = 512       # kratší strana pod tímto = warn
_BLANK_STDDEV = 2.0             # kontrast pod tímto = prázdný obraz
_DOMINANT_FRACTION = 0.995      # podíl nejčastější hodnoty = prázdný
_NEAR_BLACK_MEAN = 8.0
_NEAR_WHITE_MEAN = 247.0
_SHARPNESS_WARN = 100.0         # variance Laplacianu pod tímto = warn
_SHARPNESS_STRONG_WARN = 25.0
_CONTRAST_WARN = 18.0           # stddev šedé pod tímto = warn
_CONTRAST_STRONG_WARN = 8.0
_THUMBNAIL_CONTRAST_WARN = 12.0
_BLOCKINESS_WARN_RATIO = 1.8    # hranice 8px bloků vs. vnitřek
_BYTES_PER_PIXEL_WARN = 0.05    # jen pro JPEG (extrémní komprese)
_DUPLICATE_FAIL_DISTANCE = 5    # Hamming z 64 bitů
_DEFAULT_DUPLICATE_THRESHOLD = 10
_OCR_DEFAULT_TIMEOUT = 15.0
_TESSERACT_VERSION_TIMEOUT = 5.0
_SHARPNESS_MAX_DIM = 768        # downscale pro srovnatelnou ostrost
_ARTIFACT_CROP = 512            # středový výřez pro blokovost

SUPPORTED_CHECKS = (
    "dimensions",
    "blank",
    "sharpness",
    "contrast",
    "brightness",
    "artifacts",
    "thumbnail",
    "text",
    "watermark",
    "forbidden_terms",
    "similarity",
)

__all__ = [
    "SCHEMA_VERSION",
    "SUPPORTED_CHECKS",
    "analyze_image",
    "diagnostics",
    "find_duplicates",
    "hamming_distance",
    "perceptual_hash",
    "provenance_payload",
    "rank_candidates",
    "similarity_to_references",
]


# ---------------------------------------------------------------------------
# Diagnostika prostředí
# ---------------------------------------------------------------------------

def _tesseract_version(binary: str, version_runner: Callable | None) -> str | None:
    """Verze tesseractu bezpečně: bez shellu, s timeoutem, chyby = None."""
    try:
        if version_runner is not None:
            output = version_runner([binary, "--version"],
                                    _TESSERACT_VERSION_TIMEOUT)
            text = output if isinstance(output, str) else str(output or "")
        else:
            completed = subprocess.run(
                [binary, "--version"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=_TESSERACT_VERSION_TIMEOUT,
                check=False,
            )
            text = completed.stdout or completed.stderr or ""
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    first_line = text.strip().splitlines()[0].strip() if text.strip() else ""
    return first_line or None


def diagnostics(*, version_runner: Callable | None = None) -> dict[str, Any]:
    """Dostupnost Pillow/NumPy/tesseractu a seznam podporovaných kontrol.

    ``version_runner(cmd, timeout) -> str`` lze injektovat v testech;
    výchozí běh je subprocess bez shellu s timeoutem. Když tesseract
    chybí, OCR kontroly (text, vodoznak, zakázané termíny v obraze)
    jsou ``unknown`` — nikdy ``pass``.
    """
    binary = shutil.which("tesseract")
    return {
        "schema_version": SCHEMA_VERSION,
        "pillow": {
            "available": _PILLOW_VERSION is not None,
            "version": _PILLOW_VERSION,
        },
        "numpy": {
            "available": _np is not None,
            "version": getattr(_np, "__version__", None),
        },
        "tesseract": {
            "available": binary is not None,
            "path": binary,
            "version": _tesseract_version(binary, version_runner)
            if binary else None,
        },
        "ocr": {
            "available": binary is not None,
            "engine": "tesseract" if binary else None,
            "status": "available" if binary else "unknown",
            "note": None if binary else (
                "Binárka tesseract nenalezena (shutil.which); kontroly "
                "textu a vodoznaku budou unknown, ne pass."
            ),
        },
        "supported_checks": list(SUPPORTED_CHECKS),
    }


# ---------------------------------------------------------------------------
# Perceptuální hash, vzdálenost, duplicity
# ---------------------------------------------------------------------------

def _load_image(source: Any) -> Image.Image:
    """Otevře obrázek z cesty / PIL Image; alfa se složí na bílou."""
    if isinstance(source, Image.Image):
        image = ImageOps.exif_transpose(source).copy()
    else:
        with Image.open(Path(source)) as opened:
            image = ImageOps.exif_transpose(opened).copy()
    if image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, rgba).convert("RGB")
    elif image.mode != "RGB":
        image = image.convert("RGB")
    return image


def _pixel_list(image: Image.Image) -> list:
    """Pixely jako seznam (Pillow 13+ preferuje get_flattened_data)."""
    getter = getattr(image, "get_flattened_data", None) or image.getdata
    return list(getter())


def perceptual_hash(
    image_or_path: Any,
    *,
    method: str = "dhash",
    hash_size: int = 8,
) -> str:
    """Perceptuální hash jako hex řetězec (výchozí dHash, 64 bitů).

    ``method="dhash"`` porovnává sousední pixely v řádku (odolný vůči
    jasu/kontrastu), ``method="ahash"`` porovnává s průměrem. Vstup je
    cesta nebo PIL Image. Stejný ``hash_size`` je nutný pro srovnání.
    """
    if method not in ("dhash", "ahash"):
        raise ValueError(f"Neznámá metoda hashe: {method!r} (dhash/ahash).")
    if hash_size < 2:
        raise ValueError("hash_size musí být alespoň 2.")
    image = _load_image(image_or_path).convert("L")
    if method == "dhash":
        small = image.resize((hash_size + 1, hash_size), Image.LANCZOS)
        pixels = _pixel_list(small)
        bits = []
        for row in range(hash_size):
            offset = row * (hash_size + 1)
            for col in range(hash_size):
                bits.append(pixels[offset + col] > pixels[offset + col + 1])
    else:
        small = image.resize((hash_size, hash_size), Image.LANCZOS)
        pixels = _pixel_list(small)
        mean = sum(pixels) / len(pixels)
        bits = [pixel > mean for pixel in pixels]
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return format(value, f"0{len(bits) // 4}x")


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Hammingova vzdálenost dvou hex hashů stejné délky."""
    a, b = str(hash_a).strip().lower(), str(hash_b).strip().lower()
    if len(a) != len(b):
        raise ValueError(
            f"Hashe mají různou délku ({len(a)} vs {len(b)}); "
            "srovnávat lze jen hashe stejné metody a hash_size."
        )
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except ValueError as exc:
        raise ValueError(f"Neplatný hex hash: {hash_a!r} / {hash_b!r}.") from exc


def _candidate_id(item: Any, index: int) -> Any:
    if isinstance(item, Mapping):
        for key in ("id", "candidate_id", "name"):
            if item.get(key) is not None:
                return item[key]
        if item.get("path"):
            return str(item["path"])
    return index


def _candidate_hash(item: Any) -> str | None:
    """Hash kandidáta z dictu / dvojice / hex řetězce / cesty / Image."""
    if isinstance(item, Mapping):
        for key in ("perceptual_hash", "dhash", "hash"):
            if item.get(key):
                return str(item[key])
        analysis = item.get("analysis") or item.get("result") or {}
        if isinstance(analysis, Mapping) and analysis.get("perceptual_hash"):
            return str(analysis["perceptual_hash"])
        source = item.get("image") or item.get("path")
        return perceptual_hash(source) if source is not None else None
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return _candidate_hash(item[1])
    if isinstance(item, Image.Image):
        return perceptual_hash(item)
    if isinstance(item, (str, Path)):
        text = str(item)
        if Path(text).exists():
            return perceptual_hash(text)
        if re.fullmatch(r"[0-9a-fA-F]+", text) and len(text) % 2 == 0:
            return text.lower()
    return None


def find_duplicates(
    candidates: Sequence[Any],
    threshold: int = _DEFAULT_DUPLICATE_THRESHOLD,
) -> list[dict[str, Any]]:
    """Dvojice kandidátů s Hammingovou vzdáleností <= ``threshold``.

    Kandidát je dict s ``id`` a ``perceptual_hash``/``path``/``image``
    (případně vnořenou ``analysis``), dvojice ``(id, hash)``, hex hash
    nebo cesta. Kandidáti bez zjistitelného hashe se přeskočí. Výsledek
    je seřazený od nejpodobnějších; ``similarity`` je 0–1.
    """
    entries: list[tuple[Any, str]] = []
    for index, item in enumerate(candidates):
        candidate_hash = _candidate_hash(item)
        if candidate_hash is None:
            continue
        item_id = item[0] if isinstance(item, (tuple, list)) and len(item) == 2 \
            else _candidate_id(item, index)
        entries.append((item_id, candidate_hash))
    pairs: list[dict[str, Any]] = []
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            id_a, hash_a = entries[i]
            id_b, hash_b = entries[j]
            if len(hash_a) != len(hash_b):
                continue
            distance = hamming_distance(hash_a, hash_b)
            if distance <= threshold:
                bits = len(hash_a) * 4
                pairs.append({
                    "a": id_a,
                    "b": id_b,
                    "distance": distance,
                    "similarity": round(1.0 - distance / bits, 4) if bits else 1.0,
                })
    pairs.sort(key=lambda pair: (pair["distance"], str(pair["a"]), str(pair["b"])))
    return pairs


def similarity_to_references(
    candidate: Any,
    reference_hashes: Iterable[Any],
    *,
    threshold: int = _DEFAULT_DUPLICATE_THRESHOLD,
) -> dict[str, Any]:
    """Podobnost kandidáta (hash/cesta/Image/dict) k referenčním hashům.

    Reference jsou hex hashe nebo dicty s ``id`` + ``hash``. Bez
    referencí (nebo bez hashe kandidáta) je výsledek ``unknown`` —
    podobnost se netvrdí. ``is_duplicate`` platí pro vzdálenost
    <= ``threshold``.
    """
    candidate_hash = _candidate_hash(candidate)
    references: list[tuple[Any, str]] = []
    for index, reference in enumerate(reference_hashes or []):
        reference_hash = _candidate_hash(reference)
        if reference_hash is not None:
            references.append((_candidate_id(reference, index)
                               if isinstance(reference, Mapping) else reference_hash,
                               reference_hash))
    if candidate_hash is None or not references:
        return {
            "status": "unknown",
            "candidate_hash": candidate_hash,
            "reference_count": len(references),
            "closest_reference": None,
            "closest_distance": None,
            "similarity": None,
            "is_duplicate": False,
            "matches": [],
            "note": ("Chybí hash kandidáta nebo reference; "
                     "podobnost nelze ověřit."),
        }
    matches = []
    for reference_id, reference_hash in references:
        if len(reference_hash) != len(candidate_hash):
            continue
        distance = hamming_distance(candidate_hash, reference_hash)
        bits = len(candidate_hash) * 4
        matches.append({
            "reference": reference_id,
            "reference_hash": reference_hash,
            "distance": distance,
            "similarity": round(1.0 - distance / bits, 4) if bits else 1.0,
        })
    if not matches:
        return {
            "status": "unknown",
            "candidate_hash": candidate_hash,
            "reference_count": len(references),
            "closest_reference": None,
            "closest_distance": None,
            "similarity": None,
            "is_duplicate": False,
            "matches": [],
            "note": "Reference mají jinou délku hashe; nelze srovnat.",
        }
    matches.sort(key=lambda match: match["distance"])
    closest = matches[0]
    return {
        "status": "duplicate" if closest["distance"] <= threshold else "distinct",
        "candidate_hash": candidate_hash,
        "reference_count": len(references),
        "closest_reference": closest["reference"],
        "closest_distance": closest["distance"],
        "similarity": closest["similarity"],
        "is_duplicate": closest["distance"] <= threshold,
        "matches": [m for m in matches if m["distance"] <= threshold],
        "note": None,
    }


# ---------------------------------------------------------------------------
# Metriky obrazu
# ---------------------------------------------------------------------------

def _histogram_stats(gray: Image.Image) -> dict[str, float]:
    """Jas/kontrast/percentily/podíl dominantní hodnoty z histogramu."""
    histogram = gray.histogram()
    total = sum(histogram) or 1
    mean = sum(value * count for value, count in enumerate(histogram)) / total
    variance = sum(count * (value - mean) ** 2
                   for value, count in enumerate(histogram)) / total

    def percentile(fraction: float) -> float:
        target = fraction * total
        cumulative = 0
        for value, count in enumerate(histogram):
            cumulative += count
            if cumulative >= target:
                return float(value)
        return 255.0

    return {
        "brightness_mean": round(mean, 3),
        "contrast_stddev": round(math.sqrt(variance), 3),
        "percentile_5": percentile(0.05),
        "percentile_95": percentile(0.95),
        "dominant_fraction": round(max(histogram) / total, 6),
    }


def _downscale(gray: Image.Image, max_dim: int) -> Image.Image:
    if max(gray.size) <= max_dim:
        return gray
    scaled = gray.copy()
    scaled.thumbnail((max_dim, max_dim), Image.LANCZOS)
    return scaled


def _laplacian_variance(gray: Image.Image) -> float:
    """Variance Laplacianu (ostrost); NumPy pokud je, jinak vlastní smyčka."""
    small = _downscale(gray, _SHARPNESS_MAX_DIM)
    width, height = small.size
    if width < 3 or height < 3:
        return 0.0
    if _np is not None:
        array = _np.asarray(small, dtype=_np.float64)
        laplacian = (
            -4.0 * array[1:-1, 1:-1]
            + array[:-2, 1:-1] + array[2:, 1:-1]
            + array[1:-1, :-2] + array[1:-1, 2:]
        )
        return float(laplacian.var())
    pixels = _pixel_list(small)  # pragma: no cover - jen bez numpy
    values = []  # pragma: no cover
    for y in range(1, height - 1):  # pragma: no cover
        row = y * width  # pragma: no cover
        for x in range(1, width - 1):  # pragma: no cover
            index = row + x  # pragma: no cover
            values.append(  # pragma: no cover
                -4 * pixels[index] + pixels[index - width]
                + pixels[index + width] + pixels[index - 1]
                + pixels[index + 1]
            )
    if not values:  # pragma: no cover
        return 0.0
    mean = sum(values) / len(values)  # pragma: no cover
    return sum((value - mean) ** 2 for value in values) / len(values)  # pragma: no cover


def _blockiness(gray: Image.Image) -> float | None:
    """Poměr rozdílů na hranicích 8px bloků vs. uvnitř bloků (JPEG).

    Hodnota ~1 = bez blokovosti; výrazně >1 naznačuje blokové
    artefakty. Heuristika: legitimní mřížka může dát falešný signál,
    proto výsledek vede nejvýš na warn. Vrací None pro malé obrazy.
    """
    width, height = gray.size
    if width < 32 or height < 32:
        return None
    left = max(0, (width - _ARTIFACT_CROP) // 2)
    top = max(0, (height - _ARTIFACT_CROP) // 2)
    crop = gray.crop((left, top, min(width, left + _ARTIFACT_CROP),
                      min(height, top + _ARTIFACT_CROP)))
    if _np is not None:
        array = _np.asarray(crop, dtype=_np.float64)
        horizontal = _np.abs(_np.diff(array, axis=1))  # diff mezi sloupci
        vertical = _np.abs(_np.diff(array, axis=0))
        # Sloupec diffu i leží mezi pixely i a i+1; hranice bloku je
        # tam, kde (left + i + 1) % 8 == 0.
        boundary_cols = [i for i in range(horizontal.shape[1])
                         if (left + i + 1) % 8 == 0]
        boundary_rows = [i for i in range(vertical.shape[0])
                         if (top + i + 1) % 8 == 0]
        if not boundary_cols or not boundary_rows:
            return None
        boundary = float(_np.concatenate([
            horizontal[:, boundary_cols].ravel(),
            vertical[boundary_rows, :].ravel(),
        ]).mean())
        inner_cols = [i for i in range(horizontal.shape[1])
                      if (left + i + 1) % 8 != 0]
        inner_rows = [i for i in range(vertical.shape[0])
                      if (top + i + 1) % 8 != 0]
        inner = float(_np.concatenate([
            horizontal[:, inner_cols].ravel(),
            vertical[inner_rows, :].ravel(),
        ]).mean())
    else:  # pragma: no cover - jen bez numpy, menší vzorek
        small = crop.resize((min(256, crop.width), min(256, crop.height)))
        pixels = _pixel_list(small)
        w, h = small.size
        boundary_sum = boundary_count = inner_sum = inner_count = 0.0
        for y in range(h):
            for x in range(w - 1):
                diff = abs(pixels[y * w + x] - pixels[y * w + x + 1])
                if (x + 1) % 8 == 0:
                    boundary_sum += diff
                    boundary_count += 1
                else:
                    inner_sum += diff
                    inner_count += 1
        if not boundary_count or not inner_count:
            return None
        boundary = boundary_sum / boundary_count
        inner = inner_sum / inner_count
    if inner <= 0.01:
        # Plochý obraz: poměr nemá smysl, blokovost nelze posoudit.
        return None
    return round(boundary / inner, 4)


def _thumbnail_metrics(image: Image.Image, thumbnail_size: tuple[int, int]) -> dict:
    """Kontrast a hrany v malém náhledu (čitelnost v Etsy vyhledávání)."""
    thumb = image.copy()
    thumb.thumbnail(thumbnail_size, Image.LANCZOS)
    gray = thumb.convert("L")
    stats = _histogram_stats(gray)
    width, height = gray.size
    edge_mean = 0.0
    if width > 1 and height > 1:
        if _np is not None:
            array = _np.asarray(gray, dtype=_np.float64)
            edge_mean = float((_np.abs(_np.diff(array, axis=1)).mean()
                               + _np.abs(_np.diff(array, axis=0)).mean()) / 2)
        else:  # pragma: no cover - jen bez numpy
            pixels = _pixel_list(gray)
            diffs = [abs(pixels[y * width + x] - pixels[y * width + x + 1])
                     for y in range(height) for x in range(width - 1)]
            edge_mean = sum(diffs) / len(diffs) if diffs else 0.0
    return {
        "size": list(thumb.size),
        "contrast_stddev": stats["contrast_stddev"],
        "brightness_mean": stats["brightness_mean"],
        "edge_mean": round(edge_mean, 3),
    }


# ---------------------------------------------------------------------------
# OCR (tesseract) a zakázané termíny
# ---------------------------------------------------------------------------

def _parse_tesseract_tsv(output: str) -> tuple[str, float | None]:
    """Text a průměrná confidence slov z TSV výstupu tesseractu."""
    lines = output.strip().splitlines()
    if len(lines) < 2:
        return "", None
    header = lines[0].split("\t")
    try:
        conf_index = header.index("conf")
        text_index = header.index("text")
        level_index = header.index("level")
    except ValueError:
        return output.strip(), None
    words: list[str] = []
    confidences: list[float] = []
    for line in lines[1:]:
        fields = line.split("\t")
        if len(fields) <= max(conf_index, text_index, level_index):
            continue
        if fields[level_index].strip() != "5":  # jen úroveň slova
            continue
        word = fields[text_index].strip()
        if not word:
            continue
        words.append(word)
        try:
            confidence = float(fields[conf_index])
        except ValueError:
            continue
        if confidence >= 0:
            confidences.append(confidence)
    mean_confidence = (round(sum(confidences) / len(confidences), 2)
                       if confidences else None)
    return " ".join(words), mean_confidence


def _default_ocr_runner(path: Path, timeout: float) -> dict[str, Any]:
    """Tesseract přes subprocess bez shellu; chyby nechá na volajícím."""
    binary = shutil.which("tesseract")
    if binary is None:
        raise FileNotFoundError("Binárka tesseract nenalezena.")
    completed = subprocess.run(
        [binary, str(path), "stdout", "--psm", "11", "tsv"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Tesseract skončil s kódem {completed.returncode}: "
            f"{(completed.stderr or '').strip()[:200]}"
        )
    text, confidence = _parse_tesseract_tsv(completed.stdout or "")
    return {"text": text, "confidence": confidence, "engine": "tesseract"}


def _run_ocr(
    path: Path,
    ocr_runner: Callable | None,
    timeout: float,
) -> dict[str, Any]:
    """Spustí OCR; jakýkoli problém = status unknown, nikdy pass."""
    binary = shutil.which("tesseract")
    if ocr_runner is None and binary is None:
        return {
            "available": False,
            "status": "unknown",
            "engine": None,
            "text": None,
            "confidence": None,
            "error": "tesseract_not_found",
            "note": ("Binárka tesseract nenalezena (shutil.which); text "
                     "ani vodoznak nelze ověřit."),
            "tesseract_path": None,
        }
    runner = ocr_runner if ocr_runner is not None else _default_ocr_runner
    try:
        raw = runner(path, timeout)
    except subprocess.TimeoutExpired:
        return {
            "available": True, "status": "unknown",
            "engine": "tesseract" if ocr_runner is None else "custom",
            "text": None, "confidence": None, "error": "ocr_timeout",
            "note": f"OCR překročilo timeout {timeout:g} s.",
            "tesseract_path": binary,
        }
    except Exception as exc:  # noqa: BLE001 - chyba runneru = unknown, ne pád QC ani pass
        return {
            "available": True, "status": "unknown",
            "engine": "tesseract" if ocr_runner is None else "custom",
            "text": None, "confidence": None,
            "error": f"ocr_error: {exc}",
            "note": "OCR selhalo; text ani vodoznak nelze ověřit.",
            "tesseract_path": binary,
        }
    if isinstance(raw, Mapping):
        text = raw.get("text")
        confidence = raw.get("confidence")
        engine = raw.get("engine") or ("tesseract" if ocr_runner is None
                                        else "custom")
    elif isinstance(raw, str):
        text, confidence = raw, None
        engine = "tesseract" if ocr_runner is None else "custom"
    else:
        text = getattr(raw, "text", None)
        confidence = getattr(raw, "confidence", None)
        engine = getattr(raw, "engine", None) or "custom"
    if text is None:
        return {
            "available": True, "status": "unknown", "engine": engine,
            "text": None, "confidence": None, "error": "ocr_no_text_result",
            "note": "OCR nevrátilo text; kontrola je unknown.",
            "tesseract_path": binary,
        }
    return {
        "available": True,
        "status": "ok",
        "engine": engine,
        "text": str(text),
        "confidence": (round(float(confidence), 2)
                       if confidence is not None else None),
        "error": None,
        "note": None,
        "tesseract_path": binary,
    }


def _normalize_text(value: str) -> str:
    """Malá písmena bez diakritiky, nealfanumerické znaky na mezery."""
    decomposed = unicodedata.normalize("NFKD", str(value).casefold())
    stripped = "".join(char for char in decomposed
                       if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", stripped).strip()


def _forbidden_matches(
    forbidden_terms: Sequence[str],
    sources: Mapping[str, str | None],
) -> list[dict[str, Any]]:
    """Shody zakázaných termínů v názvu souboru / OCR textu (celá slova)."""
    matches: list[dict[str, Any]] = []
    normalized_sources = {
        name: _normalize_text(text) for name, text in sources.items() if text
    }
    for term in forbidden_terms:
        normalized_term = _normalize_text(term)
        if not normalized_term:
            continue
        pattern = re.compile(rf"(?<!\S){re.escape(normalized_term)}(?!\S)")
        for source_name, normalized_text in normalized_sources.items():
            if pattern.search(normalized_text):
                matches.append({"term": str(term), "source": source_name})
    return matches


# ---------------------------------------------------------------------------
# Analýza jednoho obrázku
# ---------------------------------------------------------------------------

def _check(status: str, detail: str, *, applicable: bool = True,
           **extra: Any) -> dict[str, Any]:
    return {"status": status, "applicable": applicable,
            "detail": detail, **extra}


def _reason(code: str, status: str, message: str) -> dict[str, str]:
    return {"code": code, "status": status, "message": message}


def analyze_image(
    path: str | Path,
    *,
    forbidden_terms: Sequence[str] = (),
    reference_hashes: Sequence[Any] = (),
    ocr_runner: Callable | None = None,
    thumbnail_size: tuple[int, int] = (128, 128),
    require_ocr: bool = True,
    allow_text: bool = False,
    watermark_terms: Sequence[str] = (),
    duplicate_threshold: int = _DEFAULT_DUPLICATE_THRESHOLD,
    ocr_timeout: float = _OCR_DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Kompletní vizuální QC jednoho obrázku.

    Vrací dict: ``status`` (pass/warn/fail/unknown), ``score`` 0–100,
    ``checks`` po kontrolách, ``metrics``, ``ocr``, ``similarity``,
    ``forbidden_matches``, ``perceptual_hash``/``ahash`` a ``reasons``
    (kód + české vysvětlení). Nečitelný soubor je ``fail`` se skóre 0,
    ne výjimka — dávkové řazení tak nespadne na jednom kandidátovi.

    ``ocr_runner(path, timeout)`` má vrátit dict ``{"text": ...,
    "confidence": ...}`` nebo řetězec; výchozí runner volá tesseract
    bez shellu. Bez OCR je text/vodoznak ``unknown`` a (při výchozím
    ``require_ocr=True``) celkový status nemůže být ``pass``.
    ``forbidden_terms``/``watermark_terms`` dodává volající politika.
    """
    file_path = Path(path)
    terms = [str(term) for term in (forbidden_terms or []) if str(term).strip()]
    base: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "path": str(file_path),
        "filename": file_path.name,
        "analyzed_at": datetime.now(UTC).isoformat(),
        "forbidden_terms_count": len(terms),
        "require_ocr": require_ocr,
    }
    try:
        with Image.open(file_path) as opened:
            image_format = opened.format
            image = _load_image(opened)
        file_size = file_path.stat().st_size
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        reason = _reason("unreadable_image", "fail",
                         f"Obrázek nelze otevřít: {exc}")
        return {
            **base,
            "status": "fail",
            "score": 0,
            "checks": {"readable": _check("fail", str(exc))},
            "metrics": {},
            "ocr": {"available": False, "status": "unknown", "text": None,
                    "confidence": None, "error": "unreadable_image"},
            "similarity": similarity_to_references(None, reference_hashes),
            "forbidden_matches": _forbidden_matches(
                terms, {"filename": file_path.stem}),
            "perceptual_hash": None,
            "ahash": None,
            "reasons": [reason],
            "summary": reason["message"],
            "diagnostics": {"tesseract_available":
                            shutil.which("tesseract") is not None},
        }

    width, height = image.size
    gray = image.convert("L")
    stats = _histogram_stats(gray)
    sharpness = round(_laplacian_variance(gray), 3)
    blockiness = _blockiness(gray)
    bytes_per_pixel = round(file_size / max(1, width * height), 4)
    thumbnail = _thumbnail_metrics(image, thumbnail_size)
    dhash = perceptual_hash(image, method="dhash")
    ahash = perceptual_hash(image, method="ahash")
    ocr = _run_ocr(file_path, ocr_runner, ocr_timeout)
    similarity = similarity_to_references(
        dhash, reference_hashes, threshold=duplicate_threshold)
    forbidden = _forbidden_matches(
        terms, {"filename": file_path.stem, "ocr_text": ocr.get("text")})
    watermark_hits = _forbidden_matches(
        [str(term) for term in watermark_terms],
        {"filename": file_path.stem, "ocr_text": ocr.get("text")})

    checks: dict[str, dict[str, Any]] = {}
    reasons: list[dict[str, str]] = []
    score = 100.0
    score_cap = 100.0

    def add(name: str, status: str, detail: str, *, deduction: float = 0.0,
            code: str | None = None, applicable: bool = True,
            cap: float | None = None, **extra: Any) -> None:
        nonlocal score, score_cap
        checks[name] = _check(status, detail, applicable=applicable, **extra)
        score -= deduction
        if cap is not None:
            score_cap = min(score_cap, cap)
        if code is not None:
            reasons.append(_reason(code, status, detail))

    # Rozměry
    shorter = min(width, height)
    if shorter < _MIN_DIMENSION_FAIL:
        add("dimensions", "fail",
            f"Rozměry {width}×{height} jsou příliš malé pro tisk/náhled.",
            deduction=40, code="dimensions_too_small")
    elif shorter < _MIN_DIMENSION_WARN:
        add("dimensions", "warn",
            f"Rozměry {width}×{height} jsou malé; pro tisk může chybět "
            "rozlišení.", deduction=10, code="dimensions_small")
    else:
        add("dimensions", "pass", f"Rozměry {width}×{height} vyhovují.")

    # Prázdný / černý / bílý obraz
    blank = (stats["contrast_stddev"] < _BLANK_STDDEV
             or stats["dominant_fraction"] > _DOMINANT_FRACTION)
    near_black = stats["brightness_mean"] < _NEAR_BLACK_MEAN
    near_white = stats["brightness_mean"] > _NEAR_WHITE_MEAN
    if blank or (near_black and stats["contrast_stddev"] < _CONTRAST_STRONG_WARN) \
            or (near_white and stats["contrast_stddev"] < _CONTRAST_STRONG_WARN):
        kind = "černý" if near_black else "bílý" if near_white else "prázdný"
        add("blank", "fail",
            f"Obraz je prakticky {kind}/prázdný (jas "
            f"{stats['brightness_mean']:.1f}, kontrast "
            f"{stats['contrast_stddev']:.1f}).",
            deduction=60, code="blank_image", cap=20)
    else:
        add("blank", "pass", "Obraz není prázdný ani jednobarevný.")

    # Ostrost
    if sharpness < _SHARPNESS_STRONG_WARN and not blank:
        add("sharpness", "warn",
            f"Velmi nízká ostrost (variance Laplacianu {sharpness:.1f}); "
            "obraz je pravděpodobně rozmazaný.",
            deduction=25, code="very_blurry")
    elif sharpness < _SHARPNESS_WARN and not blank:
        add("sharpness", "warn",
            f"Nízká ostrost (variance Laplacianu {sharpness:.1f}); "
            "možné rozmazání nebo měkký zdroj.",
            deduction=15, code="blurry")
    elif blank:
        add("sharpness", "warn",
            "Ostrost nelze posoudit na prázdném obrazu.",
            code="sharpness_not_assessable")
    else:
        add("sharpness", "pass",
            f"Ostrost vyhovuje (variance Laplacianu {sharpness:.1f}).")

    # Kontrast a jas
    if blank:
        add("contrast", "fail", "Kontrast je prakticky nulový.",
            code="no_contrast")
    elif stats["contrast_stddev"] < _CONTRAST_STRONG_WARN:
        add("contrast", "warn",
            f"Velmi nízký kontrast (stddev {stats['contrast_stddev']:.1f}).",
            deduction=25, code="very_low_contrast")
    elif stats["contrast_stddev"] < _CONTRAST_WARN:
        add("contrast", "warn",
            f"Nízký kontrast (stddev {stats['contrast_stddev']:.1f}).",
            deduction=15, code="low_contrast")
    else:
        add("contrast", "pass",
            f"Kontrast vyhovuje (stddev {stats['contrast_stddev']:.1f}).")

    if near_black or near_white:
        if not blank:
            add("brightness", "warn",
                f"Extrémní jas (průměr {stats['brightness_mean']:.1f}/255).",
                deduction=10, code="extreme_brightness")
        else:
            add("brightness", "fail",
                f"Extrémní jas (průměr {stats['brightness_mean']:.1f}/255).",
                code="extreme_brightness")
    else:
        add("brightness", "pass",
            f"Jas vyhovuje (průměr {stats['brightness_mean']:.1f}/255).")

    # Artefakty (opatrně: nejvýš warn)
    artifact_notes = []
    if blockiness is not None and blockiness > _BLOCKINESS_WARN_RATIO:
        artifact_notes.append(
            f"blokovost {blockiness:.2f}× (hranice 8px bloků vs. vnitřek)")
    if image_format == "JPEG" and bytes_per_pixel < _BYTES_PER_PIXEL_WARN:
        artifact_notes.append(
            f"extrémní JPEG komprese ({bytes_per_pixel:.3f} B/px)")
    if artifact_notes:
        add("artifacts", "warn",
            "Možné kompresní artefakty: " + "; ".join(artifact_notes)
            + ". Heuristika — ověří majitel pohledem.",
            deduction=8, code="possible_artifacts")
    else:
        add("artifacts", "pass",
            "Bez známek extrémní komprese/blokovosti (heuristika).")

    # Náhled
    if thumbnail["contrast_stddev"] < _THUMBNAIL_CONTRAST_WARN and not blank:
        add("thumbnail", "warn",
            f"V náhledu {thumbnail['size'][0]}×{thumbnail['size'][1]} je "
            f"kontrast jen {thumbnail['contrast_stddev']:.1f}; ve "
            "vyhledávání může působit ploše.",
            deduction=10, code="flat_thumbnail")
    elif blank:
        add("thumbnail", "fail", "Náhled je prázdný.",
            code="flat_thumbnail")
    else:
        add("thumbnail", "pass",
            f"Náhled {thumbnail['size'][0]}×{thumbnail['size'][1]} má "
            f"kontrast {thumbnail['contrast_stddev']:.1f}.")

    # Text a vodoznak (OCR); bez OCR nikdy pass
    ocr_ok = ocr["status"] == "ok"
    ocr_text = (ocr.get("text") or "").strip()
    if not ocr_ok:
        add("text", "unknown",
            ocr.get("note") or "OCR není dostupné; text nelze ověřit.",
            deduction=10 if require_ocr else 0,
            code="text_unknown", applicable=require_ocr)
        add("watermark", "unknown",
            "Vodoznak nelze bez OCR ověřit.",
            code="watermark_unknown", applicable=require_ocr)
    elif ocr_text and not allow_text:
        confidence = ocr.get("confidence")
        confidence_note = (f", confidence {confidence:.0f} %"
                           if confidence is not None else "")
        add("text", "warn",
            f"OCR našlo text{confidence_note}: {ocr_text[:120]!r}. "
            "Může jít o nechtěný AI text nebo vodoznak; ověří majitel.",
            deduction=15, code="text_detected")
        if watermark_hits:
            add("watermark", "fail",
                "Nalezen termín vodoznaku: "
                + ", ".join(sorted({hit['term'] for hit in watermark_hits}))
                + ".", deduction=40, code="watermark_detected", cap=30)
        else:
            add("watermark", "warn",
                "Přítomný text může být vodoznak; bez shody s dodanými "
                "termíny nelze rozhodnout automaticky.",
                code="possible_watermark")
    else:
        add("text", "pass",
            "OCR nenašlo žádný text." if not ocr_text
            else "Text je povolený volajícím a OCR ho našlo.")
        if watermark_hits:
            add("watermark", "fail",
                "Nalezen termín vodoznaku: "
                + ", ".join(sorted({hit['term'] for hit in watermark_hits}))
                + ".", deduction=40, code="watermark_detected", cap=30)
        else:
            add("watermark", "pass",
                "OCR nenašlo text ani termín vodoznaku.")

    # Zakázané termíny (seznam dodává volající; modul žádný nevymýšlí)
    if not terms:
        add("forbidden_terms", "unknown",
            "Volající nedodal seznam zakázaných termínů; kontrola značek/"
            "postav neproběhla (modul žádný seznam nevymýšlí).",
            applicable=False)
    elif forbidden:
        add("forbidden_terms", "fail",
            "Zakázaný termín nalezen: "
            + ", ".join(f"{hit['term']} ({hit['source']})"
                        for hit in forbidden) + ".",
            deduction=60, code="forbidden_term", cap=30)
    elif not ocr_ok:
        add("forbidden_terms", "unknown",
            "Název souboru je bez zakázaných termínů, ale obsah obrazu "
            "bez OCR ověřit nelze.",
            code="forbidden_terms_unknown", applicable=require_ocr)
    else:
        add("forbidden_terms", "pass",
            "Žádný z dodaných zakázaných termínů v názvu ani OCR textu.")

    # Podobnost/duplicita vůči referencím
    if not reference_hashes:
        add("similarity", "unknown",
            "Nebyly dodány referenční hashe; duplicita se nekontrolovala.",
            applicable=False)
    elif similarity["status"] == "unknown":
        add("similarity", "unknown",
            similarity.get("note") or "Podobnost nelze ověřit.",
            code="similarity_unknown")
    elif similarity["closest_distance"] is not None \
            and similarity["closest_distance"] <= _DUPLICATE_FAIL_DISTANCE:
        add("similarity", "fail",
            f"Téměř identické s referencí {similarity['closest_reference']} "
            f"(Hammingova vzdálenost {similarity['closest_distance']}).",
            deduction=50, code="duplicate_reference", cap=40)
    elif similarity["is_duplicate"]:
        add("similarity", "warn",
            f"Velmi podobné referenci {similarity['closest_reference']} "
            f"(Hammingova vzdálenost {similarity['closest_distance']}).",
            deduction=20, code="similar_to_reference")
    else:
        add("similarity", "pass",
            f"Odlišné od referencí (nejbližší vzdálenost "
            f"{similarity['closest_distance']}).")

    applicable_statuses = [check["status"] for check in checks.values()
                           if check["applicable"]]
    if "fail" in applicable_statuses:
        status = "fail"
    elif "unknown" in applicable_statuses:
        status = "unknown"
    elif "warn" in applicable_statuses:
        status = "warn"
    else:
        status = "pass"
    final_score = round(max(0.0, min(score, score_cap, 100.0)))
    if status == "pass" and not reasons:
        reasons.append(_reason("ok", "pass",
                               "Všechny aplikovatelné kontroly prošly."))
    summary = "; ".join(reason["message"] for reason in reasons) or status

    return {
        **base,
        "status": status,
        "score": final_score,
        "checks": checks,
        "metrics": {
            "width": width,
            "height": height,
            "aspect_ratio": round(width / height, 4) if height else None,
            "megapixels": round(width * height / 1_000_000, 3),
            "format": image_format,
            "file_size_bytes": file_size,
            "bytes_per_pixel": bytes_per_pixel,
            "brightness_mean": stats["brightness_mean"],
            "contrast_stddev": stats["contrast_stddev"],
            "percentile_5": stats["percentile_5"],
            "percentile_95": stats["percentile_95"],
            "dominant_fraction": stats["dominant_fraction"],
            "sharpness_laplacian_variance": sharpness,
            "blockiness_ratio": blockiness,
            "thumbnail": thumbnail,
        },
        "ocr": ocr,
        "similarity": similarity,
        "forbidden_matches": forbidden,
        "watermark_matches": watermark_hits,
        "perceptual_hash": dhash,
        "ahash": ahash,
        "reasons": reasons,
        "summary": summary,
        "diagnostics": {
            "tesseract_available": shutil.which("tesseract") is not None,
            "tesseract_path": ocr.get("tesseract_path"),
            "ocr_status": ocr["status"],
            "numpy_available": _np is not None,
            "pillow_version": _PILLOW_VERSION,
        },
    }


# ---------------------------------------------------------------------------
# Řazení kandidátů a provenance
# ---------------------------------------------------------------------------

_STATUS_RANK = {"pass": 0, "warn": 1, "unknown": 2, "fail": 3}


def _precomputed_result(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """Předpočítaný výsledek z položky (analysis/result/score+status)."""
    for key in ("analysis", "result"):
        nested = item.get(key)
        if isinstance(nested, Mapping) and "score" in nested:
            return dict(nested)
    if "score" in item and "status" in item:
        return dict(item)
    metrics = item.get("metrics")
    if isinstance(metrics, Mapping) and "score" in metrics:
        merged = dict(metrics)
        merged.setdefault("status", item.get("status", "unknown"))
        merged.setdefault("reasons", item.get("reasons", []))
        return merged
    return None


def rank_candidates(
    items: Sequence[Mapping[str, Any]],
    *,
    forbidden_terms: Sequence[str] = (),
    reference_hashes: Sequence[Any] = (),
    ocr_runner: Callable | None = None,
    thumbnail_size: tuple[int, int] = (128, 128),
    require_ocr: bool = True,
    allow_text: bool = False,
    min_lead: float = 5.0,
    duplicate_threshold: int = _DEFAULT_DUPLICATE_THRESHOLD,
    ocr_timeout: float = _OCR_DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Seřadí kandidáty a doporučí výběr jen při jasném ``pass`` vítězi.

    Položka má ``id`` a buď ``path`` (analyzuje se), nebo předpočítaný
    výsledek (``analysis``/``result`` dict, případně ``score`` +
    ``status`` + ``reasons``). Doporučení (``recommended_id``) vznikne
    jen když nejlepší kandidát má status ``pass`` a náskok před druhým
    aspoň ``min_lead`` bodů (nebo je jediný); jinak ``needs_owner``.
    Duplicity uvnitř dávky se hlásí v ``duplicate_pairs`` a u položek
    v ``duplicate_with``, skóre se kvůli nim nemění.
    """
    ranked: list[dict[str, Any]] = []
    for index, item in enumerate(items or []):
        item_id = _candidate_id(item, index)
        result = _precomputed_result(item)
        if result is None and item.get("path"):
            result = analyze_image(
                item["path"],
                forbidden_terms=forbidden_terms,
                reference_hashes=reference_hashes,
                ocr_runner=ocr_runner,
                thumbnail_size=thumbnail_size,
                require_ocr=require_ocr,
                allow_text=allow_text,
                duplicate_threshold=duplicate_threshold,
                ocr_timeout=ocr_timeout,
            )
        if result is None:
            result = {
                "status": "unknown",
                "score": 0,
                "reasons": [_reason(
                    "no_path_or_metrics", "unknown",
                    "Kandidát nemá cestu ani předpočítané metriky.")],
            }
        status = str(result.get("status") or "unknown")
        if status not in STATUSES:
            status = "unknown"
        try:
            score = float(result.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        ranked.append({
            "id": item_id,
            "path": item.get("path") or result.get("path"),
            "score": round(max(0.0, min(100.0, score))),
            "status": status,
            "reasons": list(result.get("reasons") or []),
            "checks": result.get("checks"),
            "perceptual_hash": result.get("perceptual_hash")
            or item.get("perceptual_hash"),
            "analysis": result,
            "duplicate_with": [],
        })

    duplicate_pairs = find_duplicates(
        [{"id": entry["id"], "perceptual_hash": entry["perceptual_hash"]}
         for entry in ranked if entry["perceptual_hash"]],
        threshold=duplicate_threshold,
    )
    by_id = {entry["id"]: entry for entry in ranked}
    for pair in duplicate_pairs:
        if pair["a"] in by_id and pair["b"] in by_id:
            by_id[pair["a"]]["duplicate_with"].append(pair["b"])
            by_id[pair["b"]]["duplicate_with"].append(pair["a"])

    ranked.sort(key=lambda entry: (
        -entry["score"], _STATUS_RANK[entry["status"]], str(entry["id"])))
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position

    reasons: list[dict[str, str]] = []
    recommended_id = None
    if not ranked:
        reasons.append(_reason("no_candidates", "unknown",
                               "Žádní kandidáti k řazení."))
    else:
        best = ranked[0]
        lead = (best["score"] - ranked[1]["score"]
                if len(ranked) > 1 else math.inf)
        if best["status"] != "pass":
            reasons.append(_reason(
                "best_not_pass", best["status"],
                f"Nejlepší kandidát {best['id']} má status "
                f"{best['status']}, ne pass; rozhodne majitel."))
        elif lead < min_lead:
            reasons.append(_reason(
                "lead_too_small", "warn",
                f"Nejlepší kandidát {best['id']} prošel, ale náskok "
                f"{lead:g} bodů je menší než požadovaných {min_lead:g}; "
                "rozhodne majitel."))
        else:
            recommended_id = best["id"]
            reasons.append(_reason(
                "recommended", "pass",
                f"Kandidát {best['id']} prošel se skóre {best['score']} "
                + ("a je jediný." if len(ranked) == 1
                   else f"s náskokem {lead:g} bodů.")))
    return {
        "schema_version": SCHEMA_VERSION,
        "ranked": ranked,
        "recommended_id": recommended_id,
        "needs_owner": recommended_id is None,
        "decision": "recommended" if recommended_id is not None
        else "needs_owner",
        "min_lead": min_lead,
        "duplicate_pairs": duplicate_pairs,
        "reasons": reasons,
    }


def _json_safe(value: Any) -> Any:
    """Rekurzivně převede hodnotu na JSON-serializovatelnou."""
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    item_method = getattr(value, "item", None)  # numpy skaláry apod.
    if callable(item_method):
        try:
            return _json_safe(item_method())
        except (TypeError, ValueError):
            pass
    return str(value)


def provenance_payload(
    result: Mapping[str, Any],
    candidate_id: Any,
) -> dict[str, Any]:
    """JSON-serializovatelný záznam QC pro evidenci generování.

    Bere výsledek ``analyze_image`` (nebo předpočítaný ekvivalent) a
    vrací kompaktní, stabilní payload: status/skóre, stavy kontrol,
    metriky, hash, OCR (včetně toho, že bez OCR je text unknown),
    shody zakázaných termínů, podobnost a důvody. Nic se nezapisuje
    na disk — uložení do evidence řeší volající.
    """
    checks = result.get("checks") or {}
    ocr = result.get("ocr") or {}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": "visual_qc",
        "candidate_id": candidate_id,
        "recorded_at": datetime.now(UTC).isoformat(),
        "analyzed_at": result.get("analyzed_at"),
        "path": result.get("path"),
        "filename": result.get("filename"),
        "status": result.get("status", "unknown"),
        "score": result.get("score"),
        "checks": {
            name: {
                "status": check.get("status", "unknown"),
                "applicable": check.get("applicable", True),
                "detail": check.get("detail"),
            }
            for name, check in checks.items()
            if isinstance(check, Mapping)
        },
        "metrics": result.get("metrics") or {},
        "perceptual_hash": result.get("perceptual_hash"),
        "ahash": result.get("ahash"),
        "ocr": {
            "available": ocr.get("available", False),
            "status": ocr.get("status", "unknown"),
            "engine": ocr.get("engine"),
            "text": ocr.get("text"),
            "confidence": ocr.get("confidence"),
            "error": ocr.get("error"),
        },
        "forbidden_terms_count": result.get("forbidden_terms_count"),
        "forbidden_matches": result.get("forbidden_matches") or [],
        "similarity": result.get("similarity") or {},
        "reasons": result.get("reasons") or [],
        "diagnostics": result.get("diagnostics") or {},
    }
    return _json_safe(payload)

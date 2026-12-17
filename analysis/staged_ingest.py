"""Validate user-owned staged datasets and atomically promote them into L3."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from server.identity import Identity, Role
from store.base import RegistryStore

_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAMPLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_FILES = 100_000

# Each tuple contains groups of acceptable basenames. Every group must match at
# least one declared file. An entry starting with "*" is a case-insensitive suffix
# pattern (e.g. "*.ndpi"). These are already-processed outputs; raw FASTQ is
# deliberately absent from the allowlist. Imaging files are stored as-is; slide
# conversion stays a separate admin-only step (bio_convert_ndpi_to_tiff).
_POSITIONS = frozenset(
    {"tissue_positions.csv", "tissue_positions_list.csv", "tissue_positions.parquet"}
)
_SUPPORTED_LAYOUTS: dict[tuple[str, str], tuple[frozenset[str], ...]] = {
    ("bulk_rnaseq", "kallisto"): (frozenset({"abundance.tsv", "abundance.h5"}),),
    ("bulk_rnaseq", "salmon"): (frozenset({"quant.sf"}),),
    ("scrna", "cellranger"): (frozenset({"filtered_feature_bc_matrix.h5"}),),
    ("visium", "10x_visium"): (
        frozenset({"filtered_feature_bc_matrix.h5", "matrix.mtx.gz"}),
        _POSITIONS,
    ),
    ("visium_hd", "10x_visium_hd"): (
        frozenset({"filtered_feature_bc_matrix.h5", "matrix.mtx.gz"}),
        _POSITIONS,
    ),
    ("proteomics", "maxquant"): (frozenset({"proteinGroups.txt"}),),
    ("multiome", "cellranger_arc"): (
        frozenset({"filtered_feature_bc_matrix.h5"}),
        frozenset({"atac_fragments.tsv.gz"}),
    ),
    ("atac", "cellranger_atac"): (
        frozenset({"fragments.tsv.gz"}),
        frozenset({"peaks.bed", "filtered_peak_bc_matrix.h5"}),
    ),
    ("imaging", "ndpi"): (frozenset({"*.ndpi"}),),
    ("imaging", "tiff"): (frozenset({"*.tif", "*.tiff", "*.btf"}),),
    ("imaging", "ome_tiff"): (frozenset({"*.ome.tif", "*.ome.tiff"}),),
}

_HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
_TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_TIFF_SUFFIXES = (".ndpi", ".tif", ".tiff", ".btf")


def _name_matches(patterns: frozenset[str], name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(p[1:]) if p.startswith("*") else name == p for p in patterns)


class StagedIngestError(RuntimeError):
    pass


@dataclass(frozen=True)
class StagingLimits:
    """Soft capacity limits (bytes). ExFAT has no quota, so they are enforced here."""

    max_upload_bytes: int
    max_actor_bytes: int
    min_free_bytes: int


def default_limits() -> StagingLimits:
    from config import settings

    return StagingLimits(
        max_upload_bytes=settings.STAGING_MAX_BYTES_PER_UPLOAD,
        max_actor_bytes=settings.STAGING_MAX_BYTES_PER_ACTOR,
        min_free_bytes=settings.STAGING_MIN_FREE_BYTES,
    )


def _tree_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            total += path.stat().st_size
    return total


def _check_size_limits(source: Path, limits: StagingLimits) -> None:
    """Cheap stat-only checks; runs before any checksum is computed."""
    upload_bytes = _tree_bytes(source)
    if upload_bytes > limits.max_upload_bytes:
        raise StagedIngestError(
            f"upload size {upload_bytes} bytes exceeds per-upload limit {limits.max_upload_bytes}"
        )
    actor_bytes = _tree_bytes(source.parent)
    if actor_bytes > limits.max_actor_bytes:
        raise StagedIngestError(
            f"actor staging quota exceeded: {actor_bytes} bytes used, limit {limits.max_actor_bytes}"
        )


@dataclass(frozen=True)
class ValidatedUpload:
    source_dir: Path
    target_dir: Path
    manifest: dict
    file_count: int
    total_bytes: int


def actor_storage_id(user_id: str) -> str:
    """Map an authenticated identity to a stable, path-safe staging directory."""
    normalized = re.sub(r"[^a-z0-9._-]+", "-", user_id.lower()).strip(".-_")
    label = normalized[:40] or "user"
    suffix = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:10]
    return f"{label}-{suffix}"


def sftp_account_name(user_id: str) -> str:
    """Account name of a member inside the SFTP intake container (see scripts/provision_sftp_user.py)."""
    return "ep" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:10]


def staging_usage(actor: Identity, staging_root: Path, limits: StagingLimits) -> dict:
    """Quota and per-upload status for the caller's own staging directory only."""
    actor_root = Path(staging_root) / actor_storage_id(actor.user_id)
    uploads = []
    used = 0
    if actor_root.is_dir():
        for upload in sorted(p for p in actor_root.iterdir() if p.is_dir()):
            files = [f for f in upload.rglob("*") if f.is_file() and not f.is_symlink()]
            size = sum(f.stat().st_size for f in files)
            used += size
            uploads.append(
                {
                    "upload_id": upload.name,
                    "file_count": len(files),
                    "bytes": size,
                    "has_manifest": (upload / "MANIFEST.json").is_file(),
                }
            )
    return {
        "used_bytes": used,
        "remaining_bytes": max(limits.max_actor_bytes - used, 0),
        "limits": {
            "per_upload_bytes": limits.max_upload_bytes,
            "per_actor_bytes": limits.max_actor_bytes,
            "min_free_bytes": limits.min_free_bytes,
        },
        "uploads": uploads,
    }


def _safe_upload_dir(staging_root: Path, actor: Identity, upload_id: str) -> Path:
    if not _UPLOAD_ID_RE.fullmatch(upload_id):
        raise StagedIngestError("upload_id must be a safe relative directory name")
    root = Path(staging_root).resolve()
    actor_root = (root / actor_storage_id(actor.user_id)).resolve()
    source = (actor_root / upload_id).resolve()
    if not source.is_relative_to(actor_root):
        raise StagedIngestError("upload path must remain relative to the actor staging root")
    if not source.is_dir():
        raise StagedIngestError("staged upload not found for authenticated user")
    return source


def _manifest_file(source: Path) -> dict:
    path = source / "MANIFEST.json"
    if path.is_symlink():
        raise StagedIngestError("MANIFEST.json must not be a symlink")
    if not path.is_file():
        raise StagedIngestError("MANIFEST.json not found")
    if path.stat().st_size > _MAX_MANIFEST_BYTES:
        raise StagedIngestError("MANIFEST.json exceeds 2 MiB")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StagedIngestError(f"invalid MANIFEST.json: {exc}") from exc
    if not isinstance(value, dict):
        raise StagedIngestError("MANIFEST.json root must be an object")
    return value


def _validated_relative_path(raw: object) -> PurePosixPath:
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise StagedIngestError("manifest file path must be a POSIX relative path")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise StagedIngestError("manifest file path must be a safe relative path")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_manifest_shape(manifest: dict) -> tuple[str, str, str, list[dict]]:
    if manifest.get("manifest_version") != 1:
        raise StagedIngestError("unsupported manifest_version; expected 1")
    sample_id = manifest.get("sample_id")
    if not isinstance(sample_id, str) or not _SAMPLE_ID_RE.fullmatch(sample_id):
        raise StagedIngestError("sample_id must use lowercase letters, numbers, _ or -")
    data_type = manifest.get("data_type")
    platform = manifest.get("platform")
    if (data_type, platform) not in _SUPPORTED_LAYOUTS:
        raise StagedIngestError(
            f"unsupported analysis-ready data_type/platform: {data_type!r}/{platform!r}"
        )
    files = manifest.get("files")
    if not isinstance(files, list) or not files or len(files) > _MAX_FILES:
        raise StagedIngestError(f"files must contain 1..{_MAX_FILES} entries")
    return sample_id, data_type, platform, files


def _content_error(relative: str, reason: str) -> StagedIngestError:
    return StagedIngestError(f"content check failed for {relative}: {reason}")


def _head(path: Path, n: int) -> bytes:
    with path.open("rb") as handle:
        return handle.read(n)


def _first_line(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.readline(1 << 20).decode("utf-8", "replace").strip()


def _gzip_lines(path: Path):
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
        yield from handle


def _count_gzip_lines(path: Path) -> int:
    return sum(1 for line in _gzip_lines(path) if line.strip())


def _check_matrix_market(source: Path, relative: str) -> None:
    """matrix.mtx.gz columns must equal the number of barcodes in the sibling file.

    A barcodes file whose rows no longer line up with the matrix columns corrupts
    spatial/cell identity without any error downstream, so this is checked here.
    """
    matrix = source / relative
    dims = None
    try:
        for index, line in enumerate(_gzip_lines(matrix)):
            if index == 0 and not line.startswith("%%MatrixMarket"):
                raise _content_error(relative, "missing %%MatrixMarket header")
            if line.startswith("%"):
                continue
            parts = line.split()
            if len(parts) < 3 or not all(part.isdigit() for part in parts[:3]):
                raise _content_error(relative, "invalid matrix dimension line")
            dims = (int(parts[0]), int(parts[1]))
            break
    except (OSError, EOFError) as exc:
        raise _content_error(relative, f"unreadable gzip stream ({exc})") from exc
    if dims is None:
        raise _content_error(relative, "matrix has no dimension line")

    folder = matrix.parent
    barcodes = folder / "barcodes.tsv.gz"
    if not barcodes.is_file():
        raise _content_error(relative, "sibling barcodes.tsv.gz is required")
    if _count_gzip_lines(barcodes) != dims[1]:
        raise _content_error(
            relative,
            f"matrix has {dims[1]} columns but barcodes.tsv.gz does not list the same number",
        )
    features = next(
        (folder / n for n in ("features.tsv.gz", "genes.tsv.gz") if (folder / n).is_file()), None
    )
    if features is None:
        raise _content_error(relative, "sibling features.tsv.gz (or genes.tsv.gz) is required")
    if _count_gzip_lines(features) != dims[0]:
        raise _content_error(
            relative, f"matrix has {dims[0]} rows but features file does not list the same number"
        )


def _validate_content(source: Path, relatives: list[str]) -> None:
    """Cheap structural checks on file heads. Checksums only prove the transfer."""
    for relative in relatives:
        path = source / relative
        name = path.name
        lowered = name.lower()
        if path.stat().st_size == 0:
            raise _content_error(relative, "file is empty")
        if lowered.endswith(".h5"):
            if _head(path, 8) != _HDF5_MAGIC:
                raise _content_error(relative, "not an HDF5 file")
        elif lowered.endswith(_TIFF_SUFFIXES):
            if _head(path, 4) not in _TIFF_MAGICS:
                raise _content_error(relative, "not a TIFF/BigTIFF file")
        elif lowered.endswith(".gz"):
            if _head(path, 2) != b"\x1f\x8b":
                raise _content_error(relative, "not a gzip file")
        if name == "abundance.tsv":
            header = _first_line(path).split("\t")
            if "target_id" not in header or "est_counts" not in header:
                raise _content_error(relative, "kallisto header needs target_id and est_counts")
        elif name == "quant.sf":
            header = _first_line(path).split("\t")
            if "Name" not in header or "NumReads" not in header:
                raise _content_error(relative, "salmon header needs Name and NumReads")
        elif name == "proteinGroups.txt":
            if "Protein IDs" not in _first_line(path).split("\t"):
                raise _content_error(relative, "MaxQuant header needs 'Protein IDs'")
        elif name == "matrix.mtx.gz":
            _check_matrix_market(source, relative)


def validate_staged_upload(
    upload_id: str,
    *,
    actor: Identity,
    store: RegistryStore,
    staging_root: Path,
    ingested_root: Path,
    limits: StagingLimits | None = None,
) -> ValidatedUpload:
    if not actor.permits(Role.ANALYST):
        raise StagedIngestError("analyst role required")
    source = _safe_upload_dir(Path(staging_root), actor, upload_id)
    _check_size_limits(source, limits or default_limits())

    for path in source.rglob("*"):
        if path.is_symlink():
            raise StagedIngestError(f"symlink is not allowed: {path.relative_to(source)}")
        if path.name.startswith("._"):
            raise StagedIngestError(f"AppleDouble file is not allowed: {path.name}")

    manifest = _manifest_file(source)
    sample_id, data_type, platform, entries = _validate_manifest_shape(manifest)
    if store.get_sample(sample_id) is not None:
        raise StagedIngestError(f"sample {sample_id!r} already exists")

    target_root = Path(ingested_root).resolve()
    target = target_root / sample_id
    if target.exists():
        raise StagedIngestError(f"target sample directory {sample_id!r} already exists")

    declared: set[str] = set()
    total_bytes = 0
    basenames: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise StagedIngestError("each files entry must be an object")
        relative = _validated_relative_path(entry.get("path"))
        relative_text = relative.as_posix()
        if relative_text in declared:
            raise StagedIngestError(f"duplicate file declaration: {relative_text}")
        declared.add(relative_text)
        checksum = entry.get("sha256")
        if not isinstance(checksum, str) or not _SHA256_RE.fullmatch(checksum):
            raise StagedIngestError(f"invalid sha256 checksum for {relative_text}")

        candidate = source.joinpath(*relative.parts)
        if candidate.is_symlink() or not candidate.is_file():
            raise StagedIngestError(f"declared file not found: {relative_text}")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(source):
            raise StagedIngestError(f"declared file escapes staging root: {relative_text}")
        actual_checksum = _sha256(candidate)
        if actual_checksum != checksum:
            raise StagedIngestError(f"checksum mismatch for {relative_text}")
        size = candidate.stat().st_size
        if "size_bytes" in entry and entry["size_bytes"] != size:
            raise StagedIngestError(f"size mismatch for {relative_text}")
        total_bytes += size
        basenames.add(candidate.name)

    actual = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*")
        if path.is_file() and path.name != "MANIFEST.json"
    }
    unlisted = actual - declared
    missing = declared - actual
    if unlisted:
        raise StagedIngestError(f"unlisted staged files: {sorted(unlisted)!r}")
    if missing:
        raise StagedIngestError(f"declared files missing: {sorted(missing)!r}")

    for alternatives in _SUPPORTED_LAYOUTS[(data_type, platform)]:
        if not any(_name_matches(alternatives, name) for name in basenames):
            expected = ", ".join(sorted(alternatives))
            raise StagedIngestError(
                f"required analysis-ready file missing; expected one of {expected}"
            )

    _validate_content(source, sorted(declared))

    return ValidatedUpload(source, target, manifest, len(declared), total_bytes)


def _write_integrity_manifest(
    manifest_dir: Path, target: Path, manifest: dict, upload_id: str, actor: Identity
) -> Path:
    """Record size+SHA256 of every promoted file (verify_raw_integrity.py, scope=all).

    Hashes come from the upload manifest that was just re-verified. The file is
    written and read back with retries because bind-mounted shares on this host
    intermittently fail on writes (virtiofs); a manifest that cannot be confirmed
    must abort the promotion rather than leave unprotected data in L3.
    """
    declared = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    files: dict[str, dict] = {}
    for path in sorted(target.rglob("*")):
        if not path.is_file() or path.name.startswith("._"):
            continue
        relative = path.relative_to(target).as_posix()
        files[relative] = {
            "size": path.stat().st_size,
            "sha256": declared.get(relative) or _sha256(path),
        }
    payload = json.dumps(
        {
            "root": str(target),
            "scope": "all",
            "sample_id": manifest["sample_id"],
            "source_upload_id": upload_id,
            "promoted_by": actor.user_id,
            "promoted_at": datetime.now(timezone.utc).isoformat(),
            "files": files,
        },
        indent=2,
        sort_keys=True,
    )
    destination = Path(manifest_dir) / f"{manifest['sample_id']}.json"
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            Path(manifest_dir).mkdir(parents=True, exist_ok=True)
            destination.write_text(payload, encoding="utf-8")
            if destination.read_text(encoding="utf-8") == payload:
                return destination
            last_error = RuntimeError("read-back mismatch")
        except OSError as exc:
            last_error = exc
        time.sleep(0.2 * (attempt + 1))
    raise StagedIngestError(f"integrity manifest could not be written: {last_error}")


def promote_staged_upload(
    upload_id: str,
    *,
    actor: Identity,
    store: RegistryStore,
    staging_root: Path,
    ingested_root: Path,
    limits: StagingLimits | None = None,
    manifest_dir: Path | None = None,
) -> dict:
    limits = limits or default_limits()
    if manifest_dir is None:
        from config import settings

        manifest_dir = settings.INTAKE_MANIFEST_DIR
    validated = validate_staged_upload(
        upload_id,
        actor=actor,
        store=store,
        staging_root=staging_root,
        ingested_root=ingested_root,
        limits=limits,
    )
    target_root = validated.target_dir.parent
    target_root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(target_root).free
    if free < limits.min_free_bytes:
        raise StagedIngestError(
            f"promotion paused: free space {free} bytes is below the floor {limits.min_free_bytes}"
        )
    if os.stat(validated.source_dir).st_dev != os.stat(target_root).st_dev:
        raise StagedIngestError("staging and L3 roots must be on the same filesystem")

    manifest = validated.manifest
    validated.source_dir.rename(validated.target_dir)
    written_manifest: Path | None = None
    try:
        written_manifest = _write_integrity_manifest(
            Path(manifest_dir), validated.target_dir, manifest, upload_id, actor
        )
        notes = str(manifest.get("notes", "")).strip()
        provenance = f"promoted from staged upload {upload_id}"
        notes = f"{notes}; {provenance}" if notes else provenance
        created = store.register_sample(
            manifest["sample_id"],
            str(manifest.get("project", "")),
            manifest["data_type"],
            manifest["platform"],
            str(manifest.get("species", "human")),
            str(manifest.get("tissue", "")),
            str(validated.target_dir),
            actor.user_id,
            notes,
        )
        if created is False:
            raise RuntimeError("sample was registered concurrently")
    except Exception as exc:
        if written_manifest is not None:
            written_manifest.unlink(missing_ok=True)
        try:
            validated.target_dir.rename(validated.source_dir)
        except Exception as rollback_exc:  # pragma: no cover - requires filesystem failure
            raise StagedIngestError(
                f"registration failed ({exc}); rollback also failed ({rollback_exc})"
            ) from exc
        raise StagedIngestError(f"promotion failed; data rolled back: {exc}") from exc

    return {
        "sample_id": manifest["sample_id"],
        "l3_path": str(validated.target_dir),
        "file_count": validated.file_count,
        "total_bytes": validated.total_bytes,
        "added_by": actor.user_id,
    }

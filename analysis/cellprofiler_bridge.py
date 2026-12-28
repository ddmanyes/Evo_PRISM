"""File-only bridge to the isolated CP daemon. No Docker socket or subprocess."""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time
import uuid


class CellProfilerBridgeError(ValueError):
    pass


def retry_file(operation):
    # Existing EP shared-mount visibility policy: retry only missing dentries.
    for attempt in range(6):
        try:
            return operation()
        except FileNotFoundError:
            if attempt == 5:
                raise
            time.sleep(0.1 * (attempt + 1))


def open_read(path, mode="rb", **kwargs):
    return retry_file(lambda: Path(path).open(mode, **kwargs))


def file_stat(path):
    return retry_file(lambda: Path(path).stat())


def sha(path):
    h = hashlib.sha256()
    with open_read(path) as f:
        for part in iter(lambda: f.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def safe(path, root):
    path, root = Path(path).absolute(), Path(root).absolute()
    if not path.is_relative_to(root):
        raise CellProfilerBridgeError("Path escapes root")
    for parent in [path, *path.parents]:
        if parent.is_symlink():
            raise CellProfilerBridgeError("Symlink rejected")
    if not stat.S_ISREG(file_stat(path).st_mode) or not path.resolve().is_relative_to(
        root.resolve()
    ):
        raise CellProfilerBridgeError("Missing or nonregular file")
    return path


def read(path, root):
    p = safe(path, root)
    if file_stat(p).st_size > 8_000_000:
        raise CellProfilerBridgeError("JSON exceeds size limit")
    with open_read(p) as stream:
        return json.load(stream)


def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    with retry_file(lambda: tmp.open("x")) as f:
        json.dump(value, f, ensure_ascii=False, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    retry_file(lambda: os.replace(tmp, path))


def spool_root():
    return Path(os.environ.get("EP_CELLPROFILER_SPOOL", "/data/bio_db/cellprofiler_jobs"))


def daemon_ready():
    try:
        state = read(spool_root() / "heartbeat.json", spool_root())
    except (ValueError, OSError) as exc:
        raise CellProfilerBridgeError("CellProfiler後端未啟動或heartbeat無法讀取。") from exc
    stamp = state.get("unix_time")
    if (
        state.get("schema") != "ep-cp-daemon/v1"
        or state.get("status") not in ("READY", "RUNNING")
        or isinstance(stamp, bool)
        or not isinstance(stamp, (int, float))
        or not -2 <= time.time() - stamp <= 10
    ):
        raise CellProfilerBridgeError("CellProfiler後端未啟動或heartbeat過期。")


def new_attempt():
    root = spool_root().absolute()
    for p in [root, *root.parents]:
        if p.is_symlink():
            raise CellProfilerBridgeError("Spool root symlink rejected")
    root.mkdir(parents=True, exist_ok=True)
    folder = root / str(uuid.uuid4())
    folder.mkdir(exist_ok=False)
    (folder / "inputs").mkdir()
    return folder


def assert_lease(store, job_id, lease_owner, user_id):
    if not job_id or not lease_owner:
        raise CellProfilerBridgeError("CellProfiler must execute through the CPU queue")
    job = store.get_job(job_id)
    if (
        not job
        or job.get("requested_by") != user_id
        or job.get("lease_owner") != lease_owner
        or job.get("status") != "running"
        or job.get("cancel_requested")
    ):
        raise CellProfilerBridgeError("Job canceled or active queue lease lost")
    expiry = job.get("lease_expires_at")
    if expiry is None:
        raise CellProfilerBridgeError("Queue lease expiry missing")
    if isinstance(expiry, str):
        expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry <= datetime.now(timezone.utc):
        raise CellProfilerBridgeError("Queue lease expired")


def cancel(folder, reason):
    atomic_json(Path(folder) / "cancel.json", {"reason": str(reason)[:500]})


def run_spool(folder, manifest, *, store, job_id, lease_owner, user_id, timeout_seconds=600):
    folder = Path(folder)
    if folder.parent != spool_root().absolute() or manifest["job_id"] != folder.name:
        raise CellProfilerBridgeError("Attempt identity mismatch")
    assert_lease(store, job_id, lease_owner, user_id)
    if (folder / "output").exists() or (folder / "ready.json").exists():
        raise CellProfilerBridgeError("Attempt already published; use a new retry_of attempt")
    atomic_json(folder / "manifest.json", manifest)
    digest = sha(safe(folder / "manifest.json", spool_root()))
    atomic_json(
        folder / "ready.json", {"manifest_sha256": digest, "timeout_seconds": timeout_seconds}
    )
    started = time.monotonic()
    try:
        while True:
            assert_lease(store, job_id, lease_owner, user_id)
            if sha(safe(folder / "manifest.json", spool_root())) != digest:
                raise CellProfilerBridgeError("Attempt manifest mutated")
            p = folder / "broker-status.json"
            if p.exists():
                status = read(p, folder)
                state = status.get("status")
                if state in {"FAIL", "CANCELED", "TIMEOUT", "ABORTED"}:
                    raise CellProfilerBridgeError(
                        "CellProfiler broker " + state + "; attempt retained: " + folder.name
                    )
                if state == "PASS":
                    if (
                        status.get("job_id") != manifest["job_id"]
                        or status.get("manifest_sha256") != digest
                        or status.get("exit_code") != 0
                    ):
                        raise CellProfilerBridgeError("Broker PASS identity/exit code mismatch")
                    return verify_output(folder, manifest, digest)
                if state != "RUNNING":
                    raise CellProfilerBridgeError("Unknown broker state")
            if time.monotonic() - started > timeout_seconds + 30:
                raise CellProfilerBridgeError(
                    "CellProfiler bridge timeout; attempt retained: " + folder.name
                )
            time.sleep(0.5)
    except BaseException as exc:
        cancel(folder, exc)
        raise


def verify_output(folder, manifest, digest):
    out = Path(folder) / "output"
    state = read(out / "status.json", out)
    if state.get("status") != "PASS" or state.get("job_id") != manifest["job_id"]:
        raise CellProfilerBridgeError("Runner did not PASS matching attempt")
    hashes = read(out / "artifact-hashes.json", out)
    if not isinstance(hashes, dict) or not hashes or len(hashes) > 900:
        raise CellProfilerBridgeError("Invalid output hash receipt")
    required = {
        "status.json",
        "manifest.json",
        "measurements.csv",
        "object_mapping.csv",
        "definition_catalog.json",
        "reader_identity.json",
        "pipeline.cppipe",
        "warnings.json",
        "source-receipt.json",
        "input-receipt.json",
        "input-manifest.json",
        "runner.log",
    }
    if not required <= set(hashes) or not any(
        k.startswith("raw-cp/") and k.endswith(".csv") for k in hashes
    ):
        raise CellProfilerBridgeError("Incomplete CP artifacts")
    for name, expected in hashes.items():
        if not isinstance(name, str):
            raise CellProfilerBridgeError("Invalid artifact path")
        parts = PurePosixPath(name).parts
        if (
            not isinstance(name, str)
            or not parts
            or len(parts) > 2
            or ".." in parts
            or PurePosixPath(name).is_absolute()
            or "\\" in name
            or not all(re.fullmatch(r"[A-Za-z0-9_.-]{1,150}", v) for v in parts)
            or not isinstance(expected, str)
            or not re.fullmatch("[0-9a-f]{64}", expected)
        ):
            raise CellProfilerBridgeError("Unsafe artifact path/hash")
        if sha(safe(out / name, out)) != expected:
            raise CellProfilerBridgeError("Output hash mismatch: " + name)
    actual = {
        str(p.relative_to(out))
        for p in out.rglob("*")
        if p.is_file() and p.name != "artifact-hashes.json"
    }
    if actual != set(hashes) or any(p.is_symlink() for p in out.rglob("*")):
        raise CellProfilerBridgeError("Output contains unlisted files or symlinks")
    output = read(out / "manifest.json", out)
    if (
        output.get("schema")
        != (
            "ep-cp-output/v4"
            if manifest["schema"] == "ep-cp-job/v4"
            else "ep-cp-output/v3"
            if manifest["schema"] == "ep-cp-job/v3"
            else "ep-cp-output/v2"
            if manifest["schema"] == "ep-cp-job/v2"
            else "ep-cp-output/v1"
        )
        or output.get("job_id") != manifest["job_id"]
        or output.get("input_receipt", {}).get("manifest_sha256") != digest
        or read(out / "input-manifest.json", out) != manifest
    ):
        raise CellProfilerBridgeError("Output/input manifest identity mismatch")
    for key in ["image", "channels", "masks", "measurements", "source_reference"]:
        if output.get(key) != manifest.get(key):
            raise CellProfilerBridgeError("Output provenance mismatch: " + key)
    files = output.get("files")
    if not isinstance(files, list) or not files or len(files) > 800:
        raise CellProfilerBridgeError("Missing downloadable file receipt")
    seen = set()
    for entry in files:
        name = entry.get("path")
        if (
            name not in hashes
            or name in seen
            or entry.get("sha256") != hashes[name]
            or type(entry.get("size_bytes")) is not int
            or file_stat(out / name).st_size != entry["size_bytes"]
        ):
            raise CellProfilerBridgeError("Downloadable file receipt mismatch")
        seen.add(name)
    if (
        not {
            "measurements.csv",
            "object_mapping.csv",
            "definition_catalog.json",
            "pipeline.cppipe",
            "warnings.json",
            "runner.log",
        }
        <= seen
    ):
        raise CellProfilerBridgeError("Incomplete downloadable CP outputs")
    object_sets = None
    if "object_source" in manifest:
        if (
            not {
                "object_sets.json",
                "parent_relationships.csv",
                "parent_counts.csv",
                "filter_mapping.csv",
            }
            <= seen
        ):
            raise CellProfilerBridgeError("Missing independent object-set artifacts")
        object_sets = verify_objects(out, manifest, output, hashes)
    processing = None
    if "processing" in manifest:
        if "processing.json" not in seen:
            raise CellProfilerBridgeError("Missing versioned processing receipt")
        processing = verify_processing(out, manifest, output, hashes)
    advanced = verify_advanced(out, manifest, output, hashes) if "advanced" in manifest else None
    return {
        "manifest": output,
        "advanced": advanced,
        "processing": processing,
        "object_sets": object_sets,
        "hashes": {**hashes, "artifact-hashes.json": sha(out / "artifact-hashes.json")},
    }


def verify_processing(out, manifest, output, hashes):
    receipt = read(out / "processing.json", out)
    recipe = manifest["processing"]
    digest = hashlib.sha256(
        json.dumps(
            recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()
    if (
        receipt.get("schema") != "ep-cp-processing-output/v1"
        or receipt.get("recipe") != recipe
        or receipt.get("recipe_sha256") != digest
        or output.get("processing")
        != {"recipe_sha256": digest, "provenance_path": "processing.json"}
    ):
        raise CellProfilerBridgeError("Processing recipe identity/hash mismatch")
    versions = receipt.get("image_versions")
    raw_ids = {"raw:" + ch["id"]: ch["id"] for ch in manifest["channels"]}
    steps = {"step:" + step["id"]: step for step in recipe["steps"]}
    measured = {"step:" + row["step_id"]: row["channel_id"] for row in recipe["measure_outputs"]}
    if len(measured) != len(recipe["measure_outputs"]):
        # One step cannot silently acquire two different measurement identities.
        raise CellProfilerBridgeError("Duplicate measured step identity")
    if not isinstance(versions, list) or len(versions) != len(raw_ids) + len(steps):
        raise CellProfilerBridgeError("Incomplete processing image versions")
    seen = set()
    version_by_id = {v.get("image_version_id"): v for v in versions}
    file_paths = set()
    for version in versions:
        name = version.get("image_version_id")
        if name in seen or name not in raw_ids.keys() | steps.keys():
            raise CellProfilerBridgeError("Duplicate or unknown image version identity")
        seen.add(name)
        expected_channel = raw_ids.get(name, measured.get(name))
        if version.get("channel_id") != expected_channel or version.get("track") != (
            "raw" if name in raw_ids else "processed"
        ):
            raise CellProfilerBridgeError("Version/measurement track identity mismatch")
        if (
            version.get("axes") != "YX"
            or not isinstance(version.get("shape_yx"), list)
            or len(version["shape_yx"]) != 2
        ):
            raise CellProfilerBridgeError("Processing axes/shape mismatch")
        shape = version["shape_yx"]
        if any(type(v) is not int or v < 1 for v in shape):
            raise CellProfilerBridgeError("Invalid processing shape")
        for file in [version.get("file", {}), version.get("mask", {})]:
            path = file.get("path")
            if path in file_paths or path not in hashes or file.get("sha256") != hashes[path]:
                raise CellProfilerBridgeError("Processing image/mask hash mismatch")
            file_paths.add(path)
            if (
                file is version.get("file")
                and file.get("size_bytes") != file_stat(out / path).st_size
            ):
                raise CellProfilerBridgeError("Processing image length mismatch")
        unit = version.get("intensity_unit", {})
        powers, multiplier = unit.get("powers"), unit.get("cp_to_declared_multiplier")
        if (
            not isinstance(powers, dict)
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in powers.values())
            or type(multiplier) not in (int, float)
            or not math.isfinite(multiplier)
            or multiplier <= 0
        ):
            raise CellProfilerBridgeError("Invalid derived processing unit")
        stats, mask = version.get("statistics", {}), version["mask"]
        total = math.prod(shape)
        if (
            any(
                type(stats.get(k)) is not int or stats[k] < 0
                for k in ["total", "finite", "nonfinite", "negative", "above_one", "masked"]
            )
            or stats["total"] != total
            or stats["finite"] + stats["nonfinite"] != total
            or stats["nonfinite"]
            or stats["masked"]
            or stats["negative"] > total
            or stats["above_one"] > total
            or mask.get("total_pixels") != total
            or mask.get("valid_pixels") != total
        ):
            raise CellProfilerBridgeError(
                "Unsupported processing mask/domain or nonfinite denominator"
            )
        if name in raw_ids:
            if version.get("parent_image_ids") != [] or version.get("input_hashes") != {
                "staged_source_file": manifest["image"]["sha256"]
            }:
                raise CellProfilerBridgeError("Raw processing source identity mismatch")
        if name in steps:
            step = steps[name]
            refs = (
                [item["image"] for item in step["inputs"]]
                if step["op"] == "image_math"
                else [step["input"]]
            )
            if step["op"] == "illumination_apply":
                refs.append(step["illumination"])
            parents = [ref if ref.startswith("raw:") else "step:" + ref for ref in refs]
            if version.get("parent_image_ids") != parents or version.get("input_hashes") != {
                parent: version_by_id[parent]["array_sha256"] for parent in parents
            }:
                raise CellProfilerBridgeError("Processing parent identity/hash mismatch")
            if (
                version.get("settings") != step["settings"]
                or version.get("operation") != step["op"]
            ):
                raise CellProfilerBridgeError("Processing operation/settings mismatch")
    return receipt


def verify_objects(out, manifest, output, hashes):
    receipt = read(out / "object_sets.json", out)
    recipe = manifest["object_source"]
    digest = hashlib.sha256(
        json.dumps(
            recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()
    if (
        receipt.get("schema") != "ep-cp-object-sets/v1"
        or receipt.get("recipe") != recipe
        or receipt.get("mode") != recipe["mode"]
        or receipt.get("recipe_sha256") != digest
        or output.get("object_source") != recipe
        or output.get("segmentation")
        != {"recipe_sha256": digest, "provenance_path": "object_sets.json"}
    ):
        raise CellProfilerBridgeError("Object-source recipe identity/hash mismatch")
    sets = receipt.get("object_sets")
    run_version = hashlib.sha256(
        (manifest["job_id"] + "|" + manifest["image"]["sha256"] + "|" + digest).encode()
    ).hexdigest()
    if (
        receipt.get("run_version") != run_version
        or receipt.get("biological_quality") != "NOT_VALIDATED"
    ):
        raise CellProfilerBridgeError("Object-set run identity mismatch")
    if recipe["mode"] == "provided_masks":
        expected = set(manifest["masks"])
    elif recipe["mode"] == "none":
        expected = set()
    else:
        expected = {s["id"] for s in recipe["steps"]} | {
            s["id"] + "_removed" for s in recipe["steps"] if s["op"] == "area_filter"
        }
    if not isinstance(sets, list) or len(sets) != len(expected) or not receipt.get("run_version"):
        raise CellProfilerBridgeError("Incomplete object-set versions")
    seen, aliases, paths = set(), set(), set()
    for item in sets:
        alias, identity = item.get("id"), item.get("object_set_id")
        if (
            alias not in expected
            or alias in aliases
            or not isinstance(identity, str)
            or not identity
            or identity in seen
        ):
            raise CellProfilerBridgeError("Duplicate or unknown object-set identity")
        aliases.add(alias)
        seen.add(identity)
        array_hash = item.get("array_sha256")
        if not isinstance(array_hash, str) or not re.fullmatch("[0-9a-f]{64}", array_hash):
            raise CellProfilerBridgeError("Invalid object mask array hash")
        expected_version = hashlib.sha256(
            (run_version + "|" + alias + "|" + array_hash).encode()
        ).hexdigest()
        if (
            item.get("segmentation_version") != expected_version
            or identity != manifest["job_id"] + "/" + alias + "/" + expected_version
            or item.get("proxy") is not True
        ):
            raise CellProfilerBridgeError("Object-set version/key/proxy mismatch")
        if (
            not isinstance(item.get("segmentation_version"), str)
            or not item["segmentation_version"]
            or item.get("dtype") != "int32"
            or item.get("biological_quality") != "NOT_VALIDATED"
        ):
            raise CellProfilerBridgeError("Missing segmentation identity/quality receipt")
        shape, ids = item.get("shape_yx"), item.get("label_ids")
        if (
            not isinstance(shape, list)
            or len(shape) != 2
            or any(type(v) is not int or v <= 0 for v in shape)
            or math.prod(shape) > 4_000_000
            or not isinstance(ids, list)
            or any(type(v) is not int or v <= 0 for v in ids)
            or len(set(ids)) != len(ids)
            or type(item.get("object_count")) is not int
            or item["object_count"] != len(ids)
            or type(item.get("cp_declared_count")) is not int
            or item["cp_declared_count"] < len(ids)
            or (ids and max(ids) > item["cp_declared_count"])
        ):
            raise CellProfilerBridgeError("Object-set label/count/domain mismatch")
        for key in ("labels", "label_tiff"):
            entry = item.get(key, {})
            name = entry.get("path")
            if (
                name in paths
                or name not in hashes
                or entry.get("sha256") != hashes[name]
                or type(entry.get("size_bytes")) is not int
                or entry["size_bytes"] != file_stat(out / name).st_size
            ):
                raise CellProfilerBridgeError("Object-set mask hash/path/length mismatch")
            paths.add(name)
    by_alias = {item["id"]: item for item in sets}
    expected_shape = output.get("input_receipt", {}).get("original_shape_yx")
    descriptions = {}
    if recipe["mode"] == "provided_masks":
        for alias in expected:
            descriptions[alias] = {
                "parents": [],
                "kind": "provided_nucleus" if alias == "nucleus" else "provided_ring_proxy",
                "module": "ConvertImageToObjects",
                "settings": {"preserve_labels": True},
                "image": None,
            }
            if by_alias[alias].get("provided_source") != manifest["masks"][alias]:
                raise CellProfilerBridgeError("Provided object source mask receipt mismatch")
    elif recipe["mode"] != "none":
        for step in recipe["steps"]:
            op = step["op"]
            parents = (
                [step["parent"]]
                if op == "secondary"
                else [step["primary"], step["secondary"]]
                if op == "tertiary"
                else [step["input"]]
                if op == "area_filter"
                else []
            )
            kind = (
                "primary_candidate"
                if op == "primary"
                else (
                    "nuclear_expansion_proxy"
                    if step["settings"]["method"] == "Distance - N"
                    else "secondary_candidate_proxy"
                )
                if op == "secondary"
                else "cytoplasm_proxy"
                if op == "tertiary"
                else "filtered_" + descriptions[parents[0]]["kind"]
            )
            image = step.get("image")
            image = image if image is None or image.startswith("raw:") else "step:" + image
            descriptions[step["id"]] = {
                "parents": parents,
                "kind": kind,
                "module": {
                    "primary": "IdentifyPrimaryObjects",
                    "secondary": "IdentifySecondaryObjects",
                    "tertiary": "IdentifyTertiaryObjects",
                    "area_filter": "FilterObjects",
                }[op],
                "settings": step["settings"],
                "image": image,
            }
            if op == "area_filter":
                descriptions[step["id"] + "_removed"] = {
                    **descriptions[step["id"]],
                    "kind": "removed_" + descriptions[parents[0]]["kind"],
                }
    for item in sets:
        description = descriptions[item["id"]]
        if (
            item.get("parent_sets") != description["parents"]
            or item.get("object_type") != description["kind"]
            or item.get("module") != description["module"]
            or item.get("settings") != description["settings"]
            or item.get("source_image_version_id") != description["image"]
        ):
            raise CellProfilerBridgeError("Object-set module/settings/source semantics mismatch")
        parents = item.get("parent_sets")
        if not isinstance(parents, list) or any(
            parent not in by_alias or parent == item["id"] for parent in parents
        ):
            raise CellProfilerBridgeError("Invalid parent object-set references")
        if item.get("parent_object_set_ids") != [
            by_alias[parent]["object_set_id"] for parent in parents
        ]:
            raise CellProfilerBridgeError("Parent object-set keys do not match aliases")
        if expected_shape and item["shape_yx"] != expected_shape:
            raise CellProfilerBridgeError("Object mask original image domain mismatch")
        if type(item.get("n_pixels")) is not int or not 0 <= item["n_pixels"] <= math.prod(
            item["shape_yx"]
        ):
            raise CellProfilerBridgeError("Object mask pixel denominator mismatch")
        inputs = item.get("input_hashes")
        if not isinstance(inputs, dict):
            raise CellProfilerBridgeError("Missing object-set input hashes")
        object_inputs = {
            "object:" + by_alias[parent]["object_set_id"]: by_alias[parent]["array_sha256"]
            for parent in parents
        }
        source_image = item.get("source_image_version_id")
        if source_image is not None:
            allowed_images = {"raw:" + ch["id"] for ch in manifest["channels"]} | {
                "step:" + step["id"] for step in manifest.get("processing", {}).get("steps", [])
            }
            value = inputs.get("image:" + source_image)
            if (
                source_image not in allowed_images
                or not isinstance(value, str)
                or not re.fullmatch("[0-9a-f]{64}", value)
            ):
                raise CellProfilerBridgeError("Object segmentation image version/hash mismatch")
            source = item.get("source_image", {})
            path = source.get("path")
            if (
                path not in hashes
                or source.get("sha256") != hashes[path]
                or source.get("image_version_id") != source_image
                or source.get("array_sha256") != value
                or source.get("shape_yx") != item["shape_yx"]
                or source.get("dtype") not in ("float32", "float64")
                or source.get("size_bytes") != file_stat(out / path).st_size
            ):
                raise CellProfilerBridgeError(
                    "Actual threshold source float image receipt mismatch"
                )
            object_inputs["image:" + source_image] = value
        if inputs != object_inputs:
            raise CellProfilerBridgeError("Object-set parent mask input hashes mismatch")
    counts = output.get("counts", {})
    by_set = {item["id"]: item["object_count"] for item in sets}
    if "object_counts_by_set" in counts and (
        counts["object_counts_by_set"] != by_set
        or counts.get("total_object_records_across_sets") != sum(by_set.values())
    ):
        raise CellProfilerBridgeError("Independent object-set count denominators mismatch")
    return receipt


def verify_advanced(out, manifest, output, hashes):
    from analysis.cellprofiler_advanced import verify

    return verify(out, manifest, output, hashes)

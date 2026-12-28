"""Typed readback of separated CP-native advanced image/object records."""

import csv
import hashlib
import json
import math
import re
from analysis import cellprofiler_bridge as bridge

FILES = {
    "advanced_spec.json",
    "advanced_summary.json",
    "advanced_definition_catalog.json",
    "advanced_image_measurements.csv",
    "advanced_object_measurements.csv",
}
MODULES = {
    "texture": ("MeasureTexture", 7),
    "radial": ("MeasureObjectIntensityDistribution", 6),
    "neighbors": ("MeasureObjectNeighbors", 3),
    "correlation": ("MeasureColocalization", 5),
    "image_quality": ("MeasureImageQuality", 6),
}


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def verify(out, manifest, output, hashes):
    if not FILES <= set(hashes) or not any(name.startswith("advanced-raw/") for name in hashes):
        raise ValueError("Incomplete advanced image/object/native artifacts")
    spec = bridge.read(out / "advanced_spec.json", out)
    summary = bridge.read(out / "advanced_summary.json", out)
    catalog = bridge.read(out / "advanced_definition_catalog.json", out)
    requests = manifest["advanced"]
    request_hash = digest(requests)
    if (
        spec.get("schema") != "ep-cp-advanced/v1"
        or spec.get("requests") != requests
        or spec.get("requests_sha256") != request_hash
        or summary.get("schema") != "ep-cp-advanced-output/v1"
        or summary.get("requests_sha256") != request_hash
        or output.get("advanced")
        != {
            "requests_sha256": request_hash,
            "spec_path": "advanced_spec.json",
            "summary_path": "advanced_summary.json",
        }
    ):
        raise ValueError("Advanced request identity/hash mismatch")
    object_receipt = bridge.read(out / "object_sets.json", out)
    sets = {row["id"]: row for row in object_receipt["object_sets"]}
    object_map = {alias: row["cp_name"] for alias, row in sets.items()}
    images = {"raw:" + ch["id"] for ch in manifest["channels"]} | {
        "step:" + step["id"] for step in manifest.get("processing", {}).get("steps", [])
    }
    image_map = spec.get("image_map")
    if (
        spec.get("object_map") != object_map
        or not isinstance(image_map, dict)
        or set(image_map) != images
        or len(set(image_map.values())) != len(image_map)
        or any(
            not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value)
            for value in image_map.values()
        )
    ):
        raise ValueError("Advanced image/object namespace mismatch")
    expected_names = {
        "raw:" + channel["id"]: "Ch%03d" % index
        for index, channel in enumerate(manifest["channels"])
    }
    expected_names.update(
        {
            "step:" + step["id"]: "P%03d" % index
            for index, step in enumerate(manifest.get("processing", {}).get("steps", []))
        }
    )
    if image_map != expected_names:
        raise ValueError("Advanced canonical CP image namespace mismatch")
    processing_versions = (
        {
            v["image_version_id"]: v
            for v in bridge.read(out / "processing.json", out)["image_versions"]
        }
        if "processing" in manifest
        else {}
    )
    readers = bridge.read(out / "reader_identity.json", out)
    sources = summary.get("source_versions")
    expected_sources = {ref for row in requests for ref in row.get("images", [])}
    if (
        not isinstance(sources, list)
        or {row.get("image_version_id") for row in sources} != expected_sources
        or len(sources) != len(expected_sources)
    ):
        raise ValueError("Advanced source image versions incomplete")
    source_by_id = {row["image_version_id"]: row for row in sources}
    import numpy as np
    import tifffile

    for source in sources:
        ref = source["image_version_id"]
        if source.get("cp_image_name") != image_map[ref] or source.get("track") != (
            "raw" if ref.startswith("raw:") else "processed"
        ):
            raise ValueError("Advanced source track/CP identity mismatch")
        for key in ("file", "mask"):
            entry = source.get(key, {})
            path = entry.get("path")
            if (
                path not in hashes
                or entry.get("sha256") != hashes[path]
                or entry.get("size_bytes") != bridge.file_stat(out / path).st_size
            ):
                raise ValueError("Advanced source image/mask hash mismatch")
        unit = source.get("intensity_unit", {})
        multiplier = unit.get("cp_to_declared_multiplier")
        if (
            not isinstance(unit.get("powers"), dict)
            or type(multiplier) not in (int, float)
            or not math.isfinite(multiplier)
            or multiplier <= 0
        ):
            raise ValueError("Advanced source scaling context invalid")
        if ref.startswith("raw:"):
            channel = next(ch for ch in manifest["channels"] if "raw:" + ch["id"] == ref)
            dtype = output["input_receipt"]["image"]["dtype"]
            scale = {"uint8": 255.0, "uint16": 65535.0, "float32": 1.0, "float64": 1.0}.get(dtype)
            matching_readers = [
                r
                for r in readers
                if r.get("kind") == "reader"
                and r.get("name") == image_map[ref]
                and r.get("stage") == "MEASUREMENT"
            ]
            if (
                unit != {"powers": {"ADU": 1}, "cp_to_declared_multiplier": scale}
                or source.get("channel_id") != channel["id"]
                or source.get("marker") != channel["marker"]
                or source.get("source_state") != "raw"
                or len(matching_readers) != 1
                or matching_readers[0].get("reader_to_stored_scale") != scale
                or matching_readers[0].get("status") != "PASS"
            ):
                raise ValueError("Advanced raw source unit/channel/reader mismatch")
        if ref in processing_versions:
            version = processing_versions[ref]
            if any(
                source.get(key) != version.get(key)
                for key in (
                    "cp_image_name",
                    "array_sha256",
                    "intensity_unit",
                    "channel_id",
                    "dtype",
                    "shape_yx",
                )
            ):
                raise ValueError("Advanced source differs from processing version")
        if (
            source.get("shape_yx") != output["input_receipt"]["original_shape_yx"]
            or source.get("dtype") not in ("float32", "float64")
            or not re.fullmatch("[a-f0-9]{64}", source.get("array_sha256", ""))
        ):
            raise ValueError("Advanced source domain/array identity invalid")
        with (
            bridge.open_read(out / source["file"]["path"]) as stream,
            tifffile.TiffFile(stream) as tf,
        ):
            if (
                len(tf.series) != 1
                or list(tf.series[0].shape) != source["shape_yx"]
                or math.prod(tf.series[0].shape) > 4_000_000
            ):
                raise ValueError("Advanced actual image shape invalid")
            array = tf.series[0].asarray()
        if bridge.file_stat(out / source["mask"]["path"]).st_size > 4_100_000:
            raise ValueError("Advanced source mask exceeds bounded domain")
        mask = bridge.retry_file(lambda: np.load(out / source["mask"]["path"], allow_pickle=False))
        if (
            str(array.dtype) != source["dtype"]
            or not np.isfinite(array).all()
            or hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()
            != source["array_sha256"]
            or mask.dtype.kind != "b"
            or mask.shape != array.shape
            or not bool(np.all(mask))
        ):
            raise ValueError("Advanced source pixels/mask domain mismatch")
    request_records = summary.get("requests")
    if not isinstance(request_records, list) or len(request_records) != len(requests):
        raise ValueError("Advanced per-request denominators incomplete")
    by_request = {}
    for index, (request, record) in enumerate(zip(requests, request_records)):
        identifier = "advanced-%03d" % index
        if (
            record.get("request_id") != identifier
            or record.get("request") != request
            or record.get("request_sha256") != digest(request)
            or (record.get("cp_module"), record.get("module_revision")) != MODULES[request["kind"]]
            or any(
                type(record.get(key)) is not int or record[key] < 0
                for key in ("image_rows", "object_rows", "ok_rows", "na_rows")
            )
            or record["image_rows"] + record["object_rows"] != record["ok_rows"] + record["na_rows"]
        ):
            raise ValueError("Advanced per-request identity/module/count mismatch")
        by_request[identifier] = (request, record)
    mapping = {}
    with bridge.open_read(out / "object_mapping.csv", "r", newline="") as stream:
        for row in csv.DictReader(stream):
            key = (
                row.get("object_set_id"),
                row.get("cp_object_number"),
                row.get("original_label"),
                row.get("canonical_label"),
            )
            if key in mapping:
                raise ValueError("Duplicate advanced object identity mapping")
            mapping[key] = row
    counts = {
        key: {"image_rows": 0, "object_rows": 0, "ok_rows": 0, "na_rows": 0} for key in by_request
    }
    source_strings = {}
    row_keys = set()
    for level in ("image", "object"):
        with bridge.open_read(
            out / ("advanced_" + level + "_measurements.csv"), "r", newline=""
        ) as stream:
            for row in csv.DictReader(stream):
                key = row.get("request_id")
                if (
                    key not in by_request
                    or row.get("level") != level
                    or row.get("job_id") != manifest["job_id"]
                    or row.get("image_id") != manifest["image"]["id"]
                    or row.get("image_number") != "1"
                ):
                    raise ValueError("Advanced row image/request/level identity mismatch")
                identity_key = (
                    key,
                    level,
                    row.get("object_set_id"),
                    row.get("cp_object_number"),
                    row.get("original_label"),
                    row.get("canonical_label"),
                    row.get("cp_feature"),
                )
                if identity_key in row_keys:
                    raise ValueError("Duplicate advanced request/level/object/feature record")
                row_keys.add(identity_key)
                request, record = by_request[key]
                metadata = catalog.get(row.get("definition_id"), {})
                if (
                    row.get("kind") != request["kind"]
                    or row.get("conversion") != "NONE_NATIVE_CP_DOMAIN"
                    or metadata.get("request") != request
                    or metadata.get("request_id") != key
                    or metadata.get("unit") != row.get("unit")
                    or metadata.get("level") != level
                    or metadata.get("definition_id") != row.get("definition_id")
                    or metadata.get("cp_feature") != row.get("cp_feature")
                    or row.get("definition_id")
                    != "cellprofiler/4.2.8/"
                    + row.get("cp_feature", "")
                    + "/"
                    + level
                    + "/request/"
                    + record["request_sha256"]
                    or row.get("validation") != "CP_NATIVE_NOT_INDEPENDENTLY_VALIDATED"
                    or row.get("status") not in ("OK", "NA")
                ):
                    raise ValueError("Advanced row definition/unit/status mismatch")
                status = row["status"]
                if status == "OK":
                    try:
                        value, cp_value = float(row["value"]), float(row["cp_value"])
                    except (ValueError, TypeError) as exc:
                        raise ValueError("Advanced OK value missing/nonnumeric") from exc
                    if not math.isfinite(value) or value != cp_value:
                        raise ValueError(
                            "Advanced native-domain value unexpectedly converted/nonfinite"
                        )
                elif row.get("value") or not row.get("reason"):
                    raise ValueError("Advanced NA must remain empty with reason")
                sources_json = row.get("source_versions_json")
                if key not in source_strings:
                    if json.loads(sources_json) != [
                        source_by_id[ref] for ref in request.get("images", [])
                    ]:
                        raise ValueError("Advanced row source units/versions mismatch")
                    source_strings[key] = sources_json
                elif sources_json != source_strings[key]:
                    raise ValueError("Advanced row source context changed within request")
                expected_pair = (
                    request.get("images", []) if request["kind"] == "correlation" else []
                )
                if json.loads(row["image_pair_json"]) != expected_pair:
                    raise ValueError("Advanced channel-pair identity mismatch")
                for column, setting in [
                    ("scale_px", "scale"),
                    ("gray_levels", "gray_levels"),
                    ("bins", "bins"),
                ]:
                    if row.get(column, "") != (str(request[setting]) if setting in request else ""):
                        raise ValueError("Advanced scale/bin context mismatch")
                if level == "object":
                    alias = row.get("object_set_alias")
                    entry = sets.get(alias)
                    identity = (
                        row.get("object_set_id"),
                        row.get("cp_object_number"),
                        row.get("original_label"),
                        row.get("canonical_label"),
                    )
                    expected = mapping.get(identity)
                    if (
                        not entry
                        or alias not in request.get("objects", [])
                        or not expected
                        or row["object_set_id"] != entry["object_set_id"]
                        or row.get("object_type") != entry["object_type"]
                        or any(
                            row.get(name) != expected.get(name)
                            for name in ("object_uid", "n_pixels")
                        )
                    ):
                        raise ValueError("Advanced object-set/UID/mapping mismatch")
                elif any(
                    row.get(name) for name in ("object_set_id", "object_uid", "cp_object_number")
                ):
                    raise ValueError("Image-level row carries a fabricated object identity")
                if status == "NA" and (
                    row.get("neighbor_object_uid") or row.get("neighbor_cp_object_number")
                ):
                    raise ValueError("NA neighbor must not resolve a neighbor identity")
                if row.get("neighbor_identity_status") != "RESOLVED" and row.get(
                    "neighbor_object_uid"
                ):
                    raise ValueError("Unresolved neighbor carries a UID")
                if row.get("neighbor_identity_status") == "RESOLVED":
                    neighbor = sets.get(request.get("neighbors"))
                    try:
                        number = int(row["neighbor_cp_object_number"])
                    except (ValueError, TypeError) as exc:
                        raise ValueError("Advanced neighbor number invalid") from exc
                    if (
                        not neighbor
                        or status != "OK"
                        or row["neighbor_object_set_id"] != neighbor["object_set_id"]
                        or number not in neighbor["label_ids"]
                        or row["neighbor_object_uid"]
                        != neighbor["object_set_id"] + ":" + str(number)
                    ):
                        raise ValueError("Advanced neighbor namespace/NA identity mismatch")
                if sum(c["image_rows"] + c["object_rows"] for c in counts.values()) >= 1_000_000:
                    raise ValueError("Advanced record limit exceeded")
                counts[key][level + "_rows"] += 1
                counts[key]["ok_rows" if status == "OK" else "na_rows"] += 1
    for key, actual in counts.items():
        if any(by_request[key][1][name] != value for name, value in actual.items()):
            raise ValueError("Advanced per-request row denominator mismatch")
    for name in ("image_rows", "object_rows", "ok_rows", "na_rows"):
        if summary.get(name) != sum(row[name] for row in counts.values()):
            raise ValueError("Advanced overall row denominator mismatch")
    if output.get("counts", {}).get("advanced") != summary:
        raise ValueError("Advanced output/summary denominator mismatch")
    return {"spec": spec, "summary": summary, "definitions": catalog}

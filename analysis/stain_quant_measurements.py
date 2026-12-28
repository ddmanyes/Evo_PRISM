"""Versioned additive IF measurements. No model, CP, or scientific adoption dependency."""

from __future__ import annotations
import csv
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
from analysis.path_utils import read_back_bytes

SCHEMA = "ep-stainquant-measurements/v1"
MEASUREMENT_FILES = ("measurements_v1.csv", "measurement_manifest_v1.json", "label_mapping_v1.csv")
DEFINITIONS = {
    "mean": "EP-mean-float32-ndi/v1",
    "sum": "EP-sum-float32-float64/v1",
    "n_pixels": "EP-pixel-count-label/v1",
}
COLUMNS = [
    "schema",
    "analysis_id",
    "source_sample_id",
    "image_sha256",
    "original_label",
    "canonical_label",
    "compartment",
    "channel",
    "marker",
    "metric",
    "value",
    "unit",
    "n_pixels",
    "definition_id",
    "image_state",
    "correction_method",
    "status",
    "reason",
]


def _sha(path):
    return hashlib.sha256(read_back_bytes(path)).hexdigest()


def write_measurements(folder, cells, summary):
    """Write all three immutable artifacts before run.complete; fail on inconsistency."""
    folder = Path(folder)
    if any((folder / name).exists() for name in MEASUREMENT_FILES):
        raise ValueError("Versioned measurement artifacts already exist; use a new analysis run.")
    mapping = summary["label_mapping"]
    inverse = {r["canonical_label"]: r["original_label"] for r in mapping}
    if len(inverse) != len(mapping) or len(set(inverse.values())) != len(mapping):
        raise ValueError("Measurement label mapping is not bijective.")
    canonical = [int(v) for v in cells.label]
    if set(canonical) != set(inverse) or len(canonical) != len(inverse):
        raise ValueError("Measurement object IDs do not match the label mapping.")
    correction = summary["correction"]["method"]
    unit = "ADU" if correction == "none" else "ADU_equivalent"
    denominators = {}
    row_count = 0
    with (folder / "label_mapping_v1.csv").open("x", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["original_label", "canonical_label", "mapping_source"]
        )
        writer.writeheader()
        writer.writerows({**r, "mapping_source": summary["label_mapping_source"]} for r in mapping)
    with (folder / "measurements_v1.csv").open("x", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for compartment, prefix in [("nucleus", "nuc"), ("ring", "ring")]:
            counts = cells[prefix + "_n_pixels"]
            denominators[compartment] = {
                "objects": len(cells),
                "nonempty_objects": int((counts > 0).sum()),
                "empty_objects": int((counts == 0).sum()),
                "pixels": int(counts.sum()),
            }
            for cell in cells.to_dict("records"):
                label = int(cell["label"])
                n = int(cell[prefix + "_n_pixels"])
                if n < 0 or int(cell["original_label"]) != inverse[label]:
                    raise ValueError("Measurement identity/pixel count is invalid.")
                for channel, marker in zip(["A", "B"], summary["marker_names"]):
                    values = {
                        "n_pixels": n,
                        "mean": cell[prefix + "_" + channel],
                        "sum": cell[prefix + "_sum_" + channel],
                    }
                    if n and any(not math.isfinite(float(values[k])) for k in ("mean", "sum")):
                        raise ValueError(
                            "Nonfinite measurement from float32 pixels; analysis failed."
                        )
                    if not n and (
                        not math.isnan(float(values["mean"]))
                        or not math.isnan(float(values["sum"]))
                    ):
                        raise ValueError("Empty compartment must retain NA mean/sum.")
                    for metric, value in values.items():
                        missing = not n and metric != "n_pixels"
                        writer.writerow(
                            {
                                "schema": SCHEMA,
                                "analysis_id": summary["analysis_id"],
                                "source_sample_id": summary["source_sample_id"],
                                "image_sha256": summary["provenance"]["image_sha256"],
                                "original_label": inverse[label],
                                "canonical_label": label,
                                "compartment": compartment,
                                "channel": channel,
                                "marker": marker,
                                "metric": metric,
                                "value": ""
                                if missing
                                else (n if metric == "n_pixels" else float(value)),
                                "unit": "pixel"
                                if metric == "n_pixels"
                                else unit + ("*pixel" if metric == "sum" else ""),
                                "n_pixels": n,
                                "definition_id": DEFINITIONS[metric],
                                "image_state": "corrected",
                                "correction_method": correction,
                                "status": "NA" if missing else "OK",
                                "reason": "EMPTY_COMPARTMENT" if missing else "",
                            }
                        )
                        row_count += 1
    manifest = {
        "schema": SCHEMA,
        "analysis_id": summary["analysis_id"],
        "owner": summary["requested_by"],
        "source_sample_id": summary["source_sample_id"],
        "image_state": "corrected",
        "correction": summary["correction"],
        "intensity_unit": unit,
        "input_dtype_policy": "same float32 pixel conversion as existing mean; sum accumulates float64",
        "classification": "existing mean/background/threshold/UNKNOWN semantics unchanged; no sum-based classification",
        "raw_measurements_produced": False,
        "no_correction_meaning": "method=none is the existing corrected float64 passthrough of raw pixels",
        "producer": {
            "helper_sha256": _sha(__file__),
            "numpy_version": importlib.metadata.version("numpy"),
            "scipy_version": importlib.metadata.version("scipy"),
        },
        "definitions": DEFINITIONS,
        "pixel_counts": "counts include every compartment pixel; empty compartment count=0, mean/sum=NA",
        "provenance": summary["provenance"],
        "label_mapping_source": summary["label_mapping_source"],
        "mask_receipt": summary["measurement_masks"],
        "ROI_xywh": summary["ROI_xywh"],
        "source_selection": summary["measurement_source_selection"],
        "physical_um_per_pixel": summary["physical_um_per_pixel"],
        "denominators": denominators,
        "n_candidates": len(cells),
        "rows": row_count,
        "columns": COLUMNS,
        "files": {
            name: _sha(folder / name)
            for name in ["measurements_v1.csv", "label_mapping_v1.csv", "labels.npy"]
        },
        "limits": [
            "engineering quantities; not independent segmentation or positive-call validation",
            "no CP runtime dependency",
        ],
    }
    with (folder / "measurement_manifest_v1.json").open("x", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    return {
        "schema": SCHEMA,
        "files": list(MEASUREMENT_FILES),
        "definitions": DEFINITIONS,
        "image_state": "corrected",
        "rows": row_count,
        "denominators": denominators,
        "manifest_sha256": _sha(folder / "measurement_manifest_v1.json"),
    }

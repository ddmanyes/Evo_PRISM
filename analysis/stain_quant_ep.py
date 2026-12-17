"""Owner-scoped EP fluorescence trial. No inference of scientific validation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import time
import uuid

import numpy as np
import pandas as pd
from PIL import Image
from scipy.spatial import cKDTree
from skimage.segmentation import relabel_sequential

from config import settings
from server.auth import current_identity
from server.identity import Role
from store.factory import get_store
from analysis.run_context import analysis_run
from analysis.path_utils import read_back_bytes
from analysis.tool_registry import register_tool_on_import

MAX_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_SOURCE_ELEMENTS = 32_000_000
MAX_ROI_PIXELS = 4_000_000
MAX_CANDIDATES = 20_000
CLASSES = ("A-B-", "A+B-", "A-B+", "A+B+", "UNKNOWN")
VERSION = "1.2.0-trial"
_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
from analysis.stain_quant_measurements import MEASUREMENT_FILES, write_measurements
from analysis.stain_quant_overlay import OVERLAY_FILES

RESULT_ASSETS = (
    (
        "overview.png",
        "spatial.png",
        "per_cell.csv",
        "descriptive_summary.csv",
        "summary.json",
        "labels.npy",
        "report.html",
        "review_bundle.zip",
    )
    + MEASUREMENT_FILES
    + OVERLAY_FILES
)


class StainQuantError(ValueError):
    pass


def _json(path: Path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )


def _open_read(path):
    # Same bounded visibility retry as EP path_utils, needed on the shared exFAT
    # mount where stat succeeds before open. No retry on other I/O failures.
    for attempt in range(6):
        try:
            return Path(path).open("rb")
        except FileNotFoundError:
            if attempt == 5:
                raise
            time.sleep(0.1 * (attempt + 1))


def _read_json(path):
    return json.loads(read_back_bytes(path))


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with _open_read(path) as f:
        for part in iter(lambda: f.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def _actor():
    actor = current_identity()
    if not actor.permits(Role.ANALYST):
        raise PermissionError("此操作需要analyst以上權限。")
    return actor


def input_root() -> Path:
    return Path(settings.LAB_EXCHANGE_ROOT) / "stain_quant_inputs"


def result_root() -> Path:
    return Path(settings.BIO_DB_ROOT) / "results" / "stain_quant"


def safe_file(path: Path, root: Path) -> Path:
    if not path.is_relative_to(root):
        raise StainQuantError("路徑超出此功能範圍。")
    p = path
    while p != root.parent:
        if p.is_symlink():
            raise StainQuantError("不接受符號連結。")
        if p == root:
            break
        p = p.parent
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise StainQuantError("檔案不存在或路徑不合法。")
    return path


def _identifier(value) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise StainQuantError("ID格式不合法。")
    return value


def input_info(sample_id: str) -> dict:
    actor = _actor()
    sample_id = _identifier(sample_id)
    sample = get_store().get_sample(sample_id)
    if not sample or (actor.role is not Role.ADMIN and sample.get("added_by") != actor.user_id):
        raise PermissionError("影像不存在或無權存取。")
    folder = Path(sample["l3_path"])
    meta = _read_json(safe_file(folder / "input.json", input_root()))
    if meta["sample_id"] != sample_id or (
        actor.role is not Role.ADMIN and meta["owner"] != actor.user_id
    ):
        raise PermissionError("影像不存在或無權存取。")
    path = safe_file(folder / meta["stored_name"], input_root())
    if _sha(path) != meta["sha256"]:
        raise StainQuantError("原始輸入hash已改變，停止分析。")
    return {**meta, "_path": path}


def inspect_file(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == ".npy":
        # Inspect the bounded header before allocating the declared array.
        with _open_read(path) as f:
            version = np.lib.format.read_magic(f)
            reader = {
                (1, 0): np.lib.format.read_array_header_1_0,
                (2, 0): np.lib.format.read_array_header_2_0,
            }.get(version)
            if reader is None:
                raise StainQuantError("NPY僅接受v1/v2數值陣列。")
            shape, _, dtype = reader(f)
            if (
                len(shape) != 2
                or dtype.kind not in "uib"
                or dtype.itemsize > 8
                or math.prod(shape) > MAX_ROI_PIXELS
                or min(shape) <= 0
            ):
                raise StainQuantError("NPY僅接受有限大小的2D整數實例遮罩。")
            if f.tell() + math.prod(shape) * dtype.itemsize != path.stat().st_size:
                raise StainQuantError("NPY實際長度與header不符。")
        return {
            "kind": "mask",
            "series": [{"axes": "YX", "shape": list(shape), "dtype": str(dtype)}],
        }
    if suffix in (".tif", ".tiff"):
        import tifffile
        import xml.etree.ElementTree as ET

        with _open_read(path) as f, tifffile.TiffFile(f) as tf:
            series = [
                {"axes": s.axes, "shape": list(s.shape), "dtype": str(s.dtype)} for s in tf.series
            ]
            if not series or len(series) > 128:
                raise StainQuantError("TIFF沒有可用series或series數超過128。")
            physical = {}
            if tf.ome_metadata:
                try:
                    pixels = ET.fromstring(tf.ome_metadata).find("{*}Image/{*}Pixels")
                    for axis in ["X", "Y"]:
                        if pixels is not None and pixels.get("PhysicalSize" + axis + "Unit") in (
                            "µm",
                            "um",
                        ):
                            physical[axis.lower()] = float(pixels.get("PhysicalSize" + axis))
                except (ValueError, TypeError, ET.ParseError):
                    physical = {}
        return {"kind": "image", "series": series, "physical_um_per_pixel": physical}
    if suffix == ".png":
        with _open_read(path) as f, Image.open(f) as im:
            if im.width * im.height > MAX_ROI_PIXELS:
                raise StainQuantError("PNG超過400萬像素，請先裁切ROI。")
            shape = [im.height, im.width] + ([len(im.getbands())] if len(im.getbands()) > 1 else [])
            mode = im.mode
        return {
            "kind": "image",
            "series": [{"axes": "YXS" if len(shape) == 3 else "YX", "shape": shape, "mode": mode}],
        }
    raise StainQuantError("支援TIFF/OME-TIFF、PNG；既有mask另可用NPY。")


def finish_upload(path: Path, filename: str, sample_id: str) -> dict:
    actor = _actor()
    if not path.stat().st_size or path.stat().st_size > MAX_UPLOAD_BYTES:
        raise StainQuantError("影像為空或超過256MiB。")
    inspected = inspect_file(path)
    meta = {
        "sample_id": sample_id,
        "owner": actor.user_id,
        "original_name": filename,
        "stored_name": path.name,
        "sha256": _sha(path),
        "bytes": path.stat().st_size,
        "created_at": datetime.now(timezone.utc).isoformat(),
        **inspected,
    }
    _json(path.parent / "input.json", meta)
    if not get_store().register_sample(
        sample_id,
        "stain_quant_trial",
        "imaging",
        "fluorescence_trial",
        "UNKNOWN",
        "UNKNOWN",
        str(path.parent),
        actor.user_id,
        "EP fluorescence trial input; immutable file; no independent validation",
    ):
        raise StainQuantError("樣本ID已存在，原始檔未覆寫。")
    return meta


def _frame(meta: dict, series: int, z: int, t: int) -> np.ndarray:
    path = meta["_path"]
    if path.suffix.lower() == ".npy":
        with _open_read(path) as f:
            return np.load(f, allow_pickle=False)[None]
    if path.suffix.lower() == ".png":
        if series or z or t:
            raise StainQuantError("PNG的series/Z/T必須為0。")
        with _open_read(path) as f, Image.open(f) as im:
            if im.mode == "P":
                raise StainQuantError("不接受調色盤PNG作定量，請提供原始通道影像。")
            a = np.asarray(im)
        return np.moveaxis(a, -1, 0) if a.ndim == 3 else a[None]
    import tifffile

    with _open_read(path) as f, tifffile.TiffFile(f) as tf:
        if series < 0 or series >= len(tf.series):
            raise StainQuantError("series超出影像範圍。")
        s = tf.series[series]
        if math.prod(s.shape) > MAX_SOURCE_ELEMENTS:
            raise StainQuantError("series過大，請先轉出單一視野或裁切的多通道TIFF。")
        axes = list(s.axes)
        a = s.asarray()
    for axis, value in [("T", t), ("Z", z)]:
        if axis in axes:
            idx = axes.index(axis)
            if value < 0 or value >= a.shape[idx]:
                raise StainQuantError(axis + "索引超出範圍。")
            a = np.take(a, value, axis=idx)
            axes.pop(idx)
        elif value:
            raise StainQuantError("此影像沒有" + axis + "軸。")
    for axis in list(axes):
        if axis not in ("Y", "X", "C", "S"):
            idx = axes.index(axis)
            if a.shape[idx] != 1:
                raise StainQuantError(
                    "通道軸不明：" + "".join(axes) + "；請轉存有明確CYX/YXC軸的TIFF。"
                )
            a = np.take(a, 0, axis=idx)
            axes.pop(idx)
    if axes.count("Y") != 1 or axes.count("X") != 1 or ("C" in axes and "S" in axes):
        raise StainQuantError("影像軸格式不支援。")
    channel = "C" if "C" in axes else "S" if "S" in axes else None
    order = [axes.index(k) for k in ([channel] if channel else []) + ["Y", "X"]]
    a = a.transpose(order)
    return a if channel else a[None]


def _finite_image(a):
    if a.dtype.kind not in "uif" or not np.isfinite(a).all() or (a < 0).any():
        raise StainQuantError("影像必須是有限、非負的數值；不接受NaN/Inf。")


def _params(args: dict) -> dict:
    p = {
        "sample_id": _identifier(args.get("sample_id")),
        "series": args.get("series", 0),
        "z": args.get("z", 0),
        "t": args.get("t", 0),
        "dna_channel": args.get("dna_channel", 0),
        "marker_A_channel": args.get("marker_A_channel", 1),
        "marker_B_channel": args.get("marker_B_channel", 2),
        "marker_A_name": args.get("marker_A_name", "CD11B"),
        "marker_B_name": args.get("marker_B_name", "CD16"),
        "method": args.get("method", "cellpose"),
        "ring_px": args.get("ring_px", 4),
        "roi": args.get("roi"),
        "mask_sample_id": args.get("mask_sample_id"),
        "flat_sample_id": args.get("flat_sample_id"),
        "dark_sample_id": args.get("dark_sample_id"),
        "threshold_A": args.get("threshold_A"),
        "threshold_B": args.get("threshold_B"),
        "background_mode": args.get("background_mode", "none"),
    }
    for key in [
        "series",
        "z",
        "t",
        "dna_channel",
        "marker_A_channel",
        "marker_B_channel",
        "ring_px",
    ]:
        if isinstance(p[key], bool) or not isinstance(p[key], int) or p[key] < 0:
            raise StainQuantError(key + "必須為非負整數。")
    if not 1 <= p["ring_px"] <= 12:
        raise StainQuantError("ring_px範圍為1至12。")
    if len({p[k] for k in ["dna_channel", "marker_A_channel", "marker_B_channel"]}) != 3:
        raise StainQuantError("DNA與兩標記需使用三個不同通道。")
    for key in ["marker_A_name", "marker_B_name"]:
        if (
            not isinstance(p[key], str)
            or not p[key].strip()
            or len(p[key]) > 40
            or any(ord(c) < 32 for c in p[key])
        ):
            raise StainQuantError("標記名稱需為1至40字且不得含控制字元。")
        p[key] = p[key].strip()
    if p["marker_A_name"].casefold() == p["marker_B_name"].casefold():
        raise StainQuantError("兩個標記名稱不得相同。")
    if p["method"] not in ["cellpose", "classical", "provided_mask"] or p[
        "background_mode"
    ] not in ["none", "local"]:
        raise StainQuantError("分割或背景方法不支援。")
    if (p["method"] == "provided_mask") != bool(p["mask_sample_id"]):
        raise StainQuantError("provided_mask需要既有mask；其他方法不可同時提供mask。")
    if bool(p["flat_sample_id"]) != bool(p["dark_sample_id"]):
        raise StainQuantError("flat與dark需成對提供。")
    for key in ["threshold_A", "threshold_B"]:
        if p[key] is not None and (
            isinstance(p[key], bool)
            or not isinstance(p[key], (int, float))
            or not math.isfinite(p[key])
            or p[key] < 0
        ):
            raise StainQuantError("門檻需為有限非負值。")
    return p


def _crop(frame, roi):
    if roi is None:
        box = (0, 0, frame.shape[2], frame.shape[1])
    else:
        if (
            not isinstance(roi, list)
            or len(roi) != 4
            or any(isinstance(v, bool) or not isinstance(v, int) for v in roi)
        ):
            raise StainQuantError("ROI需為[x,y,width,height]整數陣列。")
        box = tuple(roi)
    x, y, w, h = box
    if (
        min(x, y) < 0
        or min(w, h) < 16
        or x + w > frame.shape[2]
        or y + h > frame.shape[1]
        or w * h > MAX_ROI_PIXELS
    ):
        raise StainQuantError("ROI超出範圍或大小需介於16×16與400萬像素。")
    return frame[:, y : y + h, x : x + w], box


def cellpose_status() -> dict:
    model_dir = Path(
        os.environ.get("CELLPOSE_LOCAL_MODELS_PATH", str(Path.home() / ".cellpose/models"))
    )
    weights = model_dir / "cpsam_v2"
    try:
        version = importlib.metadata.version("cellpose")
    except importlib.metadata.PackageNotFoundError:
        version = None
    return {
        "available": bool(version and weights.is_file()),
        "model": "cpsam_v2",
        "version": version,
        "weight_path": str(weights),
    }


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    return None if isinstance(value, float) and not math.isfinite(value) else value


def _compute_quantification(p: dict, source: dict):
    raw_full = _frame(source, p["series"], p["z"], p["t"])
    _finite_image(raw_full)
    channels = [p["dna_channel"], p["marker_A_channel"], p["marker_B_channel"]]
    if max(channels) >= raw_full.shape[0]:
        raise StainQuantError("通道編號超出影像範圍（由0起算）。")
    raw, box = _crop(raw_full, p["roi"])
    raw = raw[channels]
    corrected = raw.astype(np.float64)
    provenance = {
        "image_sha256": source["sha256"],
        "image_sample_id": p["sample_id"],
        "producer_source_sha256": _sha(Path(__file__)),
        "core_source_sha256": _sha(Path(__file__).with_name("stain_quant_image.py")),
    }
    correction = {"method": "none", "background_subtraction": p["background_mode"]}
    if p["flat_sample_id"]:
        profiles = []
        for key in ["flat_sample_id", "dark_sample_id"]:
            item = input_info(p[key])
            frame = _frame(item, 0, 0, 0)
            if frame.shape != raw_full.shape:
                raise StainQuantError("照明profile需與選取series的完整CYX維度相同。")
            profiles.append(_crop(frame, list(box))[0][channels].astype(np.float64))
            provenance[key + "_sha256"] = item["sha256"]
        flat, dark = profiles
        if not np.isfinite(flat).all() or not np.isfinite(dark).all() or (flat <= 0).any():
            raise StainQuantError("flat需為有限正值，dark需為有限值。")
        unclip = (raw.astype(np.float64) - dark) / flat
        ceiling = float(np.iinfo(raw.dtype).max) if raw.dtype.kind in "ui" else None
        corrected = np.clip(unclip, 0, ceiling)
        correction.update(
            method="clip((raw-dark)/flat,0,detector_max)",
            n_clipped_low=int((unclip < 0).sum()),
            n_clipped_high=int((unclip > ceiling).sum()) if ceiling is not None else 0,
        )
    from analysis.stain_quant_image import (
        segment_nuclei,
        measure_cells,
        classify_positive,
        CallParams,
        tissue_mask,
        background_stats,
        signal_to_noise,
    )
    from skimage.segmentation import expand_labels

    if p["method"] == "provided_mask":
        item = input_info(p["mask_sample_id"])
        mask = _frame(item, 0, 0, 0)
        if (
            mask.shape != (1, raw_full.shape[1], raw_full.shape[2])
            or mask.dtype.kind not in "uib"
            or mask.max() > MAX_ROI_PIXELS
        ):
            raise StainQuantError("mask需為與原影像同尺寸的2D非負整數標籤。")
        labels0 = _crop(mask, list(box))[0][0]
        if labels0.dtype.kind == "i" and (labels0 < 0).any():
            raise StainQuantError("mask不可含負標籤。")
        labels, forward, inverse = relabel_sequential(labels0)
        original_ids = np.unique(labels0)
        original_ids = original_ids[original_ids > 0]
        label_mapping = [
            {"original_label": int(value), "canonical_label": int(forward[value])}
            for value in original_ids
        ]
        if any(int(inverse[r["canonical_label"]]) != r["original_label"] for r in label_mapping):
            raise StainQuantError("遮罩標籤雙射不一致，停止分析。")
        label_mapping_source = "provided_mask_original_to_canonical"
        labels = labels.astype(np.int32)
        provenance["mask_sha256"] = item["sha256"]
        provenance["segmentation_evidence"] = (
            "provided-mask replay; not human GT or a new segmentation run"
        )
    else:
        if p["method"] == "cellpose":
            status = cellpose_status()
            if not status["available"]:
                raise StainQuantError("Cellpose cpsam_v2本機權重未備妥；不會自動下載或切換方法。")
            provenance["cellpose"] = {**status, "weight_sha256": _sha(Path(status["weight_path"]))}
        labels = segment_nuclei(corrected[0], method=p["method"], gpu=False)
        provenance["segmentation_evidence"] = (
            "new " + p["method"] + " segmentation; accuracy NOT_VALIDATED"
        )
        label_mapping = [
            {"original_label": int(value), "canonical_label": int(value)}
            for value in np.unique(labels)
            if value > 0
        ]
        label_mapping_source = "segmentation_output_identity"
    if int(labels.max()) > MAX_CANDIDATES:
        raise StainQuantError("候選超過20000，請裁切較小ROI。")
    cells = measure_cells(labels, {"A": corrected[1], "B": corrected[2]}, ring_px=p["ring_px"])
    thresholds, backgrounds = {}, {}
    for idx, marker in [(1, "A"), (2, "B")]:
        bg = 0.0
        if p["background_mode"] == "local":
            tm = tissue_mask(*corrected)
            bg = background_stats(
                corrected[idx], (expand_labels(labels, distance=p["ring_px"]) > 0) | ~tm
            )[0]
            if not math.isfinite(bg):
                raise StainQuantError(
                    "局部背景像素不足，無法估計；請檢查影像或明確選擇不扣背景的新分析。"
                )
        backgrounds[marker] = bg
        if len(cells):
            cells, thresholds[marker] = classify_positive(
                cells,
                marker,
                bg,
                CallParams(compartment="ring", threshold=p["threshold_" + marker]),
            )
        else:
            for suffix in ["signal", "pos"]:
                cells[marker + "_" + suffix] = pd.Series(dtype=float)
            cells[marker + "_reason"] = pd.Series(dtype=str)
            thresholds[marker] = None
    a, b = cells.A_pos, cells.B_pos
    cells["class"] = np.select(
        [a.eq(0) & b.eq(0), a.eq(1) & b.eq(0), a.eq(0) & b.eq(1), a.eq(1) & b.eq(1)],
        CLASSES[:4],
        default="UNKNOWN",
    )
    physical = source.get("physical_um_per_pixel", {})
    if p["series"] != 0:
        physical = {}  # series0 OME calibration is never silently borrowed by another series.
    if any(not math.isfinite(physical.get(k, 0)) or physical.get(k, 0) <= 0 for k in ["x", "y"]):
        physical = {}
    cells["nucleus_area_um2"] = cells.area * physical["x"] * physical["y"] if physical else np.nan
    if len(cells) >= 2:
        xy = cells[["cx", "cy"]].to_numpy() * (
            [physical["x"], physical["y"]] if physical else [1, 1]
        )
        cells["nearest_candidate_distance"] = cKDTree(xy).query(xy, k=2)[0][:, 1]
    else:
        cells["nearest_candidate_distance"] = np.nan
    n = len(cells)
    counts = {c: int(cells["class"].eq(c).sum()) for c in CLASSES}
    assert sum(counts.values()) == n
    known = n - counts["UNKNOWN"]
    marker_calls = {
        m: {
            "positive": int(cells[m + "_pos"].eq(1).sum()),
            "negative": int(cells[m + "_pos"].eq(0).sum()),
            "UNKNOWN": int(cells[m + "_pos"].isna().sum()),
        }
        for m in ["A", "B"]
    }
    descriptive = []
    for population, sub in [
        ("all_candidates", cells),
        ("nonborder_candidates", cells[~cells.touches_border.astype(bool)]),
    ]:
        for col in [
            "nuc_A",
            "ring_A",
            "nuc_B",
            "ring_B",
            "nucleus_area_um2",
            "nearest_candidate_distance",
        ]:
            values = sub[col].dropna().to_numpy(dtype=float)
            q1, med, q3 = np.quantile(values, [0.25, 0.5, 0.75]) if len(values) else [None] * 3
            descriptive.append(
                {
                    "population": population,
                    "measurement": col,
                    "n": len(sub),
                    "n_valid": len(values),
                    "n_missing": len(sub) - len(values),
                    "q1": q1,
                    "median": med,
                    "q3": q3,
                    "mean": float(values.mean()) if len(values) else None,
                    "sd_sample": float(values.std(ddof=1)) if len(values) > 1 else None,
                }
            )
    detector_max = float(np.iinfo(raw.dtype).max) if raw.dtype.kind in "ui" else None
    qc = {
        "n_candidates": n,
        "n_border": int(cells.touches_border.sum()),
        "dna_SNR_exploratory": signal_to_noise(raw[0]),
        "detector_saturation_fraction": {
            m: float((raw[i] >= detector_max).mean()) if detector_max is not None else None
            for i, m in enumerate(["DNA", "A", "B"])
        },
    }
    summary = _json_safe(
        {
            "state": "TRIAL_NOT_INDEPENDENTLY_VALIDATED",
            "method": p["method"],
            "marker_names": [p["marker_A_name"], p["marker_B_name"]],
            "n_candidates": n,
            "counts": counts,
            "n_joint_known": known,
            "double_positive_fraction_all": counts["A+B+"] / n if n else None,
            "double_positive_fraction_joint_known": counts["A+B+"] / known if known else None,
            "unknown_fraction_all": counts["UNKNOWN"] / n if n else None,
            "per_marker_calls": marker_calls,
            "thresholds": thresholds,
            "unknown_band_fraction": 0.15,
            "backgrounds": backgrounds,
            "correction": correction,
            "physical_um_per_pixel": physical or None,
            "distance_unit": "um" if physical else "px",
            "ROI_xywh": box,
            "QC": qc,
            "descriptive": descriptive,
            "provenance": provenance,
            "not_run": {
                "PQ_RQ_SQ_Recall": "no human instance GT",
                "between_group_p_CI_SEM": "no independent biological sample/group design",
            },
            "limits": [
                "model candidates, not confirmed cells",
                "perinuclear ring is a proxy, not whole-cell boundary",
                "UNKNOWN retained; no calibrated probability",
                "no negative-control calibration or spillover correction",
                "one ROI, not biological replication",
                "neighbor distances within crop, no edge correction",
            ],
        }
    )
    original_by_canonical = {r["canonical_label"]: r["original_label"] for r in label_mapping}
    cells["original_label"] = cells.label.map(original_by_canonical).astype(np.int64)
    summary.update(
        label_mapping=label_mapping,
        label_mapping_source=label_mapping_source,
        measurement_masks=cells.attrs["measurement_masks"],
        measurement_source_selection={
            k: p[k]
            for k in [
                "series",
                "z",
                "t",
                "dna_channel",
                "marker_A_channel",
                "marker_B_channel",
                "ring_px",
            ]
        },
    )
    return raw, corrected, labels, cells, summary


def _register_preserved(run, source, kind, label, subtype):
    # The existing registry may move and unlink large artifacts during overflow.
    # Give it a separate copy; the owner-scoped result/review paths stay immutable.
    stage = source.parent / "artifact_staging"
    stage.mkdir(exist_ok=True)
    target = stage / source.name
    with _open_read(source) as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    _sha(target)  # verify the copy is readable before artifact registration
    run.artifact(target, kind, label, subtype)


@register_tool_on_import(
    tool_name="bio_run_stain_quant",
    version=VERSION,
    description="EP螢光影像定量試用；保留UNKNOWN及明確分母，不宣稱品質驗收。",
    backfill_on_return=False,
)
def run_quantification(args: dict) -> dict:
    actor = _actor()
    p = _params(args)
    source = input_info(p["sample_id"])
    params = {
        **p,
        "image_sha256": source["sha256"],
        "producer_source_sha256": _sha(Path(__file__)),
        "core_source_sha256": _sha(Path(__file__).with_name("stain_quant_image.py")),
        "trial": True,
    }
    with analysis_run(
        p["sample_id"],
        "stain_quant",
        params=params,
        requested_by=actor.user_id,
        tool_name="bio_run_stain_quant",
        strict_artifacts=True,
        short_connections=True,
    ) as run:
        raw, corrected, labels, cells, summary = _compute_quantification(p, source)
        n, counts = summary["n_candidates"], summary["counts"]
        folder = result_root() / run.analysis_id
        folder.mkdir(parents=True, exist_ok=False)
        summary.update(
            analysis_id=run.analysis_id, requested_by=actor.user_id, source_sample_id=p["sample_id"]
        )
        cells.to_csv(folder / "per_cell.csv", index=False)
        pd.DataFrame(summary["descriptive"]).to_csv(folder / "descriptive_summary.csv", index=False)
        np.save(folder / "labels.npy", labels)
        summary["measurements"] = write_measurements(folder, cells, summary)
        _json(folder / "summary.json", summary)
        from analysis.stain_quant_render import render_result

        render_result(folder, raw, corrected, labels, cells, summary)
        for name, kind, subtype in [
            ("per_cell.csv", "csv", "stain_quant_per_cell"),
            ("descriptive_summary.csv", "csv", "stain_quant_descriptive"),
            ("summary.json", "json", "stain_quant_qc"),
            ("labels.npy", "npy", "stain_quant_labels"),
            ("overview.png", "png", "stain_quant_overview"),
            ("spatial.png", "png", "stain_quant_spatial"),
            ("review_bundle.zip", "zip", "stain_quant_review_bundle"),
            ("report.html", "html", "stain_quant_report"),
        ]:
            _register_preserved(run, folder / name, kind, name, subtype)
        for name, kind, subtype in [
            ("measurements_v1.csv", "csv", "stain_quant_measurements_v1"),
            ("measurement_manifest_v1.json", "json", "stain_quant_measurement_manifest_v1"),
            ("label_mapping_v1.csv", "csv", "stain_quant_label_mapping_v1"),
        ]:
            _register_preserved(run, folder / name, kind, name, subtype)
        for name, kind, subtype in [
            ("mask_overlay_v1.html", "html", "stain_quant_mask_overlay_v1"),
            ("mask_overlay.png", "png", "stain_quant_mask_overlay"),
            ("mask_overlay_manifest_v1.json", "json", "stain_quant_mask_overlay_manifest_v1"),
        ]:
            _register_preserved(run, folder / name, kind, name, subtype)
        run.complete(
            folder / "report.md",
            f"螢光定量試用：{n}候選，雙陽{counts['A+B+']}，UNKNOWN{counts['UNKNOWN']}；品質未獨立驗證。",
            summary_metrics={
                "n_candidates": n,
                "n_double_positive": counts["A+B+"],
                "n_unknown": counts["UNKNOWN"],
                "validation_status": "UNVALIDATED",
            },
        )
    return {
        "analysis_id": run.analysis_id,
        "state": summary["state"],
        "n_candidates": n,
        "counts": counts,
        "result_url": "/stain-quant?analysis_id=" + run.analysis_id,
        "review_url": "/stain-quant/review/" + run.analysis_id,
    }


def execute_stain_quant(args: dict) -> str:
    return json.dumps(run_quantification(args), ensure_ascii=False)


def owned_run(analysis_id: str) -> tuple[dict, Path]:
    _identifier(analysis_id)
    actor = current_identity()
    with get_store().read_conn() as con:
        row = con.execute(
            "SELECT sample_id, result_path, requested_by, status, analysis_type FROM analysis_history WHERE analysis_id = ?",
            [analysis_id],
        ).fetchone()
    if (
        not row
        or row[4] != "stain_quant"
        or row[3] != "completed"
        or (actor.role is not Role.ADMIN and row[2] != actor.user_id)
    ):
        raise PermissionError("分析不存在或無權存取。")
    folder = result_root() / analysis_id
    summary = _read_json(safe_file(folder / "summary.json", result_root()))
    if summary["analysis_id"] != analysis_id or summary["requested_by"] != row[2]:
        raise StainQuantError("分析來源不一致。")
    return summary, folder


def get_stain_result(args: dict) -> str:
    summary, folder = owned_run(str(args.get("analysis_id", "")))
    reviews = []
    for p in sorted((folder / "reviews").glob("*.json")):
        record = _read_json(safe_file(p, folder / "reviews"))
        reviews.append(
            {
                k: record[k]
                for k in ["review_id", "source_kind", "submitted_by", "n_complete", "created_at"]
            }
        )
    return json.dumps(
        {
            "summary": summary,
            "reviews": reviews,
            "review_url": "/stain-quant/review/" + summary["analysis_id"],
            "assets": [
                name
                for name in RESULT_ASSETS
                if (folder / name).is_file() and not (folder / name).is_symlink()
            ],
        },
        ensure_ascii=False,
    )


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise StainQuantError("核對文字欄位格式或長度不符。")
    return value


@register_tool_on_import(
    tool_name="bio_submit_stain_review",
    version=VERSION,
    description="另存EP螢光人工核對版本；QA明確隔離，不自動形成獨立真值。",
    backfill_on_return=False,
)
def submit_stain_review(args: dict) -> dict:
    actor = _actor()
    summary, folder = owned_run(str(args.get("analysis_id", "")))
    x = args.get("review")
    if not isinstance(x, dict) or len(json.dumps(x)) > 5_000_000:
        raise StainQuantError("核對JSON格式不符或超過5MB。")
    dataset = _read_json(safe_file(folder / "review/dataset.json", result_root()))
    if (
        x.get("schema") != "stainquant-manual-review/v1"
        or x.get("dataset_id") != dataset["id"]
        or x.get("dataset_signature") != dataset["signature"]
    ):
        raise StainQuantError("核對資料不屬於此分析/圖卡版本。")
    reviewer = x.get("reviewer", {})
    if not isinstance(reviewer, dict):
        raise StainQuantError("核對者格式不符。")
    kind = x.get("source_kind")
    if (kind, reviewer.get("type")) not in [
        ("user_manual", "human_self_review"),
        ("qa_test", "test"),
    ]:
        raise StainQuantError("AI、來源不明或混用QA/human資料不能當人工核對。")
    if not _text(reviewer.get("id"), 160).strip() or not _text(reviewer.get("name"), 80).strip():
        raise StainQuantError("缺少核對者身份。")
    records = x.get("records")
    if not isinstance(records, list) or len(records) != len(dataset["cards"]):
        raise StainQuantError("核對項目數量不符。")
    expected = {c["review_id"]: c for c in dataset["cards"]}
    seen, complete = set(), 0
    for r in records:
        if not isinstance(r, dict) or r.get("review_id") not in expected or r["review_id"] in seen:
            raise StainQuantError("核對ID重複或不符。")
        seen.add(r["review_id"])
        if r.get("image_sha256") != expected[r["review_id"]]["sha256"]:
            raise StainQuantError("圖卡hash不符。")
        for field, allowed in [
            ("marker_A_call", ["", "positive", "negative", "UNKNOWN"]),
            ("marker_B_call", ["", "positive", "negative", "UNKNOWN"]),
            ("segmentation_usable", ["", "usable", "unusable", "uncertain"]),
        ]:
            if r.get(field) not in allowed:
                raise StainQuantError("核對選項不合法。")
        _text(r.get("reason"), 4000)
        at = _text(r.get("reviewed_at"), 80)
        if at:
            try:
                datetime.fromisoformat(at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise StainQuantError("核對完成時間不合法。") from exc
            if not all(r[k] for k in ["marker_A_call", "marker_B_call", "segmentation_usable"]):
                raise StainQuantError("未填欄位不能當完成。")
            complete += 1
    annotations = x.get("annotations")
    if not isinstance(annotations, list) or len(annotations) > 5000:
        raise StainQuantError("圈選修正格式不符。")
    known_ids = {c["id"] for c in dataset["candidates"]}
    seen = set()
    for a in annotations:
        if not isinstance(a, dict) or a.get("type") not in ["missed_point", "flag_false_positive"]:
            raise StainQuantError("修正種類不合法。")
        aid = _text(a.get("id"), 160)
        if not aid or aid in seen:
            raise StainQuantError("修正ID重複或空白。")
        seen.add(aid)
        for axis, bound in [("x", dataset["width"]), ("y", dataset["height"])]:
            v = a.get(axis)
            if (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                or not 0 <= v < bound
            ):
                raise StainQuantError("修正座標超出ROI。")
        if a["type"] == "flag_false_positive" and a.get("candidate_id") not in known_ids:
            raise StainQuantError("找不到標記的原候選。")
        _text(a.get("note", ""), 4000)
    # Keep raw events for provenance only; they never authenticate a human or prove independence.
    if not isinstance(x.get("events"), list) or len(x["events"]) > 30000:
        raise StainQuantError("變更紀錄格式不符。")
    review_id = uuid.uuid4().hex
    record = {
        "review_id": review_id,
        "source_analysis_id": summary["analysis_id"],
        "source_kind": kind,
        "submitted_by": actor.user_id,
        "n_complete": complete,
        "n_cards": len(records),
        "human_truth_status": "SELF_REPORTED_NOT_INDEPENDENT_GT"
        if kind == "user_manual"
        else "QA_ONLY_NOT_HUMAN_LABELS",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "review": x,
    }
    with analysis_run(
        summary["source_sample_id"],
        "stain_quant_review" if kind == "user_manual" else "stain_quant_review_qa",
        params={
            "parent_analysis_id": summary["analysis_id"],
            "source_kind": kind,
            "review_id": review_id,
        },
        requested_by=actor.user_id,
        parent_analysis_id=summary["analysis_id"],
        tool_name="bio_submit_stain_review",
        strict_artifacts=True,
        short_connections=True,
    ) as run:
        parent = folder / "reviews"
        parent.mkdir(exist_ok=True)
        path = parent / (review_id + ".json")
        if path.exists():
            raise StainQuantError("核對版本已存在，不可覆寫。")
        _json(path, record)
        _register_preserved(run, path, "json", "螢光核對版本 " + kind, "stain_quant_review")
        run.complete(path, f"{kind}：{complete}/{len(records)}圖卡核對；不自動視為獨立人工真值。")
    return {
        "analysis_id": run.analysis_id,
        "review_id": review_id,
        "source_kind": kind,
        "n_complete": complete,
        "human_truth_status": record["human_truth_status"],
    }


def execute_stain_review(args: dict) -> str:
    return json.dumps(submit_stain_review(args), ensure_ascii=False)

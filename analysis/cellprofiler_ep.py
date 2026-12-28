"""EP Phase1 CellProfiler: owner-scoped fixed masks, N raw channels, real queue/CP."""

from pathlib import Path
import csv
import hashlib
import json
import math
import shutil

import numpy as np
from PIL import Image
from config import settings
from server.auth import current_identity
from server.identity import Role
from server.cellprofiler_schema import (
    RUN_SCHEMA,
    validate_processing,
    validate_object_source,
    validate_advanced,
)
from store.factory import get_store
from analysis.run_context import analysis_run
from analysis.tool_registry import register_tool_on_import
from analysis import stain_quant_ep as sq
from analysis import cellprofiler_bridge as bridge

VERSION = "1.3.0-phase4"
MAX_ROWS = 2_000_000


def result_root():
    return Path(settings.BIO_DB_ROOT) / "results" / "cellprofiler"


def params(args):
    import jsonschema

    public = {k: v for k, v in args.items() if k not in ("requested_by", "_job_id", "_lease_owner")}
    try:
        jsonschema.validate(public, RUN_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ValueError("CellProfiler參數格式不符：" + exc.message) from exc
    if not public["intensity"] and not public["shape"] and not public.get("advanced"):
        raise ValueError("至少選一種強度或形態量測。")
    channels = public["channels"]
    if len({c["id"] for c in channels}) != len(channels) or len(
        {c["index"] for c in channels}
    ) != len(channels):
        raise ValueError("通道ID與index不可重複。")
    for ch in channels:
        if not ch["marker"].strip() or any(ord(c) < 32 for c in ch["marker"]):
            raise ValueError("標記名稱不可為空白或控制字元。")
    if "processing" in public:
        validate_processing(public["processing"], channels)
    if "object_source" in public:
        validate_object_source(public["object_source"], channels, public.get("processing"))
    if public.get("object_source", {}).get("mode") == "none" and (
        not public.get("advanced") or public["intensity"] or public["shape"]
    ):
        raise ValueError("none僅供image-level advanced，intensity需空且shape=false。")
    if "advanced" in public:
        source = public.get("object_source")
        if source and source["mode"] == "provided_masks" and public.get("source_analysis_id"):
            _, folder = sq.owned_run(public["source_analysis_id"])
            has_ring = public.get("include_ring", True)
        else:
            has_ring = bool(public.get("ring_sample_id"))
        validate_advanced(public["advanced"], channels, source, public.get("processing"), has_ring)
    return public


def preflight(args):
    p = params(args)
    sq._actor()
    if p.get("source_analysis_id"):
        summary, folder = sq.owned_run(p["source_analysis_id"])
        sq.input_info(summary["source_sample_id"])
    else:
        for key in ("sample_id", "mask_sample_id", "ring_sample_id"):
            if p.get(key):
                sq.input_info(p[key])
    return p


def _mask(a, shape):
    if (
        a.ndim != 2
        or a.shape != shape
        or a.dtype.kind not in "iu"
        or np.any(a < 0)
        or (a.size and int(a.max()) > np.iinfo(np.int64).max)
    ):
        raise ValueError("遮罩需同域2D非負整數標籤。")
    return a.astype(np.int64)


def _maskhash(a):
    return hashlib.sha256(np.ascontiguousarray(a, dtype=np.int32).tobytes()).hexdigest()


def prepare_inputs(p):
    """Return immutable snapshots + actual source receipt, never caller unit/state."""
    tracked = []
    if p.get("source_analysis_id"):
        summary, folder = sq.owned_run(p["source_analysis_id"])
        mp = sq.safe_file(folder / "measurement_manifest_v1.json", sq.result_root())
        measured = sq._read_json(mp)
        if bridge.sha(mp) != summary.get("measurements", {}).get("manifest_sha256"):
            raise ValueError("來源量測manifest hash不一致。")
        for name, digest in measured["files"].items():
            file = sq.safe_file(folder / name, sq.result_root())
            if bridge.sha(file) != digest:
                raise ValueError("來源量測artifact hash不一致。")
            tracked.append((file, digest))
        source = sq.input_info(summary["source_sample_id"])
        if (
            source["sha256"] != summary["provenance"]["image_sha256"]
            or measured["analysis_id"] != summary["analysis_id"]
        ):
            raise ValueError("來源影像／analysis身份不一致。")
        selection = measured["source_selection"]
        series, z, t = [selection[k] for k in ("series", "z", "t")]
        roi = list(measured["ROI_xywh"])
        full = sq._frame(source, series, z, t)
        image, box = sq._crop(full, roi)
        with sq._open_read(sq.safe_file(folder / "labels.npy", sq.result_root())) as f:
            canonical = _mask(np.load(f, allow_pickle=False), image.shape[1:])
        receipt = measured["mask_receipt"]
        if _maskhash(canonical) != receipt["nucleus_sha256"]:
            raise ValueError("來源核遮罩pixel hash不一致。")
        with sq._open_read(sq.safe_file(folder / "label_mapping_v1.csv", sq.result_root())) as raw:
            import io

            rows = list(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8")))
        mapping = {int(r["canonical_label"]): int(r["original_label"]) for r in rows}
        if (
            len(mapping) != len(rows)
            or len(set(mapping.values())) != len(rows)
            or any(k <= 0 or v <= 0 or v > np.iinfo(np.int64).max for k, v in mapping.items())
            or set(mapping) != set(int(v) for v in np.unique(canonical) if v)
        ):
            raise ValueError("來源original/canonical mapping非完整雙射。")
        nucleus = np.zeros_like(canonical)
        for key, value in mapping.items():
            nucleus[canonical == key] = value
        ring = None
        if p.get("include_ring", True):
            from skimage.segmentation import expand_labels

            expanded = expand_labels(canonical.astype(np.int32), distance=selection["ring_px"])
            cring = np.where(canonical == 0, expanded, 0).astype(np.int32)
            if _maskhash(cring) != receipt["ring_sha256"]:
                raise ValueError("來源環遮罩pixel hash不一致。")
            ring = np.zeros_like(nucleus)
            for key, value in mapping.items():
                ring[cring == key] = value
        reference = {
            "kind": "stain-analysis-fixed-masks-raw-remeasurement",
            "analysis_id": summary["analysis_id"],
            "measurement_manifest_sha256": bridge.sha(mp),
            "source_image_sha256": source["sha256"],
            "source_correction": summary["correction"],
            "evidence": "Existing canonical masks restored to original IDs; raw channels re-read; no segmentation; previous correction not applied to this new raw CP analysis",
        }
        tracked += [
            (mp, bridge.sha(mp)),
            (folder / "summary.json", bridge.sha(folder / "summary.json")),
        ]
        if p.get("object_source", {}).get("mode") in ("segmentation", "none"):
            reference["kind"] = "stain-analysis-raw-image-for-new-cp-segmentation"
            reference["evidence"] = (
                "Existing image/plane/ROI provenance; previous masks are not used as new segmentation output; biological quality NOT_VALIDATED"
            )
        segmentation_id = summary["analysis_id"]
        ring_definition = (
            "reconstructed exact provided perinuclear ring; not observed cell membrane"
        )
    else:
        source = sq.input_info(p["sample_id"])
        if source["kind"] != "image":
            raise ValueError("sample_id必須是影像。")
        series, z, t = [p.get(k, 0) for k in ("series", "z", "t")]
        full = sq._frame(source, series, z, t)
        image, box = sq._crop(full, p.get("roi"))
        masks = []
        for key in ("mask_sample_id", "ring_sample_id"):
            if not p.get(key):
                masks.append(None)
                continue
            item = sq.input_info(p[key])
            rawmask = sq._frame(item, 0, 0, 0)
            if rawmask.shape != (1, *full.shape[1:]):
                raise ValueError("提供遮罩需與原圖同尺寸。")
            masks.append(_mask(sq._crop(rawmask, list(box))[0][0], image.shape[1:]))
            tracked.append((item["_path"], item["sha256"]))
        nucleus, ring = masks
        if ring is not None and not p.get("include_ring", True):
            raise ValueError("已提供ring時不可取消include_ring。")
        reference = {
            "kind": "raw-image-for-cp-segmentation"
            if p.get("object_source", {}).get("mode") in ("segmentation", "none")
            else "provided-mask",
            "analysis_id": None,
            "source_image_sha256": source["sha256"],
            "nucleus_sample_id": p.get("mask_sample_id"),
            "ring_sample_id": p.get("ring_sample_id"),
            "evidence": "No provided masks; new traditional CP object-source segmentation; biological quality NOT_VALIDATED"
            if p.get("object_source", {}).get("mode") in ("segmentation", "none")
            else "Provided immutable masks; no segmentation; not human GT",
        }
        segmentation_id = p.get("mask_sample_id")
        ring_definition = "provided perinuclear mask; not observed cell membrane"
    if p.get("object_source", {}).get("mode") == "none":
        reference["kind"] = "raw-image-for-cp-image-advanced"
        reference["evidence"] = (
            "Image-level CP advanced; no object sets, masks or segmentation requested; biological quality NOT_VALIDATED"
        )
    sq._finite_image(image)
    if image.dtype not in [np.dtype(v) for v in ("uint8", "uint16", "float32", "float64")]:
        raise ValueError("Phase1影像需uint8/uint16/float32/float64，不靜默轉型。")
    if (
        image.size > sq.MAX_SOURCE_ELEMENTS
        or max(c["index"] for c in p["channels"]) >= image.shape[0]
    ):
        raise ValueError("影像過大或通道index超出範圍。")
    ids = set(int(v) for v in np.unique(nucleus) if v) if nucleus is not None else set()
    if len(ids) > sq.MAX_CANDIDATES:
        raise ValueError("候選數超過20000。")
    if ring is not None and (
        np.any((ring > 0) & (nucleus > 0)) or not set(int(v) for v in np.unique(ring) if v) <= ids
    ):
        raise ValueError("環不可與核重疊，且環ID必須對應核。")
    if (
        len(ids)
        * (2 if ring is not None else 1)
        * (
            (len(p["channels"]) + len(p.get("processing", {}).get("measure_outputs", [])))
            * len(p["intensity"])
            + (45 if p["shape"] else 0)
        )
        > MAX_ROWS
    ):
        raise ValueError("量測列數超過200萬；請減少通道／metrics或裁切ROI。")
    tracked.append((source["_path"], source["sha256"]))
    for path, expected in tracked:
        if (
            bridge.sha(
                sq.safe_file(
                    path,
                    sq.input_root() if path.is_relative_to(sq.input_root()) else sq.result_root(),
                )
            )
            != expected
        ):
            raise ValueError("輸入讀取期間來源hash已改變。")
    physical = source.get("physical_um_per_pixel", {}) if series == 0 else {}
    scale = [physical.get("y"), physical.get("x")]
    scale = (
        scale
        if all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in scale)
        else None
    )
    return {
        "image": image,
        "nucleus": nucleus,
        "ring": ring,
        "source": source,
        "tracked": tracked,
        "selection": {
            "series": series,
            "z": z,
            "t": t,
            "roi_origin_yx": [box[1], box[0]],
            "pixel_size_um_yx": scale,
        },
        "source_reference": reference,
        "segmentation_id": segmentation_id,
        "ring_definition": ring_definition,
    }


def stage_inputs(folder, p, data):
    masks = {}
    segmentation = p.get("object_source", {}).get("mode") in ("segmentation", "none")
    for key in ("image", "nucleus", "ring"):
        if data[key] is None or (segmentation and key != "image"):
            continue
        path = folder / "inputs" / (key + ".npy")
        with bridge.retry_file(lambda: path.open("xb")) as f:
            np.save(f, data[key], allow_pickle=False)
        entry = {"path": str(path.relative_to(folder)), "sha256": bridge.sha(path)}
        if key == "image":
            image = {
                **entry,
                "id": data["source"]["sample_id"],
                "axes": "CYX",
                "dataset_id": data["source"]["sample_id"],
                **data["selection"],
            }
        else:
            masks[key] = {
                **entry,
                **(
                    {"segmentation_id": data["segmentation_id"]}
                    if key == "nucleus"
                    else {"definition": data["ring_definition"]}
                ),
            }
    for path, expected in data["tracked"]:
        if bridge.sha(path) != expected or path.is_symlink():
            raise ValueError("來源在spool準備期間改變。")
    manifest = {
        "schema": "ep-cp-job/v4"
        if "advanced" in p
        else "ep-cp-job/v3"
        if "object_source" in p
        else "ep-cp-job/v2"
        if "processing" in p
        else "ep-cp-job/v1",
        "job_id": folder.name,
        "retry_of": p.get("retry_of"),
        "image": image,
        "masks": masks,
        "channels": [{**c, "unit": "ADU", "source_state": "raw"} for c in p["channels"]],
        "measurements": {"intensity": p["intensity"], "shape": p["shape"]},
        "source_reference": data["source_reference"],
    }
    if "processing" in p:
        manifest["processing"] = p["processing"]
    if "object_source" in p:
        manifest["object_source"] = p["object_source"]
    if "advanced" in p:
        manifest["advanced"] = p["advanced"]
    if segmentation:
        manifest.pop("masks")
    return manifest


def render_mask(folder, image, nucleus, ring):
    a = image[0].astype(float)
    lo, hi = np.percentile(a, [1, 99.5])
    gray = np.uint8(np.clip((a - lo) / max(float(hi - lo), 1e-9), 0, 1) * 255)
    rgb = np.repeat(gray[..., None], 3, axis=-1)
    for mask, color in [(ring, [255, 184, 77]), (nucleus, [51, 232, 237])]:
        if mask is not None:
            active = mask > 0
            rgb[active] = (0.55 * rgb[active] + 0.45 * np.array(color)).astype(np.uint8)
    with bridge.retry_file(lambda: (folder / "mask_overlay.png").open("xb")) as stream:
        Image.fromarray(rgb).save(stream, format="PNG")


def _copy(src, dst, expected):
    dst.parent.mkdir(exist_ok=True, parents=True)
    with bridge.open_read(src) as f, bridge.retry_file(lambda: dst.open("xb")) as g:
        shutil.copyfileobj(f, g)
    if bridge.sha(dst) != expected or bridge.sha(src) != expected:
        raise ValueError("Artifact在複製期間改變。")


@register_tool_on_import(
    tool_name="bio_run_cellprofiler",
    version=VERSION,
    description="實際執行CellProfiler量測、前處理與可選傳統分割／filter／relate；獨立object sets、版本mask及父子表。",
    backfill_on_return=False,
)
def run_cellprofiler(args):
    actor = sq._actor()
    if args.get("requested_by", actor.user_id) != actor.user_id:
        raise PermissionError("queue owner身份不一致。")
    p = params(args)
    job_id, lease_owner = args.get("_job_id"), args.get("_lease_owner")
    store = get_store()
    bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
    source_id = p.get("sample_id")
    if not source_id:
        source_id = sq.owned_run(p["source_analysis_id"])[0]["source_sample_id"]
    attempt = bridge.new_attempt()
    bridge.atomic_json(
        attempt / "ep-attempt.json",
        {"owner": actor.user_id, "queue_job_id": job_id, "retry_of": p.get("retry_of")},
    )
    from analysis.cellprofiler_workflow_context import workflow_source
    from analysis.cellprofiler_batch_context import batch_parent, batch_child, batch_notify

    trusted_workflow = workflow_source.get()
    provenance = {
        **p,
        "attempt_id": attempt.name,
        "producer_sha256": bridge.sha(Path(__file__)),
        "input_source_state": "raw",
        "processing_recipe_sha256": hashlib.sha256(
            json.dumps(
                p["processing"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode()
        ).hexdigest()
        if "processing" in p
        else None,
        "queue_job_id": job_id,
        "biological_quality": "NOT_VALIDATED",
    }
    if trusted_workflow is not None:
        provenance["workflow_source"] = trusted_workflow
    parent_id = batch_parent.get()
    try:
        with analysis_run(
            source_id,
            "cellprofiler",
            params=provenance,
            requested_by=actor.user_id,
            parent_analysis_id=parent_id,
            tool_name="bio_run_cellprofiler",
            strict_artifacts=True,
            short_connections=True,
        ) as run:
            if parent_id:
                from analysis.cellprofiler_batch import link_child

                child = {"analysis_id": run.analysis_id, "attempt_id": attempt.name}
                batch_child.set(child)
                link_child(store, run.analysis_id, parent_id, actor.user_id)
                notify = batch_notify.get()
                if notify:
                    notify(child)
            bridge.daemon_ready()
            if p.get("retry_of"):
                previous = bridge.read(
                    bridge.spool_root() / p["retry_of"] / "ep-attempt.json", bridge.spool_root()
                )
                if previous.get("owner") != actor.user_id:
                    raise PermissionError("先前attempt不存在或無權重試。")
            data = prepare_inputs(p)
            manifest = stage_inputs(attempt, p, data)
            verified = bridge.run_spool(
                attempt,
                manifest,
                store=store,
                job_id=job_id,
                lease_owner=lease_owner,
                user_id=actor.user_id,
            )
            bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
            folder = result_root() / run.analysis_id
            folder.mkdir(parents=True, exist_ok=False)
            output = verified["manifest"]
            downloadable = {entry["path"] for entry in output["files"]} | {
                "manifest.json",
                "status.json",
                "artifact-hashes.json",
            }
            for name in sorted(downloadable):
                _copy(
                    bridge.safe(attempt / "output" / name, attempt / "output"),
                    folder / name,
                    verified["hashes"][name],
                )
            processing_receipt = verified.get("processing")
            previews = []
            if processing_receipt:
                from analysis.cellprofiler_processing import write_processing_previews

                previews = write_processing_previews(folder, processing_receipt)
                downloadable |= {row["path"] for row in previews} | {"preview_manifest.json"}
            object_receipt = verified.get("object_sets")
            object_previews = []
            if object_receipt and object_receipt["mode"] != "none":
                from analysis.cellprofiler_objects import write_object_previews

                object_previews = write_object_previews(
                    folder,
                    data["image"][p["channels"][0]["index"]],
                    [{**row, "mask": row["labels"]} for row in object_receipt["object_sets"]],
                )
                downloadable |= (
                    {row["path"] for row in object_previews}
                    | {
                        row["source_image_preview"]["path"]
                        for row in object_previews
                        if row.get("source_image_preview")
                    }
                    | {"object_previews/base.png", "object_previews/manifest.json"}
                )
            render_mask(
                folder,
                data["image"][p["channels"][0]["index"] : p["channels"][0]["index"] + 1],
                data["nucleus"],
                data["ring"],
            )
            assets = {
                name: bridge.sha(folder / name)
                for name in sorted(downloadable | {"mask_overlay.png"})
            }
            summary = {
                "schema": "ep-cellprofiler-result/v1",
                "analysis_id": run.analysis_id,
                "owner": actor.user_id,
                "source_sample_id": source_id,
                "attempt_id": attempt.name,
                "queue_job_id": job_id,
                "state": "PASS",
                "backend": "CellProfiler 4.2.8",
                "counts": output["counts"],
                "counts_object_scope": "NO_OBJECTS_IMAGE_LEVEL_ONLY"
                if p.get("object_source", {}).get("mode") == "none"
                else "all_object_set_mapping_records"
                if p.get("object_source", {}).get("mode") in ("segmentation", "none")
                else "nucleus_reference_candidates",
                "channels": manifest["channels"],
                "measurements": manifest["measurements"],
                "processing": processing_receipt,
                "previews": previews,
                "object_sets": object_receipt,
                "object_previews": object_previews,
                "advanced": verified.get("advanced"),
                "source_reference": manifest["source_reference"],
                "selection": data["selection"],
                "assets": assets,
                "limits": [
                    (
                        "Image-level only; no object set or segmentation requested"
                        if p.get("object_source", {}).get("mode") == "none"
                        else "Traditional CP segmentation candidates; no independent human GT"
                        if p.get("object_source", {}).get("mode") in ("segmentation", "none")
                        else "No new segmentation; supplied masks are not independent human GT"
                    ),
                    "Raw ADU and optional CP-processed units derived per recipe; not absolute protein amount; prior EP correction not reused",
                    "Nuclear expansion/ring/derived cytoplasm remain proxies; no observed membrane claim; object IDs are local to each set",
                    "CP quantile definitions do not overwrite existing EP values",
                    "Biological quality NOT_VALIDATED",
                ],
                "warnings": bridge.read(folder / "warnings.json", folder),
            }
            if trusted_workflow is not None:
                summary["workflow_source"] = trusted_workflow
            bridge.atomic_json(folder / "summary.json", summary)
            (folder / "report.md").write_text(
                (
                    "CellProfiler Phase1–4\n\n"
                    if verified.get("advanced")
                    else "CellProfiler Phase1–3\n\n"
                    if object_receipt
                    else "CellProfiler Phase1 + Phase2\n\n"
                    if processing_receipt
                    else "CellProfiler Phase1\n\n"
                )
                + str(output["counts"])
                + "\n\nBiological quality NOT_VALIDATED\n"
            )
            for name in sorted(assets):
                source = folder / name
                stage = folder / "artifact_staging" / name.replace("/", "__")
                _copy(source, stage, assets[name])
                run.artifact(
                    stage,
                    source.suffix.lstrip(".") or "text",
                    name,
                    "cellprofiler_" + source.stem.replace("-", "_"),
                )
            sq._register_preserved(
                run, folder / "summary.json", "json", "CellProfiler摘要", "cellprofiler_summary"
            )
            try:
                bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
            except Exception as exc:
                bridge.cancel(attempt, exc)
                raise
            completion = (
                "CellProfiler影像層級量測；未建立物件集合，品質未獨立驗證。"
                if object_receipt and object_receipt["mode"] == "none"
                else "CellProfiler實際量測："
                + str(output["counts"]["objects"])
                + (
                    "跨物件集合紀錄；不是去重細胞數。品質未獨立驗證。"
                    if object_receipt and object_receipt["mode"] == "segmentation"
                    else "核參考候選；品質未獨立驗證。"
                )
            )
            run.complete(
                folder / "report.md",
                completion,
                summary_metrics={**output["counts"], "validation_status": "NOT_VALIDATED"},
            )
    except BaseException as exc:
        bridge.atomic_json(
            attempt / "ep-failure.json",
            {
                "attempt_id": attempt.name,
                "analysis_id": getattr(locals().get("run"), "analysis_id", None),
                "error_type": type(exc).__name__,
                "error": str(exc),
            },
        )
        if isinstance(exc, Exception):
            raise ValueError(str(exc) + "; attempt_id=" + attempt.name) from exc
        raise
    return {
        "analysis_id": run.analysis_id,
        "attempt_id": attempt.name,
        "state": "PASS",
        "counts": output["counts"],
        "result_url": "/cellprofiler?analysis_id=" + run.analysis_id,
    }


def execute_cellprofiler(args):
    return json.dumps(run_cellprofiler(args), ensure_ascii=False)


def owned_run(analysis_id):
    sq._identifier(analysis_id)
    actor = current_identity()
    with get_store().read_conn() as con:
        row = con.execute(
            "SELECT sample_id, result_path, requested_by, status, analysis_type FROM analysis_history WHERE analysis_id = ?",
            [analysis_id],
        ).fetchone()
    if (
        not row
        or row[4] != "cellprofiler"
        or row[3] != "completed"
        or (actor.role is not Role.ADMIN and row[2] != actor.user_id)
    ):
        raise PermissionError("分析不存在或無權存取。")
    folder = result_root() / analysis_id
    summary = bridge.read(folder / "summary.json", result_root())
    if (
        summary["analysis_id"] != analysis_id
        or summary["owner"] != row[2]
        or summary["source_sample_id"] != row[0]
    ):
        raise ValueError("成果身份不一致。")
    return summary, folder


def asset(analysis_id, name):
    summary, folder = owned_run(analysis_id)
    if name == "summary.json":
        return bridge.safe(folder / name, folder)
    if name not in summary["assets"]:
        raise FileNotFoundError("成果不存在。")
    path = bridge.safe(folder / name, folder)
    if bridge.sha(path) != summary["assets"][name]:
        raise ValueError("成果hash已改變。")
    return path


def get_cellprofiler(args):
    summary, _ = owned_run(str(args.get("analysis_id", "")))
    return json.dumps(
        {"summary": summary, "assets": sorted(summary["assets"]) + ["summary.json"]},
        ensure_ascii=False,
    )


def measurement_preview(
    analysis_id, channel="", metric="", compartment="", limit=500, track="", object_set_id=""
):
    if track not in ("", "raw", "processed", "geometry"):
        raise ValueError("track需為raw、processed或geometry。")
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("preview limit範圍1至1000。")
    rows, matched, valid, missing = [], 0, 0, 0
    with bridge.open_read(asset(analysis_id, "measurements.csv"), "r", newline="") as f:
        for row in csv.DictReader(f):
            row_track = row.get("track") or ("raw" if row.get("channel_id") else "geometry")
            if object_set_id and row.get("object_set_id") != object_set_id:
                continue
            if track and row_track != track:
                continue
            if any(
                value and row[key] != value
                for key, value in [
                    ("channel_id", channel),
                    ("metric", metric),
                    ("compartment", compartment),
                ]
            ):
                continue
            matched += 1
            valid += row["status"] == "OK"
            missing += row["status"] == "NA"
            if len(rows) < limit:
                rows.append(row)
    return {
        "rows": rows,
        "matched_rows": matched,
        "ok_rows": valid,
        "na_rows": missing,
        "truncated": matched > limit,
        "limit": limit,
    }


def table_preview(analysis_id, name, limit=500):
    allowed = {
        "parent_relationships.csv",
        "parent_counts.csv",
        "filter_mapping.csv",
        "object_mapping.csv",
    }
    if name not in allowed or type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("未知關係表或limit超過1–1000。")
    path = asset(analysis_id, name)
    rows, total = [], 0
    with bridge.open_read(path, "r", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames
        for row in reader:
            total += 1
            if len(rows) < limit:
                rows.append(row)
    return {
        "columns": columns,
        "rows": rows,
        "total_rows": total,
        "truncated": total > limit,
        "limit": limit,
    }


def inspect_objects(analysis_id, x, y):
    summary, folder = owned_run(analysis_id)
    receipt = summary.get("object_sets")
    if not receipt:
        raise ValueError("此舊結果沒有v3獨立object-set receipt。")
    from analysis.cellprofiler_objects import inspect_pixel

    result = inspect_pixel(
        folder, [{**row, "mask": row["labels"]} for row in receipt["object_sets"]], x, y
    )
    selected = {
        (item["object_set_id"], item["label"]): item for item in result["objects"] if item["label"]
    }
    found = set()
    with bridge.open_read(asset(analysis_id, "object_mapping.csv"), "r", newline="") as stream:
        for row in csv.DictReader(stream):
            if not row.get("cp_object_number"):
                continue
            key = (row["object_set_id"], int(row["cp_object_number"]))
            if key in selected:
                if key in found:
                    raise ValueError("Object mapping identity不是唯一。")
                found.add(key)
                selected[key].update(
                    {
                        name: row.get(name)
                        for name in (
                            "object_uid",
                            "original_label",
                            "canonical_label",
                            "object_type",
                            "segmentation_version",
                        )
                    }
                )
    if found != set(selected):
        raise ValueError("Object mapping缺少所選像素的物件身份。")
    return result


def advanced_preview(
    analysis_id, level, request_id="", definition_id="", object_set_id="", limit=500
):
    """Never combine image records and independently identified object sets."""
    if level not in ("image", "object") or type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Advanced level需image/object，limit範圍1至1000。")
    summary, _ = owned_run(analysis_id)
    if not summary.get("advanced"):
        raise ValueError("此分析未要求advanced量測。")
    if level == "image" and object_set_id:
        raise ValueError("Image-level不可使用object set篩選。")
    rows, matched, ok, na = [], 0, 0, 0
    with bridge.open_read(
        asset(analysis_id, "advanced_" + level + "_measurements.csv"), "r", newline=""
    ) as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames
        for row in reader:
            if any(
                value and row[key] != value
                for key, value in [
                    ("request_id", request_id),
                    ("definition_id", definition_id),
                    ("object_set_id", object_set_id),
                ]
            ):
                continue
            matched += 1
            ok += row["status"] == "OK"
            na += row["status"] == "NA"
            if len(rows) < limit:
                rows.append(row)
    return {
        "level": level,
        "columns": columns,
        "rows": rows,
        "matched_rows": matched,
        "ok_rows": ok,
        "na_rows": na,
        "truncated": matched > limit,
        "limit": limit,
        "value_domain": "NONE_NATIVE_CP_DOMAIN",
    }

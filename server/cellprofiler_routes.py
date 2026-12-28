"""Authenticated CellProfiler queue/result surface, shares immutable upload service."""

import asyncio
import json
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from analysis import cellprofiler_ep as cp
from analysis import stain_quant_ep as sq
from analysis.job_queue import AnalysisJobQueue, JobQueueError
from server.auth import current_identity
from server.stain_quant_routes import _body, _http, upload, inspect_input
from store.factory import get_store

router = APIRouter()
router.add_api_route("/api/cellprofiler/upload", upload, methods=["POST"])
router.add_api_route("/api/cellprofiler/inputs/{sample_id}", inspect_input, methods=["GET"])


@router.get("/cellprofiler")
def page():
    return FileResponse(Path(__file__).parent / "static" / "cellprofiler.html")


@router.get("/api/cellprofiler/capabilities")
def capabilities():
    try:
        sq._actor()
        return {
            "phase": 4,
            "backend": "CellProfiler 4.2.8",
            "execution": "CPU queue → isolated offline sidecar",
            "intensity": ["mean", "sum", "median", "q1", "q3", "std", "min", "max"],
            "shape": True,
            "source_state": "raw plus optional processed",
            "unit": "raw ADU; processed runner-derived",
            "processing": {
                "schema": "ep-cp-processing/v1",
                "operations": [
                    "illumination_calculate",
                    "illumination_apply",
                    "smooth",
                    "image_math",
                ],
                "raw_always_measured": True,
            },
            "max_channels": 32,
            "max_upload_bytes": sq.MAX_UPLOAD_BYTES,
            "segmentation": {
                "modes": ["provided_masks", "segmentation", "none"],
                "operations": ["primary", "secondary", "tertiary", "area_filter", "relate"],
                "quality": "NOT_VALIDATED",
                "models": "NOT_RUN",
            },
            "biological_quality": "NOT_VALIDATED",
            "advanced": ["texture", "radial", "neighbors", "correlation", "image_quality"],
            "batch_max_items": 20,
            "later_phases": ["custom pipelines"],
        }
    except (ValueError, PermissionError) as exc:
        raise _http(exc) from exc


@router.post("/api/cellprofiler/analyze")
async def analyze(request: Request):
    try:
        body = await _body(request)
        await asyncio.to_thread(cp.preflight, body)
        job = AnalysisJobQueue(get_store()).submit(
            "bio_run_cellprofiler",
            body,
            actor=current_identity(),
            resource_class="cpu",
            max_retries=0,
        )
        return {"job_id": job["job_id"], "status": job["status"]}
    except (ValueError, PermissionError, JobQueueError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/jobs/{job_id}")
def job_status(job_id: str):
    try:
        return AnalysisJobQueue(get_store()).get(job_id, actor=current_identity())
    except JobQueueError as exc:
        raise HTTPException(404, detail="工作不存在。") from exc


@router.post("/api/cellprofiler/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    try:
        sq._actor()
        return {"status": AnalysisJobQueue(get_store()).cancel(job_id, actor=current_identity())}
    except (PermissionError, JobQueueError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}")
def result(analysis_id: str):
    try:
        return json.loads(cp.get_cellprofiler({"analysis_id": analysis_id}))
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}/measurements")
def measurements(
    analysis_id: str,
    channel: str = "",
    metric: str = "",
    compartment: str = "",
    limit: int = 500,
    track: str = "",
    object_set_id: str = "",
):
    try:
        return cp.measurement_preview(
            analysis_id, channel, metric, compartment, limit, track, object_set_id
        )
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}/assets/{filename:path}")
def asset(analysis_id: str, filename: str):
    try:
        return FileResponse(cp.asset(analysis_id, filename), filename=Path(filename).name)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}/table")
def object_table(analysis_id: str, name: str, limit: int = 500):
    try:
        return cp.table_preview(analysis_id, name, limit)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}/object-pixel")
def object_pixel(analysis_id: str, x: int, y: int):
    try:
        return cp.inspect_objects(analysis_id, x, y)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/runs/{analysis_id}/advanced")
def advanced(
    analysis_id: str,
    level: str,
    request_id: str = "",
    definition_id: str = "",
    object_set_id: str = "",
    limit: int = 500,
):
    try:
        return cp.advanced_preview(
            analysis_id, level, request_id, definition_id, object_set_id, limit
        )
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc

"""Owner-scoped batch queue and partial/final manifest API."""

import asyncio
import json
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from analysis import cellprofiler_batch as batch, cellprofiler_bridge as bridge
from analysis.job_queue import AnalysisJobQueue, JobQueueError
from server.auth import current_identity
from server.stain_quant_routes import _body, _http
from store.factory import get_store

router = APIRouter()


@router.get("/cellprofiler/batch")
def page():
    return FileResponse(Path(__file__).parent / "static" / "cellprofiler_batch.html")


@router.post("/api/cellprofiler/batches")
async def submit(request: Request):
    try:
        body = await _body(request, 2_000_000)
        await asyncio.to_thread(batch.preflight, body)
        job = AnalysisJobQueue(get_store()).submit(
            "bio_run_cellprofiler_batch",
            body,
            actor=current_identity(),
            resource_class="cpu",
            max_retries=0,
        )
        return {"job_id": job["job_id"], "status": job["status"]}
    except (ValueError, PermissionError, OSError, JobQueueError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/batches/by-job/{job_id}")
def by_job(job_id: str):
    try:
        from analysis.stain_quant_ep import _identifier

        _identifier(job_id)
        actor = current_identity()
        AnalysisJobQueue(get_store()).get(job_id, actor=actor)
        # The queue job ID is not sufficient to bypass the batch owner's history gate.
        record = bridge.read(batch.root() / "queue_starts" / (job_id + ".json"), batch.root())
        return json.loads(batch.get_batch({"analysis_id": record["analysis_id"]}))
    except (ValueError, PermissionError, OSError, JobQueueError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/batches/{analysis_id}")
def result(analysis_id: str):
    try:
        return json.loads(batch.get_batch({"analysis_id": analysis_id}))
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/batches/{analysis_id}/assets/{filename}")
def asset(analysis_id: str, filename: str):
    try:
        return FileResponse(batch.asset(analysis_id, filename), filename=filename)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc

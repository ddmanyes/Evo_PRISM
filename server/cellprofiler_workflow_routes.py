import asyncio
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from analysis import cellprofiler_workflows as wf
from analysis import cellprofiler_ep as cp
from analysis.job_queue import AnalysisJobQueue, JobQueueError
from store.factory import get_store
from server.auth import current_identity
from server.stain_quant_routes import _body, _http
from workflows.workflow import require

router = APIRouter()


@router.get("/cellprofiler/workflows")
def page():
    return FileResponse(Path(__file__).parent / "static" / "cellprofiler_workflows.html")


@router.get("/api/cellprofiler/workflows")
def listing():
    try:
        return {
            "versions": wf.list_versions(),
            "compiler_support": [
                "provided_masks",
                "intensity",
                "shape",
                "illumination_calculate",
                "illumination_apply_divide",
                "smooth",
                "image_math",
                "primary",
                "secondary",
                "tertiary",
                "area_filter",
                "relate",
            ],
            "draft_only": ["advanced"],
        }
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.post("/api/cellprofiler/workflows/save")
async def save(request: Request):
    try:
        b = await _body(request)
        require(
            set(b) <= {"workflow_id", "recipe", "parent_hash"}
            and {"workflow_id", "recipe"} <= set(b),
            "SAVE_FIELDS",
        )
        return wf.save_draft(b["workflow_id"], b["recipe"], b.get("parent_hash"))
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/workflows/{workflow_id}/{version}")
def read(workflow_id: str, version: str):
    try:
        return wf.read_version(workflow_id, version)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/workflows/{workflow_id}/{version}/export")
def export(workflow_id: str, version: str):
    try:
        return wf.exported(workflow_id, version)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.post("/api/cellprofiler/workflows/clone")
async def clone(request: Request):
    try:
        b = await _body(request)
        require(set(b) == {"workflow_id", "version", "new_id"}, "CLONE_FIELDS")
        return wf.clone(**b)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.post("/api/cellprofiler/workflows/compile")
async def compile(request: Request):
    try:
        b = await _body(request)
        require(set(b) in ({"workflow_id", "version"}, {"workflow_id", "bundle"}), "COMPILE_FIELDS")
        wf.compile_params(b)
        job = AnalysisJobQueue(get_store()).submit(
            "bio_compile_cellprofiler_workflow",
            b,
            actor=current_identity(),
            resource_class="cpu",
            max_retries=0,
        )
        return {"job_id": job["job_id"], "status": job["status"], "execution": "COMPILE_ONLY"}
    except (ValueError, PermissionError, OSError, JobQueueError) as exc:
        raise _http(exc) from exc


@router.post("/api/cellprofiler/workflows/run")
async def run(request: Request):
    try:
        b = await _body(request)
        require(set(b) == {"workflow_id", "version", "bindings"}, "RUN_FIELDS")
        args = wf.bind_run(b["workflow_id"], b["version"], b["bindings"])
        await asyncio.to_thread(cp.preflight, args)
        job = AnalysisJobQueue(get_store()).submit(
            "bio_run_cellprofiler_workflow",
            b,
            actor=current_identity(),
            resource_class="cpu",
            max_retries=0,
        )
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "workflow_id": b["workflow_id"],
            "version": b["version"],
        }
    except (ValueError, PermissionError, OSError, JobQueueError) as exc:
        raise _http(exc) from exc

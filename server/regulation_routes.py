import asyncio
import hashlib
import uuid
from pathlib import Path
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import FileResponse
from analysis import regulation_ep as ep
from analysis.job_queue import AnalysisJobQueue, JobQueueError
from server.auth import current_identity
from server.stain_quant_routes import _body, _http
from store.factory import get_store

router = APIRouter()


@router.get("/regulation")
def page():
    return FileResponse(Path(__file__).parent / "static" / "regulation.html")


@router.get("/api/regulation/catalog")
def catalog():
    try:
        return ep.catalog()
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.get("/api/regulation/inputs/{ident}")
def preview(ident: str):
    try:
        return ep.preview(ident)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.get("/api/regulation/inputs/{ident}/download")
def download(ident: str):
    try:
        meta, path = ep.resolve(ident)
        return FileResponse(
            path,
            filename=meta["name"],
            media_type="image/png" if meta["kind"] == "figure" else "application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
        )
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.post("/api/regulation/upload")
async def upload(request: Request, filename: str):
    try:
        a = ep.actor(True)
        if (
            Path(filename).name != filename
            or "\\" in filename
            or len(filename) > 160
            or any(ord(c) < 32 for c in filename)
            or Path(filename).suffix.lower() not in {".csv", ".tsv"}
        ):
            raise ValueError("僅支援CSV/TSV檔名")
        ident = uuid.uuid4().hex[:24]
        owner = hashlib.sha256(a.user_id.encode()).hexdigest()[:24]
        folder = ep.inputs() / owner / ident
        folder.mkdir(parents=True, exist_ok=False)
        path = folder / ("source" + Path(filename).suffix.lower())
        size = 0
        with path.open("xb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 128 * 1024**2:
                    raise HTTPException(413, detail="上傳上限128MiB")
                f.write(chunk)
        return await asyncio.to_thread(ep.finish_upload, path, filename, ident)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.post("/api/regulation/analyze")
async def analyze(request: Request):
    try:
        p = await asyncio.to_thread(ep.params, await _body(request))
        job = AnalysisJobQueue(get_store()).submit(
            "bio_run_regulation", p, actor=current_identity(), resource_class="cpu", max_retries=0
        )
        return {"job_id": job["job_id"], "status": job["status"]}
    except (ValueError, PermissionError, OSError, JobQueueError) as exc:
        raise _http(exc)


@router.get("/api/regulation/jobs/{ident}")
def job(ident: str):
    try:
        return AnalysisJobQueue(get_store()).get(ident, actor=current_identity())
    except JobQueueError:
        raise HTTPException(404, detail="工作不存在")


@router.post("/api/regulation/jobs/{ident}/cancel")
def cancel(ident: str):
    try:
        ep.actor(True)
        return {"status": AnalysisJobQueue(get_store()).cancel(ident, actor=current_identity())}
    except (PermissionError, JobQueueError) as exc:
        raise _http(exc)


@router.get("/api/regulation/runs/{ident}")
def result(ident: str):
    try:
        return ep.owned(ident)[0]
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.get("/api/regulation/runs/{ident}/assets/{name}")
def result_file(ident: str, name: str):
    try:
        return FileResponse(
            ep.asset(ident, name),
            filename=name,
            media_type="image/png" if name.endswith(".png") else "application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
        )
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc)


@router.get("/regulation/guide/{name}")
def guide(name: str):
    if name not in {
        "EP-user-guide.pdf",
        "EP-data-templates.zip",
        "EP-architecture.svg",
        "EP-motif-logo-reference.tsv",
        "EP-motif-logo-counts-template.csv",
        "EP-motif-logo-provenance.json",
        "EP-motif-logo-guide.txt",
    }:
        raise HTTPException(404)
    return FileResponse(Path(__file__).parent / "static" / "regulation-guide" / name, filename=name)

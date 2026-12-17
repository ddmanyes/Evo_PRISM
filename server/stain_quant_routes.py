"""Authenticated fluorescence upload, queue, result and review HTTP endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from analysis.job_queue import AnalysisJobQueue, JobQueueError
from analysis import stain_quant_ep as sq
from server.auth import current_identity
from server.stain_quant_schema import RUN_SCHEMA, REVIEW_SCHEMA
from store.factory import get_store

router = APIRouter()
STATIC = Path(__file__).parent / "static"
logger = logging.getLogger(__name__)


def _http(exc):
    if isinstance(exc, PermissionError):
        return HTTPException(403, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, detail="檔案不存在。")
    return HTTPException(400, detail=str(exc))


async def _body(request: Request, maximum=64_000):
    data = bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data) > maximum:
            raise HTTPException(413, detail="請求資料過大。")
    try:
        x = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, detail="需提供有效JSON。") from exc
    if not isinstance(x, dict):
        raise HTTPException(400, detail="JSON必須是object。")
    return x


@router.get("/stain-quant")
def stain_page():
    return FileResponse(STATIC / "stain_quant.html")


@router.get("/stain-quant/review/{analysis_id}")
def review_page(analysis_id: str):
    # Public shell contains no dataset or credentials. Every data request is authenticated.
    try:
        sq._identifier(analysis_id)
    except ValueError as exc:
        raise _http(exc) from exc
    return FileResponse(STATIC / "stain_review_loader.html")


@router.get("/api/stain-quant/capabilities")
def capabilities():
    try:
        sq._actor()
        status = sq.cellpose_status()
        status.pop("weight_path", None)
        return {
            "state": "TRIAL_NOT_INDEPENDENTLY_VALIDATED",
            "cellpose": status,
            "max_upload_bytes": sq.MAX_UPLOAD_BYTES,
            "max_ROI_pixels": sq.MAX_ROI_PIXELS,
            "formats": ["TIFF", "OME-TIFF", "PNG", "NPY mask"],
            "methods": ["cellpose", "classical", "provided_mask"],
        }
    except (ValueError, PermissionError) as exc:
        raise _http(exc) from exc


@router.post("/api/stain-quant/upload")
async def upload(request: Request, filename: str):
    try:
        actor = sq._actor()
        if (
            not filename
            or Path(filename).name != filename
            or len(filename) > 160
            or "\\" in filename
            or any(ord(c) < 32 for c in filename)
        ):
            raise ValueError("檔名不合法。")
        suffix = Path(filename).suffix.lower()
        if suffix not in [".tif", ".tiff", ".png", ".npy"]:
            raise ValueError("支援TIFF/PNG，以及作mask用途的NPY。")
        sample_id = "IF_IMG_" + uuid.uuid4().hex[:20]
        owner = hashlib.sha256(actor.user_id.encode()).hexdigest()[:24]
        folder = sq.input_root() / owner / sample_id
        folder.mkdir(parents=True, exist_ok=False)
        if folder.is_symlink() or not folder.resolve().is_relative_to(sq.input_root().resolve()):
            raise ValueError("輸入儲存路徑不合法。")
        path = folder / ("source" + suffix)
        total = 0
        with path.open("xb") as f:
            async for part in request.stream():
                total += len(part)
                if total > sq.MAX_UPLOAD_BYTES:
                    raise HTTPException(413, detail="檔案超過256MiB，請先裁切視野。")
                f.write(part)
        return await asyncio.to_thread(sq.finish_upload, path, filename, sample_id)
    except HTTPException:
        raise
    except (ValueError, PermissionError, OSError) as exc:
        logger.warning("stain upload failed: %s", exc, exc_info=True)
        raise _http(exc) from exc


@router.get("/api/stain-quant/inputs/{sample_id}")
def inspect_input(sample_id: str):
    try:
        data = sq.input_info(sample_id)
        return {k: v for k, v in data.items() if k != "_path"}
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.post("/api/stain-quant/analyze")
async def analyze(request: Request):
    try:
        import jsonschema

        body = await _body(request)
        jsonschema.validate(body, RUN_SCHEMA)
        sq._actor()
        p = sq._params(body)
        # Reject a foreign input before allocating a durable job.
        await asyncio.to_thread(sq.input_info, p["sample_id"])
        for name in ["mask_sample_id", "flat_sample_id", "dark_sample_id"]:
            if p[name]:
                await asyncio.to_thread(sq.input_info, p[name])
        job = AnalysisJobQueue(get_store()).submit(
            "bio_run_stain_quant",
            body,
            actor=current_identity(),
            resource_class="cpu",
            max_retries=0,
        )
        return {"job_id": job["job_id"], "status": job["status"]}
    except (ValueError, PermissionError, JobQueueError) as exc:
        raise _http(exc) from exc
    except jsonschema.ValidationError as exc:
        raise HTTPException(400, detail="參數格式不符：" + exc.message) from exc


@router.get("/api/stain-quant/jobs/{job_id}")
def job_status(job_id: str):
    try:
        return AnalysisJobQueue(get_store()).get(job_id, actor=current_identity())
    except JobQueueError as exc:
        raise HTTPException(404, detail="工作不存在。") from exc


@router.post("/api/stain-quant/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    try:
        sq._actor()
        return {"status": AnalysisJobQueue(get_store()).cancel(job_id, actor=current_identity())}
    except (PermissionError, JobQueueError) as exc:
        raise _http(exc) from exc


@router.get("/api/stain-quant/runs/{analysis_id}")
def result(analysis_id: str):
    try:
        return json.loads(sq.get_stain_result({"analysis_id": analysis_id}))
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/stain-quant/runs/{analysis_id}/assets/{filename}")
def asset(analysis_id: str, filename: str):
    try:
        _, folder = sq.owned_run(analysis_id)
        if filename not in sq.RESULT_ASSETS:
            raise FileNotFoundError()
        if not (folder / filename).exists():
            raise FileNotFoundError()
        path = sq.safe_file(folder / filename, sq.result_root())
        return FileResponse(path, filename=filename)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/stain-quant/runs/{analysis_id}/review/{asset_path:path}")
def review_asset(analysis_id: str, asset_path: str):
    try:
        _, folder = sq.owned_run(analysis_id)
        allowed = asset_path in [
            "index.html",
            "dataset.json",
            "roi_dna.png",
            "roi_composite.png",
        ] or bool(__import__("re").fullmatch(r"cards/R[0-9]{3}\.png", asset_path))
        if not allowed:
            raise FileNotFoundError()
        return FileResponse(sq.safe_file(folder / "review" / asset_path, folder / "review"))
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.post("/api/stain-quant/runs/{analysis_id}/reviews")
async def save_review(analysis_id: str, request: Request):
    try:
        import jsonschema

        body = await _body(request, 5_000_000)
        body["analysis_id"] = analysis_id
        jsonschema.validate(body, REVIEW_SCHEMA)
        return await asyncio.to_thread(sq.submit_stain_review, body)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc
    except jsonschema.ValidationError as exc:
        raise HTTPException(400, detail="核對JSON不合法：" + exc.message) from exc


@router.get("/api/stain-quant/runs/{analysis_id}/reviews/{review_id}")
def read_review(analysis_id: str, review_id: str):
    try:
        _, folder = sq.owned_run(analysis_id)
        sq._identifier(review_id)
        path = sq.safe_file(folder / "reviews" / (review_id + ".json"), folder / "reviews")
        return sq._read_json(path)
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc

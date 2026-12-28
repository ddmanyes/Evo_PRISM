"""Authenticated fixed-name downloads of owner-visible compiled workflows."""

import hashlib
from fastapi import APIRouter
from fastapi.responses import Response
from analysis import cellprofiler_workflows as wf
from server.stain_quant_routes import _http
from workflows.workflow import canonical

router = APIRouter()


def attachment(workflow_id, version, kind):
    try:
        # exported re-reads owner-scoped immutable version, compiled bundle and hashes.
        bundle = wf.exported(workflow_id, version)
        if kind == "cppipe":
            payload = bundle["cppipe"].encode("utf-8")
            filename, media = "portable.cppipe", "text/plain"
        else:
            payload = (canonical(bundle) + "\n").encode("utf-8")
            filename, media = "workflow-bundle.json", "application/json"
        return Response(
            payload,
            media_type=media,
            headers={
                "Content-Disposition": 'attachment; filename="' + filename + '"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Content-SHA256": hashlib.sha256(payload).hexdigest(),
            },
        )
    except (ValueError, PermissionError, OSError) as exc:
        raise _http(exc) from exc


@router.get("/api/cellprofiler/workflows/{workflow_id}/{version}/download/portable.cppipe")
def download_cppipe(workflow_id: str, version: str):
    return attachment(workflow_id, version, "cppipe")


@router.get("/api/cellprofiler/workflows/{workflow_id}/{version}/download/workflow-bundle.json")
def download_bundle(workflow_id: str, version: str):
    return attachment(workflow_id, version, "bundle")

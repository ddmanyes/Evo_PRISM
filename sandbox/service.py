"""Trusted container handoff and registration. Never imported by the sandbox child."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from sandbox.contract import validate_submission
from sandbox.runner import Limits


def write_once(path: Path, value) -> None:
    temporary = path.parent / f".publish-{uuid.uuid4().hex}"
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Atomic, no-overwrite publication on the APFS spool (and supported archives).
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def lease_valid(job, actor, worker_id: str) -> bool:
    if not job or job["requested_by"] != actor.user_id or job.get("lease_owner") != worker_id:
        return False
    expiry = job.get("lease_expires_at")
    if isinstance(expiry, str):
        expiry = datetime.fromisoformat(expiry)
    if expiry is None:
        return False
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return job["status"] == "running" and not job.get("cancel_requested") and expiry > datetime.now(timezone.utc)


def copy_outputs(source: Path, destination: Path, max_bytes: int) -> list[Path]:
    """Only regular single-link files, after the non-forking child has exited."""
    copied, total = [], 0
    for root, dirs, files in os.walk(source, followlinks=False):
        for name in dirs:
            if (Path(root) / name).is_symlink():
                raise ValueError("symlink output directory rejected")
        for name in files:
            if len(copied) >= 10000:
                raise ValueError("too many output files")
            path = Path(root) / name
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as src:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("non-regular or hard-linked output rejected")
                if info.st_size > 64 * 1024 * 1024:
                    raise ValueError("artifact exceeds first-release 64 MiB registration limit")
                total += info.st_size
                if total > max_bytes:
                    raise ValueError("output byte limit exceeded")
                target = destination / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as dst:
                    while chunk := src.read(1024 * 1024):
                        dst.write(chunk)
            copied.append(target)
    return copied


def execute_queued(arguments: dict) -> dict:
    """Called only by the host worker with a current lease and authenticated actor."""
    from analysis.run_context import analysis_run
    from server.auth import current_identity
    from store.factory import get_store

    if not settings.SANDBOX_ENABLED:
        raise RuntimeError("native member sandbox is disabled or unavailable")
    actor, store = current_identity(), get_store()
    job_id, worker_id = arguments.get("_job_id", ""), arguments.get("_lease_owner", "")
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError("trusted job id required")
    job = store.get_job(job_id)
    if not lease_valid(job, actor, worker_id) or job.get("resource_class") != "sandbox":
        raise RuntimeError("active sandbox lease required")
    # Use the durable authenticated submission, not dispatch-time overrides.
    raw = job["arguments"]
    submission = validate_submission(json.loads(raw) if isinstance(raw, str) else raw)
    root = Path(settings.SANDBOX_JOB_ROOT)
    if not root.is_absolute() or root.is_symlink() or root.resolve() in (Path.home(), Path("/")):
        raise ValueError("unsafe sandbox job root")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    job_dir = root / job_id
    job_dir.mkdir(mode=0o700)  # no replay or overwriting a consumed request
    code_hash = hashlib.sha256(submission["code"].encode()).hexdigest()
    write_once(job_dir / "request.json", {
        **submission, "job_id": job_id, "requested_by": actor.user_id,
        "code_sha256": code_hash, "limits": asdict(Limits()),
    })
    with (job_dir / "code.py").open("x") as handle:
        handle.write(submission["code"])

    def canceled():
        try:
            return not lease_valid(store.get_job(job_id), actor, worker_id)
        except Exception:
            return True  # loss of control-plane visibility fails closed

    params = {"description": submission["description"], "code_sha256": code_hash, "job_id": job_id,
              "revision_tracking": {k: submission.get(k) for k in ("task_id", "revision_id", "previous_revision_id", "change_kind", "change_reason")}}
    # Container worker owns the DB lease. The native watcher sees only this spool.
    deadline = time.monotonic() + Limits().wall_seconds + 60
    last_pulse = 0.0
    (job_dir / "lease").mkdir()
    write_once(job_dir / "lease" / f"{time.time_ns()}.json", {"worker_id": worker_id})
    write_once(job_dir / "ready.json", {"schema_version": 1})
    while not (job_dir / "result.json").exists():
        if (job_dir / "host_error.json").exists():
            raise RuntimeError("host watcher rejected sandbox request; inspect retained spool")
        now = time.monotonic()
        if canceled() or now >= deadline:
            if not (job_dir / "cancel").exists():
                write_once(job_dir / "cancel", {"reason": "lease lost, cancel requested or deadline"})
            raise RuntimeError("sandbox canceled or host watcher timed out")
        if now - last_pulse >= 5:
            write_once(job_dir / "lease" / f"{time.time_ns()}.json", {"worker_id": worker_id})
            last_pulse = now
        time.sleep(0.5)
    result_path = job_dir / "result.json"
    if result_path.is_symlink() or result_path.stat().st_size > 1024 * 1024:
        raise ValueError("invalid host result receipt")
    payload = json.loads(result_path.read_text())
    if payload.get("job_id") != job_id or payload.get("code_sha256") != code_hash:
        raise ValueError("host result identity mismatch")
    from sandbox.runner import JobResult
    result = JobResult(**payload["result"])
    archive = Path(settings.DYNAMIC_CODE_DIR) / f"member_{job_id}"
    archive.mkdir(parents=True, exist_ok=False)
    with (archive / "code.py").open("x") as handle:
        handle.write(submission["code"])
    # Archive may be ExFAT: exclusive create, checked readback, not a control signal.
    meta = {**params, **asdict(result), "requested_by": actor.user_id}
    with (archive / "meta.json").open("x") as handle:
        json.dump(meta, handle, ensure_ascii=False)
    from analysis.path_utils import read_back_bytes
    if json.loads(read_back_bytes(archive / "meta.json")) != meta:
        raise RuntimeError("archive metadata readback mismatch")
    files = []
    publication_error = None
    if result.status == "completed" and not canceled():
        try:
            files = copy_outputs(job_dir / "out", archive / "out", Limits().max_out_mb * 1024 * 1024)
        except Exception as exc:
            publication_error = str(exc)
    publication_canceled = canceled()
    # Keep the existing cross-process store lock for the whole short publication.
    # analysis_run opens its own DuckDB artifact connection; unguarded it conflicts
    # with API authentication and other workers even after their individual writes.
    with store.write_conn():
        with analysis_run(submission["sample_id"], "dynamic_code", params=params,
                          requested_by=actor.user_id, tool_name="bio_run_sandbox", strict_artifacts=True) as run:
            if result.status != "completed" or publication_canceled or publication_error:
                raise RuntimeError(f"sandbox {result.status}; {publication_error or 'publication canceled or failed'}")
            for path in files:
                run.artifact(path, path.suffix.lstrip(".") or "file", path.name)
            run.complete(archive, submission["description"], summary_metrics={
                "duration_sec": result.duration_sec, "peak_rss_mb": result.peak_rss_mb,
                "out_bytes": result.out_bytes, "files": len(files),
            })
    write_once(job_dir / "registered.json", {"analysis_id": run.analysis_id})
    return {"analysis_id": run.analysis_id, "files": len(files), "status": "completed"}

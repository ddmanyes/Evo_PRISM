"""Native file-spool watcher; no store/DB imports or member-controlled policy."""
from __future__ import annotations

import concurrent.futures
import fcntl
import hashlib
import json
import logging
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

from config import settings
from sandbox.contract import validate_submission
from sandbox.runner import JobResult, Limits, run_job
from sandbox.service import write_once

logger = logging.getLogger(__name__)


def process_request(job_dir: Path, stop: threading.Event | None = None) -> None:
    """Consume exactly once. Missing container heartbeat stops execution."""
    job_id = job_dir.name
    if not re.fullmatch(r"[0-9a-f]{32}", job_id) or job_dir.is_symlink():
        raise ValueError("invalid job directory")
    request_path = job_dir / "request.json"
    if request_path.is_symlink() or request_path.stat().st_size > 1024 * 1024:
        raise ValueError("invalid request")
    request = json.loads(request_path.read_text())
    validate_submission({k: request.get(k) for k in ("code", "description", "sample_id")})
    code_path = job_dir / "code.py"
    if code_path.is_symlink() or code_path.stat().st_size > 262144:
        raise ValueError("invalid code file")
    digest = hashlib.sha256(code_path.read_bytes()).hexdigest()
    if request.get("job_id") != job_id or digest != request.get("code_sha256"):
        raise ValueError("request identity or code hash mismatch")
    write_once(job_dir / "started.json", {"job_id": job_id, "at": time.time()})

    def canceled():
        if (stop is not None and stop.is_set()) or (job_dir / "cancel").exists():
            return True
        try:
            pulses = list((job_dir / "lease").glob("*.json"))
            latest = max(p.stat().st_mtime for p in pulses)
            return time.time() - latest > 20
        except (OSError, ValueError):
            return True

    try:
        if canceled():
            result = JobResult("canceled", None, 0, 0, 0, "container heartbeat unavailable")
        else:
            result = run_job(job_dir, python=settings.SANDBOX_PYTHON,
                             read_roots=[settings.L2_ROOT, settings.INGESTED_L3_ROOT],
                             limits=Limits(), should_cancel=canceled)
    except Exception as exc:
        result = JobResult("error", None, 0, 0, 0, f"{type(exc).__name__}: {exc}")
    write_once(job_dir / "result.json", {
        "job_id": job_id, "code_sha256": digest, "result": asdict(result),
    })


def preflight(root: Path) -> None:
    if sys.platform != "darwin" or not settings.SANDBOX_ENABLED:
        raise RuntimeError("native sandbox must be explicitly enabled on macOS")
    if root.is_symlink() or not root.is_absolute() or root.resolve() in (Path("/"), Path.home()):
        raise ValueError("unsafe spool root")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    # diskutil takes a device/mount point, not an arbitrary existing directory.
    device = subprocess.check_output(["/bin/df", "-P", str(root)], text=True, timeout=5).splitlines()[-1].split()[0]
    info = plistlib.loads(subprocess.check_output(
        ["/usr/sbin/diskutil", "info", "-plist", device], timeout=10))
    if info.get("FilesystemType", "").lower() != "apfs":
        raise RuntimeError("sandbox spool requires APFS")
    if not settings.SANDBOX_PYTHON.is_file():
        raise RuntimeError("dedicated sandbox Python is missing")
    physical = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=5))
    reserved = (settings.SANDBOX_MAX_CONCURRENT * Limits().max_rss_mb + 8192) * 1024 * 1024
    if physical < reserved:
        raise RuntimeError("sandbox concurrency exceeds physical memory budget plus 8 GiB reserve")


def recover_interrupted(root: Path) -> int:
    """Called only while holding the exclusive watcher lock; never replays code."""
    from sandbox.process_guard import stop_owned_process
    recovered = 0
    for job in root.iterdir():
        if (not re.fullmatch(r"[0-9a-f]{32}", job.name) or job.is_symlink()
                or not (job / "started.json").is_file() or (job / "result.json").exists()):
            continue
        owned = job / "owned_process.json"
        if owned.exists():
            stop_owned_process(json.loads(owned.read_text()))
        request = json.loads((job / "request.json").read_text())
        write_once(job / "result.json", {
            "job_id": job.name, "code_sha256": request["code_sha256"],
            "result": asdict(JobResult("error", None, 0, 0, 0, "watcher interrupted; not replayed")),
        })
        recovered += 1
    return recovered


def main() -> None:
    root = Path(settings.SANDBOX_JOB_ROOT)
    preflight(root)
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    with (root / ".watcher.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover_interrupted(root)
        active = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=settings.SANDBOX_MAX_CONCURRENT) as pool:
            while not stop.is_set():
                for key, future in list(active.items()):
                    if future.done():
                        try:
                            future.result()
                        except Exception:
                            logger.exception("sandbox request failed: %s", key)
                            try:
                                write_once(root / key / "host_error.json", {"status": "request rejected"})
                            except Exception:
                                stop.set()  # a broken control ledger stops new work
                        del active[key]
                for job in sorted(root.iterdir()):
                    if len(active) >= settings.SANDBOX_MAX_CONCURRENT:
                        break
                    if (job.name in active or not re.fullmatch(r"[0-9a-f]{32}", job.name)
                            or job.is_symlink() or not job.is_dir()
                            or not (job / "ready.json").exists()
                            or (job / "host_error.json").exists()
                            or (job / "started.json").exists() or (job / "result.json").exists()):
                        continue
                    active[job.name] = pool.submit(process_request, job, stop)
                stop.wait(0.5)


if __name__ == "__main__":
    main()

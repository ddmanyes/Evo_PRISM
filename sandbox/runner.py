"""Run one sandboxed job and enforce what the kernel cannot.

macOS has no cgroups. The kernel enforces CPU time (RLIMIT_CPU) and per-file size
(RLIMIT_FSIZE) through ``ulimit`` in a wrapper shell that runs *before* sandbox-exec; the
rest - wall-clock time, resident memory, total output size and cancellation - is a polling
watchdog that kills the whole process group. Best effort, not a hard guarantee: a job that
allocates faster than the poll interval can overshoot briefly.
"""

from __future__ import annotations

import os
import json
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from sandbox.profile import build_profile, scrubbed_env
from sandbox.process_guard import process_identity

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_TAIL_BYTES = 64 * 1024


@dataclass(frozen=True)
class Limits:
    wall_seconds: int = 1800
    cpu_seconds: int = 7200       # kernel enforced (RLIMIT_CPU, all threads)
    max_rss_mb: int = 24 * 1024   # watchdog: sum of RSS over the process group
    max_out_mb: int = 4096        # watchdog: total size of out/
    max_file_mb: int = 2048       # kernel enforced (RLIMIT_FSIZE) per written file
    poll_seconds: float = 0.5


@dataclass
class JobResult:
    status: str                   # completed|failed|timeout|memory_exceeded|output_exceeded|cpu_exceeded|canceled|error
    exit_code: int | None
    duration_sec: float
    peak_rss_mb: float
    out_bytes: int
    detail: str = ""
    stdout_tail: str = ""
    stderr_tail: str = ""


def _group_rss_mb(pgid: int) -> float:
    try:
        out = subprocess.run(["/bin/ps", "-A", "-o", "pgid=,rss="], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("resource monitor unavailable") from exc
    total_kb = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == str(pgid) and parts[1].isdigit():
            total_kb += int(parts[1])
    return total_kb / 1024


def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _TAIL_BYTES))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def run_job(
    job_dir: str | Path,
    *,
    python: str | Path,
    read_roots: list[str | Path],
    limits: Limits = Limits(),
    should_cancel=None,
) -> JobResult:
    """Execute ``<job_dir>/code.py`` under the sandbox and return how it ended."""
    job = Path(job_dir).resolve()
    code = job / "code.py"
    if not code.is_file():
        return JobResult("error", None, 0.0, 0.0, 0, "code.py is missing")
    for sub in ("out", "tmp", "home"):
        (job / sub).mkdir(exist_ok=True)

    profile_file = job / "profile.sb"
    profile_file.write_text(build_profile(job, python=python, read_roots=read_roots), encoding="utf-8")
    fsize_blocks = max(1, limits.max_file_mb * 1024)  # /bin/sh (bash) counts ulimit -f in 1024-byte units
    wrapper = f'read _ep_start || exit 125; ulimit -c 0; ulimit -t {int(limits.cpu_seconds)}; ulimit -f {fsize_blocks}; exec "$@"'
    command = ["/bin/sh", "-c", wrapper, "sh", SANDBOX_EXEC, "-f", str(profile_file), str(python), str(code)]

    started = time.monotonic()
    with (job / "stdout.txt").open("wb") as out_f, (job / "stderr.txt").open("wb") as err_f:
        proc = subprocess.Popen(
            command, cwd=job, env={**scrubbed_env(job), "READ_ROOTS_JSON": json.dumps([str(Path(r).resolve()) for r in read_roots])}, stdin=subprocess.PIPE,
            stdout=out_f, stderr=err_f, start_new_session=True,
        )
        pgid = proc.pid
        peak, reason = 0.0, ""
        try:
            identity = process_identity(proc.pid)
            if identity is None:
                raise RuntimeError("sandbox launcher exited before identity capture")
            with (job / "owned_process.json").open("x") as receipt:
                json.dump(identity, receipt)
                receipt.flush()
                os.fsync(receipt.fileno())
            # The launcher cannot execute code before its durable identity is saved.
            proc.stdin.write(b"start\n")
            proc.stdin.close()
            while proc.poll() is None:
                time.sleep(limits.poll_seconds)
                elapsed = time.monotonic() - started
                rss = _group_rss_mb(pgid)
                peak = max(peak, rss)
                if (job / "cancel").exists() or (should_cancel is not None and should_cancel()):
                    reason = "canceled"
                elif elapsed > limits.wall_seconds:
                    reason = "timeout"
                elif rss > limits.max_rss_mb:
                    reason = "memory_exceeded"
                elif _dir_bytes(job) > limits.max_out_mb * 1024 * 1024:
                    reason = "output_exceeded"
                if reason:
                    break
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            _kill_group(pgid)
            proc.wait(timeout=5)
    # Profile denies fork; no argv-based process sweep (which can target unrelated jobs).
    duration = time.monotonic() - started
    out_bytes = _dir_bytes(job / "out")
    if not reason and _dir_bytes(job) > limits.max_out_mb * 1024 * 1024:
        reason = "output_exceeded"
    rc = proc.returncode

    if reason:
        status, detail = reason, {
            "timeout": f"exceeded {limits.wall_seconds}s wall time",
            "memory_exceeded": f"resident memory exceeded {limits.max_rss_mb} MB",
            "output_exceeded": f"job files exceeded {limits.max_out_mb} MB",
            "canceled": "canceled on request",
        }[reason]
    elif rc == 0:
        status, detail = "completed", ""
    elif rc in (128 + signal.SIGXCPU, -signal.SIGXCPU):
        status, detail = "cpu_exceeded", f"exceeded {limits.cpu_seconds}s of CPU time"
    elif rc in (128 + signal.SIGXFSZ, -signal.SIGXFSZ):
        status, detail = "failed", f"a file exceeded {limits.max_file_mb} MB"
    else:
        status, detail = "failed", f"exit code {rc}"
    return JobResult(status, rc, round(duration, 3), round(peak, 1), out_bytes, detail,
                     _tail(job / "stdout.txt"), _tail(job / "stderr.txt"))

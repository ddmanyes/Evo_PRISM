"""Build the Seatbelt (sandbox-exec) profile for one job.

Design, verified with adversarial probes (tests/test_sandbox_isolation.py):

* One process (threads allowed); fork/spawn are denied so descendants cannot escape
  resource accounting or cleanup.
* Default deny. Only interpreter startup, bounded system reads and explicitly
  selected data/job paths are allowed.
* Closed: the network (including unix sockets such as docker.sock), all file writes
  outside the job's own out/tmp/home, reading file CONTENT in every user-data area
  (/Users, /Volumes, /private/tmp, /Library, ...) except an explicit allow-list,
  executing anything except the interpreter, signalling processes outside the sandbox
  (so a job cannot kill the watcher), looking up Mach services (LaunchServices,
  pasteboard, Apple Events are the classic sandbox escapes), and IOKit.
* ``stat`` (file metadata) stays available - path resolution needs it. It reveals that a
  path exists, never its content or a directory listing.
* The firmlinked data volume is closed as well, otherwise /System/Volumes/Data/Users/...
  would bypass the /Users rule.

Paths go into an S-expression, so anything that could break out of a string literal
is rejected rather than escaped.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_./@+-]+$")

# Areas whose file CONTENT is closed unless a path below is explicitly allowed.
_CLOSED_READ_ROOTS = (
    "/Users",
    "/Volumes",
    "/private/tmp",
    "/private/var/folders",
    "/private/var/log",
    "/private/var/tmp",
    "/Library",
    "/opt",
    "/usr/local",
    "/System/Volumes/Data",
)


class ProfileError(ValueError):
    pass


def _path(value: str | Path, what: str) -> str:
    text = str(value)
    if not _SAFE_PATH.fullmatch(text) or ".." in text.split("/"):
        raise ProfileError(f"{what} must be an absolute, plain path (got {text!r})")
    return text


def _resolved(value: str | Path, what: str) -> str:
    """Validate the path as given (before resolve() would hide '..' or a relative form), then canonicalise."""
    _path(value, what)
    return _path(Path(value).resolve(), what)
def build_profile(
    job_dir: str | Path,
    *,
    python: str | Path,
    read_roots: list[str | Path],
    extra_exec: list[str | Path] | None = None,
) -> str:
    """Return the profile text for ``job_dir``.

    ``python`` is the interpreter path as it will be executed (a venv symlink); its
    resolved target and the installation tree behind it are made readable automatically,
    and so is the venv, so callers only list data roots in ``read_roots``.
    """
    job = _resolved(job_dir, "job_dir")
    exe = Path(python)
    exe_real = exe.resolve()
    venv = exe.parent.parent
    install_tree = exe_real.parent.parent
    roots = [job, _resolved(venv, "venv"), _path(install_tree, "python installation")]
    roots += [_resolved(r, "read root") for r in read_roots]
    executables = {_path(exe, "python"), _path(exe_real, "python")}
    executables |= {_resolved(e, "executable") for e in (extra_exec or [])}

    lines = [
        "(version 1)",
        "(deny default)",
        "(allow file-read-metadata)",
        '(allow file-read-data (literal "/") (subpath "/System/Library") (subpath "/usr/lib") (subpath "/usr/share") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random") (literal "/private/etc/localtime"))',
        "(allow sysctl-read)",
        '(allow file-map-executable (subpath "/System/Library") (subpath "/usr/lib") ' + " ".join(f'(subpath "{r}")' for r in sorted(set(roots))) + ")",
        "(deny process-fork)",
        "(allow process-info* (target self))",
        "; no network at all (also covers unix sockets: docker.sock, mDNSResponder, ...)",
        "(deny network*)",
        "; writes: only the job's own output, temp and home",
        "(deny file-write*)",
        f'(allow file-write* (subpath "{job}/out") (subpath "{job}/tmp") (subpath "{job}/home")'
        ' (literal "/dev/null") (literal "/dev/dtracehelper") (literal "/dev/tty"))',
        "; reads: user-data areas are closed (content only; stat stays available) ...",
        "(deny file-read-data " + " ".join(f'(subpath "{r}")' for r in _CLOSED_READ_ROOTS) + ")",
        "; ... except the interpreter, its venv, the job directory and the shared data roots",
        "(allow file-read-data " + " ".join(f'(subpath "{r}")' for r in sorted(set(roots))) + ")",
        "; no spawning of anything but the interpreter itself (children inherit this sandbox)",
        "(deny process-exec*)",
        "(allow process-exec* " + " ".join(f'(literal "{e}")' for e in sorted(executables)) + ")",
        "; signals only inside the sandbox: a job must not be able to kill its supervisor",
        "(deny signal)",
        "(allow signal (target same-sandbox))",
        "(deny process-info* (target others))",
        "; Mach services (LaunchServices, pasteboard, Apple Events, ...) and IOKit",
        "(deny mach-lookup)",
        "(deny iokit-open)",
    ]
    return "\n".join(lines) + "\n"


def scrubbed_env(job_dir: str | Path) -> dict[str, str]:
    """A minimal environment: no inherited secrets, all caches inside the job."""
    job = str(Path(job_dir).resolve())
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": f"{job}/home",
        "TMPDIR": f"{job}/tmp",
        "MPLCONFIGDIR": f"{job}/home/mpl",
        "NUMBA_CACHE_DIR": f"{job}/home/numba",
        "XDG_CACHE_HOME": f"{job}/home/.cache",
        "LOKY_MAX_CPU_COUNT": str(max(1, (os.cpu_count() or 4) // 2)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "OUT_DIR": f"{job}/out",
    }

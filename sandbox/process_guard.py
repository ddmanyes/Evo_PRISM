"""macOS process identity from the installed SDK's sys/proc_info.h ABI."""
from __future__ import annotations

import ctypes
import os
import signal


class BSDInfo(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in (
        "flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid", "rgid",
        "svuid", "svgid", "reserved",
    )] + [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + [
        (n, ctypes.c_uint32) for n in ("nfiles", "pgid", "pjobc", "tdev", "tpgid")
    ] + [("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]


def process_identity(pid: int) -> dict | None:
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    query = lib.proc_pidinfo
    query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    query.restype = ctypes.c_int
    info = BSDInfo()
    size = query(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
    if size == 0:
        # ESRCH means exited. Other failures must not be mistaken for absence.
        import errno
        if ctypes.get_errno() == errno.ESRCH:
            return None
        raise OSError(ctypes.get_errno(), "cannot establish process identity")
    if size != ctypes.sizeof(info):
        raise RuntimeError("unsupported proc_bsdinfo ABI")
    return {key: int(getattr(info, key)) for key in ("pid", "pgid", "uid", "start_sec", "start_usec")}


def stop_owned_process(expected: dict) -> bool:
    """Never kill a recycled PID, a foreign UID or a non-owned process group."""
    pid = expected["pid"]
    if pid <= 1 or pid == os.getpid() or expected["uid"] != os.getuid() or expected["pgid"] != pid:
        raise ValueError("invalid owned process identity")
    current = process_identity(pid)
    if current != expected:
        return False
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return False
    return True

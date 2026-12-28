"""Member-controlled submission fields; execution policy is server-owned."""
from __future__ import annotations

import re


def validate_submission(arguments: dict) -> dict:
    if not isinstance(arguments, dict):
        raise ValueError("sandbox arguments must be an object")
    allowed = {"code", "description", "sample_id", "requested_by", "task_id", "revision_id", "previous_revision_id", "change_kind", "change_reason"}
    if set(arguments) - allowed:
        raise ValueError("unexpected sandbox arguments")
    for name, maximum in (("code", 262144), ("description", 2048), ("sample_id", 128)):
        value = arguments.get(name)
        if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > maximum:
            raise ValueError(f"invalid sandbox {name}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", arguments["sample_id"]):
        raise ValueError("invalid sandbox sample_id")
    return {k: arguments[k] for k in allowed - {"requested_by"} if k in arguments}

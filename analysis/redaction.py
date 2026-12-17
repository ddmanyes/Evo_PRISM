"""Redaction and size-capping for records kept about tool calls.

Everything stored by the tool-call log passes through here first. Redaction is
best effort (key names and well-known token shapes); it cannot recognise an
arbitrary secret pasted into free text, so the log is admin-readable only.
"""

from __future__ import annotations

import hashlib
import json
import re

REDACTED = "[REDACTED]"
DEFAULT_MAX_ARGUMENT_CHARS = 16_384
DEFAULT_PREVIEW_CHARS = 1_000

_SECRET_KEY = re.compile(
    r"^(?:authorization|cookie|set-cookie|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"token|password|passwd|secret|key_hash)$",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(?:\bepk_[A-Za-z0-9_\-]{8,}|\bsbk_[A-Za-z0-9_\-]{8,}|\blcdda_[A-Za-z0-9_\-]{8,}|"
    r"\bBearer\s+[A-Za-z0-9._\-]{8,})"
)
_INLINE_IMAGE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+")


def _clean(value):
    if isinstance(value, dict):
        return {
            str(k): (REDACTED if _SECRET_KEY.match(str(k)) else _clean(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(REDACTED, value)
    return value


def redact(value, *, max_chars: int = DEFAULT_MAX_ARGUMENT_CHARS) -> tuple[str, bool]:
    """Return (json_text, truncated) with secrets masked and length capped."""
    text = json.dumps(_clean(value), ensure_ascii=False, default=str)
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def sanitize_arguments(tool_name: str, arguments: dict | None) -> dict:
    """Replace bulky or separately archived payloads with a stable reference."""
    cleaned = dict(arguments or {})
    if tool_name == "bio_execute_code" and isinstance(cleaned.get("code"), str):
        code = cleaned["code"]
        cleaned["code"] = {
            "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
            "lines": len(code.splitlines()),
        }
    return cleaned


def preview_result(text: str, *, limit: int = DEFAULT_PREVIEW_CHARS) -> str:
    """Short, image-free, secret-masked preview of a tool result."""
    text = _SECRET_VALUE.sub(REDACTED, _INLINE_IMAGE.sub("[image]", text or ""))
    return text[:limit]

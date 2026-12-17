"""Read a short-lived, hash-only mirror of explicitly enrolled lcdda members.

No raw credential or source database connection is stored here. Missing/stale
snapshots fail closed. Local EP revocation always retains precedence.
"""

import json
import os
import re
import time
from pathlib import Path
from uuid import UUID

from server.identity import Identity, KeyState, Role


class SharedRegistryUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("Shared key registry unavailable")


def lookup_shared_key(digest):
    name = os.environ.get("EP_LCDDA_REGISTRY")
    if not name:
        return None
    try:
        path = Path(name)
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            raise ValueError()
        data = json.loads(path.read_text())
        now = time.time()
        generated = data["generated_at"]
        if data["schema"] != 1 or not -5 <= now - generated <= 180:
            raise ValueError()
        item = data["keys"].get(digest)
        if item is None:
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError()
        if item["revoked"] or (
            item["expires_at"] is not None and item["expires_at"] <= now
        ):
            return KeyState.REVOKED
        user_id = str(UUID(item["user_id"]))
        role = {"member": Role.ANALYST, "reader": Role.VIEWER}[item["role"]]
        return Identity(user_id=user_id, role=role)
    except Exception:
        raise SharedRegistryUnavailable() from None

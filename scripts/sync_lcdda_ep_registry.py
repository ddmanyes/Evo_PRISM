"""Mirror enrolled member hashes into EP; no raw keys, no source database writes.
Run with --once for deployment or continuously as a managed service.
"""

import argparse
import json
import re
import subprocess
import time
from uuid import UUID

SQL = """SELECT COALESCE(json_agg(json_build_object(
 'digest',key_hash,'user_id',user_uuid::text,'role',role,
 'revoked',revoked_at IS NOT NULL,'expires_at',extract(epoch from expires_at))), '[]')
 FROM api_keys WHERE role IN ('member','reader') AND user_uuid IS NOT NULL;"""
WRITER = r"""
import json,os,sys,tempfile
from pathlib import Path
p=Path('/tmp/ep-lcdda-registry.json')
data=json.load(sys.stdin)
assert data['schema']==1 and isinstance(data['keys'],dict)
fd,name=tempfile.mkstemp(prefix='.ep-lcdda-',dir=p.parent)
try:
 os.fchmod(fd,0o600)
 with os.fdopen(fd,'w') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
 os.replace(name,p)
finally:
 if os.path.exists(name):os.unlink(name)
"""


def snapshot(rows, now):
    keys = {}
    for row in rows:
        digest = row["digest"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or row["role"] not in (
            "member",
            "reader",
        ):
            raise ValueError("Invalid registry row")
        user_id = str(UUID(row["user_id"]))
        if digest in keys:
            raise ValueError("Duplicate registry digest")
        keys[digest] = dict(
            user_id=user_id,
            role=row["role"],
            revoked=bool(row["revoked"]),
            expires_at=row["expires_at"],
        )
    return dict(schema=1, generated_at=now, keys=keys)


def sync_once(docker):
    result = subprocess.run(
        [
            docker,
            "exec",
            "-u",
            "postgres",
            "lcdda-pg",
            "psql",
            "-d",
            "postgres",
            "-Atc",
            SQL,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    payload = snapshot(json.loads(result.stdout), time.time())
    subprocess.run(
        [
            docker,
            "exec",
            "-i",
            "-u",
            "evoprism",
            "evo_prism-evo-prism-1",
            "python",
            "-c",
            WRITER,
        ],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
        timeout=20,
    )
    active = sum(
        not k["revoked"] and (k["expires_at"] is None or k["expires_at"] > time.time())
        for k in payload["keys"].values()
    )
    return dict(status="synced", active=active, records=len(payload["keys"]))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--docker", default="/usr/local/bin/docker")
    args = p.parse_args()
    while True:
        try:
            result = sync_once(args.docker)
        except Exception:
            result = {"status": "sync_failed"}  # Never print raw database rows/errors.
        print(json.dumps(result), flush=True)
        if args.once:
            return 0 if result["status"] == "synced" else 1
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())

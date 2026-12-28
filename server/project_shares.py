"""Authenticated, version-scoped project sharing for EP's FastAPI application."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter(prefix="/api/project-shares")
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    version TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS members (
    user_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS files (
    version TEXT NOT NULL REFERENCES projects(version),
    id TEXT NOT NULL, name TEXT NOT NULL, digest TEXT NOT NULL, size INTEGER NOT NULL,
    PRIMARY KEY(version,id), UNIQUE(version,name)
);
CREATE TABLE IF NOT EXISTS grants (
    version TEXT NOT NULL REFERENCES projects(version),
    user_id TEXT NOT NULL REFERENCES members(user_id),
    PRIMARY KEY(version,user_id)
);
CREATE TABLE IF NOT EXISTS events (
    ts TEXT DEFAULT CURRENT_TIMESTAMP, actor TEXT, version TEXT,
    recipient TEXT, action TEXT, changed INTEGER
);
"""


@contextmanager
def connection():
    # Production provisioning creates the database first. Never create it on a request.
    path = Path(os.environ["EP_PROJECT_SHARE_DB"])
    mode = "ro" if os.environ.get("EP_PROJECT_SHARE_READ_ONLY") == "1" else "rw"
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
    finally:
        db.close()


def actor(request):
    identity = getattr(request.state, "identity", None)
    if not identity:
        raise HTTPException(401)
    return identity.user_id


def manager(request):
    user = actor(request)
    owner = os.environ.get("EP_PROJECT_SHARE_OWNER", "")
    try:
        canonical = str(UUID(owner))
    except ValueError:
        canonical = None
    if canonical != user:
        raise HTTPException(403)
    return user


def visible(db, version, user):
    if not db.execute(
        "SELECT 1 FROM grants WHERE version=? AND user_id=?", (version, user)
    ).fetchone():
        raise HTTPException(404)


@router.get("")
def my_projects(request: Request):
    user = actor(request)
    with connection() as db:
        return [
            r[0]
            for r in db.execute(
                "SELECT version FROM grants WHERE user_id=? ORDER BY version", (user,)
            )
        ]


@router.get("/{version}/grants")
def list_grants(version: str, request: Request):
    manager(request)
    with connection() as db:
        return [
            r[0]
            for r in db.execute(
                "SELECT user_id FROM grants WHERE version=? ORDER BY user_id", (version,)
            )
        ]


def change(request, version, recipient, grant):
    user = manager(request)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM projects WHERE version=?", (version,)).fetchone():
            raise HTTPException(404)
        if not db.execute("SELECT 1 FROM members WHERE user_id=?", (recipient,)).fetchone():
            raise HTTPException(404)
        sql = (
            "INSERT OR IGNORE INTO grants VALUES (?,?)"
            if grant
            else "DELETE FROM grants WHERE version=? AND user_id=?"
        )
        changed = db.execute(sql, (version, recipient)).rowcount
        db.execute(
            "INSERT INTO events(actor,version,recipient,action,changed) VALUES (?,?,?,?,?)",
            (user, version, recipient, "grant" if grant else "revoke", changed),
        )
    return {"changed": bool(changed)}


@router.put("/{version}/grants/{recipient}")
def grant(version: str, recipient: str, request: Request):
    return change(request, version, recipient, True)


@router.delete("/{version}/grants/{recipient}")
def revoke(version: str, recipient: str, request: Request):
    return change(request, version, recipient, False)


@router.get("/{version}/files")
def files(version: str, request: Request):
    user = actor(request)
    with connection() as db:
        visible(db, version, user)
        return [
            dict(r)
            for r in db.execute(
                "SELECT id,name,digest,size FROM files WHERE version=? ORDER BY name", (version,)
            )
        ]


@router.get("/{version}/files/{file_id}")
def download(version: str, file_id: str, request: Request):
    user = actor(request)
    with connection() as db:
        visible(db, version, user)
        row = db.execute(
            "SELECT name,digest,size FROM files WHERE version=? AND id=?", (version, file_id)
        ).fetchone()
    if not row:
        raise HTTPException(404)
    import re

    if not re.fullmatch("[0-9a-f]{64}", row["digest"]):
        raise HTTPException(503)
    path = Path(os.environ["EP_PROJECT_SHARE_OBJECTS"]) / row["digest"]
    if path.is_symlink() or not path.is_file() or path.stat().st_size != row["size"]:
        raise HTTPException(503)
    return FileResponse(
        path,
        filename=Path(row["name"]).name,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )

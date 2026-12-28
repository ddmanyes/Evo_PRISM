"""Append-only task lineage and review evidence; never a training authorization."""

from __future__ import annotations
import os
import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from server.identity import Role

KINDS = ("initial", "bug_fix", "requirement_change", "exploration", "optimization", "retry")
FIELDS = ("task_id", "previous_revision_id", "change_kind", "change_reason")


@contextmanager
def connection():
    from config.settings import EP_DECISION_STATE_PATH

    path = Path(EP_DECISION_STATE_PATH).with_name("ep_revision_tracking.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS revisions (
          revision_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, owner TEXT NOT NULL,
          sample_id TEXT NOT NULL, previous_revision_id TEXT REFERENCES revisions(revision_id),
          change_kind TEXT NOT NULL, change_reason TEXT NOT NULL, purpose TEXT NOT NULL,
          source_kind TEXT NOT NULL, code_sha256 TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS task_idx ON revisions(task_id, owner);
        CREATE TABLE IF NOT EXISTS bindings (
          revision_id TEXT PRIMARY KEY REFERENCES revisions(revision_id), reference_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS failures (
          revision_id TEXT PRIMARY KEY REFERENCES revisions(revision_id), error_type TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reviews (
          review_id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
          reviewer TEXT NOT NULL, verdict TEXT NOT NULL, reason TEXT NOT NULL, evidence_ref TEXT NOT NULL,
          supersedes_review_id TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        with con:
            yield con
    finally:
        con.close()


def text(value, name, maximum=2048, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > maximum:
        raise ValueError("invalid " + name)
    return value.strip()


def visible(con, revision_id, actor):
    row = con.execute("SELECT * FROM revisions WHERE revision_id=?", (revision_id,)).fetchone()
    if row is None or (actor.role is not Role.ADMIN and row["owner"] != actor.user_id):
        raise ValueError("revision not found or not accessible")
    return dict(row)


def reserve(args, actor, source_kind):
    """Reserve evidence before side effects; an interrupted submission remains unknown."""
    if actor.role is Role.VIEWER:
        raise ValueError("analyst role required")
    task = text(args.get("task_id"), "task_id", 128, False)
    previous = text(args.get("previous_revision_id"), "previous_revision_id", 128, False)
    sample = text(args.get("sample_id"), "sample_id", 128)
    purpose = text(args.get("description") or args.get("summary"), "task purpose")
    kind = args.get("change_kind") or ("retry" if previous else "initial")
    if kind not in KINDS or bool(previous) == (kind == "initial"):
        raise ValueError("initial is only for a first revision; revisions require a change kind")
    reason = text(
        args.get("change_reason") or ("initial submission" if not previous else None),
        "change_reason",
    )
    with connection() as con:
        con.execute("BEGIN IMMEDIATE")
        if previous:
            parent = visible(con, previous, actor)
            if parent["owner"] != actor.user_id or parent["sample_id"] != sample:
                raise ValueError("parent must have same owner and sample")
            if task is not None and task != parent["task_id"]:
                raise ValueError("parent belongs to a different task")
            task = parent["task_id"]
        else:
            task = task or uuid.uuid4().hex
            if con.execute("SELECT 1 FROM revisions WHERE task_id=?", (task,)).fetchone():
                raise ValueError("existing task requires previous_revision_id")
        rid = uuid.uuid4().hex
        code = args.get("code")
        code_hash = hashlib.sha256(code.encode()).hexdigest() if isinstance(code, str) else None
        con.execute(
            "INSERT INTO revisions(revision_id,task_id,owner,sample_id,previous_revision_id,change_kind,change_reason,purpose,source_kind,code_sha256) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                task,
                actor.user_id,
                sample,
                previous,
                kind,
                reason,
                purpose,
                source_kind,
                code_hash,
            ),
        )
    return {
        "task_id": task,
        "revision_id": rid,
        "previous_revision_id": previous,
        "change_kind": kind,
        "change_reason": reason,
    }


def bind(revision_id, reference_id):
    with connection() as con:
        con.execute("INSERT INTO bindings VALUES (?,?)", (revision_id, str(reference_id)))


def failed(revision_id, exc):
    with connection() as con:
        con.execute("INSERT INTO failures VALUES (?,?)", (revision_id, type(exc).__name__))


def outcome(con, row, store):
    binding = con.execute(
        "SELECT reference_id FROM bindings WHERE revision_id=?", (row["revision_id"],)
    ).fetchone()
    if not binding:
        # Reconcile the cross-database crash window from authenticated durable metadata.
        table, key, column = (
            ("analysis_jobs", "job_id", "arguments")
            if row["source_kind"] == "sandbox"
            else ("analysis_history", "analysis_id", "parameters")
        )
        with store.read_conn() as db:
            candidates = db.execute(
                f"SELECT {key}, {column} FROM {table} WHERE requested_by=? AND CAST({column} AS TEXT) LIKE ?",
                [row["owner"], "%" + row["revision_id"] + "%"],
            ).fetchall()
        matches = []
        for ref, raw in candidates:
            value = json.loads(raw) if isinstance(raw, str) else (raw or {})
            tracking = (
                value if row["source_kind"] == "sandbox" else value.get("revision_tracking", {})
            )
            if (
                tracking.get("revision_id") == row["revision_id"]
                and tracking.get("task_id") == row["task_id"]
            ):
                matches.append(str(ref))
        if len(matches) == 1:
            con.execute(
                "INSERT OR IGNORE INTO bindings VALUES (?,?)", (row["revision_id"], matches[0])
            )
            binding = (matches[0],)
    if not binding:
        failure = con.execute(
            "SELECT error_type FROM failures WHERE revision_id=?", (row["revision_id"],)
        ).fetchone()
        return {
            "status": "UNKNOWN_SUBMISSION_ERROR" if failure else "UNKNOWN_UNBOUND",
            "error_type": failure[0] if failure else None,
        }
    reference = binding[0]
    if row["source_kind"] == "sandbox":
        job = store.get_job(reference)
        if not job or job["requested_by"] != row["owner"]:
            return {"status": "UNKNOWN_SOURCE", "reference_id": reference}
        result = job.get("result")
        result = json.loads(result) if isinstance(result, str) else result
        return {
            "status": job["status"],
            "job_id": reference,
            "analysis_id": (result or {}).get("analysis_id"),
            "error": job.get("error"),
        }
    with store.read_conn() as db:
        source = db.execute(
            "SELECT status, parameters FROM analysis_history WHERE analysis_id=? AND requested_by=?",
            [reference, row["owner"]],
        ).fetchone()
    if not source:
        return {"status": "UNKNOWN_SOURCE", "reference_id": reference}
    params = json.loads(source[1]) if isinstance(source[1], str) else (source[1] or {})
    return {
        "status": source[0],
        "analysis_id": reference,
        "code_files": params.get("_code", {}).get("files", []),
    }


def task_history(args):
    from server.auth import current_identity
    from store.factory import get_store

    actor = current_identity()
    task = text(args.get("task_id"), "task_id", 128)
    limit = int(args.get("limit", 100))
    offset = int(args.get("offset", 0))
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("invalid pagination")
    with connection() as con:
        condition = "task_id=?"
        values = [task]
        if actor.role is not Role.ADMIN:
            condition += " AND owner=?"
            values.append(actor.user_id)
        total = con.execute("SELECT count(*) FROM revisions WHERE " + condition, values).fetchone()[
            0
        ]
        if not total:
            raise ValueError("task not found or not accessible")
        rows = con.execute(
            "SELECT * FROM revisions WHERE " + condition + " ORDER BY rowid LIMIT ? OFFSET ?",
            values + [limit, offset],
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            record["execution"] = outcome(con, record, get_store())
            record["reviews"] = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM reviews WHERE revision_id=? ORDER BY rowid",
                    (row["revision_id"],),
                )
            ]
            record["acceptance"] = (
                record["reviews"][-1]["verdict"] if record["reviews"] else "unreviewed"
            )
            record["training_permission"] = False
            record["gold"] = False
            result.append(record)
    return json.dumps(
        {
            "task_id": task,
            "revisions": result,
            "total": total,
            "next_offset": offset + len(result) if offset + len(result) < total else None,
            "training_permission": False,
        },
        ensure_ascii=False,
        default=str,
    )


def review(args):
    from server.auth import current_identity
    from store.factory import get_store

    actor = current_identity()
    if actor.role is not Role.ADMIN:
        raise ValueError("admin review required")
    rid = text(args.get("revision_id"), "revision_id", 128)
    verdict = args.get("verdict")
    if verdict not in ("accepted", "rejected", "needs_changes"):
        raise ValueError("invalid verdict")
    reason = text(args.get("reason"), "review reason")
    evidence = text(args.get("evidence_ref"), "evidence_ref")
    with connection() as con:
        con.execute("BEGIN IMMEDIATE")
        row = visible(con, rid, actor)
        if verdict == "accepted" and outcome(con, row, get_store())["status"] not in (
            "succeeded",
            "completed",
        ):
            raise ValueError("only a completed revision may be accepted")
        last = con.execute(
            "SELECT review_id FROM reviews WHERE revision_id=? ORDER BY rowid DESC LIMIT 1", (rid,)
        ).fetchone()
        expected = args.get("supersedes_review_id")
        if expected != (last[0] if last else None):
            raise ValueError("stale review: specify latest supersedes_review_id")
        review_id = uuid.uuid4().hex
        con.execute(
            "INSERT INTO reviews(review_id,revision_id,reviewer,verdict,reason,evidence_ref,supersedes_review_id) VALUES(?,?,?,?,?,?,?)",
            (review_id, rid, actor.user_id, verdict, reason, evidence, expected),
        )
    return json.dumps(
        {
            "review_id": review_id,
            "revision_id": rid,
            "verdict": verdict,
            "training_permission": False,
            "gold": False,
        }
    )

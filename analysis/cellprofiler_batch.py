"""Durable sequential CP batch orchestration; no pooling or automatic replay."""

from datetime import datetime, timezone
from pathlib import Path
import copy
import csv
import hashlib
import json
import os

from config import settings
from server.auth import current_identity
from server.identity import Role
from server.cellprofiler_batch_schema import BATCH_RUN_SCHEMA
from store.factory import get_store
from analysis.run_context import analysis_run
from analysis.tool_registry import register_tool_on_import
from analysis import cellprofiler_ep as cp, cellprofiler_bridge as bridge, stain_quant_ep as sq
from analysis.cellprofiler_batch_context import batch_parent, batch_child, batch_notify

VERSION = "1.0.0-phase4"
ASSETS = ("request_manifest.json", "batch_manifest.json", "batch_items.csv", "report.md")


def root():
    path = (Path(settings.BIO_DB_ROOT) / "results" / "cellprofiler_batches").absolute()
    if any(parent.is_symlink() for parent in [path, *path.parents]):
        raise ValueError("Batch結果根目錄不可為symlink。")
    return path


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def params(args):
    import jsonschema

    public = {k: v for k, v in args.items() if k not in ("requested_by", "_job_id", "_lease_owner")}
    try:
        jsonschema.validate(public, BATCH_RUN_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ValueError("Batch參數格式不符：" + exc.message) from exc
    public = json.loads(canonical(public))  # Freeze a detached exact request snapshot.
    if len({row["item_id"] for row in public["items"]}) != len(public["items"]):
        raise ValueError("Batch item_id不可重複。")
    if public.get("title") and (
        not public["title"].strip() or any(ord(c) < 32 for c in public["title"])
    ):
        raise ValueError("Batch title不可為空白或控制字元。")
    for row in public["items"]:
        cp.params(row["request"])
    return public


def preflight(args):
    sq._actor()
    public = params(args)
    for row in public["items"]:
        cp.preflight(row["request"])
    if public.get("retry_of"):
        owned_run(public["retry_of"])
    return public


def link_child(store, child_id, parent_id, owner):
    """Treat missing DB lineage as a child failure, not best-effort metadata."""
    with store.read_conn() as con:
        parent = con.execute(
            "SELECT requested_by, analysis_type, status FROM analysis_history WHERE analysis_id = ?",
            [parent_id],
        ).fetchone()
    if (
        not parent
        or parent[0] != owner
        or parent[1] != "cellprofiler_batch"
        or parent[2] != "running"
    ):
        raise PermissionError("Batch parent identity/state不一致。")
    store.update_history(child_id, parent_analysis_id=parent_id)
    with store.read_conn() as con:
        row = con.execute(
            "SELECT parent_analysis_id, requested_by FROM analysis_history WHERE analysis_id = ?",
            [child_id],
        ).fetchone()
    if not row or row[0] is None or str(row[0]) != str(parent_id) or row[1] != owner:
        raise ValueError("Batch child-parent lineage寫入未確認。")


def _control(store, job_id, lease_owner, owner):
    job = store.get_job(job_id)
    if job and job.get("requested_by") == owner and job.get("cancel_requested"):
        return "CANCELED"
    try:
        bridge.assert_lease(store, job_id, lease_owner, owner)
    except ValueError:
        return "LEASE_LOST"
    return None


def _verify_request_manifest(folder, manifest):
    record = bridge.read(folder / "request_manifest.json", folder)
    if bridge.sha(folder / "request_manifest.json") != manifest["request_manifest_sha256"]:
        raise ValueError("Batch immutable request manifest hash已變更。")
    if record["analysis_id"] != manifest["analysis_id"] or record["owner"] != manifest["owner"]:
        raise ValueError("Batch immutable request identity不一致。")
    frozen = record["items"]
    if [(r["item_id"], r["request_sha256"]) for r in manifest["items"]] != [
        (r["item_id"], r["request_sha256"]) for r in frozen
    ]:
        raise ValueError("Batch ordered item identity/hash不一致。")
    for row in frozen:
        if digest(row["request"]) != row["request_sha256"]:
            raise ValueError("Batch frozen child request hash不一致。")
    return record


def checkpoint(folder, manifest):
    _verify_request_manifest(folder, manifest)
    rows = manifest["items"]
    manifest["denominators"] = {
        "total": len(rows),
        "succeeded": sum(r["status"] == "SUCCEEDED" for r in rows),
        "failed": sum(r["status"] == "FAILED" for r in rows),
        "running": sum(r["status"] == "RUNNING" for r in rows),
        "not_run": sum(r["status"].startswith("NOT_RUN") for r in rows),
    }
    if sum(v for k, v in manifest["denominators"].items() if k != "total") != len(rows):
        raise ValueError("Batch item state denominator不一致。")
    manifest["updated_utc"] = datetime.now(timezone.utc).isoformat()
    bridge.atomic_json(folder / "batch_manifest.json", manifest)


def _stop(folder, manifest, start, reason):
    for row in manifest["items"][start:]:
        if row["status"] == "NOT_RUN":
            row["status"] = "NOT_RUN_CANCELED" if reason == "CANCELED" else "NOT_RUN_LEASE_LOST"
    manifest["state"] = reason
    checkpoint(folder, manifest)
    raise ValueError(
        "Batch " + reason + "; parent=" + manifest["analysis_id"] + "; partial manifest retained"
    )


def _write_tables(folder, manifest):
    columns = [
        "item_id",
        "request_sha256",
        "status",
        "analysis_id",
        "attempt_id",
        "error",
        "result_url",
    ]
    path = folder / "batch_items.csv"
    with bridge.retry_file(lambda: path.open("x", newline="")) as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in manifest["items"]:
            writer.writerow({key: row.get(key, "") for key in columns})
    bridge.sha(path)
    with bridge.retry_file(lambda: (folder / "report.md").open("x")) as stream:
        stream.write(
            "CellProfiler batch\n\n"
            + manifest["state"]
            + "\n\n"
            + json.dumps(manifest["denominators"])
            + "\n\nQueue completion means transport completion. Each image retains its own object-set denominators; no pooled cells or biological inference.\n"
        )


@register_tool_on_import(
    tool_name="bio_run_cellprofiler_batch",
    version=VERSION,
    description="順序執行明列的CellProfiler單圖工作，保留每圖成功／失敗／未跑分母與parent lineage；不跨圖pool cells。",
    backfill_on_return=False,
)
def run_batch(args):
    actor = sq._actor()
    if args.get("requested_by", actor.user_id) != actor.user_id:
        raise PermissionError("Batch queue owner身份不一致。")
    public = params(args)
    store = get_store()
    job_id, lease_owner = args.get("_job_id"), args.get("_lease_owner")
    bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
    if public.get("retry_of"):
        owned_run(public["retry_of"])
    run = analysis_run(
        None,
        "cellprofiler_batch",
        params=public,
        requested_by=actor.user_id,
        tool_name="bio_run_cellprofiler_batch",
        strict_artifacts=True,
        short_connections=True,
    )
    folder = root() / run.analysis_id
    starts = root() / "queue_starts"
    starts.mkdir(parents=True, exist_ok=True)
    sq._identifier(job_id)
    marker = starts / (job_id + ".json")
    try:
        with bridge.retry_file(lambda: marker.open("x")) as stream:
            json.dump(
                {
                    "job_id": job_id,
                    "owner": actor.user_id,
                    "analysis_id": run.analysis_id,
                    "request_sha256": digest(public),
                },
                stream,
            )
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise ValueError("Batch queue job已啟動過；不自動重播，請建立新的retry_of batch。") from exc
    folder.mkdir(parents=True, exist_ok=False)
    frozen = {
        "schema": "ep-cp-batch-request/v1",
        "analysis_id": run.analysis_id,
        "owner": actor.user_id,
        "items": [{**row, "request_sha256": digest(row["request"])} for row in public["items"]],
    }
    bridge.atomic_json(folder / "request_manifest.json", frozen)
    manifest = {
        "schema": "ep-cp-batch/v1",
        "analysis_id": run.analysis_id,
        "owner": actor.user_id,
        "queue_job_id": job_id,
        "title": public.get("title", "CellProfiler batch"),
        "retry_of": public.get("retry_of"),
        "request_manifest_sha256": bridge.sha(folder / "request_manifest.json"),
        "state": "RUNNING",
        "items": [
            {
                "item_id": row["item_id"],
                "request_sha256": row["request_sha256"],
                "status": "NOT_RUN",
                "analysis_id": None,
                "attempt_id": None,
                "error": None,
            }
            for row in frozen["items"]
        ],
        "limits": [
            "One queue job, explicit ordered images; no automatic interrupted-batch replay",
            "Per-image object identities and NA retained; no cross-image pooling",
            "Queue completion is not scientific success; biological quality NOT_VALIDATED",
        ],
    }
    checkpoint(folder, manifest)
    try:
        with run:
            parent_token = batch_parent.set(run.analysis_id)
            try:
                for index, source in enumerate(frozen["items"]):
                    _verify_request_manifest(folder, manifest)
                    reason = _control(store, job_id, lease_owner, actor.user_id)
                    if reason:
                        _stop(folder, manifest, index, reason)
                    row = manifest["items"][index]
                    row["status"] = "RUNNING"
                    checkpoint(folder, manifest)
                    child_token = batch_child.set(None)

                    def notify(child, row=row):
                        row.update(child)
                        checkpoint(folder, manifest)

                    notify_token = batch_notify.set(notify)
                    try:
                        result = cp.run_cellprofiler(
                            {
                                **copy.deepcopy(source["request"]),
                                "requested_by": actor.user_id,
                                "_job_id": job_id,
                                "_lease_owner": lease_owner,
                            }
                        )
                        row.update(
                            status="SUCCEEDED",
                            **{k: result[k] for k in ("analysis_id", "attempt_id", "result_url")},
                        )
                        row["counts"] = result["counts"]
                    except Exception as exc:
                        row.update(batch_child.get() or {})
                        row.update(status="FAILED", error=str(exc), error_type=type(exc).__name__)
                    finally:
                        batch_notify.reset(notify_token)
                        batch_child.reset(child_token)
                    checkpoint(folder, manifest)
                    reason = _control(store, job_id, lease_owner, actor.user_id)
                    if reason:
                        _stop(folder, manifest, index + 1, reason)
            finally:
                batch_parent.reset(parent_token)
            den = manifest["denominators"]
            manifest["state"] = (
                "ALL_SUCCEEDED"
                if den["succeeded"] == den["total"]
                else "ALL_FAILED"
                if not den["succeeded"]
                else "PARTIAL_FAILURE"
            )
            checkpoint(folder, manifest)
            _write_tables(folder, manifest)
            manifest["artifacts"] = {
                name: bridge.sha(folder / name)
                for name in ("request_manifest.json", "batch_items.csv", "report.md")
            }
            checkpoint(folder, manifest)
            for name in ASSETS:
                cp._copy(
                    bridge.safe(folder / name, folder),
                    folder / "artifact_staging" / name,
                    bridge.sha(folder / name),
                )
                run.artifact(
                    folder / "artifact_staging" / name,
                    Path(name).suffix.lstrip("."),
                    name,
                    "cellprofiler_batch_" + Path(name).stem,
                )
            reason = _control(store, job_id, lease_owner, actor.user_id)
            if reason:
                _stop(folder, manifest, len(frozen["items"]), reason)
            run.complete(
                folder / "report.md",
                "CellProfiler batch " + manifest["state"] + ": " + json.dumps(den),
                summary_metrics=den,
            )
    except BaseException as exc:
        manifest["error"] = str(exc)
        if manifest["state"] in ("ALL_SUCCEEDED", "PARTIAL_FAILURE", "ALL_FAILED"):
            manifest["child_outcome"] = manifest["state"]
            manifest["state"] = "FAILED"
        if manifest["state"] == "RUNNING":
            reason = _control(store, job_id, lease_owner, actor.user_id)
            for row in manifest["items"]:
                if row["status"] == "RUNNING":
                    row.update(status="FAILED", error=str(exc))
                elif row["status"] == "NOT_RUN" and reason:
                    row["status"] = (
                        "NOT_RUN_CANCELED" if reason == "CANCELED" else "NOT_RUN_LEASE_LOST"
                    )
            manifest["state"] = reason or "FAILED"
        checkpoint(folder, manifest)
        raise
    return {
        "analysis_id": run.analysis_id,
        "state": manifest["state"],
        "denominators": manifest["denominators"],
        "result_url": "/cellprofiler/batch?analysis_id=" + run.analysis_id,
    }


def execute_batch(args):
    return json.dumps(run_batch(args), ensure_ascii=False)


def owned_run(analysis_id):
    sq._identifier(analysis_id)
    actor = current_identity()
    with get_store().read_conn() as con:
        row = con.execute(
            "SELECT requested_by, analysis_type, status FROM analysis_history WHERE analysis_id = ?",
            [analysis_id],
        ).fetchone()
    if (
        not row
        or row[1] != "cellprofiler_batch"
        or (actor.role is not Role.ADMIN and row[0] != actor.user_id)
    ):
        raise PermissionError("Batch不存在或無權存取。")
    folder = root() / analysis_id
    manifest = bridge.read(folder / "batch_manifest.json", root())
    if manifest["analysis_id"] != analysis_id or manifest["owner"] != row[0]:
        raise ValueError("Batch manifest owner/identity不一致。")
    _verify_request_manifest(folder, manifest)
    return manifest, folder, row[2]


def get_batch(args):
    manifest, folder, history_status = owned_run(str(args.get("analysis_id", "")))
    job = get_store().get_job(manifest["queue_job_id"])
    return json.dumps(
        {
            "manifest": manifest,
            "history_status": history_status,
            "queue_status": job.get("status") if job else "UNKNOWN",
            "assets": {
                name: bridge.sha(bridge.safe(folder / name, folder))
                for name in ASSETS
                if (folder / name).is_file()
            },
        },
        ensure_ascii=False,
    )


def asset(analysis_id, name):
    manifest, folder, _ = owned_run(analysis_id)
    if name not in ASSETS:
        raise FileNotFoundError("Batch artifact不存在。")
    path = bridge.safe(folder / name, folder)
    if name == "request_manifest.json" and bridge.sha(path) != manifest["request_manifest_sha256"]:
        raise ValueError("Batch immutable request hash已變更。")
    if name in manifest.get("artifacts", {}) and bridge.sha(path) != manifest["artifacts"][name]:
        raise ValueError("Batch成果hash已變更。")
    return path

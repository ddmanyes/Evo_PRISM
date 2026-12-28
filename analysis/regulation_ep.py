"""Regulation source library and owner-scoped EP queue execution."""

from pathlib import Path
import hashlib
import json
import uuid
import shutil
from config import settings
from server.auth import current_identity
from server.identity import Role
from store.factory import get_store
from analysis.run_context import analysis_run
from analysis.tool_registry import register_tool_on_import
from analysis import regulation_core as core
from analysis import cellprofiler_bridge as files
from server.regulation_schema import RUN_SCHEMA

VERSION = "1.1.0"


def root():
    return Path(settings.BIO_DB_ROOT) / "regulation_library"


def results():
    return Path(settings.BIO_DB_ROOT) / "results" / "regulation"


def inputs():
    return Path(settings.BIO_DB_ROOT) / "regulation_inputs"


def actor(write=False):
    a = current_identity()
    if not a.permits(Role.ANALYST if write else Role.VIEWER):
        raise PermissionError("權限不足")
    return a


def catalog():
    actor()
    data = files.read(root() / "catalog.json", root())
    return {**data, "modes": core.MODES, "version": VERSION}


def identify(value):
    import re

    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{24}", value):
        raise ValueError("無效資料ID")
    return value


def resolve(value):
    a = actor()
    identify(value)
    for item in catalog()["entries"]:
        if item["id"] == value:
            path = files.safe(root() / item["path"], root())
            if files.sha(path) != item["sha256"]:
                raise ValueError("共享來源hash不符")
            return item, path
    owner = hashlib.sha256(a.user_id.encode()).hexdigest()[:24]
    folder = inputs() / owner / value
    try:
        meta = files.read(folder / "input.json", inputs())
    except FileNotFoundError:
        raise PermissionError("輸入不存在或無權存取")
    if meta["owner"] != a.user_id or meta["id"] != value:
        raise PermissionError("輸入身分不符")
    path = files.safe(folder / meta["stored_name"], inputs())
    if files.sha(path) != meta["sha256"]:
        raise ValueError("上傳來源hash不符")
    return meta, path


def finish_upload(path, name, ident):
    a = actor(True)
    df = core.read_table(path)
    meta = {
        "id": ident,
        "owner": a.user_id,
        "stored_name": path.name,
        "name": name,
        "sha256": files.sha(path),
        "bytes": path.stat().st_size,
        "kind": "table",
        "group": "uploaded",
        "warnings": [],
        "rows": len(df),
        "columns": list(df.columns),
    }
    files.atomic_json(path.parent / "input.json", meta)
    return meta


def preview(value):
    meta, path = resolve(value)
    if meta["kind"] == "table":
        df = core.read_table(path)
        head = df.head(30).iloc[:, :40]
        return {
            "meta": meta,
            "rows": len(df),
            "columns": list(df.columns),
            "preview": json.loads(head.to_json(orient="records")),
            "preview_truncated": len(df) > 30 or len(df.columns) > 40,
        }
    if meta["kind"] in {"document", "method"}:
        return {"meta": meta, "text": path.read_text(encoding="utf-8-sig")[:50000]}
    return {"meta": meta}


def params(args):
    import jsonschema

    p = {k: v for k, v in args.items() if k not in {"requested_by", "_job_id", "_lease_owner"}}
    try:
        jsonschema.validate(p, RUN_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ValueError(exc.message) from exc
    if p["mode"] == "motif_logo":
        if p.get("secondary_id"):
            raise ValueError("motif_logo不使用第二資料表")
        if p.get("params", {}).get("matrix_type") not in {"counts", "probabilities"}:
            raise ValueError("motif_logo需明列matrix_type")
    # Refuse NaN/infinity even when a JSON parser accepts nonstandard numbers.
    json.dumps(p, allow_nan=False)
    actor(True)
    for key in ["input_id", "secondary_id"]:
        if p.get(key):
            meta, path = resolve(p[key])
            if meta["kind"] != "table":
                raise ValueError("分析輸入需CSV/TSV")
            if any("過時" in x for x in meta.get("warnings", [])):
                raise ValueError("過時歷史表僅供查閱，不可作新分析來源")
            if (
                meta.get("project") == "requlon"
                and any("96/120h" in x for x in meta.get("warnings", []))
                and p["mode"] in {"timecourse", "tf_ulm", "modules", "multiomics", "geneset"}
                and not p.get("params", {}).get("exploratory_batch")
            ):
                raise ValueError("9時間點來源需明示exploratory_batch=true，或選0–72h主線資料")
    return p


@register_tool_on_import(
    tool_name="bio_run_regulation",
    version=VERSION,
    description="轉錄調控分項分析、矩陣QC、時序、ULM、模組、基因集、多組學、網絡與motif表格／ATCG序列標誌圖。",
    backfill_on_return=False,
)
def execute(args):
    a = actor(True)
    p = params(args)
    store = get_store()
    job = args.get("_job_id")
    lease = args.get("_lease_owner")
    files.assert_lease(store, job, lease, a.user_id)
    meta, path = resolve(p["input_id"])
    second = None
    secondary_meta = None
    if p.get("secondary_id"):
        secondary_meta, second = resolve(p["secondary_id"])
    sample_id = "REG_" + hashlib.sha256((a.user_id + meta["id"]).encode()).hexdigest()[:20]
    store.register_sample(
        sample_id,
        "regulation",
        "other",
        "regulation_table",
        "UNKNOWN",
        "UNKNOWN",
        str(path.parent),
        a.user_id,
        "Regulation immutable source " + meta["sha256"],
    )
    provenance = {
        **p,
        "input_sha256": meta["sha256"],
        "secondary_sha256": secondary_meta["sha256"] if secondary_meta else None,
        "source_library_version": "20261022",
        "queue_job_id": job,
        "producer_sha256": files.sha(Path(__file__)),
        "core_sha256": files.sha(Path(core.__file__)),
    }
    if p["mode"] == "motif_logo":
        from analysis import motif_logo

        provenance["motif_logo_sha256"] = files.sha(Path(motif_logo.__file__))
    with analysis_run(
        sample_id,
        "regulation",
        params=provenance,
        requested_by=a.user_id,
        tool_name="bio_run_regulation",
        strict_artifacts=True,
        short_connections=True,
    ) as run:
        folder = results() / str(run.analysis_id)
        folder.mkdir(parents=True, exist_ok=False)
        # Snapshot bytes used by analysis; a concurrent source change fails before use.
        local = folder / ("input" + path.suffix)
        shutil.copyfile(path, local)
        if files.sha(local) != meta["sha256"]:
            raise ValueError("來源複製hash不符")
        if second:
            second_local = folder / ("secondary" + second.suffix)
            shutil.copyfile(second, second_local)
            if files.sha(second_local) != secondary_meta["sha256"]:
                raise ValueError("第二來源複製hash不符")
        output = folder / "output"
        info = core.run(
            p["mode"],
            core.read_table(local),
            p.get("params", {}),
            output,
            core.read_table(second_local) if second else None,
        )
        files.assert_lease(store, job, lease, a.user_id)
        assets = {f.name: files.sha(f) for f in output.iterdir() if f.is_file()}
        summary = {
            "analysis_id": str(run.analysis_id),
            "owner": a.user_id,
            "source_sample_id": sample_id,
            "mode": p["mode"],
            "metrics": info,
            "provenance": provenance,
            "assets": assets,
            "warnings": meta.get("warnings", []) + info.get("warnings", []),
        }
        files.atomic_json(folder / "summary.json", summary)
        report = folder / "report.md"
        report.write_text(
            "# "
            + core.MODES[p["mode"]]
            + "\n\n"
            + json.dumps(info, ensure_ascii=False, indent=2)
            + "\n\n來源與參數另存summary.json；此結果不建立生物學因果。"
        )
        for name in assets:
            staging = folder / "artifact_staging" / name
            staging.parent.mkdir(exist_ok=True)
            shutil.copyfile(output / name, staging)
            run.artifact(staging, staging.suffix.lstrip("."), name, "regulation_" + staging.stem)
        staged = folder / "artifact_staging" / "summary.json"
        shutil.copyfile(folder / "summary.json", staged)
        run.artifact(staged, "json", "分析來源與參數", "regulation_summary")
        files.assert_lease(store, job, lease, a.user_id)
        run.complete(
            report,
            core.MODES[p["mode"]] + "完成",
            summary_metrics={"input_rows": len(core.read_table(local)), "mode": p["mode"]},
        )
    return json.dumps(
        {
            "analysis_id": str(run.analysis_id),
            "result_url": "/regulation?analysis_id=" + str(run.analysis_id),
            "metrics": info,
        },
        ensure_ascii=False,
        allow_nan=False,
    )


def owned(ident):
    try:
        ident = str(uuid.UUID(ident))
    except ValueError:
        raise ValueError("分析ID不合法")
    a = actor()
    with get_store().read_conn() as con:
        row = con.execute(
            "SELECT requested_by,status,analysis_type FROM analysis_history WHERE analysis_id = ?",
            [ident],
        ).fetchone()
    if (
        not row
        or row[1] != "completed"
        or row[2] != "regulation"
        or (a.role is not Role.ADMIN and row[0] != a.user_id)
    ):
        raise PermissionError("分析不存在或無權存取")
    folder = results() / ident
    summary = files.read(folder / "summary.json", results())
    if summary["owner"] != row[0] or summary["analysis_id"] != ident:
        raise ValueError("結果身份不符")
    return summary, folder


def asset(ident, name):
    summary, folder = owned(ident)
    if name not in summary["assets"]:
        raise FileNotFoundError(name)
    p = files.safe(folder / "output" / name, folder)
    if files.sha(p) != summary["assets"][name]:
        raise ValueError("結果hash不符")
    return p


def get_catalog(args):
    data = catalog()
    entries = data.pop("entries")
    for field in ["group", "kind"]:
        if args.get(field):
            entries = [x for x in entries if x[field] == args[field]]
    if args.get("query"):
        entries = [x for x in entries if args["query"].lower() in x["path"].lower()]
    data["matching_entries"] = len(entries)
    data["entries"] = entries[:50]
    data["truncated"] = len(entries) > 50
    return json.dumps(data, ensure_ascii=False)


def get_result(args):
    return json.dumps(owned(args["analysis_id"])[0], ensure_ascii=False)

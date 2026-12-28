"""External analysis result import — generic registration, no re-computation.

Registers analysis results computed OUTSIDE this EP deployment (e.g. on a
different CUDA machine, or via manual bug-recovery) into analysis_history
(+ optional artifact_registry entries), without re-running anything.

Unlike analysis.mcseg_wrapper.register_external_mcseg_result (which cross-checks
n_cells against the actual mask file content), this generic version performs NO
content-level validation of the claimed stats/summary — only path existence and
BIO_DB_ROOT membership are checked. If a given analysis_type ends up needing
frequent external imports, consider adding a dedicated function with type-specific
cross-checks (mirroring register_external_mcseg_result) rather than growing this
one with per-type special cases.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from config.settings import BIO_DB_ROOT  # noqa: E402
from analysis.tool_registry import register_tool_on_import  # noqa: E402

logger = logging.getLogger("evo_prism.external_import")


def _register_artifacts(analysis_id: str, artifact_paths: list[dict]) -> list[str]:
    """Register artifacts for an already-open run and return their ids.

    Uses a dedicated DuckDB connection rather than the seam's deferred
    run.artifact() because the caller contract returns artifact_ids, which the
    seam's flush does not surface (CLAUDE.md §6). analysis_artifacts is
    DuckDB-bound regardless of ER_DB_BACKEND (VSS/HNSW).
    """
    if not artifact_paths:
        return []

    import config.settings as _settings
    from config.db_utils import open_db
    from analysis.artifact_registry import register_artifact

    artifact_ids: list[str] = []
    with open_db(_settings.DUCKDB_PATH) as con:
        for item in artifact_paths:
            p = Path(item["path"])
            if not p.exists():
                logger.warning(f"register_external_analysis_result: artifact 檔不存在，略過: {p}")
                continue
            try:
                p.relative_to(BIO_DB_ROOT)
            except ValueError:
                logger.warning(
                    f"register_external_analysis_result: artifact 不在 BIO_DB_ROOT 底下，略過: {p}"
                )
                continue
            artifact_ids.append(
                register_artifact(
                    con,
                    analysis_id,
                    p,
                    item.get("artifact_type", "figure"),
                    item.get("label", p.stem),
                    artifact_subtype=item.get("artifact_subtype"),
                )
            )
    return artifact_ids


MAX_INLINE_CODE_BYTES = 512 * 1024
MAX_CODE_FILE_BYTES = 5 * 1024 * 1024
MAX_CODE_FILES = 20


def _collect_code(code: str | None, code_paths: list | None) -> list[dict]:
    """Validate submitted code and return [{name, source(Path|bytes), sha256, bytes}]."""
    items: list[dict] = []
    if code:
        data = code.encode("utf-8")
        if len(data) > MAX_INLINE_CODE_BYTES:
            raise ValueError(
                f"inline code is too large ({len(data)} bytes; limit {MAX_INLINE_CODE_BYTES})"
            )
        items.append({"name": "inline_code.txt", "data": data})
    paths = list(code_paths or [])
    if len(items) + len(paths) > MAX_CODE_FILES:
        raise ValueError(f"at most {MAX_CODE_FILES} code files per registration")
    used = {item["name"] for item in items}
    for raw in paths:
        path = Path(raw)
        try:
            path.resolve().relative_to(Path(BIO_DB_ROOT).resolve())
        except ValueError:
            raise ValueError(
                f"code path must be under BIO_DB_ROOT ({BIO_DB_ROOT}): {path}"
            ) from None
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"code path is not a regular file: {path}")
        size = path.stat().st_size
        if size > MAX_CODE_FILE_BYTES:
            raise ValueError(
                f"code file is too large ({size} bytes; limit {MAX_CODE_FILE_BYTES}): {path.name}"
            )
        name = path.name
        if name in used:
            name = f"{len(used)}_{name}"
        used.add(name)
        items.append({"name": name, "path": path})
    for item in items:
        if "data" in item:
            digest, size = hashlib.sha256(item["data"]).hexdigest(), len(item["data"])
        else:
            digest, size = (
                hashlib.sha256(item["path"].read_bytes()).hexdigest(),
                item["path"].stat().st_size,
            )
        item["sha256"], item["bytes"] = digest, size
    return items


def _archive_code(analysis_id: str, items: list[dict], requested_by: str) -> Path:
    folder = Path(BIO_DB_ROOT) / "results" / "external_code" / analysis_id
    folder.mkdir(parents=True, exist_ok=True)
    for item in items:
        target = folder / item["name"]
        if "data" in item:
            target.write_bytes(item["data"])
        else:
            shutil.copyfile(item["path"], target)
    (folder / "code_manifest.json").write_text(
        json.dumps(
            {
                "analysis_id": analysis_id,
                "requested_by": requested_by,
                "archived_at": datetime.now(timezone.utc).isoformat(),
                "files": [
                    {k: v for k, v in i.items() if k in ("name", "sha256", "bytes")} for i in items
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return folder


@register_tool_on_import(
    tool_name="register_external_analysis_result",
    version="1.2.0",
    description=(
        "登記在 EP 系統外部完成的任意類型分析結果(不限 mcseg),補寫 analysis_history"
        " + artifact_registry,不重新執行任何運算。2026-07-21 新增,只做路徑安全檢查"
        "(存在 + 在 BIO_DB_ROOT 底下),不做內容層級交叉核對——跟"
        " mcseg_wrapper.register_external_mcseg_result(會核對 n_cells 對不對得上"
        " mask 檔案)不同,呼叫端要自己保證 summary/params 的正確性。"
        " 2026-07-23 新增 supersedes_analysis_id:登記某筆分析的修正版時,"
        " 明確標記舊記錄 superseded、新記錄 canonical,避免兩筆並存時查詢者"
        " 誤用到已被修正的舊結果(dpcp01時序方向修正案例踩過這個坑)。"
        " 2026-10-13 新增 code / code_paths / code_reason:留存產生此結果的程式碼"
        "(存於 results/external_code/<analysis_id>/,雜湊記入 parameters._code),"
        "供日後檢視與 HELIX 優化;require_code=True 時必須附程式碼或說明原因。"
    ),
)
def register_external_analysis_result(
    sample_id: str,
    analysis_type: str,
    result_path: str | Path,
    summary: str,
    params: dict | None = None,
    requested_by: str = "external_import",
    artifact_paths: list[dict] | None = None,
    supersedes_analysis_id: str | None = None,
    code: str | None = None,
    code_paths: list[str] | None = None,
    code_reason: str | None = None,
    require_code: bool = False,
) -> dict:
    """
    Register an externally-computed analysis result of any type into analysis_history.

    Args:
        analysis_type: free-text label, e.g. "bulk_deg", "mcseg_fullslide",
            "custom_analysis" — matches the analysis_history.analysis_type convention
            used by the other bio_run_* tools.
        result_path: primary output file. Must already exist under BIO_DB_ROOT.
        summary: human-readable one-line summary, stored as-is (not validated).
        artifact_paths: optional list of {"path", "artifact_type", "label",
            "artifact_subtype"} dicts for figures/tables to register in
            artifact_registry. Entries with a missing file or a path outside
            BIO_DB_ROOT are skipped with a warning, not a hard failure.
        supersedes_analysis_id: pass the analysis_id of a specific prior row this
            result corrects/replaces (e.g. a wrong-direction result later fixed).
            That row gets tagged 'superseded' and this new row gets tagged
            'canonical' (analysis_history.tags), so bio_history_lookup and any
            future query can tell which one is authoritative without relying on
            someone reading summary text carefully. Must belong to the same
            sample_id — raises ValueError otherwise. Omit this for independent/
            parallel analyses that don't replace anything (e.g. re-running
            geneset_score with a different marker set — that's a new analysis,
            not a correction, and both remain equally valid).
        code: optional source text of the script that produced the result.
        code_paths: optional script/notebook files (under BIO_DB_ROOT) to keep.
        code_reason: why no code is attached (e.g. a vendor GUI step).
        require_code: when True, registration needs code, code_paths or code_reason.
    """
    from store.factory import get_store

    sample_id = str(sample_id)
    analysis_type = str(analysis_type)
    result_path = Path(result_path)
    params = dict(params or {})
    artifact_paths = artifact_paths or []

    code_items = _collect_code(code, code_paths)
    reason = (code_reason or "").strip()
    if require_code and not code_items and not reason:
        raise ValueError(
            "code is required: attach `code` or `code_paths` (the script that produced this "
            "result), or explain in `code_reason` why there is none"
        )
    if code_items or reason:
        params["_code"] = {
            "files": [{k: i[k] for k in ("name", "sha256", "bytes")} for i in code_items],
            "reason": reason or None,
        }

    store = get_store()
    sample = store.get_sample(sample_id)
    if not sample:
        raise ValueError(
            f"sample_id '{sample_id}' 不存在於 sample_registry，請先 bio_register_sample。"
        )

    if supersedes_analysis_id:
        with store.read_conn() as con:
            parent_row = con.execute(
                "SELECT sample_id FROM analysis_history WHERE analysis_id = ?",
                [supersedes_analysis_id],
            ).fetchone()
        if not parent_row:
            raise ValueError(f"supersedes_analysis_id 不存在：{supersedes_analysis_id}")
        if parent_row[0] != sample_id:
            raise ValueError(
                f"supersedes_analysis_id 屬於不同樣本（{parent_row[0]}），"
                f"跟這次註冊的 sample_id（{sample_id}）不符"
            )

    if not result_path.exists():
        raise FileNotFoundError(
            f"result_path 不存在：{result_path}（外部結果要先複製進 BIO_DB_ROOT 底下）"
        )
    try:
        result_path.relative_to(BIO_DB_ROOT)
    except ValueError:
        raise ValueError(
            f"result_path 必須在 BIO_DB_ROOT（{BIO_DB_ROOT}）底下，容器/其他工具才讀得到；"
            f"收到 {result_path}"
        )

    # 生命週期骨架走 seam（CLAUDE.md §6）；外部結果無「running 中間態」，
    # 但仍用 CM 而非 record_completed_run，因為要在 body 內自行 register_artifact 收 id。
    from analysis.run_context import analysis_run

    with analysis_run(
        sample_id,
        analysis_type,
        params=params,
        requested_by=requested_by,
        parent_analysis_id=supersedes_analysis_id,
        tool_name="register_external_analysis_result",
    ) as run:
        analysis_id = run.analysis_id
        if code_items:
            _archive_code(analysis_id, code_items, requested_by)
        artifact_ids = _register_artifacts(analysis_id, artifact_paths)
        run.complete(result_path, summary)

    # canonical/superseded 標記：對「指定的那一筆舊記錄」翻轉，語意與 seam 的
    # mark_canonical（掃整個 sample+analysis_type）不同，故留在 seam 外顯式呼叫。
    if supersedes_analysis_id:
        store.supersede_by_id(analysis_id, supersedes_analysis_id)

    logger.info(
        f"register_external_analysis_result: analysis_id={analysis_id} "
        f"sample_id={sample_id} analysis_type={analysis_type} "
        f"supersedes={supersedes_analysis_id}"
    )
    return {
        "analysis_id": analysis_id,
        "artifact_ids": artifact_ids,
        "supersedes_analysis_id": supersedes_analysis_id,
    }

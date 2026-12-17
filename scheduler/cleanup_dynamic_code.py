"""清理 dynamic_code 歸檔目錄（預設保留 180 天；被重複執行的程式碼永遠保留）。

`bio_execute_code` 每次執行會在 DYNAMIC_CODE_DIR 留下一個目錄含
code.py / output.txt / traceback.txt / meta.json / fig_*.png。
時間久了磁碟會長大，由本腳本依 meta.json 中的 created_at 清理。

同一份程式碼（SHA-256）被「完成」執行 ≥ 2 次的存檔不會被刪：它們是 HELIX
Code Promotion 的原料（見 analysis/code_promoter.py）。失敗的重複不算。

analysis_history 不動 — 該表永久保存（CLAUDE.md §2 鐵律）；
歷史記錄保留 result_path 字串，但實體目錄已刪。讀回時 bio_read_report
會 raise FileNotFoundError，由呼叫端判斷。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import DYNAMIC_CODE_DIR  # noqa: E402

logger = logging.getLogger(__name__)


MIN_RETENTION_DAYS = 7


def _code_hash(entry: Path, meta: dict) -> str | None:
    recorded = meta.get("code_sha256")
    if recorded:
        return recorded
    try:
        code = entry / "code.py"
        return hashlib.sha256(code.read_bytes()).hexdigest() if code.is_file() else None
    except OSError:
        return None


def _code_lines(entry: Path, meta: dict) -> int:
    try:
        return int(meta["code_lines"])
    except (KeyError, TypeError, ValueError):
        try:
            return len((entry / "code.py").read_text(encoding="utf-8").splitlines())
        except OSError:
            return 0


def _reused_hashes(entries: list[tuple[Path, dict]]) -> set[str]:
    """Hashes of non-trivial code that completed in at least two archives.

    One-liners (smoke tests such as print(1)) are ignored, using the same
    GRADUATION_MIN_CODE_LINES rule as the promotion candidates.
    """
    from config import settings

    counts: dict[str, int] = {}
    for entry, meta in entries:
        if meta.get("status", "completed") != "completed":
            continue
        if _code_lines(entry, meta) < settings.GRADUATION_MIN_CODE_LINES:
            continue
        digest = _code_hash(entry, meta)
        if digest:
            counts[digest] = counts.get(digest, 0) + 1
    return {digest for digest, n in counts.items() if n >= 2}


def cleanup_old_archives(
    days: int | None = None, *, dry_run: bool = False
) -> tuple[int, list[tuple[str, str]]]:
    """掃描 DYNAMIC_CODE_DIR 找出 created_at 早於 N 天前的歸檔。

    Returns:
        (removed_count, candidates) — candidates 為 [(dir_name, created_at_iso), ...]。
        dry_run=True 時 removed_count 永遠是 0；False 時等於 len(candidates)。
    """
    if days is None:
        from config import settings

        days = int(settings.DYNAMIC_CODE_RETENTION_DAYS)
    if days < MIN_RETENTION_DAYS:
        raise ValueError(f"days must be at least {MIN_RETENTION_DAYS} (got {days})")

    if not DYNAMIC_CODE_DIR.exists():
        return 0, []

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    candidates: list[tuple[str, str]] = []
    removed = 0

    parsed: list[tuple[Path, dict, datetime]] = []
    for entry in DYNAMIC_CODE_DIR.iterdir():
        if not entry.is_dir():
            continue
        meta_path = entry / "meta.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            created_at = datetime.fromisoformat(meta["created_at"])
        except (ValueError, KeyError, json.JSONDecodeError):
            logger.warning("跳過無法解析的歸檔：%s", entry)
            continue
        parsed.append((entry, meta, created_at))

    protected = _reused_hashes([(entry, meta) for entry, meta, _ in parsed])

    for entry, meta, created_at in parsed:
        if created_at >= cutoff:
            continue
        if (
            protected
            and _code_hash(entry, meta) in protected
            and meta.get("status", "completed") == "completed"
        ):
            continue

        candidates.append((entry.name, created_at.isoformat()))
        if not dry_run:
            shutil.rmtree(entry)
            removed += 1
            logger.info("已刪除過期歸檔：%s (created_at=%s)", entry.name, created_at.isoformat())

    return removed, candidates


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="清理 dynamic_code 歸檔目錄")
    parser.add_argument(
        "--days", type=int, default=None, help="保留天數（預設取 DYNAMIC_CODE_RETENTION_DAYS，180）"
    )
    parser.add_argument("--dry-run", action="store_true", help="只列出將刪除的目錄")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if not DYNAMIC_CODE_DIR.exists():
        print(f"DYNAMIC_CODE_DIR 不存在：{DYNAMIC_CODE_DIR}")
        sys.exit(0)

    removed, candidates = cleanup_old_archives(days=args.days, dry_run=args.dry_run)
    effective_days = args.days
    if effective_days is None:
        from config import settings

        effective_days = int(settings.DYNAMIC_CODE_RETENTION_DAYS)
    cutoff = datetime.now(timezone.utc) - timedelta(days=effective_days)

    if args.dry_run:
        print(f"[dry-run] 將刪除 {len(candidates)} 個目錄（cutoff = {cutoff.isoformat()}）：")
        for name, ts in candidates:
            print(f"  {name}  (created_at={ts})")
    else:
        print(f"已刪除 {removed} 個過期歸檔（保留 {effective_days} 天內；被重複執行的程式碼不刪）")

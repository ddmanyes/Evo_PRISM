"""
清理過期的工具呼叫紀錄（tool_call_log）。

預設只預覽，不刪除；加 --apply 才真的刪。刪除不可逆，因此：
    - 預設保存 TOOL_CALL_LOG_RETENTION_DAYS 天（預設 180，約半年）
    - 拒絕小於 7 天的保存期限（避免設定錯誤把近期紀錄全清掉）
    - 只動 tool_call_log；analysis_history 與其他表一律不碰

執行：
    python scheduler/cleanup_tool_call_log.py                # 預覽
    python scheduler/cleanup_tool_call_log.py --days 180     # 以 180 天預覽
    python scheduler/cleanup_tool_call_log.py --apply        # 實際刪除
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

logger = logging.getLogger(__name__)

MIN_RETENTION_DAYS = 7


def default_days() -> int:
    from config import settings

    return int(settings.TOOL_CALL_LOG_RETENTION_DAYS)


def cleanup(*, days: int | None = None, apply: bool = False, store=None) -> dict:
    days = default_days() if days is None else int(days)
    if days < MIN_RETENTION_DAYS:
        raise ValueError(f"days must be at least {MIN_RETENTION_DAYS} (got {days})")
    if store is None:
        from store.factory import get_store

        store = get_store()
    expired = store.count_tool_calls_before(days)
    deleted = store.delete_tool_calls_before(days) if apply and expired else 0
    result = {
        "cutoff_days": days,
        "would_delete": expired,
        "deleted": deleted,
        "applied": bool(apply),
    }
    logger.info("tool_call_log cleanup: %s", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--days", type=int, default=None, help="保存天數（預設取設定值）")
    parser.add_argument("--apply", action="store_true", help="實際刪除；未指定時只預覽")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(cleanup(days=args.days, apply=args.apply), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

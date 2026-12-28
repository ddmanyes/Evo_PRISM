"""Migration v31: content log of tool calls (who called what, with which arguments).

Admin-readable only. Arguments and result previews are redacted and size-capped
before they are stored (see analysis/redaction.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).parent.parent))
from config.settings import DUCKDB_PATH  # noqa: E402


def migrate(db_path: Path = DUCKDB_PATH) -> None:
    with duckdb.connect(str(db_path)) as con:
        try:
            con.execute("LOAD vss")
            con.execute("SET hnsw_enable_experimental_persistence = true")
        except Exception as exc:
            print(f"WARNING: VSS load failed ({exc}) — CHECKPOINT may fail")

        con.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL,
                description VARCHAR NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS tool_call_log (
                call_id              VARCHAR PRIMARY KEY,
                occurred_at          TIMESTAMP NOT NULL DEFAULT now(),
                user_id              VARCHAR NOT NULL,
                role                 VARCHAR NOT NULL,
                tool_name            VARCHAR NOT NULL,
                channel              VARCHAR NOT NULL,
                arguments            VARCHAR,
                arguments_truncated  BOOLEAN NOT NULL DEFAULT FALSE,
                result_preview       VARCHAR,
                result_chars         INTEGER,
                outcome              VARCHAR NOT NULL,
                duration_ms          INTEGER
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_call_user_time "
            "ON tool_call_log(user_id, occurred_at)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_call_tool_time "
            "ON tool_call_log(tool_name, occurred_at)"
        )

        exists = con.execute(
            "SELECT 1 FROM schema_migrations WHERE version = 31"
        ).fetchone()
        if not exists:
            con.execute(
                """
                INSERT INTO schema_migrations(version, applied_at, description)
                VALUES (31, now(), 'Tool call content log')
                """
            )
        con.execute("CHECKPOINT")


if __name__ == "__main__":
    migrate()
    print("Migration v31 (tool_call_log) — OK")

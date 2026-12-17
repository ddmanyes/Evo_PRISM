"""v32: add host sandbox resource class. Run with API/workers stopped after backup."""
from pathlib import Path
import sys
import duckdb
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import DUCKDB_PATH

DDL = "CREATE TABLE analysis_jobs_v32 (\n            job_id            VARCHAR PRIMARY KEY,\n            tool_name         VARCHAR NOT NULL,\n            arguments         JSON NOT NULL,\n            requested_by      VARCHAR NOT NULL,\n            resource_class    VARCHAR NOT NULL CHECK (resource_class IN ('cpu', 'gpu', 'sandbox')),\n            priority          INTEGER NOT NULL DEFAULT 0,\n            status            VARCHAR NOT NULL DEFAULT 'queued'\n                              CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'canceled')),\n            created_at        TIMESTAMP NOT NULL DEFAULT now(),\n            started_at        TIMESTAMP,\n            completed_at      TIMESTAMP,\n            lease_owner       VARCHAR,\n            lease_expires_at  TIMESTAMP,\n            heartbeat_at      TIMESTAMP,\n            retry_count       INTEGER NOT NULL DEFAULT 0,\n            max_retries       INTEGER NOT NULL DEFAULT 1,\n            cancel_requested  BOOLEAN NOT NULL DEFAULT FALSE,\n            result             JSON,\n            error              VARCHAR\n        )"

def migrate(db_path: Path = DUCKDB_PATH):
    with duckdb.connect(str(db_path)) as con:
        try:
            con.execute("LOAD vss")
            con.execute("SET hnsw_enable_experimental_persistence = true")
        except Exception as exc:
            print(f"WARNING: VSS load failed ({exc}) — CHECKPOINT may fail")
        con.execute("BEGIN TRANSACTION")
        try:
            if con.execute("SELECT 1 FROM schema_migrations WHERE version=32").fetchone():
                con.execute("COMMIT")
                return
            con.execute(DDL)
            con.execute("INSERT INTO analysis_jobs_v32 SELECT * FROM analysis_jobs")
            con.execute("DROP TABLE analysis_jobs")
            con.execute("ALTER TABLE analysis_jobs_v32 RENAME TO analysis_jobs")
            con.execute("CREATE INDEX idx_analysis_jobs_claim ON analysis_jobs(resource_class, status, priority, created_at)")
            con.execute("CREATE INDEX idx_analysis_jobs_owner ON analysis_jobs(requested_by, created_at)")
            con.execute("INSERT INTO schema_migrations VALUES (32, now(), 'Host sandbox job queue')")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise

if __name__ == "__main__":
    migrate()

"""Queue contract on isolated databases. PG requires a disposable local cluster."""

from datetime import datetime, timezone
from pathlib import Path
import os
import re
import uuid

import pytest

from store.duckdb_store import DuckDBStore
from store.postgres_store import PostgresStore


@pytest.fixture(params=["duckdb", "postgres"])
def queue_store(request, tmp_path, monkeypatch):
    pg = request.param == "postgres"
    repo = Path(__file__).resolve().parents[1]
    if pg:
        port = os.environ.get("EP_SYNTHETIC_PG_PORT")
        if not port:
            pytest.skip("set EP_SYNTHETIC_PG_PORT for an isolated PostgreSQL instance")
        schema = "queue_test_" + uuid.uuid4().hex
        dsn = f"host=127.0.0.1 port={int(port)} dbname=ep_queue_synthetic user=postgres connect_timeout=3"
        store = PostgresStore(dsn + f" options='-c search_path={schema}'")
        with store.write_conn() as conn:
            conn.execute(f"CREATE SCHEMA {schema}")
        source = repo / "scripts/pg_schema.sql"
    else:
        monkeypatch.setenv("DUCKDB_APP_LOCK_PATH", str(tmp_path / "queue.lock"))
        store = DuckDBStore(str(tmp_path / "queue.duckdb"))
        source = repo / "scripts/00_init_db.py"
    ddl = re.search(
        r"CREATE TABLE IF NOT EXISTS analysis_jobs \(.*?\n\s*\)",
        source.read_text(),
        re.S,
    )
    with store.write_conn() as conn:
        conn.execute(ddl.group())
    yield store


def job(store, *, retries=1, claim=True):
    jid = uuid.uuid4().hex
    store.enqueue_job(
        job_id=jid,
        tool_name="synthetic",
        arguments_json="{}",
        requested_by="tester",
        resource_class="cpu",
        priority=0,
        max_retries=retries,
        created_at=datetime.now(timezone.utc),
    )
    if claim:
        assert store.claim_next_job("w1", "cpu", 60)["job_id"] == jid
    return jid


def expire(store, jid):
    with store.write_conn() as conn:
        conn.execute(
            "UPDATE analysis_jobs SET lease_expires_at=now()-INTERVAL '1 second' WHERE job_id=?",
            [jid],
        )


def finish(store, jid, owner="w1", status="succeeded"):
    return store.finish_job(
        jid,
        owner,
        status=status,
        result_json='{"test":1}' if status == "succeeded" else None,
        error="synthetic failure" if status == "failed" else None,
    )


@pytest.mark.parametrize("retries", [0, 2])
def test_cancel_then_worker_offline(queue_store, retries):
    store = queue_store
    jid = job(store, retries=retries)
    assert store.request_cancel_job(jid, "tester") == "cancel_requested"
    expire(store, jid)
    assert store.claim_next_job("w2", "cpu", 60) is None
    row = store.get_job(jid)
    assert row["status"] == "canceled" and row["completed_at"] is not None
    assert all(
        row[k] is None for k in ("result", "error", "lease_owner", "lease_expires_at")
    )
    assert store.count_pending_jobs("tester") == 0


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_cancel_committed_before_finish(queue_store, status):
    store = queue_store
    jid = job(store)
    assert store.request_cancel_job(jid, "tester") == "cancel_requested"
    assert not store.heartbeat_job(jid, "w1", 60)
    assert finish(store, jid, status=status)
    row = store.get_job(jid)
    assert (row["status"], row["result"], row["error"]) == ("canceled", None, None)


def test_live_finish_then_cancel(queue_store):
    store = queue_store
    jid = job(store)
    assert store.heartbeat_job(jid, "w1", 60)
    assert finish(store, jid)
    assert store.request_cancel_job(jid, "tester") is None
    assert store.get_job(jid)["result"] == {"test": 1}


def test_expiry_and_reassignment(queue_store):
    store = queue_store
    jid = job(store)
    expire(store, jid)
    assert not store.heartbeat_job(jid, "w1", 60)
    assert not finish(store, jid)
    assert store.claim_next_job("w2", "cpu", 60)["retry_count"] == 1
    assert not finish(store, jid)
    assert store.heartbeat_job(jid, "w2", 60)
    assert finish(store, jid, "w2")


def test_expired_exhausted_and_queued_cancel(queue_store):
    store = queue_store
    jid = job(store, retries=0)
    expire(store, jid)
    assert store.claim_next_job("w2", "cpu", 60) is None
    assert store.get_job(jid)["status"] == "failed"
    jid = job(store, claim=False)
    assert store.request_cancel_job(jid, "tester") == "canceled"
    assert store.claim_next_job("w2", "cpu", 60) is None


def test_simultaneous_cancel_and_finish(queue_store):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store = queue_store
    jid = job(store)
    barrier = Barrier(2, timeout=5)

    def cancel():
        barrier.wait()
        return store.request_cancel_job(jid, "tester")

    def complete():
        barrier.wait()
        return finish(store, jid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancellation = pool.submit(cancel)
        completion = pool.submit(complete)
        assert completion.result(timeout=10)
        accepted = cancellation.result(timeout=10)
    row = store.get_job(jid)
    if accepted == "cancel_requested":
        assert (row["status"], row["cancel_requested"], row["result"]) == (
            "canceled",
            True,
            None,
        )
    else:
        assert accepted is None
        assert (row["status"], row["cancel_requested"], row["result"]) == (
            "succeeded",
            False,
            {"test": 1},
        )


def test_worker_stops_awaiting_dispatch_after_lease_loss(queue_store, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from analysis.job_queue import AnalysisJobQueue
    from worker.analysis_worker import AnalysisWorker, TOOL_CATALOG

    store = queue_store
    jid = job(store, claim=False)
    monkeypatch.setitem(
        TOOL_CATALOG, "synthetic", SimpleNamespace(queueable=True, dangerous=False)
    )
    stopped = []

    async def dispatch(name, arguments, actor):
        expire(store, jid)
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    worker = AnalysisWorker(
        AnalysisJobQueue(store), worker_id="w1", lease_seconds=1, dispatcher=dispatch
    )
    assert asyncio.run(asyncio.wait_for(worker.run_once(), timeout=5))
    assert stopped == [True]
    assert store.get_job(jid)["result"] is None
    assert store.claim_next_job("w2", "cpu", 60)["retry_count"] == 1

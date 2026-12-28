"""Lease-based worker for durable analysis jobs."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from analysis.job_queue import AnalysisJobQueue, LeaseLostError
from config import settings
from server.identity import Identity, Role
from server.tool_catalog import TOOL_CATALOG

logger = logging.getLogger(__name__)

Dispatcher = Callable[[str, dict, Identity], Awaitable[Any]]


async def _default_dispatcher(tool_name: str, arguments: dict, actor: Identity) -> Any:
    from server.bio_memory_server import dispatch_queued_tool

    return await dispatch_queued_tool(tool_name, arguments, actor)


class AnalysisWorker:
    def __init__(
        self,
        queue: AnalysisJobQueue,
        *,
        worker_id: str,
        resource_class: str = "cpu",
        lease_seconds: int = 300,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        if resource_class not in {"cpu", "gpu", "sandbox"}:
            raise ValueError("resource_class must be cpu, gpu or sandbox")
        self.queue = queue
        self.worker_id = worker_id
        self.resource_class = resource_class
        self.lease_seconds = max(1, int(lease_seconds))
        self.dispatcher = dispatcher or _default_dispatcher

    async def _heartbeat(self, job_id: str, stopped: asyncio.Event) -> None:
        interval = max(0.25, min(self.lease_seconds / 3, 30.0))
        while not stopped.is_set():
            try:
                await asyncio.wait_for(stopped.wait(), timeout=interval)
            except TimeoutError:
                if not self.queue.heartbeat(
                    job_id,
                    worker_id=self.worker_id,
                    lease_seconds=self.lease_seconds,
                ):
                    logger.error("Lost lease while heartbeating job %s", job_id)
                    return

    async def run_once(self) -> bool:
        job = self.queue.claim(
            self.worker_id,
            resource_class=self.resource_class,
            lease_seconds=self.lease_seconds,
        )
        if job is None:
            return False

        job_id = job["job_id"]
        actor = Identity(job["requested_by"], Role.ANALYST)
        stopped = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(job_id, stopped))
        dispatch = None
        try:
            spec = TOOL_CATALOG.get(job["tool_name"])
            if spec is None or not spec.queueable or spec.dangerous:
                raise ValueError(f"target tool {job['tool_name']!r} is not queueable")

            raw_arguments = job["arguments"]
            arguments = (
                json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
            )
            if not isinstance(arguments, dict):
                raise ValueError("stored job arguments must be an object")

            arguments["_job_id"] = job_id
            arguments["_lease_owner"] = self.worker_id
            current = self.queue.store.get_job(job_id)
            if current and current.get("cancel_requested"):
                self.queue.finish(job_id, worker_id=self.worker_id, canceled=True)
                return True

            dispatch = asyncio.ensure_future(self.dispatcher(job["tool_name"], arguments, actor))
            done, _ = await asyncio.wait({dispatch, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                # A rejected renewal can mean cancellation or a lost lease.
                # Only a still-owned, canceled job is eligible to finish here.
                await heartbeat
                current = self.queue.store.get_job(job_id)
                if current and current.get("cancel_requested"):
                    self.queue.finish(job_id, worker_id=self.worker_id, canceled=True)
                return True
            try:
                result = dispatch.result()
            except Exception as exc:
                self.queue.finish(job_id, worker_id=self.worker_id,
                                  error=f"{exc.__class__.__name__}: {exc}")
                logger.exception("Analysis job %s failed", job_id)
            else:
                self.queue.finish(job_id, worker_id=self.worker_id, result=result)
        except LeaseLostError:
            logger.info("Discarding terminal update after loss of lease for %s", job_id)
        except (ValueError, KeyError, TypeError) as exc:
            # Invalid persisted input can fail before dispatch starts.
            if dispatch is not None:
                raise
            try:
                self.queue.finish(job_id, worker_id=self.worker_id,
                                  error=f"{exc.__class__.__name__}: {exc}")
            except LeaseLostError:
                logger.info("Lease lost while rejecting invalid job %s", job_id)
        finally:
            stopped.set()
            if dispatch is not None:
                dispatch.cancel()
                await asyncio.gather(dispatch, return_exceptions=True)
            await heartbeat
        return True

    async def run_forever(self, *, poll_seconds: float = 2.0) -> None:
        delay = max(0.1, float(poll_seconds))
        failures = 0
        while True:
            try:
                handled = await self.run_once()
            except Exception as exc:
                # A transient store error (e.g. DuckDB "Could not set lock" while another
                # process holds the file) used to kill the worker and rely on the container
                # restart policy. Back off and keep polling instead; cancellation and
                # interpreter exit are BaseException and still pass through.
                failures += 1
                wait = min(_MAX_BACKOFF_SECONDS, delay * (2 ** (failures - 1)))
                logger.warning(
                    "worker poll failed (%d in a row): %s; retrying in %.1fs",
                    failures, exc, wait,
                )
                await asyncio.sleep(wait)
                continue
            failures = 0
            if not handled:
                await asyncio.sleep(delay)


_MAX_BACKOFF_SECONDS = 30.0

def _worker_id(resource_class: str) -> str:
    configured = os.getenv("ANALYSIS_WORKER_ID", "").strip()
    return configured or f"{socket.gethostname()}-{resource_class}-{uuid.uuid4().hex[:8]}"


async def _main_async(resource_class: str) -> None:
    from store.factory import get_store

    queue = AnalysisJobQueue(
        get_store(), max_pending_per_user=settings.ANALYSIS_JOB_MAX_PENDING
    )
    worker = AnalysisWorker(
        queue,
        worker_id=_worker_id(resource_class),
        resource_class=resource_class,
        lease_seconds=settings.ANALYSIS_JOB_LEASE_SECONDS,
    )
    await worker.run_forever(poll_seconds=settings.ANALYSIS_JOB_POLL_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resource-class", choices=("cpu", "gpu", "sandbox"), default="cpu")
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(_main_async(args.resource_class))


if __name__ == "__main__":
    main()

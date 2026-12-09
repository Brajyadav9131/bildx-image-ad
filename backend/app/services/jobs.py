"""Job admission, idempotency and the worker pool.

Request path (fast, never waits for generation):
    POST -> admission lock -> idempotency lookup -> capacity check -> INSERT -> enqueue -> 202

Worker path:
    WORKER_CONCURRENCY asyncio tasks pull job IDs from an in-memory queue and run
    the pipeline. SQLite is the source of truth; the queue only holds IDs, so on
    restart every non-terminal job is re-queued from the database.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets

from app.config import Settings
from app.core.errors import CapacityExceededError, IdempotencyConflictError, InvalidStateError
from app.core.models import Generation, GenerationStatus, ProductContext, Stage
from app.services.pipeline import GenerationPipeline
from app.storage.repository import GenerationRepository, utcnow

log = logging.getLogger(__name__)

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_\-:.]{8,128}$")


def new_generation_id() -> str:
    return "gen_" + secrets.token_hex(10)


class JobService:
    def __init__(self, *, settings: Settings, repo: GenerationRepository, pipeline: GenerationPipeline):
        self.s = settings
        self.repo = repo
        self.pipeline = pipeline
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        # Serialises "check idempotency + check capacity + insert" so two concurrent
        # requests can neither both pass the capacity check nor both create a job
        # for the same key. Held only for a couple of fast SQLite operations.
        self._admission = asyncio.Lock()
        self._workers: list[asyncio.Task] = []
        self._busy = 0
        self._avg_job_s = 20.0  # EWMA of job duration, used for Retry-After hints

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        recovered = await self.repo.list_active()
        for gen in recovered:
            # Jobs interrupted mid-flight restart from the beginning (all stages are idempotent).
            await self.repo.update(gen.id, status=GenerationStatus.pending, stage=Stage.queued, next_retry_at=None)
            self._queue.put_nowait(gen.id)
        if recovered:
            log.info("re-queued %d interrupted generation(s)", len(recovered))
        self._workers = [
            asyncio.create_task(self._worker(i), name=f"generation-worker-{i}") for i in range(self.s.worker_concurrency)
        ]

    async def stop(self) -> None:
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

    # ------------------------------------------------------------- admission
    def _retry_after(self, active: int) -> int:
        waves = math.ceil(max(1, active - self.s.worker_concurrency + 1) / self.s.worker_concurrency)
        return int(min(120, max(5, waves * self._avg_job_s)))

    async def submit(self, ctx: ProductContext, idempotency_key: str | None) -> tuple[Generation, bool]:
        """Returns (generation, created). created=False means an idempotent replay."""
        fingerprint = ctx.fingerprint()
        async with self._admission:
            if idempotency_key:
                existing = await self.repo.get_by_idempotency_key(idempotency_key)
                if existing is not None:
                    if existing.request_fingerprint != fingerprint:
                        raise IdempotencyConflictError()
                    return existing, False

            active = await self.repo.count_active()
            if active >= self.s.max_active_jobs:
                raise CapacityExceededError(self._retry_after(active))

            now = utcnow()
            gen = Generation(
                id=new_generation_id(),
                idempotency_key=idempotency_key,
                request_fingerprint=fingerprint,
                status=GenerationStatus.pending,
                stage=Stage.queued,
                input=ctx,
                metadata={**self.pipeline.base_metadata(ctx), "created_at": now.isoformat()},
                created_at=now,
                updated_at=now,
            )
            await self.repo.insert(gen)
        self._queue.put_nowait(gen.id)
        return gen, True

    async def retry(self, generation_id: str) -> Generation:
        async with self._admission:
            gen = await self.repo.get(generation_id)
            if gen is None:
                raise KeyError(generation_id)
            if gen.status != GenerationStatus.failed:
                raise InvalidStateError("Only failed generations can be retried.")
            active = await self.repo.count_active()
            if active >= self.s.max_active_jobs:
                raise CapacityExceededError(self._retry_after(active))
            await self.repo.update(
                generation_id,
                status=GenerationStatus.pending,
                stage=Stage.queued,
                error=None,
                copy=None,
                output_path=None,
                attempts=0,
                manual_retries=gen.manual_retries + 1,
                # Fresh metadata so results from the failed run can't be mistaken for this one.
                metadata={
                    **self.pipeline.base_metadata(gen.input),
                    "created_at": gen.created_at.isoformat(),
                    "retried_at": utcnow().isoformat(),
                    "previous_error": gen.error.model_dump() if gen.error else None,
                },
                started_at=None,
                completed_at=None,
                next_retry_at=None,
            )
        self._queue.put_nowait(generation_id)
        updated = await self.repo.get(generation_id)
        assert updated is not None
        return updated

    # --------------------------------------------------------------- workers
    async def _worker(self, index: int) -> None:
        while True:
            gen_id = await self._queue.get()
            self._busy += 1
            started = asyncio.get_running_loop().time()
            try:
                await self.pipeline.run(gen_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - pipeline already isolates errors; never let a worker die
                log.exception("worker %d: unexpected error for %s", index, gen_id)
            finally:
                self._busy -= 1
                elapsed = asyncio.get_running_loop().time() - started
                self._avg_job_s = 0.8 * self._avg_job_s + 0.2 * elapsed
                self._queue.task_done()

    @property
    def busy_workers(self) -> int:
        return self._busy

    @property
    def queued(self) -> int:
        return self._queue.qsize()

    async def wait_idle(self) -> None:
        """Test/demo helper: wait until every queued job has been processed."""
        await self._queue.join()

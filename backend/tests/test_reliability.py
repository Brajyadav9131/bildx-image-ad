"""Provider failures, timeouts, retries, concurrency, capacity and isolation."""

from __future__ import annotations

import asyncio
import time

from app.providers.fake import FakeProvider
from tests.conftest import payload, running_app, wait_terminal


async def test_provider_timeout_is_retried_then_succeeds(tmp_path):
    async with running_app(tmp_path, image_call_timeout_s=0.3) as client:
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:timeout-once"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "completed"
        assert "retrying" in gen["_seen_statuses"]
        assert client.app.state.container.gate.timeouts == 1


async def test_provider_timeout_exhausts_bounded_attempts_and_fails(tmp_path):
    async with running_app(tmp_path, image_call_timeout_s=0.2, provider_max_attempts=3) as client:
        t0 = time.perf_counter()
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:timeout-always"))
        gen = await wait_terminal(client, r.json()["id"])
        elapsed = time.perf_counter() - t0
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "provider_timeout"
        assert client.provider.calls["image"] == 3  # exactly PROVIDER_MAX_ATTEMPTS
        assert elapsed < 5  # the hung provider never blocks the job indefinitely


async def test_temporary_provider_error_is_retried(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:fail-transient-once"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "completed"
        assert "retrying" in gen["_seen_statuses"]
        assert client.provider.calls["text"] == 2  # failed once, succeeded once
        assert gen["attempts"] >= 3  # copy x2 + scene (+qa)


async def test_temporary_error_that_persists_fails_after_max_attempts(tmp_path):
    async with running_app(tmp_path, provider_max_attempts=3) as client:
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:fail-transient-always"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "provider_unavailable"
        assert gen["error"]["retryable"] is True
        assert client.provider.calls["text"] == 3


async def test_permanent_provider_error_is_not_retried(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:fail-permanent"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "provider_rejected"
        assert gen["error"]["retryable"] is False
        assert "retrying" not in gen["_seen_statuses"]
        assert client.provider.calls["text"] == 1


async def test_concurrent_requests_complete_with_bounded_provider_concurrency(tmp_path):
    provider = FakeProvider(text_latency_s=0.05, image_latency_s=0.15)
    async with running_app(tmp_path, provider=provider, worker_concurrency=6, max_concurrent_provider_calls=3) as client:
        bodies = [payload(product_name=f"ROAM Lock 750 #{i}") for i in range(12)]
        responses = await asyncio.gather(*(client.post("/api/generations", json=b) for b in bodies))
        assert all(r.status_code == 202 for r in responses)
        ids = [r.json()["id"] for r in responses]
        assert len(set(ids)) == 12  # independent, unique IDs

        results = await asyncio.gather(*(wait_terminal(client, i) for i in ids))
        assert all(g["status"] == "completed" for g in results)
        # Measured inside the provider itself: never above the limit, and actually parallel.
        assert provider.peak_in_flight == 3
        assert client.app.state.container.gate.peak_in_flight == 3


async def test_api_stays_responsive_while_generations_run(tmp_path):
    provider = FakeProvider(text_latency_s=0.2, image_latency_s=0.5)
    async with running_app(tmp_path, provider=provider) as client:
        await asyncio.gather(*(client.post("/api/generations", json=payload(product_name=f"P{i}")) for i in range(8)))
        latencies = []
        for _ in range(10):
            t0 = time.perf_counter()
            r = await client.get("/api/health")
            latencies.append(time.perf_counter() - t0)
            assert r.status_code == 200
            await asyncio.sleep(0.02)
        assert max(latencies) < 0.25
        stats = (await client.get("/api/stats")).json()
        assert stats["jobs"]["active"] > 0


async def test_failure_isolation(tmp_path):
    async with running_app(tmp_path) as client:
        names = ["ok A", "ROAM fake:fail-permanent", "ok B", "ROAM fake:fail-transient-always", "ok C"]
        rs = await asyncio.gather(*(client.post("/api/generations", json=payload(product_name=n)) for n in names))
        results = {n: await wait_terminal(client, r.json()["id"]) for n, r in zip(names, rs)}
        assert results["ok A"]["status"] == "completed"
        assert results["ok B"]["status"] == "completed"
        assert results["ok C"]["status"] == "completed"
        assert results["ROAM fake:fail-permanent"]["status"] == "failed"
        assert results["ROAM fake:fail-transient-always"]["status"] == "failed"


async def test_capacity_limit_rejects_predictably_with_retry_after(tmp_path):
    provider = FakeProvider(text_latency_s=0.3, image_latency_s=0.3)
    async with running_app(tmp_path, provider=provider, max_active_jobs=5, worker_concurrency=2) as client:
        rs = await asyncio.gather(
            *(client.post("/api/generations", json=payload(product_name=f"Cap {i}")) for i in range(9))
        )
        codes = sorted(r.status_code for r in rs)
        assert codes == [202] * 5 + [429] * 4  # exactly the capacity is admitted
        rejected = [r for r in rs if r.status_code == 429]
        for r in rejected:
            assert int(r.headers["Retry-After"]) >= 1
            assert r.json()["error"]["code"] == "capacity_exceeded"

        accepted = [r.json()["id"] for r in rs if r.status_code == 202]
        for gid in accepted:
            assert (await wait_terminal(client, gid))["status"] == "completed"
        # Capacity frees up once work drains.
        again = await client.post("/api/generations", json=payload(product_name="After drain"))
        assert again.status_code == 202


async def test_duplicate_keys_submitted_concurrently_create_one_job(tmp_path):
    async with running_app(tmp_path) as client:
        headers = {"Idempotency-Key": "concurrent-dup-0001"}
        rs = await asyncio.gather(*(client.post("/api/generations", json=payload(), headers=headers) for _ in range(6)))
        ids = {r.json()["id"] for r in rs}
        assert len(ids) == 1
        assert sorted(r.status_code for r in rs) == [200] * 5 + [202]
        await wait_terminal(client, ids.pop())
        assert client.provider.calls["image"] == 1


async def test_interrupted_jobs_are_recovered_on_restart(tmp_path):
    # First process: accept a job, then shut down before workers can finish it.
    slow = FakeProvider(text_latency_s=5, image_latency_s=5)
    async with running_app(tmp_path, provider=slow) as client:
        r = await client.post("/api/generations", json=payload())
        gen_id = r.json()["id"]
        await asyncio.sleep(0.1)
    # Second process on the same data dir: the job is re-queued and completes.
    async with running_app(tmp_path) as client:
        gen = await wait_terminal(client, gen_id)
        assert gen["status"] == "completed"


class RejectFirstReview(FakeProvider):
    """Vision QA says the product changed on the first look, passes on the second."""

    def __init__(self, reject_times: int = 1, **kw):
        super().__init__(**kw)
        self.reject_times = reject_times
        self.prompts: list[str] = []

    async def generate_image(self, *, prompt, reference, aspect_ratio):
        self.prompts.append(prompt)
        return await super().generate_image(prompt=prompt, reference=reference, aspect_ratio=aspect_ratio)

    async def review_images(self, *, system, images, schema):
        await super().review_images(system=system, images=images, schema=schema)
        if self.calls["review"] <= self.reject_times:
            return {"same_product": False, "unwanted_text": False, "copy_area_clear": True,
                    "issues": ["lid colour changed"]}
        return {"same_product": True, "unwanted_text": False, "copy_area_clear": True, "issues": []}


async def test_failed_product_fidelity_check_triggers_one_stricter_regeneration(tmp_path):
    provider = RejectFirstReview(text_latency_s=0.01, image_latency_s=0.01)
    async with running_app(tmp_path, provider=provider) as client:
        r = await client.post("/api/generations", json=payload())
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "completed"
        assert provider.calls["image"] == 2
        assert "previous attempt altered the product" in provider.prompts[1]
        qa = gen["metadata"]["qa"]
        assert [r["passed"] for r in qa["rounds"]] == [False, True]
        assert qa["passed"] is True and "warning" not in qa


async def test_persistent_fidelity_failure_completes_with_visible_warning(tmp_path):
    provider = RejectFirstReview(reject_times=99, text_latency_s=0.01, image_latency_s=0.01)
    async with running_app(tmp_path, provider=provider, image_qa_max_regenerations=1) as client:
        r = await client.post("/api/generations", json=payload())
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "completed"
        assert provider.calls["image"] == 2  # bounded: 1 + IMAGE_QA_MAX_REGENERATIONS
        assert gen["metadata"]["qa"]["passed"] is False
        assert "Review before use" in gen["metadata"]["qa"]["warning"]


async def test_job_deadline_bounds_total_generation_time(tmp_path):
    # The deadline must leave room for real composition (~1 s of CPU) on the follow-up job.
    slow = FakeProvider(text_latency_s=0.05, image_latency_s=30)
    async with running_app(tmp_path, provider=slow, job_timeout_s=3, image_call_timeout_s=60) as client:
        t0 = time.perf_counter()
        r = await client.post("/api/generations", json=payload())
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "job_timeout"
        assert time.perf_counter() - t0 < 6
        # The gate slot was released: a later job still runs.
        slow.image_latency_s = 0.05
        r2 = await client.post("/api/generations", json=payload(product_name="next"))
        assert (await wait_terminal(client, r2.json()["id"]))["status"] == "completed"
        assert client.app.state.container.gate.in_flight == 0


async def test_real_provider_is_never_built_in_tests():
    from app.config import Settings
    assert Settings(data_dir="/tmp/x").resolved_provider == "fake"

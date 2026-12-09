"""Concurrent load demonstration (fake provider - consumes no model credits).

    docker compose run --rm backend python -m scripts.load_demo

Starts the real FastAPI app under uvicorn on a local port, then talks to it over
real HTTP:

Phase 1 - burst of 14 simultaneous POSTs
    10 normal requests, 1 that hits a temporary provider error (retried),
    1 that hits a permanent provider error (fails alone), and 2 duplicates of
    request #1 sent with the same Idempotency-Key at the same moment.
Phase 2 - capacity
    30 simultaneous POSTs against a capacity of 20 active jobs.

Concurrency is *measured* two ways: by the provider gate (/api/stats, sampled
every 25 ms) and by the fake provider itself, which counts calls in flight.
The script exits non-zero if any expectation fails.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import socket
import statistics
import sys
import tempfile
import time
from pathlib import Path

import httpx
import uvicorn
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.providers.fake import FakeProvider
from app.services.image_fetch import FetchedImage

BASE = {
    "image_url": "https://bildx.ai/samples/assets/roam-front.webp",
    "product_name": "ROAM Lock 750",
    "product_description": "A 750 ml insulated steel tumbler with a locking sip lid.",
    "target_audience": "Commuters, gym users and day hikers",
    "key_benefits": ["Up to 12 hours cold", "Carry loop", "Locking lid"],
    "tone": "Adventurous and practical",
}


class OfflineImageFetcher:
    """Serves a synthetic product photo so the demo needs no network access."""

    def __init__(self) -> None:
        img = Image.new("RGB", (600, 900), (214, 208, 200))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([180, 230, 420, 830], radius=30, fill=(84, 112, 80))
        d.rounded_rectangle([180, 110, 420, 240], radius=16, fill=(30, 30, 30))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        self.data = buf.getvalue()

    async def fetch(self, url: str) -> FetchedImage:
        await asyncio.sleep(0.05)
        return FetchedImage(self.data, "image/png", "PNG", 600, 900, hashlib.sha256(self.data).hexdigest(), url)

    async def aclose(self) -> None:
        return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Checks:
    def __init__(self) -> None:
        self.results: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str) -> None:
        self.results.append((name, ok, detail))

    @property
    def ok(self) -> bool:
        return all(ok for _, ok, _ in self.results)

    def print(self) -> None:
        print("\nRESULTS")
        for name, ok, detail in self.results:
            print(f"  {'PASS' if ok else 'FAIL'}  {name:<38} {detail}")


async def sample_stats(client: httpx.AsyncClient, stop: asyncio.Event, out: dict) -> None:
    out.setdefault("max_in_flight", 0)
    out.setdefault("health_ms", [])
    while not stop.is_set():
        t0 = time.perf_counter()
        health = await client.get("/api/health")
        out["health_ms"].append((time.perf_counter() - t0) * 1000)
        assert health.status_code == 200
        stats = (await client.get("/api/stats")).json()
        out["max_in_flight"] = max(out["max_in_flight"], stats["provider_calls"]["in_flight"])
        await asyncio.sleep(0.025)


async def wait_all(client: httpx.AsyncClient, ids: list[str], timeout: float = 120) -> dict[str, dict]:
    deadline = time.monotonic() + timeout
    done: dict[str, dict] = {}
    while len(done) < len(set(ids)) and time.monotonic() < deadline:
        for gid in set(ids) - set(done):
            body = (await client.get(f"/api/generations/{gid}")).json()
            if body["status"] in ("completed", "failed"):
                done[gid] = body
        await asyncio.sleep(0.1)
    return done


async def phase_burst(client: httpx.AsyncClient, provider: FakeProvider, settings: Settings, checks: Checks) -> None:
    print("\nPHASE 1 - 14 simultaneous requests "
          f"(workers={settings.worker_concurrency}, provider limit={settings.max_concurrent_provider_calls})")
    plan: list[tuple[str, dict, str]] = []
    for i in range(1, 11):
        plan.append((f"normal #{i}", {**BASE, "product_name": f"ROAM Lock 750 #{i}"}, f"demo-key-{i:04d}"))
    plan.append(("temporary error, retried", {**BASE, "product_name": "ROAM fake:fail-transient-once"}, "demo-key-0011"))
    plan.append(("permanent error", {**BASE, "product_name": "ROAM fake:fail-permanent"}, "demo-key-0012"))
    plan.append(("duplicate of #1", plan[0][1], plan[0][2]))
    plan.append(("duplicate of #1", plan[0][1], plan[0][2]))

    provider.reset_metrics()
    stop, sampled = asyncio.Event(), {}
    sampler = asyncio.create_task(sample_stats(client, stop, sampled))
    t0 = time.perf_counter()

    async def submit(body, key):
        t = time.perf_counter()
        r = await client.post("/api/generations", json=body, headers={"Idempotency-Key": key})
        return r, (time.perf_counter() - t) * 1000

    responses = await asyncio.gather(*(submit(body, key) for _, body, key in plan))
    accept_ms = [ms for _, ms in responses]
    ids = [r.json()["id"] for r, _ in responses]
    finished = await wait_all(client, ids)
    elapsed = time.perf_counter() - t0
    stop.set()
    await sampler
    stats = (await client.get("/api/stats")).json()

    print(f"\n  {'#':>2}  {'scenario':<26} {'HTTP':>4}  {'generation id':<24} {'final':<10} {'attempts':>8}")
    for n, ((label, _, _), (r, _)) in enumerate(zip(plan, responses), start=1):
        gid = r.json()["id"]
        final = finished.get(gid, {})
        print(f"  {n:>2}  {label:<26} {r.status_code:>4}  {gid:<24} {final.get('status', '?'):<10} "
              f"{final.get('attempts', '?'):>8}")

    unique_ids = set(ids)
    statuses = [finished[g]["status"] for g in unique_ids if g in finished]
    print(f"\n  wall time {elapsed:.2f}s | POST latency p50 {statistics.median(accept_ms):.0f} ms, "
          f"max {max(accept_ms):.0f} ms | /api/health p95 "
          f"{sorted(sampled['health_ms'])[int(len(sampled['health_ms']) * 0.95) - 1]:.0f} ms during load")
    print(f"  provider calls in flight: peak {provider.peak_in_flight} (measured by provider), "
          f"{stats['provider_calls']['peak_in_flight']} (measured by gate), limit {settings.max_concurrent_provider_calls}")

    limit = settings.max_concurrent_provider_calls
    checks.check("independent generation IDs", len(unique_ids) == 12,
                 f"{len(unique_ids)} unique IDs for 12 distinct requests")
    dup_ok = ids[12] == ids[0] == ids[13] and [responses[i][0].status_code for i in (12, 13)] == [200, 200]
    checks.check("duplicate protection (idempotency)", dup_ok,
                 "both duplicates returned the original ID with HTTP 200 (Idempotent-Replayed)")
    checks.check("no duplicated provider work", provider.calls["image"] == 11,
                 f"{provider.calls['image']} scene generations for 11 successful jobs")
    checks.check("bounded provider concurrency", provider.peak_in_flight <= limit
                 and stats["provider_calls"]["peak_in_flight"] <= limit and sampled["max_in_flight"] <= limit,
                 f"peak {provider.peak_in_flight} <= limit {limit}")
    checks.check("work actually ran in parallel", provider.peak_in_flight == limit,
                 f"peak reached the limit ({limit}) - requests did not run one at a time")
    checks.check("successful completion", statuses.count("completed") == 11,
                 f"{statuses.count('completed')}/11 expected completions (incl. the retried one)")
    transient_id = ids[10]
    retried = finished[transient_id]
    checks.check("temporary failure retried", retried["status"] == "completed"
                 and any(e["status"] == "retrying" for e in retried["events"]),
                 "status went processing -> retrying -> completed")
    perm = finished[ids[11]]
    checks.check("failure isolation", perm["status"] == "failed" and statuses.count("completed") == 11,
                 f"1 permanent failure ({perm['error']['code']}), all other jobs completed")
    checks.check("API responsive under load", max(accept_ms) < 1000 and max(sampled["health_ms"]) < 500,
                 f"max POST {max(accept_ms):.0f} ms, max health {max(sampled['health_ms']):.0f} ms")


async def phase_capacity(client: httpx.AsyncClient, settings: Settings, checks: Checks) -> None:
    cap = settings.max_active_jobs
    total = cap + 10
    print(f"\nPHASE 2 - {total} simultaneous requests against capacity {cap}")
    responses = await asyncio.gather(*(
        client.post("/api/generations", json={**BASE, "product_name": f"Capacity test {i}"},
                    headers={"Idempotency-Key": f"cap-key-{i:04d}"})
        for i in range(total)
    ))
    accepted = [r for r in responses if r.status_code == 202]
    rejected = [r for r in responses if r.status_code == 429]
    retry_after = sorted({r.headers.get("Retry-After") for r in rejected})
    print(f"  accepted {len(accepted)} (HTTP 202), rejected {len(rejected)} (HTTP 429, Retry-After={retry_after})")
    checks.check("capacity enforced exactly", len(accepted) == cap and len(rejected) == total - cap,
                 f"{len(accepted)} admitted, {len(rejected)} rejected")
    checks.check("rejections are explicit", all(
        r.json()["error"]["code"] == "capacity_exceeded" and r.headers.get("Retry-After") for r in rejected
    ), "429 + capacity_exceeded + Retry-After header")

    t0 = time.perf_counter()
    finished = await wait_all(client, [r.json()["id"] for r in accepted])
    completed = sum(1 for g in finished.values() if g["status"] == "completed")
    print(f"  admitted jobs drained in {time.perf_counter() - t0:.2f}s ({completed}/{len(accepted)} completed)")
    checks.check("admitted work completes", completed == len(accepted), f"{completed}/{len(accepted)} completed")
    after = await client.post("/api/generations", json={**BASE, "product_name": "After drain"})
    checks.check("capacity recovers after drain", after.status_code == 202, f"new request -> HTTP {after.status_code}")
    await wait_all(client, [after.json()["id"]])


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--provider-limit", type=int, default=3)
    parser.add_argument("--capacity", type=int, default=20)
    args = parser.parse_args()

    data_dir = Path(tempfile.mkdtemp(prefix="load-demo-"))
    settings = Settings(
        ai_provider="fake",
        data_dir=data_dir,
        worker_concurrency=args.workers,
        max_concurrent_provider_calls=args.provider_limit,
        max_active_jobs=args.capacity,
        retry_base_delay_s=0.2,
        retry_max_delay_s=1.0,
    )
    provider = FakeProvider(text_latency_s=0.3, image_latency_s=0.8)
    app = create_app(settings, provider=provider, fetcher=OfflineImageFetcher())
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    serve_task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    print(f"Load demo: real HTTP against http://127.0.0.1:{port} (fake provider, no paid calls)")

    checks = Checks()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            await phase_burst(client, provider, settings, checks)
            await phase_capacity(client, settings, checks)
    finally:
        server.should_exit = True
        await serve_task

    checks.print()
    print(f"\n{'ALL CHECKS PASSED' if checks.ok else 'SOME CHECKS FAILED'}")
    return 0 if checks.ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

# Architecture

## Overview

```
 Browser (React + TS)                  nginx (frontend container)           FastAPI (backend container)
 ───────────────────                   ──────────────────────────           ───────────────────────────
 Brief form ── POST /api/generations ──► /api/* proxy ──────────────────► routes.py (thin)
   Idempotency-Key: web-<random>                                             │
                                                                             ▼
 Per-ID polling ◄── GET /api/generations/{id} ◄──────────────────────── JobService.submit()
 (1 s, independent)                                                          │ admission lock:
                                                                             │  1. idempotency lookup
 Download ◄──────── GET …/{id}/image?download=1                              │  2. capacity check (429)
                                                                             │  3. INSERT (SQLite, WAL)
                                                                             │  4. enqueue ID → 202
                                                                             ▼
                                                     asyncio.Queue[job id] ── N worker tasks (WORKER_CONCURRENCY)
                                                                             │
                                                                             ▼
                                                     GenerationPipeline.run(id)   ← job deadline (JOB_TIMEOUT_S)
                                                       fetch image  → SafeImageFetcher (SSRF-safe, retried)
                                                       write copy   → ProviderGate ─┐
                                                       fact-check   → grounding.py  │ semaphore =
                                                       (repair ≤2)  → ProviderGate ─┤ MAX_CONCURRENT_PROVIDER_CALLS
                                                       scene        → ProviderGate ─┤ + per-call timeout
                                                       vision QA    → ProviderGate ─┘ + bounded retries
                                                       compose      → Pillow, in a worker thread
                                                       store PNG    → /data/outputs (Docker volume)
```

| Module | Responsibility |
|---|---|
| `app/api/routes.py` | HTTP only: validation through Pydantic, error mapping, no business logic |
| `app/services/jobs.py` | Admission (idempotency and capacity), queue, worker pool, crash recovery |
| `app/services/pipeline.py` | One generation end to end; turns every failure into a user-safe error |
| `app/services/provider_gate.py` | Global concurrency limit, per-attempt timeout, bounded retries with backoff |
| `app/services/image_fetch.py` | SSRF-hardened download with size, type and decode checks |
| `app/services/grounding.py` | Deterministic fact-checker for the copy |
| `app/services/composer.py` | Deterministic typography; measures contrast instead of guessing |
| `app/prompts/*` | Versioned prompts and JSON schemas (no prompts live in route handlers) |
| `app/providers/*` | `AIProvider` interface with Gemini, OpenAI, Cloudflare Workers AI and Fake implementations |
| `app/storage/*` | SQLite repository (jobs and event history), atomic file store |

## Request lifecycle

1. **Submit.** `POST /api/generations` with a JSON brief and an optional `Idempotency-Key` header. Pydantic validates lengths, list sizes and URL syntax (scheme, port, credentials, and literal private IPs or `localhost`). On error it returns `422` with field-level messages that never echo input values.
2. **Admit.** Inside a short `asyncio.Lock` section the server:
   - returns the existing job if the key was seen before (`200`, `Idempotent-Replayed: true`), or `409` if the key was reused with a different body;
   - rejects with `429 capacity_exceeded` plus `Retry-After` if `pending + processing + retrying ≥ MAX_ACTIVE_JOBS`;
   - otherwise inserts the job (`pending / queued`) and puts its ID on the queue.

   The response is `202` with `Location`. Measured POST latency under a 14-request burst is p50 13 ms and max 16 ms.
3. **Work.** A free worker picks up the ID and runs the pipeline stages. Every stage change is written to SQLite and appended to `generation_events`.
4. **Observe.** Clients poll `GET /api/generations/{id}`, which returns the status, current stage with a human label, copy, the error, `next_retry_at`, metadata and the full event timeline.
5. **Finish.** The job ends `completed` with a downloadable PNG, or `failed` with `{code, message, retryable}`. `POST /api/generations/{id}/retry` moves a failed job back to `pending` under the same ID. It is subject to the same capacity check, and `manual_retries` is incremented.

### Status model

| status | meaning | stages (`stage`) |
|---|---|---|
| `pending` | accepted, waiting for a worker | `queued` |
| `processing` | a stage is running | `fetching_image`, `writing_copy`, `checking_facts`, `generating_scene`, `reviewing_image`, `composing` |
| `retrying` | a transient failure will be retried at `next_retry_at` | (stage that failed) |
| `completed` | PNG ready to preview and download | `done` |
| `failed` | ended with a useful, safe error | (stage that failed) |

## Parallelism and concurrency control

There are two independent limits, because they protect different things:

| Setting | Default | Protects |
|---|---|---|
| `WORKER_CONCURRENCY` | 4 | Jobs in progress at once (memory, CPU for composition) |
| `MAX_CONCURRENT_PROVIDER_CALLS` | 2 | The model provider: rate limits and cost. Enforced by one `asyncio.Semaphore` that all text, image and QA calls go through |
| `MAX_ACTIVE_JOBS` | 20 | Admission: how much work the server accepts before saying "come back later" |

- **Nothing blocks the event loop.** Provider and image calls are async (`httpx`). Pillow work (decode, accent extraction, composition) runs in `asyncio.to_thread`. SQLite runs on aiosqlite's own thread, with an `asyncio.Lock` (`_write_lock`) serialising multi-statement write transactions (`SELECT -> UPDATE -> INSERT event -> commit`) across concurrent workers. Under load `/api/health` stays at single-digit milliseconds (the demo measures and asserts this).
- **Backoff never holds a slot.** The gate acquires the semaphore per attempt. Retry sleeps happen outside it, so a job waiting to retry does not starve the others.
- **Concurrency is measured, not claimed.** The gate tracks `in_flight` and `peak_in_flight` (exposed on `/api/stats`). The fake provider separately counts calls that are actually inside it. The load demo asserts that both peaks equal the limit: the work ran in parallel and never went over the limit.

## Idempotency

- The key is an `Idempotency-Key` header (8–128 characters from `[A-Za-z0-9_-:.]`), stored in a `UNIQUE` column next to a SHA-256 fingerprint of the canonical request body.
- Same key and same body returns the original job and does no new work, even when 6 identical requests arrive concurrently (tested). The admission lock serialises the check-then-insert, and the `UNIQUE` constraint is a second line of defence.
- Same key with a different body returns `409 idempotency_key_reused`, following Stripe's semantics, so a client bug can't silently return the wrong ad.
- The frontend derives one key per distinct brief. Double clicks and automatic network-error resubmits reuse it. "New variation" deliberately mints a new key.

## Timeouts and retries

| Layer | Timeout | Retries |
|---|---|---|
| Image download | connect 5 s, read 10 s, **total 20 s** (overall deadline even for slow streams) | 2 attempts, transient errors only (connect errors, timeouts, 5xx, 429) |
| Copy call | 45 s per attempt | up to 3 attempts |
| Scene call | 120 s per attempt | up to 3 attempts |
| QA call | 45 s per attempt | up to 3 attempts |
| Whole job | **600 s** (`JOB_TIMEOUT_S`) | n/a; fails as `job_timeout` (retryable by the user) |

- **Backoff:** `min(max_delay, base · 2^(attempt-1))` with 50–100 % jitter. A provider `Retry-After` header is honoured, capped.
- **Transient (retried):** timeouts, connection errors, HTTP 408/409/425/429/5xx, malformed model JSON, an image model that answered with text only, undecodable image bytes.
- **Permanent (never retried):** input validation (bad URL, not an image, too large, unsafe host), 400/401/403/404, content-policy blocks, exhausted quota (`insufficient_quota` arrives as a 429 but is not transient), and copy that still fails grounding after the repair rounds.
- **Copy repair is a separate loop.** When the fact-checker rejects the copy, the model gets the specific violations and is asked to fix them (`COPY_REPAIR_ATTEMPTS = 2`). This is not counted as a provider retry, because the provider did not fail.

## Failure handling and isolation

- Each job runs inside `try/except` in `pipeline.run`. `GenerationError`s map to their own code and message. Any other exception becomes `internal_error` with a generic message, and the traceback goes to the server log only. A last-resort guard in the worker loop means one job can never kill a worker.
- Provider error bodies, hostnames and stack traces never reach clients (tested). A global exception handler returns `{"error":{"code":"internal_error",…}}`.
- One job's failure has no shared state that could affect others. The semaphore is released in `finally`, and the job-deadline test asserts `in_flight == 0` afterwards. The load demo runs a permanent failure in the middle of a burst and checks that the other 11 complete.

## Capacity

- Admission control counts non-terminal jobs. Beyond `MAX_ACTIVE_JOBS` the API responds `429` with `Retry-After`. The Retry-After value is estimated from queue depth, worker count and an EWMA of job duration, clamped to 5–120 s.
- This is deliberate backpressure. Accepting unbounded work would grow latency without limit and leave users staring at spinners that never finish. An honest "busy, retry in 11 s" is better. The UI turns the 429 into a countdown on the Generate button.
- The demo fires 30 simultaneous requests at capacity 20. Exactly 20 are admitted and 10 rejected, and capacity frees up again once the queue drains.

## Persistence and recovery

- SQLite in WAL mode on a Docker volume holds jobs, metadata and the `generation_events` timeline. PNGs are written atomically (temp file, then `os.replace`) to `/data/outputs`.
- On startup, every non-terminal job is reset to `pending` and re-queued. All stages are idempotent re-runs, so a crash or deploy mid-generation does not lose work. This is tested by stopping the app mid-job and starting a new one on the same data directory.

## Security

| Risk | Mitigation |
|---|---|
| SSRF through the image URL | Scheme allow-list (http/https), ports 80/443 only, no credentials in URLs; **every resolved IP must be globally routable** (blocks loopback, RFC 1918, link-local and cloud metadata at 169.254.169.254, CGNAT, IPv6 ULA, IPv4-mapped IPv6); **DNS pinning**: the connection goes to the vetted IP while `Host` and TLS SNI keep the hostname, so certificates are still verified and DNS rebinding can't swap the target; redirects followed manually (max 3) and re-validated each hop; `trust_env=False` so no ambient proxy is used |
| Resource exhaustion | 10 MB cap (Content-Length pre-check and streaming cut-off), 40 MP pixel cap (decompression bombs), 20 s total deadline, capacity limit, 64 KB request bodies at nginx |
| Malicious content | Only JPEG, PNG and WebP that fully decode are accepted (SVG rejected); served images carry `nosniff` and `CSP: default-src 'none'; sandbox` |
| Prompt injection | Brief fields are JSON inside a `<product_context>` fence whose `<` and `>` are escaped, so user data can't close the fence (tested); the system prompt declares the block to be data; the deterministic fact-checker is the backstop |
| Secret leakage | Keys are read once in `providers/factory.py`, kept as `SecretStr`, and never logged or returned; `/api/health` exposes only mode and model names |

**Remaining risk.** The preview endpoint is an unauthenticated fetch-a-public-image proxy. It is rate-limited only by its timeouts and limits, so production would need auth and per-client rate limits. Images can be up to 10 MB, so a hostile public host can still make us download that much per request. `/api/stats` reveals queue sizes and would sit behind auth in production. There is no authentication at all (out of scope), so anyone who knows a generation ID can read that generation.

## Tradeoffs and how this would scale

| Choice | Why here | At larger scale |
|---|---|---|
| In-process asyncio workers | Zero extra infrastructure; provider-bound work is I/O, which asyncio handles well; one `docker compose up` | Move the queue to Redis Streams / SQS (or Postgres `SKIP LOCKED`) with separate worker deployments; the `JobService` interface stays the same |
| SQLite | Durable, transactional, zero-ops; WAL handles this read-heavy polling load | Postgres when there's more than one API process (SQLite has a single writer) |
| Process-local semaphore | Exact and simple for one process | A distributed limiter (Redis token bucket) shared by all workers |
| Polling (1 s) | Simple, cache-friendly, survives proxies and reconnects | SSE or WebSocket push from the event table |
| Admission lock | Makes check-then-insert atomic in one process | Database constraint plus a transactional counter |

Single-process is the main constraint. The design keeps the pieces separable: the queue holds only IDs and SQLite is the source of truth, so splitting API and workers later is a move, not a rewrite.

<div align="center">

![Bildx Ad Studio — Turn a product photo into a shippable ad](docs/images/hero-banner.png)

# Bildx Ad Studio

**Grounded AI copywriting · Reference-conditioned product scenes · Contrast-verified typography · Bounded async queue**

[![Backend Tests](https://img.shields.io/badge/pytest-113%20passed-3f6212?style=flat-square)](#commands)
[![Load Benchmark](https://img.shields.io/badge/load__demo-13%2F13%20passed-3f6212?style=flat-square)](#concurrent-load-benchmark)
[![Frontend Suite](https://img.shields.io/badge/vitest%20%2B%20tsc-8%2F8%20passed-3f6212?style=flat-square)](#commands)
[![Stack](https://img.shields.io/badge/stack-FastAPI%20%C2%B7%20React%2019%20%C2%B7%20Docker-1c1917?style=flat-square)](#project-layout)

[Live AI Output](#real-live-ai-output) · [Studio UI](#studio-experience) · [Architecture](#system-architecture--reliability) · [Quick Start](#quick-start) · [Commands & Tests](#commands) · [API Reference](#api)

</div>

---

Paste a public product-photo URL and a few factual bullets. **Bildx Ad Studio** fetches the image through an SSRF-hardened downloader, generates **strictly fact-checked ad copy** (headline ≤ 8 words, supporting text ≤ 20, CTA ≤ 4), re-stages **your exact product** in a fresh AI environment, runs multimodal vision QA for fidelity, and typesets crisp layout elements into a downloadable PNG (`4:5` feed, `1:1` square, or `9:16` story) with **measured WCAG ≥ 4.5:1 legibility**.

---

## Real Live AI Output

Generated end-to-end through the application's HTTP pipeline ([`tools/generate_sample.py`](tools/generate_sample.py)) using **Cloudflare Workers AI** (`@cf/meta/llama-4-scout-17b-16e-instruct` + `@cf/black-forest-labs/flux-2-dev`) on the assignment's `ROAM Lock 750` brief:

![Verified input brief to live AI advertisement pipeline](docs/images/live-before-after.png)

<details>
<summary><strong>Inspect raw output PNG & exact run telemetry</strong> (<code>sample-output.png</code> · <code>gen_5254be7e9232b0905d8d</code> · 39.47 s total)</summary>

<br>

<table>
  <tr>
    <td width="44%" align="center" valign="top">
      <a href="sample-output.png"><img src="sample-output.png" alt="Real live AI generated ROAM Lock 750 ad" width="380"></a>
      <br>
      <sub><code>1080 × 1350 PNG</code> · <code>1,877,432 bytes</code> · <a href="sample-output.png">View full PNG</a> · <a href="sample-output.json">Execution JSON</a></sub>
    </td>
    <td width="56%" valign="top">

| Metric | Measured Result |
|---|---|
| **Provider & Models** | Cloudflare (`llama-4-scout-17b-16e-instruct` + `flux-2-dev`) |
| **Prompt Versions** | `copy-v3` · `scene-v2` · `qa-v1` |
| **Generated Copy** | **Headline:** *"Lock it. Loop it. Go."* (5/8 words)<br>**Support:** *"Stay hydrated on-the-go"* (3/20 words)<br>**CTA:** *"Explore ROAM"* (2/4 words) |
| **Fact-Check Ledger** | **8 / 8 checks passed** · 0 repair rounds |
| **Vision Fidelity QA** | **Round-0 pass** (`same_product: true`, `unwanted_text: false`, `copy_area_clear: true`) |
| **Layout & Contrast** | `copy_column: 0.75` · `headline: 17.57:1` · `supporting: 17.11:1` · `cta: 5.71:1` · `chips: 7.21:1` |
| **Sampled Brand Accent** | `#546e3e` (extracted automatically from source bottle mid-tones) |
| **Stage Timings** | Fetch `0.91 s` · Copy `21.21 s` · Scene `16.95 s` · Compose `0.28 s` · **Total `39.47 s`** |

</td>
  </tr>
</table>

</details>

---

## Why This Output Holds Up

Image models still misspell small typography and alter product logos when asked to solve scene photography and ad layout at the same time. Bildx splits the job deliberately: **AI stages only the product scene**, while **deterministic Python code measures pixels, contrast, and placement**:

![Annotated anatomy of sample-output.png](docs/images/output-anatomy.png)

---

## Studio Experience

Non-technical marketers get verified source previews, one-click preset briefs (`Use example` and `Samples`), live stage progress per job, `Generated ad / Original product` comparison, grounding ledger verification, failure isolation with single-click retry, and responsive mobile support:

| Desktop Result & Grounding Audit | Independent Per-Job Progress |
|---|---|
| ![Finished ad in desktop studio](docs/screenshots/studio-result.png) | ![Live asynchronous pipeline progress](docs/screenshots/studio-progress.png) |

| Safe Failure & Single-ID Retry | Responsive Mobile Layout (390 px) |
|---|---|
| ![Permanent provider failure with safe message and retry](docs/screenshots/studio-failed.png) | ![Responsive mobile studio layout](docs/screenshots/studio-mobile.png) |

> *Note: UI screenshots above were captured in offline **demo mode** (clearly tagged `DEMO RENDER · NOT AI-GENERATED` on the canvas) so every interactive state can be inspected without consuming API quota; [Live AI Output](#real-live-ai-output) above shows the real Cloudflare Workers AI render.*

---

## System Architecture & Reliability

![System Architecture & Bounded Concurrency](docs/images/architecture-showcase.png)

```mermaid
flowchart LR
    UI["React 19 + TS Studio"] -->|POST + Idempotency-Key| API["FastAPI Routes"]
    API -->|Admission Lock + 429 Cap| DB[("SQLite WAL\nJobs & Events")]
    API --> Q["asyncio.Queue"]
    Q --> W["4 Async Workers"]
    W --> Fetch["SafeImageFetcher\nDNS Pin · Public IPs · 10MB/40MP"]
    W --> Gate["ProviderGate Semaphore\nMax In-Flight + Timeouts + Backoff"]
    Gate --> AI["AIProvider\nCloudflare · Gemini · OpenAI · Fake"]
    W --> Check["Deterministic Fact-Checker\ncopy-v3 + ≤2 Repair Rounds"]
    W --> Comp["Pillow WCAG Composer\nCalm Edge Scan + ≥4.5:1 Contrast"]
    Comp --> Out[("/data/outputs/*.png")]
```

<details>
<summary><strong>Reliability guarantees in brief</strong> (full design in <a href="ARCHITECTURE.md">ARCHITECTURE.md</a>)</summary>

- **Five-state observable lifecycle:** `pending` → `processing` → `retrying` → `completed` | `failed`, backed by a durable `generation_events` timeline table exposed on `GET /api/generations/{id}` and rendered in the UI.
- **Stripe-style idempotency:** `Idempotency-Key` + SHA-256 canonical body fingerprint returns `200` (`Idempotent-Replayed: true`) with zero duplicate work, or `409 idempotency_key_reused` if mismatched.
- **Admission backpressure (`429`):** Non-terminal jobs above `MAX_ACTIVE_JOBS` return HTTP `429 capacity_exceeded` with a dynamic `Retry-After` header estimated from queue depth and EWMA duration.
- **Bounded concurrency without starvation:** All text, scene, and QA calls pass through one `ProviderGate` semaphore (`MAX_CONCURRENT_PROVIDER_CALLS`). Retry backoff sleeps **outside** the semaphore slot.
- **Crash recovery:** On startup, non-terminal jobs reset to `pending` and resume cleanly from SQLite WAL.

</details>

---

## Quick Start

Prerequisite: Docker with Compose v2.24+.

```bash
cp .env.example .env        # Add CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN (free, no card), GEMINI_API_KEY, or OPENAI_API_KEY
docker compose up --build
```

- **Studio UI:** `http://localhost:8080` — click **Use example** (or pick a brand under **Samples**) and hit **Generate ad**.
- **OpenAPI Docs:** `http://localhost:8000/api/docs`
- **Custom host ports (if 8080/8000 are taken):** `FRONTEND_PORT=8081 BACKEND_PORT=8001 docker compose up --build`

> **Zero-key Demo Mode:** With no API key in `.env`, the stack still runs end-to-end using a deterministic fake provider (header displays `Demo mode`, PNGs carry `"DEMO RENDER · NOT AI-GENERATED"`). It never pretends to be AI output.

---

## Commands

| Task | Command | Notes |
|---|---|---|
| **Start full stack** | `docker compose up --build` | Boots healthy FastAPI backend + Vite/nginx frontend |
| **Backend tests (`113` tests)** | `docker compose run --rm --no-deps backend pytest -q` | Offline mocked/fake providers · 0 paid calls · 0 warnings |
| **Concurrent load demo (`13` checks)** | `docker compose run --rm --no-deps backend python -m scripts.load_demo` | Verifies ≥10 parallel requests, concurrency ceiling, idempotency & `429` capacity |
| **Frontend checks & build** | `cd frontend && npm ci && npm run typecheck && npm test && npm run build` | Strict TypeScript + `8` Vitest specs + production bundle |
| **Generate live `sample-output.png`** | `docker compose up -d --build && python3 tools/generate_sample.py` | Requires live provider key in `.env` |

### Concurrent Load Benchmark

`python -m scripts.load_demo` boots the real FastAPI + uvicorn server under `--workers 6 --provider-limit 3 --capacity 20` and fails non-zero if any assertion breaks:

```text
PHASE 1 - 14 simultaneous requests (workers=6, provider limit=3)
  1..10  normal #1..#10       202  completed (peak 3 concurrent inside provider)
     11  temporary error      202  completed (status: processing -> retrying -> completed)
     12  permanent error      202  failed    (provider_rejected; isolated from other 11)
  13..14 duplicates of #1     200  Idempotent-Replayed (11 scene generations total)

  max POST 18 ms | max /api/health 118 ms | provider peak 3 <= limit 3

PHASE 2 - 30 simultaneous requests against capacity 20
  accepted 20 (HTTP 202), rejected 10 (HTTP 429, capacity_exceeded + Retry-After)
  admitted jobs drained in 11.25s (20/20 completed) · post-drain request -> HTTP 202

RESULTS   13/13 checks — ALL CHECKS PASSED
```

---

## Model Configuration & Provider Interface

Every provider implements one small interface in [`backend/app/providers/base.py`](backend/app/providers/base.py) (`generate_json`, `generate_image`, `review_images`), with model names configured via `.env`:

| Provider | Copy & Vision QA Model | Reference Scene Model | Notes |
|---|---|---|---|
| **Cloudflare Workers AI** *(used for `sample-output.png`)* | `@cf/meta/llama-4-scout-17b-16e-instruct` | `@cf/black-forest-labs/flux-2-dev` (`input_image_0`) | Free daily 10,000-neuron tier (no card required); strong product geometry preservation |
| **Google Gemini** (`GEMINI_API_KEY`) | `gemini-3.5-flash` (`responseSchema`) | `gemini-3.1-flash-image` | Single key for all 3 roles; verified via mocked HTTP |
| **OpenAI** (`OPENAI_API_KEY`) | `gpt-4.1-mini` (`json_schema`) | `gpt-image-1` (`input_fidelity=high`) | High-fidelity reference edits; verified via mocked HTTP |
| **Fake** (no key) | Template copy | Procedural backdrop | Automated tests, load demo & offline studio preview |

**Cost & Guardrails:** Up to 3 base provider calls per ad (`copy`, `scene`, `qa`), capped at `COPY_REPAIR_ATTEMPTS=2` and `IMAGE_QA_MAX_REGENERATIONS=1`. Read more in [`PROMPT_NOTES.md`](PROMPT_NOTES.md).

---

## API

| Method & Path | Purpose |
|---|---|
| `POST /api/generations` | Submit a brief (`Idempotency-Key` recommended). Returns `202` queued, `200` replay (`Idempotent-Replayed`), `409` key conflict, `422` field validation, or `429` + `Retry-After` at capacity |
| `GET /api/generations/{id}` | Live status, stage label, validated copy, safe error, `next_retry_at`, full metadata, and event timeline |
| `GET /api/generations?limit=20` | Recent generations list |
| `POST /api/generations/{id}/retry` | Retry a failed generation under the same stable ID |
| `GET /api/generations/{id}/image[?download=1]` | Generated PNG (inline preview or download attachment) |
| `GET /api/source-image?url=…` | SSRF-validated preview returning verified dimensions, MIME type, and bytes |
| `GET /api/health`, `GET /api/stats` | Active mode/models and live queue/concurrency metrics |

```bash
curl -X POST http://localhost:8080/api/generations \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: roam-demo-0001' \
  -d @examples/roam.json
```

---

## Project Layout

```text
bildx-image-ad/
├── backend/
│   ├── app/api/            # Thin FastAPI routes, Pydantic schemas, leak-free error handlers
│   ├── app/services/       # jobs · pipeline · provider_gate · image_fetch (SSRF) · grounding · composer
│   ├── app/prompts/        # Versioned prompts & schemas (copy-v3, scene-v2, qa-v1)
│   ├── app/providers/      # base · cloudflare · gemini · openai · fake · factory
│   ├── app/storage/        # SQLite WAL repository (jobs + events) · atomic PNG file store
│   ├── app/assets/fonts/   # Inter, Inter Tight, Bricolage Grotesque, Instrument Serif (SIL OFL)
│   ├── scripts/load_demo.py
│   └── tests/              # 113 offline tests
├── frontend/               # React 19 + TypeScript + Vite; nginx serves SPA & proxies /api
├── docs/
│   ├── images/             # Showcase banners & output anatomy visuals
│   └── screenshots/        # Desktop & mobile UI captures
├── tools/generate_sample.py
├── examples/roam.json
├── sample-output.png & sample-output.json
├── ARCHITECTURE.md · PROMPT_NOTES.md · AI_USAGE.md
├── .env.example & docker-compose.yml
```

---

## Key Tradeoffs, Security & Limitations

- **Tradeoffs:** In-process `asyncio` workers + SQLite WAL keep deployment to one `docker compose up` while avoiding Celery/Redis overhead (scaling path to Redis Streams + Postgres is detailed in [`ARCHITECTURE.md`](ARCHITECTURE.md)). Deterministic Pillow composition trades an integrated look for 100% factual wording and measured WCAG contrast. Admission control returns explicit `429 Retry-After` instead of buffering unbounded latency.
- **Security:** `SafeImageFetcher` enforces `http/https` on ports `80/443`, resolves DNS and vets every IP as globally routable (blocking loopback, RFC 1918, link-local/cloud metadata, CGNAT, ULA, and IPv4-mapped IPv6), pins the socket connection to the vetted IP while preserving `Host`/TLS SNI, re-validates up to 3 redirects, and enforces 10 MB / 40 MP / JPEG-PNG-WebP decode limits. API errors never expose credentials or tracebacks. Briefs sit inside XML-escaped `<product_context>` tags treated strictly as untrusted data. Remaining production risks (no auth/per-user rate limiting on preview/stats endpoints) are documented in [`ARCHITECTURE.md#security`](ARCHITECTURE.md#security).
- **Limitations:** Live output (`sample-output.png`) was run on Cloudflare Workers AI (`flux-2-dev` + `llama-4-scout`), while Gemini (`gemini-3.5-flash` / `gemini-3.1-flash-image`) and OpenAI (`gpt-4.1-mini` / `gpt-image-1`) adapters were verified against mocked HTTP because the test Google Cloud project returned HTTP `403 provider_billing`. Lexical/unit-aware grounding cannot catch pure semantic paraphrases without an LLM-judge pass; bundled SIL OFL fonts cover Latin scripts.
- **Planned improvements:** (1) Pixel-exact foreground product segmentation + background compositing, (2) LLM-as-judge semantic grounding + 3 ranked copy variants, (3) Redis Streams + Postgres multi-worker scaling + auth/rate limiting, and (4) SSE push updates + custom brand kits.

# Bildx Ad Studio: AI image-ad generator

Paste a public product-photo URL and a few facts. The studio writes **grounded** ad copy (headline ≤ 8 words, supporting text ≤ 20, CTA ≤ 4), stages **your exact product** in a new AI-generated scene, and typesets the copy with measured legibility into a downloadable PNG (4:5 feed, 1:1 square or 9:16 story).

![Finished ad with copy, fact check and details](docs/screenshots/studio-result.png)

| Generating (independent status per job) | Failure with retry | Mobile |
|---|---|---|
| ![progress](docs/screenshots/studio-progress.png) | ![failed](docs/screenshots/studio-failed.png) | ![mobile](docs/screenshots/studio-mobile.png) |

*Screenshots are from demo mode (no API key), which is why the ads carry a "DEMO RENDER · NOT AI-GENERATED" tag.*

## Quick start

Prerequisite: Docker with Compose v2.24 or later.

```bash
cp .env.example .env        # add CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN (free, no card) or GEMINI_API_KEY / OPENAI_API_KEY
docker compose up --build
```

- Studio: **http://localhost:8080**. Click **Use example** to load the ROAM Lock 750 brief, then **Generate ad**.
- API docs (OpenAPI): http://localhost:8000/api/docs
- If those ports are taken: `FRONTEND_PORT=8081 BACKEND_PORT=8001 docker compose up --build`

**Without any key** the app still starts, in clearly labelled **demo mode**: a fake provider produces template copy from your facts and a procedural backdrop. The header says "Demo mode" and every PNG is stamped "not AI-generated". This exists so reviewers can try the whole flow (queueing, statuses, failures, download) for free. It never pretends to be AI output.

## Commands

| What | Command |
|---|---|
| Run the app | `docker compose up --build` |
| Backend tests (113, fake provider, no network) | `docker compose run --rm backend pytest -q` |
| **Concurrent load demo** (no paid calls) | `docker compose run --rm backend python -m scripts.load_demo` |
| Frontend type-check, tests and build | `cd frontend && npm ci && npm run typecheck && npm test && npm run build` |
| Generate `sample-output.png` (needs a provider key) | `docker compose up -d --build && python3 tools/generate_sample.py` |

Load demo options: `--workers 6 --provider-limit 3 --capacity 20` (these are the defaults). It exits non-zero if any check fails. A real run printed:

```
PHASE 1 - 14 simultaneous requests (workers=6, provider limit=3)
   #  scenario                   HTTP  generation id            final      attempts
   1  normal #1                   202  gen_bb2d8d0baa83d5968564 completed         3
  ...
  11  temporary error, retried    202  gen_6e4c4994d04612715c83 completed         4
  12  permanent error             202  gen_cafcda7842266917e1eb failed            1
  13  duplicate of #1             200  gen_bb2d8d0baa83d5968564 completed         3
  14  duplicate of #1             200  gen_bb2d8d0baa83d5968564 completed         3

  wall time 6.35s | POST latency p50 17 ms, max 20 ms | /api/health p95 5 ms during load
  provider calls in flight: peak 3 (measured by provider), 3 (measured by gate), limit 3

PHASE 2 - 30 simultaneous requests against capacity 20
  accepted 20 (HTTP 202), rejected 10 (HTTP 429, Retry-After=['11'])
  admitted jobs drained in 10.86s (20/20 completed)

RESULTS   13 checks: independent IDs · duplicate protection · no duplicated provider work ·
          bounded concurrency · actually parallel · completion · retry · failure isolation ·
          API responsive · capacity exact · explicit 429s · admitted work completes · capacity recovers
ALL CHECKS PASSED
```

## Model configuration and choice

| Provider | Copy and vision QA | Scene | Why |
|---|---|---|---|
| **Cloudflare Workers AI** (free tier, no card; used for `sample-output.png`) | `@cf/meta/llama-4-scout-17b-16e-instruct` (`json_schema` + multimodal QA) | `@cf/black-forest-labs/flux-2-dev` (`input_image_0` reference edit) | Free daily 10,000-neuron tier without a credit card; preserves product geometry while staging realistic outdoor/editorial environments |
| **Gemini** (`GEMINI_API_KEY`) | `gemini-3.5-flash` with `responseSchema` JSON | `gemini-3.1-flash-image`, conditioned on the product photo | One key covers all three roles; strong at keeping a referenced product's identity |
| **OpenAI** (`OPENAI_API_KEY`) | `gpt-4.1-mini` with strict `json_schema` | `gpt-image-1` **edit** with `input_fidelity=high` | High-fidelity reference edits; strict schema adherence |
| **Fake** (no key) | template copy | procedural backdrop | Tests, load demo, demo mode |

All model names are environment variables, so newer models can be dropped in without code changes. Providers implement one small interface (`app/providers/base.py`: `generate_json`, `generate_image`, `review_images`). Adding another provider means writing one adapter file.

**Architecture of a generation:** text model (copy and claims ledger), then a deterministic fact-checker (with up to 2 repair rounds), then the image model re-stages the original product with no text drawn, then vision QA (one stricter regeneration if the product drifted), then a deterministic Pillow layout engine (content-aware placement beside the product, display typography, verbatim benefit chips) with contrast of at least 4.5:1 measured for every text element. The reasoning is in [PROMPT_NOTES.md](PROMPT_NOTES.md).

**Cost per ad:** with Gemini, about 3 model calls (copy, scene, QA), plus up to 2 copy repairs and 1 scene regeneration in the worst case. `MAX_CONCURRENT_PROVIDER_CALLS` caps the burst rate.

## API

| Method and path | Purpose |
|---|---|
| `POST /api/generations` | Submit a brief (`Idempotency-Key` header recommended). Returns `202` with the job, `200` on an idempotent replay, `409` if the key is reused with a different body, `422` with field errors, `429` with `Retry-After` at capacity |
| `GET /api/generations/{id}` | Status, stage, copy, error, metadata, event timeline |
| `GET /api/generations?limit=20` | Recent generations |
| `POST /api/generations/{id}/retry` | Re-run a failed generation (same ID) |
| `GET /api/generations/{id}/image[?download=1]` | PNG (inline or as an attachment) |
| `GET /api/source-image?url=…` | Validates and previews a product image exactly as the generator will |
| `GET /api/health`, `GET /api/stats` | Mode and models; queue and concurrency metrics |

Example: `curl -X POST localhost:8080/api/generations -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-0001' -d @examples/roam.json`

## Project layout

```
backend/
  app/api/            routes (thin), response schemas, leak-free error handlers
  app/services/       jobs (admission, queue, workers) · pipeline · provider_gate · image_fetch · grounding · composer
  app/prompts/        versioned prompts and JSON schemas
  app/providers/      base interface · gemini · openai · cloudflare · fake
  app/storage/        SQLite repository (jobs and events) · atomic file store
  app/assets/fonts/   Inter, Inter Tight, Bricolage Grotesque, Instrument Serif (SIL OFL, licences included)
  tests/              113 tests, all offline
  scripts/load_demo.py
frontend/             React 19 + TypeScript + Vite; nginx serves it and proxies /api
tools/generate_sample.py   produces sample-output.png through the running app's API
examples/roam.json
```

## Key tradeoffs

- **In-process asyncio workers plus SQLite**, not Redis/Celery. One `docker compose up`, durable state, crash recovery, and the API stays responsive because all heavy work is async or in a thread. The cost is a single process. [ARCHITECTURE.md](ARCHITECTURE.md) explains how the queue would move to Redis or Postgres without changing the interfaces.
- **Code typesets the copy; the image model only paints the scene.** This gives exact wording and measured legibility, at the cost of a less integrated look.
- **Bounded QA.** At most one stricter regeneration, then the ad completes with a visible warning rather than looping and spending.
- **Admission control (429)** instead of an unbounded queue, so latency stays predictable and users get an honest "busy, retry in N s".
- **Polling instead of SSE.** Simple and robust; the event table makes push an easy upgrade.

## Security notes

The image fetcher has SSRF protection: public IPs only, DNS-pinned connections with TLS SNI, re-validated redirects, a 10 MB / 40 MP cap, a 20 s deadline, and JPEG/PNG/WebP only. Keys live only in `.env` and are never returned or logged. API errors never include stack traces or provider payloads. Remaining risks (no auth, the preview endpoint as an unauthenticated public fetcher, no rate limiting) are listed in [ARCHITECTURE.md](ARCHITECTURE.md#security).

## Limitations

- Live generation (`sample-output.png` and `sample-output.json`) was produced using Cloudflare Workers AI (`@cf/meta/llama-4-scout-17b-16e-instruct` + `@cf/black-forest-labs/flux-2-dev`). Gemini and OpenAI adapters are verified against mocked HTTP; live Gemini execution was blocked at account level by Google HTTP 403 `provider_billing` on the test project.
- The grounding checker is lexical and unit-aware. Semantic inventions in plain words can slip through, and an LLM-judge pass is the next step.
- Single process (see the scaling notes). No auth, retention policy or rate limiting (out of scope).
- English copy; Latin-script fonts.

## Time spent and next steps

Built and verified iteratively (~4 hours across initial build, engineering audit, `CloudflareProvider` + `copy-v3` live-model iteration, and fresh-ZIP verification). Next steps, in order:

1. Pixel-exact product compositing (segmentation, then a scene-only render, then composite the original pixels).
2. An LLM-as-judge grounding pass and 3 ranked copy variants per brief.
3. Move the queue to Redis Streams with separate workers, plus auth and per-user rate limits.
4. SSE push for status; a brand-kit input (logo, fonts, colours).

## Demo video (≤ 5 min) script

1. **0:00** `docker compose up --build`; show both services healthy, then open localhost:8080.
2. **0:40** Click **Use example** (and optionally preview **Samples** like LUMA C15). The image is verified (size and type shown). Point out the fact-only brief.
3. **1:10** Generate. Walk through the live stages, then the result: **Generated ad / Original product** compare toggle, copy, fact check 8/8, claims and sources, details (models, prompt versions, contrast, benefit chips), and event timeline. **Download PNG.**
4. **2:20** Click **New variation** three times quickly; the history shows several running independently.
5. **2:50** Failure: set the name to `ROAM fake:fail-permanent` in demo mode (or a non-image URL such as `https://bildx.ai/samples/`). Show the useful error, event timeline, and **Retry**.
6. **3:30** `docker compose run --rm backend pytest -q`, then `… python -m scripts.load_demo`. Read out the peak concurrency, the duplicate check and the 429 lines.
7. **4:30** Briefly show ARCHITECTURE.md and PROMPT_NOTES.md.

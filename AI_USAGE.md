# AI usage

## Tools used

- **Claude Code** (Anthropic) built the initial full-stack implementation, core pipeline, SQLite repository, SSRF fetcher, test suite, and load demo.
- **Antigravity** (Google Deepmind, Gemini 4 Hydrogen) conducted the full engineering and visual audit, fixed security/concurrency/visual/model issues, upgraded Gemini defaults to `gemini-3.5-flash` and `gemini-3.1-flash-image`, sped up deterministic composition ~5x, added frontend UX polish (`Samples`, source comparison toggle, event timeline, draft flushing), and verified everything via Docker, pytest, load demo, and headless Chromium Playwright E2E checks.
- No unverified code was accepted. Every claim in the docs is backed by commands run after the final edits:

| What | How it was verified |
|---|---|
| Backend behaviour | **113 pytest tests** run in the backend Docker image (`docker compose run --rm backend pytest -q`, 0 warnings). They cover every item in the assignment's "minimum automated coverage" list plus SSRF, unit-aware grounding, Gemini 3.x & Cloudflare Workers AI payloads, crash recovery, job deadline and QA regeneration. |
| Live AI generation | `tools/generate_sample.py` ran end to end against **Cloudflare Workers AI** (`@cf/meta/llama-4-scout-17b-16e-instruct` + `@cf/black-forest-labs/flux-2-dev`), producing `sample-output.png` (1,833 KB, `1080×1350`) and `sample-output.json` (`gen_5254be7e9232b0905d8d`, 8/8 grounding checks, 0 repairs, vision QA passed). |
| Parallel behaviour | `scripts/load_demo.py` starts the real app under uvicorn and fires concurrent HTTP requests. It makes **13 assertions** (unique IDs, measured peak concurrency equal to the limit, duplicate protection, isolation, capacity) and exits non-zero on any failure. |
| Real network path | The SSRF-safe fetcher was run against the real `https://bildx.ai/samples/assets/roam-front.webp` (IP pinning with TLS SNI, WebP decode, 1254×1254). |
| Frontend | `tsc` in strict mode, **8 Vitest unit tests**, and a production build. **Playwright (headless Chromium in Docker)** drove the running `docker compose` stack end to end: validation errors, sample preset switching, image verification, generation progress, PNG download (1,739 KB), `Generated ad / Original product` compare toggle, resubmitting the same brief (idempotent replay toast, no duplicate), parallel variations, failure view and manual retry, plus 390×844 mobile layout (0 px horizontal overflow, 0 console/page/500 errors). |
| Visual quality | Screenshots at 390 and 1440 px and composed ad PNGs were inspected directly. |

## Problems verification caught (and the fixes)

These are real issues found by running things, not hypotheticals:

1. **Flaky status test.** Asserting that a job was *seen* in `retrying` raced the 1 s poll interval. Instead of loosening the test, the backend now records every status and stage change in a durable `generation_events` table, which is exposed in the API and shown as the UI timeline.
2. **Wrong fake semantics.** The load demo's "no duplicated provider work" check failed: 12 scene calls for 11 jobs. The cause was that the fake's `fail-transient-once` directive fired once per *call type*. The directive was narrowed so the check measures exactly what it claims.
3. **Accent colour wrong on real products.** Low-saturation sage green was classed as neutral, so the CTA came out black. The thresholds were recalibrated against the real ROAM photo (details in PROMPT_NOTES.md).
4. **Hero image too small & 1440 px side-by-side layout.** At 1440 px the finished ad rendered too small inside a 3-column layout, and progress/failure views stacked vertically under 600 px container width. Adjusting column widths and container thresholds keeps the ad hero-sized while displaying progress and failure views cleanly side by side.
5. **Test fixtures that contradicted themselves.** Grounding tests removed benefits from the brief while the copy/ledger still cited them. The fixtures were fixed so every ledger claim matches the brief.
6. **nginx header inheritance.** A location-level `add_header` silently drops server-level security headers, so they are now set per location.
7. **Ad design review, spacing, and 5x speed fix.** Inspecting rendered PNGs caught tracked eyebrow spaces collapsing inside `fit_text`, supporting text touching the right-side product card (`calm_column` scan band too shallow), and full-frame blurs + `optimize=True` taking ~1,088 ms. Fixed word-space scaling, expanded the column scan, cropped local blur regions, and used `compress_level=4` (~218 ms).
8. **Credential hygiene & Gemini 3.x compatibility.** Scrubbed a leaked key from `.env.example`, updated retired `gemini-2.5-flash` defaults to `gemini-3.5-flash` and `gemini-3.1-flash-image` with `thinkingConfig`, added `asyncio.Lock` around SQLite multi-statement writes, and unified `is_public_ip` SSRF syntax checks.
9. **390 px mobile overflow & HistoryRail grid clipping.** Fixed native `<select>` width and CSS Grid `minmax(0, 1fr)` track sizing verified in Chromium.
10. **Port collision.** Port 8000 was taken on the build machine, so host ports became configurable (`FRONTEND_PORT` and `BACKEND_PORT`). The defaults are unchanged.

## What was *not* verified

- **Live calls to OpenAI and paid Gemini tiers.** The OpenAI and Gemini adapters are verified against mocked HTTP for request shape, response parsing, and error classification. Live Gemini calls against the test key returned HTTP 403 (`provider_billing`), while end-to-end live AI generation (`sample-output.png`) was fully verified via `CloudflareProvider`.

## Responsibility

I reviewed the generated code and can explain, test and change any part of it. The places where judgement mattered most are the transient-vs-permanent error split, the admission lock and idempotency semantics, the SSRF design (DNS pinning) and the choice to keep typography out of the image model.

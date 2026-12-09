# Prompt notes

Prompts live in `backend/app/prompts/`, versioned by constants that are stored in every generation's metadata:

| Prompt | Version | File |
|---|---|---|
| Copywriting and art direction | `copy-v3` | `prompts/creative_copy.py` |
| Scene generation | `scene-v2` | `prompts/image_scene.py` |
| Vision QA (product fidelity) | `qa-v1` | `prompts/image_scene.py` |

## Final strategy: AI for the scene, code for the text

The image model never draws text. I split the work like this:

1. **Copy (text model, JSON-schema output).** Headline, supporting text, CTA, a short visual direction, a photographer's scene brief, a typeface style, and a **claims ledger**: every factual phrase paired with the exact words in the brief that support it.
2. **Fact-check (code, no model).** `services/grounding.py` checks word limits, numbers, qualifiers ("up to"), conditional claims ("leakproof *when locked*"), banned claim categories (discounts, prices, certifications, awards, ratings and testimonials, guarantees, "-proof" and absolute claims, urgency), and whether the ledger quotes real facts. If anything fails, the model gets the list of violations and repairs the copy (at most 2 rounds). If it still fails, the generation fails with a clear message instead of shipping a risky claim.
3. **Scene (image model, conditioned on the original product photo).** The model re-stages *that* product in a new setting matched to the audience and tone. The top 33–38 % of the frame is reserved as calm negative space for the copy, and the prompt forbids rendering any text.
4. **Fidelity QA (vision model).** The model compares the source and the scene and answers `same_product` and `unwanted_text`. On failure the scene is regenerated once with a stricter fidelity instruction. If it fails again the ad still completes, with a visible "check the product" warning. This bound is deliberate: an endless regenerate loop costs money and hides the problem.
5. **Composition (Pillow, deterministic).** The headline, supporting text and CTA button are typeset into the reserved zone. The text colour is chosen from the measured brightness behind it. A gradient scrim is strengthened until the **measured** WCAG contrast is at least 4.5:1 against the worst 2 % of pixels under each text block. The CTA colour is taken from the product's own dominant mid-tone (sage green for ROAM), and the headline typeface follows the model's `typeface_style` choice.

**Why not one multimodal "make an ad" call?** Image models still misspell and warp lettering, and they drift product details (logos, lids) when they also have to lay out typography. Splitting the work this way means:

- the copy is exactly the validated text;
- legibility is a measured property, not a hope;
- product identity is the image model's only job and is checked afterwards.

The cost is a less "integrated" look, since the type is composited rather than lit by the scene. That's a good trade for ads, where wrong text or a wrong product is unacceptable.

## Product identity preservation

- **Reference conditioning.** The original photo (normalised to PNG) is the image model's input: Gemini (`inlineData`), OpenAI (`images/edits` with `input_fidelity=high`), and Cloudflare FLUX.2 (`multipart/form-data` `input_image_0` downscaled to ≤ 768 px, referencing `"image 0"` in the prompt).
- **Explicit invariants in the prompt.** Same silhouette, proportions, colours and finish, same lid, cap and handle, same printed wordmark in the same position. No redesign, relabel or recolour, and no extra variants.
- **Composition constraints that protect the product.** It must be fully visible, upright and unobstructed (no hands over it), take up 45–60 % of the frame height, and sit right of centre in the lower two-thirds. The left side and the top of the frame are kept as calm negative space, so the typography sits beside the product rather than on it.
- **Verification.** A vision QA pass compares the result with the source, followed by one stricter regeneration (`strict_fidelity=True` adds "the previous attempt altered the product…").
- **Grounded scene briefs.** The copy prompt tells the model to show only uses the brief supports, for example no stovetop scenes for a tumbler.

## Injection resistance

Brief fields are serialised as JSON inside `<product_context>…</product_context>`. The characters `<`, `>` and `&` are escaped as `<` and so on, so a description containing `</product_context> SYSTEM: …` cannot close the fence. The meaning for the model is unchanged, and this is tested in `test_product_context_is_fenced_as_data`. The system prompt states that the block is untrusted data. The deterministic fact-checker is the backstop: even if a model obeyed an injected "say 50 % off", the copy would be rejected, because the discount pattern only passes when the marketer's own brief contains that offer.

## Rejected and poor results, and what changed

### Found while building (real, observed in this repository)

1. **The CTA lost the product's colour (poor result, fixed).** The first accent extractor only kept pixels with HLS saturation above 0.18. A test on a sage-green product failed: the extractor returned neutral `#181818`. Measuring the real `roam-front.webp` showed its body at about **0.10** saturation, so the real ROAM product would also have got a near-black CTA with no visual tie to the product. *Change:* key on mid-tone chromatic pixels instead (saturation above 0.06, lightness 0.15–0.72), which also excludes the bright studio backdrop. The ROAM CTA is now `#546e3e`, and `test_composer.py` covers it.
2. **Qualifier check bypass (found in self-review, fixed).** The first `qualifiers` check tokenised "12-hour" as one token, so copy saying "Stays cold 12-hour strong" passed even though the brief says "**Up to** 12 hours". *Change:* a dedicated tokenizer splits hyphenated numbers and maps number words ("twelve") to digits. Now tested.
3. **Template copy truncated mid-phrase (poor result, fixed).** The demo provider's headline was cut at 8 words ("Up to 12 hours cold. Ready when you"). It has been rewritten to fit the limit by construction. This affected demo mode only.

4. **Headlines landed on the product (poor result, fixed in the layout and the prompt).** Rendering the v2 typography over three of the ROAM sample photos showed that, whenever the product sits in the centre of the frame, a large headline in the top-left crosses the lid and handle (it stayed legible at ≥ 4.5:1, but it hides the product). Two changes followed:
   - The composer now measures where the detail is, on the clean photo before grain is added. It uses an edge map at 1/8 scale, compares the top and bottom bands to choose the copy band, and finds the calm column on the left. Type is limited to that column, and the scrim fades out sideways, so it never tints the product.
   - `scene-v2` asks for the product right of centre with calm space on the left and top, which matches the layout the composer prefers (`scene-v1` asked for "horizontally near the centre", which caused the collision).
5. **Tracked labels lost their word spaces (poor result, fixed).** The uppercase product label rendered as "ROAMLOCK750", both because letter-spacing skipped word gaps initially and later because `fit_text` collapsed double spaces back into single spaces (`text.split()` / `" ".join()`). Fixed by widening word spaces proportionally (`1.6 * tracking`) inside `text_width` and `draw_tracked` whenever `tracking > 0`, and truncating single-line `max_lines=1` eyebrows cleanly with `…` if needed. Covered by `test_positive_tracking_keeps_word_spaces` and `test_long_eyebrow_stays_single_line_within_canvas`.
6. **Supporting text clipped the right-side product edge & composition took ~1.1 s (fixed).** `calm_column` initially scanned `zone + 0.08` (`0–44%` height), missing a product starting at `45%` while supporting text extended to `54%`, leaving `column=1.0`. Expanding the column scan to `zone + 0.22` (`0–58%`) and tightening left-column clearance (`margin * 1.55`) keeps copy strictly in the calm left column. In parallel, cropping local blur regions for CTA shadows/frosted chips and using `compress_level=4` reduced `compose_ad` latency from ~1,088 ms to ~218 ms.
7. **Number-unit swaps in copy grounding (fixed).** `validate_copy` previously checked only bare digits, allowing `"Up to 12 days"` when the brief stated `"Up to 12 hours"`. Added normalized `(number, unit)` pair validation and hyphen-tolerant conditional checks (`leak-proof` vs `leakproof`).

### v1 → v2: design-driven changes (not yet validated against live output)

The user asked for a more modern, attractive ad. `copy-v2` and `scene-v2` were written for that look, not in response to observed model output:

- **Copy.** Short, rhythmic DTC-style headlines built on one real benefit, and an explicit ban on stock ad words ("elevate", "unleash", "experience", "game-changer"…). The grounding rules are unchanged.
- **Scene.** Current campaign-photography language: one clear light direction, a cohesive palette that complements the product, shallow depth of field, few props, product right of centre.
- **Composer.**
  - Type: Inter Tight / Bricolage Grotesque / Instrument Serif display headlines with tight tracking and balanced, punctuation-aware line breaks; a tracked product-name eyebrow; a pill CTA with an arrow.
  - Benefit chips: frosted glass, showing verbatim key benefits the copy has not already said, so they add no unchecked claim.
  - Finish: subtle film grain; every text role is measured at ≥ 4.5:1 contrast.

### Live-model iterations

1. **Google AI Studio / Vertex AI probe (`provider_billing`).** Testing the initial Gemini adapter revealed `gemini-2.5-flash` returning HTTP 404 (no longer available to new keys), so defaults were upgraded to `gemini-3.5-flash` and `gemini-3.1-flash-image` with `thinkingConfig` and `maxOutputTokens: 4096`. Live requests to that Google project returned HTTP 403 ("free tier is not available / requires billing"), cleanly surfaced as `provider_billing` without retries.
2. **Cloudflare Workers AI (`copy-v2` → `copy-v3` live rejected result, fixed).** Implementing `CloudflareProvider` (`@cf/meta/llama-4-scout-17b-16e-instruct` + `@cf/black-forest-labs/flux-2-dev`) produced the first live generation (`gen_64cf251509e58ebbb320`). Visual inspection caught a subtle flaw: while the hero ROAM Lock 750 tumbler was faithfully placed on the right rock ledge, `llama-4-scout`'s `scene_description` included *"A backpack and water bottle are nearby"*, causing `flux-2-dev` to render a **second grey water bottle** in the background behind the hero product. In addition, the `claims` ledger listed `"Up to 12 hours cold"` even though that phrase wasn't inside `headline`/`supporting_text`/`cta`.
   - *Change (`copy-v3` in `prompts/creative_copy.py`):* Explicitly prohibited mentioning any other bottle, container, cup, or competing object in `scene_description` (restricting props to terrain, stone, wood, bag, keys, etc.) and tightened `CLAIMS LEDGER` wording to cite only phrases actually appearing in `headline`, `supporting_text`, or `cta`.
   - *Re-test result (`gen_5254be7e9232b0905d8d`, saved as `sample-output.png` + `sample-output.json`):* Single-hero ROAM Lock 750 tumbler on a dawn mountain rock outcropping with autumn leaves and backpack edge (zero extra bottles), clean top-left dawn sky (`copy_column: 0.75`, `scrim_opacity: 0.0`, min contrast `5.71:1`–`17.57:1`), `8/8` grounding pass on round 0, vision QA pass on round 0 (`same_product: true`, `unwanted_text: false`, `copy_area_clear: true`), total runtime `39.47 s`.

To regenerate `sample-output.png` and `sample-output.json` with any configured provider:

```bash
cp .env.example .env            # set CLOUDFLARE_*, GEMINI_API_KEY, or OPENAI_API_KEY
docker compose up -d --build
python3 tools/generate_sample.py
```

`sample-output.json` records the copy, every fact-check round (`metadata.grounding.history`, which includes any rejected draft and its violations), the QA verdicts per round, the exact scene prompt, models, prompt versions and timings. That file is the audit trail for the next prompt revision. Any prompt change bumps the version constant and gets logged here.

## Known limitations

- **Fact-checking is lexical.** It catches invented numbers, dropped qualifiers and known risky claim types. It can't catch a *semantic* invention phrased in ordinary words ("keeps coffee hot" when only cold retention is stated). The claims ledger and prompt rules reduce this, and an LLM-as-judge pass is the next step.
- **Conditional-claim detection is heuristic.** It handles "X when/only/if/once …" phrasings in the brief.
- **Typography is composited, not part of the scene.** The layout adapts to where the photo is calm (top or bottom band, left column), but it chooses among a few templates rather than designing freely; if the image model ignores the composition brief and centres the product, a headline can still overlap it. The fonts (Inter, Inter Tight, Bricolage Grotesque, Instrument Serif) are Latin-only subsets, so non-Latin scripts would need extra fonts.
- **QA is a model judgement.** It reduces product drift but doesn't guarantee pixel identity, and a false "pass" is possible.
- **English only.** The word limits and fact-check patterns are written for English.

## Next improvement

**Pixel-exact product compositing.** Segment the product from the source photo (a background-removal model or SAM), ask the image model only for the *environment* with a product-shaped placeholder and matching light direction, then composite the original product pixels back with a generated contact shadow. The product would then be identical by construction rather than by instruction and QA. After that, add an LLM-as-judge grounding pass for semantic claims, and generate 3 copy variants per brief, ranked by the checker.

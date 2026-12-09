import { describe, expect, it } from "vitest";
import {
  EMPTY_BRIEF,
  EXAMPLE_BRIEF,
  SAMPLE_PRESETS,
  looksLikeUrl,
  mergePendingBenefit,
  toggleTone,
  toneIncludes,
  validateBrief,
} from "./brief";
import { elapsed, formatBytes } from "./format";

describe("validateBrief", () => {
  it("accepts the assignment example", () => {
    expect(validateBrief(EXAMPLE_BRIEF)).toEqual({});
  });
  it("accepts every sample preset", () => {
    for (const preset of SAMPLE_PRESETS) {
      expect(validateBrief(preset.brief)).toEqual({});
    }
  });
  it("explains every missing field", () => {
    const errors = validateBrief(EMPTY_BRIEF);
    expect(Object.keys(errors).sort()).toEqual(
      ["image_url", "key_benefits", "product_description", "product_name", "target_audience", "tone"].sort(),
    );
  });
  it("mirrors backend length limits", () => {
    expect(validateBrief({ ...EXAMPLE_BRIEF, product_name: "x".repeat(81) }).product_name).toMatch(/80/);
    expect(validateBrief({ ...EXAMPLE_BRIEF, key_benefits: Array(7).fill("a") }).key_benefits).toMatch(/6/);
  });
  it("rejects non-web links", () => {
    expect(looksLikeUrl("ftp://x.com/a.png")).toBe(false);
    expect(looksLikeUrl("https://bildx.ai/a.webp")).toBe(true);
    expect(validateBrief({ ...EXAMPLE_BRIEF, image_url: "bildx.ai/a.png" }).image_url).toBeTruthy();
  });
});

describe("mergePendingBenefit", () => {
  it("flushes unsubmitted draft benefit and deduplicates", () => {
    const first = mergePendingBenefit(EMPTY_BRIEF, "  Carry   loop ");
    expect(first.key_benefits).toEqual(["Carry loop"]);
    const dup = mergePendingBenefit(first, "carry loop");
    expect(dup.key_benefits).toEqual(["Carry loop"]);
  });
});

describe("tone presets", () => {
  it("builds natural phrasing and toggles off", () => {
    let tone = toggleTone("", "Adventurous");
    tone = toggleTone(tone, "Practical");
    expect(tone).toBe("Adventurous and practical");
    expect(toneIncludes(tone, "practical")).toBe(true);
    tone = toggleTone(tone, "Premium");
    expect(tone).toBe("Adventurous, practical and premium");
    expect(toggleTone(tone, "Adventurous")).toBe("Practical and premium");
  });
});

describe("format helpers", () => {
  it("formats sizes and durations", () => {
    expect(formatBytes(66712)).toBe("65 KB");
    expect(elapsed("2026-01-01T00:00:00Z", "2026-01-01T00:01:05Z")).toBe("1m 5s");
  });
});

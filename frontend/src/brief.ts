import type { AspectRatio, Brief } from "./types";

// Limits mirror backend/app/core/models.py so the form can explain problems before submitting.
export const LIMITS = {
  product_name: 80,
  product_description: 600,
  target_audience: 200,
  tone: 80,
  benefit: 120,
  benefits: 6,
} as const;

export const TONE_PRESETS = ["Adventurous", "Practical", "Premium", "Playful", "Calm", "Bold", "Minimal", "Warm"];

export const FORMATS: { value: AspectRatio; label: string; hint: string }[] = [
  { value: "4:5", label: "Feed", hint: "4:5 · 1080×1350" },
  { value: "1:1", label: "Square", hint: "1:1 · 1080×1080" },
  { value: "9:16", label: "Story", hint: "9:16 · 1080×1920" },
];

export const EMPTY_BRIEF: Brief = {
  image_url: "",
  product_name: "",
  product_description: "",
  target_audience: "",
  key_benefits: [],
  tone: "",
  aspect_ratio: "4:5",
};

export const EXAMPLE_BRIEF: Brief = {
  image_url: "https://bildx.ai/samples/assets/roam-front.webp",
  product_name: "ROAM Lock 750",
  product_description: "A 750 ml insulated steel tumbler with a locking sip lid.",
  target_audience: "Commuters, gym users and day hikers",
  key_benefits: ["Up to 12 hours cold", "Carry loop", "Locking lid"],
  tone: "Adventurous and practical",
  aspect_ratio: "4:5",
};

export interface SamplePreset {
  id: string;
  label: string;
  category: string;
  brief: Brief;
}

export const SAMPLE_PRESETS: SamplePreset[] = [
  { id: "roam", label: "ROAM Lock 750", category: "Drinkware", brief: EXAMPLE_BRIEF },
  {
    id: "luma",
    label: "LUMA C15",
    category: "Skincare",
    brief: {
      image_url: "https://bildx.ai/samples/assets/luma-front.webp",
      product_name: "LUMA C15",
      product_description:
        "A 30 ml daily vitamin C glow serum with a 15% vitamin C derivative, squalane and vitamin E in a fast-absorbing formula.",
      target_audience: "Daily skincare minimalists",
      key_benefits: ["15% vitamin C", "Squalane & vitamin E", "Lightweight glow"],
      tone: "Calm and premium",
      aspect_ratio: "4:5",
    },
  },
  {
    id: "aera",
    label: "AERA Bright Lime",
    category: "Beverage",
    brief: {
      image_url: "https://bildx.ai/samples/assets/aera-product.jpg",
      product_name: "AERA Bright Lime",
      product_description: "A 330 ml zero-sugar sparkling water with bright lime flavor and crisp carbonation.",
      target_audience: "Active professionals and daytime commuters",
      key_benefits: ["0 g sugar", "Bright lime flavor", "Serve ice cold"],
      tone: "Bold and playful",
      aspect_ratio: "4:5",
    },
  },
  {
    id: "northline",
    label: "NORTHLINE Aero",
    category: "Outerwear",
    brief: {
      image_url: "https://bildx.ai/samples/assets/northline-front.webp",
      product_name: "NORTHLINE Aero",
      product_description:
        "A 540 g lightweight waterproof puffer jacket with a 10,000 mm matte shell, recycled synthetic insulation and an adjustable hood.",
      target_audience: "Wet-weather commuters and trail hikers",
      key_benefits: ["10,000 mm waterproof", "Recycled insulation", "Adjustable hood"],
      tone: "Adventurous and practical",
      aspect_ratio: "4:5",
    },
  },
];

export function mergePendingBenefit(brief: Brief, draft: string): Brief {
  const value = draft.trim().replace(/\s+/g, " ");
  if (!value || brief.key_benefits.length >= LIMITS.benefits) return brief;
  if (brief.key_benefits.some((b) => b.toLowerCase() === value.toLowerCase())) return brief;
  return { ...brief, key_benefits: [...brief.key_benefits, value.slice(0, LIMITS.benefit)] };
}

export type BriefErrors = Partial<Record<keyof Brief, string>>;

export function looksLikeUrl(value: string): boolean {
  try {
    const u = new URL(value.trim());
    return (u.protocol === "http:" || u.protocol === "https:") && Boolean(u.hostname);
  } catch {
    return false;
  }
}

export function validateBrief(brief: Brief): BriefErrors {
  const errors: BriefErrors = {};
  const required = (v: string) => v.trim().length > 0;

  if (!required(brief.image_url)) errors.image_url = "Paste a link to the product photo.";
  else if (!looksLikeUrl(brief.image_url)) errors.image_url = "That doesn't look like a web link (http:// or https://).";

  if (!required(brief.product_name)) errors.product_name = "Name the product.";
  else if (brief.product_name.length > LIMITS.product_name) errors.product_name = `Keep it under ${LIMITS.product_name} characters.`;

  if (!required(brief.product_description)) errors.product_description = "Describe what the product is.";
  else if (brief.product_description.length > LIMITS.product_description)
    errors.product_description = `Keep it under ${LIMITS.product_description} characters.`;

  if (!required(brief.target_audience)) errors.target_audience = "Who is this ad for?";
  else if (brief.target_audience.length > LIMITS.target_audience)
    errors.target_audience = `Keep it under ${LIMITS.target_audience} characters.`;

  if (brief.key_benefits.length === 0) errors.key_benefits = "Add at least one key benefit.";
  else if (brief.key_benefits.length > LIMITS.benefits) errors.key_benefits = `Use at most ${LIMITS.benefits} benefits.`;
  else if (brief.key_benefits.some((b) => b.length > LIMITS.benefit))
    errors.key_benefits = `Each benefit must be under ${LIMITS.benefit} characters.`;

  if (!required(brief.tone)) errors.tone = "Pick or describe a tone.";
  else if (brief.tone.length > LIMITS.tone) errors.tone = `Keep it under ${LIMITS.tone} characters.`;

  return errors;
}

/** Toggle a preset word in a free-text tone, producing natural "A, B and C" phrasing. */
export function toggleTone(current: string, preset: string): string {
  const parts = current
    .split(/,|\band\b/i)
    .map((p) => p.trim())
    .filter(Boolean);
  const idx = parts.findIndex((p) => p.toLowerCase() === preset.toLowerCase());
  if (idx >= 0) parts.splice(idx, 1);
  else parts.push(parts.length === 0 ? preset : preset.toLowerCase());
  if (parts.length === 0) return "";
  const [first, ...rest] = parts as [string, ...string[]];
  const words = [first.charAt(0).toUpperCase() + first.slice(1), ...rest.map((r) => r.toLowerCase())];
  if (words.length === 1) return words[0]!;
  return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

export function toneIncludes(current: string, preset: string): boolean {
  return current
    .split(/,|\band\b/i)
    .map((p) => p.trim().toLowerCase())
    .includes(preset.toLowerCase());
}

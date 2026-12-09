// Mirrors backend/app/api/schemas.py and backend/app/core/models.py.

export type AspectRatio = "4:5" | "1:1" | "9:16";

export type GenerationStatus = "pending" | "processing" | "retrying" | "completed" | "failed";

export type Stage =
  | "queued"
  | "fetching_image"
  | "writing_copy"
  | "checking_facts"
  | "generating_scene"
  | "reviewing_image"
  | "composing"
  | "done";

export interface Brief {
  image_url: string;
  product_name: string;
  product_description: string;
  target_audience: string;
  key_benefits: string[];
  tone: string;
  aspect_ratio: AspectRatio;
}

export interface Claim {
  text: string;
  source: string;
}

export interface AdCopy {
  headline: string;
  supporting_text: string;
  cta: string;
  visual_direction: string;
  rationale: string;
  typeface_style: string;
  claims: Claim[];
}

export interface ErrorInfo {
  code: string;
  message: string;
  retryable: boolean;
}

export interface GenerationEvent {
  at: string;
  status: GenerationStatus;
  stage: Stage;
  message: string | null;
}

export interface GroundingCheck {
  name: string;
  passed: boolean;
  detail: string;
}

export interface GenerationMetadata {
  provider?: string;
  demo?: boolean;
  text_model?: string;
  image_model?: string;
  prompt_versions?: { copy?: string; scene?: string; qa?: string | null };
  source_url?: string;
  created_at?: string;
  completed_at?: string;
  source?: { mime: string; width: number; height: number; bytes: number; sha256: string };
  grounding?: { passed: boolean; checks: GroundingCheck[]; history?: unknown[] };
  copy_repairs?: number;
  qa?: { enabled: boolean; passed: boolean | null; warning?: string; rounds: unknown[] };
  composition?: {
    min_contrast: Record<string, number>;
    accent: string;
    headline_font: string;
    chips?: string[];
    layout?: string;
  };
  timings_s?: Record<string, number>;
  output?: { width: number; height: number; bytes: number };
  [key: string]: unknown;
}

export interface Generation {
  id: string;
  status: GenerationStatus;
  stage: Stage;
  stage_label: string;
  input: Brief;
  copy: AdCopy | null;
  error: ErrorInfo | null;
  attempts: number;
  manual_retries: number;
  next_retry_at: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  completed_at: string | null;
  image_url: string | null;
  download_url: string | null;
  metadata: GenerationMetadata;
  events: GenerationEvent[];
}

export interface Health {
  status: string;
  mode: "live" | "demo";
  provider: string;
  text_model: string;
  image_model: string;
}

export interface FieldError {
  field: string;
  label: string;
  message: string;
}

export const ACTIVE_STATUSES: GenerationStatus[] = ["pending", "processing", "retrying"];

export const isActive = (s: GenerationStatus) => ACTIVE_STATUSES.includes(s);

import type { GenerationStatus } from "../types";

const LABELS: Record<GenerationStatus, string> = {
  pending: "Queued",
  processing: "Generating",
  retrying: "Retrying",
  completed: "Ready",
  failed: "Failed",
};

export function StatusPill({ status, compact = false }: { status: GenerationStatus; compact?: boolean }) {
  return (
    <span className={`pill pill--${status}${compact ? " pill--compact" : ""}`}>
      <span className="pill__dot" aria-hidden="true" />
      {LABELS[status]}
    </span>
  );
}

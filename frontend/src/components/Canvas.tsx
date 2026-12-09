import { useEffect, useState, type ReactNode } from "react";
import { elapsed } from "../format";
import type { AspectRatio, Generation, Stage } from "../types";
import { isActive } from "../types";
import { Icon } from "./Icon";
import { EventTimeline, ResultView } from "./ResultView";
import { StatusPill } from "./StatusPill";

const STEPS: { stage: Stage; label: string; detail: string }[] = [
  { stage: "fetching_image", label: "Checking product photo", detail: "Safe download, format and size checks" },
  { stage: "writing_copy", label: "Writing copy", detail: "Headline, supporting line and CTA from your facts" },
  { stage: "checking_facts", label: "Fact-checking", detail: "Every claim traced back to your brief" },
  { stage: "generating_scene", label: "Staging the scene", detail: "Your product, placed in a new setting" },
  { stage: "reviewing_image", label: "Checking product fidelity", detail: "Comparing against the original photo" },
  { stage: "composing", label: "Setting the type", detail: "Legibility measured, not guessed" },
];
const ORDER: Stage[] = ["queued", ...STEPS.map((s) => s.stage), "done"];

function useNow(active: boolean) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

function Frame({ ratio, children, className = "" }: { ratio: AspectRatio; children: ReactNode; className?: string }) {
  return (
    <div className={`frame frame--${ratio.replace(":", "x")} ${className}`}>
      {children}
    </div>
  );
}

export function IdleView({ ratio }: { ratio: AspectRatio }) {
  return (
    <div className="canvas__idle">
      <Frame ratio={ratio} className="frame--ghost">
        <div className="ghost">
          <span className="ghost__line ghost__line--lg" />
          <span className="ghost__line ghost__line--md" />
          <span className="ghost__line ghost__line--sm" />
          <span className="ghost__pill" />
          <span className="ghost__product" />
        </div>
      </Frame>
      <div className="idle-copy">
        <h2>Your ad appears here</h2>
        <ol className="idle-steps">
          <li><strong>Paste a product photo link.</strong> We verify it and keep the product exactly as shot.</li>
          <li><strong>Add the facts.</strong> Copy only uses what you write — nothing invented.</li>
          <li><strong>Generate.</strong> Get a headline, supporting line, CTA and a ready-to-post PNG.</li>
        </ol>
      </div>
    </div>
  );
}

function ProgressView({ gen, sourcePreview }: { gen: Generation; sourcePreview?: string }) {
  const now = useNow(true);
  const current = ORDER.indexOf(gen.stage);
  const retryIn = gen.next_retry_at ? Math.max(0, Math.ceil((new Date(gen.next_retry_at).getTime() - now) / 1000)) : null;

  return (
    <div className="canvas__working">
      <Frame ratio={gen.input.aspect_ratio} className="frame--working">
        {sourcePreview && <img className="frame__backdrop" src={sourcePreview} alt="" />}
        <div className="frame__shimmer" />
        <div className="frame__center">
          <span className="spinner spinner--lg" aria-hidden="true" />
          <span>{gen.status === "pending" ? "Waiting for a free slot…" : gen.stage_label}</span>
        </div>
      </Frame>
      <div className="progress">
        <div className="progress__head">
          <StatusPill status={gen.status} />
          <span className="progress__time"><Icon name="clock" size={14} /> {elapsed(gen.created_at, null, now)}</span>
        </div>
        <h2 className="progress__title">{gen.input.product_name}</h2>
        {gen.status === "retrying" && gen.error && (
          <div className="notice notice--amber" role="status">
            <Icon name="retry" size={16} />
            <div>
              <strong>Temporary hiccup — retrying automatically{retryIn ? ` in ${retryIn}s` : ""}.</strong>
              <span>{gen.error.message}</span>
            </div>
          </div>
        )}
        <ol className="steps" aria-live="polite">
          {STEPS.map((step) => {
            const idx = ORDER.indexOf(step.stage);
            const state = idx < current ? "done" : idx === current ? "current" : "todo";
            return (
              <li key={step.stage} className={`step step--${state}`}>
                <span className="step__mark" aria-hidden="true">
                  {state === "done" ? <Icon name="check" size={12} /> : state === "current" ? <span className="spinner spinner--xs" /> : null}
                </span>
                <span className="step__text">
                  <span className="step__label">{step.label}</span>
                  <span className="step__detail">{step.detail}</span>
                </span>
              </li>
            );
          })}
        </ol>
        <p className="progress__id">ID <code>{gen.id}</code> · you can keep working; this runs independently.</p>
      </div>
    </div>
  );
}

function FailedView({ gen, onRetry, onEdit, retrying }: {
  gen: Generation; onRetry: () => void; onEdit: () => void; retrying: boolean;
}) {
  return (
    <div className="canvas__failed">
      <Frame ratio={gen.input.aspect_ratio} className="frame--failed">
        <div className="frame__center">
          <span className="failed-mark"><Icon name="alert" size={26} /></span>
        </div>
      </Frame>
      <div className="progress">
        <div className="progress__head">
          <StatusPill status="failed" />
          <span className="progress__time">after {elapsed(gen.created_at, gen.completed_at)}</span>
        </div>
        <h2 className="progress__title">We couldn't finish this ad</h2>
        <div className="notice notice--red" role="alert">
          <Icon name="alert" size={16} />
          <div>
            <strong>{gen.error?.message ?? "Something went wrong."}</strong>
            <span>Error code: <code>{gen.error?.code ?? "unknown"}</code>{gen.attempts ? ` · ${gen.attempts} provider attempt${gen.attempts === 1 ? "" : "s"}` : ""}</span>
          </div>
        </div>
        <div className="actions">
          <button type="button" className="btn btn--primary" onClick={onRetry} disabled={retrying}>
            {retrying ? <span className="spinner" aria-hidden="true" /> : <Icon name="retry" />} Retry
          </button>
          <button type="button" className="btn btn--ghost" onClick={onEdit}>
            <Icon name="edit" /> Edit brief
          </button>
        </div>
        <p className="progress__id">ID <code>{gen.id}</code> · retrying keeps the same ID.</p>
        {gen.events.length > 1 && <div className="progress__timeline"><EventTimeline events={gen.events} /></div>}
      </div>
    </div>
  );
}

interface CanvasProps {
  gen: Generation | null;
  idleRatio: AspectRatio;
  onRetry: (id: string) => void;
  retryingId: string | null;
  onEdit: (gen: Generation) => void;
  onVariation: (gen: Generation) => void;
}

export function Canvas({ gen, idleRatio, onRetry, retryingId, onEdit, onVariation }: CanvasProps) {
  return (
    <section className="canvas card" aria-label="Ad preview">
      {!gen && <IdleView ratio={idleRatio} />}
      {gen && isActive(gen.status) && <ProgressView key={gen.id} gen={gen} sourcePreview={gen.input.image_url ? `/api/source-image?url=${encodeURIComponent(gen.input.image_url)}` : undefined} />}
      {gen && gen.status === "failed" && (
        <FailedView key={gen.id} gen={gen} onRetry={() => onRetry(gen.id)} retrying={retryingId === gen.id} onEdit={() => onEdit(gen)} />
      )}
      {gen && gen.status === "completed" && <ResultView key={gen.id} gen={gen} onEdit={() => onEdit(gen)} onVariation={() => onVariation(gen)} />}
    </section>
  );
}

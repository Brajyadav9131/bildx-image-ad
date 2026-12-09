import { useState } from "react";
import { elapsed, formatBytes } from "../format";
import type { Generation, GenerationEvent, GroundingCheck } from "../types";
import { Icon } from "./Icon";

const STAGE_TEXT: Record<string, string> = {
  queued: "Queued",
  fetching_image: "Fetching product image",
  writing_copy: "Writing ad copy",
  checking_facts: "Fact-checking copy",
  generating_scene: "Generating scene",
  reviewing_image: "Checking product fidelity",
  composing: "Setting typography",
  done: "Completed",
};

export function EventTimeline({ events }: { events: GenerationEvent[] }) {
  if (events.length === 0) return null;
  return (
    <details className="panel">
      <summary className="panel__summary">
        <Icon name="clock" size={16} /> <span>Timeline</span>
        <span className="badge">{events.length}</span>
      </summary>
      <ul className="timeline">
        {events.map((ev, i) => (
          <li key={`${ev.at}-${i}`} className={`timeline__item timeline__item--${ev.status}`}>
            <span className="timeline__stage">{STAGE_TEXT[ev.stage] ?? ev.stage}</span>
            <span className="timeline__time">{new Date(ev.at).toLocaleTimeString()}</span>
            {ev.message && <span className="timeline__msg">{ev.message}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}

const CHECK_LABELS: Record<string, string> = {
  "length:headline": "Headline length",
  "length:supporting text": "Supporting text length",
  "length:CTA": "CTA length",
  numbers: "Numbers match your facts",
  qualifiers: "Qualifiers kept (e.g. “up to”)",
  unsupported_claims: "No invented offers, awards or certifications",
  conditional_claims: "Conditional claims keep conditions",
  claims_ledger: "Claims trace back to your brief",
};

function CopyRow({ label, value, limit }: { label: string; value: string; limit: number }) {
  const [copied, setCopied] = useState(false);
  const words = value.split(/\s+/).filter((w) => /\w/.test(w)).length;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      // Clipboard can be unavailable (insecure context); the text stays selectable.
    }
  };
  return (
    <div className="copy-row">
      <div className="copy-row__head">
        <span className="copy-row__label">{label}</span>
        <span className="copy-row__count">{words}/{limit} words</span>
        <button type="button" className="icon-btn" onClick={copy} aria-label={`Copy ${label}`}>
          <Icon name={copied ? "check" : "copy"} size={14} />
        </button>
      </div>
      <p className={`copy-row__value copy-row__value--${label.toLowerCase().replace(/\s/g, "-")}`}>{value}</p>
    </div>
  );
}

function FactCheck({ checks }: { checks: GroundingCheck[] }) {
  const passed = checks.filter((c) => c.passed).length;
  return (
    <details className="panel" open>
      <summary className="panel__summary">
        <Icon name="shield" size={16} />
        <span>Fact check</span>
        <span className={`badge ${passed === checks.length ? "badge--green" : "badge--amber"}`}>
          {passed}/{checks.length} passed
        </span>
      </summary>
      <ul className="checks">
        {checks.map((c) => (
          <li key={c.name} className={c.passed ? "checks__ok" : "checks__bad"} title={c.detail}>
            <Icon name={c.passed ? "check" : "x"} size={13} />
            {CHECK_LABELS[c.name] ?? c.name}
          </li>
        ))}
      </ul>
    </details>
  );
}

export function ResultView({ gen, onEdit, onVariation }: { gen: Generation; onEdit: () => void; onVariation: () => void }) {
  const [loaded, setLoaded] = useState(false);
  const [view, setView] = useState<"ad" | "source">("ad");
  const copy = gen.copy;
  const m = gen.metadata;
  const qa = m.qa;
  if (!copy || !gen.image_url) return null;
  const sourcePreviewUrl = gen.input.image_url ? `/api/source-image?url=${encodeURIComponent(gen.input.image_url)}` : null;

  return (
    <div className="result">
      <div className="result__visual">
        {sourcePreviewUrl && (
          <div className="compare-bar">
            <div className="segmented" role="tablist" aria-label="Image view">
              <button
                type="button"
                role="tab"
                aria-selected={view === "ad"}
                className={`segmented__btn${view === "ad" ? " segmented__btn--on" : ""}`}
                onClick={() => setView("ad")}
              >
                Generated ad
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={view === "source"}
                className={`segmented__btn${view === "source" ? " segmented__btn--on" : ""}`}
                onClick={() => setView("source")}
              >
                Original product
              </button>
            </div>
          </div>
        )}
        <div className={`frame frame--${gen.input.aspect_ratio.replace(":", "x")} frame--result${loaded || view === "source" ? " is-loaded" : ""}${view === "source" ? " frame--source" : ""}`}>
          {view === "ad" ? (
            <img src={gen.image_url} alt={`Ad for ${gen.input.product_name}: ${copy.headline}`} onLoad={() => setLoaded(true)} />
          ) : (
            <img src={sourcePreviewUrl ?? gen.image_url} alt={`Original product photo for ${gen.input.product_name}`} />
          )}
        </div>
        <div className="actions actions--center">
          <a className="btn btn--primary" href={gen.download_url ?? undefined} download>
            <Icon name="download" /> Download PNG
          </a>
          <a className="btn btn--ghost" href={gen.image_url} target="_blank" rel="noreferrer">
            <Icon name="external" /> Full size
          </a>
          <button type="button" className="btn btn--ghost" onClick={onVariation}>
            <Icon name="sparkle" /> New variation
          </button>
        </div>
      </div>

      <aside className="result__side">
        {m.demo && (
          <div className="notice notice--amber">
            <Icon name="alert" size={16} />
            <div>
              <strong>Demo render</strong>
              <span>No AI provider key is configured, so this uses placeholder copy and a procedural scene.</span>
            </div>
          </div>
        )}
        {qa?.warning && (
          <div className="notice notice--amber" role="status">
            <Icon name="alert" size={16} />
            <div><strong>Check the product</strong><span>{qa.warning}</span></div>
          </div>
        )}

        <div className="panel panel--copy">
          <CopyRow label="Headline" value={copy.headline} limit={8} />
          <CopyRow label="Supporting text" value={copy.supporting_text} limit={20} />
          <CopyRow label="CTA" value={copy.cta} limit={4} />
          {copy.rationale && <p className="rationale">{copy.rationale}</p>}
        </div>

        {m.grounding && <FactCheck checks={m.grounding.checks} />}

        {copy.claims.length > 0 && (
          <details className="panel">
            <summary className="panel__summary">
              <Icon name="check" size={16} /> <span>Claims & sources</span>
              <span className="badge">{copy.claims.length}</span>
            </summary>
            <ul className="claims">
              {copy.claims.map((c, i) => (
                <li key={i}>
                  <span className="claims__text">“{c.text}”</span>
                  <span className="claims__source">from your brief: {c.source}</span>
                </li>
              ))}
            </ul>
          </details>
        )}

        <details className="panel">
          <summary className="panel__summary">
            <Icon name="image" size={16} /> <span>Generation details</span>
          </summary>
          <dl className="meta">
            <dt>Concept</dt><dd>{copy.visual_direction}</dd>
            <dt>Models</dt><dd>{m.text_model} · {m.image_model}</dd>
            <dt>Prompts</dt><dd>{[m.prompt_versions?.copy, m.prompt_versions?.scene, m.prompt_versions?.qa].filter(Boolean).join(" · ")}</dd>
            <dt>Product check</dt><dd>{qa?.enabled ? (qa.passed ? "Passed" : "Flagged") : "Off"}</dd>
            <dt>Copy repairs</dt><dd>{m.copy_repairs ?? 0}</dd>
            {m.composition?.chips && m.composition.chips.length > 0 && (
              <><dt>Benefit chips</dt><dd>{m.composition.chips.join(" · ")}</dd></>
            )}
            {m.composition && (
              <><dt>Min. contrast</dt><dd>{Math.min(...Object.values(m.composition.min_contrast)).toFixed(1)}:1 (WCAG AA ≥ 4.5)</dd></>
            )}
            {m.output && <><dt>Output</dt><dd>{m.output.width}×{m.output.height} PNG · {formatBytes(m.output.bytes)}</dd></>}
            <dt>Took</dt><dd>{elapsed(gen.started_at ?? gen.created_at, gen.completed_at)} · {gen.attempts} provider calls</dd>
            <dt>Created</dt><dd>{new Date(gen.created_at).toLocaleString()}</dd>
            <dt>Source URL</dt><dd>{m.source_url ?? gen.input.image_url}</dd>
            <dt>ID</dt><dd><code>{gen.id}</code></dd>
          </dl>
        </details>

        <EventTimeline events={gen.events} />

        <button type="button" className="btn btn--link" onClick={onEdit}>
          <Icon name="edit" size={14} /> Edit this brief
        </button>
      </aside>
    </div>
  );
}

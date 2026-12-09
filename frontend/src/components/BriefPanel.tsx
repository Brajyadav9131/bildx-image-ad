import { useCallback, useState, type KeyboardEvent, type ReactNode } from "react";
import {
  EXAMPLE_BRIEF,
  FORMATS,
  LIMITS,
  SAMPLE_PRESETS,
  TONE_PRESETS,
  mergePendingBenefit,
  toggleTone,
  toneIncludes,
  type BriefErrors,
} from "../brief";
import type { AspectRatio, Brief } from "../types";
import { Icon } from "./Icon";
import { ImageField } from "./ImageField";

interface Props {
  brief: Brief;
  onChange: (brief: Brief) => void;
  errors: BriefErrors;
  showErrors: boolean;
  submitting: boolean;
  cooldown: number;
  onSubmit: (brief?: Brief) => void;
}

function Counter({ value, max }: { value: number; max: number }) {
  return <span className={`counter${value > max ? " counter--over" : ""}`}>{value}/{max}</span>;
}

function Section({ index, title, children }: { index: number; title: string; children: ReactNode }) {
  return (
    <section className="brief__section">
      <h3 className="brief__section-title">
        <span className="brief__index">{index}</span>
        {title}
      </h3>
      {children}
    </section>
  );
}

export function BriefPanel({ brief, onChange, errors, showErrors, submitting, cooldown, onSubmit }: Props) {
  const [benefitDraft, setBenefitDraft] = useState("");
  const [imageOk, setImageOk] = useState(false);
  const set = <K extends keyof Brief>(key: K, value: Brief[K]) => onChange({ ...brief, [key]: value });
  const err = (key: keyof Brief) => (showErrors ? errors[key] : undefined);
  const onVerified = useCallback((ok: boolean) => setImageOk(ok), []);

  const addBenefit = () => {
    const next = mergePendingBenefit(brief, benefitDraft);
    if (next !== brief) onChange(next);
    setBenefitDraft("");
  };

  const handleSubmit = () => {
    const next = mergePendingBenefit(brief, benefitDraft);
    if (next !== brief) {
      onChange(next);
      setBenefitDraft("");
    }
    onSubmit(next);
  };

  const onBenefitKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      addBenefit();
    } else if (e.key === "Backspace" && !benefitDraft && brief.key_benefits.length) {
      set("key_benefits", brief.key_benefits.slice(0, -1));
    }
  };

  const onFormKey = (e: KeyboardEvent<HTMLFormElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      handleSubmit();
    }
  };

  const disabled = submitting || cooldown > 0;

  return (
    <form
      className="brief card"
      onSubmit={(e) => {
        e.preventDefault();
        handleSubmit();
      }}
      onKeyDown={onFormKey}
      noValidate
      aria-label="Ad brief"
    >
      <header className="brief__header">
        <div className="brief__header-top">
          <h2>New ad</h2>
          <div className="brief__examples">
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => onChange(EXAMPLE_BRIEF)}>
              Use example
            </button>
            <select
              className="sample-select"
              aria-label="Choose a sample product"
              value=""
              onChange={(e) => {
                const found = SAMPLE_PRESETS.find((s) => s.id === e.target.value);
                if (found) onChange(found.brief);
              }}
            >
              <option value="" disabled>Samples</option>
              {SAMPLE_PRESETS.map((s) => (
                <option key={s.id} value={s.id}>{s.label} ({s.category})</option>
              ))}
            </select>
          </div>
        </div>
        <p>Only the facts you enter here can appear in the ad's claims.</p>
      </header>

      <div className="brief__body">
        <Section index={1} title="Product">
          <ImageField value={brief.image_url} onChange={(v) => set("image_url", v)} error={err("image_url")}
                      onVerified={onVerified} />

          <div className="field">
            <label className="field__label" htmlFor="product_name">
              Product name <Counter value={brief.product_name.length} max={LIMITS.product_name} />
            </label>
            <input id="product_name" className={`input${err("product_name") ? " input--invalid" : ""}`}
                   value={brief.product_name} placeholder="e.g. ROAM Lock 750"
                   onChange={(e) => set("product_name", e.target.value)} aria-invalid={Boolean(err("product_name"))} />
            {err("product_name") && <p className="field__error">{err("product_name")}</p>}
          </div>

          <div className="field">
            <label className="field__label" htmlFor="product_description">
              What it is <Counter value={brief.product_description.length} max={LIMITS.product_description} />
            </label>
            <textarea id="product_description" rows={3}
                      className={`input input--area${err("product_description") ? " input--invalid" : ""}`}
                      value={brief.product_description}
                      placeholder="A 750 ml insulated steel tumbler with a locking sip lid."
                      onChange={(e) => set("product_description", e.target.value)}
                      aria-invalid={Boolean(err("product_description"))} />
            {err("product_description") && <p className="field__error">{err("product_description")}</p>}
          </div>

          <div className="field">
            <label className="field__label" htmlFor="benefit-input">
              Key benefits <Counter value={brief.key_benefits.length} max={LIMITS.benefits} />
            </label>
            <div className={`chips-input${err("key_benefits") ? " input--invalid" : ""}`}
                 onClick={() => document.getElementById("benefit-input")?.focus()}>
              {brief.key_benefits.map((b, i) => (
                <span className="chip" key={`${b}-${i}`}>
                  {b}
                  <button type="button" aria-label={`Remove ${b}`}
                          onClick={() => set("key_benefits", brief.key_benefits.filter((_, j) => j !== i))}>
                    <Icon name="x" size={12} />
                  </button>
                </span>
              ))}
              {brief.key_benefits.length < LIMITS.benefits && (
                <input id="benefit-input" value={benefitDraft} onChange={(e) => setBenefitDraft(e.target.value)}
                       onKeyDown={onBenefitKey} onBlur={addBenefit}
                       placeholder={brief.key_benefits.length ? "Add another…" : "Type a benefit, press Enter"} />
              )}
            </div>
            <p className={err("key_benefits") ? "field__error" : "field__hint"}>
              {err("key_benefits") ??
                "Be exact — qualifiers like “up to” and conditions like “when locked” are kept in the copy."}
            </p>
          </div>
        </Section>

        <Section index={2} title="Audience & voice">
          <div className="field">
            <label className="field__label" htmlFor="target_audience">
              Who it's for <Counter value={brief.target_audience.length} max={LIMITS.target_audience} />
            </label>
            <input id="target_audience" className={`input${err("target_audience") ? " input--invalid" : ""}`}
                   value={brief.target_audience} placeholder="Commuters, gym users and day hikers"
                   onChange={(e) => set("target_audience", e.target.value)}
                   aria-invalid={Boolean(err("target_audience"))} />
            {err("target_audience") && <p className="field__error">{err("target_audience")}</p>}
          </div>

          <div className="field">
            <label className="field__label" htmlFor="tone">Tone</label>
            <div className="tone-presets" role="group" aria-label="Tone presets">
              {TONE_PRESETS.map((t) => {
                const on = toneIncludes(brief.tone, t);
                return (
                  <button type="button" key={t} className={`tag${on ? " tag--on" : ""}`} aria-pressed={on}
                          onClick={() => set("tone", toggleTone(brief.tone, t))}>
                    {t}
                  </button>
                );
              })}
            </div>
            <input id="tone" className={`input${err("tone") ? " input--invalid" : ""}`} value={brief.tone}
                   placeholder="Or describe it in your own words" onChange={(e) => set("tone", e.target.value)}
                   aria-invalid={Boolean(err("tone"))} />
            {err("tone") && <p className="field__error">{err("tone")}</p>}
          </div>
        </Section>

        <Section index={3} title="Format">
          <div className="formats" role="radiogroup" aria-label="Ad format">
            {FORMATS.map((f) => (
              <button type="button" role="radio" aria-checked={brief.aspect_ratio === f.value} key={f.value}
                      className={`format${brief.aspect_ratio === f.value ? " format--on" : ""}`}
                      onClick={() => set("aspect_ratio", f.value as AspectRatio)}>
                <span className={`format__shape format__shape--${f.value.replace(":", "x")}`} aria-hidden="true" />
                <span className="format__label">{f.label}</span>
                <span className="format__hint">{f.hint}</span>
              </button>
            ))}
          </div>
        </Section>
      </div>

      <footer className="brief__footer">
        <button type="submit" className="btn btn--primary btn--block" disabled={disabled}>
          {submitting ? (
            <><span className="spinner" aria-hidden="true" /> Starting…</>
          ) : cooldown > 0 ? (
            <>Studio busy — try again in {cooldown}s</>
          ) : (
            <><Icon name="sparkle" /> Generate ad</>
          )}
        </button>
        <p className="brief__footnote">
          {imageOk ? "Image verified · " : ""}Takes about a minute<span className="brief__kbd"> · <kbd>⌘</kbd><kbd>↵</kbd></span>
        </p>
      </footer>
    </form>
  );
}

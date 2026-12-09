import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, newIdempotencyKey } from "./api";
import { EMPTY_BRIEF, validateBrief, type BriefErrors } from "./brief";
import { BriefPanel } from "./components/BriefPanel";
import { Canvas } from "./components/Canvas";
import { HistoryRail } from "./components/HistoryRail";
import { Icon } from "./components/Icon";
import type { Brief, Generation, Health } from "./types";
import { useGenerations } from "./useGenerations";

const DRAFT_KEY = "adstudio.draft.v1";

function loadDraft(): Brief {
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    return raw ? { ...EMPTY_BRIEF, ...JSON.parse(raw) } : EMPTY_BRIEF;
  } catch {
    return EMPTY_BRIEF;
  }
}

type Toast = { kind: "error" | "info"; message: string } | null;

function ModeBadge({ health }: { health: Health | null }) {
  if (!health) return <span className="mode mode--unknown">Connecting…</span>;
  if (health.mode === "demo")
    return (
      <span className="mode mode--demo" title="No AI provider key is configured. Outputs are clearly-labelled placeholders.">
        <span className="mode__dot" /> Demo mode
      </span>
    );
  return (
    <span className="mode mode--live" title={`${health.text_model} · ${health.image_model}`}>
      <span className="mode__dot" /> Live · {health.provider}
    </span>
  );
}

export default function App() {
  const [brief, setBrief] = useState<Brief>(loadDraft);
  const [serverErrors, setServerErrors] = useState<BriefErrors>({});
  const [showErrors, setShowErrors] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [toast, setToast] = useState<Toast>(null);
  const { list, byId, upsert, loaded } = useGenerations();
  // One key per distinct brief: double-clicks and network retries can't create duplicates.
  const keyRef = useRef<{ brief: string; key: string } | null>(null);
  const canvasRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    localStorage.setItem(DRAFT_KEY, JSON.stringify(brief));
  }, [brief]);

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
  }, []);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => clearTimeout(t);
  }, [cooldown]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(t);
  }, [toast]);

  // Select the most recent generation once history has loaded.
  useEffect(() => {
    if (loaded && selectedId === null && list[0]) setSelectedId(list[0].id);
  }, [loaded, list, selectedId]);

  const clientErrors = useMemo(() => validateBrief(brief), [brief]);
  const errors = { ...clientErrors, ...serverErrors };

  const changeBrief = useCallback((next: Brief) => {
    setBrief(next);
    setServerErrors({});
  }, []);

  const scrollToCanvas = () => {
    if (window.matchMedia("(max-width: 900px)").matches) {
      canvasRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  const submit = async (input: Brief, forceNewKey = false) => {
    if (Object.keys(validateBrief(input)).length > 0) {
      setShowErrors(true);
      document.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
      return;
    }
    const serialized = JSON.stringify(input);
    if (forceNewKey || !keyRef.current || keyRef.current.brief !== serialized) {
      keyRef.current = { brief: serialized, key: newIdempotencyKey() };
    }
    setSubmitting(true);
    try {
      const { generation: gen, replayed } = await api.createGeneration(input, keyRef.current.key);
      upsert(gen);
      setSelectedId(gen.id);
      setShowErrors(false);
      scrollToCanvas();
      if (replayed) {
        setToast({
          kind: "info",
          message:
            gen.status === "failed"
              ? "This brief already ran and failed — click Retry to try again."
              : "Showing existing ad for this brief — click New variation for a fresh take.",
        });
      }
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 422 && err.fields.length) {
          const mapped: BriefErrors = {};
          for (const f of err.fields) mapped[f.field.split(".")[0] as keyof Brief] = f.message;
          setServerErrors(mapped);
          setShowErrors(true);
        } else if (err.status === 429) {
          setCooldown(err.retryAfter ?? 10);
          setToast({ kind: "info", message: err.message });
        } else {
          setToast({ kind: "error", message: err.message });
        }
      } else {
        setToast({ kind: "error", message: "Something went wrong. Please try again." });
      }
    } finally {
      setSubmitting(false);
    }
  };

  const retry = async (id: string) => {
    setRetryingId(id);
    try {
      upsert(await api.retryGeneration(id));
    } catch (err) {
      const e = err instanceof ApiError ? err : null;
      if (e?.status === 429) setCooldown(e.retryAfter ?? 10);
      setToast({ kind: "error", message: e?.message ?? "Couldn't retry. Please try again." });
    } finally {
      setRetryingId(null);
    }
  };

  const editFrom = (gen: Generation) => {
    changeBrief(gen.input);
    window.scrollTo({ top: 0, behavior: "smooth" });
    document.getElementById("product_name")?.focus({ preventScroll: true });
  };

  const selected = selectedId ? byId[selectedId] ?? null : null;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand__mark" aria-hidden="true">b</span>
          <span className="brand__name">Ad Studio</span>
          <span className="brand__by">by Bildx</span>
        </div>
        <ModeBadge health={health} />
      </header>

      <main className="workspace">
        <BriefPanel
          brief={brief}
          onChange={changeBrief}
          errors={errors}
          showErrors={showErrors}
          submitting={submitting}
          cooldown={cooldown}
          onSubmit={(submitted) => submit(submitted ?? brief)}
        />
        <div className="workspace__canvas" ref={canvasRef}>
          <Canvas
            gen={selected}
            idleRatio={brief.aspect_ratio}
            onRetry={retry}
            retryingId={retryingId}
            onEdit={editFrom}
            onVariation={(g) => submit(g.input, true)}
          />
        </div>
        <HistoryRail items={list} selectedId={selectedId} onSelect={setSelectedId} />
      </main>

      {toast && (
        <div className={`toast toast--${toast.kind}`} role={toast.kind === "error" ? "alert" : "status"}>
          <Icon name={toast.kind === "error" ? "alert" : "clock"} size={16} />
          <span>{toast.message}</span>
          <button type="button" className="icon-btn" aria-label="Dismiss" onClick={() => setToast(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}
    </div>
  );
}

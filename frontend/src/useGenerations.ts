import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { isActive, type Generation } from "./types";

const STORAGE_KEY = "adstudio.generations.v1";
const MAX_TRACKED = 30;
const POLL_MS = 1000;

function loadIds(): string[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string").slice(0, MAX_TRACKED) : [];
  } catch {
    return [];
  }
}

/**
 * Tracks this browser's generations. Every active generation is polled on its
 * own (Promise.allSettled), so a slow or failing request for one ad never
 * delays status updates for the others.
 */
export function useGenerations() {
  const [ids, setIds] = useState<string[]>(loadIds);
  const [byId, setById] = useState<Record<string, Generation>>({});
  const [loaded, setLoaded] = useState(false);
  const byIdRef = useRef(byId);
  useEffect(() => {
    byIdRef.current = byId;
  }, [byId]);

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(ids));
  }, [ids]);

  const upsert = useCallback((gen: Generation) => {
    setById((prev) => ({ ...prev, [gen.id]: gen }));
    setIds((prev) => (prev.includes(gen.id) ? prev : [gen.id, ...prev].slice(0, MAX_TRACKED)));
  }, []);

  const forget = useCallback((id: string) => {
    setIds((prev) => prev.filter((x) => x !== id));
    setById((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
  }, []);

  // Initial hydration of remembered generations.
  useEffect(() => {
    let cancelled = false;
    const initial = loadIds();
    Promise.allSettled(initial.map((id) => api.getGeneration(id))).then((results) => {
      if (cancelled) return;
      results.forEach((r, i) => {
        if (r.status === "fulfilled") upsert(r.value);
        else if (r.reason instanceof ApiError && r.reason.status === 404) forget(initial[i]!);
      });
      setLoaded(true);
    });
    return () => {
      cancelled = true;
    };
  }, [upsert, forget]);

  // Poll active generations independently.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const tick = async () => {
      const active = Object.values(byIdRef.current).filter((g) => isActive(g.status));
      if (active.length > 0) {
        const results = await Promise.allSettled(active.map((g) => api.getGeneration(g.id)));
        if (stopped) return;
        results.forEach((r, i) => {
          if (r.status === "fulfilled") upsert(r.value);
          else if (r.reason instanceof ApiError && r.reason.status === 404) forget(active[i]!.id);
          // Other errors (network blips) are ignored; the next tick tries again.
        });
      }
      if (!stopped) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [upsert, forget]);

  const list = ids.map((id) => byId[id]).filter((g): g is Generation => Boolean(g));
  return { list, byId, upsert, forget, loaded };
}

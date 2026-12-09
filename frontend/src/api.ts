import type { Brief, FieldError, Generation, Health } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public fields: FieldError[] = [],
    public retryAfter: number | null = null,
  ) {
    super(message);
  }
}

const NETWORK_MESSAGE = "Can't reach the studio server. Check your connection and try again.";

async function parseError(res: Response): Promise<ApiError> {
  let code = "http_error";
  let message = `Request failed (HTTP ${res.status}).`;
  let fields: FieldError[] = [];
  try {
    const body = await res.json();
    if (body?.error) {
      code = body.error.code ?? code;
      message = body.error.message ?? message;
      fields = body.error.fields ?? [];
    }
  } catch {
    // Non-JSON error body (e.g. proxy error page) - keep the generic message.
  }
  const retryAfter = Number(res.headers.get("Retry-After"));
  return new ApiError(res.status, code, message, fields, Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "network_error", NETWORK_MESSAGE);
  }
  if (!res.ok) throw await parseError(res);
  return (await res.json()) as T;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export const api = {
  health: () => request<Health>("/api/health"),

  getGeneration: (id: string) => request<Generation>(`/api/generations/${encodeURIComponent(id)}`),

  /**
   * Submit a brief. The same Idempotency-Key is reused if the network drops and
   * we retry, so a flaky connection can never create the same ad twice.
   */
  async createGeneration(brief: Brief, idempotencyKey: string): Promise<{ generation: Generation; replayed: boolean }> {
    const init: RequestInit = {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(brief),
    };
    for (let attempt = 1; ; attempt++) {
      let res: Response;
      try {
        res = await fetch("/api/generations", init);
      } catch {
        const err = new ApiError(0, "network_error", NETWORK_MESSAGE);
        if (attempt >= 3) throw err;
        await sleep(400 * attempt);
        continue;
      }
      if (!res.ok) {
        const err = await parseError(res);
        const retriable = err.status === 502 || err.status === 503;
        if (!retriable || attempt >= 3) throw err;
        await sleep(400 * attempt);
        continue;
      }
      const generation = (await res.json()) as Generation;
      return { generation, replayed: res.headers.get("Idempotent-Replayed") === "true" };
    }
  },

  retryGeneration: (id: string) =>
    request<Generation>(`/api/generations/${encodeURIComponent(id)}/retry`, { method: "POST" }),

  /** Validates a product image exactly like the generator will; returns an object URL + facts. */
  async previewImage(url: string, signal: AbortSignal) {
    let res: Response;
    try {
      res = await fetch(`/api/source-image?url=${encodeURIComponent(url)}`, { signal });
    } catch (err) {
      if ((err as Error).name === "AbortError") throw err;
      throw new ApiError(0, "network_error", NETWORK_MESSAGE);
    }
    if (!res.ok) throw await parseError(res);
    const blob = await res.blob();
    return {
      objectUrl: URL.createObjectURL(blob),
      width: Number(res.headers.get("X-Image-Width")) || null,
      height: Number(res.headers.get("X-Image-Height")) || null,
      bytes: Number(res.headers.get("X-Image-Bytes")) || blob.size,
      mime: blob.type,
    };
  },
};

export function newIdempotencyKey(): string {
  // crypto.randomUUID needs a secure context; getRandomValues works on plain http (e.g. LAN IPs).
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `web-${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { looksLikeUrl } from "../brief";
import { formatBytes, mimeLabel } from "../format";
import { Icon } from "./Icon";

type Preview =
  | { state: "empty" }
  | { state: "loading" }
  | { state: "ok"; src: string; width: number | null; height: number | null; bytes: number; mime: string }
  | { state: "error"; message: string };

interface Props {
  value: string;
  onChange: (value: string) => void;
  error?: string;
  onVerified: (ok: boolean) => void;
}

/**
 * The preview goes through the backend's validating fetcher, so "verified" here
 * means exactly what the generator will accept (type, size, safe host).
 */
export function ImageField({ value, onChange, error, onVerified }: Props) {
  const [preview, setPreview] = useState<Preview>({ state: "empty" });

  useEffect(() => {
    const url = value.trim();
    if (!url || !looksLikeUrl(url)) {
      setPreview({ state: "empty" });
      onVerified(false);
      return;
    }
    const controller = new AbortController();
    let objectUrl: string | null = null;
    setPreview({ state: "loading" });
    onVerified(false);
    const timer = setTimeout(() => {
      api
        .previewImage(url, controller.signal)
        .then((p) => {
          objectUrl = p.objectUrl;
          setPreview({ state: "ok", src: p.objectUrl, width: p.width, height: p.height, bytes: p.bytes, mime: p.mime });
          onVerified(true);
        })
        .catch((err: unknown) => {
          if ((err as Error).name === "AbortError") return;
          setPreview({
            state: "error",
            message: err instanceof ApiError ? err.message : "Couldn't load this image.",
          });
          onVerified(false);
        });
    }, 450);
    return () => {
      clearTimeout(timer);
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [value, onVerified]);

  const shownError = error ?? (preview.state === "error" ? preview.message : undefined);

  return (
    <div className="field">
      <label className="field__label" htmlFor="image_url">
        Product photo URL
      </label>
      <input
        id="image_url"
        className={`input${shownError ? " input--invalid" : ""}`}
        type="url"
        inputMode="url"
        placeholder="https://…/product.jpg"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={Boolean(shownError)}
        aria-describedby="image_url-help"
        autoComplete="off"
        spellCheck={false}
      />
      <div className={`source-preview source-preview--${preview.state}`} aria-live="polite">
        {preview.state === "empty" && (
          <div className="source-preview__empty">
            <Icon name="image" size={22} />
            <span>Paste a public JPG, PNG or WebP link to preview the product.</span>
          </div>
        )}
        {preview.state === "loading" && <div className="source-preview__skeleton" aria-label="Checking image" />}
        {preview.state === "ok" && (
          <>
            <img src={preview.src} alt="Product preview" />
            <div className="source-preview__meta">
              <span className="verified">
                <Icon name="check" size={13} /> Verified
              </span>
              <span>
                {preview.width && preview.height ? `${preview.width}×${preview.height} · ` : ""}
                {mimeLabel(preview.mime)} · {formatBytes(preview.bytes)}
              </span>
            </div>
          </>
        )}
        {preview.state === "error" && (
          <div className="source-preview__empty source-preview__empty--error">
            <Icon name="alert" size={22} />
            <span>Can't use this image</span>
          </div>
        )}
      </div>
      <p id="image_url-help" className={shownError ? "field__error" : "field__hint"}>
        {shownError ?? "The product stays exactly as photographed — we only change the scene around it."}
      </p>
    </div>
  );
}

"""Google Gemini adapter (REST, no SDK).

- Copy + vision QA: `GEMINI_TEXT_MODEL` (default gemini-3.5-flash) with JSON-schema output.
- Scene: `GEMINI_IMAGE_MODEL` (default gemini-3.1-flash-image), conditioned on the
  product photo, which is strong at keeping a referenced product's identity.
"""

from __future__ import annotations

import base64
from typing import Any

import httpx

from app.core.errors import ProviderPermanentError, ProviderTransientError
from app.core.models import AspectRatio
from app.providers.base import ImageInput, Turn, parse_model_json, post_json

_BLOCK_FINISH = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY", "RECITATION"}


def to_gemini_schema(schema: Any) -> Any:
    """Convert JSON Schema to Gemini's OpenAPI-subset `responseSchema`."""
    if isinstance(schema, dict):
        out: dict[str, Any] = {}
        for key, value in schema.items():
            if key == "additionalProperties":
                continue
            if key == "type" and isinstance(value, str):
                out[key] = value.upper()
            else:
                out[key] = to_gemini_schema(value)
        return out
    if isinstance(schema, list):
        return [to_gemini_schema(v) for v in schema]
    return schema


class GeminiProvider:
    name = "gemini"
    is_fake = False

    def __init__(
        self,
        *,
        api_key: str,
        text_model: str,
        image_model: str,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.text_model = text_model
        self.image_model = image_model
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _url(self, model: str) -> str:
        return f"{self._base}/models/{model}:generateContent"

    @staticmethod
    def _check_blocked(data: dict) -> dict:
        feedback = data.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise ProviderPermanentError(
                "The AI provider declined this request under its content policy.",
                code="provider_policy",
                detail=f"gemini blockReason={feedback.get('blockReason')}",
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise ProviderTransientError("The AI model returned no result.", detail=str(data)[:500])
        candidate = candidates[0]
        if candidate.get("finishReason") in _BLOCK_FINISH:
            raise ProviderPermanentError(
                "The AI provider declined this request under its content policy.",
                code="provider_policy",
                detail=f"gemini finishReason={candidate.get('finishReason')}",
            )
        return candidate

    @staticmethod
    def _text(candidate: dict) -> str:
        parts = (candidate.get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    def _json_gen_config(self, schema: dict, *, temperature: float) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseSchema": to_gemini_schema(schema),
            "maxOutputTokens": 4096,
        }
        if self.text_model.startswith("gemini-3"):
            # Gemini 3 models use reasoning budgets calibrated around default sampling.
            cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
        else:
            cfg["temperature"] = temperature
        return cfg

    async def generate_json(self, *, system: str, turns: list[Turn], schema: dict, purpose: str) -> dict[str, Any]:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [
                {"role": "model" if t.role == "assistant" else "user", "parts": [{"text": t.text}]} for t in turns
            ],
            "generationConfig": self._json_gen_config(schema, temperature=0.8),
        }
        data = await post_json(self._client, self._url(self.text_model), provider="gemini", json=body)
        return parse_model_json(self._text(self._check_blocked(data)), "gemini")

    async def generate_image(self, *, prompt: str, reference: ImageInput, aspect_ratio: AspectRatio) -> bytes:
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inlineData": {"mimeType": reference.mime, "data": base64.b64encode(reference.data).decode()}},
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": aspect_ratio.value},
            },
        }
        data = await post_json(self._client, self._url(self.image_model), provider="gemini", json=body)
        candidate = self._check_blocked(data)
        for part in (candidate.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])
        # The model occasionally answers with text only; that is worth a retry.
        raise ProviderTransientError(
            "The image model did not return an image.", detail=f"gemini text-only reply: {self._text(candidate)[:300]}"
        )

    async def review_images(self, *, system: str, images: list[ImageInput], schema: dict) -> dict[str, Any]:
        parts: list[dict] = []
        for i, img in enumerate(images, start=1):
            parts.append({"text": f"Image {i}:"})
            parts.append({"inlineData": {"mimeType": img.mime, "data": base64.b64encode(img.data).decode()}})
        parts.append({"text": "Review the images now."})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": self._json_gen_config(schema, temperature=0.0),
        }
        data = await post_json(self._client, self._url(self.text_model), provider="gemini", json=body)
        return parse_model_json(self._text(self._check_blocked(data)), "gemini")

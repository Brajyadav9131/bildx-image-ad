"""Cloudflare Workers AI adapter (REST, no SDK).

- Copy + vision QA: `CLOUDFLARE_TEXT_MODEL` (default @cf/meta/llama-4-scout-17b-16e-instruct)
  using `messages` + `response_format: json_schema` and multimodal `image_url` data URIs.
- Scene: `CLOUDFLARE_IMAGE_MODEL` (default @cf/black-forest-labs/flux-2-dev) via
  multipart/form-data with `input_image_0` as the product reference image.
"""

from __future__ import annotations

import base64
import io
import json
from typing import Any

import httpx
from PIL import Image

from app.core.errors import (
    ProviderPermanentError,
    ProviderTimeoutError,
    ProviderTransientError,
)
from app.core.models import AspectRatio
from app.providers.base import (
    ImageInput,
    Turn,
    parse_model_json,
    raise_for_provider_status,
)

# Multiples of 16 matching the exact target aspect ratios.
_DIMENSIONS: dict[AspectRatio, tuple[int, int]] = {
    AspectRatio.portrait: (896, 1120),
    AspectRatio.square: (1024, 1024),
    AspectRatio.story: (720, 1280),
}


def _downscale_ref(data: bytes, max_side: int = 768) -> bytes:
    """Keep reference images bounded for FLUX.2 multipart inference."""
    with Image.open(io.BytesIO(data)) as src:
        img = src.convert("RGB")
        if max(img.size) <= max_side:
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue()
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()


def _raise_for_cloudflare_response(response: httpx.Response) -> dict[str, Any]:
    """Map Cloudflare HTTP and envelope errors onto the provider error taxonomy."""
    status = response.status_code
    if status >= 400:
        body = response.text[:2000]
        lowered = body.lower()
        detail = f"cloudflare HTTP {status}: {body}"
        if status == 400 and ("3030" in lowered or "flagged" in lowered or "safety" in lowered):
            raise ProviderPermanentError(
                "The AI provider declined this request under its content policy. Try adjusting the product description.",
                code="provider_policy",
                detail=detail,
            )
        if any(k in lowered for k in ("daily free", "neurons", "free allocation", "quota")):
            raise ProviderPermanentError(
                "The AI provider account has run out of quota. Check billing or daily limits for the configured key.",
                code="provider_quota",
                detail=detail,
            )
        raise_for_provider_status(response, "cloudflare")

    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderTransientError(
            "The AI provider returned an unreadable response.", detail=response.text[:500]
        ) from exc

    if payload.get("success") is False:
        errors = payload.get("errors") or []
        detail = f"cloudflare error: {json.dumps(errors)[:1000]}"
        lowered = detail.lower()
        if "3030" in lowered or "flagged" in lowered:
            raise ProviderPermanentError(
                "The AI provider declined this request under its content policy. Try adjusting the product description.",
                code="provider_policy",
                detail=detail,
            )
        raise ProviderTransientError("The AI provider returned an unexpected error.", detail=detail)
    return payload


class CloudflareProvider:
    name = "cloudflare"
    is_fake = False

    def __init__(
        self,
        *,
        account_id: str,
        api_token: str,
        text_model: str,
        image_model: str,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.text_model = text_model
        self.image_model = image_model
        self._account_id = account_id.strip()
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers={"Authorization": f"Bearer {api_token}"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _url(self, model: str) -> str:
        return f"{self._base}/accounts/{self._account_id}/ai/run/{model}"

    async def _post(self, model: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self._client.post(self._url(model), **kwargs)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("The AI provider did not respond in time.", detail=repr(exc)) from exc
        except httpx.TransportError as exc:
            raise ProviderTransientError("Could not reach the AI provider.", detail=repr(exc)) from exc
        return _raise_for_cloudflare_response(response)

    @staticmethod
    def _extract_json_content(payload: dict[str, Any]) -> str:
        result = payload.get("result") or {}
        if isinstance(result, dict):
            choices = result.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                if msg.get("refusal"):
                    raise ProviderPermanentError(
                        "The AI model declined this request.",
                        code="provider_policy",
                        detail=str(msg["refusal"])[:500],
                    )
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return content
            resp = result.get("response")
            if isinstance(resp, dict):
                return json.dumps(resp)
            if isinstance(resp, str) and resp.strip():
                return resp
        raise ProviderTransientError("The AI model returned no result.", detail=str(payload)[:500])

    async def generate_json(self, *, system: str, turns: list[Turn], schema: dict, purpose: str) -> dict[str, Any]:
        messages = [{"role": "system", "content": system}] + [{"role": t.role, "content": t.text} for t in turns]
        body = {
            "messages": messages,
            "response_format": {"type": "json_schema", "json_schema": schema},
            "temperature": 0.7,
            "max_tokens": 2048,
        }
        payload = await self._post(self.text_model, json=body)
        return parse_model_json(self._extract_json_content(payload), "cloudflare")

    async def generate_image(self, *, prompt: str, reference: ImageInput, aspect_ratio: AspectRatio) -> bytes:
        ref_png = _downscale_ref(reference.data, max_side=768)
        width, height = _DIMENSIONS[aspect_ratio]
        # FLUX.2 binds uploaded reference images to "image 0", "image 1", etc.
        cf_prompt = prompt.replace("the attached reference image", "image 0").replace("reference image", "image 0")
        cf_prompt = f"Using image 0 as the exact product reference: {cf_prompt}"
        form: dict[str, str] = {
            "prompt": cf_prompt[:2048],
            "width": str(width),
            "height": str(height),
        }
        if "klein" not in self.image_model.lower():
            form["steps"] = "25"
        files = {"input_image_0": ("product.png", ref_png, "image/png")}
        payload = await self._post(self.image_model, data=form, files=files)
        b64 = (payload.get("result") or {}).get("image")
        if not b64:
            raise ProviderTransientError("The image model did not return an image.", detail=str(payload)[:300])
        return base64.b64decode(b64)

    async def review_images(self, *, system: str, images: list[ImageInput], schema: dict) -> dict[str, Any]:
        content: list[dict[str, Any]] = []
        for i, img in enumerate(images, start=1):
            content.append({"type": "text", "text": f"Image {i}:"})
            b64 = base64.b64encode(img.data).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:{img.mime};base64,{b64}"}})
        content.append({"type": "text", "text": "Review the images now."})
        body = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "response_format": {"type": "json_schema", "json_schema": schema},
            "temperature": 0.0,
            "max_tokens": 512,
        }
        payload = await self._post(self.text_model, json=body)
        return parse_model_json(self._extract_json_content(payload), "cloudflare")

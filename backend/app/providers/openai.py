"""OpenAI adapter (REST, no SDK).

- Copy + vision QA: Chat Completions with strict `json_schema` output.
- Scene: Images *edit* endpoint with the product photo as input image and
  `input_fidelity=high`, which keeps the referenced product's details.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from app.core.errors import ProviderPermanentError, ProviderTransientError
from app.core.models import AspectRatio
from app.providers.base import ImageInput, Turn, parse_model_json, post_json

# gpt-image models support a fixed set of sizes; the composer crops to the exact ratio.
_SIZES = {
    AspectRatio.portrait: "1024x1536",
    AspectRatio.story: "1024x1536",
    AspectRatio.square: "1024x1024",
}


class OpenAIProvider:
    name = "openai"
    is_fake = False

    def __init__(
        self,
        *,
        api_key: str,
        text_model: str,
        image_model: str,
        image_quality: str,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.text_model = text_model
        self.image_model = image_model
        self._quality = image_quality
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _message_text(data: dict) -> str:
        choices = data.get("choices") or []
        if not choices:
            raise ProviderTransientError("The AI model returned no result.", detail=str(data)[:500])
        message = choices[0].get("message") or {}
        if message.get("refusal"):
            raise ProviderPermanentError(
                "The AI model declined this request.", code="provider_policy", detail=message["refusal"][:500]
            )
        return message.get("content") or ""

    async def _chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float) -> dict[str, Any]:
        body = {
            "model": self.text_model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": True, "schema": schema},
            },
        }
        data = await post_json(self._client, f"{self._base}/chat/completions", provider="openai", json=body)
        return parse_model_json(self._message_text(data), "openai")

    async def generate_json(self, *, system: str, turns: list[Turn], schema: dict, purpose: str) -> dict[str, Any]:
        messages = [{"role": "system", "content": system}] + [{"role": t.role, "content": t.text} for t in turns]
        return await self._chat_json(messages, schema, purpose, 0.8)

    async def generate_image(self, *, prompt: str, reference: ImageInput, aspect_ratio: AspectRatio) -> bytes:
        ext = reference.mime.split("/")[-1].replace("jpeg", "jpg")
        files = {"image[]": (f"product.{ext}", reference.data, reference.mime)}
        form = {
            "model": self.image_model,
            "prompt": prompt,
            "size": _SIZES[aspect_ratio],
            "quality": self._quality,
            "input_fidelity": "high",
            "n": "1",
        }
        data = await post_json(
            self._client, f"{self._base}/images/edits", provider="openai", data=form, files=files
        )
        items = data.get("data") or []
        if not items or not items[0].get("b64_json"):
            raise ProviderTransientError("The image model did not return an image.", detail=json.dumps(data)[:300])
        return base64.b64decode(items[0]["b64_json"])

    async def review_images(self, *, system: str, images: list[ImageInput], schema: dict) -> dict[str, Any]:
        content: list[dict] = []
        for i, img in enumerate(images, start=1):
            content.append({"type": "text", "text": f"Image {i}:"})
            b64 = base64.b64encode(img.data).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:{img.mime};base64,{b64}"}})
        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        return await self._chat_json(messages, schema, "image_review", 0.0)

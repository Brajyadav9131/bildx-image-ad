"""Provider interface.

Providers are deliberately thin: they move bytes to/from a model API and map
failures onto the error taxonomy. Prompts live in app/prompts, orchestration in
app/services/pipeline.py, so swapping providers never touches either.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from app.core.errors import (
    ProviderPermanentError,
    ProviderTimeoutError,
    ProviderTransientError,
)
from app.core.models import AspectRatio

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    mime: str


class AIProvider(Protocol):
    name: str
    text_model: str
    image_model: str
    is_fake: bool

    async def generate_json(self, *, system: str, turns: list[Turn], schema: dict, purpose: str) -> dict[str, Any]:
        """Structured text generation. Returns the parsed JSON object."""

    async def generate_image(self, *, prompt: str, reference: ImageInput, aspect_ratio: AspectRatio) -> bytes:
        """Reference-conditioned image generation. Returns encoded image bytes."""

    async def review_images(self, *, system: str, images: list[ImageInput], schema: dict) -> dict[str, Any]:
        """Vision model judgement over one or more images. Returns parsed JSON."""

    async def aclose(self) -> None: ...


# ---------------------------------------------------------------------------
# Shared HTTP plumbing for real providers
# ---------------------------------------------------------------------------
_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value and value.replace(".", "", 1).isdigit():
        return float(value)
    return None


def raise_for_provider_status(response: httpx.Response, provider: str) -> None:
    """Map an HTTP error response to a transient or permanent provider error.

    Provider error bodies are logged server-side only; clients receive a short,
    non-sensitive message.
    """
    status = response.status_code
    if status < 400:
        return
    body = response.text[:2000]
    detail = f"{provider} HTTP {status}: {body}"
    lowered = body.lower()

    if "billing" in lowered or "free tier is not available" in lowered:
        raise ProviderPermanentError(
            "The AI provider account needs billing enabled for this API key. Enable billing, then retry.",
            code="provider_billing",
            detail=detail,
        )
    if status == 429 and "insufficient_quota" in lowered:
        raise ProviderPermanentError(
            "The AI provider account has run out of quota. Check billing for the configured API key.",
            code="provider_quota",
            detail=detail,
        )
    if status in _TRANSIENT_STATUS:
        err = ProviderTransientError(
            "The AI provider is busy or temporarily unavailable.", detail=detail
        )
        err.retry_after_s = _retry_after(response)  # type: ignore[attr-defined]
        raise err
    if status in (401, 403):
        raise ProviderPermanentError(
            "The AI provider rejected the credentials. Check the API key configuration.",
            code="provider_auth",
            detail=detail,
        )
    if any(k in lowered for k in ("safety", "moderation", "content_policy", "policy_violation", "blocked")):
        raise ProviderPermanentError(
            "The AI provider declined this request under its content policy. Try adjusting the product description.",
            code="provider_policy",
            detail=detail,
        )
    if status == 404:
        raise ProviderPermanentError(
            "The configured AI model was not found. Check the model name settings.",
            code="provider_model",
            detail=detail,
        )
    raise ProviderPermanentError("The AI provider rejected the request.", detail=detail)


async def post_json(
    client: httpx.AsyncClient, url: str, *, provider: str, **kwargs: Any
) -> dict[str, Any]:
    try:
        response = await client.post(url, **kwargs)
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError("The AI provider did not respond in time.", detail=repr(exc)) from exc
    except httpx.TransportError as exc:
        raise ProviderTransientError("Could not reach the AI provider.", detail=repr(exc)) from exc
    raise_for_provider_status(response, provider)
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderTransientError(
            "The AI provider returned an unreadable response.", detail=response.text[:500]
        ) from exc


def parse_model_json(text: str, provider: str) -> dict[str, Any]:
    """Parse JSON from a model; tolerate accidental ```json fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        cleaned = cleaned[4:] if cleaned.lower().startswith("json") else cleaned
    try:
        value = json.loads(cleaned)
    except ValueError as exc:
        # Malformed structured output is usually a one-off; let the retry policy handle it.
        raise ProviderTransientError(
            "The AI model returned malformed output.", detail=f"{provider}: {text[:500]}"
        ) from exc
    if not isinstance(value, dict):
        raise ProviderTransientError("The AI model returned malformed output.", detail=f"{provider}: {text[:500]}")
    return value

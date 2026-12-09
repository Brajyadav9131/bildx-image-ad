"""Builds the configured provider. The only place that reads API keys."""

from __future__ import annotations

import logging

from app.config import Settings
from app.providers.base import AIProvider
from app.providers.cloudflare import CloudflareProvider
from app.providers.fake import FakeProvider
from app.providers.gemini import GeminiProvider
from app.providers.openai import OpenAIProvider

log = logging.getLogger(__name__)


class ProviderConfigError(RuntimeError):
    pass


def build_provider(settings: Settings) -> AIProvider:
    provider = settings.resolved_provider
    # httpx timeout is a safety net slightly above the pipeline's per-call deadline.
    http_timeout = max(settings.text_call_timeout_s, settings.image_call_timeout_s) + 5

    if provider == "gemini":
        if not settings.gemini_api_key or not settings.gemini_api_key.get_secret_value():
            raise ProviderConfigError("AI_PROVIDER=gemini requires GEMINI_API_KEY to be set.")
        return GeminiProvider(
            api_key=settings.gemini_api_key.get_secret_value(),
            text_model=settings.gemini_text_model,
            image_model=settings.gemini_image_model,
            base_url=settings.gemini_base_url,
            timeout_s=http_timeout,
        )
    if provider == "openai":
        if not settings.openai_api_key or not settings.openai_api_key.get_secret_value():
            raise ProviderConfigError("AI_PROVIDER=openai requires OPENAI_API_KEY to be set.")
        return OpenAIProvider(
            api_key=settings.openai_api_key.get_secret_value(),
            text_model=settings.openai_text_model,
            image_model=settings.openai_image_model,
            image_quality=settings.openai_image_quality,
            base_url=settings.openai_base_url,
            timeout_s=http_timeout,
        )
    if provider == "cloudflare":
        if (
            not settings.cloudflare_account_id
            or not settings.cloudflare_account_id.strip()
            or not settings.cloudflare_api_token
            or not settings.cloudflare_api_token.get_secret_value()
        ):
            raise ProviderConfigError(
                "AI_PROVIDER=cloudflare requires CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN to be set."
            )
        return CloudflareProvider(
            account_id=settings.cloudflare_account_id,
            api_token=settings.cloudflare_api_token.get_secret_value(),
            text_model=settings.cloudflare_text_model,
            image_model=settings.cloudflare_image_model,
            base_url=settings.cloudflare_base_url,
            timeout_s=http_timeout,
        )
    log.warning(
        "No AI provider key configured - running in DEMO MODE with the fake provider. "
        "Outputs are placeholders, not AI generations. Set GEMINI_API_KEY, OPENAI_API_KEY, or CLOUDFLARE_API_TOKEN for real results."
    )
    return FakeProvider(text_latency_s=settings.fake_text_latency_s, image_latency_s=settings.fake_image_latency_s)

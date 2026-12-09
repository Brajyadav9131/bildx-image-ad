"""Shared fixtures. No test ever talks to a real model provider or the internet."""

from __future__ import annotations

import asyncio
import hashlib
import io
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager
from PIL import Image, ImageDraw

from app.config import Settings
from app.core.errors import ImageFetchTransientError, ImageValidationError
from app.main import create_app
from app.providers.fake import FakeProvider
from app.services.image_fetch import FetchedImage

ROAM = {
    "image_url": "https://img.test/roam-front.png",
    "product_name": "ROAM Lock 750",
    "product_description": "A 750 ml insulated steel tumbler with a locking sip lid.",
    "target_audience": "Commuters, gym users and day hikers",
    "key_benefits": ["Up to 12 hours cold", "Carry loop", "Locking lid"],
    "tone": "Adventurous and practical",
}


def make_product_png(size=(420, 640), color=(84, 112, 80)) -> bytes:
    """A small synthetic 'tumbler' photo: grey backdrop, green body, black lid."""
    img = Image.new("RGB", size, (214, 208, 200))
    d = ImageDraw.Draw(img)
    w, h = size
    d.rounded_rectangle([w * 0.3, h * 0.25, w * 0.7, h * 0.92], radius=24, fill=color)
    d.rounded_rectangle([w * 0.3, h * 0.12, w * 0.7, h * 0.26], radius=12, fill=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


PRODUCT_PNG = make_product_png()


class StubFetcher:
    """Stands in for SafeImageFetcher in pipeline/API tests (the real one is tested separately)."""

    def __init__(self) -> None:
        self.calls = 0

    async def fetch(self, url: str) -> FetchedImage:
        self.calls += 1
        await asyncio.sleep(0)
        if "unreachable" in url:
            raise ImageFetchTransientError("Could not connect to the image server. Check the URL or try again.")
        if "not-an-image" in url:
            raise ImageValidationError("This URL points to a web page, not an image.", code="not_an_image")
        if "too-big" in url:
            raise ImageValidationError("The image is larger than the 10 MB limit.", code="image_too_large")
        return FetchedImage(
            data=PRODUCT_PNG, mime="image/png", format="PNG", width=420, height=640,
            sha256=hashlib.sha256(PRODUCT_PNG).hexdigest(), final_url=url,
        )

    async def aclose(self) -> None:
        return None


def make_settings(tmp_path, **overrides: Any) -> Settings:
    base = dict(
        ai_provider="fake",
        data_dir=tmp_path,
        worker_concurrency=4,
        max_concurrent_provider_calls=2,
        max_active_jobs=50,
        provider_max_attempts=3,
        retry_base_delay_s=0.01,
        retry_max_delay_s=0.05,
        text_call_timeout_s=2.0,
        image_call_timeout_s=2.0,
        qa_call_timeout_s=2.0,
        image_fetch_attempts=2,
    )
    base.update(overrides)
    return Settings(**base)


@asynccontextmanager
async def running_app(tmp_path, *, provider=None, fetcher=None, **overrides):
    settings = make_settings(tmp_path, **overrides)
    provider = provider or FakeProvider(text_latency_s=0.02, image_latency_s=0.05)
    fetcher = fetcher or StubFetcher()
    app = create_app(settings, provider=provider, fetcher=fetcher)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.app = app  # type: ignore[attr-defined]
            client.provider = provider  # type: ignore[attr-defined]
            client.fetcher = fetcher  # type: ignore[attr-defined]
            yield client


async def wait_terminal(client: httpx.AsyncClient, gen_id: str, timeout: float = 15.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    seen: list[str] = []
    while loop.time() < deadline:
        r = await client.get(f"/api/generations/{gen_id}")
        assert r.status_code == 200
        body = r.json()
        if not seen or seen[-1] != body["status"]:
            seen.append(body["status"])
        if body["status"] in ("completed", "failed"):
            # Durable history from the API (not just what polling happened to catch).
            body["_seen_statuses"] = [e["status"] for e in body["events"]]
            return body
        await asyncio.sleep(0.01)
    raise AssertionError(f"generation {gen_id} did not finish; statuses seen: {seen}")


def payload(**overrides) -> dict:
    data = {**ROAM, **overrides}
    return data


@pytest.fixture(autouse=True)
def _no_real_provider_credentials(monkeypatch):
    """Belt and braces: even if a real .env is loaded into the container, tests can't use it."""
    for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "AI_PROVIDER"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def product_png() -> bytes:
    return PRODUCT_PNG

"""Fake provider: deterministic, free, offline.

Used by automated tests, the concurrent load demo and "demo mode" (no API key
configured). Its outputs are clearly labelled as non-AI by the composer and UI.

It is also *instrumented*: it records how many calls are in flight at once, so
tests and the load demo can measure (not just claim) bounded concurrency.

Scenario directives
-------------------
Put one of these tokens in the product name or description to simulate
provider behaviour (only the fake provider understands them):

    fake:fail-permanent        every call fails with a permanent error
    fake:fail-transient-once   first copy call fails transiently, then succeeds
    fake:fail-transient-always every call fails transiently (exhausts retries)
    fake:timeout-once          first image call hangs past the timeout, then succeeds
    fake:timeout-always        every image call hangs past the timeout
    fake:ungrounded-once       first copy invents claims (exercises repair loop)
"""

from __future__ import annotations

import asyncio
import colorsys
import hashlib
import io
import json
import re
from collections import Counter
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from app.core.errors import ProviderPermanentError, ProviderTransientError
from app.core.models import AspectRatio
from app.providers.base import ImageInput, Turn

_DIRECTIVE = re.compile(r"fake:([a-z-]+)")
_CANVAS = {
    AspectRatio.portrait: (1024, 1280),
    AspectRatio.square: (1024, 1024),
    AspectRatio.story: (864, 1536),
}


def _words(text: str, limit: int) -> str:
    return " ".join(text.split()[:limit]).rstrip(",;:")


class FakeProvider:
    name = "fake"
    text_model = "fake-copywriter-v1"
    image_model = "fake-scene-v1"
    is_fake = True

    def __init__(self, *, text_latency_s: float = 0.4, image_latency_s: float = 1.2):
        self.text_latency_s = text_latency_s
        self.image_latency_s = image_latency_s
        self.in_flight = 0
        self.peak_in_flight = 0
        self.calls: Counter[str] = Counter()
        self._seen: Counter[str] = Counter()
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        return None

    def reset_metrics(self) -> None:
        self.in_flight = 0
        self.peak_in_flight = 0
        self.calls.clear()

    # ------------------------------------------------------------- utilities
    async def _enter(self, kind: str) -> None:
        async with self._lock:
            self.in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
            self.calls[kind] += 1

    async def _exit(self) -> None:
        async with self._lock:
            self.in_flight -= 1

    def _first_time(self, key: str) -> bool:
        self._seen[key] += 1
        return self._seen[key] == 1

    @staticmethod
    def _directives(text: str) -> set[str]:
        return set(_DIRECTIVE.findall(text))

    def _apply_failure_directives(self, directives: set[str], key: str, kind: str) -> None:
        if "fail-permanent" in directives:
            raise ProviderPermanentError("The AI provider rejected the request.", detail=f"fake permanent ({kind})")
        if "fail-transient-always" in directives:
            raise ProviderTransientError("The AI provider is busy or temporarily unavailable.", detail="fake transient")
        if "fail-transient-once" in directives and kind == "text" and self._first_time(f"transient:{key}"):
            raise ProviderTransientError("The AI provider is busy or temporarily unavailable.", detail="fake transient once")

    @staticmethod
    def _context_from_turns(turns: list[Turn]) -> dict[str, Any]:
        first = turns[0].text
        match = re.search(r"<product_context>\s*(.*?)\s*</product_context>", first, re.S)
        return json.loads(match.group(1)) if match else {}

    # ------------------------------------------------------------- interface
    async def generate_json(self, *, system: str, turns: list[Turn], schema: dict, purpose: str) -> dict[str, Any]:
        await self._enter("text")
        try:
            ctx = self._context_from_turns(turns)
            blob = f"{ctx.get('product_name', '')} {ctx.get('product_description', '')}"
            key = hashlib.sha1(blob.encode()).hexdigest()
            directives = self._directives(blob)
            await asyncio.sleep(self.text_latency_s)
            self._apply_failure_directives(directives, key, "text")

            is_repair = len(turns) > 1
            if "ungrounded-once" in directives and not is_repair:
                return self._ungrounded_copy(ctx)
            return self._grounded_copy(ctx)
        finally:
            await self._exit()

    async def generate_image(self, *, prompt: str, reference: ImageInput, aspect_ratio: AspectRatio) -> bytes:
        await self._enter("image")
        try:
            directives = self._directives(prompt)
            key = hashlib.sha1(prompt.encode()).hexdigest()
            if "timeout-always" in directives or ("timeout-once" in directives and self._first_time(f"timeout:{key}")):
                await asyncio.sleep(3600)  # cancelled by the pipeline's provider timeout
            await asyncio.sleep(self.image_latency_s)
            self._apply_failure_directives(directives, key, "image")
            return await asyncio.to_thread(self._render_scene, reference.data, aspect_ratio)
        finally:
            await self._exit()

    async def review_images(self, *, system: str, images: list[ImageInput], schema: dict) -> dict[str, Any]:
        await self._enter("review")
        try:
            await asyncio.sleep(self.text_latency_s / 2)
            # The fake scene re-uses the original product pixels, so the product is preserved.
            return {"same_product": True, "unwanted_text": False, "copy_area_clear": True, "issues": []}
        finally:
            await self._exit()

    # ------------------------------------------------------------- content
    @staticmethod
    def _grounded_copy(ctx: dict[str, Any]) -> dict[str, Any]:
        name = re.sub(r"fake:[a-z-]+", "", ctx.get("product_name", "")).strip() or "This product"
        benefits = [b for b in ctx.get("key_benefits", []) if b] or [name]
        brand = name.split()[0]
        lead = benefits[0].rstrip(".")
        headline = f"{lead}. Ready to go." if len(lead.split()) <= 5 else _words(lead, 8)
        audience = ctx.get("target_audience", "")
        supporting = _words(f"{name} with {benefits[1].lower() if len(benefits) > 1 else 'a clean design'}, for {audience.lower()}.", 20)
        if not supporting.endswith("."):
            supporting += "."
        claims = [{"text": benefits[0], "source": benefits[0]}]
        if len(benefits) > 1:
            claims.append({"text": benefits[1].lower(), "source": benefits[1]})
        return {
            "headline": headline,
            "supporting_text": supporting,
            "cta": _words(f"Explore {brand}", 4),
            "visual_direction": "Clean studio scene with soft daylight",
            "scene_description": "A calm studio set with soft daylight and a neutral backdrop.",
            "typeface_style": "bold_sans",
            "claims": claims,
            "rationale": "Demo provider: deterministic template copy built only from the supplied facts.",
        }

    @staticmethod
    def _ungrounded_copy(ctx: dict[str, Any]) -> dict[str, Any]:
        copy = FakeProvider._grounded_copy(ctx)
        copy["headline"] = "Award-winning cold for 24 hours"
        copy["supporting_text"] = "Now 20% off. Certified leakproof and loved by thousands of customers."
        copy["claims"] = [{"text": "24 hours", "source": "keeps drinks cold for 24 hours"}]
        return copy

    @staticmethod
    def _render_scene(reference: bytes, aspect_ratio: AspectRatio) -> bytes:
        """A procedural studio 'scene' for demo mode: a lit seamless backdrop tinted from the
        product, a floor plane, and the reference photo placed right-of-centre - the same
        composition the real scene prompt asks for, so demo output shows the real layout."""
        width, height = _CANVAS[aspect_ratio]
        with Image.open(io.BytesIO(reference)) as src:
            product = ImageOps.exif_transpose(src).convert("RGB")
        avg = product.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
        h, _l, s = colorsys.rgb_to_hls(*(c / 255 for c in avg))
        wall_hi = colorsys.hls_to_rgb(h, 0.90, min(s, 0.22))
        wall_lo = colorsys.hls_to_rgb(h, 0.74, min(s, 0.28))
        floor = colorsys.hls_to_rgb(h, 0.66, min(s, 0.24))

        # Backdrop: radial light falling off from the upper right; floor below the horizon.
        horizon = int(height * 0.82)
        yy, xx = height - 1, width - 1
        wall = Image.radial_gradient("L").resize((width * 2, height * 2))
        wall = wall.crop((int(width * 0.35), int(height * 0.55), int(width * 1.35), int(height * 1.55)))
        canvas = Image.composite(
            Image.new("RGB", (width, height), tuple(int(c * 255) for c in wall_lo)),
            Image.new("RGB", (width, height), tuple(int(c * 255) for c in wall_hi)),
            wall.resize((width, height)),
        )
        draw = ImageDraw.Draw(canvas)
        for y in range(horizon, height):
            t = (y - horizon) / max(1, yy - horizon)
            shade = tuple(int(255 * c * (1 - 0.12 * t)) for c in floor)
            draw.line([(0, y), (xx, y)], fill=shade)

        target_h = int(height * 0.5)
        scale = target_h / product.height
        product = product.resize((max(1, int(product.width * scale)), target_h), Image.Resampling.LANCZOS)
        if product.width > int(width * 0.52):  # very wide references: cap the width instead
            scale = int(width * 0.52) / product.width
            product = product.resize((int(width * 0.52), max(1, int(product.height * scale))), Image.Resampling.LANCZOS)
        mask = Image.new("L", product.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, product.width, product.height], radius=28, fill=255)
        x = min(width - product.width - int(width * 0.06), int(width * 0.68) - product.width // 2)
        y = horizon + int(height * 0.04) - product.height

        shadow = Image.new("L", canvas.size, 0)
        ImageDraw.Draw(shadow).ellipse(
            [x - 10, y + product.height - 18, x + product.width + 40, y + product.height + 34], fill=120
        )
        ImageDraw.Draw(shadow).rounded_rectangle(
            [x + 18, y + 26, x + product.width + 18, y + product.height + 10], radius=32, fill=60
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(26))
        canvas.paste(Image.new("RGB", canvas.size, (0, 0, 0)), (0, 0), shadow)
        canvas.paste(product, (x, y), mask)

        out = io.BytesIO()
        canvas.save(out, format="PNG")
        return out.getvalue()

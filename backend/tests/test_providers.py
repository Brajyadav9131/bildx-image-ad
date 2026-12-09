"""Real provider adapters, exercised against mocked HTTP (no network, no credits)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.core.errors import ProviderPermanentError, ProviderTimeoutError, ProviderTransientError
from app.core.models import AspectRatio
from app.prompts.creative_copy import COPY_JSON_SCHEMA
from app.prompts.image_scene import QA_JSON_SCHEMA
from app.providers.base import ImageInput, Turn
from app.providers.cloudflare import CloudflareProvider
from app.providers.gemini import GeminiProvider, to_gemini_schema
from app.providers.openai import OpenAIProvider
from tests.conftest import PRODUCT_PNG

COPY = {"headline": "Lock it. Loop it. Go.", "supporting_text": "x", "cta": "Explore ROAM",
        "visual_direction": "v", "scene_description": "s", "typeface_style": "bold_sans",
        "claims": [], "rationale": "r"}
REF = ImageInput(PRODUCT_PNG, "image/png")


def gemini(handler) -> GeminiProvider:
    return GeminiProvider(api_key="test-key", text_model="t", image_model="i",
                          base_url="https://gemini.test/v1beta", timeout_s=5, transport=httpx.MockTransport(handler))


def openai(handler) -> OpenAIProvider:
    return OpenAIProvider(api_key="test-key", text_model="t", image_model="i", image_quality="high",
                          base_url="https://openai.test/v1", timeout_s=5, transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------ Gemini
async def test_gemini_json_request_and_parse():
    captured = {}

    def handler(request: httpx.Request):
        captured["url"] = str(request.url)
        captured["key"] = request.headers["x-goog-api-key"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(COPY)}]},
                                                         "finishReason": "STOP"}]})

    out = await gemini(handler).generate_json(system="sys", turns=[Turn("user", "hi")], schema=COPY_JSON_SCHEMA,
                                              purpose="ad_copy")
    assert out["headline"] == COPY["headline"]
    assert captured["url"] == "https://gemini.test/v1beta/models/t:generateContent"
    assert captured["key"] == "test-key"
    gc = captured["body"]["generationConfig"]
    assert gc["responseMimeType"] == "application/json"
    assert gc["responseSchema"]["type"] == "OBJECT"
    assert "additionalProperties" not in json.dumps(gc["responseSchema"])


async def test_gemini_image_returns_inline_data_and_sends_reference():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PRODUCT_PNG).decode()}}]}}]})

    data = await gemini(handler).generate_image(prompt="p", reference=REF, aspect_ratio=AspectRatio.portrait)
    assert data == PRODUCT_PNG
    parts = captured["body"]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert captured["body"]["generationConfig"]["imageConfig"]["aspectRatio"] == "4:5"


async def test_gemini_text_only_image_reply_is_transient():
    def handler(request):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "I can't"}]}}]})

    with pytest.raises(ProviderTransientError):
        await gemini(handler).generate_image(prompt="p", reference=REF, aspect_ratio=AspectRatio.square)


async def test_gemini_safety_block_is_permanent():
    def handler(request):
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    with pytest.raises(ProviderPermanentError):
        await gemini(handler).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")


def test_gemini_schema_conversion():
    converted = to_gemini_schema(COPY_JSON_SCHEMA)
    assert converted["properties"]["claims"]["items"]["type"] == "OBJECT"


async def test_gemini_3_sets_thinking_config_and_output_budget():
    captured = {}

    def handler(request: httpx.Request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"thought": True, "text": "thinking..."},
            {"text": json.dumps(COPY)},
        ]}, "finishReason": "STOP"}]})

    p = GeminiProvider(
        api_key="test-key", text_model="gemini-3.5-flash", image_model="gemini-3.1-flash-image",
        base_url="https://gemini.test/v1beta", timeout_s=5, transport=httpx.MockTransport(handler),
    )
    out = await p.generate_json(system="sys", turns=[Turn("user", "hi")], schema=COPY_JSON_SCHEMA, purpose="ad_copy")
    assert out["headline"] == COPY["headline"]
    gc = captured["body"]["generationConfig"]
    assert gc["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert gc["maxOutputTokens"] == 4096
    assert "temperature" not in gc


# ------------------------------------------------------------------ OpenAI
async def test_openai_json_uses_strict_schema():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(COPY)}}]})

    out = await openai(handler).generate_json(system="sys", turns=[Turn("user", "hi")], schema=COPY_JSON_SCHEMA,
                                              purpose="ad_copy")
    assert out["cta"] == "Explore ROAM"
    rf = captured["body"]["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    assert captured["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert captured["auth"] == "Bearer test-key"


async def test_openai_image_edit_multipart():
    captured = {}

    def handler(request):
        captured["ctype"] = request.headers["content-type"]
        captured["body"] = request.content
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PRODUCT_PNG).decode()}]})

    data = await openai(handler).generate_image(prompt="scene", reference=REF, aspect_ratio=AspectRatio.story)
    assert data == PRODUCT_PNG
    assert captured["ctype"].startswith("multipart/form-data")
    assert b'name="input_fidelity"' in captured["body"] and b"1024x1536" in captured["body"]


async def test_openai_refusal_is_permanent():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "refusal": "no"}}]})

    with pytest.raises(ProviderPermanentError):
        await openai(handler).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")


# --------------------------------------------------------- classification
@pytest.mark.parametrize(
    "status,body,expected,code",
    [
        (429, {"error": {"message": "rate limit"}}, ProviderTransientError, "provider_unavailable"),
        (503, {"error": "overloaded"}, ProviderTransientError, "provider_unavailable"),
        (500, {}, ProviderTransientError, "provider_unavailable"),
        (429, {"error": {"code": "insufficient_quota"}}, ProviderPermanentError, "provider_quota"),
        (403, {"error": {"message": "The Gemini API free tier is not available for this project. "
                                    "Please set up billing"}}, ProviderPermanentError, "provider_billing"),
        (401, {"error": "bad key"}, ProviderPermanentError, "provider_auth"),
        (400, {"error": {"code": "moderation_blocked"}}, ProviderPermanentError, "provider_policy"),
        (400, {"error": "bad request"}, ProviderPermanentError, "provider_rejected"),
        (404, {"error": "no such model"}, ProviderPermanentError, "provider_model"),
    ],
)
async def test_http_errors_are_classified(status, body, expected, code):
    def handler(request):
        return httpx.Response(status, json=body, headers={"retry-after": "3"})

    with pytest.raises(expected) as exc:
        await openai(handler).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")
    assert exc.value.code == code
    # Provider bodies never leak into the user-facing message.
    assert "bad key" not in exc.value.user_message and "overloaded" not in exc.value.user_message


async def test_network_timeout_is_provider_timeout():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderTimeoutError):
        await gemini(handler).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")


async def test_malformed_model_json_is_transient():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "{not json"}}]})

    with pytest.raises(ProviderTransientError):
        await openai(handler).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")


# -------------------------------------------------------------- Cloudflare
def cloudflare(handler) -> CloudflareProvider:
    return CloudflareProvider(
        account_id="acct-test",
        api_token="cf-token",
        text_model="@cf/meta/llama-4-scout-17b-16e-instruct",
        image_model="@cf/black-forest-labs/flux-2-dev",
        base_url="https://cloudflare.test/client/v4",
        timeout_s=5,
        transport=httpx.MockTransport(handler),
    )


async def test_cloudflare_json_and_vision_qa():
    captured = []

    def handler(request: httpx.Request):
        captured.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(
            200,
            json={"success": True, "result": {"choices": [{"message": {"content": json.dumps(COPY)}}]}},
        )

    out = await cloudflare(handler).generate_json(
        system="sys", turns=[Turn("user", "hi")], schema=COPY_JSON_SCHEMA, purpose="ad_copy"
    )
    assert out["headline"] == COPY["headline"]
    url, auth, body = captured[0]
    assert url.endswith("/accounts/acct-test/ai/run/@cf/meta/llama-4-scout-17b-16e-instruct")
    assert auth == "Bearer cf-token"
    assert body["response_format"]["type"] == "json_schema"

    def qa_handler(request: httpx.Request):
        captured.append(("qa", json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"same_product": True, "unwanted_text": False, "copy_area_clear": True, "issues": []}
                                )
                            }
                        }
                    ]
                },
            },
        )

    qa = await cloudflare(qa_handler).review_images(system="qa", images=[REF, REF], schema=QA_JSON_SCHEMA)
    assert qa["same_product"] is True
    qa_parts = captured[1][1]["messages"][1]["content"]
    assert sum(1 for p in qa_parts if p.get("type") == "image_url") == 2


async def test_cloudflare_flux2_multipart_and_error_classification():
    captured = {}

    def handler(request: httpx.Request):
        captured["ctype"] = request.headers["content-type"]
        captured["body"] = request.content
        return httpx.Response(200, json={"success": True, "result": {"image": base64.b64encode(PRODUCT_PNG).decode()}})

    img = await cloudflare(handler).generate_image(prompt="Place the attached reference image", reference=REF, aspect_ratio=AspectRatio.portrait)
    assert img == PRODUCT_PNG
    assert captured["ctype"].startswith("multipart/form-data")
    assert b'name="input_image_0"' in captured["body"]
    assert b"image 0" in captured["body"]
    assert b"896" in captured["body"] and b"1120" in captured["body"]

    with pytest.raises(ProviderPermanentError) as exc:
        await cloudflare(
            lambda _r: httpx.Response(400, json={"success": False, "errors": [{"code": 3030, "message": "flagged"}]})
        ).generate_image(prompt="x", reference=REF, aspect_ratio=AspectRatio.square)
    assert exc.value.code == "provider_policy"

    with pytest.raises(ProviderPermanentError) as exc_q:
        await cloudflare(
            lambda _r: httpx.Response(429, json={"success": False, "errors": [{"message": "Daily free allocation neurons exhausted"}]})
        ).generate_json(system="s", turns=[Turn("user", "x")], schema={}, purpose="x")
    assert exc_q.value.code == "provider_quota"

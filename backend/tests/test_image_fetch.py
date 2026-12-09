"""SafeImageFetcher: SSRF defences, timeouts, size limits, content checks.

Uses httpx.MockTransport and an injected DNS resolver, so nothing leaves the machine.
"""

from __future__ import annotations

import socket

import httpx
import pytest

from app.core.errors import ImageFetchTransientError, ImageValidationError
from app.services.image_fetch import SafeImageFetcher
from tests.conftest import PRODUCT_PNG, make_settings

PUBLIC_IP = "93.184.216.34"
DNS = {
    "img.test": [PUBLIC_IP],
    "cdn.test": [PUBLIC_IP],
    "evil.test": ["10.1.2.3"],
    "rebind.test": [PUBLIC_IP, "127.0.0.1"],
    "metadata.test": ["169.254.169.254"],
    "v6.test": ["::1"],
}


async def resolver(host: str, port: int) -> list[str]:
    if host not in DNS:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return DNS[host]


def fetcher_for(tmp_path, handler, **overrides) -> SafeImageFetcher:
    return SafeImageFetcher(
        make_settings(tmp_path, **overrides), resolver=resolver, transport=httpx.MockTransport(handler)
    )


def png_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PRODUCT_PNG, headers={"content-type": "image/png"})


async def test_valid_image_is_fetched_via_pinned_ip_with_original_host(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        seen["sni"] = request.extensions.get("sni_hostname")
        return png_response(request)

    f = fetcher_for(tmp_path, handler)
    img = await f.fetch("https://img.test/p.png")
    assert img.format == "PNG" and img.width == 420 and img.height == 640
    assert seen["url"].startswith(f"https://{PUBLIC_IP}/")  # connected to the vetted IP
    assert seen["host"] == "img.test"
    assert seen["sni"] == "img.test"  # TLS still verifies the real hostname
    await f.aclose()


@pytest.mark.parametrize("host", ["evil.test", "rebind.test", "metadata.test", "v6.test"])
async def test_hosts_resolving_to_private_addresses_are_blocked(tmp_path, host):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return png_response(request)

    f = fetcher_for(tmp_path, handler)
    with pytest.raises(ImageValidationError) as exc:
        await f.fetch(f"https://{host}/p.png")
    assert exc.value.code == "unsafe_url"
    assert not called  # never connected


async def test_redirect_to_private_address_is_blocked(tmp_path):
    def handler(request):
        if request.headers["host"] == "img.test":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
        return png_response(request)

    f = fetcher_for(tmp_path, handler)
    with pytest.raises(ImageValidationError) as exc:
        await f.fetch("https://img.test/p.png")
    assert exc.value.code == "unsafe_url"


async def test_safe_redirect_is_followed_and_revalidated(tmp_path):
    def handler(request):
        if request.headers["host"] == "img.test":
            return httpx.Response(301, headers={"location": "https://cdn.test/real.png"})
        return png_response(request)

    img = await fetcher_for(tmp_path, handler).fetch("https://img.test/p.png")
    assert img.final_url == "https://cdn.test/real.png"


async def test_redirect_loop_is_bounded(tmp_path):
    def handler(request):
        return httpx.Response(302, headers={"location": "https://img.test/again.png"})

    with pytest.raises(ImageValidationError, match="redirects too many times"):
        await fetcher_for(tmp_path, handler).fetch("https://img.test/p.png")


async def test_unknown_host_is_a_clear_permanent_error(tmp_path):
    with pytest.raises(ImageValidationError, match="could not be found"):
        await fetcher_for(tmp_path, png_response).fetch("https://nope.test/p.png")


async def test_unreachable_host_is_transient(tmp_path):
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ImageFetchTransientError):
        await fetcher_for(tmp_path, handler).fetch("https://img.test/p.png")


async def test_read_timeout_is_transient(tmp_path):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ImageFetchTransientError, match="too long"):
        await fetcher_for(tmp_path, handler).fetch("https://img.test/p.png")


async def test_overall_deadline_applies_to_slow_streams(tmp_path):
    import asyncio

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield PRODUCT_PNG[:100]
            await asyncio.sleep(5)
            yield PRODUCT_PNG[100:]

    def handler(request):
        return httpx.Response(200, stream=SlowStream(), headers={"content-type": "image/png"})

    f = fetcher_for(tmp_path, handler, image_fetch_total_timeout_s=0.3)
    with pytest.raises(ImageFetchTransientError):
        await f.fetch("https://img.test/p.png")


async def test_html_page_is_rejected_as_non_image(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b"<html>shop</html>", headers={"content-type": "text/html; charset=utf-8"})

    with pytest.raises(ImageValidationError) as exc:
        await fetcher_for(tmp_path, handler).fetch("https://img.test/product-page")
    assert exc.value.code == "not_an_image"
    assert "web page" in exc.value.user_message


async def test_svg_is_rejected(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b"<svg/>", headers={"content-type": "image/svg+xml"})

    with pytest.raises(ImageValidationError) as exc:
        await fetcher_for(tmp_path, handler).fetch("https://img.test/a.svg")
    assert exc.value.code == "unsupported_image"


async def test_mislabelled_bytes_are_rejected(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b"definitely not a png", headers={"content-type": "image/png"})

    with pytest.raises(ImageValidationError) as exc:
        await fetcher_for(tmp_path, handler).fetch("https://img.test/fake.png")
    assert exc.value.code == "not_an_image"


async def test_octet_stream_is_sniffed(tmp_path):
    def handler(request):
        return httpx.Response(200, content=PRODUCT_PNG, headers={"content-type": "application/octet-stream"})

    img = await fetcher_for(tmp_path, handler).fetch("https://img.test/blob")
    assert img.mime == "image/png"


async def test_oversized_by_content_length_is_rejected_before_download(tmp_path):
    def handler(request):
        return httpx.Response(
            200, content=PRODUCT_PNG, headers={"content-type": "image/png", "content-length": str(50 * 1024 * 1024)}
        )

    with pytest.raises(ImageValidationError) as exc:
        await fetcher_for(tmp_path, handler).fetch("https://img.test/huge.png")
    assert exc.value.code == "image_too_large"


async def test_oversized_stream_without_content_length_is_cut_off(tmp_path):
    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(1000):
                yield b"\0" * 64 * 1024

    def handler(request):
        return httpx.Response(200, stream=Endless(), headers={"content-type": "image/png"})

    f = fetcher_for(tmp_path, handler, image_max_bytes=256 * 1024)
    with pytest.raises(ImageValidationError) as exc:
        await f.fetch("https://img.test/stream.png")
    assert exc.value.code == "image_too_large"


@pytest.mark.parametrize("status,error", [(404, ImageValidationError), (403, ImageValidationError),
                                          (503, ImageFetchTransientError), (429, ImageFetchTransientError)])
async def test_http_status_classification(tmp_path, status, error):
    with pytest.raises(error):
        await fetcher_for(tmp_path, lambda r: httpx.Response(status)).fetch("https://img.test/p.png")


async def test_preview_endpoint_uses_same_validation(tmp_path):
    from tests.conftest import running_app

    def handler(request):
        return httpx.Response(200, content=b"<html/>", headers={"content-type": "text/html"})

    real = fetcher_for(tmp_path, handler)
    async with running_app(tmp_path, fetcher=real) as client:
        r = await client.get("/api/source-image", params={"url": "https://img.test/page"})
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "not_an_image"
        r = await client.get("/api/source-image", params={"url": "http://127.0.0.1/x.png"})
        assert r.status_code == 422

    async with running_app(tmp_path, fetcher=fetcher_for(tmp_path, png_response)) as client:
        r = await client.get("/api/source-image", params={"url": "https://img.test/p.png"})
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-image-width"] == "420"
        assert r.headers["x-content-type-options"] == "nosniff"

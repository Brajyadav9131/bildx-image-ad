"""Safe remote image download.

Defences (each one is covered by tests/test_image_fetch.py):

1. Scheme/port/credential/host-name checks on every URL, including redirect hops.
2. DNS is resolved by us; *every* resolved address must be globally routable
   (no loopback, RFC1918, link-local/cloud-metadata, CGNAT, multicast, reserved).
3. The connection is pinned to the vetted IP (Host header + TLS SNI keep the
   original name, so certificates are still verified). This closes the DNS
   rebinding gap between "check" and "connect".
4. Redirects are followed manually (max N) and re-validated hop by hop.
5. Connect/read timeouts plus an overall deadline.
6. Content-Length pre-check and a hard streaming byte cap.
7. Content-Type must be an allowed raster type (or sniffable), and the bytes
   must actually decode as JPEG/PNG/WebP within a pixel budget (decompression bombs).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from PIL import Image, UnidentifiedImageError

from app.config import Settings
from app.core.errors import ImageFetchTransientError, ImageValidationError
from app.core.models import is_public_ip, validate_public_url_syntax

log = logging.getLogger(__name__)

Resolver = Callable[[str, int], Awaitable[list[str]]]

ALLOWED_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
_ALLOWED_CT = {"image/jpeg", "image/jpg", "image/pjpeg", "image/png", "image/webp"}
_SNIFFABLE_CT = {"", "application/octet-stream", "binary/octet-stream"}
_REDIRECTS = {301, 302, 303, 307, 308}


@dataclass(frozen=True)
class FetchedImage:
    data: bytes
    mime: str
    format: str
    width: int
    height: int
    sha256: str
    final_url: str

    @property
    def extension(self) -> str:
        return {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[self.format]


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in seen:
            seen.append(ip)
    return seen


class SafeImageFetcher:
    def __init__(
        self,
        settings: Settings,
        *,
        resolver: Resolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._s = settings
        self._resolver = resolver or system_resolver
        self._client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(
                connect=settings.image_fetch_connect_timeout_s,
                read=settings.image_fetch_read_timeout_s,
                write=settings.image_fetch_read_timeout_s,
                pool=settings.image_fetch_connect_timeout_s,
            ),
            headers={
                "User-Agent": "BildxAdStudio/1.0 (product image fetcher)",
                "Accept": "image/webp,image/png,image/jpeg;q=0.9,image/*;q=0.5",
            },
            trust_env=False,  # never route through an env-configured proxy
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, url: str) -> FetchedImage:
        try:
            async with asyncio.timeout(self._s.image_fetch_total_timeout_s):
                return await self._fetch(url)
        except TimeoutError as exc:
            raise ImageFetchTransientError(
                "The image server took too long to respond.", detail=f"timeout fetching {url}"
            ) from exc

    async def _fetch(self, url: str) -> FetchedImage:
        current = url
        for _hop in range(self._s.image_max_redirects + 1):
            response_or_location = await self._request_once(current)
            if isinstance(response_or_location, str):
                current = response_or_location
                continue
            return response_or_location
        raise ImageValidationError("The image URL redirects too many times.")

    async def _resolve_vetted(self, host: str, port: int) -> str:
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            ips = [str(literal)]
        else:
            try:
                ips = await self._resolver(host, port)
            except socket.gaierror as exc:
                if exc.errno == socket.EAI_AGAIN:
                    raise ImageFetchTransientError(
                        "Could not look up the image host right now.", detail=str(exc)
                    ) from exc
                raise ImageValidationError(
                    "The image host name could not be found. Check the URL.", detail=str(exc)
                ) from exc
        if not ips:
            raise ImageValidationError("The image host name could not be found. Check the URL.")
        for ip in ips:
            if not is_public_ip(ip):
                raise ImageValidationError(
                    "The image URL points to a private or internal network address, which is not allowed.",
                    code="unsafe_url",
                    detail=f"{host} -> {ip}",
                )
        return ips[0]

    async def _request_once(self, url: str) -> FetchedImage | str:
        try:
            validate_public_url_syntax(url)
        except ValueError as exc:
            raise ImageValidationError(str(exc), code="unsafe_url") from exc

        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = await self._resolve_vetted(host, port)

        ip_host = f"[{ip}]" if ":" in ip else ip
        netloc = ip_host if parts.port is None else f"{ip_host}:{parts.port}"
        pinned_url = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        host_header = host if parts.port is None else f"{host}:{parts.port}"
        extensions = {"sni_hostname": host} if parts.scheme == "https" else {}

        try:
            request = self._client.build_request(
                "GET", pinned_url, headers={"Host": host_header}, extensions=extensions
            )
            response = await self._client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise ImageFetchTransientError(
                "The image server took too long to respond.", detail=repr(exc)
            ) from exc
        except httpx.TransportError as exc:
            raise ImageFetchTransientError(
                "Could not connect to the image server. Check the URL or try again.", detail=repr(exc)
            ) from exc

        try:
            if response.status_code in _REDIRECTS:
                location = response.headers.get("location")
                if not location:
                    raise ImageValidationError("The image URL returned a redirect without a target.")
                return urljoin(url, location)
            self._check_status(response.status_code)
            mime = self._check_content_type(response.headers.get("content-type", ""))
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self._s.image_max_bytes:
                raise ImageValidationError(self._too_large_message(), code="image_too_large")
            data = await self._read_capped(response)
        except httpx.TimeoutException as exc:
            raise ImageFetchTransientError("The image download timed out.", detail=repr(exc)) from exc
        except httpx.TransportError as exc:
            raise ImageFetchTransientError("The image download was interrupted.", detail=repr(exc)) from exc
        finally:
            await response.aclose()

        return await asyncio.to_thread(self._decode, data, mime, url)

    @staticmethod
    def _check_status(status: int) -> None:
        if status == 200:
            return
        if status == 429 or status >= 500:
            raise ImageFetchTransientError(
                f"The image server is temporarily unavailable (HTTP {status}).", detail=f"HTTP {status}"
            )
        if status in (401, 403):
            raise ImageValidationError(
                f"The image server refused access (HTTP {status}). Use a publicly accessible image URL."
            )
        if status in (404, 410):
            raise ImageValidationError(f"No image was found at this URL (HTTP {status}).", code="image_not_found")
        raise ImageValidationError(f"The image URL returned an unexpected response (HTTP {status}).")

    @staticmethod
    def _check_content_type(header: str) -> str:
        mime = header.split(";", 1)[0].strip().lower()
        if mime in _ALLOWED_CT or mime in _SNIFFABLE_CT:
            return mime
        if mime.startswith("text/html"):
            raise ImageValidationError(
                "This URL points to a web page, not an image. Right-click the product image and copy the image address.",
                code="not_an_image",
            )
        if mime.startswith("image/"):
            raise ImageValidationError(
                f"Unsupported image type ({mime}). Use a JPEG, PNG or WebP image.", code="unsupported_image"
            )
        raise ImageValidationError(f"The URL did not return an image (got {mime}).", code="not_an_image")

    def _too_large_message(self) -> str:
        return f"The image is larger than the {self._s.image_max_bytes // (1024 * 1024)} MB limit."

    async def _read_capped(self, response: httpx.Response) -> bytes:
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > self._s.image_max_bytes:
                raise ImageValidationError(self._too_large_message(), code="image_too_large")
        return bytes(buf)

    def _decode(self, data: bytes, declared_mime: str, url: str) -> FetchedImage:
        if not data:
            raise ImageValidationError("The image URL returned an empty response.", code="not_an_image")
        try:
            with Image.open(io.BytesIO(data)) as probe:
                fmt = probe.format or ""
                width, height = probe.size
                if width * height > self._s.image_max_pixels:
                    raise ImageValidationError("The image dimensions are too large.", code="image_too_large")
                probe.verify()  # structural check without full decode
            with Image.open(io.BytesIO(data)) as img:
                img.load()  # full decode catches truncated files
        except ImageValidationError:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
            raise ImageValidationError(
                "The file at this URL could not be read as an image.", code="not_an_image", detail=repr(exc)
            ) from exc
        if fmt not in ALLOWED_FORMATS:
            raise ImageValidationError(
                f"Unsupported image format ({fmt or 'unknown'}). Use a JPEG, PNG or WebP image.",
                code="unsupported_image",
            )
        if min(width, height) < 64:
            raise ImageValidationError("The image is too small to use in an ad (min 64 px).")
        return FetchedImage(
            data=data,
            mime=ALLOWED_FORMATS[fmt],
            format=fmt,
            width=width,
            height=height,
            sha256=hashlib.sha256(data).hexdigest(),
            final_url=url,
        )

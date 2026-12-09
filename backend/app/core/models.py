"""Domain models shared by the API, pipeline, providers and persistence."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import unicodedata
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁦-⁩]")


def clean_text(value: str) -> str:
    """Normalise user-supplied text: NFC, strip control/bidi characters, collapse spaces."""
    value = unicodedata.normalize("NFC", value)
    value = _CONTROL_CHARS.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip()


CleanStr = Annotated[str, AfterValidator(clean_text)]


def is_public_ip(ip: str) -> bool:
    """True only for globally routable, non-multicast, non-unspecified IPv4/IPv6 addresses."""
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast and not addr.is_unspecified


def validate_public_url_syntax(url: str) -> str:
    """Cheap, synchronous URL checks done at submission time.

    DNS-based checks (private IP ranges, rebinding) happen in the fetcher,
    because they must be re-done for every redirect hop anyway.
    """
    url = url.strip()
    if len(url) > 2048:
        raise ValueError("URL is too long (max 2048 characters).")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// image URLs are supported.")
    if not parts.hostname:
        raise ValueError("The URL has no host name.")
    if parts.username or parts.password:
        raise ValueError("URLs containing credentials are not allowed.")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("The URL has an invalid port.") from exc
    if port not in (None, 80, 443):
        raise ValueError("Only standard web ports (80/443) are allowed for image URLs.")
    host = parts.hostname.lower().rstrip(".")
    if "%" in host:
        raise ValueError("Local or internal hosts are not allowed.")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Local or internal hosts are not allowed.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_public_ip(host):
            raise ValueError("Private, loopback and reserved IP addresses are not allowed.")
    return url


PublicUrl = Annotated[str, AfterValidator(validate_public_url_syntax)]


class AspectRatio(str, Enum):
    portrait = "4:5"
    square = "1:1"
    story = "9:16"


class ProductContext(BaseModel):
    """Everything the marketer types in. Treated strictly as *data* by prompts."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    image_url: PublicUrl
    product_name: CleanStr = Field(min_length=1, max_length=80)
    product_description: CleanStr = Field(min_length=1, max_length=600)
    target_audience: CleanStr = Field(min_length=1, max_length=200)
    key_benefits: list[CleanStr] = Field(min_length=1, max_length=6)
    tone: CleanStr = Field(min_length=1, max_length=80)
    aspect_ratio: AspectRatio = AspectRatio.portrait

    @field_validator("key_benefits")
    @classmethod
    def _benefits(cls, value: list[str]) -> list[str]:
        cleaned = [b for b in value if b]
        if not cleaned:
            raise ValueError("Add at least one key benefit.")
        for b in cleaned:
            if len(b) > 120:
                raise ValueError("Each key benefit must be 120 characters or fewer.")
        # De-duplicate case-insensitively while keeping order.
        seen: set[str] = set()
        unique = []
        for b in cleaned:
            if b.lower() not in seen:
                seen.add(b.lower())
                unique.append(b)
        return unique

    @field_validator("product_name", "product_description", "target_audience", "tone")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("This field is required.")
        return value

    def fingerprint(self) -> str:
        """Stable hash of the request, used to detect Idempotency-Key reuse."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()

    def facts_corpus(self) -> str:
        """All factual text the copy is allowed to draw from."""
        return " \n".join(
            [self.product_name, self.product_description, self.target_audience, *self.key_benefits]
        )


class GenerationStatus(str, Enum):
    pending = "pending"
    processing = "processing"
    retrying = "retrying"
    completed = "completed"
    failed = "failed"

    @property
    def is_terminal(self) -> bool:
        return self in (GenerationStatus.completed, GenerationStatus.failed)


ACTIVE_STATUSES = (GenerationStatus.pending, GenerationStatus.processing, GenerationStatus.retrying)


class Stage(str, Enum):
    queued = "queued"
    fetching_image = "fetching_image"
    writing_copy = "writing_copy"
    checking_facts = "checking_facts"
    generating_scene = "generating_scene"
    reviewing_image = "reviewing_image"
    composing = "composing"
    done = "done"


TypefaceStyle = Literal["bold_sans", "heavy_display", "elegant_serif"]


class Claim(BaseModel):
    text: str = Field(description="The phrase used in the copy that states a product fact.")
    source: str = Field(description="The verbatim fact from the product context that supports it.")


class CreativeCopy(BaseModel):
    """Structured output of the copywriting model (validated before use)."""

    model_config = ConfigDict(extra="ignore")

    headline: str = Field(min_length=1, max_length=80)
    supporting_text: str = Field(min_length=1, max_length=200)
    cta: str = Field(min_length=1, max_length=40)
    visual_direction: str = Field(min_length=1, max_length=160)
    scene_description: str = Field(min_length=1, max_length=900)
    typeface_style: TypefaceStyle = "bold_sans"
    claims: list[Claim] = Field(default_factory=list, max_length=10)
    rationale: str = Field(default="", max_length=600)

    @field_validator("headline", "supporting_text", "cta", "visual_direction", "scene_description", "rationale")
    @classmethod
    def _clean(cls, value: str) -> str:
        return clean_text(value)


class QAResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    same_product: bool
    unwanted_text: bool
    copy_area_clear: bool = True
    issues: list[str] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.same_product and not self.unwanted_text


class ErrorInfo(BaseModel):
    code: str
    message: str
    retryable: bool = False


class Generation(BaseModel):
    """A persisted generation job."""

    id: str
    idempotency_key: str | None = None
    request_fingerprint: str
    status: GenerationStatus
    stage: Stage
    input: ProductContext
    attempts: int = 0  # provider attempts across all stages (observability)
    manual_retries: int = 0
    error: ErrorInfo | None = None
    copy_: CreativeCopy | None = Field(default=None, alias="copy")
    output_path: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    next_retry_at: datetime | None = None

    model_config = ConfigDict(populate_by_name=True)

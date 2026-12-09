"""Application settings, read from environment variables (see .env.example).

Nothing in here is ever returned verbatim by the API: `/api/health` exposes only
the provider *mode* and model names, never keys or limits that would help abuse.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["auto", "gemini", "openai", "cloudflare", "fake"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # --- Provider selection -------------------------------------------------
    # "auto" picks gemini if GEMINI_API_KEY is set, else openai if OPENAI_API_KEY
    # is set, else the clearly-labelled fake (demo) provider.
    ai_provider: ProviderName = "auto"

    gemini_api_key: SecretStr | None = None
    gemini_text_model: str = "gemini-3.5-flash"
    gemini_image_model: str = "gemini-3.1-flash-image"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    openai_api_key: SecretStr | None = None
    openai_text_model: str = "gpt-4.1-mini"
    openai_image_model: str = "gpt-image-1"
    openai_image_quality: Literal["low", "medium", "high", "auto"] = "high"
    openai_base_url: str = "https://api.openai.com/v1"

    cloudflare_account_id: str | None = None
    cloudflare_api_token: SecretStr | None = None
    cloudflare_text_model: str = "@cf/meta/llama-4-scout-17b-16e-instruct"
    cloudflare_image_model: str = "@cf/black-forest-labs/flux-2-dev"
    cloudflare_base_url: str = "https://api.cloudflare.com/client/v4"

    # Fake provider latency (seconds) - used by demo mode, tests and the load demo.
    fake_text_latency_s: float = 0.4
    fake_image_latency_s: float = 1.2

    # --- Concurrency & capacity --------------------------------------------
    # Jobs processed at the same time (worker tasks).
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    # Hard cap on simultaneous outbound provider calls across ALL jobs.
    max_concurrent_provider_calls: int = Field(default=2, ge=1, le=64)
    # Admission control: max non-terminal (pending/processing/retrying) jobs.
    # Submissions beyond this get HTTP 429 + Retry-After instead of queueing forever.
    max_active_jobs: int = Field(default=20, ge=1, le=10_000)

    # --- Timeouts & retries -------------------------------------------------
    text_call_timeout_s: float = Field(default=45.0, gt=0)
    image_call_timeout_s: float = Field(default=120.0, gt=0)
    qa_call_timeout_s: float = Field(default=45.0, gt=0)
    provider_max_attempts: int = Field(default=3, ge=1, le=10)
    retry_base_delay_s: float = Field(default=1.0, ge=0)
    retry_max_delay_s: float = Field(default=8.0, ge=0)
    # Hard ceiling for one generation end to end (all stages, retries and repairs).
    job_timeout_s: float = Field(default=600.0, gt=0)
    # How many times the model may repair copy that failed grounding validation.
    copy_repair_attempts: int = Field(default=2, ge=0, le=5)
    # Vision QA: compare generated scene with the source product; regenerate on fail.
    image_qa_enabled: bool = True
    image_qa_max_regenerations: int = Field(default=1, ge=0, le=3)

    # --- Remote image fetching ---------------------------------------------
    image_fetch_connect_timeout_s: float = 5.0
    image_fetch_read_timeout_s: float = 10.0
    image_fetch_total_timeout_s: float = 20.0
    image_max_bytes: int = 10 * 1024 * 1024
    image_max_pixels: int = 40_000_000
    image_max_redirects: int = 3
    image_fetch_attempts: int = Field(default=2, ge=1, le=5)

    # --- Storage ------------------------------------------------------------
    data_dir: Path = Path("./data")

    # --- HTTP ---------------------------------------------------------------
    cors_origins: str = "http://localhost:8080,http://localhost:5173"

    @model_validator(mode="after")
    def _check_delays(self) -> "Settings":
        if self.retry_max_delay_s < self.retry_base_delay_s:
            raise ValueError("RETRY_MAX_DELAY_S must be >= RETRY_BASE_DELAY_S")
        return self

    @property
    def resolved_provider(self) -> Literal["gemini", "openai", "cloudflare", "fake"]:
        if self.ai_provider != "auto":
            return self.ai_provider
        if self.gemini_api_key and self.gemini_api_key.get_secret_value():
            return "gemini"
        if self.openai_api_key and self.openai_api_key.get_secret_value():
            return "openai"
        if (
            self.cloudflare_account_id
            and self.cloudflare_account_id.strip()
            and self.cloudflare_api_token
            and self.cloudflare_api_token.get_secret_value()
        ):
            return "cloudflare"
        return "fake"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "generations.sqlite3"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

    @property
    def sources_dir(self) -> Path:
        return self.data_dir / "sources"


@lru_cache
def get_settings() -> Settings:
    return Settings()

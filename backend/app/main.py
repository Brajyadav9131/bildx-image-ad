"""FastAPI application factory and dependency wiring."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image

from app.api.errors import install_error_handlers
from app.api.routes import router
from app.config import Settings, get_settings
from app.providers.base import AIProvider
from app.providers.factory import build_provider
from app.services.image_fetch import SafeImageFetcher
from app.services.jobs import JobService
from app.services.pipeline import GenerationPipeline
from app.services.provider_gate import ProviderGate, RetryPolicy
from app.storage.files import FileStore
from app.storage.repository import GenerationRepository

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@dataclass
class Container:
    settings: Settings
    repo: GenerationRepository
    files: FileStore
    provider: AIProvider
    gate: ProviderGate
    fetcher: SafeImageFetcher
    pipeline: GenerationPipeline
    jobs: JobService


def build_container(
    settings: Settings,
    *,
    provider: AIProvider | None = None,
    fetcher: SafeImageFetcher | None = None,
) -> Container:
    repo = GenerationRepository(settings.db_path)
    files = FileStore(settings.outputs_dir, settings.sources_dir)
    provider = provider or build_provider(settings)
    gate = ProviderGate(
        max_concurrent=settings.max_concurrent_provider_calls,
        policy=RetryPolicy(settings.provider_max_attempts, settings.retry_base_delay_s, settings.retry_max_delay_s),
    )
    fetcher = fetcher or SafeImageFetcher(settings)
    pipeline = GenerationPipeline(
        settings=settings, repo=repo, files=files, provider=provider, gate=gate, fetcher=fetcher
    )
    jobs = JobService(settings=settings, repo=repo, pipeline=pipeline)
    return Container(settings, repo, files, provider, gate, fetcher, pipeline, jobs)


def create_app(
    settings: Settings | None = None,
    *,
    provider: AIProvider | None = None,
    fetcher: SafeImageFetcher | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    container = build_container(settings, provider=provider, fetcher=fetcher)
    Image.MAX_IMAGE_PIXELS = settings.image_max_pixels

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        container.files.ensure_dirs()
        await container.repo.open()
        await container.jobs.start()
        log.info(
            "ready: provider=%s workers=%d provider_concurrency=%d capacity=%d",
            container.provider.name, settings.worker_concurrency,
            settings.max_concurrent_provider_calls, settings.max_active_jobs,
        )
        try:
            yield
        finally:
            await container.jobs.stop()
            await container.fetcher.aclose()
            await container.provider.aclose()
            await container.repo.close()

    app = FastAPI(
        title="Bildx Ad Studio API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.container = container
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Idempotency-Key"],
        expose_headers=["Location", "Retry-After", "Idempotent-Replayed", "X-Image-Width", "X-Image-Height", "X-Image-Bytes"],
    )
    install_error_handlers(app)
    app.include_router(router)
    return app


def app_factory() -> FastAPI:  # uvicorn --factory entrypoint
    return create_app()

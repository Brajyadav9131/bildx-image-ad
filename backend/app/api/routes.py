"""HTTP routes. Deliberately thin: validation via Pydantic, work via services."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from app.api.errors import api_error
from app.api.schemas import GenerationOut, HealthOut
from app.core.errors import (
    CapacityExceededError,
    GenerationError,
    IdempotencyConflictError,
    InvalidStateError,
    TransientError,
)
from app.core.models import GenerationStatus, ProductContext, validate_public_url_syntax
from app.services.jobs import IDEMPOTENCY_KEY_RE

router = APIRouter(prefix="/api")

_IMAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


def _container(request: Request):
    return request.app.state.container


def _out(gen) -> dict:
    return GenerationOut.from_domain(gen).to_json()


@router.get("/health", response_model=HealthOut)
async def health(request: Request) -> HealthOut:
    provider = _container(request).provider
    return HealthOut(
        status="ok",
        mode="demo" if provider.is_fake else "live",
        provider=provider.name,
        text_model=provider.text_model,
        image_model=provider.image_model,
    )


@router.get("/stats")
async def stats(request: Request) -> dict:
    """Operational metrics (queue depth, provider concurrency). Used by the load demo."""
    c = _container(request)
    counts = await c.repo.count_by_status()
    active = counts["pending"] + counts["processing"] + counts["retrying"]
    return {
        "jobs": {**counts, "active": active, "capacity": c.settings.max_active_jobs},
        "workers": {"total": c.settings.worker_concurrency, "busy": c.jobs.busy_workers, "queued": c.jobs.queued},
        "provider_calls": {
            "limit": c.gate.max_concurrent,
            "in_flight": c.gate.in_flight,
            "peak_in_flight": c.gate.peak_in_flight,
            "waiting": c.gate.waiting,
            "started_total": c.gate.calls_started,
            "timeouts_total": c.gate.timeouts,
        },
    }


@router.get("/source-image")
async def source_image(request: Request, url: str = Query(min_length=1, max_length=2048)) -> Response:
    """Fetch and validate a product image exactly as the generator will, for the UI preview."""
    try:
        validate_public_url_syntax(url)
    except ValueError as exc:
        return api_error(422, "invalid_image_url", str(exc))
    try:
        image = await _container(request).fetcher.fetch(url)
    except TransientError as err:
        return api_error(502, err.code, err.user_message)
    except GenerationError as err:
        return api_error(422, err.code, err.user_message)
    return Response(
        content=image.data,
        media_type=image.mime,
        headers={
            **_IMAGE_HEADERS,
            "Cache-Control": "private, max-age=300",
            "X-Image-Width": str(image.width),
            "X-Image-Height": str(image.height),
            "X-Image-Bytes": str(len(image.data)),
        },
    )


@router.post("/generations", status_code=202)
async def create_generation(
    request: Request,
    body: ProductContext,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> Response:
    if idempotency_key is not None and not IDEMPOTENCY_KEY_RE.match(idempotency_key):
        return api_error(
            422, "invalid_idempotency_key", "Idempotency-Key must be 8-128 characters: letters, digits, - _ : ."
        )
    try:
        gen, created = await _container(request).jobs.submit(body, idempotency_key)
    except CapacityExceededError as exc:
        return api_error(
            429,
            "capacity_exceeded",
            "The studio is at capacity right now. Please try again shortly.",
            headers={"Retry-After": str(exc.retry_after_s)},
            extra={"retry_after_seconds": exc.retry_after_s},
        )
    except IdempotencyConflictError:
        return api_error(
            409,
            "idempotency_key_reused",
            "This Idempotency-Key was already used for a different request.",
        )
    headers = {"Location": f"/api/generations/{gen.id}"}
    if not created:
        headers["Idempotent-Replayed"] = "true"
    return JSONResponse(_out(gen), status_code=202 if created else 200, headers=headers)


@router.get("/generations")
async def list_generations(request: Request, limit: int = Query(default=20, ge=1, le=100)) -> dict:
    gens = await _container(request).repo.list_recent(limit)
    return {"items": [_out(g) for g in gens]}


@router.get("/generations/{generation_id}")
async def get_generation(request: Request, generation_id: str) -> Response:
    repo = _container(request).repo
    gen = await repo.get(generation_id)
    if gen is None:
        return api_error(404, "not_found", "Generation not found.")
    events = await repo.list_events(generation_id)
    return JSONResponse(GenerationOut.from_domain(gen, events).to_json())


@router.post("/generations/{generation_id}/retry", status_code=202)
async def retry_generation(request: Request, generation_id: str) -> Response:
    try:
        gen = await _container(request).jobs.retry(generation_id)
    except KeyError:
        return api_error(404, "not_found", "Generation not found.")
    except InvalidStateError as exc:
        return api_error(409, "invalid_state", exc.message)
    except CapacityExceededError as exc:
        return api_error(
            429, "capacity_exceeded", "The studio is at capacity right now. Please try again shortly.",
            headers={"Retry-After": str(exc.retry_after_s)}, extra={"retry_after_seconds": exc.retry_after_s},
        )
    return JSONResponse(_out(gen), status_code=202)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "ad"


@router.get("/generations/{generation_id}/image")
async def get_generation_image(request: Request, generation_id: str, download: bool = False) -> Response:
    c = _container(request)
    gen = await c.repo.get(generation_id)
    if gen is None:
        return api_error(404, "not_found", "Generation not found.")
    if gen.status != GenerationStatus.completed or not gen.output_path:
        return api_error(409, "not_ready", "This ad is not ready yet.")
    path = c.files.output_path(generation_id)
    if not Path(path).is_file():
        return api_error(410, "output_missing", "The generated image is no longer available. Retry to regenerate.")
    filename = f"{_slug(gen.input.product_name)}-ad-{generation_id[-6:]}.png"
    return FileResponse(
        path,
        media_type="image/png",
        filename=filename if download else None,
        content_disposition_type="attachment" if download else "inline",
        headers={**_IMAGE_HEADERS, "Cache-Control": "private, max-age=31536000, immutable"},
    )

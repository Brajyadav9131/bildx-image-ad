"""Uniform, leak-free error responses.

Every error body has the shape {"error": {"code", "message", ...}}. Validation
errors list field-level messages but never echo submitted values; unexpected
exceptions return a generic message (the traceback goes to the server log).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)

_FRIENDLY_FIELDS = {
    "image_url": "Product image URL",
    "product_name": "Product name",
    "product_description": "Description",
    "target_audience": "Target audience",
    "key_benefits": "Key benefits",
    "tone": "Tone",
    "aspect_ratio": "Format",
}


def api_error(
    status: int,
    code: str,
    message: str,
    *,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, **(extra or {})}}
    return JSONResponse(body, status_code=status, headers=headers)


def _field_message(err: dict) -> dict:
    loc = [str(p) for p in err.get("loc", []) if p not in ("body", "query", "header", "path")]
    field = loc[0] if loc else "request"
    msg = err.get("msg", "Invalid value")
    msg = msg.removeprefix("Value error, ")
    ctx = err.get("ctx") or {}
    if err.get("type") == "string_too_long" and "max_length" in ctx:
        msg = f"Must be {ctx['max_length']} characters or fewer."
    elif err.get("type") in ("string_too_short", "too_short") and ctx.get("min_length") in (1, None):
        msg = "This field is required."
    elif err.get("type") == "too_long" and "max_length" in ctx:
        msg = f"Use at most {ctx['max_length']} items."
    elif err.get("type") == "missing":
        msg = "This field is required."
    elif err.get("type") == "extra_forbidden":
        msg = "Unknown field."
    return {"field": ".".join(loc) or field, "label": _FRIENDLY_FIELDS.get(field, field), "message": msg}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [_field_message(e) for e in exc.errors()]
        return api_error(422, "validation_error", "Some fields need attention.", extra={"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return api_error(exc.status_code, "http_error", message)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return api_error(500, "internal_error", "Unexpected server error. Please try again.")

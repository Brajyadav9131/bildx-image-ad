"""Public API contract (response models). Requests use core.models.ProductContext."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.core.models import Claim, ErrorInfo, Generation, GenerationStatus, ProductContext, Stage

STAGE_LABELS = {
    Stage.queued: "Waiting in queue",
    Stage.fetching_image: "Fetching product image",
    Stage.writing_copy: "Writing ad copy",
    Stage.checking_facts: "Fact-checking copy",
    Stage.generating_scene: "Generating scene",
    Stage.reviewing_image: "Checking product fidelity",
    Stage.composing: "Setting typography",
    Stage.done: "Done",
}


class CopyOut(BaseModel):
    headline: str
    supporting_text: str
    cta: str
    visual_direction: str
    rationale: str
    typeface_style: str
    claims: list[Claim]


class GenerationOut(BaseModel):
    id: str
    status: GenerationStatus
    stage: Stage
    stage_label: str
    input: ProductContext
    copy_: CopyOut | None = None
    error: ErrorInfo | None = None
    attempts: int
    manual_retries: int
    next_retry_at: datetime | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    image_url: str | None
    download_url: str | None
    metadata: dict[str, Any]
    events: list[dict[str, Any]] = []

    model_config = {"populate_by_name": True}

    @classmethod
    def from_domain(cls, gen: Generation, events: list[dict[str, Any]] | None = None) -> "GenerationOut":
        ready = gen.status == GenerationStatus.completed and gen.output_path
        copy = gen.copy_
        return cls(
            id=gen.id,
            status=gen.status,
            stage=gen.stage,
            stage_label=STAGE_LABELS[gen.stage],
            input=gen.input,
            copy_=CopyOut(
                headline=copy.headline,
                supporting_text=copy.supporting_text,
                cta=copy.cta,
                visual_direction=copy.visual_direction,
                rationale=copy.rationale,
                typeface_style=copy.typeface_style,
                claims=copy.claims,
            ) if copy else None,
            error=gen.error,
            attempts=gen.attempts,
            manual_retries=gen.manual_retries,
            next_retry_at=gen.next_retry_at,
            created_at=gen.created_at,
            updated_at=gen.updated_at,
            started_at=gen.started_at,
            completed_at=gen.completed_at,
            image_url=f"/api/generations/{gen.id}/image" if ready else None,
            download_url=f"/api/generations/{gen.id}/image?download=1" if ready else None,
            metadata=gen.metadata,
            events=events or [],
        )

    def to_json(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["copy"] = data.pop("copy_")
        return data


class GenerationList(BaseModel):
    items: list[dict[str, Any]]


class HealthOut(BaseModel):
    status: str
    mode: str
    provider: str
    text_model: str
    image_model: str

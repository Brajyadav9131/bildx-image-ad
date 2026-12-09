"""One generation, end to end.

    fetch image -> write copy -> fact-check (repair loop) -> generate scene
      -> vision QA (bounded regeneration) -> compose typography -> store

Each stage updates the job's `stage` so the UI can show real progress. All
failures are converted to a user-safe ErrorInfo; nothing here can crash a worker
or affect another job.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

from pydantic import ValidationError

from app.config import Settings
from app.core.errors import GenerationError, GroundingError, ProviderTransientError, TransientError
from app.core.models import (
    CreativeCopy,
    ErrorInfo,
    Generation,
    GenerationStatus,
    ProductContext,
    QAResult,
    Stage,
)
from app.prompts import creative_copy as copy_prompt
from app.prompts import image_scene as scene_prompt
from app.providers.base import AIProvider, ImageInput, Turn
from app.services.composer import compose_ad, downscale_png, extract_accent, normalize_reference, select_chips
from app.services.grounding import validate_copy
from app.services.image_fetch import FetchedImage, SafeImageFetcher
from app.services.provider_gate import ProviderGate, RetryPolicy, call_with_retry
from app.storage.files import FileStore
from app.storage.repository import GenerationRepository, utcnow

log = logging.getLogger(__name__)


class GenerationPipeline:
    def __init__(
        self,
        *,
        settings: Settings,
        repo: GenerationRepository,
        files: FileStore,
        provider: AIProvider,
        gate: ProviderGate,
        fetcher: SafeImageFetcher,
    ):
        self.s = settings
        self.repo = repo
        self.files = files
        self.provider = provider
        self.gate = gate
        self.fetcher = fetcher

    # ------------------------------------------------------------------ helpers
    def base_metadata(self, ctx: ProductContext) -> dict[str, Any]:
        return {
            "provider": self.provider.name,
            "demo": self.provider.is_fake,
            "text_model": self.provider.text_model,
            "image_model": self.provider.image_model,
            "prompt_versions": {
                "copy": copy_prompt.COPY_PROMPT_VERSION,
                "scene": scene_prompt.SCENE_PROMPT_VERSION,
                "qa": scene_prompt.QA_PROMPT_VERSION if self.s.image_qa_enabled else None,
            },
            "source_url": ctx.image_url,
            "aspect_ratio": ctx.aspect_ratio.value,
        }

    async def _stage(self, gen_id: str, stage: Stage) -> None:
        await self.repo.update(gen_id, stage=stage, status=GenerationStatus.processing, next_retry_at=None)

    def _hooks(self, gen_id: str, stage: Stage):
        async def on_attempt(attempt: int) -> None:
            gen = await self.repo.get(gen_id)
            await self.repo.update(
                gen_id,
                attempts=(gen.attempts if gen else 0) + 1,
                status=GenerationStatus.processing,
                stage=stage,
                next_retry_at=None,
            )

        async def on_retry(attempt: int, err: TransientError, delay: float) -> None:
            await self.repo.update(
                gen_id,
                status=GenerationStatus.retrying,
                next_retry_at=utcnow() + timedelta(seconds=delay),
                error=ErrorInfo(
                    code=err.code,
                    message=f"{err.user_message} Retrying automatically (attempt {attempt + 1} of "
                    f"{self.gate.policy.max_attempts}).",
                    retryable=True,
                ),
            )

        return on_attempt, on_retry

    async def _provider_call(self, gen_id: str, stage: Stage, fn, *, timeout_s: float, label: str):
        on_attempt, on_retry = self._hooks(gen_id, stage)
        return await self.gate.call(fn, timeout_s=timeout_s, label=label, on_attempt=on_attempt, on_retry=on_retry)

    # -------------------------------------------------------------------- run
    async def run(self, gen_id: str) -> None:
        gen = await self.repo.get(gen_id)
        if gen is None or gen.status.is_terminal:
            return
        started = time.perf_counter()
        timings: dict[str, float] = {}
        meta = {**gen.metadata, **self.base_metadata(gen.input)}
        await self.repo.update(
            gen_id,
            status=GenerationStatus.processing,
            stage=Stage.fetching_image,
            started_at=utcnow(),
            error=None,
            metadata=meta,
        )
        try:
            async with asyncio.timeout(self.s.job_timeout_s):
                await self._run_stages(gen, meta, timings)
        except TimeoutError:
            log.warning("generation %s exceeded the %.0fs job deadline", gen_id, self.s.job_timeout_s)
            await self._fail(
                gen_id,
                ErrorInfo(code="job_timeout", message="This ad took too long to create. Please retry.", retryable=True),
                meta, timings, started,
            )
        except asyncio.CancelledError:
            # Shutdown: leave the job active; startup recovery re-queues it.
            raise
        except GenerationError as err:
            log.warning("generation %s failed: %s (%s)", gen_id, err.code, err.detail or err.user_message)
            await self._fail(gen_id, ErrorInfo(code=err.code, message=err.user_message, retryable=err.retryable),
                             meta, timings, started)
        except Exception:  # noqa: BLE001 - last-resort isolation; details go to logs only
            log.exception("generation %s crashed", gen_id)
            await self._fail(
                gen_id,
                ErrorInfo(code="internal_error", message="Something went wrong while creating this ad. Please retry."),
                meta, timings, started,
            )

    async def _fail(self, gen_id, error: ErrorInfo, meta, timings, started) -> None:
        meta = {**meta, "timings_s": {**timings, "total": round(time.perf_counter() - started, 3)}}
        await self.repo.update(
            gen_id,
            status=GenerationStatus.failed,
            error=error,
            completed_at=utcnow(),
            next_retry_at=None,
            metadata=meta,
        )

    async def _timed(self, timings: dict, name: str, coro):
        t0 = time.perf_counter()
        try:
            return await coro
        finally:
            timings[name] = round(time.perf_counter() - t0, 3)

    async def _run_stages(self, gen: Generation, meta: dict, timings: dict) -> None:
        gen_id, ctx = gen.id, gen.input
        started = time.perf_counter()

        # 1. Source image ---------------------------------------------------
        source = await self._timed(timings, "fetch_image", self._fetch_source(gen_id, ctx))
        reference_png = await asyncio.to_thread(normalize_reference, source.data)
        reference = ImageInput(data=reference_png, mime="image/png")
        accent = await asyncio.to_thread(extract_accent, source.data)
        meta["source"] = {
            "url": ctx.image_url,
            "final_url": source.final_url,
            "mime": source.mime,
            "width": source.width,
            "height": source.height,
            "bytes": len(source.data),
            "sha256": source.sha256,
        }
        await self.files.save_source(gen_id, source.data, source.extension)
        await self.repo.update(gen_id, metadata=meta)

        # 2-3. Copy + grounding --------------------------------------------
        copy, grounding, repairs = await self._timed(timings, "copy", self._write_grounded_copy(gen_id, ctx))
        meta["grounding"] = grounding
        meta["copy_repairs"] = repairs
        await self.repo.update(gen_id, copy=copy, metadata=meta)

        # 4-5. Scene + QA ----------------------------------------------------
        scene, qa_log, prompt_used = await self._timed(
            timings, "scene", self._generate_checked_scene(gen_id, ctx, copy, reference)
        )
        meta["scene_prompt"] = prompt_used
        meta["qa"] = qa_log

        # 6. Composition (CPU-bound -> thread) ------------------------------
        await self._stage(gen_id, Stage.composing)
        t0 = time.perf_counter()
        # Benefit chips are verbatim key_benefits the copy has not already said, so they
        # add information without adding any unchecked claim.
        chips = select_chips(ctx.key_benefits, f"{copy.headline} {copy.supporting_text} {copy.cta}")
        eyebrow = ctx.product_name
        if self.provider.is_fake:
            import re
            eyebrow = re.sub(r"fake:[a-z-]+", "", eyebrow).strip() or ctx.product_name
        png, report = await asyncio.to_thread(
            compose_ad,
            scene,
            copy,
            ctx.aspect_ratio,
            accent,
            eyebrow=eyebrow,
            chips=chips,
            demo_label=self.provider.is_fake,
        )
        timings["compose"] = round(time.perf_counter() - t0, 3)
        path = await self.files.save_output(gen_id, png)
        meta["composition"] = report.to_dict()
        meta["output"] = {"format": "png", "bytes": len(png), "width": report.width, "height": report.height}
        timings["total"] = round(time.perf_counter() - started, 3)
        meta["timings_s"] = timings
        meta["completed_at"] = utcnow().isoformat()

        await self.repo.update(
            gen_id,
            status=GenerationStatus.completed,
            stage=Stage.done,
            output_path=str(path),
            error=None,
            completed_at=utcnow(),
            metadata=meta,
        )

    # ------------------------------------------------------------------ stages
    async def _fetch_source(self, gen_id: str, ctx: ProductContext) -> FetchedImage:
        policy = RetryPolicy(self.s.image_fetch_attempts, self.s.retry_base_delay_s, self.s.retry_max_delay_s)

        async def on_retry(attempt: int, err: TransientError, delay: float) -> None:
            await self.repo.update(
                gen_id,
                status=GenerationStatus.retrying,
                next_retry_at=utcnow() + timedelta(seconds=delay),
                error=ErrorInfo(code=err.code, message=f"{err.user_message} Retrying automatically.", retryable=True),
            )

        async def on_attempt(attempt: int) -> None:
            if attempt > 1:
                await self._stage(gen_id, Stage.fetching_image)

        return await call_with_retry(
            lambda: self.fetcher.fetch(ctx.image_url), policy=policy, on_attempt=on_attempt, on_retry=on_retry
        )

    async def _write_grounded_copy(self, gen_id: str, ctx: ProductContext) -> tuple[CreativeCopy, dict, int]:
        turns = [Turn("user", copy_prompt.build_user_message(ctx))]
        history: list[dict] = []
        for round_no in range(self.s.copy_repair_attempts + 1):
            await self._stage(gen_id, Stage.writing_copy)
            raw = await self._provider_call(
                gen_id,
                Stage.writing_copy,
                lambda: self.provider.generate_json(
                    system=copy_prompt.SYSTEM_PROMPT, turns=list(turns), schema=copy_prompt.COPY_JSON_SCHEMA,
                    purpose="ad_copy",
                ),
                timeout_s=self.s.text_call_timeout_s,
                label="copy",
            )
            await self._stage(gen_id, Stage.checking_facts)
            try:
                copy = CreativeCopy.model_validate(raw)
            except ValidationError as exc:
                violations = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
                history.append({"round": round_no, "passed": False, "violations": violations})
                turns += [Turn("assistant", _safe_json(raw)), Turn("user", copy_prompt.build_repair_message(violations))]
                continue
            report = validate_copy(copy, ctx)
            history.append({"round": round_no, "passed": report.passed, "violations": report.violations,
                            "headline": copy.headline})
            if report.passed:
                return copy, {**report.to_dict(), "history": history}, round_no
            turns += [Turn("assistant", copy.model_dump_json()), Turn("user", copy_prompt.build_repair_message(report.violations))]

        last = history[-1]["violations"] if history else []
        raise GroundingError(
            "The AI could not write copy that sticks to the product facts. "
            "Try simplifying the description or benefits, then retry.",
            detail=f"grounding failed after repairs: {last}",
        )

    async def _generate_checked_scene(
        self, gen_id: str, ctx: ProductContext, copy: CreativeCopy, reference: ImageInput
    ) -> tuple[bytes, dict, str]:
        qa_log: dict[str, Any] = {"enabled": self.s.image_qa_enabled, "rounds": []}
        strict = False
        prompt = ""
        scene = b""
        for round_no in range(self.s.image_qa_max_regenerations + 1):
            prompt = scene_prompt.build_scene_prompt(ctx, copy, strict_fidelity=strict)
            await self._stage(gen_id, Stage.generating_scene)

            async def make_scene(p: str = prompt) -> bytes:
                data = await self.provider.generate_image(prompt=p, reference=reference,
                                                          aspect_ratio=ctx.aspect_ratio)
                await asyncio.to_thread(_assert_decodable, data)  # inside the retry loop
                return data

            scene = await self._provider_call(
                gen_id, Stage.generating_scene, make_scene, timeout_s=self.s.image_call_timeout_s, label="scene"
            )
            if not self.s.image_qa_enabled:
                break
            await self._stage(gen_id, Stage.reviewing_image)
            small = await asyncio.to_thread(downscale_png, scene)
            ref_small = await asyncio.to_thread(downscale_png, reference.data)
            raw = await self._provider_call(
                gen_id,
                Stage.reviewing_image,
                lambda: self.provider.review_images(
                    system=scene_prompt.QA_SYSTEM_PROMPT,
                    images=[ImageInput(ref_small, "image/png"), ImageInput(small, "image/png")],
                    schema=scene_prompt.QA_JSON_SCHEMA,
                ),
                timeout_s=self.s.qa_call_timeout_s,
                label="qa",
            )
            try:
                qa = QAResult.model_validate(raw)
            except ValidationError:
                qa_log["rounds"].append({"round": round_no, "passed": None, "issues": ["QA response unreadable"]})
                break  # QA is advisory; an unreadable verdict should not sink the ad
            qa_log["rounds"].append({"round": round_no, "passed": qa.passed, **qa.model_dump()})
            if qa.passed:
                break
            strict = True
        rounds = qa_log["rounds"]
        qa_log["passed"] = bool(rounds) and rounds[-1].get("passed") is True if self.s.image_qa_enabled else None
        if self.s.image_qa_enabled and rounds and rounds[-1].get("passed") is False:
            qa_log["warning"] = "The automatic check flagged differences from the source product. Review before use."
        return scene, qa_log, prompt


def _assert_decodable(data: bytes) -> None:
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
    except Exception as exc:  # noqa: BLE001
        raise ProviderTransientError("The image model returned an unreadable image.", detail=repr(exc)) from exc


def _safe_json(raw: Any) -> str:
    import json

    try:
        return json.dumps(raw)[:4000]
    except (TypeError, ValueError):
        return str(raw)[:4000]

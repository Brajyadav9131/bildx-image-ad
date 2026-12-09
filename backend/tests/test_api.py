"""API contract, validation, completion/download, idempotency, retry."""

from __future__ import annotations

import io

from PIL import Image

from tests.conftest import payload, running_app, wait_terminal


async def test_valid_request_is_accepted_quickly_with_stable_id(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(), headers={"Idempotency-Key": "valid-req-0001"})
        assert r.status_code == 202
        body = r.json()
        assert body["id"].startswith("gen_")
        assert body["status"] == "pending"
        assert body["stage"] == "queued"
        assert r.headers["Location"] == f"/api/generations/{body['id']}"
        # Metadata is recorded from the start.
        assert body["metadata"]["source_url"] == payload()["image_url"]
        assert body["metadata"]["prompt_versions"]["copy"]
        assert body["metadata"]["created_at"]


async def test_successful_completion_and_download(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload())
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "completed", gen
        assert gen["stage"] == "done"
        assert gen["copy"]["headline"] and gen["copy"]["cta"]
        assert gen["metadata"]["grounding"]["passed"] is True
        assert gen["metadata"]["text_model"] and gen["metadata"]["image_model"]
        assert gen["metadata"]["source"]["sha256"]
        assert gen["metadata"]["composition"]["min_contrast"]["headline"] >= 4.5

        inline = await client.get(gen["image_url"])
        assert inline.status_code == 200
        assert inline.headers["content-type"] == "image/png"
        img = Image.open(io.BytesIO(inline.content))
        assert img.format == "PNG" and img.size == (1080, 1350)

        dl = await client.get(gen["download_url"])
        assert dl.status_code == 200
        assert dl.headers["content-disposition"].startswith("attachment;")
        assert "roam-lock-750-ad-" in dl.headers["content-disposition"]


async def test_aspect_ratios_produce_matching_sizes(tmp_path):
    async with running_app(tmp_path) as client:
        ids = {}
        for ratio in ("1:1", "9:16"):
            r = await client.post("/api/generations", json=payload(aspect_ratio=ratio))
            ids[ratio] = r.json()["id"]
        for ratio, size in (("1:1", (1080, 1080)), ("9:16", (1080, 1920))):
            gen = await wait_terminal(client, ids[ratio])
            img = Image.open(io.BytesIO((await client.get(gen["image_url"])).content))
            assert img.size == size


async def test_image_not_downloadable_before_completion(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload())
        early = await client.get(f"/api/generations/{r.json()['id']}/image")
        assert early.status_code == 409
        assert early.json()["error"]["code"] == "not_ready"


async def test_missing_and_invalid_fields_return_field_errors(tmp_path):
    async with running_app(tmp_path) as client:
        bad = payload(product_name="", key_benefits=[], tone="x" * 81)
        r = await client.post("/api/generations", json=bad)
        assert r.status_code == 422
        err = r.json()["error"]
        assert err["code"] == "validation_error"
        fields = {f["field"] for f in err["fields"]}
        assert {"product_name", "key_benefits", "tone"} <= fields
        # Submitted values are never echoed back.
        assert "x" * 81 not in r.text


async def test_invalid_image_urls_rejected_at_submission(tmp_path):
    async with running_app(tmp_path) as client:
        for url in (
            "ftp://example.com/a.png",
            "http://localhost/a.png",
            "http://127.0.0.1/a.png",
            "http://0.0.0.0/a.png",
            "http://224.0.0.1/a.png",
            "http://[::1]/a.png",
            "http://[::ffff:127.0.0.1]/a.png",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/a.png",
            "https://user:pass@example.com/a.png",
            "https://example.com:8443/a.png",
            "not a url",
        ):
            r = await client.post("/api/generations", json=payload(image_url=url))
            assert r.status_code == 422, url
            assert r.json()["error"]["fields"][0]["field"] == "image_url"


async def test_unreachable_image_fails_with_useful_error_after_bounded_retries(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(image_url="https://img.test/unreachable.png"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "image_unreachable"
        assert "connect" in gen["error"]["message"].lower()
        assert "retrying" in gen["_seen_statuses"]
        assert client.fetcher.calls == 2  # IMAGE_FETCH_ATTEMPTS, then stop


async def test_non_image_url_fails_permanently_without_retry(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(image_url="https://img.test/not-an-image"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "not_an_image"
        assert gen["error"]["retryable"] is False
        assert client.fetcher.calls == 1


async def test_oversized_image_fails_permanently(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(image_url="https://img.test/too-big.png"))
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "image_too_large"


async def test_duplicate_idempotency_key_returns_same_generation_without_new_work(tmp_path):
    async with running_app(tmp_path) as client:
        headers = {"Idempotency-Key": "dup-key-123456"}
        first = await client.post("/api/generations", json=payload(), headers=headers)
        second = await client.post("/api/generations", json=payload(), headers=headers)
        assert first.status_code == 202
        assert second.status_code == 200
        assert second.headers["Idempotent-Replayed"] == "true"
        assert first.json()["id"] == second.json()["id"]
        await wait_terminal(client, first.json()["id"])
        assert client.provider.calls["image"] == 1  # one job's worth of provider work
        listed = (await client.get("/api/generations")).json()["items"]
        assert len(listed) == 1


async def test_idempotency_key_reuse_with_different_body_is_rejected(tmp_path):
    async with running_app(tmp_path) as client:
        headers = {"Idempotency-Key": "reuse-key-123456"}
        await client.post("/api/generations", json=payload(), headers=headers)
        r = await client.post("/api/generations", json=payload(tone="Calm"), headers=headers)
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "idempotency_key_reused"


async def test_invalid_idempotency_key_format(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(), headers={"Idempotency-Key": "a b"})
        assert r.status_code == 422


async def test_manual_retry_after_failure_keeps_id_and_completes(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.post("/api/generations", json=payload(product_name="ROAM fake:fail-transient-always"))
        gen_id = r.json()["id"]
        failed = await wait_terminal(client, gen_id)
        assert failed["status"] == "failed"

        # Retrying a non-failed generation is refused.
        ok = await client.post("/api/generations", json=payload())
        done = await wait_terminal(client, ok.json()["id"])
        assert (await client.post(f"/api/generations/{done['id']}/retry")).status_code == 409

        # Simulate the outage ending, then retry the failed one.
        client.provider._seen.clear()
        original = client.provider._apply_failure_directives
        client.provider._apply_failure_directives = lambda *a, **k: None
        try:
            rr = await client.post(f"/api/generations/{gen_id}/retry")
            assert rr.status_code == 202
            assert rr.json()["status"] == "pending"
            assert rr.json()["manual_retries"] == 1
            again = await wait_terminal(client, gen_id)
            assert again["status"] == "completed"
            assert again["id"] == gen_id
            assert again["metadata"]["previous_error"]["code"] == "provider_unavailable"
            assert again["metadata"]["retried_at"]
        finally:
            client.provider._apply_failure_directives = original


async def test_unknown_generation_404(tmp_path):
    async with running_app(tmp_path) as client:
        assert (await client.get("/api/generations/gen_nope")).status_code == 404
        assert (await client.get("/api/generations/../../etc/passwd/image")).status_code == 404


async def test_health_reports_mode_without_secrets(tmp_path):
    async with running_app(tmp_path) as client:
        r = await client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["mode"] == "demo" and body["provider"] == "fake"
        assert "key" not in r.text.lower()


async def test_unexpected_exception_returns_generic_error_without_stack_trace(tmp_path):
    async with running_app(tmp_path) as client:
        async def boom(*_a, **_k):
            raise RuntimeError("secret internal detail /app/secret.py line 42")

        client.app.state.container.repo.list_recent = boom
        transport = client._transport
        transport.raise_app_exceptions = False
        r = await client.get("/api/generations")
        assert r.status_code == 500
        assert r.json() == {"error": {"code": "internal_error", "message": "Unexpected server error. Please try again."}}
        assert "secret" not in r.text and "Traceback" not in r.text


async def test_pipeline_crash_is_isolated_and_reported_safely(tmp_path):
    async with running_app(tmp_path) as client:
        async def broken(*_a, **_k):
            raise ZeroDivisionError("internal")

        client.provider.review_images = broken
        r = await client.post("/api/generations", json=payload())
        gen = await wait_terminal(client, r.json()["id"])
        assert gen["status"] == "failed"
        assert gen["error"]["code"] == "internal_error"
        assert "ZeroDivision" not in str(gen)

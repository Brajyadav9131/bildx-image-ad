#!/usr/bin/env python3
"""Generate sample-output.png through the *running* application's public API.

    docker compose up -d --build          # with GEMINI_API_KEY or OPENAI_API_KEY in .env
    python3 tools/generate_sample.py      # stdlib only, Python 3.8+

Writes sample-output.png plus sample-output.json (copy, fact-check, QA verdicts,
models, prompt versions, timings) so the result can be audited. Refuses to save
a demo-mode render as the sample unless --allow-demo is given.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def call(method: str, url: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8080")
    ap.add_argument("--brief", default=str(ROOT / "examples" / "roam.json"))
    ap.add_argument("--out", default=str(ROOT / "sample-output.png"))
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--allow-demo", action="store_true", help="save even if the server runs the fake provider")
    args = ap.parse_args()

    status, raw = call("GET", f"{args.base_url}/api/health")
    if status != 200:
        print(f"Server not reachable at {args.base_url} (HTTP {status}). Is `docker compose up` running?")
        return 2
    health = json.loads(raw)
    print(f"Server mode: {health['mode']} ({health['provider']}: {health['text_model']} + {health['image_model']})")
    if health["mode"] == "demo" and not args.allow_demo:
        print("Refusing: the server is in demo mode, so this would not be an AI-generated sample.\n"
              "Add GEMINI_API_KEY (or OPENAI_API_KEY) to .env and run `docker compose up -d --build`.")
        return 3

    brief = json.loads(Path(args.brief).read_text())
    status, raw = call("POST", f"{args.base_url}/api/generations", brief, {"Idempotency-Key": f"sample-{uuid.uuid4().hex}"})
    if status not in (200, 202):
        print(f"Submission failed (HTTP {status}): {raw.decode()[:500]}")
        return 1
    gen = json.loads(raw)
    print(f"Accepted {gen['id']} - polling…")

    deadline = time.time() + args.timeout
    last = None
    while time.time() < deadline:
        _, raw = call("GET", f"{args.base_url}/api/generations/{gen['id']}")
        gen = json.loads(raw)
        label = f"{gen['status']:<10} {gen['stage_label']}"
        if label != last:
            print(f"  {time.strftime('%H:%M:%S')}  {label}")
            last = label
        if gen["status"] in ("completed", "failed"):
            break
        time.sleep(1)

    if gen["status"] != "completed":
        print(f"Generation did not complete: {json.dumps(gen.get('error'), indent=2)}")
        return 1

    status, png = call("GET", f"{args.base_url}{gen['image_url']}")
    Path(args.out).write_bytes(png)
    record = {k: gen[k] for k in ("id", "status", "input", "copy", "attempts", "created_at", "completed_at", "metadata", "events")}
    Path(args.out).with_suffix(".json").write_text(json.dumps(record, indent=2, ensure_ascii=False))
    print(f"\nHeadline : {gen['copy']['headline']}\nSupport  : {gen['copy']['supporting_text']}\nCTA      : {gen['copy']['cta']}")
    print(f"Saved {args.out} ({len(png) // 1024} KB) and {Path(args.out).with_suffix('.json').name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

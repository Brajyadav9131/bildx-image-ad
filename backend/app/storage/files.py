"""Filesystem storage for source and generated images (a Docker volume in compose)."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class FileStore:
    def __init__(self, outputs_dir: Path, sources_dir: Path):
        self.outputs_dir = outputs_dir
        self.sources_dir = sources_dir

    def ensure_dirs(self) -> None:
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.sources_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _check_id(generation_id: str) -> None:
        # IDs are server-generated, but never trust a path component.
        if not _SAFE_ID.match(generation_id):
            raise ValueError("invalid generation id")

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # readers never observe a half-written file

    async def save_output(self, generation_id: str, png_bytes: bytes) -> Path:
        self._check_id(generation_id)
        path = self.outputs_dir / f"{generation_id}.png"
        await asyncio.to_thread(self._atomic_write, path, png_bytes)
        return path

    async def save_source(self, generation_id: str, data: bytes, ext: str) -> Path:
        self._check_id(generation_id)
        path = self.sources_dir / f"{generation_id}.{ext}"
        await asyncio.to_thread(self._atomic_write, path, data)
        return path

    def output_path(self, generation_id: str) -> Path:
        self._check_id(generation_id)
        return self.outputs_dir / f"{generation_id}.png"

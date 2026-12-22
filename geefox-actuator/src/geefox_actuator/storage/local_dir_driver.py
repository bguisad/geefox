"""Local directory / mounted drive storage backend (also covers CloudDrive2 mounted drives)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import uuid

from .base import (
    StorageBackend,
    UploadRequest,
    UploadResult,
    apply_conflict_filename,
    normalize_rel_dir,
    sanitize_filename,
)


class LocalDirStorageBackend(StorageBackend):
    provider = "local_dir"

    def __init__(self, local_dir: str | Path) -> None:
        raw = str(local_dir or "").strip()
        if not raw:
            raise ValueError("请指定本机保存目录或挂载盘路径。")
        self.root_dir = Path(raw).expanduser().resolve()

    def _resolve_target(self, rel_dir: str, filename: str) -> Path:
        norm_dir = normalize_rel_dir(rel_dir)
        target_dir = (self.root_dir / norm_dir).resolve() if norm_dir else self.root_dir
        try:
            target_dir.relative_to(self.root_dir)
        except ValueError as exc:
            raise ValueError(f"目标目录越界：禁止写入「{self.root_dir}」之外。") from exc
        dest = (target_dir / sanitize_filename(filename)).resolve()
        try:
            dest.relative_to(self.root_dir)
        except ValueError as exc:
            raise ValueError(f"目标文件路径越界：禁止写入「{self.root_dir}」之外。") from exc
        return dest

    async def upload_file(self, req: UploadRequest) -> UploadResult:
        token = req.sha256[:8] if req.sha256 else uuid.uuid4().hex[:8]
        final_name = apply_conflict_filename(req.filename, req.conflict_policy, token)
        dest = self._resolve_target(req.relative_dir, final_name)

        def _copy() -> bool:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if req.conflict_policy == "skip" and dest.exists():
                return True
            shutil.copy2(req.local_path, dest)
            return False

        skipped = await asyncio.to_thread(_copy)
        return UploadResult(
            provider=self.provider,
            remote_path=str(dest),
            remote_url=dest.as_uri(),
            bucket_or_drive=str(self.root_dir),
            etag=req.sha256[:16] if req.sha256 else "",
            skipped=skipped,
        )

    async def test_connection(self) -> str:
        def _probe() -> str:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            probe_file = self.root_dir / f".geefox_write_test_{uuid.uuid4().hex[:8]}"
            try:
                probe_file.write_bytes(b"ok")
            finally:
                probe_file.unlink(missing_ok=True)
            return f"目录可读写：{self.root_dir}"

        return await asyncio.to_thread(_probe)

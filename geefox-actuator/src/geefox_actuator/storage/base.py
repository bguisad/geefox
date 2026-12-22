"""Unified storage backend abstractions and path utilities for GeeFox artifacts."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from typing import Any, AsyncIterator, Literal

ConflictPolicy = Literal["unique_suffix", "overwrite", "skip"]

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FORBIDDEN_NAME_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')
_DATE_TOKEN_RE = re.compile(r"\{\{\s*(date|datetime|year|month|day|slug|filename)\s*\}\}")


@dataclass(slots=True)
class UploadRequest:
    local_path: Path
    filename: str
    relative_dir: str = ""
    mime_type: str = "application/octet-stream"
    size_bytes: int = 0
    sha256: str = ""
    conflict_policy: ConflictPolicy = "unique_suffix"


@dataclass(slots=True)
class UploadResult:
    provider: str
    remote_path: str
    remote_url: str = ""
    bucket_or_drive: str = ""
    etag: str = ""
    file_id: str = ""
    skipped: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_metadata(
        self,
        *,
        mode: str,
        profile_id: str = "",
        profile_name: str = "",
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "mode": mode,
            "provider": self.provider,
            "bucketOrDrive": self.bucket_or_drive,
            "remotePath": self.remote_path,
            "remoteUrl": self.remote_url,
            "etag": self.etag,
            "fileId": self.file_id,
            "skipped": self.skipped,
        }
        if profile_id:
            meta["profileId"] = profile_id
        if profile_name:
            meta["profileName"] = profile_name
        if self.extra:
            meta["extra"] = self.extra
        return meta


class StorageBackend(ABC):
    """Abstract interface implemented by all local-dir and remote storage drivers."""

    provider: str = ""

    @abstractmethod
    async def upload_file(self, req: UploadRequest) -> UploadResult:
        """Persist `req.local_path` to the backend storage and return metadata."""

    @abstractmethod
    async def test_connection(self) -> str:
        """Verify reachability, credentials, and target path access."""


def normalize_rel_dir(raw: str) -> str:
    """Normalize a relative POSIX directory path and reject traversal segments."""
    cleaned = _CONTROL_CHARS_RE.sub("", str(raw or "")).replace("\\", "/").strip()
    if not cleaned:
        return ""
    segments: list[str] = []
    for part in cleaned.split("/"):
        seg = part.strip()
        if not seg or seg == ".":
            continue
        if seg == "..":
            raise ValueError(f"远端目录路径禁止包含越界片段 '..'：{raw!r}")
        if seg.endswith(":") and len(seg) == 2:
            raise ValueError(f"远端目录路径必须是相对路径，不能包含盘符：{raw!r}")
        segments.append(seg)
    return "/".join(segments)


def sanitize_filename(name: str) -> str:
    """Keep Unicode characters while stripping path separators and control chars."""
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    raw = _CONTROL_CHARS_RE.sub("", raw).strip()
    raw = _FORBIDDEN_NAME_CHARS_RE.sub("_", raw)
    raw = raw.strip(" .")
    return raw or "artifact.bin"


def apply_conflict_filename(filename: str, conflict_policy: str, unique_token: str) -> str:
    """Append a short deterministic suffix before extension when policy is unique_suffix."""
    safe = sanitize_filename(filename)
    if conflict_policy != "unique_suffix":
        return safe
    token = re.sub(r"[^a-zA-Z0-9]", "", str(unique_token or ""))[:8]
    if not token:
        return safe
    p = Path(safe)
    # Preserve compound suffixes cleanly when common (e.g. .tar.gz)
    stem = p.stem
    suffix = p.suffix
    if stem.lower().endswith(".tar") and suffix.lower() in (".gz", ".bz2", ".xz"):
        suffix = ".tar" + suffix
        stem = stem[:-4]
    if not stem:
        return f"{safe}_{token}"
    if stem.endswith(f"_{token}"):
        return safe
    return f"{stem}_{token}{suffix}"


def join_remote_path(*parts: str) -> str:
    """Join POSIX path segments without duplicate slashes."""
    out: list[str] = []
    for part in parts:
        cleaned = str(part or "").replace("\\", "/").strip("/")
        if cleaned:
            out.append(cleaned)
    return "/".join(out)


def render_remote_dir_template(template: str, *, slug: str = "", filename: str = "") -> str:
    """Expand built-in date/slug tokens in a remote directory template."""
    raw = str(template or "")
    if not raw:
        return ""
    now = datetime.now()
    tokens = {
        "date": now.strftime("%Y-%m-%d"),
        "datetime": now.strftime("%Y%m%d_%H%M%S"),
        "year": now.strftime("%Y"),
        "month": now.strftime("%m"),
        "day": now.strftime("%d"),
        "slug": sanitize_filename(slug) if slug else "media",
        "filename": Path(sanitize_filename(filename)).stem if filename else "file",
    }

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        return tokens.get(key, match.group(0))

    return _DATE_TOKEN_RE.sub(_repl, raw)


async def iter_file_chunks(path: Path, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """Asynchronously stream chunks from a local file without loading it all into RAM."""
    size = max(16 * 1024, int(chunk_size))
    fp = await asyncio.to_thread(path.open, "rb")
    try:
        while True:
            chunk = await asyncio.to_thread(fp.read, size)
            if not chunk:
                break
            yield chunk
    finally:
        await asyncio.to_thread(fp.close)

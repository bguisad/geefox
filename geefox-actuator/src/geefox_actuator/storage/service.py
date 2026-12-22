"""Storage backend factory and workflow node integration helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from geefox_actuator.engine.resolver import resolve_value
from geefox_actuator.engine.scope import ExecutionScope

from .base import (
    ConflictPolicy,
    StorageBackend,
    UploadRequest,
    normalize_rel_dir,
    render_remote_dir_template,
)
from .cd2_grpc_driver import CloudDrive2GrpcStorageBackend
from .gdrive_driver import GoogleDriveStorageBackend
from .local_dir_driver import LocalDirStorageBackend
from .s3_driver import S3StorageBackend
from .webdav_driver import WebDavStorageBackend

STORAGE_DRIVER_LABELS: dict[str, str] = {
    "s3": "S3 兼容对象存储",
    "webdav": "WebDAV 网盘",
    "google_drive": "Google Drive",
    "clouddrive2_grpc": "CloudDrive2 gRPC",
    "local_dir": "本机指定目录",
    "local_artifacts": "本机产物仓",
}


def create_storage_backend(values: dict[str, Any]) -> StorageBackend:
    """Instantiate a remote storage driver from a decrypted `storage.backend` profile dict."""
    driver = str(values.get("driver") or "s3").strip().lower()
    if driver == "s3":
        return S3StorageBackend(values)
    if driver == "webdav":
        return WebDavStorageBackend(values)
    if driver == "google_drive":
        return GoogleDriveStorageBackend(values)
    if driver == "clouddrive2_grpc":
        return CloudDrive2GrpcStorageBackend(values)
    raise ValueError(f"不支持的存储驱动类型：{driver}")


def _key_name(base: str, prefix: str) -> str:
    if not prefix:
        return base
    return f"{prefix}{base[0].upper()}{base[1:]}"


def resolve_storage_config(
    node_cfg: dict[str, Any],
    scope: ExecutionScope,
    *,
    key_prefix: str = "",
) -> dict[str, Any]:
    """Read and interpolate storage placement options from a node config dict."""
    mode = str(resolve_value(node_cfg.get(_key_name("storageMode", key_prefix), "local"), scope) or "local").strip().lower()
    if mode not in ("local", "local_dir", "remote"):
        mode = "local"
    local_dir = str(resolve_value(node_cfg.get(_key_name("localDir", key_prefix), ""), scope) or "").strip()
    profile_id = str(resolve_value(node_cfg.get(_key_name("storageProfileId", key_prefix), ""), scope) or "").strip()
    remote_dir = str(resolve_value(node_cfg.get(_key_name("remoteDir", key_prefix), ""), scope) or "").strip()
    conflict_raw = str(
        resolve_value(node_cfg.get(_key_name("conflictPolicy", key_prefix), "unique_suffix"), scope) or "unique_suffix"
    ).strip().lower()
    conflict_policy: ConflictPolicy = conflict_raw if conflict_raw in ("unique_suffix", "overwrite", "skip") else "unique_suffix"  # type: ignore[assignment]
    retention = str(
        resolve_value(node_cfg.get(_key_name("localRetention", key_prefix), "keep"), scope) or "keep"
    ).strip().lower()
    if retention not in ("keep", "cleanup_after_run"):
        retention = "keep"

    return {
        "storageMode": mode,
        "localDir": local_dir,
        "storageProfileId": profile_id,
        "remoteDir": remote_dir,
        "conflictPolicy": conflict_policy,
        "localRetention": retention,
    }


async def upload_artifact_meta(
    artifact_meta: dict[str, Any],
    session: Any,
    node_cfg: dict[str, Any],
    scope: ExecutionScope,
    node_manager: Any = None,
    *,
    allow_remote_upload: bool = True,
    key_prefix: str = "",
    slug: str = "",
) -> dict[str, Any]:
    """Optionally copy/upload a locally persisted artifact and mutate `artifact_meta` with remote info."""
    scfg = resolve_storage_config(node_cfg, scope, key_prefix=key_prefix)
    mode = scfg["storageMode"]
    if mode == "local":
        artifact_meta["storage"] = {
            "mode": "local",
            "provider": "local_artifacts",
            "skipped": False,
        }
        return artifact_meta

    if not allow_remote_upload:
        artifact_meta["storage"] = {
            "mode": mode,
            "skipped": True,
            "skipReason": "sample_preview",
        }
        return artifact_meta

    local_path = Path(str(artifact_meta["path"]))
    filename = str(artifact_meta.get("filename") or local_path.name)
    raw_dir = render_remote_dir_template(scfg["remoteDir"], slug=slug, filename=filename)
    rel_dir = normalize_rel_dir(raw_dir)
    req = UploadRequest(
        local_path=local_path,
        filename=filename,
        relative_dir=rel_dir,
        mime_type=str(artifact_meta.get("mimeType") or "application/octet-stream"),
        size_bytes=int(artifact_meta.get("sizeBytes") or (local_path.stat().st_size if local_path.exists() else 0)),
        sha256=str(artifact_meta.get("sha256") or ""),
        conflict_policy=scfg["conflictPolicy"],
    )

    profile_id = ""
    profile_name = ""
    if mode == "local_dir":
        backend: StorageBackend = LocalDirStorageBackend(scfg["localDir"])
    else:
        if node_manager is None:
            raise RuntimeError("节点管理器不可用，无法读取远端存储配置。")
        prof = node_manager.resolve_profile("storage.backend", scfg["storageProfileId"])
        profile_id = str(prof.get("id") or "")
        profile_name = str(prof.get("name") or "")
        backend = create_storage_backend(prof["values"])

    result = await backend.upload_file(req)
    artifact_meta["remoteUrl"] = result.remote_url
    artifact_meta["remotePath"] = result.remote_path
    artifact_meta["storage"] = result.to_metadata(
        mode=mode,
        profile_id=profile_id,
        profile_name=profile_name,
    )

    if scfg["localRetention"] == "cleanup_after_run":
        artifact_id = str(artifact_meta.get("artifactId") or "")
        if artifact_id and hasattr(session.artifacts, "mark_for_cleanup"):
            session.artifacts.mark_for_cleanup(artifact_id)
    return artifact_meta


async def persist_artifact_with_storage(
    session: Any,
    *,
    filename: str,
    mime_type: str | None = None,
    raw_bytes: bytes | None = None,
    source_file: Path | None = None,
    node_cfg: dict[str, Any],
    scope: ExecutionScope,
    node_manager: Any = None,
    allow_remote_upload: bool = True,
    key_prefix: str = "",
    slug: str = "",
) -> dict[str, Any]:
    """Save artifact locally first (Local-First), then optionally sync to `local_dir` or remote storage."""
    if source_file is not None:
        meta = await session.artifacts.save_file_async(source_file, filename, mime_type=mime_type)
    elif raw_bytes is not None:
        meta = await session.artifacts.save_bytes_async(raw_bytes, filename, mime_type=mime_type)
    else:
        raise ValueError("必须提供 raw_bytes 或 source_file。")

    return await upload_artifact_meta(
        meta,
        session,
        node_cfg,
        scope,
        node_manager,
        allow_remote_upload=allow_remote_upload,
        key_prefix=key_prefix,
        slug=slug,
    )

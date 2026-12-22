"""Unified storage backend drivers for GeeFox Core (`local_dir`, `s3`, `webdav`, `google_drive`, `clouddrive2_grpc`)."""

from .base import (
    ConflictPolicy,
    StorageBackend,
    UploadRequest,
    UploadResult,
    apply_conflict_filename,
    join_remote_path,
    normalize_rel_dir,
    render_remote_dir_template,
    sanitize_filename,
)
from .cd2_grpc_driver import CloudDrive2GrpcClient, CloudDrive2GrpcStorageBackend, GrpcError
from .gdrive_driver import GoogleDriveStorageBackend, sign_rs256_jwt
from .local_dir_driver import LocalDirStorageBackend
from .s3_driver import S3StorageBackend, presign_s3_get_url, sign_s3_headers
from .service import (
    STORAGE_DRIVER_LABELS,
    create_storage_backend,
    persist_artifact_with_storage,
    resolve_storage_config,
    upload_artifact_meta,
)
from .webdav_driver import WebDavStorageBackend

__all__ = [
    "CloudDrive2GrpcClient",
    "CloudDrive2GrpcStorageBackend",
    "ConflictPolicy",
    "GoogleDriveStorageBackend",
    "GrpcError",
    "LocalDirStorageBackend",
    "S3StorageBackend",
    "STORAGE_DRIVER_LABELS",
    "StorageBackend",
    "UploadRequest",
    "UploadResult",
    "WebDavStorageBackend",
    "apply_conflict_filename",
    "create_storage_backend",
    "join_remote_path",
    "normalize_rel_dir",
    "persist_artifact_with_storage",
    "presign_s3_get_url",
    "render_remote_dir_template",
    "resolve_storage_config",
    "sanitize_filename",
    "sign_rs256_jwt",
    "sign_s3_headers",
    "upload_artifact_meta",
]

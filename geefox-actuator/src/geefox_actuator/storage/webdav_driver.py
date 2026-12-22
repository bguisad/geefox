"""Pure-httpx WebDAV storage driver (CloudDrive2 WebDAV, Alist/OpenList, Nextcloud, NAS, Jianguoyun)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit
import uuid

import httpx

from .base import (
    StorageBackend,
    UploadRequest,
    UploadResult,
    apply_conflict_filename,
    iter_file_chunks,
    join_remote_path,
    normalize_rel_dir,
)


class WebDavStorageBackend(StorageBackend):
    provider = "webdav"

    def __init__(self, values: dict[str, Any]) -> None:
        raw_base = str(values.get("baseUrl") or "").strip().rstrip("/")
        if not raw_base:
            raise ValueError("WebDAV 存储缺少 Base URL。")
        parsed = urlsplit(raw_base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"无效的 WebDAV 地址：{raw_base}")

        self.base_url = raw_base
        self.username = str(values.get("username") or "").strip()
        self.password = str(values.get("password") or "")
        self.root_path = normalize_rel_dir(str(values.get("rootPath") or ""))
        self.public_base_url = str(values.get("publicBaseUrl") or "").strip().rstrip("/")
        self.verify_ssl = bool(values.get("verifySsl", True))
        self.timeout_seconds = max(5.0, float(values.get("timeoutSeconds") or 60.0))

    def _build_url(self, rel_path: str, *, trailing_slash: bool = False) -> str:
        clean = rel_path.strip("/")
        if not clean:
            return self.base_url + ("/" if trailing_slash else "")
        encoded = quote(clean, safe="/-_.~")
        suffix = "/" if trailing_slash else ""
        return f"{self.base_url}/{encoded}{suffix}"

    def _build_remote_url(self, rel_path: str, dav_url: str) -> str:
        if self.public_base_url:
            encoded = quote(rel_path.strip("/"), safe="/-_.~")
            return f"{self.public_base_url}/{encoded}"
        return dav_url

    def _initial_auth(self) -> httpx.Auth | None:
        if self.username or self.password:
            return httpx.BasicAuth(self.username, self.password)
        return None

    async def _request_with_auth_fallback(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        use_digest: bool = False,
        **kwargs: Any,
    ) -> tuple[httpx.Response, bool]:
        auth: httpx.Auth | None = None
        if self.username or self.password:
            auth = httpx.DigestAuth(self.username, self.password) if use_digest else httpx.BasicAuth(self.username, self.password)
        resp = await client.request(method, url, auth=auth, **kwargs)
        if (
            resp.status_code == 401
            and not use_digest
            and (self.username or self.password)
            and "digest" in (resp.headers.get("www-authenticate") or "").lower()
        ):
            digest_auth = httpx.DigestAuth(self.username, self.password)
            resp = await client.request(method, url, auth=digest_auth, **kwargs)
            return resp, True
        return resp, use_digest

    async def _ensure_dirs(self, client: httpx.AsyncClient, rel_dir: str, use_digest: bool) -> bool:
        norm = normalize_rel_dir(rel_dir)
        if not norm:
            return use_digest
        parts = norm.split("/")
        cur = ""
        for seg in parts:
            cur = f"{cur}/{seg}" if cur else seg
            dir_url = self._build_url(cur, trailing_slash=True)
            resp, use_digest = await self._request_with_auth_fallback(client, "MKCOL", dir_url, use_digest=use_digest)
            if resp.status_code in (200, 201, 204, 301, 405, 409):
                continue
            if resp.status_code in (401, 403):
                raise RuntimeError(f"WebDAV 创建目录「{cur}」被拒绝（HTTP {resp.status_code}）。")
            if resp.status_code >= 400:
                raise RuntimeError(f"WebDAV 创建目录「{cur}」失败（HTTP {resp.status_code}）：{resp.text[:200]}")
        return use_digest

    async def upload_file(self, req: UploadRequest) -> UploadResult:
        token = req.sha256[:8] if req.sha256 else uuid.uuid4().hex[:8]
        final_name = apply_conflict_filename(req.filename, req.conflict_policy, token)
        full_dir = join_remote_path(self.root_path, normalize_rel_dir(req.relative_dir))
        rel_path = join_remote_path(full_dir, final_name)
        dav_url = self._build_url(rel_path)

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            use_digest = False
            use_digest = await self._ensure_dirs(client, full_dir, use_digest)

            if req.conflict_policy == "skip":
                h_resp, use_digest = await self._request_with_auth_fallback(client, "HEAD", dav_url, use_digest=use_digest)
                if h_resp.status_code == 200:
                    return UploadResult(
                        provider=self.provider,
                        remote_path="/" + rel_path,
                        remote_url=self._build_remote_url(rel_path, dav_url),
                        bucket_or_drive=self.root_path or "/",
                        skipped=True,
                    )

            headers = {
                "Content-Type": req.mime_type or "application/octet-stream",
                "Content-Length": str(req.size_bytes),
            }
            auth: httpx.Auth | None = None
            if self.username or self.password:
                auth = httpx.DigestAuth(self.username, self.password) if use_digest else httpx.BasicAuth(self.username, self.password)

            resp = await client.put(dav_url, headers=headers, content=iter_file_chunks(req.local_path), auth=auth)
            if (
                resp.status_code == 401
                and not use_digest
                and (self.username or self.password)
                and "digest" in (resp.headers.get("www-authenticate") or "").lower()
            ):
                resp = await client.put(
                    dav_url,
                    headers=headers,
                    content=iter_file_chunks(req.local_path),
                    auth=httpx.DigestAuth(self.username, self.password),
                )

            if resp.status_code not in (200, 201, 204):
                raise RuntimeError(f"WebDAV 上传失败（HTTP {resp.status_code}）：{resp.text[:300]}")
            etag = resp.headers.get("etag", "")

        return UploadResult(
            provider=self.provider,
            remote_path="/" + rel_path,
            remote_url=self._build_remote_url(rel_path, dav_url),
            bucket_or_drive=self.root_path or "/",
            etag=etag,
        )

    async def test_connection(self) -> str:
        target_url = self._build_url(self.root_path, trailing_slash=True)
        async with httpx.AsyncClient(
            timeout=10.0,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            resp, _ = await self._request_with_auth_fallback(
                client,
                "PROPFIND",
                target_url,
                headers={"Depth": "0"},
            )
            if resp.status_code in (405, 501):
                resp, _ = await self._request_with_auth_fallback(client, "OPTIONS", target_url)
            if resp.status_code in (401, 403):
                raise RuntimeError(f"WebDAV 鉴权失败（HTTP {resp.status_code}），请检查用户名与密码。")
            if resp.status_code == 404:
                raise RuntimeError(f"WebDAV 目录不存在（HTTP 404）：{target_url}")
            if resp.status_code not in (200, 204, 207):
                raise RuntimeError(f"WebDAV 连通性检查失败（HTTP {resp.status_code}）：{resp.text[:200]}")
        return f"WebDAV 连接正常：{target_url}"

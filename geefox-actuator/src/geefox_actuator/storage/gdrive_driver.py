"""Google Drive REST v3 storage driver (Service Account RS256 JWT + OAuth2 Refresh Token)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import quote
import uuid

import httpx

from .base import (
    StorageBackend,
    UploadRequest,
    UploadResult,
    apply_conflict_filename,
    join_remote_path,
    normalize_rel_dir,
)

_DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_DEFAULT_API_BASE = "https://www.googleapis.com"
_DEFAULT_SCOPE = "https://www.googleapis.com/auth/drive.file"
_FOLDER_MIME = "application/vnd.google-apps.folder"
_RESUMABLE_THRESHOLD = 5 * 1024 * 1024
_RESUMABLE_CHUNK_SIZE = 8 * 1024 * 1024
_SHA256_DIGESTINFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

# Process-local token & folder-id caches
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_FOLDER_CACHE: dict[str, str] = {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _extract_rsa_private_params(private_key_pem: str) -> tuple[int, int]:
    """Extract `(n, d)` from PKCS#8 or PKCS#1 PEM RSA private key using `asn1crypto`."""
    from asn1crypto import keys as asn1_keys, pem as asn1_pem  # noqa: PLC0415

    normalized = private_key_pem.replace("\\n", "\n").strip().encode("utf-8")
    if asn1_pem.detect(normalized):
        type_name, _headers, der_bytes = asn1_pem.unarmor(normalized)
    else:
        raise ValueError("Google Service Account private_key 不是合法的 PEM 格式。")

    if "RSA PRIVATE KEY" in type_name.upper():
        rsa_key = asn1_keys.RSAPrivateKey.load(der_bytes)
        return int(rsa_key["modulus"].native), int(rsa_key["private_exponent"].native)

    pki = asn1_keys.PrivateKeyInfo.load(der_bytes)
    alg = pki["private_key_algorithm"]["algorithm"].native
    if alg != "rsa":
        raise ValueError(f"暂不支持非 RSA 私钥算法：{alg}")
    rsa_key = pki["private_key"].parsed
    return int(rsa_key["modulus"].native), int(rsa_key["private_exponent"].native)


def sign_rs256_jwt(header: dict[str, Any], payload: dict[str, Any], private_key_pem: str) -> str:
    """Sign a JWT using RS256 (RFC 8017 EMSA-PKCS1-v1_5 + SHA-256) with zero heavy crypto deps."""
    head_b64 = _b64url(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    body_b64 = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{head_b64}.{body_b64}".encode("ascii")

    n, d = _extract_rsa_private_params(private_key_pem)
    k = (n.bit_length() + 7) // 8
    digest = hashlib.sha256(signing_input).digest()
    t = _SHA256_DIGESTINFO_PREFIX + digest
    if k < len(t) + 11:
        raise ValueError("RSA 私钥位数过短，无法进行 RS256 签名。")
    em = b"\x00\x01" + (b"\xff" * (k - len(t) - 3)) + b"\x00" + t
    sig_int = pow(int.from_bytes(em, "big"), d, n)
    sig_bytes = sig_int.to_bytes(k, "big")
    return f"{head_b64}.{body_b64}.{_b64url(sig_bytes)}"


def _escape_drive_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDriveStorageBackend(StorageBackend):
    provider = "google_drive"

    def __init__(self, values: dict[str, Any]) -> None:
        self.auth_mode = str(values.get("gdriveAuthMode") or "service_account").strip().lower()
        self.api_base_url = str(values.get("apiBaseUrl") or _DEFAULT_API_BASE).strip().rstrip("/")
        self.root_folder_id = str(values.get("rootFolderId") or "root").strip() or "root"
        self.root_path = normalize_rel_dir(str(values.get("rootPath") or ""))
        self.make_public = bool(values.get("makePublic", False))
        self.verify_ssl = bool(values.get("verifySsl", True))
        self.timeout_seconds = max(10.0, float(values.get("timeoutSeconds") or 60.0))
        self.resumable_threshold = int(values.get("resumableThresholdBytes") or _RESUMABLE_THRESHOLD)
        self.chunk_size = max(256 * 1024, int(values.get("resumableChunkBytes") or _RESUMABLE_CHUNK_SIZE))
        self.token_uri_override = str(values.get("tokenUri") or "").strip()

        self._sa_info: dict[str, Any] = {}
        self.oauth_client_id = ""
        self.oauth_client_secret = ""
        self.oauth_refresh_token = ""
        self.oauth_scopes = str(values.get("oauthScopes") or _DEFAULT_SCOPE).strip() or _DEFAULT_SCOPE

        if self.auth_mode == "service_account":
            raw_sa = values.get("serviceAccountJson") or ""
            if isinstance(raw_sa, dict):
                self._sa_info = raw_sa
            elif isinstance(raw_sa, str) and raw_sa.strip():
                try:
                    self._sa_info = json.loads(raw_sa)
                except ValueError as exc:
                    raise ValueError(f"Google Service Account JSON 格式无效：{exc}") from exc
            else:
                raise ValueError("Google Drive 服务账号模式缺少 Service Account JSON。")
            if not self._sa_info.get("client_email") or not self._sa_info.get("private_key"):
                raise ValueError("Service Account JSON 必须包含 client_email 与 private_key。")
        elif self.auth_mode == "oauth2":
            self.oauth_client_id = str(values.get("oauthClientId") or "").strip()
            self.oauth_client_secret = str(values.get("oauthClientSecret") or "").strip()
            self.oauth_refresh_token = str(values.get("oauthRefreshToken") or "").strip()
            if not (self.oauth_client_id and self.oauth_client_secret and self.oauth_refresh_token):
                raise ValueError("Google Drive OAuth2 模式缺少 Client ID、Client Secret 或 Refresh Token。")
        else:
            raise ValueError(f"不支持的 Google Drive 鉴权模式：{self.auth_mode}")

    def _token_uri(self) -> str:
        if self.token_uri_override:
            return self.token_uri_override
        if self.auth_mode == "service_account":
            return str(self._sa_info.get("token_uri") or _DEFAULT_TOKEN_URI).strip()
        return _DEFAULT_TOKEN_URI

    def _cache_key(self) -> str:
        if self.auth_mode == "service_account":
            seed = f"sa|{self._sa_info.get('client_email')}|{self._token_uri()}"
        else:
            seed = f"oa|{self.oauth_client_id}|{self.oauth_refresh_token}|{self._token_uri()}"
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]

    async def _get_access_token(self, client: httpx.AsyncClient, *, force_refresh: bool = False) -> str:
        ckey = self._cache_key()
        now = time.time()
        if not force_refresh and ckey in _TOKEN_CACHE:
            token, exp = _TOKEN_CACHE[ckey]
            if exp - 60 > now:
                return token

        token_uri = self._token_uri()
        if self.auth_mode == "service_account":
            iat = int(now)
            payload = {
                "iss": str(self._sa_info["client_email"]),
                "scope": "https://www.googleapis.com/auth/drive",
                "aud": token_uri,
                "iat": iat,
                "exp": iat + 3600,
            }
            assertion = sign_rs256_jwt({"alg": "RS256", "typ": "JWT"}, payload, str(self._sa_info["private_key"]))
            form = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }
        else:
            form = {
                "grant_type": "refresh_token",
                "client_id": self.oauth_client_id,
                "client_secret": self.oauth_client_secret,
                "refresh_token": self.oauth_refresh_token,
            }

        resp = await client.post(token_uri, data=form)
        if resp.status_code != 200:
            raise RuntimeError(f"Google OAuth2 获取访问令牌失败（HTTP {resp.status_code}）：{resp.text[:300]}")
        data = resp.json()
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Google OAuth2 未返回 access_token。")
        expires_in = int(data.get("expires_in") or 3600)
        _TOKEN_CACHE[ckey] = (access_token, now + expires_in)
        return access_token

    async def _find_or_create_folder(self, client: httpx.AsyncClient, token: str, parent_id: str, name: str) -> str:
        cache_key = f"{self._cache_key()}|{parent_id}|{name}"
        if cache_key in _FOLDER_CACHE:
            return _FOLDER_CACHE[cache_key]

        escaped_name = _escape_drive_query(name)
        escaped_parent = _escape_drive_query(parent_id)
        query = f"name='{escaped_name}' and mimeType='{_FOLDER_MIME}' and '{escaped_parent}' in parents and trashed=false"
        headers = {"Authorization": f"Bearer {token}"}
        resp = await client.get(
            f"{self.api_base_url}/drive/v3/files",
            headers=headers,
            params={
                "q": query,
                "fields": "files(id,name)",
                "pageSize": "1",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google Drive 查询目录「{name}」失败（HTTP {resp.status_code}）：{resp.text[:250]}")
        files = resp.json().get("files") or []
        if files and files[0].get("id"):
            fid = str(files[0]["id"])
            _FOLDER_CACHE[cache_key] = fid
            return fid

        create_resp = await client.post(
            f"{self.api_base_url}/drive/v3/files",
            headers={**headers, "Content-Type": "application/json"},
            params={"fields": "id,name", "supportsAllDrives": "true"},
            json={"name": name, "mimeType": _FOLDER_MIME, "parents": [parent_id]},
        )
        if create_resp.status_code not in (200, 201):
            raise RuntimeError(f"Google Drive 创建目录「{name}」失败（HTTP {create_resp.status_code}）：{create_resp.text[:250]}")
        fid = str(create_resp.json().get("id") or "")
        if not fid:
            raise RuntimeError(f"Google Drive 创建目录「{name}」未返回 ID。")
        _FOLDER_CACHE[cache_key] = fid
        return fid

    async def _ensure_folder_path(self, client: httpx.AsyncClient, token: str, full_rel_dir: str) -> str:
        parent_id = self.root_folder_id
        if not full_rel_dir:
            return parent_id
        for seg in full_rel_dir.split("/"):
            if seg:
                parent_id = await self._find_or_create_folder(client, token, parent_id, seg)
        return parent_id

    async def _find_file_in_folder(
        self,
        client: httpx.AsyncClient,
        token: str,
        folder_id: str,
        filename: str,
    ) -> dict[str, Any] | None:
        escaped_name = _escape_drive_query(filename)
        escaped_parent = _escape_drive_query(folder_id)
        query = f"name='{escaped_name}' and '{escaped_parent}' in parents and mimeType!='{_FOLDER_MIME}' and trashed=false"
        resp = await client.get(
            f"{self.api_base_url}/drive/v3/files",
            headers={"Authorization": f"Bearer {token}"},
            params={
                "q": query,
                "fields": "files(id,name,webViewLink,webContentLink,md5Checksum,size)",
                "pageSize": "1",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google Drive 查询文件「{filename}」失败（HTTP {resp.status_code}）：{resp.text[:250]}")
        files = resp.json().get("files") or []
        return files[0] if files else None

    async def _upload_multipart(
        self,
        client: httpx.AsyncClient,
        token: str,
        *,
        existing_id: str | None,
        folder_id: str,
        filename: str,
        req: UploadRequest,
    ) -> dict[str, Any]:
        boundary = f"geefox_{uuid.uuid4().hex}"
        meta: dict[str, Any] = {"name": filename}
        if not existing_id:
            meta["parents"] = [folder_id]
        raw_bytes = await asyncio.to_thread(req.local_path.read_bytes)
        body = (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta, ensure_ascii=False)}\r\n"
            f"--{boundary}\r\n"
            f"Content-Type: {req.mime_type or 'application/octet-stream'}\r\n\r\n"
        ).encode("utf-8") + raw_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        }
        params = {
            "uploadType": "multipart",
            "fields": "id,name,webViewLink,webContentLink,size,md5Checksum",
            "supportsAllDrives": "true",
        }
        if existing_id:
            url = f"{self.api_base_url}/upload/drive/v3/files/{quote(existing_id, safe='')}"
            resp = await client.patch(url, headers=headers, params=params, content=body)
        else:
            url = f"{self.api_base_url}/upload/drive/v3/files"
            resp = await client.post(url, headers=headers, params=params, content=body)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Google Drive 上传失败（HTTP {resp.status_code}）：{resp.text[:300]}")
        return resp.json()

    async def _upload_resumable(
        self,
        client: httpx.AsyncClient,
        token: str,
        *,
        existing_id: str | None,
        folder_id: str,
        filename: str,
        req: UploadRequest,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {"name": filename}
        if not existing_id:
            meta["parents"] = [folder_id]
        init_headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": req.mime_type or "application/octet-stream",
            "X-Upload-Content-Length": str(req.size_bytes),
        }
        params = {
            "uploadType": "resumable",
            "fields": "id,name,webViewLink,webContentLink,size,md5Checksum",
            "supportsAllDrives": "true",
        }
        if existing_id:
            init_url = f"{self.api_base_url}/upload/drive/v3/files/{quote(existing_id, safe='')}"
            init_resp = await client.patch(init_url, headers=init_headers, params=params, json=meta)
        else:
            init_url = f"{self.api_base_url}/upload/drive/v3/files"
            init_resp = await client.post(init_url, headers=init_headers, params=params, json=meta)
        if init_resp.status_code not in (200, 201):
            raise RuntimeError(f"Google Drive 初始化断点续传失败（HTTP {init_resp.status_code}）：{init_resp.text[:300]}")
        session_url = init_resp.headers.get("location") or init_resp.headers.get("Location") or ""
        if not session_url:
            raise RuntimeError("Google Drive 初始化断点续传未返回 Location。")

        total = req.size_bytes
        if total == 0:
            put_resp = await client.put(
                session_url,
                headers={"Content-Length": "0", "Content-Range": "bytes */0"},
                content=b"",
            )
            if put_resp.status_code not in (200, 201):
                raise RuntimeError(f"Google Drive 上传空文件失败（HTTP {put_resp.status_code}）：{put_resp.text[:250]}")
            return put_resp.json()

        fp = await asyncio.to_thread(req.local_path.open, "rb")
        try:
            offset = 0
            while offset < total:
                chunk = await asyncio.to_thread(fp.read, self.chunk_size)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                put_resp = await client.put(
                    session_url,
                    headers={
                        "Content-Type": req.mime_type or "application/octet-stream",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total}",
                    },
                    content=chunk,
                )
                if put_resp.status_code in (200, 201):
                    return put_resp.json()
                if put_resp.status_code == 308:
                    offset = end + 1
                    continue
                raise RuntimeError(f"Google Drive 分块上传失败（HTTP {put_resp.status_code}）：{put_resp.text[:300]}")
        finally:
            await asyncio.to_thread(fp.close)
        raise RuntimeError("Google Drive 断点续传意外结束，未收到完成回执。")

    async def _make_file_public(self, client: httpx.AsyncClient, token: str, file_id: str) -> None:
        resp = await client.post(
            f"{self.api_base_url}/drive/v3/files/{quote(file_id, safe='')}/permissions",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            params={"supportsAllDrives": "true"},
            json={"role": "reader", "type": "anyone"},
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Google Drive 设置公开读取权限失败（HTTP {resp.status_code}）：{resp.text[:250]}")

    async def upload_file(self, req: UploadRequest) -> UploadResult:
        token_seed = req.sha256[:8] if req.sha256 else uuid.uuid4().hex[:8]
        final_name = apply_conflict_filename(req.filename, req.conflict_policy, token_seed)
        full_rel_dir = join_remote_path(self.root_path, normalize_rel_dir(req.relative_dir))
        display_path = join_remote_path(full_rel_dir, final_name)

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            token = await self._get_access_token(client)
            folder_id = await self._ensure_folder_path(client, token, full_rel_dir)

            existing_id: str | None = None
            if req.conflict_policy in ("skip", "overwrite"):
                existing = await self._find_file_in_folder(client, token, folder_id, final_name)
                if existing and existing.get("id"):
                    existing_id = str(existing["id"])
                    if req.conflict_policy == "skip":
                        url = str(
                            existing.get("webViewLink")
                            or existing.get("webContentLink")
                            or f"https://drive.google.com/file/d/{existing_id}/view"
                        )
                        return UploadResult(
                            provider=self.provider,
                            remote_path=display_path,
                            remote_url=url,
                            bucket_or_drive=self.root_folder_id,
                            etag=str(existing.get("md5Checksum") or ""),
                            file_id=existing_id,
                            skipped=True,
                        )

            if req.size_bytes > self.resumable_threshold:
                meta = await self._upload_resumable(
                    client, token, existing_id=existing_id, folder_id=folder_id, filename=final_name, req=req
                )
            else:
                meta = await self._upload_multipart(
                    client, token, existing_id=existing_id, folder_id=folder_id, filename=final_name, req=req
                )

            file_id = str(meta.get("id") or "")
            if self.make_public and file_id:
                await self._make_file_public(client, token, file_id)

        remote_url = str(
            meta.get("webViewLink")
            or meta.get("webContentLink")
            or (f"https://drive.google.com/file/d/{file_id}/view" if file_id else "")
        )
        return UploadResult(
            provider=self.provider,
            remote_path=display_path,
            remote_url=remote_url,
            bucket_or_drive=self.root_folder_id,
            etag=str(meta.get("md5Checksum") or ""),
            file_id=file_id,
        )

    async def test_connection(self) -> str:
        async with httpx.AsyncClient(
            timeout=12.0,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            token = await self._get_access_token(client, force_refresh=True)
            about_resp = await client.get(
                f"{self.api_base_url}/drive/v3/about",
                headers={"Authorization": f"Bearer {token}"},
                params={"fields": "user(emailAddress,displayName)"},
            )
            if about_resp.status_code >= 400:
                raise RuntimeError(f"Google Drive 鉴权校验失败（HTTP {about_resp.status_code}）：{about_resp.text[:250]}")
            user = about_resp.json().get("user") or {}
            email = str(user.get("emailAddress") or user.get("displayName") or "已授权账号")

            if self.root_folder_id and self.root_folder_id != "root":
                folder_resp = await client.get(
                    f"{self.api_base_url}/drive/v3/files/{quote(self.root_folder_id, safe='')}",
                    headers={"Authorization": f"Bearer {token}"},
                    params={"fields": "id,name", "supportsAllDrives": "true"},
                )
                if folder_resp.status_code >= 400:
                    raise RuntimeError(
                        f"Google Drive 无法访问根目录 ID「{self.root_folder_id}」（HTTP {folder_resp.status_code}）。"
                    )
                fname = str(folder_resp.json().get("name") or self.root_folder_id)
                return f"Google Drive 已连接（{email} · 目录：{fname}）"
            return f"Google Drive 已连接（{email}）"

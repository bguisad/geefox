"""Pure-httpx S3-compatible object storage driver with AWS SigV4, Multipart Upload & Presigned URLs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
import uuid
import xml.etree.ElementTree as ET

import httpx

from .base import (
    StorageBackend,
    UploadRequest,
    UploadResult,
    apply_conflict_filename,
    join_remote_path,
    normalize_rel_dir,
)

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_MIN_PART_SIZE = 5 * 1024 * 1024


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _derive_signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _encode_uri_path(path: str) -> str:
    if not path:
        return "/"
    encoded = quote(path, safe="/-_.~")
    return encoded if encoded.startswith("/") else "/" + encoded


def _encode_query_component(val: str) -> str:
    return quote(str(val), safe="-_.~")


def _canonical_query(params: dict[str, str] | list[tuple[str, str]] | None) -> str:
    if not params:
        return ""
    items = list(params.items()) if isinstance(params, dict) else list(params)
    encoded = sorted((_encode_query_component(k), _encode_query_component(v)) for k, v in items)
    return "&".join(f"{k}={v}" for k, v in encoded)


def _format_host_header(scheme: str, hostname: str, port: int | None) -> str:
    host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port is None:
        return host
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return host
    return f"{host}:{port}"


def sign_s3_headers(
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    payload_hash: str,
    access_key: str,
    secret_key: str,
    region: str,
    query_params: dict[str, str] | list[tuple[str, str]] | None = None,
    service: str = "s3",
    session_token: str = "",
    now: datetime | None = None,
) -> dict[str, str]:
    """Compute AWS Signature Version 4 headers for an S3 HTTP request."""
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")

    parsed = urlsplit(url)
    host_hdr = _format_host_header(parsed.scheme, parsed.hostname or "", parsed.port)

    req_headers: dict[str, str] = {k: str(v) for k, v in headers.items()}
    req_headers["Host"] = host_hdr
    req_headers["x-amz-date"] = amz_date
    req_headers["x-amz-content-sha256"] = payload_hash
    if session_token:
        req_headers["x-amz-security-token"] = session_token

    canonical_map = {k.lower(): " ".join(str(v).strip().split()) for k, v in req_headers.items()}
    sorted_keys = sorted(canonical_map.keys())
    canonical_headers = "".join(f"{k}:{canonical_map[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_uri = _encode_uri_path(parsed.path)
    canonical_qs = _canonical_query(query_params)
    canonical_request = "\n".join(
        [method.upper(), canonical_uri, canonical_qs, canonical_headers, signed_headers, payload_hash]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, credential_scope, _sha256_hex(canonical_request.encode("utf-8"))]
    )
    signing_key = _derive_signing_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    req_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return req_headers


def presign_s3_get_url(
    url: str,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    expires_seconds: int = 3600,
    session_token: str = "",
    service: str = "s3",
    now: datetime | None = None,
) -> str:
    """Generate an AWS SigV4 presigned GET URL."""
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    expires = max(1, min(604800, int(expires_seconds)))

    parsed = urlsplit(url)
    host_hdr = _format_host_header(parsed.scheme, parsed.hostname or "", parsed.port)
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"

    params: list[tuple[str, str]] = [
        ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
        ("X-Amz-Credential", f"{access_key}/{credential_scope}"),
        ("X-Amz-Date", amz_date),
        ("X-Amz-Expires", str(expires)),
        ("X-Amz-SignedHeaders", "host"),
    ]
    if session_token:
        params.append(("X-Amz-Security-Token", session_token))

    canonical_uri = _encode_uri_path(parsed.path)
    canonical_qs = _canonical_query(params)
    canonical_request = "\n".join(
        ["GET", canonical_uri, canonical_qs, f"host:{host_hdr}\n", "host", "UNSIGNED-PAYLOAD"]
    )
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, credential_scope, _sha256_hex(canonical_request.encode("utf-8"))]
    )
    signing_key = _derive_signing_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    base = f"{parsed.scheme}://{host_hdr}{canonical_uri}"
    return f"{base}?{canonical_qs}&X-Amz-Signature={signature}"


def _xml_find_text(xml_bytes: bytes, tag_local: str) -> str:
    root = ET.fromstring(xml_bytes)
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag
        if tag == tag_local and elem.text:
            return elem.text.strip()
    return ""


def _s3_error_detail(resp: httpx.Response) -> str:
    text = resp.text[:400] if resp.content else ""
    code = ""
    message = ""
    if text.lstrip().startswith("<"):
        try:
            code = _xml_find_text(resp.content, "Code")
            message = _xml_find_text(resp.content, "Message")
        except ET.ParseError:
            pass
    if code or message:
        return f"HTTP {resp.status_code} ({code}: {message})"
    return f"HTTP {resp.status_code}: {text}".strip(": ")


class S3StorageBackend(StorageBackend):
    provider = "s3"

    def __init__(self, values: dict[str, Any]) -> None:
        raw_endpoint = str(values.get("endpoint") or "").strip()
        if not raw_endpoint:
            raise ValueError("S3 存储缺少 Endpoint 地址。")
        if not raw_endpoint.startswith(("http://", "https://")):
            raw_endpoint = f"https://{raw_endpoint}"
        parsed = urlsplit(raw_endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"无效的 S3 Endpoint：{raw_endpoint}")

        self.endpoint = raw_endpoint.rstrip("/")
        self._endpoint_parsed = parsed
        self.region = str(values.get("region") or "us-east-1").strip() or "us-east-1"
        self.bucket = str(values.get("bucket") or "").strip()
        if not self.bucket:
            raise ValueError("S3 存储缺少 Bucket 名称。")
        self.access_key = str(values.get("accessKeyId") or "").strip()
        self.secret_key = str(values.get("secretAccessKey") or "").strip()
        if not self.access_key or not self.secret_key:
            raise ValueError("S3 存储缺少 Access Key ID 或 Secret Access Key。")
        self.session_token = str(values.get("sessionToken") or "").strip()
        self.path_prefix = normalize_rel_dir(str(values.get("pathPrefix") or ""))
        self.force_path_style = bool(values.get("forcePathStyle", True))
        self.public_base_url = str(values.get("publicBaseUrl") or "").strip().rstrip("/")
        self.presign_expires_seconds = max(0, int(values.get("presignExpiresSeconds") or 0))
        self.acl = str(values.get("acl") or "").strip()
        self.verify_ssl = bool(values.get("verifySsl", True))
        self.timeout_seconds = max(5.0, float(values.get("timeoutSeconds") or 60.0))
        self.multipart_threshold_bytes = max(1, int(values.get("multipartThresholdMb") or 16)) * 1024 * 1024
        self.part_size_bytes = max(_MIN_PART_SIZE, int(values.get("partSizeMb") or 8) * 1024 * 1024)

    def _build_url(self, key: str = "") -> str:
        p = self._endpoint_parsed
        base_path = p.path.rstrip("/")
        encoded_key = quote(key.lstrip("/"), safe="/-_.~") if key else ""
        if self.force_path_style:
            host = _format_host_header(p.scheme, p.hostname or "", p.port)
            parts = [base_path, self.bucket]
            if encoded_key:
                parts.append(encoded_key)
            path = "/" + "/".join(x.strip("/") for x in parts if x.strip("/"))
            return f"{p.scheme}://{host}{path}"
        host_base = f"{self.bucket}.{p.hostname}"
        host = _format_host_header(p.scheme, host_base, p.port)
        parts = [base_path]
        if encoded_key:
            parts.append(encoded_key)
        path = "/" + "/".join(x.strip("/") for x in parts if x.strip("/"))
        return f"{p.scheme}://{host}{path}"

    def _build_remote_url(self, key: str, object_url: str) -> str:
        if self.public_base_url:
            encoded_key = quote(key.lstrip("/"), safe="/-_.~")
            return f"{self.public_base_url}/{encoded_key}"
        if self.presign_expires_seconds > 0:
            return presign_s3_get_url(
                object_url,
                access_key=self.access_key,
                secret_key=self.secret_key,
                region=self.region,
                expires_seconds=self.presign_expires_seconds,
                session_token=self.session_token,
            )
        return object_url

    def _sign(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        payload_hash: str = _EMPTY_SHA256,
        query_params: dict[str, str] | list[tuple[str, str]] | None = None,
    ) -> dict[str, str]:
        return sign_s3_headers(
            method,
            url,
            headers or {},
            payload_hash=payload_hash,
            access_key=self.access_key,
            secret_key=self.secret_key,
            region=self.region,
            query_params=query_params,
            session_token=self.session_token,
        )

    async def _head_exists(self, client: httpx.AsyncClient, object_url: str) -> bool:
        hdrs = self._sign("HEAD", object_url)
        resp = await client.head(object_url, headers=hdrs)
        if resp.status_code == 200:
            return True
        if resp.status_code == 404:
            return False
        if resp.status_code in (401, 403):
            raise RuntimeError(f"S3 检查文件存在失败（鉴权拒绝）：{_s3_error_detail(resp)}")
        return False

    async def _put_single(
        self,
        client: httpx.AsyncClient,
        object_url: str,
        req: UploadRequest,
    ) -> str:
        payload_hash = req.sha256
        if not payload_hash:
            def _hash_file() -> str:
                h = hashlib.sha256()
                with req.local_path.open("rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                return h.hexdigest()

            payload_hash = await asyncio.to_thread(_hash_file)

        base_headers: dict[str, str] = {
            "Content-Type": req.mime_type or "application/octet-stream",
            "Content-Length": str(req.size_bytes),
        }
        if self.acl:
            base_headers["x-amz-acl"] = self.acl
        hdrs = self._sign("PUT", object_url, base_headers, payload_hash=payload_hash)

        raw = await asyncio.to_thread(req.local_path.read_bytes)
        resp = await client.put(object_url, headers=hdrs, content=raw)
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(f"S3 上传失败：{_s3_error_detail(resp)}")
        return resp.headers.get("etag", "")

    async def _put_multipart(
        self,
        client: httpx.AsyncClient,
        object_url: str,
        req: UploadRequest,
    ) -> str:
        init_params = [("uploads", "")]
        init_headers: dict[str, str] = {"Content-Type": req.mime_type or "application/octet-stream"}
        if self.acl:
            init_headers["x-amz-acl"] = self.acl
        hdrs = self._sign("POST", object_url, init_headers, query_params=init_params)
        init_resp = await client.post(f"{object_url}?uploads=", headers=hdrs)
        if init_resp.status_code not in (200, 201):
            raise RuntimeError(f"S3 初始化分片上传失败：{_s3_error_detail(init_resp)}")
        upload_id = _xml_find_text(init_resp.content, "UploadId")
        if not upload_id:
            raise RuntimeError("S3 初始化分片上传未返回 UploadId。")

        parts: list[tuple[int, str]] = []
        try:
            fp = await asyncio.to_thread(req.local_path.open, "rb")
            try:
                part_no = 1
                while True:
                    chunk = await asyncio.to_thread(fp.read, self.part_size_bytes)
                    if not chunk:
                        break
                    part_params = [("partNumber", str(part_no)), ("uploadId", upload_id)]
                    part_hash = _sha256_hex(chunk)
                    p_hdrs = self._sign(
                        "PUT",
                        object_url,
                        {"Content-Length": str(len(chunk))},
                        payload_hash=part_hash,
                        query_params=part_params,
                    )
                    p_url = f"{object_url}?partNumber={part_no}&uploadId={_encode_query_component(upload_id)}"
                    p_resp = await client.put(p_url, headers=p_hdrs, content=chunk)
                    if p_resp.status_code not in (200, 201):
                        raise RuntimeError(f"S3 分片 {part_no} 上传失败：{_s3_error_detail(p_resp)}")
                    etag = p_resp.headers.get("etag", "")
                    parts.append((part_no, etag))
                    part_no += 1
            finally:
                await asyncio.to_thread(fp.close)

            xml_parts = "".join(
                f"<Part><PartNumber>{num}</PartNumber><ETag>{etag}</ETag></Part>" for num, etag in parts
            )
            complete_body = f"<CompleteMultipartUpload>{xml_parts}</CompleteMultipartUpload>".encode("utf-8")
            complete_params = [("uploadId", upload_id)]
            c_hdrs = self._sign(
                "POST",
                object_url,
                {"Content-Type": "application/xml", "Content-Length": str(len(complete_body))},
                payload_hash=_sha256_hex(complete_body),
                query_params=complete_params,
            )
            c_url = f"{object_url}?uploadId={_encode_query_component(upload_id)}"
            c_resp = await client.post(c_url, headers=c_hdrs, content=complete_body)
            if c_resp.status_code not in (200, 201):
                raise RuntimeError(f"S3 完成分片上传失败：{_s3_error_detail(c_resp)}")
            return _xml_find_text(c_resp.content, "ETag") or c_resp.headers.get("etag", "")
        except Exception:
            try:
                abort_params = [("uploadId", upload_id)]
                a_hdrs = self._sign("DELETE", object_url, query_params=abort_params)
                a_url = f"{object_url}?uploadId={_encode_query_component(upload_id)}"
                await client.delete(a_url, headers=a_hdrs)
            except Exception:
                pass
            raise

    async def upload_file(self, req: UploadRequest) -> UploadResult:
        token = req.sha256[:8] if req.sha256 else uuid.uuid4().hex[:8]
        final_name = apply_conflict_filename(req.filename, req.conflict_policy, token)
        rel_dir = normalize_rel_dir(req.relative_dir)
        key = join_remote_path(self.path_prefix, rel_dir, final_name)
        object_url = self._build_url(key)

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            if req.conflict_policy == "skip" and await self._head_exists(client, object_url):
                return UploadResult(
                    provider=self.provider,
                    remote_path=key,
                    remote_url=self._build_remote_url(key, object_url),
                    bucket_or_drive=self.bucket,
                    skipped=True,
                )

            if req.size_bytes >= self.multipart_threshold_bytes:
                etag = await self._put_multipart(client, object_url, req)
            else:
                etag = await self._put_single(client, object_url, req)

        return UploadResult(
            provider=self.provider,
            remote_path=key,
            remote_url=self._build_remote_url(key, object_url),
            bucket_or_drive=self.bucket,
            etag=etag,
        )

    async def test_connection(self) -> str:
        bucket_url = self._build_url("")
        async with httpx.AsyncClient(
            timeout=10.0,
            verify=self.verify_ssl,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            head_hdrs = self._sign("HEAD", bucket_url)
            resp = await client.head(bucket_url, headers=head_hdrs)
            if resp.status_code == 200:
                return f"S3 存储桶可达：{self.bucket} ({self.region})"
            if resp.status_code in (405, 501):
                params = [("list-type", "2"), ("max-keys", "1")]
                get_hdrs = self._sign("GET", bucket_url, query_params=params)
                g_resp = await client.get(f"{bucket_url}?list-type=2&max-keys=1", headers=get_hdrs)
                if g_resp.status_code == 200:
                    return f"S3 存储桶可达：{self.bucket} ({self.region})"
                raise RuntimeError(f"S3 连通性检查失败：{_s3_error_detail(g_resp)}")
            if resp.status_code in (401, 403):
                raise RuntimeError(f"S3 鉴权失败，请检查 Access Key / Secret Key / Region：{_s3_error_detail(resp)}")
            if resp.status_code == 404:
                raise RuntimeError(f"S3 存储桶不存在：{self.bucket}")
            raise RuntimeError(f"S3 连通性检查失败：{_s3_error_detail(resp)}")

"""CloudDrive2 native gRPC storage driver (`h2` h2c / TLS h2 + optional `grpc_web` HTTP/1.1)."""

from __future__ import annotations

import asyncio
import ssl
from typing import Any
from urllib.parse import quote, unquote, urlsplit
import uuid

import h2.config
import h2.connection
import h2.events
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
from .cd2_proto import (
    decode_cloud_drive_file,
    decode_create_file_result,
    decode_create_folder_result,
    decode_file_operation_result,
    decode_jwt_token,
    decode_system_info,
    decode_write_file_result,
    encode_close_file_request,
    encode_create_file_request,
    encode_create_folder_request,
    encode_file_request,
    encode_find_file_by_path_request,
    encode_get_token_request,
    encode_write_file_request,
    pack_grpc_frame,
    unpack_grpc_frames,
)

_SERVICE_PREFIX = "/clouddrive.CloudDriveFileSrv"
_MAX_H2_FRAME_READ = 65536


class GrpcError(RuntimeError):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.grpc_message = message
        super().__init__(f"gRPC 错误 ({status_code}): {message or '调用失败'}")


def _normalize_cd2_dir(raw: str) -> str:
    norm = normalize_rel_dir(raw)
    return f"/{norm}" if norm else "/"


def _split_authority(scheme: str, hostname: str, port: int | None) -> str:
    host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port is None:
        return host
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return host
    return f"{host}:{port}"


class CloudDrive2GrpcClient:
    """Minimal async unary gRPC client supporting both native HTTP/2 (`h2c`/`h2`) and `grpc_web`."""

    def __init__(
        self,
        endpoint: str,
        *,
        transport: str = "grpc",
        verify_ssl: bool = True,
        timeout_seconds: float = 60.0,
    ) -> None:
        raw = str(endpoint or "").strip().rstrip("/")
        if not raw:
            raise ValueError("CloudDrive2 缺少服务地址（如 http://127.0.0.1:19798）。")
        if not raw.startswith(("http://", "https://")):
            raw = f"http://{raw}"
        parsed = urlsplit(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"无效的 CloudDrive2 地址：{raw}")

        self.endpoint = raw
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.authority = _split_authority(self.scheme, self.host, parsed.port)
        self.transport = "grpc_web" if str(transport).strip().lower() == "grpc_web" else "grpc"
        self.verify_ssl = verify_ssl
        self.timeout_seconds = max(5.0, float(timeout_seconds))

    async def call_unary(self, method: str, payload: bytes, *, token: str = "") -> bytes:
        rpc_path = f"{self.base_path}{_SERVICE_PREFIX}/{method}"
        if self.transport == "grpc_web":
            return await self._call_grpc_web(rpc_path, payload, token=token)
        return await self._call_h2_grpc(rpc_path, payload, token=token)

    async def _call_grpc_web(self, rpc_path: str, payload: bytes, *, token: str = "") -> bytes:
        url = f"{self.scheme}://{self.authority}{rpc_path}"
        headers = {
            "Content-Type": "application/grpc-web+proto",
            "Accept": "application/grpc-web+proto",
            "X-Grpc-Web": "1",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        framed = pack_grpc_frame(payload)
        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            verify=self.verify_ssl,
            trust_env=False,
        ) as client:
            resp = await client.post(url, headers=headers, content=framed)
        if resp.status_code != 200:
            raise GrpcError(resp.status_code, f"HTTP {resp.status_code}: {resp.text[:200]}")

        msg_bytes, trailers = unpack_grpc_frames(resp.content)
        status_raw = trailers.get("grpc-status") or resp.headers.get("grpc-status") or "0"
        status_msg = trailers.get("grpc-message") or unquote(resp.headers.get("grpc-message") or "")
        try:
            code = int(status_raw)
        except ValueError:
            code = 2
        if code != 0:
            raise GrpcError(code, status_msg)
        return msg_bytes

    async def _call_h2_grpc(self, rpc_path: str, payload: bytes, *, token: str = "") -> bytes:
        async def _exchange() -> bytes:
            ssl_ctx: ssl.SSLContext | None = None
            if self.scheme == "https":
                if self.verify_ssl:
                    ssl_ctx = ssl.create_default_context()
                else:
                    ssl_ctx = ssl.create_default_context()
                    ssl_ctx.check_hostname = False
                    ssl_ctx.verify_mode = ssl.CERT_NONE
                ssl_ctx.set_alpn_protocols(["h2"])

            reader, writer = await asyncio.open_connection(self.host, self.port, ssl=ssl_ctx)
            try:
                conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=True))
                conn.initiate_connection()
                writer.write(conn.data_to_send())
                await writer.drain()

                stream_id = conn.get_next_available_stream_id()
                req_headers: list[tuple[str, str]] = [
                    (":method", "POST"),
                    (":scheme", self.scheme),
                    (":authority", self.authority),
                    (":path", rpc_path),
                    ("content-type", "application/grpc"),
                    ("te", "trailers"),
                    ("grpc-encoding", "identity"),
                    ("user-agent", "geefox-actuator-grpc/1.0"),
                ]
                if token:
                    req_headers.append(("authorization", f"Bearer {token}"))

                framed = pack_grpc_frame(payload)
                conn.send_headers(stream_id, req_headers, end_stream=False)
                writer.write(conn.data_to_send())
                await writer.drain()

                # Send request body respecting HTTP/2 flow control windows
                offset = 0
                total = len(framed)
                while offset < total:
                    window = conn.local_flow_control_window(stream_id)
                    max_frame = conn.max_outbound_frame_size
                    if window <= 0:
                        raw_in = await reader.read(_MAX_H2_FRAME_READ)
                        if not raw_in:
                            raise RuntimeError("CloudDrive2 gRPC 连接在发送数据期间被意外关闭。")
                        conn.receive_data(raw_in)
                        out_ack = conn.data_to_send()
                        if out_ack:
                            writer.write(out_ack)
                            await writer.drain()
                        continue
                    chunk_len = min(window, max_frame, total - offset)
                    end_now = (offset + chunk_len) >= total
                    conn.send_data(stream_id, framed[offset:offset + chunk_len], end_stream=end_now)
                    offset += chunk_len
                    writer.write(conn.data_to_send())
                    await writer.drain()

                if total == 0:
                    conn.end_stream(stream_id)
                    writer.write(conn.data_to_send())
                    await writer.drain()

                resp_headers: dict[str, str] = {}
                resp_trailers: dict[str, str] = {}
                resp_data = bytearray()
                stream_ended = False

                while not stream_ended:
                    raw_in = await reader.read(_MAX_H2_FRAME_READ)
                    if not raw_in:
                        break
                    events = conn.receive_data(raw_in)
                    for ev in events:
                        if isinstance(ev, h2.events.ResponseReceived) and ev.stream_id == stream_id:
                            for k, v in ev.headers:
                                ks = k.decode("ascii", errors="ignore").lower() if isinstance(k, bytes) else k.lower()
                                vs = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v
                                resp_headers[ks] = vs
                        elif isinstance(ev, h2.events.TrailersReceived) and ev.stream_id == stream_id:
                            for k, v in ev.headers:
                                ks = k.decode("ascii", errors="ignore").lower() if isinstance(k, bytes) else k.lower()
                                vs = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v
                                resp_trailers[ks] = vs
                        elif isinstance(ev, h2.events.DataReceived) and ev.stream_id == stream_id:
                            resp_data.extend(ev.data)
                            if ev.flow_controlled_length:
                                conn.acknowledge_received_data(ev.flow_controlled_length, stream_id)
                        elif isinstance(ev, h2.events.StreamEnded) and ev.stream_id == stream_id:
                            stream_ended = True
                        elif isinstance(ev, h2.events.StreamReset) and ev.stream_id == stream_id:
                            raise GrpcError(14, f"gRPC stream 被远端重置 (code={ev.error_code})")
                        elif isinstance(ev, h2.events.ConnectionTerminated):
                            raise GrpcError(14, f"gRPC 连接被远端终止 (code={ev.error_code})")

                    out_bytes = conn.data_to_send()
                    if out_bytes:
                        writer.write(out_bytes)
                        await writer.drain()

                try:
                    conn.close_connection()
                    out_close = conn.data_to_send()
                    if out_close:
                        writer.write(out_close)
                        await writer.drain()
                except Exception:
                    pass

                http_status = resp_headers.get(":status", "200")
                if http_status != "200":
                    raise GrpcError(14, f"CloudDrive2 gRPC 返回 HTTP {http_status}")

                grpc_status_str = resp_trailers.get("grpc-status") or resp_headers.get("grpc-status") or ""
                grpc_message = unquote(resp_trailers.get("grpc-message") or resp_headers.get("grpc-message") or "")
                if not grpc_status_str:
                    if not stream_ended:
                        raise GrpcError(14, "CloudDrive2 gRPC 未收到结束帧与 grpc-status。")
                    grpc_status = 0
                else:
                    grpc_status = int(grpc_status_str)
                if grpc_status != 0:
                    raise GrpcError(grpc_status, grpc_message)

                if not resp_data:
                    return b""
                msg_bytes, _ = unpack_grpc_frames(bytes(resp_data))
                return msg_bytes
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

        return await asyncio.wait_for(_exchange(), timeout=self.timeout_seconds)


class CloudDrive2GrpcStorageBackend(StorageBackend):
    provider = "clouddrive2_grpc"

    def __init__(self, values: dict[str, Any]) -> None:
        self.endpoint = str(values.get("cd2Endpoint") or values.get("endpoint") or "http://127.0.0.1:19798").strip()
        self.transport = str(values.get("cd2Transport") or "grpc").strip().lower()
        self.auth_mode = str(values.get("cd2AuthMode") or "token").strip().lower()
        self.api_token = str(values.get("apiToken") or "").strip()
        self.username = str(values.get("cd2Username") or values.get("username") or "").strip()
        self.password = str(values.get("cd2Password") or values.get("password") or "")
        self.totp_code = str(values.get("totpCode") or "").strip()
        self.root_path = _normalize_cd2_dir(str(values.get("cd2RootPath") or values.get("rootPath") or "/"))
        self.public_base_url = str(values.get("publicBaseUrl") or "").strip().rstrip("/")
        self.chunk_size_bytes = max(64 * 1024, int(values.get("chunkSizeMb") or 4) * 1024 * 1024)
        self.verify_ssl = bool(values.get("verifySsl", True))
        self.timeout_seconds = max(5.0, float(values.get("timeoutSeconds") or 60.0))

        if self.auth_mode == "token" and not self.api_token:
            raise ValueError("CloudDrive2 API Token 模式缺少 apiToken。")
        if self.auth_mode == "password" and (not self.username or not self.password):
            raise ValueError("CloudDrive2 账号密码模式缺少用户名或密码。")
        if self.auth_mode not in ("token", "password"):
            raise ValueError(f"不支持的 CloudDrive2 鉴权模式：{self.auth_mode}")

        self._client = CloudDrive2GrpcClient(
            self.endpoint,
            transport=self.transport,
            verify_ssl=self.verify_ssl,
            timeout_seconds=self.timeout_seconds,
        )
        self._cached_jwt = ""

    async def _get_token(self, *, force_refresh: bool = False) -> str:
        if self.auth_mode == "token":
            return self.api_token
        if self._cached_jwt and not force_refresh:
            return self._cached_jwt
        req = encode_get_token_request(self.username, self.password, self.totp_code)
        raw = await self._client.call_unary("GetToken", req)
        res = decode_jwt_token(raw)
        if not res["success"] or not res["token"]:
            raise RuntimeError(f"CloudDrive2 登录失败：{res['errorMessage'] or '未返回 JWT Token'}")
        self._cached_jwt = res["token"]
        return self._cached_jwt

    async def _find_file(self, parent_path: str, name: str, token: str) -> dict[str, Any] | None:
        try:
            raw = await self._client.call_unary(
                "FindFileByPath",
                encode_find_file_by_path_request(parent_path, name),
                token=token,
            )
            info = decode_cloud_drive_file(raw)
            if info.get("id") or info.get("fullPathName"):
                return info
            return None
        except GrpcError as exc:
            # NOT_FOUND = 5
            if exc.status_code == 5:
                return None
            msg_low = exc.grpc_message.lower()
            if "not found" in msg_low or "does not exist" in msg_low or "不存在" in exc.grpc_message:
                return None
            raise

    async def _ensure_folder(self, full_dir: str, token: str) -> None:
        norm = normalize_rel_dir(full_dir)
        if not norm:
            return
        parent = "/"
        for seg in norm.split("/"):
            existing = await self._find_file(parent, seg, token)
            if existing:
                parent = "/" + join_remote_path(parent, seg)
                continue
            raw = await self._client.call_unary(
                "CreateFolder",
                encode_create_folder_request(parent, seg),
                token=token,
            )
            res = decode_create_folder_result(raw)
            op = res.get("result") or {}
            if not op.get("success", False):
                err = str(op.get("errorMessage") or "")
                low = err.lower()
                if "exist" not in low and "已存在" not in err:
                    raise RuntimeError(f"CloudDrive2 创建目录「{parent}/{seg}」失败：{err or '未知错误'}")
            parent = "/" + join_remote_path(parent, seg)

    def _build_remote_url(self, full_path: str) -> str:
        if self.public_base_url:
            encoded = quote(full_path.lstrip("/"), safe="/-_.~")
            return f"{self.public_base_url}/{encoded}"
        return ""

    async def upload_file(self, req: UploadRequest) -> UploadResult:
        token_seed = req.sha256[:8] if req.sha256 else uuid.uuid4().hex[:8]
        final_name = apply_conflict_filename(req.filename, req.conflict_policy, token_seed)
        target_rel = join_remote_path(self.root_path.lstrip("/"), normalize_rel_dir(req.relative_dir))
        parent_path = f"/{target_rel}" if target_rel else "/"
        full_path = f"/{join_remote_path(target_rel, final_name)}"

        token = await self._get_token()
        await self._ensure_folder(parent_path, token)

        existing = await self._find_file(parent_path, final_name, token)
        if existing:
            if req.conflict_policy == "skip":
                return UploadResult(
                    provider=self.provider,
                    remote_path=full_path,
                    remote_url=self._build_remote_url(full_path),
                    bucket_or_drive=self.root_path,
                    file_id=str(existing.get("id") or ""),
                    skipped=True,
                )
            if req.conflict_policy == "overwrite":
                del_raw = await self._client.call_unary(
                    "DeleteFile",
                    encode_file_request(str(existing.get("fullPathName") or full_path)),
                    token=token,
                )
                del_res = decode_file_operation_result(del_raw)
                if not del_res.get("success", False):
                    raise RuntimeError(f"CloudDrive2 覆盖删除旧文件失败：{del_res.get('errorMessage') or '未知错误'}")

        create_raw = await self._client.call_unary(
            "CreateFile",
            encode_create_file_request(parent_path, final_name),
            token=token,
        )
        file_handle = decode_create_file_result(create_raw).get("fileHandle", 0)
        if not file_handle:
            raise RuntimeError(f"CloudDrive2 CreateFile 未返回有效文件句柄：{full_path}")

        closed = False
        try:
            if req.size_bytes == 0:
                close_raw = await self._client.call_unary(
                    "CloseFile",
                    encode_close_file_request(file_handle),
                    token=token,
                )
                closed = True
                close_res = decode_file_operation_result(close_raw)
                if not close_res.get("success", True):
                    raise RuntimeError(f"CloudDrive2 关闭文件失败：{close_res.get('errorMessage') or ''}")
            else:
                offset = 0
                pending: bytes | None = None
                async for chunk in iter_file_chunks(req.local_path, self.chunk_size_bytes):
                    if pending is not None:
                        w_raw = await self._client.call_unary(
                            "WriteToFile",
                            encode_write_file_request(file_handle, offset, len(pending), pending, close_file=False),
                            token=token,
                        )
                        decode_write_file_result(w_raw)
                        offset += len(pending)
                    pending = chunk

                if pending is not None:
                    w_raw = await self._client.call_unary(
                        "WriteToFile",
                        encode_write_file_request(file_handle, offset, len(pending), pending, close_file=True),
                        token=token,
                    )
                    decode_write_file_result(w_raw)
                    closed = True
                else:
                    await self._client.call_unary("CloseFile", encode_close_file_request(file_handle), token=token)
                    closed = True
        except Exception:
            if not closed:
                try:
                    await self._client.call_unary("CloseFile", encode_close_file_request(file_handle), token=token)
                except Exception:
                    pass
            raise

        return UploadResult(
            provider=self.provider,
            remote_path=full_path,
            remote_url=self._build_remote_url(full_path),
            bucket_or_drive=self.root_path,
            etag=req.sha256[:16] if req.sha256 else "",
        )

    async def test_connection(self) -> str:
        sys_raw = await self._client.call_unary("GetSystemInfo", b"")
        sys_info = decode_system_info(sys_raw)
        token = await self._get_token(force_refresh=True)
        if self.root_path != "/":
            parent = "/" + "/".join(self.root_path.strip("/").split("/")[:-1]) if "/" in self.root_path.strip("/") else "/"
            leaf = self.root_path.strip("/").split("/")[-1]
            found = await self._find_file(parent, leaf, token)
            path_state = "目录已存在" if found else "目录待上传时自动创建"
        else:
            # Verify token accepted by a lightweight call
            await self._find_file("/", "", token)
            path_state = "根目录可访问"
        user_label = sys_info.get("userName") or ("已登录" if sys_info.get("isLogin") else "未登录")
        return f"CloudDrive2 gRPC ({self.transport}) 连接正常 · 账号：{user_label} · {self.root_path}（{path_state}）"

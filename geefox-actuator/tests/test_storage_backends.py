"""Comprehensive unit & integration tests for all GeeFox storage backends."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import struct
import threading
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from asn1crypto import algos, core, keys, pem
from fastapi.testclient import TestClient
import h2.config
import h2.connection
import h2.events
import pytest

from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.models.ir import GFlowEdge, GFlowNode, GFlowWorkflow
from geefox_actuator.node_manager import NodeManagerStore
from geefox_actuator.server.app import create_actuator_app
from geefox_actuator.storage import (
    CloudDrive2GrpcStorageBackend,
    GoogleDriveStorageBackend,
    LocalDirStorageBackend,
    S3StorageBackend,
    UploadRequest,
    WebDavStorageBackend,
    apply_conflict_filename,
    normalize_rel_dir,
    presign_s3_get_url,
    render_remote_dir_template,
    sign_rs256_jwt,
)
from geefox_actuator.storage import cd2_proto
from geefox_actuator.storage import gdrive_oauth


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_upload_req(tmp_path: Path, name: str, data: bytes, *, rel_dir: str = "", conflict: str = "unique_suffix") -> UploadRequest:
    p = tmp_path / name
    p.write_bytes(data)
    return UploadRequest(
        local_path=p,
        filename=name,
        relative_dir=rel_dir,
        mime_type="image/png" if name.endswith(".png") else "application/octet-stream",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        conflict_policy=conflict,  # type: ignore[arg-type]
    )


def _generate_test_rsa_pkcs8_pem() -> tuple[str, int, int]:
    """Generate a tiny deterministic 1024-bit RSA keypair formatted as PKCS#8 PEM for RS256 testing."""
    # Fixed probable primes (512-bit each) for fast, deterministic offline tests
    def _is_prime(n: int) -> bool:
        if n < 2:
            return False
        for small in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
            if n == small:
                return True
            if n % small == 0:
                return False
        d = n - 1
        s = 0
        while d % 2 == 0:
            d //= 2
            s += 1
        for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
            x = pow(a, d, n)
            if x in (1, n - 1):
                continue
            for _ in range(s - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                return False
        return True

    def _next_prime(start: int) -> int:
        cand = start | 1
        while not _is_prime(cand):
            cand += 2
        return cand

    p = _next_prime(int.from_bytes(hashlib.sha256(b"geefox-test-rsa-p").digest() * 2, "big") | (1 << 511))
    q = _next_prime(int.from_bytes(hashlib.sha256(b"geefox-test-rsa-q").digest() * 2, "big") | (1 << 511))
    e = 65537
    n = p * q
    phi = (p - 1) * (q - 1)
    d = pow(e, -1, phi)
    rsa_priv = keys.RSAPrivateKey({
        "version": "two-prime",
        "modulus": n,
        "public_exponent": e,
        "private_exponent": d,
        "prime1": p,
        "prime2": q,
        "exponent1": d % (p - 1),
        "exponent2": d % (q - 1),
        "coefficient": pow(q, -1, p),
    })
    pki = keys.PrivateKeyInfo({
        "version": 0,
        "private_key_algorithm": {
            "algorithm": "rsa",
            "parameters": core.Null(),
        },
        "private_key": rsa_priv,
    })
    pem_bytes = pem.armor("PRIVATE KEY", pki.dump())
    return pem_bytes.decode("ascii"), n, e


# ---------------------------------------------------------------------------
# 1. Path & conflict utilities + local_dir driver
# ---------------------------------------------------------------------------


def test_path_helpers_and_traversal_guard():
    assert normalize_rel_dir(" /a\\b/./c/ ") == "a/b/c"
    assert normalize_rel_dir("") == ""
    with pytest.raises(ValueError, match="越界"):
        normalize_rel_dir("a/../b")
    with pytest.raises(ValueError, match="盘符"):
        normalize_rel_dir("C:/Windows")

    assert apply_conflict_filename("shot.png", "unique_suffix", "abcdef123456") == "shot_abcdef12.png"
    assert apply_conflict_filename("archive.tar.gz", "unique_suffix", "1122334455") == "archive_11223344.tar.gz"
    assert apply_conflict_filename("shot.png", "overwrite", "abcdef12") == "shot.png"
    assert apply_conflict_filename("shot.png", "skip", "abcdef12") == "shot.png"

    rendered = render_remote_dir_template("captures/{{ date }}/{{ slug }}", slug="my_shot")
    assert rendered.startswith("captures/") and rendered.endswith("/my_shot")


@pytest.mark.asyncio
async def test_local_dir_driver_policies_and_probe(tmp_path: Path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    dst_dir = tmp_path / "dst"
    backend = LocalDirStorageBackend(dst_dir)

    probe_msg = await backend.test_connection()
    assert "目录可读写" in probe_msg

    req1 = _make_upload_req(src_dir, "report.png", b"IMG-V1", rel_dir="2026/sub", conflict="overwrite")
    res1 = await backend.upload_file(req1)
    assert not res1.skipped
    assert Path(res1.remote_path).read_bytes() == b"IMG-V1"

    # Skip policy preserves V1
    req2 = _make_upload_req(src_dir, "report.png", b"IMG-V2", rel_dir="2026/sub", conflict="skip")
    res2 = await backend.upload_file(req2)
    assert res2.skipped
    assert Path(res2.remote_path).read_bytes() == b"IMG-V1"

    # Unique suffix keeps both
    req3 = _make_upload_req(src_dir, "report.png", b"IMG-V3", rel_dir="2026/sub", conflict="unique_suffix")
    res3 = await backend.upload_file(req3)
    assert not res3.skipped
    assert Path(res3.remote_path).name != "report.png"
    assert Path(res3.remote_path).read_bytes() == b"IMG-V3"


# ---------------------------------------------------------------------------
# 2. S3 driver (SigV4, PUT, Skip, Multipart, Abort, Presign, Probe)
# ---------------------------------------------------------------------------


def _start_mock_s3():
    objects: dict[str, bytes] = {}
    multiparts: dict[str, tuple[str, dict[int, bytes]]] = {}
    events: list[dict[str, Any]] = []
    aborted: list[str] = []
    fail_part_no: dict[str, int] = {"value": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_sig(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return (
                auth.startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
                and "x-amz-date" in {k.lower() for k in self.headers.keys()}
                and "x-amz-content-sha256" in {k.lower() for k in self.headers.keys()}
            )

        def do_HEAD(self):
            if not self._check_sig():
                self.send_response(403)
                self.end_headers()
                return
            path = urlsplit(self.path).path
            if path in ("/test-bucket", "/test-bucket/"):
                self.send_response(200)
                self.end_headers()
                return
            if path in objects:
                self.send_response(200)
                self.send_header("Content-Length", str(len(objects[path])))
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):
            if not self._check_sig():
                self.send_response(403)
                self.end_headers()
                return
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if "uploadId" in qs and "partNumber" in qs:
                uid = qs["uploadId"][0]
                pno = int(qs["partNumber"][0])
                if fail_part_no["value"] == pno:
                    self.send_response(500)
                    self.end_headers()
                    return
                multiparts[uid][1][pno] = body
                etag = f'"part-{pno}-{hashlib.md5(body).hexdigest()[:8]}"'
                self.send_response(200)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            objects[parsed.path] = body
            events.append({"method": "PUT", "path": parsed.path, "auth": self.headers.get("Authorization"), "acl": self.headers.get("x-amz-acl")})
            self.send_response(200)
            self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
            self.end_headers()

        def do_POST(self):
            if not self._check_sig():
                self.send_response(403)
                self.end_headers()
                return
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            length = int(self.headers.get("Content-Length") or 0)
            _ = self.rfile.read(length)
            if "uploads" in qs or parsed.query == "uploads=" or parsed.query == "uploads":
                uid = f"mp_{len(multiparts) + 1}"
                multiparts[uid] = (parsed.path, {})
                xml = f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(xml)))
                self.end_headers()
                self.wfile.write(xml)
                return
            if "uploadId" in qs:
                uid = qs["uploadId"][0]
                key_path, parts = multiparts.pop(uid)
                merged = b"".join(parts[k] for k in sorted(parts.keys()))
                objects[key_path] = merged
                etag = f'"{hashlib.md5(merged).hexdigest()}-{len(parts)}"'
                xml = f"<CompleteMultipartUploadResult><ETag>{etag}</ETag></CompleteMultipartUploadResult>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(xml)))
                self.end_headers()
                self.wfile.write(xml)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            if "uploadId" in qs:
                uid = qs["uploadId"][0]
                aborted.append(uid)
                multiparts.pop(uid, None)
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}", objects, events, aborted, fail_part_no


@pytest.mark.asyncio
async def test_s3_driver_single_skip_multipart_abort_and_presign(tmp_path: Path):
    srv, endpoint, objects, events, aborted, fail_part_no = _start_mock_s3()
    try:
        cfg = {
            "endpoint": endpoint,
            "region": "us-east-1",
            "bucket": "test-bucket",
            "accessKeyId": "AKIA_TEST",
            "secretAccessKey": "SECRET_TEST",
            "pathPrefix": "geefox/prefix",
            "forcePathStyle": True,
            "acl": "public-read",
            "publicBaseUrl": "https://cdn.example.com",
        }
        backend = S3StorageBackend(cfg)
        assert "test-bucket" in await backend.test_connection()

        # Single PUT
        req1 = _make_upload_req(tmp_path, "shot.png", b"PNG-BYTES-1", rel_dir="2026-12-22", conflict="overwrite")
        res1 = await backend.upload_file(req1)
        assert not res1.skipped
        assert res1.remote_path == "geefox/prefix/2026-12-22/shot.png"
        assert res1.remote_url == "https://cdn.example.com/geefox/prefix/2026-12-22/shot.png"
        assert objects["/test-bucket/geefox/prefix/2026-12-22/shot.png"] == b"PNG-BYTES-1"
        assert events[-1]["acl"] == "public-read"

        # Skip when already exists
        req2 = _make_upload_req(tmp_path, "shot.png", b"PNG-BYTES-2", rel_dir="2026-12-22", conflict="skip")
        res2 = await backend.upload_file(req2)
        assert res2.skipped
        assert objects["/test-bucket/geefox/prefix/2026-12-22/shot.png"] == b"PNG-BYTES-1"

        # Presigned URL generation
        presigned = presign_s3_get_url(
            f"{endpoint}/test-bucket/geefox/prefix/2026-12-22/shot.png",
            access_key="AKIA_TEST",
            secret_key="SECRET_TEST",
            region="us-east-1",
            expires_seconds=600,
        )
        assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in presigned
        assert "X-Amz-Signature=" in presigned

        # Multipart upload (> threshold, 2 parts of 5MB + 1KB)
        mp_backend = S3StorageBackend({
            **cfg,
            "publicBaseUrl": "",
            "presignExpiresSeconds": 300,
            "multipartThresholdMb": 1,
            "partSizeMb": 5,
        })
        big_data = (b"A" * (5 * 1024 * 1024)) + (b"B" * 2048)
        req_big = _make_upload_req(tmp_path, "big.bin", big_data, rel_dir="mp", conflict="overwrite")
        res_big = await mp_backend.upload_file(req_big)
        assert objects["/test-bucket/geefox/prefix/mp/big.bin"] == big_data
        assert "X-Amz-Signature=" in res_big.remote_url
        assert res_big.etag.endswith('-2"')

        # Abort multipart upload on part failure
        fail_part_no["value"] = 2
        with pytest.raises(RuntimeError, match="分片 2 上传失败"):
            await mp_backend.upload_file(req_big)
        assert len(aborted) == 1
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------
# 3. WebDAV driver (PROPFIND, MKCOL, HEAD, PUT, Basic Auth)
# ---------------------------------------------------------------------------


def _start_mock_webdav():
    files: dict[str, bytes] = {}
    dirs: set[str] = {"/dav", "/dav/"}
    expected_auth = "Basic " + base64.b64encode(b"davuser:davpass").decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _auth_ok(self) -> bool:
            if self.headers.get("Authorization") != expected_auth:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="MockDAV"')
                self.end_headers()
                return False
            return True

        def do_PROPFIND(self):
            if not self._auth_ok():
                return
            self.send_response(207)
            self.end_headers()

        def do_MKCOL(self):
            if not self._auth_ok():
                return
            path = urlsplit(self.path).path.rstrip("/")
            if path in dirs:
                self.send_response(405)
                self.end_headers()
                return
            dirs.add(path)
            self.send_response(201)
            self.end_headers()

        def do_HEAD(self):
            if not self._auth_ok():
                return
            path = urlsplit(self.path).path
            if path in files:
                self.send_response(200)
                self.send_header("Content-Length", str(len(files[path])))
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):
            if not self._auth_ok():
                return
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            files[path] = body
            self.send_response(201)
            self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/dav", files, dirs


@pytest.mark.asyncio
async def test_webdav_driver_mkcol_put_skip_and_probe(tmp_path: Path):
    srv, base_url, files, dirs = _start_mock_webdav()
    try:
        backend = WebDavStorageBackend({
            "baseUrl": base_url,
            "username": "davuser",
            "password": "davpass",
            "rootPath": "115/geefox",
            "publicBaseUrl": "https://dav.example.com",
        })
        assert "WebDAV 连接正常" in await backend.test_connection()

        req1 = _make_upload_req(tmp_path, "doc.pdf", b"%PDF-1.4-TEST", rel_dir="daily/2026", conflict="overwrite")
        res1 = await backend.upload_file(req1)
        assert not res1.skipped
        assert "/dav/115/geefox/daily/2026" in dirs
        assert files["/dav/115/geefox/daily/2026/doc.pdf"] == b"%PDF-1.4-TEST"
        assert res1.remote_url == "https://dav.example.com/115/geefox/daily/2026/doc.pdf"

        req2 = _make_upload_req(tmp_path, "doc.pdf", b"%PDF-1.4-NEW", rel_dir="daily/2026", conflict="skip")
        res2 = await backend.upload_file(req2)
        assert res2.skipped
        assert files["/dav/115/geefox/daily/2026/doc.pdf"] == b"%PDF-1.4-TEST"
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------
# 4. Google Drive driver (RS256 JWT, Service Account, OAuth2, Resumable, Public)
# ---------------------------------------------------------------------------


def test_rs256_jwt_signature_mathematical_verification():
    priv_pem, n, e = _generate_test_rsa_pkcs8_pem()
    jwt_str = sign_rs256_jwt({"alg": "RS256", "typ": "JWT"}, {"iss": "sa@test.iam.gserviceaccount.com", "iat": 1000}, priv_pem)
    head_b64, body_b64, sig_b64 = jwt_str.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)
    sig_bytes = base64.urlsafe_b64decode(pad(sig_b64))
    recovered = pow(int.from_bytes(sig_bytes, "big"), e, n).to_bytes((n.bit_length() + 7) // 8, "big")
    digest = hashlib.sha256(f"{head_b64}.{body_b64}".encode("ascii")).digest()
    assert recovered.endswith(bytes.fromhex("3031300d060960864801650304020105000420") + digest)
    assert recovered.startswith(b"\x00\x01\xff")


def _start_mock_gdrive():
    state: dict[str, Any] = {
        "folders": {},  # (parent, name) -> id
        "files": {},    # id -> {name, parent, data}
        "permissions": [],
        "token_grants": [],
        "resumable_sessions": {},
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _json(self, code: int, obj: dict[str, Any], headers: dict[str, str] | None = None):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/drive/v3/about":
                self._json(200, {"user": {"emailAddress": "bot@geefox.test", "displayName": "GeeFox Bot"}})
                return
            if parsed.path == "/drive/v3/files":
                qs = parse_qs(parsed.query)
                q = qs.get("q", [""])[0]
                if "mimeType='application/vnd.google-apps.folder'" in q:
                    matches = []
                    for (parent, name), fid in state["folders"].items():
                        if f"name='{name}'" in q and f"'{parent}' in parents" in q:
                            matches.append({"id": fid, "name": name})
                    self._json(200, {"files": matches})
                    return
                matches = []
                for fid, fobj in state["files"].items():
                    if f"name='{fobj['name']}'" in q and f"'{fobj['parent']}' in parents" in q:
                        matches.append({"id": fid, "name": fobj["name"], "webViewLink": f"https://drive.test/file/{fid}"})
                self._json(200, {"files": matches})
                return
            if parsed.path.startswith("/drive/v3/files/"):
                fid = parsed.path.split("/")[-1]
                self._json(200, {"id": fid, "name": f"Folder-{fid}"})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if parsed.path == "/token":
                qs = parse_qs(body.decode("utf-8"))
                grant = qs.get("grant_type", [""])[0]
                state["token_grants"].append(grant)
                if grant == "authorization_code":
                    self._json(200, {"access_token": "tok_oa_1", "refresh_token": "ref_tok_xyz", "expires_in": 3600})
                else:
                    self._json(200, {"access_token": "tok_mock_1", "expires_in": 3600})
                return
            if parsed.path == "/drive/v3/files":
                meta = json.loads(body.decode("utf-8"))
                fid = f"fld_{len(state['folders']) + 1}"
                parent = (meta.get("parents") or ["root"])[0]
                state["folders"][(parent, meta["name"])] = fid
                self._json(201, {"id": fid, "name": meta["name"]})
                return
            if parsed.path.endswith("/permissions"):
                fid = parsed.path.split("/")[-2]
                state["permissions"].append((fid, json.loads(body.decode("utf-8"))))
                self._json(200, {"id": "perm_1"})
                return
            if parsed.path == "/upload/drive/v3/files":
                qs = parse_qs(parsed.query)
                utype = qs.get("uploadType", [""])[0]
                if utype == "multipart":
                    # Extract metadata JSON and raw payload
                    raw_s = body.decode("latin1")
                    json_part = raw_s.split("\r\n\r\n", 1)[1].split("\r\n--", 1)[0]
                    meta = json.loads(json_part)
                    file_bytes = body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
                    fid = f"file_{len(state['files']) + 1}"
                    parent = (meta.get("parents") or ["root"])[0]
                    state["files"][fid] = {"name": meta["name"], "parent": parent, "data": file_bytes}
                    self._json(200, {"id": fid, "name": meta["name"], "webViewLink": f"https://drive.test/file/{fid}", "md5Checksum": hashlib.md5(file_bytes).hexdigest()})
                    return
                if utype == "resumable":
                    meta = json.loads(body.decode("utf-8"))
                    sid = f"rs_{len(state['resumable_sessions']) + 1}"
                    state["resumable_sessions"][sid] = {"meta": meta, "buf": bytearray(), "existing_id": None}
                    loc = f"http://127.0.0.1:{self.server.server_address[1]}/resumable/{sid}"
                    self._json(200, {}, headers={"Location": loc})
                    return
            self._json(404, {"error": "not found"})

        def do_PATCH(self):
            parsed = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if parsed.path.startswith("/upload/drive/v3/files/"):
                fid = parsed.path.split("/")[-1]
                qs = parse_qs(parsed.query)
                if qs.get("uploadType", [""])[0] == "resumable":
                    meta = json.loads(body.decode("utf-8"))
                    sid = f"rs_{len(state['resumable_sessions']) + 1}"
                    state["resumable_sessions"][sid] = {"meta": meta, "buf": bytearray(), "existing_id": fid}
                    loc = f"http://127.0.0.1:{self.server.server_address[1]}/resumable/{sid}"
                    self._json(200, {}, headers={"Location": loc})
                    return
                file_bytes = body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
                state["files"][fid]["data"] = file_bytes
                self._json(200, {"id": fid, "name": state["files"][fid]["name"], "webViewLink": f"https://drive.test/file/{fid}"})
                return
            self._json(404, {"error": "not found"})

        def do_PUT(self):
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/resumable/"):
                sid = parsed.path.split("/")[-1]
                sess = state["resumable_sessions"][sid]
                length = int(self.headers.get("Content-Length") or 0)
                chunk = self.rfile.read(length)
                sess["buf"].extend(chunk)
                cr = self.headers.get("Content-Range", "")
                rng, total_s = cr.replace("bytes ", "").split("/")
                end = int(rng.split("-")[1])
                total = int(total_s)
                if end + 1 < total:
                    self.send_response(308)
                    self.send_header("Range", f"bytes=0-{end}")
                    self.end_headers()
                    return
                fid = sess["existing_id"] or f"file_{len(state['files']) + 1}"
                parent = (sess["meta"].get("parents") or ["root"])[0]
                state["files"][fid] = {"name": sess["meta"]["name"], "parent": parent, "data": bytes(sess["buf"])}
                self._json(200, {"id": fid, "name": sess["meta"]["name"], "webViewLink": f"https://drive.test/file/{fid}"})
                return
            self._json(404, {"error": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}", state


@pytest.mark.asyncio
async def test_gdrive_driver_sa_oauth_resumable_and_oauth_coordinator(tmp_path: Path):
    srv, base_url, state = _start_mock_gdrive()
    try:
        priv_pem, _, _ = _generate_test_rsa_pkcs8_pem()
        sa_backend = GoogleDriveStorageBackend({
            "gdriveAuthMode": "service_account",
            "serviceAccountJson": json.dumps({
                "client_email": "bot@geefox.test",
                "private_key": priv_pem,
                "token_uri": f"{base_url}/token",
            }),
            "apiBaseUrl": base_url,
            "rootFolderId": "shared_root_1",
            "rootPath": "GeeFox/Shots",
            "makePublic": True,
        })
        assert "bot@geefox.test" in await sa_backend.test_connection()
        assert "urn:ietf:params:oauth:grant-type:jwt-bearer" in state["token_grants"]

        req1 = _make_upload_req(tmp_path, "shot.png", b"DRIVE-SMALL-PNG", rel_dir="2026", conflict="overwrite")
        res1 = await sa_backend.upload_file(req1)
        assert not res1.skipped
        assert res1.remote_url.startswith("https://drive.test/file/")
        assert state["files"][res1.file_id]["data"] == b"DRIVE-SMALL-PNG"
        assert len(state["permissions"]) == 1 and state["permissions"][0][1]["type"] == "anyone"

        # OAuth2 + Resumable chunked upload + skip + overwrite
        oa_backend = GoogleDriveStorageBackend({
            "gdriveAuthMode": "oauth2",
            "oauthClientId": "cid_123",
            "oauthClientSecret": "csec_456",
            "oauthRefreshToken": "rt_789",
            "tokenUri": f"{base_url}/token",
            "apiBaseUrl": base_url,
            "rootFolderId": "shared_root_1",
            "rootPath": "GeeFox/Shots",
            "resumableThresholdBytes": 100,
            "resumableChunkBytes": 256 * 1024,
        })
        payload = b"RESUMABLE-DATA-" * 20000  # ~300KB (> 256KB chunk -> triggers 308 then 200!)
        req2 = _make_upload_req(tmp_path, "large.bin", payload, rel_dir="2026", conflict="overwrite")
        res2 = await oa_backend.upload_file(req2)
        assert state["files"][res2.file_id]["data"] == payload
        assert "refresh_token" in state["token_grants"]

        # Skip existing
        req3 = _make_upload_req(tmp_path, "large.bin", b"OTHER", rel_dir="2026", conflict="skip")
        res3 = await oa_backend.upload_file(req3)
        assert res3.skipped and res3.file_id == res2.file_id

        # OAuth2 coordinator helper
        started = gdrive_oauth.start_oauth(
            client_id="cid_123",
            client_secret="csec_456",
            redirect_uri="http://127.0.0.1:8765/node-manager/storage/gdrive/oauth/callback",
            token_uri=f"{base_url}/token",
            about_uri=f"{base_url}/drive/v3/about",
        )
        assert gdrive_oauth.get_oauth_status(started["state"])["status"] == "pending"
        cb = await gdrive_oauth.complete_oauth_callback(state=started["state"], code="code_abc")
        assert cb["ok"] is True and cb["email"] == "bot@geefox.test"
        done = gdrive_oauth.get_oauth_status(started["state"])
        assert done["status"] == "authorized" and done["refreshToken"] == "ref_tok_xyz"
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------
# 5. CloudDrive2 protobuf codec + real h2c gRPC server + gRPC-Web server
# ---------------------------------------------------------------------------


def test_cd2_proto_wire_roundtrip():
    raw_tok = cd2_proto.encode_string(2, "ok") + cd2_proto.encode_string(3, "jwt_abc") + cd2_proto.encode_bool(1, True)
    assert cd2_proto.decode_jwt_token(raw_tok) == {"success": True, "errorMessage": "ok", "token": "jwt_abc"}

    packed = cd2_proto.pack_grpc_frame(b"hello")
    trailer = b"grpc-status: 0\r\ngrpc-message: \r\n"
    trailer_frame = b"\x80" + struct.pack(">I", len(trailer)) + trailer
    msg, trailers = cd2_proto.unpack_grpc_frames(packed + trailer_frame)
    assert msg == b"hello" and trailers["grpc-status"] == "0"


def _encode_mock_cd2_response(method: str, req_payload: bytes, state: dict[str, Any]) -> tuple[bytes, int, str]:
    if method == "GetSystemInfo":
        body = (
            cd2_proto.encode_bool(1, True)
            + cd2_proto.encode_string(2, "cd2_tester")
            + cd2_proto.encode_bool(3, True)
        )
        return body, 0, ""
    if method == "GetToken":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        user = fields.get(1, b"").decode()
        pwd = fields.get(2, b"").decode()
        if user == "admin" and pwd == "secret":
            body = cd2_proto.encode_bool(1, True) + cd2_proto.encode_string(3, "jwt_cd2_ok")
            return body, 0, ""
        return cd2_proto.encode_bool(1, False) + cd2_proto.encode_string(2, "bad password"), 0, ""
    if method == "FindFileByPath":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        parent = fields.get(1, b"").decode()
        name = fields.get(2, b"").decode()
        full = ("/" + "/".join(x.strip("/") for x in [parent, name] if x.strip("/"))) if name else (parent or "/")
        if name == "" or full in state["folders"] or full in state["files"]:
            body = (
                cd2_proto.encode_string(1, f"id_{full}")
                + cd2_proto.encode_string(2, name)
                + cd2_proto.encode_string(3, full)
                + cd2_proto.encode_uint64(4, len(state["files"].get(full, b"")))
            )
            return body, 0, ""
        return b"", 5, "file not found"
    if method == "CreateFolder":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        parent = fields.get(1, b"").decode()
        folder = fields.get(2, b"").decode()
        full = "/" + "/".join(x.strip("/") for x in [parent, folder] if x.strip("/"))
        state["folders"].add(full)
        op = cd2_proto.encode_bool(1, True)
        body = cd2_proto.encode_bytes(2, op)
        return body, 0, ""
    if method == "DeleteFile":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        path = fields.get(1, b"").decode()
        state["files"].pop(path, None)
        state["deleted"].append(path)
        return cd2_proto.encode_bool(1, True), 0, ""
    if method == "CreateFile":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        parent = fields.get(1, b"").decode()
        fname = fields.get(2, b"").decode()
        full = "/" + "/".join(x.strip("/") for x in [parent, fname] if x.strip("/"))
        state["next_handle"] += 1
        h = state["next_handle"]
        state["handles"][h] = {"path": full, "buf": bytearray(), "closed": False}
        return cd2_proto.encode_uint64(1, h), 0, ""
    if method == "WriteToFile":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        h = int(fields.get(1, 0))
        start_pos = int(fields.get(2, 0))
        buf = bytes(fields.get(4, b""))
        close_file = bool(fields.get(5, 0))
        entry = state["handles"][h]
        assert start_pos == len(entry["buf"])
        entry["buf"].extend(buf)
        state["write_calls"] += 1
        if close_file:
            entry["closed"] = True
            state["files"][entry["path"]] = bytes(entry["buf"])
        return cd2_proto.encode_uint64(1, len(buf)), 0, ""
    if method == "CloseFile":
        fields = {f: v for f, _, v in cd2_proto.parse_fields(req_payload)}
        h = int(fields.get(1, 0))
        entry = state["handles"][h]
        entry["closed"] = True
        state["files"][entry["path"]] = bytes(entry["buf"])
        return cd2_proto.encode_bool(1, True), 0, ""
    return b"", 12, f"unimplemented: {method}"


async def _start_mock_h2c_cd2_server():
    state: dict[str, Any] = {
        "folders": {"/"},
        "files": {},
        "handles": {},
        "next_handle": 100,
        "write_calls": 0,
        "deleted": [],
        "auth_headers": [],
    }

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=False))
        conn.initiate_connection()
        writer.write(conn.data_to_send())
        await writer.drain()
        streams: dict[int, dict[str, Any]] = {}
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                events = conn.receive_data(data)
                for ev in events:
                    if isinstance(ev, h2.events.RequestReceived):
                        hdrs = {
                            (k.decode() if isinstance(k, bytes) else k).lower(): (v.decode() if isinstance(v, bytes) else v)
                            for k, v in ev.headers
                        }
                        streams[ev.stream_id] = {"headers": hdrs, "body": bytearray()}
                    elif isinstance(ev, h2.events.DataReceived):
                        streams[ev.stream_id]["body"].extend(ev.data)
                        if ev.flow_controlled_length:
                            conn.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                    elif isinstance(ev, h2.events.StreamEnded):
                        st = streams.pop(ev.stream_id)
                        path = st["headers"].get(":path", "")
                        method = path.rsplit("/", 1)[-1]
                        if "authorization" in st["headers"]:
                            state["auth_headers"].append(st["headers"]["authorization"])
                        req_msg, _ = cd2_proto.unpack_grpc_frames(bytes(st["body"]))
                        resp_msg, gcode, gmsg = _encode_mock_cd2_response(method, req_msg, state)
                        conn.send_headers(ev.stream_id, [(":status", "200"), ("content-type", "application/grpc")])
                        if resp_msg or gcode == 0:
                            conn.send_data(ev.stream_id, cd2_proto.pack_grpc_frame(resp_msg), end_stream=False)
                        conn.send_headers(
                            ev.stream_id,
                            [("grpc-status", str(gcode)), ("grpc-message", quote(gmsg))],
                            end_stream=True,
                        )
                out = conn.data_to_send()
                if out:
                    writer.write(out)
                    await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}", state


def _start_mock_grpc_web_cd2_server():
    state: dict[str, Any] = {
        "folders": {"/"},
        "files": {},
        "handles": {},
        "next_handle": 200,
        "write_calls": 0,
        "deleted": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            method = urlsplit(self.path).path.rsplit("/", 1)[-1]
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            req_msg, _ = cd2_proto.unpack_grpc_frames(body)
            resp_msg, gcode, gmsg = _encode_mock_cd2_response(method, req_msg, state)
            trailer = f"grpc-status: {gcode}\r\ngrpc-message: {quote(gmsg)}\r\n".encode("utf-8")
            out = cd2_proto.pack_grpc_frame(resp_msg) + b"\x80" + struct.pack(">I", len(trailer)) + trailer
            self.send_response(200)
            self.send_header("Content-Type", "application/grpc-web+proto")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}", state


@pytest.mark.asyncio
async def test_clouddrive2_grpc_h2c_and_grpc_web(tmp_path: Path):
    h2_srv, h2_url, h2_state = await _start_mock_h2c_cd2_server()
    try:
        backend = CloudDrive2GrpcStorageBackend({
            "cd2Endpoint": h2_url,
            "cd2Transport": "grpc",
            "cd2AuthMode": "password",
            "cd2Username": "admin",
            "cd2Password": "secret",
            "cd2RootPath": "/115/geefox",
            "chunkSizeMb": 1,
            "publicBaseUrl": "https://cd2.example.com",
        })
        probe_msg = await backend.test_connection()
        assert "cd2_tester" in probe_msg
        assert "Bearer jwt_cd2_ok" in h2_state["auth_headers"]

        payload = b"CD2-CHUNK-DATA-" * 12000  # ~180KB
        req1 = _make_upload_req(tmp_path, "video.bin", payload, rel_dir="daily", conflict="overwrite")
        res1 = await backend.upload_file(req1)
        assert res1.remote_path == "/115/geefox/daily/video.bin"
        assert res1.remote_url == "https://cd2.example.com/115/geefox/daily/video.bin"
        assert h2_state["files"]["/115/geefox/daily/video.bin"] == payload
        assert "/115/geefox/daily" in h2_state["folders"]

        # Skip existing
        req2 = _make_upload_req(tmp_path, "video.bin", b"OTHER", rel_dir="daily", conflict="skip")
        res2 = await backend.upload_file(req2)
        assert res2.skipped and h2_state["files"]["/115/geefox/daily/video.bin"] == payload

        # Overwrite deletes existing then uploads new
        req3 = _make_upload_req(tmp_path, "video.bin", b"NEW-CONTENT", rel_dir="daily", conflict="overwrite")
        await backend.upload_file(req3)
        assert "/115/geefox/daily/video.bin" in h2_state["deleted"]
        assert h2_state["files"]["/115/geefox/daily/video.bin"] == b"NEW-CONTENT"
    finally:
        h2_srv.close()
        await h2_srv.wait_closed()

    gw_srv, gw_url, gw_state = _start_mock_grpc_web_cd2_server()
    try:
        gw_backend = CloudDrive2GrpcStorageBackend({
            "cd2Endpoint": gw_url,
            "cd2Transport": "grpc_web",
            "cd2AuthMode": "token",
            "apiToken": "api_tok_web",
            "cd2RootPath": "/aliyun/geefox",
        })
        assert "grpc_web" in await gw_backend.test_connection()
        req = _make_upload_req(tmp_path, "shot.png", b"GRPC-WEB-PNG", rel_dir="shots", conflict="overwrite")
        res = await gw_backend.upload_file(req)
        assert res.remote_path == "/aliyun/geefox/shots/shot.png"
        assert gw_state["files"]["/aliyun/geefox/shots/shot.png"] == b"GRPC-WEB-PNG"
    finally:
        gw_srv.shutdown()


# ---------------------------------------------------------------------------
# 6. NodeManager integration + End-to-End Workflow + cleanup_after_run
# ---------------------------------------------------------------------------


def test_storage_node_manager_profiles_secret_scrub_and_workflow_cleanup(tmp_path: Path):
    s3_srv, s3_endpoint, s3_objects, _, _, _ = _start_mock_s3()
    try:
        app = create_actuator_app(str(tmp_path))
        nm: NodeManagerStore = app.state.node_manager
        client = TestClient(app)

        # Before any storage profile is added, extract.media MUST remain available
        cat0 = client.get("/node-manager/packages").json()
        extract_node = next(n for n in cat0["nodes"] if n["type"] == "extract.media")
        assert extract_node["availability"]["usable"] is True
        assert extract_node["configTargetId"] == "storage.backend"

        # Save encrypted S3 storage profile
        save_resp = client.put(
            "/node-manager/configs/storage.backend/profiles/new",
            json={
                "name": "Local Mock S3",
                "isDefault": True,
                "enableAfterSave": True,
                "values": {
                    "driver": "s3",
                    "endpoint": s3_endpoint,
                    "region": "us-east-1",
                    "bucket": "test-bucket",
                    "accessKeyId": "AKIA_TEST",
                    "secretAccessKey": "SECRET_SUPER_VALUE",
                    "pathPrefix": "wf",
                    "forcePathStyle": True,
                    "publicBaseUrl": "https://cdn.geefox.test",
                },
            },
        )
        assert save_resp.status_code == 200
        saved = save_resp.json()["profile"]
        assert "SECRET_SUPER_VALUE" not in json.dumps(saved)
        assert "secretAccessKey" in saved["configuredSecrets"]

        # Test connectivity via API
        test_resp = client.post(
            "/node-manager/configs/storage.backend/test",
            json={"profileId": saved["id"], "values": {}},
        )
        assert test_resp.status_code == 200
        assert test_resp.json()["ok"] is True

        # List storage profiles convenience route
        lp = client.get("/node-manager/storage/profiles").json()
        assert len(lp["profiles"]) == 1 and lp["profiles"][0]["driver"] == "s3"

        # End-to-end workflow: net.http_request (binary -> S3 + cleanup_after_run)
        # -> data.text_parse (artifactToBase64 reads local copy DURING run!)
        # -> output.emit (local_file csv -> S3)
        bin_srv, bin_url, _ = _start_bin_server()
        try:
            wf = GFlowWorkflow(
                id="wf_storage_e2e",
                name="Storage E2E",
                nodes=[
                    GFlowNode(id="n1", slug="start", type="flow.start", label="Start", config={}),
                    GFlowNode(
                        id="n2",
                        slug="dl",
                        type="net.http_request",
                        label="Download",
                        config={
                            "method": "GET",
                            "url": f"{bin_url}/sample.bin",
                            "responseType": "artifact",
                            "storageMode": "remote",
                            "storageProfileId": saved["id"],
                            "remoteDir": "bin",
                            "conflictPolicy": "overwrite",
                            "localRetention": "cleanup_after_run",
                        },
                    ),
                    GFlowNode(
                        id="n3",
                        slug="b64",
                        type="data.text_parse",
                        label="Base64",
                        config={
                            "operation": "artifactToBase64",
                            "artifactId": {"$kind": "ref", "path": "dl.artifact.artifactId"},
                        },
                    ),
                    GFlowNode(
                        id="n4",
                        slug="emit",
                        type="output.emit",
                        label="Emit",
                        config={
                            "source": [{"name": "sample", "b64": {"$kind": "ref", "path": "b64.value"}}],
                            "datasetName": "shots",
                            "outputTargets": ["local_file"],
                            "exportFormat": "csv",
                            "exportStorageMode": "remote",
                            "exportStorageProfileId": saved["id"],
                            "exportRemoteDir": "exports",
                            "exportConflictPolicy": "overwrite",
                        },
                    ),
                ],
                edges=[
                    GFlowEdge(id="e1", source="n1", target="n2"),
                    GFlowEdge(id="e2", source="n2", target="n3"),
                    GFlowEdge(id="e3", source="n3", target="n4"),
                ],
            )
            runner = ActuatorRunner(artifact_dir=tmp_path / "run_artifacts", node_manager=nm)
            result = asyncio.run(runner.run(wf))
            assert result.status == "completed", result.error

            # Downstream node read local artifact BEFORE cleanup
            assert base64.b64decode(result.nodeOutputs["b64"]["value"]) == b"HELLO-STORAGE-E2E"
            # Remote S3 received both binary download and CSV export
            assert s3_objects["/test-bucket/wf/bin/sample.bin"] == b"HELLO-STORAGE-E2E"
            assert "/test-bucket/wf/exports/shots.csv" in s3_objects
            assert result.nodeOutputs["dl"]["artifact"]["remoteUrl"] == "https://cdn.geefox.test/wf/bin/sample.bin"
            assert result.nodeOutputs["emit"]["exportRemoteUrl"] == "https://cdn.geefox.test/wf/exports/shots.csv"
            # Local copy of `dl` was deleted after run completed
            local_dl_path = Path(result.nodeOutputs["dl"]["artifact"]["path"])
            assert not local_dl_path.exists()
            assert result.artifacts[0].get("localCleaned") is True
        finally:
            bin_srv.shutdown()
    finally:
        s3_srv.shutdown()


def _start_bin_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            body = b"HELLO-STORAGE-E2E"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}", {}

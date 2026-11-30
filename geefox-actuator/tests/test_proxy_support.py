"""Comprehensive tests for proxy parsing, LocalProxyBridge, egress checks, nodes, and Actuator endpoints."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTUATOR_SRC = REPO_ROOT / "geefox-actuator" / "src"
if str(ACTUATOR_SRC) not in sys.path:
    sys.path.insert(0, str(ACTUATOR_SRC))

from geefox_actuator.browser.proxy import (
    GEO_CHECK_TEMPLATE,
    IPV4_CHECK_URL,
    IPV6_CHECK_URL,
    LocalProxyBridge,
    ProxyResolverContext,
    ProxySpec,
    httpx_proxy_url,
    parse_bulk_proxies,
    parse_proxy_url,
    resolve_proxy_spec_from_context,
    test_proxy_egress as probe_proxy_egress,
)
from geefox_actuator.engine.nodes.context_nodes import exec_flow_start
from geefox_actuator.engine.nodes.network_nodes import exec_net_http_request, exec_net_proxy
from geefox_actuator.engine.scope import ExecutionScope
from geefox_actuator.models.ir import GFlowNode
from geefox_actuator.server.app import create_actuator_app


def test_proxy_url_and_bulk_parsing() -> None:
    p1 = parse_proxy_url("http://127.0.0.1:7890")
    assert (p1.protocol, p1.host, p1.port) == ("http", "127.0.0.1", 7890)

    p2 = parse_proxy_url("https://user%40x:p%3Ass@proxy.example.com:8443")
    assert (p2.protocol, p2.host, p2.port, p2.username, p2.password) == (
        "https",
        "proxy.example.com",
        8443,
        "user@x",
        "p:ss",
    )

    p3 = parse_proxy_url("socks://alice:pw@10.0.0.5:1080")
    assert p3.protocol == "socks5"
    assert p3.username == "alice"

    p4 = parse_proxy_url("192.168.1.9:8080:bob:sec:ret", default_protocol="socks5h")
    assert (p4.protocol, p4.host, p4.port, p4.username, p4.password) == (
        "socks5h",
        "192.168.1.9",
        8080,
        "bob",
        "sec:ret",
    )

    p5 = parse_proxy_url("日本节点|[::1]:1081", default_protocol="socks4")
    p5_explicit = parse_proxy_url("日本节点|socks4://[::1]:1081")
    assert p5_explicit.name == "日本节点"
    assert (p5_explicit.protocol, p5_explicit.host, p5_explicit.port) == ("socks4", "::1", 1081)
    assert p5.host == "::1" and p5.port == 1081

    specs, errors = parse_bulk_proxies(
        "# comment line\nhttp://1.2.3.4:8080\nbad_line_without_port\nsocks5://u:p@5.6.7.8:1080\n",
        default_protocol="http",
    )
    assert len(specs) == 2
    assert specs[0].host == "1.2.3.4"
    assert specs[1].protocol == "socks5" and specs[1].password == "p"
    assert len(errors) == 1 and errors[0]["line"] == 3


async def _start_target_http_server():
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            payload = json.dumps({"ok": True, "source": "local-target"}).encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + payload
            )
            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    return srv, port


async def _start_mock_auth_socks5_server(expected_user: str, expected_pass: str):
    async def _relay(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while chunk := await src.read(4096):
                dst.write(chunk)
                await dst.drain()
        except Exception:
            pass
        finally:
            dst.close()

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote_writer = None
        try:
            ver, nmethods = await reader.readexactly(2)
            assert ver == 5
            methods = await reader.readexactly(nmethods)
            assert 2 in methods
            writer.write(b"\x05\x02")
            await writer.drain()

            auth_ver = (await reader.readexactly(1))[0]
            assert auth_ver == 1
            ulen = (await reader.readexactly(1))[0]
            user = (await reader.readexactly(ulen)).decode()
            plen = (await reader.readexactly(1))[0]
            pw = (await reader.readexactly(plen)).decode()
            if user != expected_user or pw != expected_pass:
                writer.write(b"\x01\x01")
                await writer.drain()
                return
            writer.write(b"\x01\x00")
            await writer.drain()

            v, cmd, _rsv, atyp = await reader.readexactly(4)
            assert v == 5 and cmd == 1
            if atyp == 1:
                host = ".".join(str(b) for b in await reader.readexactly(4))
            elif atyp == 3:
                dlen = (await reader.readexactly(1))[0]
                host = (await reader.readexactly(dlen)).decode()
            else:
                raise AssertionError(f"Unsupported atyp {atyp}")
            port = struct.unpack("!H", await reader.readexactly(2))[0]
            r_reader, remote_writer = await asyncio.open_connection(host, port)
            writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            await asyncio.gather(_relay(reader, remote_writer), _relay(r_reader, writer))
        except Exception:
            pass
        finally:
            writer.close()
            if remote_writer is not None:
                remote_writer.close()

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _start_mock_socks4_server():
    async def _relay(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while chunk := await src.read(4096):
                dst.write(chunk)
                await dst.drain()
        except Exception:
            pass
        finally:
            dst.close()

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote_writer = None
        try:
            header = await reader.readexactly(8)
            vn, cd, port = header[0], header[1], struct.unpack("!H", header[2:4])[0]
            ip_bytes = header[4:8]
            assert vn == 4 and cd == 1
            await reader.readuntil(b"\x00")
            if ip_bytes[:3] == b"\x00\x00\x00" and ip_bytes[3] != 0:
                host = (await reader.readuntil(b"\x00"))[:-1].decode()
            else:
                host = ".".join(str(b) for b in ip_bytes)
            r_reader, remote_writer = await asyncio.open_connection(host, port)
            writer.write(b"\x00\x5a\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            await asyncio.gather(_relay(reader, remote_writer), _relay(r_reader, writer))
        except Exception:
            pass
        finally:
            writer.close()
            if remote_writer is not None:
                remote_writer.close()

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


def test_local_proxy_bridge_socks5_auth_and_socks4() -> None:
    async def _scenario() -> None:
        target_srv, target_port = await _start_target_http_server()
        s5_srv, s5_port = await _start_mock_auth_socks5_server("u1", "p@1")
        s4_srv, s4_port = await _start_mock_socks4_server()
        try:
            # 1) SOCKS5 auth via LocalProxyBridge (simulates Chromium local HTTP proxy)
            spec5 = ProxySpec(protocol="socks5", host="127.0.0.1", port=s5_port, username="u1", password="p@1")
            bridge = LocalProxyBridge(spec5)
            local_url = await bridge.start()
            try:
                async with httpx.AsyncClient(proxy=local_url, timeout=5.0, trust_env=False) as client:
                    resp = await client.get(f"http://127.0.0.1:{target_port}/test")
                    assert resp.status_code == 200
                    assert resp.json()["ok"] is True
            finally:
                await bridge.close()

            # 2) SOCKS4 via httpx_proxy_url context manager
            spec4 = ProxySpec(protocol="socks4", host="127.0.0.1", port=s4_port)
            async with httpx_proxy_url(spec4) as px_url:
                assert px_url and px_url.startswith("http://127.0.0.1:")
                async with httpx.AsyncClient(proxy=px_url, timeout=5.0, trust_env=False) as client:
                    resp = await client.get(f"http://127.0.0.1:{target_port}/v4")
                    assert resp.status_code == 200
                    assert resp.json()["source"] == "local-target"
        finally:
            target_srv.close()
            s5_srv.close()
            s4_srv.close()
            await target_srv.wait_closed()
            await s5_srv.wait_closed()
            await s4_srv.wait_closed()

    asyncio.run(_scenario())


def test_proxy_egress_endpoints_and_geo() -> None:
    seen_calls: list[tuple[str, str | None]] = []

    class FakeAsyncClient:
        def __init__(self, *, proxy=None, **_kwargs):
            self._proxy = proxy

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url: str):
            seen_calls.append((url, self._proxy))
            req = httpx.Request("GET", url)
            if url == IPV4_CHECK_URL:
                return httpx.Response(200, request=req, json={"ip": "203.0.113.42"})
            if url == IPV6_CHECK_URL:
                return httpx.Response(200, request=req, json={"ip": "2001:db8::42"})
            if url == GEO_CHECK_TEMPLATE.format("203.0.113.42"):
                # Succeed via direct fallback if proxy blocked geo API
                if self._proxy is not None:
                    raise httpx.ConnectError("blocked", request=req)
                return httpx.Response(
                    200,
                    request=req,
                    json={
                        "ip": "203.0.113.42",
                        "success": True,
                        "country_code": "US",
                        "region": "California",
                        "city": "San Jose",
                        "timezone": {"id": "America/Los_Angeles"},
                    },
                )
            raise AssertionError(f"Unexpected URL {url}")

    spec = ProxySpec(protocol="http", host="127.0.0.1", port=8888, name="US Proxy")
    with patch("geefox_actuator.browser.proxy.httpx.AsyncClient", FakeAsyncClient):
        result = asyncio.run(probe_proxy_egress(spec))

    assert result["ok"] is True
    assert result["ipv4"] == "203.0.113.42"
    assert result["ipv6"] == "2001:db8::42"
    assert result["countryCode"] == "US"
    assert result["city"] == "San Jose"
    assert result["timezone"] == "America/Los_Angeles"
    urls = [u for u, _p in seen_calls]
    assert IPV4_CHECK_URL in urls
    assert IPV6_CHECK_URL in urls
    assert GEO_CHECK_TEMPLATE.format("203.0.113.42") in urls


class _DummySession:
    def __init__(self) -> None:
        self.active_http_proxy: ProxySpec | None = None
        self.active_browser_proxy: ProxySpec | None = None
        self.explicit_direct_proxy = False
        self.is_started = False
        self._started_opts: dict | None = None
        self.switch_calls: list[tuple[ProxySpec | None, str, bool]] = []
        self._cursors: dict[str, int] = {}

    def set_browser_disabled(self, _flag: bool) -> None:
        pass

    async def resolve_playwright_proxy(self, spec: ProxySpec | None):
        return {"server": f"{spec.protocol}://{spec.host}:{spec.port}"} if spec else None

    def configure_browser_launch(self, **kwargs) -> None:
        self._started_opts = kwargs

    async def ensure_started(self, **kwargs) -> None:
        self.is_started = True
        self._started_opts = kwargs

    def next_rotation_index(self, bucket: str, pool_size: int) -> int:
        idx = self._cursors.get(bucket, 0) % pool_size
        self._cursors[bucket] = idx + 1
        return idx

    async def switch_proxy(self, spec: ProxySpec | None, *, apply_scope: str = "all", preserve_state: bool = True, reopen_url: bool = False, sync_timezone: bool = False):
        if apply_scope in ("all", "http_only"):
            self.active_http_proxy = spec
        if apply_scope in ("all", "browser_only"):
            self.active_browser_proxy = spec
            self.explicit_direct_proxy = spec is None
        self.switch_calls.append((spec, apply_scope, sync_timezone))
        return {
            "switched": True,
            "contextRestarted": apply_scope != "http_only",
            **(spec.to_summary_dict() if spec else {"id": None, "name": "直连", "protocol": "direct", "host": "", "port": 0}),
        }


def test_flow_start_and_net_proxy_execution() -> None:
    profiles = {
        "px_us": {
            "id": "px_us",
            "name": "US Gateway",
            "protocol": "http",
            "host": "10.1.0.1",
            "port": 8080,
            "enabled": True,
            "isDefault": True,
            "lastTest": {"ok": True, "timezone": "America/New_York", "countryCode": "US"},
        },
        "px_jp": {
            "id": "px_jp",
            "name": "JP Gateway",
            "protocol": "socks5",
            "host": "10.1.0.2",
            "port": 1080,
            "enabled": True,
            "isDefault": False,
            "groupName": "asia",
            "lastTest": {"ok": True, "timezone": "Asia/Tokyo", "countryCode": "JP"},
        },
        "px_sg": {
            "id": "px_sg",
            "name": "SG Gateway",
            "protocol": "http",
            "host": "10.1.0.3",
            "port": 3128,
            "enabled": True,
            "isDefault": False,
            "groupName": "asia",
        },
    }

    ctx = ProxyResolverContext(
        resolve_profile=lambda pid: profiles["px_us"] if pid == "__default__" else profiles.get(pid or ""),
        list_enabled_profiles=lambda grp=None: [
            p for p in profiles.values() if not grp or p.get("groupName") == grp
        ],
    )

    async def _run() -> None:
        # 1) Plan A inherit stays direct even when default proxy exists
        sess = _DummySession()
        scope = ExecutionScope()
        start_inherit = GFlowNode(
            id="start1", slug="start", type="flow.start", label="Start",
            config={"browserMode": "lazy", "proxyMode": "inherit"},
        )
        res = await exec_flow_start(start_inherit, sess, scope, proxy_context=ctx)  # type: ignore[arg-type]
        assert res["proxyMode"] == "inherit" and res["proxyLabel"] == "direct"
        assert sess.active_browser_proxy is None

        # 2) flow.start profile with syncProxyTimezone
        start_prof = GFlowNode(
            id="start2", slug="start", type="flow.start", label="Start",
            config={"browserMode": "none", "proxyMode": "profile", "proxyProfileId": "px_us", "syncProxyTimezone": True},
        )
        res2 = await exec_flow_start(start_prof, sess, scope, proxy_context=ctx)  # type: ignore[arg-type]
        assert res2["proxyMode"] == "profile"
        assert sess.active_http_proxy and sess.active_http_proxy.id == "px_us"

        # 3) Task override beats flow.start
        override_ctx = ProxyResolverContext(
            resolve_profile=ctx.resolve_profile,
            list_enabled_profiles=ctx.list_enabled_profiles,
            default_override=profiles["px_jp"],
        )
        res3 = await exec_flow_start(start_prof, sess, scope, proxy_context=override_ctx)  # type: ignore[arg-type]
        assert sess.active_http_proxy and sess.active_http_proxy.id == "px_jp"
        assert sess._started_opts is not None or res3["proxyLabel"] == "JP Gateway"

        # 4) net.proxy round-robin rotation in group 'asia' then direct
        rot_node = GFlowNode(
            id="px_rot", slug="rotate", type="net.proxy", label="Rotate",
            config={"action": "rotate", "groupName": "asia", "rotateStrategy": "round_robin", "applyScope": "http_only"},
        )
        r1 = await exec_net_proxy(rot_node, sess, scope, proxy_context=ctx)  # type: ignore[arg-type]
        r2 = await exec_net_proxy(rot_node, sess, scope, proxy_context=ctx)  # type: ignore[arg-type]
        assert r1["proxyId"] == "px_jp"
        assert r2["proxyId"] == "px_sg"
        assert r2["contextRestarted"] is False  # http_only skips browser context restart

        dir_node = GFlowNode(
            id="px_dir", slug="direct", type="net.proxy", label="Direct",
            config={"action": "direct", "applyScope": "all"},
        )
        r_dir = await exec_net_proxy(dir_node, sess, scope, proxy_context=ctx)  # type: ignore[arg-type]
        assert r_dir["protocol"] == "direct"
        assert sess.active_http_proxy is None and sess.explicit_direct_proxy is True

    asyncio.run(_run())


def test_actuator_session_proxy_and_recon_endpoints(tmp_path: Path) -> None:
    prof = {
        "id": "px_test",
        "name": "Test Proxy",
        "protocol": "http",
        "host": "127.0.0.1",
        "port": 9999,
        "enabled": True,
        "isDefault": True,
    }
    ctx = ProxyResolverContext(resolve_profile=lambda pid: prof if pid in ("px_test", "__default__") else None)
    app = create_actuator_app(str(tmp_path), proxy_context_factory=lambda _ov=None: ctx)

    with TestClient(app) as client, patch("geefox_actuator.browser.session.BrowserSession.switch_proxy", new_callable=AsyncMock) as mock_sw, \
            patch("geefox_actuator.browser.session.BrowserSession.recon_page", new_callable=AsyncMock) as mock_recon:
        mock_sw.return_value = {"switched": True, "contextRestarted": False, **ProxySpec.from_dict(prof).to_summary_dict()}
        mock_recon.return_value = {
            "sessionId": "s1",
            "dom": {"url": "https://example.com", "title": "OK", "repeatingCollections": []},
            "capturedJsonApis": [],
            "screenshotBase64": None,
            "pageVersion": "1:abc",
        }
        resp = client.put("/sessions/s1/proxy", json={"mode": "profile", "proxyId": "px_test"})
        assert resp.status_code == 200
        assert resp.json()["id"] == "px_test"
        mock_sw.assert_awaited_once()

        r2 = client.post("/sessions/s1/recon", json={"url": "https://example.com", "proxyMode": "profile", "proxyId": "px_test"})
        assert r2.status_code == 200
        assert r2.json()["dom"]["title"] == "OK"

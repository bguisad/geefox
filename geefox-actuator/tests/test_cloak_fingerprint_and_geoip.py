"""Unit and integration tests for MMDB reader, IPGEO engine, and CloakBrowser fingerprint compiler."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import struct
import sys
import threading
import time
from unittest.mock import AsyncMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTUATOR_SRC = REPO_ROOT / "geefox-actuator" / "src"
if str(ACTUATOR_SRC) not in sys.path:
    sys.path.insert(0, str(ACTUATOR_SRC))

from geefox_actuator.browser.fingerprint import (
    CLOAK_IGNORE_DEFAULT_ARGS,
    build_cloakbrowser_launch_plan,
    merge_fingerprint_configs,
    normalize_fingerprint_config,
    read_or_create_profile_seed,
    read_profile_seed,
    reset_profile_seed,
)
from geefox_actuator.browser.geoip import (
    GeoIpDbManager,
    GeoIpResult,
    close_cached_mmdb_readers,
    country_to_locale,
    find_offline_geoip_db,
    resolve_geoip,
)
from geefox_actuator.browser.mmdb import MMDBError, MMDBReader, validate_mmdb_file
from geefox_actuator.browser.proxy import ProxySpec


def _mmdb_encode_header(dtype: int, size: int) -> bytes:
    if dtype > 7:
        ext = bytes([dtype - 7])
        top = 0
    else:
        ext = b""
        top = dtype

    if size < 29:
        return bytes([(top << 5) | size]) + ext
    if size < 285:
        return bytes([(top << 5) | 29]) + ext + bytes([size - 29])
    if size < 65821:
        return bytes([(top << 5) | 30]) + ext + struct.pack(">H", size - 285)
    rem = size - 65821
    return bytes([(top << 5) | 31]) + ext + rem.to_bytes(3, "big")


def _mmdb_encode_value(val) -> bytes:
    if isinstance(val, bool):
        return bytes([(0 << 5) | (1 if val else 0), 14 - 7])
    if isinstance(val, str):
        raw = val.encode("utf-8")
        return _mmdb_encode_header(2, len(raw)) + raw
    if isinstance(val, int):
        if val < 0:
            raw = struct.pack(">i", val)
            return _mmdb_encode_header(8, len(raw)) + raw
        raw = b"" if val == 0 else val.to_bytes((val.bit_length() + 7) // 8, "big")
        dtype = 5 if val <= 0xFFFF else (6 if val <= 0xFFFFFFFF else 9)
        return _mmdb_encode_header(dtype, len(raw)) + raw
    if isinstance(val, float):
        raw = struct.pack(">d", val)
        return _mmdb_encode_header(3, 8) + raw
    if isinstance(val, list):
        body = b"".join(_mmdb_encode_value(item) for item in val)
        return _mmdb_encode_header(11, len(val)) + body
    if isinstance(val, dict):
        parts = [_mmdb_encode_header(7, len(val))]
        for k, v in val.items():
            parts.append(_mmdb_encode_value(str(k)))
            parts.append(_mmdb_encode_value(v))
        return b"".join(parts)
    raise TypeError(f"Unsupported value for synthetic MMDB: {type(val)}")


def build_synthetic_mmdb(cidrs: list[tuple[str, dict]]) -> bytes:
    """Build a valid MaxMind DB v2 IPv6 (24-bit record) binary containing the given CIDR records."""
    data_chunks = bytearray()
    record_offsets: list[tuple[int, int, int]] = []
    for cidr, payload in cidrs:
        net = ipaddress.ip_network(cidr, strict=False)
        rel_off = len(data_chunks)
        data_chunks.extend(_mmdb_encode_value(payload))
        if isinstance(net, ipaddress.IPv4Network):
            ip_int = int(net.network_address)
            prefix_len = 96 + net.prefixlen
        else:
            ip_int = int(net.network_address)
            prefix_len = net.prefixlen
        record_offsets.append((ip_int, prefix_len, rel_off))

    # Build radix tree nodes: [left_child_or_leaf, right_child_or_leaf]
    # Negative ints encode node index; non-negative (>= 0) encode data_rel_offset; None encodes empty leaf.
    nodes: list[list[object]] = [[None, None]]

    def _insert(ip_int: int, prefix_len: int, data_rel: int) -> None:
        node_idx = 0
        for depth in range(prefix_len):
            bit = (ip_int >> (127 - depth)) & 1
            if depth == prefix_len - 1:
                nodes[node_idx][bit] = ("DATA", data_rel)
                return
            nxt = nodes[node_idx][bit]
            if isinstance(nxt, tuple) and nxt[0] == "NODE":
                node_idx = nxt[1]
            else:
                new_idx = len(nodes)
                nodes.append([None, None])
                nodes[node_idx][bit] = ("NODE", new_idx)
                node_idx = new_idx

    for ip_int, prefix_len, data_rel in record_offsets:
        _insert(ip_int, prefix_len, data_rel)

    node_count = len(nodes)
    tree = bytearray()
    for left, right in nodes:
        for side in (left, right):
            if side is None:
                val = node_count
            elif side[0] == "NODE":
                val = int(side[1])
            else:
                val = node_count + 16 + int(side[1])
            tree.extend(val.to_bytes(3, "big"))

    metadata = _mmdb_encode_value({
        "node_count": node_count,
        "record_size": 24,
        "ip_version": 6,
        "binary_format_major_version": 2,
        "binary_format_minor_version": 0,
        "database_type": "GeoLite2-City",
        "build_epoch": 1700000000,
    })
    return bytes(tree) + (b"\x00" * 16) + bytes(data_chunks) + b"\xab\xcd\xefMaxMind.com" + metadata


def test_mmdb_reader_ipv4_ipv6_pointers_and_validation(tmp_path: Path) -> None:
    raw = build_synthetic_mmdb([
        ("8.8.8.0/24", {
            "country": {"iso_code": "US"},
            "location": {"time_zone": "America/New_York"},
            "flags": {"active": True, "score": -42, "ratio": 1.5, "tags": ["a", "b"]},
        }),
        ("2001:4860:4860::/48", {
            "registered_country": {"iso_code": "jp"},
            "location": {"time_zone": "Asia/Tokyo"},
        }),
    ])
    db_path = tmp_path / "test.mmdb"
    db_path.write_bytes(raw)

    meta = validate_mmdb_file(db_path)
    assert meta["databaseType"] == "GeoLite2-City"
    assert meta["ipVersion"] == 6

    with MMDBReader(db_path) as reader:
        assert reader.lookup_geo("8.8.8.8") == ("US", "America/New_York")
        rec = reader.lookup("8.8.8.42")
        assert rec is not None
        assert rec["flags"]["active"] is True
        assert rec["flags"]["score"] == -42
        assert abs(rec["flags"]["ratio"] - 1.5) < 1e-6
        assert rec["flags"]["tags"] == ["a", "b"]
        # IPv4-mapped IPv6
        assert reader.lookup_geo("::ffff:8.8.8.8") == ("US", "America/New_York")
        # Pure IPv6
        assert reader.lookup_geo("2001:4860:4860::8888") == ("JP", "Asia/Tokyo")
        # Unmatched IP
        assert reader.lookup_geo("1.1.1.1") == (None, None)

    bad_path = tmp_path / "bad.mmdb"
    bad_path.write_bytes(b"not-a-valid-mmdb-file")
    with pytest.raises(MMDBError):
        validate_mmdb_file(bad_path)


def test_fingerprint_config_seed_persistence_and_launch_plan(tmp_path: Path) -> None:
    prof_dir = tmp_path / "cloak-profile"
    seed1 = read_or_create_profile_seed(prof_dir)
    assert 10000 <= seed1 <= 99999
    assert read_profile_seed(prof_dir) == seed1
    assert read_or_create_profile_seed(prof_dir) == seed1

    # Corrupt file recovery
    (prof_dir / ".cloakbrowser-seed").write_text("not-a-number", encoding="utf-8")
    assert read_profile_seed(prof_dir) is None
    seed2 = read_or_create_profile_seed(prof_dir)
    assert 10000 <= seed2 <= 99999

    seed3 = reset_profile_seed(prof_dir)
    assert seed3 != seed2 and 10000 <= seed3 <= 99999

    norm = normalize_fingerprint_config({"seed": 999999, "hardwareConcurrency": 500, "gpuVendor": "UnknownGPU"})
    assert norm["seed"] == 99999
    assert norm["hardwareConcurrency"] == 128
    assert norm["gpuVendor"] == "auto"

    norm_amd = normalize_fingerprint_config({"gpuVendor": "AMD", "gpuRenderer": "ANGLE (AMD, Radeon RX 7800 XT)"})
    assert norm_amd["gpuVendor"] == "AMD"
    assert norm_amd["gpuRenderer"] == "ANGLE (AMD, Radeon RX 7800 XT)"
    assert normalize_fingerprint_config({"gpuVendor": "Apple"})["gpuVendor"] == "Apple"

    merged = merge_fingerprint_configs(
        {"seedMode": "fixed", "seed": 42424, "gpuVendor": "NVIDIA", "geoipMode": "auto"},
        {"seedMode": "inherit", "gpuVendor": "Intel"},
    )
    assert merged["seedMode"] == "fixed"
    assert merged["seed"] == 42424
    assert merged["gpuVendor"] == "Intel"
    assert merged["geoipMode"] == "auto"

    geo = GeoIpResult(
        exit_ip="198.51.100.77",
        country_code="US",
        timezone="America/New_York",
        locale="en-US",
        source="online",
    )
    launch_opts, ctx_kwargs, resolved = build_cloakbrowser_launch_plan(
        config={"seedMode": "fixed", "seed": 54321, "platform": "windows", "gpuVendor": "NVIDIA", "noise": False, "viewportMode": "native"},
        headless=False,
        base_context_kwargs={"viewport": {"width": 1440, "height": 900}, "storage_state": {"cookies": [], "origins": []}},
        geoip=geo,
        ephemeral=True,
    )
    assert launch_opts["ignore_default_args"] == list(CLOAK_IGNORE_DEFAULT_ARGS)
    args = launch_opts["args"]
    assert "--fingerprint=54321" in args
    assert "--fingerprint-platform=windows" in args
    assert "--fingerprint-gpu-vendor=NVIDIA" in args
    assert "--fingerprint-noise=false" in args
    assert "--fingerprint-timezone=America/New_York" in args
    assert "--lang=en-US" in args
    assert "--fingerprint-locale=en-US" in args
    assert "--fingerprint-webrtc-ip=198.51.100.77" in args
    assert "--ignore-gpu-blocklist" in args
    assert "--start-maximized" in args
    # Playwright CDP overrides stripped; native viewport applied
    assert "timezone_id" not in ctx_kwargs
    assert "locale" not in ctx_kwargs
    assert "viewport" not in ctx_kwargs
    assert ctx_kwargs["no_viewport"] is True
    assert ctx_kwargs["storage_state"] == {"cookies": [], "origins": []}
    assert resolved.timezone == "America/New_York"

    # Explicit timezone/locale override GeoIP, and custom viewport preserves viewport
    launch_opts2, ctx_kwargs2, resolved2 = build_cloakbrowser_launch_plan(
        config={"seedMode": "random_per_run", "viewportMode": "custom", "webrtcMode": "off"},
        headless=True,
        base_context_kwargs={"timezone_id": "Europe/London", "locale": "en-GB", "viewport": {"width": 1200, "height": 800}},
        geoip=geo,
    )
    assert "--fingerprint-timezone=Europe/London" in launch_opts2["args"]
    assert "--fingerprint-locale=en-GB" in launch_opts2["args"]
    assert all(not a.startswith("--fingerprint-webrtc-ip=") for a in launch_opts2["args"])
    assert "timezone_id" not in ctx_kwargs2 and "locale" not in ctx_kwargs2
    assert ctx_kwargs2["viewport"] == {"width": 1200, "height": 800}
    assert "no_viewport" not in ctx_kwargs2
    assert resolved2.timezone == "Europe/London"

    launch_opts3, _, _ = build_cloakbrowser_launch_plan(
        config={
            "seedMode": "fixed",
            "seed": 61234,
            "gpuVendor": "AMD",
            "gpuRenderer": "ANGLE (AMD, Radeon RX 7800 XT)",
        },
        headless=True,
    )
    assert "--fingerprint-gpu-vendor=AMD" in launch_opts3["args"]
    assert "--fingerprint-gpu-renderer=ANGLE (AMD, Radeon RX 7800 XT)" in launch_opts3["args"]


@pytest.mark.asyncio
async def test_geoip_resolution_online_first_and_offline_mmdb(tmp_path: Path, monkeypatch) -> None:
    assert country_to_locale("US") == "en-US"
    assert country_to_locale("jp") == "ja-JP"

    # 1. Proxy cache hit
    spec = ProxySpec(protocol="http", host="127.0.0.1", port=8080, country_code="DE", timezone="Europe/Berlin", exit_ip="203.0.113.10")
    res_cached = await resolve_geoip(spec, data_dir=tmp_path)
    assert res_cached.source == "proxy_cache"
    assert (res_cached.exit_ip, res_cached.country_code, res_cached.timezone, res_cached.locale) == (
        "203.0.113.10", "DE", "Europe/Berlin", "de-DE"
    )

    # 2. Online fallback when no offline MMDB exists
    monkeypatch.setattr("geefox_actuator.browser.geoip.Path.home", lambda: tmp_path / "home")
    assert find_offline_geoip_db(tmp_path) is None
    with patch(
        "geefox_actuator.browser.geoip._resolve_online_geoip",
        new=AsyncMock(return_value=GeoIpResult(exit_ip="198.51.100.5", country_code="SG", timezone="Asia/Singapore", locale="en-SG", source="online")),
    ):
        res_online = await resolve_geoip(proxy_url="http://127.0.0.1:8080", data_dir=tmp_path)
        assert res_online.source == "online"
        assert res_online.locale == "en-SG"

    # 3. Offline MMDB used automatically once present
    mmdb_bytes = build_synthetic_mmdb([("8.8.8.0/24", {"country": {"iso_code": "US"}, "location": {"time_zone": "America/Chicago"}})])
    db_file = tmp_path / "geoip" / "GeoLite2-City.mmdb"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_bytes(mmdb_bytes)
    assert find_offline_geoip_db(tmp_path) == db_file

    with patch("geefox_actuator.browser.geoip.resolve_exit_ip", new=AsyncMock(return_value="8.8.8.8")):
        res_offline = await resolve_geoip(data_dir=tmp_path)
        assert res_offline.source == "offline_mmdb"
        assert (res_offline.exit_ip, res_offline.country_code, res_offline.timezone, res_offline.locale) == (
            "8.8.8.8", "US", "America/Chicago", "en-US"
        )
    close_cached_mmdb_readers(db_file)


def test_geoip_db_manager_download_validate_and_delete(tmp_path: Path) -> None:
    valid_bytes = build_synthetic_mmdb([("8.8.8.0/24", {"country": {"iso_code": "US"}, "location": {"time_zone": "America/New_York"}})])

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = b"corrupt" if "bad" in self.path else valid_bytes
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        mgr = GeoIpDbManager(tmp_path)
        assert mgr.snapshot()["mode"] == "online"
        assert mgr.snapshot()["installed"] is False

        # Reject corrupt MMDB
        mgr.start_download(f"http://127.0.0.1:{server.server_port}/bad.mmdb")
        deadline = time.monotonic() + 5
        while mgr.snapshot()["state"] == "downloading" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert mgr.snapshot()["state"] == "error"
        assert mgr.snapshot()["installed"] is False

        # Download valid MMDB
        mgr.start_download(f"http://127.0.0.1:{server.server_port}/GeoLite2-City.mmdb")
        deadline = time.monotonic() + 5
        while mgr.snapshot()["state"] == "downloading" and time.monotonic() < deadline:
            time.sleep(0.05)
        snap = mgr.snapshot()
        assert snap["state"] == "completed"
        assert snap["installed"] is True
        assert snap["managed"] is True
        assert snap["mode"] == "offline_mmdb"
        assert snap["sizeBytes"] == len(valid_bytes)

        # Open cached reader (simulating Windows lock) then delete DB cleanly
        with MMDBReader(Path(snap["path"])):
            pass
        deleted = mgr.delete()
        assert deleted["installed"] is False
        assert deleted["mode"] == "online"
    finally:
        close_cached_mmdb_readers()
        server.shutdown()
        server.server_close()


def test_resolve_geoip_uses_proxy_spec_and_socks4_bridge(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from contextlib import asynccontextmanager

    monkeypatch.setattr("geefox_actuator.browser.geoip.Path.home", lambda: tmp_path / "home")

    http_spec = ProxySpec(protocol="http", host="2001:db8::1", port=8080, username="u@1", password="p:1")
    assert http_spec.as_url() == "http://u%401:p%3A1@[2001:db8::1]:8080"

    seen_urls: list[str | None] = []

    async def fake_online_geoip(proxy_url: str | None = None, *, timeout_seconds: float = 5.0) -> GeoIpResult:
        seen_urls.append(proxy_url)
        return GeoIpResult(exit_ip="198.51.100.77", country_code="US", timezone="America/New_York", locale="en-US", source="online")

    @asynccontextmanager
    async def fake_httpx_proxy_url(spec: ProxySpec | None):
        if spec and spec.protocol == "socks4":
            yield "http://127.0.0.1:49999"
        else:
            yield spec.as_url() if spec else None

    monkeypatch.setattr("geefox_actuator.browser.geoip._resolve_online_geoip", fake_online_geoip)
    monkeypatch.setattr("geefox_actuator.browser.geoip.httpx_proxy_url", fake_httpx_proxy_url)

    async def _run() -> None:
        res_http = await resolve_geoip(http_spec, data_dir=tmp_path, force_refresh=True)
        assert res_http.exit_ip == "198.51.100.77"
        socks4_spec = ProxySpec(protocol="socks4", host="127.0.0.1", port=1080)
        res_s4 = await resolve_geoip(socks4_spec, data_dir=tmp_path, force_refresh=True)
        assert res_s4.country_code == "US"

    asyncio.run(_run())
    assert seen_urls == [
        "http://u%401:p%3A1@[2001:db8::1]:8080",
        "http://127.0.0.1:49999",
    ]


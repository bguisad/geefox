"""Tests for Phase 2 CloakBrowser extension package, Profile Vault, Gate 1/2 guards, and cloak.* nodes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

from geefox_actuator.browser.fingerprint import (
    merge_fingerprint_configs,
    normalize_fingerprint_config,
    read_or_create_profile_seed,
)
from geefox_actuator.browser.geoip import GeoIpResult
from geefox_actuator.browser.profile_vault import (
    CloakProfileVault,
    is_profile_locked,
    normalize_profile_slug,
)
from geefox_actuator.browser.provider import BrowserProvider
from geefox_actuator.browser.proxy import ProxyResolverContext
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner, StepHistory
from geefox_actuator.engine.nodes.cloak_nodes import (
    CLOAK_ENGINE_REQUIRED_CODE,
    exec_cloak_fingerprint_probe,
    exec_cloak_identity_switch,
)
from geefox_actuator.engine.nodes.context_nodes import exec_flow_start
from geefox_actuator.engine.nodes.network_nodes import exec_net_proxy
from geefox_actuator.engine.scope import ExecutionScope
from geefox_actuator.models.ir import GFlowNode, GFlowWorkflow
from geefox_actuator.node_manager import NodeManagerStore
from geefox_actuator.server.app import create_actuator_app


# ---------------------------------------------------------------------------
# Fake CloakBrowser / Playwright test doubles (zero real browser launches)
# ---------------------------------------------------------------------------


class _FakePage:
    def __init__(self, context: _FakeContext, evaluate_fn=None) -> None:
        self.context = context
        self._evaluate_fn = evaluate_fn
        self._closed = False
        self.url = "about:blank"
        self.visited_urls: list[str] = []
        self.viewports: list[dict[str, int]] = []

    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        self._closed = True

    def on(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def once(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def remove_listener(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.url = url
        self.visited_urls.append(url)

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if self._evaluate_fn is not None:
            return await self._evaluate_fn(self, script, arg)
        return {
            "webdriver": False,
            "userAgent": "FakeCloakUA/146.0",
            "platform": "Win32",
            "languages": ["ja-JP", "ja"],
            "timezone": "Asia/Tokyo",
            "hardwareConcurrency": 8,
            "deviceMemory": 8,
            "webglVendor": "Google Inc. (NVIDIA)",
            "webglRenderer": "ANGLE (NVIDIA, GeForce RTX 4070)",
            "canvasHash": "deadbeef",
            "viewport": {"innerWidth": 1440, "innerHeight": 900},
            "webrtcLeakedIps": [],
        }

    async def screenshot(self, **_kwargs: Any) -> bytes:
        return b""

    async def set_viewport_size(self, viewport: dict[str, int]) -> None:
        self.viewports.append(dict(viewport))


class _FakeContext:
    def __init__(self, evaluate_fn=None) -> None:
        self._evaluate_fn = evaluate_fn
        self.pages: list[_FakePage] = []
        self.closed = False
        self.extra_headers: list[dict[str, str]] = []
        self.cookies: list[dict[str, Any]] = []

    async def new_page(self) -> _FakePage:
        page = _FakePage(self, evaluate_fn=self._evaluate_fn)
        self.pages.append(page)
        return page

    async def set_extra_http_headers(self, headers: dict[str, str]) -> None:
        self.extra_headers.append(dict(headers))

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies.extend(cookies)

    async def route(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def storage_state(self, indexed_db: bool = True) -> dict[str, Any]:
        return {"cookies": list(self.cookies), "origins": [], "indexedDb": indexed_db}

    async def close(self) -> None:
        self.closed = True
        for p in self.pages:
            p._closed = True


class _FakeCloakProvider(BrowserProvider):
    def __init__(
        self,
        data_dir: Path,
        *,
        fingerprint_config: dict[str, Any] | None = None,
        user_data_dir: str | Path | None = None,
        default_profile_name: str | None = None,
        evaluate_fn=None,
    ) -> None:
        self.kind = "cloakbrowser"
        self.data_dir = Path(data_dir)
        self.fingerprint_config = normalize_fingerprint_config(fingerprint_config or {})
        self.user_data_dir = Path(user_data_dir) if user_data_dir is not None else None
        self.default_profile_name = default_profile_name
        self._evaluate_fn = evaluate_fn
        self.new_context_calls: list[dict[str, Any]] = []
        self.recreate_calls: list[dict[str, Any]] = []
        self.spawn_calls: list[dict[str, Any]] = []
        self.children: list[_FakeCloakProvider] = []
        self.closed = False
        self._next_random_seed = 71000
        self.active_fingerprint: dict[str, Any] | None = None

    async def start(self) -> Any:
        return None

    def _compute_fp(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        override = kwargs.get("fingerprint_config")
        cfg = merge_fingerprint_configs(self.fingerprint_config, override)
        custom_dir = kwargs.get("custom_profile_dir") or self.user_data_dir
        profile_name = kwargs.get("profile_name") or self.default_profile_name or ""
        if cfg["seedMode"] == "fixed" and cfg.get("seed") is not None:
            seed = int(cfg["seed"])
        elif cfg["seedMode"] == "profile_persistent" and custom_dir is not None:
            seed = read_or_create_profile_seed(Path(custom_dir))
        else:
            self._next_random_seed += 1
            seed = self._next_random_seed
        platform = cfg["platform"] if cfg["platform"] != "auto" else "windows"
        tz = str(kwargs.get("timezone_id") or ("Asia/Tokyo" if cfg["geoipMode"] != "off" else ""))
        loc = str(kwargs.get("locale") or ("ja-JP" if cfg["geoipMode"] != "off" else ""))
        exit_ip = "203.0.113.88" if (kwargs.get("proxy_spec") is not None or kwargs.get("force_geoip_refresh")) else ""
        webrtc_ip = exit_ip if cfg["webrtcMode"] == "auto" else ""
        return {
            "seed": seed,
            "seedMode": cfg["seedMode"],
            "platform": platform,
            "gpuVendor": cfg["gpuVendor"],
            "gpuRenderer": cfg.get("gpuRenderer") or "",
            "timezone": tz,
            "locale": loc,
            "geoipMode": cfg["geoipMode"],
            "webrtcMode": cfg["webrtcMode"],
            "webrtcIp": webrtc_ip,
            "exitIp": exit_ip,
            "countryCode": "JP" if exit_ip else "",
            "viewportMode": cfg["viewportMode"],
            "profileName": profile_name,
        }

    async def new_context(self, **context_kwargs: Any) -> Any:
        self.new_context_calls.append(dict(context_kwargs))
        self.active_fingerprint = self._compute_fp(context_kwargs)
        return _FakeContext(evaluate_fn=self._evaluate_fn)

    async def recreate_browser(self, existing: Any = None, **context_kwargs: Any) -> Any:
        self.recreate_calls.append(dict(context_kwargs))
        if existing is not None:
            await existing.close()
        self.active_fingerprint = self._compute_fp(context_kwargs)
        return _FakeContext(evaluate_fn=self._evaluate_fn)

    def spawn_isolated(self, **kwargs: Any) -> _FakeCloakProvider:
        self.spawn_calls.append(dict(kwargs))
        merged = merge_fingerprint_configs(self.fingerprint_config, kwargs.get("fingerprint_config"))
        child = _FakeCloakProvider(
            self.data_dir,
            fingerprint_config=merged,
            user_data_dir=kwargs.get("user_data_dir"),
            default_profile_name=kwargs.get("profile_name"),
            evaluate_fn=self._evaluate_fn,
        )
        self.children.append(child)
        return child

    async def close(self) -> None:
        self.closed = True


class _NonCloakProvider(BrowserProvider):
    kind = "playwright"

    def __init__(self) -> None:
        self.new_context_called = False

    async def start(self) -> Any:
        raise AssertionError("Browser should not start on blocked cloak workflows")

    async def new_context(self, **context_kwargs: Any) -> Any:
        self.new_context_called = True
        raise AssertionError("Browser context should not be created")

    async def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# 1. CloakProfileVault unit tests
# ---------------------------------------------------------------------------


def test_cloak_profile_vault_crud_slug_and_locking(tmp_path: Path) -> None:
    assert normalize_profile_slug("  US_Shop.01 ") == "us_shop.01"
    cn_slug_with_ascii = normalize_profile_slug("美区店铺A")
    assert cn_slug_with_ascii.startswith("a-") and len(cn_slug_with_ascii) > 6
    cn_slug_pure = normalize_profile_slug("美区店铺")
    assert cn_slug_pure.startswith("profile-") and len(cn_slug_pure) > 8

    for bad in ("", "   ", "../evil", "dir/sub", "a\\b", ".", "..", "x" * 81):
        with pytest.raises(ValueError):
            normalize_profile_slug(bad)

    vault = CloakProfileVault(tmp_path / "vault")
    p1 = vault.create_profile("US Store 01", seed=42424, platform="windows", note="California proxy")
    assert p1["seed"] == 42424
    assert p1["platform"] == "windows"
    assert p1["note"] == "California proxy"
    assert vault.get_or_create_profile("US Store 01")["seed"] == 42424

    with pytest.raises(ValueError):
        vault.create_profile("US Store 01")

    p2 = vault.create_profile("自动种子档案")
    assert 10000 <= p2["seed"] <= 99999
    assert len(vault.list_profiles()) == 2

    reset_explicit = vault.reset_seed(p1["slug"], seed=55555)
    assert reset_explicit["seed"] == 55555
    reset_rand = vault.reset_seed(p1["slug"])
    assert 10000 <= reset_rand["seed"] <= 99999

    async def _test_lock() -> None:
        order: list[str] = []

        async def _worker_one() -> None:
            async with vault.lock_profile(p1["slug"]) as locked_rec:
                order.append("w1_enter")
                assert is_profile_locked(locked_rec["path"])
                with pytest.raises(RuntimeError):
                    vault.reset_seed(p1["slug"], seed=11111)
                with pytest.raises(RuntimeError):
                    vault.delete_profile(p1["slug"])
                await asyncio.sleep(0.05)
                order.append("w1_exit")

        async def _worker_two() -> None:
            await asyncio.sleep(0.01)
            async with vault.lock_profile(p1["slug"]):
                order.append("w2_enter")

        await asyncio.gather(_worker_one(), _worker_two())
        assert order == ["w1_enter", "w1_exit", "w2_enter"]
        assert not is_profile_locked(p1["path"])

    asyncio.run(_test_lock())

    assert vault.delete_profile(p1["slug"]) is True
    assert vault.get_profile(p1["slug"]) is None


# ---------------------------------------------------------------------------
# 2. Gate 1 (builtin.cloakbrowser) + Profile Vault HTTP API
# ---------------------------------------------------------------------------


def test_cloak_package_gate1_and_vault_http_api(tmp_path: Path) -> None:
    installed_flag = {"installed": False, "active": False}
    app = create_actuator_app(str(tmp_path / "app"))
    nm: NodeManagerStore = app.state.node_manager
    nm.set_runtime_status_provider(
        lambda: {
            "cloakbrowserInstalled": installed_flag["installed"],
            "cloakbrowserActive": installed_flag["active"],
            "activeRuntimeId": "rt_cloakbrowser" if installed_flag["active"] else "rt_chrome",
            "activeRuntimeName": "CloakBrowser" if installed_flag["active"] else "Chrome",
        }
    )

    with TestClient(app) as client:
        # Engine missing -> status=engine_missing, toggle blocked (409), save+enable blocked (422), probe ok=False
        pkgs = {p["id"]: p for p in client.get("/node-manager/packages").json()["packages"]}
        cloak_pkg = pkgs["builtin.cloakbrowser"]
        assert cloak_pkg["enabled"] is False
        assert cloak_pkg["status"] == "engine_missing"
        assert cloak_pkg["engineStatus"]["installed"] is False

        assert client.patch("/node-manager/packages/builtin.cloakbrowser/enabled", json={"enabled": True}).status_code == 409
        assert client.patch("/node-manager/nodes/cloak.identity_switch/enabled", json={"enabled": True}).status_code == 409

        save_blocked = client.put(
            "/node-manager/configs/builtin.cloakbrowser/profiles/new",
            json={"name": "Cloak 默认", "values": {"maxConcurrentInstances": 6}, "isDefault": True, "enableAfterSave": True},
        )
        assert save_blocked.status_code == 422
        pkgs_after = {p["id"]: p for p in client.get("/node-manager/packages").json()["packages"]}
        assert pkgs_after["builtin.cloakbrowser"]["enabled"] is False

        probe_missing = client.post("/node-manager/configs/builtin.cloakbrowser/test", json={"values": {}})
        assert probe_missing.status_code == 200
        assert probe_missing.json()["ok"] is False

        # Install engine (even while Chrome remains active runtime): enabling package succeeds
        installed_flag["installed"] = True
        assert client.patch("/node-manager/packages/builtin.cloakbrowser/enabled", json={"enabled": True}).status_code == 200
        pkgs_ready = {p["id"]: p for p in client.get("/node-manager/packages").json()["packages"]}
        assert pkgs_ready["builtin.cloakbrowser"]["enabled"] is True
        assert pkgs_ready["builtin.cloakbrowser"]["engineStatus"]["installed"] is True
        assert pkgs_ready["builtin.cloakbrowser"]["engineStatus"]["active"] is False

        # Concurrency cap validation (1..16)
        assert client.put(
            "/node-manager/configs/builtin.cloakbrowser/profiles/new",
            json={"name": "Bad Zero", "values": {"maxConcurrentInstances": 0}, "isDefault": False},
        ).status_code == 422
        assert client.put(
            "/node-manager/configs/builtin.cloakbrowser/profiles/new",
            json={"name": "Bad Over", "values": {"maxConcurrentInstances": 17}, "isDefault": False},
        ).status_code == 422
        ok_save = client.put(
            "/node-manager/configs/builtin.cloakbrowser/profiles/new",
            json={"name": "Cap 8", "values": {"maxConcurrentInstances": 8}, "isDefault": True},
        )
        assert ok_save.status_code == 200
        assert nm.get_cloak_settings()["maxConcurrentInstances"] == 8

        test_res = client.post("/node-manager/configs/builtin.cloakbrowser/test", json={"values": {"maxConcurrentInstances": 8}})
        assert test_res.status_code == 200
        assert test_res.json()["ok"] is True

        # Profile Vault HTTP CRUD + 409 lock guard
        created = client.post(
            "/node-manager/cloak/profiles",
            json={"name": "EU_Shop_A", "seed": 23456, "platform": "linux", "note": "DE"},
        )
        assert created.status_code == 201
        slug = created.json()["profile"]["slug"]
        assert client.get("/node-manager/cloak/profiles").json()["profiles"][0]["seed"] == 23456

        reset = client.post(f"/node-manager/cloak/profiles/{slug}/reset-seed", json={"seed": 34567})
        assert reset.status_code == 200
        assert reset.json()["profile"]["seed"] == 34567

        vault_dir = Path(client.get("/node-manager/cloak/profiles").json()["vaultDir"])
        with patch("geefox_actuator.browser.profile_vault.is_profile_locked", return_value=True):
            assert client.post(f"/node-manager/cloak/profiles/{slug}/reset-seed", json={}).status_code == 409
            assert client.delete(f"/node-manager/cloak/profiles/{slug}").status_code == 409
        assert vault_dir.exists()

        deleted = client.delete(f"/node-manager/cloak/profiles/{slug}")
        assert deleted.status_code == 200
        assert deleted.json()["profiles"] == []


# ---------------------------------------------------------------------------
# 3. Gate 2 Runtime Hard Intercept (CLOAK_ENGINE_REQUIRED)
# ---------------------------------------------------------------------------


def test_gate2_cloak_engine_required_intercepts_before_launch(tmp_path: Path) -> None:
    wf_probe = GFlowWorkflow.model_validate(
        {
            "id": "wf_cloak_gate",
            "name": "Cloak Gate Test",
            "nodes": [
                {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "eager"}},
                {"id": "probe", "slug": "probe", "type": "cloak.fingerprint_probe", "label": "Probe", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "start", "target": "probe"}],
        }
    )
    wf_disabled = GFlowWorkflow.model_validate(
        {
            "id": "wf_cloak_disabled",
            "name": "Disabled Cloak Node",
            "nodes": [
                {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "none"}},
                {"id": "sw", "slug": "sw", "type": "cloak.identity_switch", "label": "Switch", "disabled": True, "config": {}},
            ],
            "edges": [{"id": "e1", "source": "start", "target": "sw"}],
        }
    )

    async def _run() -> None:
        non_cloak = _NonCloakProvider()
        sess = BrowserSession(provider=non_cloak, artifact_dir=tmp_path / "artifacts")
        runner = ActuatorRunner(capture_step_frames=False)

        # Full run returns failed result without ever launching browser
        res = await runner.run(wf_probe, session=sess)
        assert res.status == "failed"
        assert res.error and CLOAK_ENGINE_REQUIRED_CODE in res.error
        assert not non_cloak.new_context_called

        # run_through_step raises ValueError immediately
        with pytest.raises(ValueError, match=CLOAK_ENGINE_REQUIRED_CODE):
            await runner.run_through_step(wf_probe, "probe", sess, StepHistory(workflow_id=wf_probe.id, inputs={}))

        # run_single_step raises ValueError immediately
        with pytest.raises(ValueError, match=CLOAK_ENGINE_REQUIRED_CODE):
            await runner.run_single_step(wf_probe, "probe", sess)

        # Disabled cloak.* node is skipped and does NOT trigger Gate 2
        res_ok = await runner.run(wf_disabled, session=sess)
        assert res_ok.status == "completed"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. flow.start & net.proxy CloakBrowser integration
# ---------------------------------------------------------------------------


def test_flow_start_and_net_proxy_cloak_integration(tmp_path: Path) -> None:
    provider = _FakeCloakProvider(tmp_path, fingerprint_config={"seedMode": "fixed", "seed": 22222, "geoipMode": "auto"})
    proxy_store = {
        "px_jp": {
            "id": "px_jp",
            "name": "JP Node",
            "protocol": "http",
            "host": "10.0.0.2",
            "port": 8080,
            "enabled": True,
            "timezone": "Asia/Tokyo",
            "countryCode": "JP",
            "exitIp": "203.0.113.88",
        }
    }
    proxy_ctx = ProxyResolverContext(
        resolve_profile=lambda pid: proxy_store.get(pid or ""),
        list_enabled_profiles=lambda grp=None: list(proxy_store.values()),
    )

    async def _scenario() -> None:
        sess = BrowserSession(provider=provider, artifact_dir=tmp_path / "art")
        scope = ExecutionScope()

        # Lazy flow.start with default empty locale/timezone and GeoIP override
        start_lazy = GFlowNode(
            id="s1",
            slug="s1",
            type="flow.start",
            label="Start",
            config={
                "browserMode": "lazy",
                "proxyMode": "profile",
                "proxyProfileId": "px_jp",
                "fingerprintMode": "fixed",
                "fingerprintSeed": 33333,
                "geoipMode": "auto",
                "webrtcMode": "align_proxy",
                "viewportMode": "native",
                "locale": "fr-FR",
                "timezoneId": "Europe/Paris",
            },
        )
        r1 = await exec_flow_start(start_lazy, sess, scope, proxy_context=proxy_ctx)
        assert not sess.is_started
        assert r1["fingerprint"] is None
        assert sess.pending_fingerprint_config is not None
        assert sess.pending_fingerprint_config["seed"] == 33333
        assert sess.pending_fingerprint_config["webrtcMode"] == "auto"
        assert "locale" not in (sess._pending_browser_config or {}).get("ctx_opts", {})
        assert "timezone_id" not in (sess._pending_browser_config or {}).get("ctx_opts", {})

        # Eager start applies compiled fingerprint
        start_eager = GFlowNode(
            id="s2",
            slug="s2",
            type="flow.start",
            label="Start2",
            config={
                "browserMode": "eager",
                "proxyMode": "profile",
                "proxyProfileId": "px_jp",
                "fingerprintMode": "fixed",
                "fingerprintSeed": 44444,
                "fingerprintPlatform": "macos",
            },
        )
        r2 = await exec_flow_start(start_eager, sess, scope, proxy_context=proxy_ctx)
        assert sess.is_started
        assert len(provider.new_context_calls) == 1
        assert r2["fingerprint"]["seed"] == 44444
        assert r2["fingerprint"]["platform"] == "macos"

        # Active Cloak session restarts when next flow.start specifies random_per_run
        start_rand = GFlowNode(
            id="s3",
            slug="s3",
            type="flow.start",
            label="StartRand",
            config={"browserMode": "lazy", "fingerprintMode": "random_per_run"},
        )
        r3 = await exec_flow_start(start_rand, sess, scope, proxy_context=proxy_ctx)
        assert len(provider.recreate_calls) == 1
        assert r3["fingerprint"]["seed"] != 44444

        # net.proxy with keep / rotate_random / fixed
        px_keep = GFlowNode(
            id="p1",
            slug="p1",
            type="net.proxy",
            label="ProxyKeep",
            config={"action": "profile", "proxyProfileId": "px_jp", "syncGeoFingerprint": True, "fingerprintAction": "keep"},
        )
        kept_seed = sess.active_fingerprint["seed"]
        rp1 = await exec_net_proxy(px_keep, sess, scope, proxy_context=proxy_ctx)
        assert rp1["processRestarted"] is True
        assert rp1["fingerprintSeed"] == kept_seed
        assert rp1["locale"] == "ja-JP"
        assert rp1["webrtcIp"] == "203.0.113.88"

        px_rot = GFlowNode(
            id="p2",
            slug="p2",
            type="net.proxy",
            label="ProxyRotateFP",
            config={"action": "direct", "syncGeoFingerprint": True, "fingerprintAction": "rotate_random"},
        )
        rp2 = await exec_net_proxy(px_rot, sess, scope, proxy_context=proxy_ctx)
        assert rp2["processRestarted"] is True
        assert rp2["fingerprintSeed"] != kept_seed

        px_fixed = GFlowNode(
            id="p3",
            slug="p3",
            type="net.proxy",
            label="ProxyFixedFP",
            config={"action": "direct", "syncGeoFingerprint": True, "fingerprintAction": "fixed", "fingerprintSeed": 55555},
        )
        rp3 = await exec_net_proxy(px_fixed, sess, scope, proxy_context=proxy_ctx)
        assert rp3["fingerprintSeed"] == 55555

        await sess.close()
        assert sess.active_fingerprint is None

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 5. cloak.identity_switch & cloak.fingerprint_probe
# ---------------------------------------------------------------------------


def test_cloak_identity_switch_and_probe(tmp_path: Path) -> None:
    nm = NodeManagerStore(tmp_path / "nm")
    nm.set_runtime_status_provider(lambda: {"cloakbrowserInstalled": True, "cloakbrowserActive": True})
    nm.set_package_enabled("builtin.cloakbrowser", True)

    probe_payload: dict[str, Any] = {
        "webdriver": False,
        "userAgent": "Mozilla/5.0",
        "platform": "Win32",
        "languages": ["ja-JP"],
        "timezone": "Asia/Tokyo",
        "hardwareConcurrency": 8,
        "deviceMemory": 8,
        "webglVendor": "NVIDIA",
        "webglRenderer": "RTX 4070",
        "canvasHash": "abc12345",
        "viewport": {"innerWidth": 1440, "innerHeight": 900},
        "webrtcLeakedIps": ["203.0.113.88"],
    }

    async def _eval(_page, _script, _arg) -> dict[str, Any]:
        return dict(probe_payload)

    provider = _FakeCloakProvider(tmp_path, evaluate_fn=_eval)

    async def _scenario() -> None:
        sess = BrowserSession(provider=provider, artifact_dir=tmp_path / "art")
        scope = ExecutionScope()

        # 1. Fixed mode
        n_fixed = GFlowNode(
            id="id1",
            slug="id1",
            type="cloak.identity_switch",
            label="Fixed",
            config={"mode": "fixed", "seed": 24680, "platform": "windows", "gpuVendor": "AMD", "gpuRenderer": "Radeon"},
        )
        r_fixed = await exec_cloak_identity_switch(n_fixed, sess, scope, node_manager=nm)
        assert r_fixed["seed"] == 24680
        assert r_fixed["platform"] == "windows"

        # 2. Random mode
        n_rand = GFlowNode(
            id="id2",
            slug="id2",
            type="cloak.identity_switch",
            label="Random",
            config={"mode": "random"},
        )
        r_rand = await exec_cloak_identity_switch(n_rand, sess, scope, node_manager=nm)
        assert r_rand["processRestarted"] is True
        assert r_rand["seed"] != 24680

        # 3. Profile Vault mode auto-creates & touches profile
        n_prof = GFlowNode(
            id="id3",
            slug="id3",
            type="cloak.identity_switch",
            label="Vault",
            config={"mode": "profile", "profileName": "SwitchVault01", "platform": "linux"},
        )
        r_prof = await exec_cloak_identity_switch(n_prof, sess, scope, node_manager=nm)
        assert r_prof["profileName"] == "SwitchVault01"
        assert nm.get_cloak_vault().get_profile("SwitchVault01") is not None

        # 4. refresh_geoip mode
        n_geo = GFlowNode(
            id="id4",
            slug="id4",
            type="cloak.identity_switch",
            label="Geo",
            config={"mode": "refresh_geoip"},
        )
        r_geo = await exec_cloak_identity_switch(n_geo, sess, scope, node_manager=nm)
        assert r_geo["exitIp"] == "203.0.113.88"

        # 5. Fingerprint probe: ipGeoConsistent vs warnings vs failOnMismatch
        geo_ok = GeoIpResult(exit_ip="203.0.113.88", country_code="JP", timezone="Asia/Tokyo", locale="ja-JP", source="online")
        n_probe = GFlowNode(
            id="p1",
            slug="p1",
            type="cloak.fingerprint_probe",
            label="Probe",
            config={"checkExitIp": True, "checkWebRtcLeak": True, "failOnMismatch": False},
        )
        with patch("geefox_actuator.engine.nodes.cloak_nodes.resolve_geoip", AsyncMock(return_value=geo_ok)):
            res_clean = await exec_cloak_fingerprint_probe(n_probe, sess, scope, node_manager=nm)
        assert res_clean["ipGeoConsistent"] is True
        assert res_clean["warnings"] == []

        # Inject webdriver=True, SwiftShader, tz mismatch, and public IP leak
        probe_payload["webdriver"] = True
        probe_payload["webglRenderer"] = "Google SwiftShader"
        probe_payload["timezone"] = "UTC"
        probe_payload["webrtcLeakedIps"] = ["1.1.1.1"]

        n_probe_strict = GFlowNode(
            id="p2",
            slug="p2",
            type="cloak.fingerprint_probe",
            label="ProbeStrict",
            config={"checkExitIp": True, "checkWebRtcLeak": True, "failOnMismatch": True},
        )
        with patch("geefox_actuator.engine.nodes.cloak_nodes.resolve_geoip", AsyncMock(return_value=geo_ok)):
            res_warn = await exec_cloak_fingerprint_probe(n_probe, sess, scope, node_manager=nm)
            assert res_warn["ipGeoConsistent"] is False
            assert len(res_warn["warnings"]) == 4

            with pytest.raises(ValueError, match="自检失败"):
                await exec_cloak_fingerprint_probe(n_probe_strict, sess, scope, node_manager=nm)

        await sess.close()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 6. cloak.profile_scope container via ActuatorRunner.run
# ---------------------------------------------------------------------------


def test_cloak_profile_scope_container_isolation_artifacts_and_unlock(tmp_path: Path) -> None:
    nm = NodeManagerStore(tmp_path / "nm")
    nm.set_runtime_status_provider(lambda: {"cloakbrowserInstalled": True, "cloakbrowserActive": True})
    nm.set_package_enabled("builtin.cloakbrowser", True)
    vault = nm.get_cloak_vault()
    vault_rec = vault.create_profile("ScopedMerchant", seed=65432, platform="macos")

    observed_lock_during_probe: list[bool] = []
    probe_fail = {"flag": False}

    async def _eval(_page, _script, _arg) -> dict[str, Any]:
        observed_lock_during_probe.append(is_profile_locked(vault_rec["path"]))
        if probe_fail["flag"]:
            raise RuntimeError("boom inside scope")
        return {
            "webdriver": False,
            "platform": "MacIntel",
            "timezone": "Asia/Tokyo",
            "webglRenderer": "Apple M2",
            "webrtcLeakedIps": [],
        }

    provider = _FakeCloakProvider(tmp_path, evaluate_fn=_eval)

    def _build_workflow(identity_mode: str, *, seed: int | None = None, profile_name: str = "") -> GFlowWorkflow:
        scope_cfg: dict[str, Any] = {
            "identityMode": identity_mode,
            "platform": "macos",
            "geoipMode": "auto",
            "webrtcMode": "align_proxy",
            "viewportMode": "native",
            "proxyMode": "direct",
        }
        if seed is not None:
            scope_cfg["seed"] = seed
        if profile_name:
            scope_cfg["profileName"] = profile_name

        return GFlowWorkflow.model_validate(
            {
                "id": f"wf_scope_{identity_mode}",
                "name": "Scope Test",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {"id": "scope1", "slug": "scope1", "type": "cloak.profile_scope", "label": "Scope", "config": scope_cfg},
                    {
                        "id": "compose1",
                        "slug": "compose1",
                        "type": "data.transform",
                        "label": "Read $cloak",
                        "parentId": "scope1",
                        "config": {
                            "operation": "composeObject",
                            "fields": [
                                {"key": "seed", "value": {"$kind": "ref", "path": "$cloak.seed"}},
                                {"key": "profileName", "value": {"$kind": "ref", "path": "$cloak.profileName"}},
                            ],
                        },
                    },
                    {
                        "id": "probe_in",
                        "slug": "probe_in",
                        "type": "cloak.fingerprint_probe",
                        "label": "ProbeInScope",
                        "parentId": "scope1",
                        "config": {"checkExitIp": False, "checkWebRtcLeak": False},
                    },
                    {
                        "id": "emit_in",
                        "slug": "emit_in",
                        "type": "output.emit",
                        "label": "EmitInScope",
                        "parentId": "scope1",
                        "config": {
                            "source": {"$kind": "ref", "path": "compose1.value"},
                            "datasetName": "scoped_rows",
                            "exportFormat": "json",
                        },
                    },
                ],
                "edges": [
                    {"id": "e1", "source": "start", "target": "scope1"},
                    {"id": "e2", "source": "compose1", "target": "probe_in"},
                    {"id": "e3", "source": "probe_in", "target": "emit_in"},
                ],
            }
        )

    async def _scenario() -> None:
        runner = ActuatorRunner(node_manager=nm, capture_step_frames=False)

        # 1) ephemeral_random + ephemeral_fixed
        for mode, fixed_seed in (("ephemeral_random", None), ("ephemeral_fixed", 51515)):
            sess = BrowserSession(provider=provider, artifact_dir=tmp_path / f"art_{mode}")
            res = await runner.run(_build_workflow(mode, seed=fixed_seed), session=sess)
            assert res.status == "completed", res.error
            assert provider.spawn_calls[-1]["force_ephemeral"] is True
            assert len(res.datasets["scoped_rows"]) == 1
            if fixed_seed is not None:
                assert res.nodeOutputs["scope1"]["seed"] == fixed_seed
                assert res.datasets["scoped_rows"][0]["seed"] == fixed_seed
            assert len(res.artifacts) == 1
            assert provider.children[-1].closed is True
            await sess.close()

        # 2) vault_profile: holds lock during child execution, merges artifact, releases on exit
        observed_lock_during_probe.clear()
        sess_v = BrowserSession(provider=provider, artifact_dir=tmp_path / "art_vault")
        res_v = await runner.run(_build_workflow("vault_profile", profile_name="ScopedMerchant"), session=sess_v)
        assert res_v.status == "completed", res_v.error
        assert provider.spawn_calls[-1]["force_ephemeral"] is False
        assert provider.spawn_calls[-1]["profile_name"] == "ScopedMerchant"
        assert res_v.nodeOutputs["scope1"]["seed"] == 65432
        assert res_v.datasets["scoped_rows"][0]["profileName"] == "ScopedMerchant"
        assert observed_lock_during_probe == [True]
        assert not is_profile_locked(vault_rec["path"])
        assert len(res_v.artifacts) == 1
        assert provider.children[-1].closed is True
        await sess_v.close()

        # 3) vault_profile releases lock and closes child session even when child node raises
        probe_fail["flag"] = True
        sess_err = BrowserSession(provider=provider, artifact_dir=tmp_path / "art_err")
        res_err = await runner.run(_build_workflow("vault_profile", profile_name="ScopedMerchant"), session=sess_err)
        assert res_err.status == "failed"
        assert "boom inside scope" in (res_err.error or "")
        assert not is_profile_locked(vault_rec["path"])
        assert provider.children[-1].closed is True
        await sess_err.close()

    asyncio.run(_scenario())

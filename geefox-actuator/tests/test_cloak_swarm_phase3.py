"""Tests for Phase 3 `cloak.swarm_pool` multi-fingerprint concurrency, safety locks, and cleanup."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
import uuid

import pytest

from geefox_actuator.browser.fingerprint import (
    merge_fingerprint_configs,
    normalize_fingerprint_config,
    read_or_create_profile_seed,
)
from geefox_actuator.browser.profile_vault import is_profile_locked
from geefox_actuator.browser.provider import BrowserProvider
from geefox_actuator.browser.proxy import ProxyResolverContext
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner, StepHistory
from geefox_actuator.engine.nodes.cloak_nodes import (
    CLOAK_ENGINE_REQUIRED_CODE,
    parse_swarm_seeds,
    parse_swarm_string_list,
    resolve_swarm_concurrency_cap,
    resolve_swarm_platform,
)
from geefox_actuator.models.events import ActuatorEvent
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_manager import NodeManagerStore


# ---------------------------------------------------------------------------
# Fake Swarm CloakBrowser Provider (creates real ephemeral directories to verify cleanup)
# ---------------------------------------------------------------------------


class _SwarmFakePage:
    def __init__(self, context: _SwarmFakeContext) -> None:
        self.context = context
        self._closed = False
        self.url = "https://example.test/ready"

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

    async def screenshot(self, **_kwargs: Any) -> bytes:
        return b"\xff\xd8\xff\xd9"


class _SwarmFakeContext:
    def __init__(self) -> None:
        self.pages: list[_SwarmFakePage] = []
        self.closed = False

    async def new_page(self) -> _SwarmFakePage:
        p = _SwarmFakePage(self)
        self.pages.append(p)
        return p

    async def set_extra_http_headers(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def add_cookies(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def route(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def close(self) -> None:
        self.closed = True
        for p in self.pages:
            p._closed = True


class _SwarmTracker:
    def __init__(self) -> None:
        self.seed_counter = 80000
        self.active_sessions = 0
        self.max_active_sessions = 0
        self.total_opened = 0
        self.total_closed = 0
        self.spawn_calls: list[dict[str, Any]] = []
        self.child_providers: list[_SwarmFakeProvider] = []


class _SwarmFakeProvider(BrowserProvider):
    def __init__(
        self,
        data_dir: Path,
        *,
        tracker: _SwarmTracker | None = None,
        fingerprint_config: dict[str, Any] | None = None,
        user_data_dir: str | Path | None = None,
        force_ephemeral: bool = False,
        default_profile_name: str | None = None,
    ) -> None:
        self.kind = "cloakbrowser"
        self.data_dir = Path(data_dir)
        self.tracker = tracker or _SwarmTracker()
        self.fingerprint_config = normalize_fingerprint_config(fingerprint_config or {})
        self.user_data_dir = Path(user_data_dir) if user_data_dir is not None else None
        self.force_ephemeral = force_ephemeral
        self.default_profile_name = default_profile_name
        self.active_fingerprint: dict[str, Any] | None = None
        self._ephemeral_dir: Path | None = None
        self._counted_open = False
        self.closed = False

    async def start(self) -> Any:
        return None

    async def new_context(self, **context_kwargs: Any) -> _SwarmFakeContext:
        override = context_kwargs.get("fingerprint_config")
        cfg = merge_fingerprint_configs(self.fingerprint_config, override)
        custom_dir = context_kwargs.get("custom_profile_dir") or self.user_data_dir
        profile_name = context_kwargs.get("profile_name") or self.default_profile_name or ""

        if self.force_ephemeral:
            eph_dir = (self.data_dir / "ephemeral-profiles" / f"cloak-{uuid.uuid4().hex[:10]}").resolve()
            eph_dir.mkdir(parents=True, exist_ok=True)
            (eph_dir / "marker.tmp").write_text("active", encoding="utf-8")
            self._ephemeral_dir = eph_dir

        if cfg["seedMode"] == "fixed" and cfg.get("seed") is not None:
            seed = int(cfg["seed"])
        elif cfg["seedMode"] == "profile_persistent" and custom_dir is not None:
            seed = read_or_create_profile_seed(Path(custom_dir))
        else:
            self.tracker.seed_counter += 1
            seed = self.tracker.seed_counter

        platform = cfg["platform"] if cfg["platform"] != "auto" else "windows"
        px_spec = context_kwargs.get("proxy_spec")
        exit_ip = (getattr(px_spec, "exit_ip", None) or "203.0.113.55") if px_spec is not None else ""
        cc = (getattr(px_spec, "country_code", None) or "US") if px_spec is not None else ""

        self.active_fingerprint = {
            "seed": seed,
            "seedMode": cfg["seedMode"],
            "platform": platform,
            "timezone": "America/New_York" if px_spec else "",
            "locale": "en-US" if px_spec else "",
            "webrtcIp": exit_ip if cfg["webrtcMode"] == "auto" else "",
            "exitIp": exit_ip,
            "countryCode": cc,
            "geoipMode": cfg["geoipMode"],
            "viewportMode": cfg["viewportMode"],
            "ephemeral": bool(self.force_ephemeral),
            "profileName": profile_name,
        }

        if not self._counted_open:
            self._counted_open = True
            self.tracker.total_opened += 1
            self.tracker.active_sessions += 1
            self.tracker.max_active_sessions = max(
                self.tracker.max_active_sessions, self.tracker.active_sessions
            )
        return _SwarmFakeContext()

    def spawn_isolated(self, **kwargs: Any) -> _SwarmFakeProvider:
        self.tracker.spawn_calls.append(dict(kwargs))
        merged = merge_fingerprint_configs(self.fingerprint_config, kwargs.get("fingerprint_config"))
        child = _SwarmFakeProvider(
            self.data_dir,
            tracker=self.tracker,
            fingerprint_config=merged,
            user_data_dir=kwargs.get("user_data_dir"),
            force_ephemeral=bool(kwargs.get("force_ephemeral", True)),
            default_profile_name=kwargs.get("profile_name"),
        )
        self.tracker.child_providers.append(child)
        return child

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            if self._counted_open:
                self._counted_open = False
                self.tracker.active_sessions = max(0, self.tracker.active_sessions - 1)
                self.tracker.total_closed += 1
            if self._ephemeral_dir is not None and self._ephemeral_dir.exists():
                import shutil

                shutil.rmtree(self._ephemeral_dir, ignore_errors=True)
                self._ephemeral_dir = None


class _NonCloakStubProvider(BrowserProvider):
    kind = "playwright"

    def __init__(self) -> None:
        self.started = False

    async def start(self) -> Any:
        self.started = True
        raise AssertionError("Should not start non-Cloak browser")

    async def new_context(self, **_kwargs: Any) -> Any:
        self.started = True
        raise AssertionError("Should not create context on non-Cloak engine")

    async def close(self) -> None:
        return None


def _setup_cloak_nm(tmp_path: Path, *, cap: int = 4) -> NodeManagerStore:
    nm = NodeManagerStore(tmp_path / "nm")
    nm.set_runtime_status_provider(lambda: {"cloakbrowserInstalled": True, "cloakbrowserActive": True})
    nm.set_package_enabled("builtin.cloakbrowser", True)
    nm.save_profile(
        "builtin.cloakbrowser",
        None,
        name="Swarm Default",
        values={"maxConcurrentInstances": cap},
        is_default=True,
    )
    return nm


# ---------------------------------------------------------------------------
# 1. Helper unit checks
# ---------------------------------------------------------------------------


def test_swarm_helpers_and_gate2_check(tmp_path: Path) -> None:
    assert parse_swarm_string_list("a, b\n c , ") == ["a", "b", "c"]
    assert parse_swarm_string_list('["x", "y"]') == ["x", "y"]
    assert parse_swarm_seeds("21001, 21002") == [21001, 21002]
    assert resolve_swarm_platform("rotate_os", 0) == "windows"
    assert resolve_swarm_platform("rotate_os", 1) == "macos"
    assert resolve_swarm_platform("rotate_os", 2) == "linux"
    assert resolve_swarm_platform("inherit", 0) is None

    nm = _setup_cloak_nm(tmp_path, cap=6)
    assert resolve_swarm_concurrency_cap(nm) == 6

    wf = GFlowWorkflow.model_validate(
        {
            "id": "wf_swarm_gate",
            "name": "Swarm Gate",
            "nodes": [
                {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                {"id": "swarm1", "slug": "swarm1", "type": "cloak.swarm_pool", "label": "Swarm", "config": {"dispatchMode": "multi_identity", "instanceCount": 2}},
            ],
            "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
        }
    )
    non_cloak = _NonCloakStubProvider()
    sess = BrowserSession(provider=non_cloak, artifact_dir=tmp_path / "art_gate")
    runner = ActuatorRunner(node_manager=nm, capture_step_frames=False)
    res = asyncio.run(runner.run(wf, session=sess))
    assert res.status == "failed"
    assert res.error and CLOAK_ENGINE_REQUIRED_CODE in res.error
    assert not non_cloak.started


# ---------------------------------------------------------------------------
# 2. worker_pool, rotateIdentityEvery, single-slot preview, grouped traces
# ---------------------------------------------------------------------------


def test_swarm_worker_pool_rotation_preview_and_grouped_traces(tmp_path: Path) -> None:
    nm = _setup_cloak_nm(tmp_path, cap=4)
    data_dir = tmp_path / "data"
    provider = _SwarmFakeProvider(data_dir)
    slot_preview_shared: dict[int, bool] = {}

    wf = GFlowWorkflow.model_validate(
        {
            "id": "wf_worker_pool",
            "name": "Worker Pool Test",
            "nodes": [
                {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                {
                    "id": "swarm1",
                    "slug": "swarm1",
                    "type": "cloak.swarm_pool",
                    "label": "Swarm Pool",
                    "config": {
                        "dispatchMode": "worker_pool",
                        "items": [0, 1, 2, 3, 4, 5],
                        "concurrency": 2,
                        "rotateIdentityEvery": 2,
                        "collectFrom": "py1",
                    },
                },
                {
                    "id": "py1",
                    "slug": "py1",
                    "type": "code.script",
                    "label": "ProcessItem",
                    "parentId": "swarm1",
                    "config": {
                        "runtime": "purePython",
                        "code": (
                            "import asyncio\n"
                            "async def run(ctx):\n"
                            "    sw = ctx.vars['$swarm']\n"
                            "    cl = ctx.vars['$cloak']\n"
                            "    await asyncio.sleep(0.03)\n"
                            "    return {'item': sw['item'], 'slot': sw['slot'], 'seed': cl['seed'], 'sharedPreview': bool(ctx.session._preview_sources)}\n"
                        ),
                    },
                },
            ],
            "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
        }
    )

    async def _run() -> None:
        sess = BrowserSession(provider=provider, artifact_dir=tmp_path / "art")
        runner = ActuatorRunner(node_manager=nm, capture_step_frames=True)
        res = await runner.run(wf, session=sess)
        assert res.status == "completed", res.error

        out = res.nodeOutputs["swarm1"]
        assert out["dispatchMode"] == "worker_pool"
        assert out["concurrency"] == 2
        assert out["totalTasks"] == 6
        assert out["succeeded"] == 6
        assert out["failed"] == 0
        # Deterministic ordered collection across 6 items
        assert [row["item"] for row in out["collected"]] == [0, 1, 2, 3, 4, 5]
        # rotateIdentityEvery=2 across 6 items spawns at least 3 distinct child browsers
        assert provider.tracker.total_opened >= 3
        assert provider.tracker.max_active_sessions == 2
        assert provider.tracker.active_sessions == 0

        # Single-slot preview sharing: slot 0 shares preview with parent, slot 1 stays isolated
        for row in out["collected"]:
            slot_preview_shared.setdefault(row["slot"], row["sharedPreview"])
        assert slot_preview_shared[0] is True
        assert slot_preview_shared[1] is False

        # Grouped trace tree
        swarm_trace = next(t for t in res.traces if t.nodeId == "swarm1")
        assert swarm_trace.children and len(swarm_trace.children) == 2
        for w_trace in swarm_trace.children:
            assert w_trace.nodeType == "cloak.swarm_worker"
            assert w_trace.workerMeta is not None
            assert w_trace.children and len(w_trace.children) >= 1

        # Zero ephemeral dirs remain
        eph_root = data_dir / "ephemeral-profiles"
        assert not (eph_root.exists() and any(eph_root.iterdir()))
        await sess.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. per_item, multi_identity, vault_profiles, proxy rotation & concurrency cap
# ---------------------------------------------------------------------------


def test_swarm_per_item_multi_identity_vault_and_cap_clamping(tmp_path: Path) -> None:
    nm = _setup_cloak_nm(tmp_path, cap=2)
    vault = nm.get_cloak_vault()
    vault.create_profile("VaultAlpha", seed=12345, platform="windows")
    vault.create_profile("VaultBeta", seed=54321, platform="linux")

    proxy_profiles = {
        "p1": {"id": "p1", "name": "PX1", "protocol": "http", "host": "10.0.0.1", "port": 8001, "enabled": True, "countryCode": "US", "exitIp": "198.51.100.1"},
        "p2": {"id": "p2", "name": "PX2", "protocol": "http", "host": "10.0.0.2", "port": 8002, "enabled": True, "countryCode": "DE", "exitIp": "198.51.100.2"},
    }
    proxy_ctx = ProxyResolverContext(
        resolve_profile=lambda pid: proxy_profiles.get(pid or ""),
        list_enabled_profiles=lambda grp=None: list(proxy_profiles.values()),
    )

    async def _run() -> None:
        # A) per_item + seed_list + rotate_os + rotate_pool + package cap=2 clamping
        data_a = tmp_path / "data_a"
        prov_a = _SwarmFakeProvider(data_a)
        sess_a = BrowserSession(provider=prov_a, artifact_dir=tmp_path / "art_a")
        runner_a = ActuatorRunner(node_manager=nm, proxy_context=proxy_ctx, capture_step_frames=False)
        wf_per_item = GFlowWorkflow.model_validate(
            {
                "id": "wf_per_item",
                "name": "Per Item Test",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": "per_item",
                            "items": ["u1", "u2", "u3", "u4"],
                            "concurrency": 10,
                            "identityStrategy": "seed_list",
                            "seeds": "21001, 21002, 21003, 21004",
                            "platform": "rotate_os",
                            "proxyStrategy": "rotate_pool",
                            "collectFrom": "py1",
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "Run",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": (
                                "import asyncio\n"
                                "async def run(ctx):\n"
                                "    await asyncio.sleep(0.02)\n"
                                "    cl = ctx.vars['$cloak']\n"
                                "    return {'item': ctx.vars['$swarm']['item'], 'seed': cl['seed'], 'platform': cl['platform'], 'exitIp': cl['exitIp']}\n"
                            ),
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_a = await runner_a.run(wf_per_item, session=sess_a)
        assert res_a.status == "completed", res_a.error
        out_a = res_a.nodeOutputs["swarm1"]
        assert out_a["concurrency"] == 2  # Clamped from 10 to pkg cap=2
        assert prov_a.tracker.max_active_sessions == 2
        assert prov_a.tracker.total_opened == 4
        assert prov_a.tracker.active_sessions == 0
        assert [r["seed"] for r in out_a["collected"]] == [21001, 21002, 21003, 21004]
        assert [r["platform"] for r in out_a["collected"]] == ["windows", "macos", "linux", "windows"]
        assert {r["exitIp"] for r in out_a["collected"]} == {"198.51.100.1", "198.51.100.2"}
        await sess_a.close()

        # Raise cap to 6 -> allows concurrency 4 cleanly in multi_identity mode + custom_list proxies
        nm.save_profile(
            "builtin.cloakbrowser",
            None,
            name="Swarm Cap 6",
            values={"maxConcurrentInstances": 6},
            is_default=True,
        )
        data_b = tmp_path / "data_b"
        prov_b = _SwarmFakeProvider(data_b)
        sess_b = BrowserSession(provider=prov_b, artifact_dir=tmp_path / "art_b")
        runner_b = ActuatorRunner(node_manager=nm, capture_step_frames=False)
        wf_multi = GFlowWorkflow.model_validate(
            {
                "id": "wf_multi_id",
                "name": "Multi Identity",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": "multi_identity",
                            "instanceCount": 4,
                            "concurrency": 4,
                            "proxyStrategy": "custom_list",
                            "proxyList": "http://127.0.0.1:8101, socks5://127.0.0.1:8102",
                            "collectFrom": "py1",
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "Run",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": (
                                "import asyncio\n"
                                "async def run(ctx):\n"
                                "    await asyncio.sleep(0.04)\n"
                                "    return {'slot': ctx.vars['$swarm']['slot'], 'seed': ctx.vars['$cloak']['seed']}\n"
                            ),
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_b = await runner_b.run(wf_multi, session=sess_b)
        assert res_b.status == "completed", res_b.error
        out_b = res_b.nodeOutputs["swarm1"]
        assert out_b["concurrency"] == 4
        assert out_b["totalTasks"] == 4
        assert len({r["seed"] for r in out_b["collected"]}) == 4
        await sess_b.close()

        # C) vault_profiles serializes per profile lock & releases after completion
        prov_c = _SwarmFakeProvider(tmp_path / "data_c")
        sess_c = BrowserSession(provider=prov_c, artifact_dir=tmp_path / "art_c")
        wf_vault = GFlowWorkflow.model_validate(
            {
                "id": "wf_vault_swarm",
                "name": "Vault Swarm",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": "per_item",
                            "items": [1, 2, 3, 4],
                            "concurrency": 4,
                            "identityStrategy": "vault_profiles",
                            "profileNames": "VaultAlpha, VaultBeta",
                            "collectFrom": "py1",
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "Run",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": (
                                "async def run(ctx):\n"
                                "    cl = ctx.vars['$cloak']\n"
                                "    return {'profileName': cl['profileName'], 'seed': cl['seed']}\n"
                            ),
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_c = await runner_b.run(wf_vault, session=sess_c)
        assert res_c.status == "completed", res_c.error
        assert {r["seed"] for r in res_c.nodeOutputs["swarm1"]["collected"]} == {12345, 54321}
        assert not is_profile_locked(vault.get_profile("VaultAlpha")["path"])
        assert not is_profile_locked(vault.get_profile("VaultBeta")["path"])
        await sess_c.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Retry with fresh identity, failFast cancellation, safety locks, and human checkpoint
# ---------------------------------------------------------------------------


def test_swarm_retry_failfast_safety_locks_and_human_checkpoint(tmp_path: Path) -> None:
    nm = _setup_cloak_nm(tmp_path, cap=6)

    async def _run() -> None:
        # 1) retryOnError switches to fresh seed on retry and succeeds
        prov_r = _SwarmFakeProvider(tmp_path / "data_r")
        sess_r = BrowserSession(provider=prov_r, artifact_dir=tmp_path / "art_r")
        runner_r = ActuatorRunner(node_manager=nm, capture_step_frames=False)
        wf_retry = GFlowWorkflow.model_validate(
            {
                "id": "wf_retry",
                "name": "Retry Fresh Identity",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": "per_item",
                            "items": ["only_one"],
                            "concurrency": 1,
                            "identityStrategy": "seed_list",
                            "seeds": "31001, 31002",
                            "retryOnError": 1,
                            "collectFrom": "py1",
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "FlakyUntilRetry",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": (
                                "async def run(ctx):\n"
                                "    seed = ctx.vars['$cloak']['seed']\n"
                                "    if seed == 31001:\n"
                                "        raise RuntimeError('blocked seed 31001')\n"
                                "    return {'seed': seed, 'attempt': ctx.vars['$swarm']['attempt']}\n"
                            ),
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_r = await runner_r.run(wf_retry, session=sess_r)
        assert res_r.status == "completed", res_r.error
        out_r = res_r.nodeOutputs["swarm1"]
        assert out_r["succeeded"] == 1 and out_r["failed"] == 0
        assert out_r["workers"][0]["attempts"] == 2
        assert out_r["workers"][0]["seed"] == 31002
        assert out_r["collected"] == [{"seed": 31002, "attempt": 2}]
        await sess_r.close()

        # 2) failFast=True cancels sibling workers and cleans up all ephemeral directories
        data_ff = tmp_path / "data_ff"
        prov_ff = _SwarmFakeProvider(data_ff)
        sess_ff = BrowserSession(provider=prov_ff, artifact_dir=tmp_path / "art_ff")
        wf_ff = GFlowWorkflow.model_validate(
            {
                "id": "wf_ff",
                "name": "FailFast",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": "per_item",
                            "items": [0, 1, 2],
                            "concurrency": 3,
                            "failFast": True,
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "FastFail",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": (
                                "import asyncio\n"
                                "async def run(ctx):\n"
                                "    if ctx.vars['$swarm']['item'] == 0:\n"
                                "        raise RuntimeError('fast fail item 0')\n"
                                "    await asyncio.sleep(5)\n"
                                "    return {'ok': True}\n"
                            ),
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_ff = await runner_r.run(wf_ff, session=sess_ff)
        assert res_ff.status == "failed"
        assert "fast fail item 0" in (res_ff.error or "")
        assert prov_ff.tracker.active_sessions == 0
        eph_ff = data_ff / "ephemeral-profiles"
        assert not (eph_ff.exists() and any(eph_ff.iterdir()))
        await sess_ff.close()

        # 3) Datasets / StateStore / preview_limit concurrency safety locks across 4 workers
        prov_locks = _SwarmFakeProvider(tmp_path / "data_locks")
        sess_locks = BrowserSession(provider=prov_locks, artifact_dir=tmp_path / "art_locks")
        wf_emit = GFlowWorkflow.model_validate(
            {
                "id": "wf_emit",
                "name": "Concurrent Emit & State",
                "stateSchema": [{"name": "items", "type": "array"}],
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {"dispatchMode": "multi_identity", "instanceCount": 4, "concurrency": 4},
                    },
                    {
                        "id": "comp",
                        "slug": "comp",
                        "type": "data.transform",
                        "label": "BuildRow",
                        "parentId": "swarm1",
                        "config": {
                            "operation": "composeObject",
                            "fields": [
                                {"key": "slot", "value": {"$kind": "ref", "path": "$swarm.slot"}},
                                {"key": "seed", "value": {"$kind": "ref", "path": "$cloak.seed"}},
                            ],
                        },
                    },
                    {
                        "id": "append1",
                        "slug": "append1",
                        "type": "data.transform",
                        "label": "AppendState",
                        "parentId": "swarm1",
                        "config": {"operation": "appendState", "stateKey": "items", "inputValue": {"$kind": "ref", "path": "comp.value"}},
                    },
                    {
                        "id": "emit1",
                        "slug": "emit1",
                        "type": "output.emit",
                        "label": "Emit",
                        "parentId": "swarm1",
                        "config": {"source": {"$kind": "ref", "path": "comp.value"}, "datasetName": "swarm_rows"},
                    },
                ],
                "edges": [
                    {"id": "e1", "source": "start", "target": "swarm1"},
                    {"id": "e2", "source": "comp", "target": "append1"},
                    {"id": "e3", "source": "append1", "target": "emit1"},
                ],
            }
        )
        full_runner = ActuatorRunner(node_manager=nm, capture_step_frames=False)
        res_full = await full_runner.run(wf_emit, session=sess_locks)
        assert res_full.status == "completed", res_full.error
        assert len(res_full.datasets["swarm_rows"]) == 4
        assert len(res_full.state["items"]) == 4

        sample_runner = ActuatorRunner(node_manager=nm, preview_limit=2, capture_step_frames=False)
        res_sample = await sample_runner.run(wf_emit, session=sess_locks)
        assert res_sample.status == "completed", res_sample.error
        assert len(res_sample.datasets["swarm_rows"]) == 2
        assert res_sample.nodeOutputs["swarm1"]["totalTasks"] == 2
        assert res_sample.nodeOutputs["swarm1"]["concurrency"] <= 2
        await sess_locks.close()

        # 4) Concurrent control.human_checkpoint serialization + preview switching
        checkpoints: dict[str, tuple[asyncio.Event, dict[str, Any]]] = {}
        active_waits = 0
        max_concurrent_waits = 0
        waiting_sessions: list[str] = []

        async def _on_event(evt: ActuatorEvent) -> None:
            nonlocal active_waits, max_concurrent_waits
            if evt.event == "node.waiting_human":
                active_waits += 1
                max_concurrent_waits = max(max_concurrent_waits, active_waits)
                assert max_concurrent_waits == 1  # Strictly serialized!
                if evt.sessionId:
                    waiting_sessions.append(evt.sessionId)
                cid = (evt.checkpointPrompt or {})["checkpointId"]
                assert sess_h.preview_page() is not None
                assert sess_h.preview_page()[0].session_id == evt.sessionId
                ev, box = checkpoints[cid]
                box["action"] = "resume"
                box["userInputs"] = {"code": f"ok_{len(waiting_sessions)}"}
                ev.set()
            elif evt.event == "node.resumed":
                active_waits = max(0, active_waits - 1)

        prov_h = _SwarmFakeProvider(tmp_path / "data_h")
        sess_h = BrowserSession(provider=prov_h, artifact_dir=tmp_path / "art_h")
        runner_h = ActuatorRunner(
            node_manager=nm,
            on_event=_on_event,
            human_checkpoints=checkpoints,
            auto_skip_human_checkpoint=False,
            capture_step_frames=True,
        )
        wf_human = GFlowWorkflow.model_validate(
            {
                "id": "wf_human_swarm",
                "name": "Serialized Human Checkpoints",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {"dispatchMode": "multi_identity", "instanceCount": 2, "concurrency": 2},
                    },
                    {
                        "id": "hcp1",
                        "slug": "hcp1",
                        "type": "control.human_checkpoint",
                        "label": "Captcha",
                        "parentId": "swarm1",
                        "config": {"title": "Solve Captcha", "timeoutSeconds": 10},
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )
        res_h = await runner_h.run(wf_human, session=sess_h)
        assert res_h.status == "completed", res_h.error
        assert len(waiting_sessions) == 2
        assert max_concurrent_waits == 1
        await sess_h.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Stop / cancel cleanup + zero orphaned ephemeral dirs
# ---------------------------------------------------------------------------


def test_swarm_stop_and_cancel_zero_orphaned_ephemeral_dirs(tmp_path: Path) -> None:
    nm = _setup_cloak_nm(tmp_path, cap=4)

    wf_slow = GFlowWorkflow.model_validate(
        {
            "id": "wf_slow",
            "name": "Slow Swarm",
            "nodes": [
                {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                {
                    "id": "swarm1",
                    "slug": "swarm1",
                    "type": "cloak.swarm_pool",
                    "label": "Swarm",
                    "config": {"dispatchMode": "multi_identity", "instanceCount": 3, "concurrency": 3},
                },
                {
                    "id": "py1",
                    "slug": "py1",
                    "type": "code.script",
                    "label": "Sleep",
                    "parentId": "swarm1",
                    "config": {
                        "runtime": "purePython",
                        "code": "import asyncio\nasync def run(ctx):\n    await asyncio.sleep(10)\n    return {'ok': True}\n",
                    },
                },
            ],
            "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
        }
    )

    async def _run() -> None:
        # 1) request_stop() mid-run
        data1 = tmp_path / "data_stop"
        prov1 = _SwarmFakeProvider(data1)
        sess1 = BrowserSession(provider=prov1, artifact_dir=tmp_path / "art_stop")
        runner1 = ActuatorRunner(node_manager=nm, capture_step_frames=False)
        task1 = asyncio.create_task(runner1.run(wf_slow, session=sess1))
        while prov1.tracker.active_sessions < 3:
            await asyncio.sleep(0.01)
        runner1.request_stop()
        res1 = await asyncio.wait_for(task1, timeout=5.0)
        assert res1.status == "stopped"
        assert prov1.tracker.active_sessions == 0
        eph1 = data1 / "ephemeral-profiles"
        assert not (eph1.exists() and any(eph1.iterdir()))
        await sess1.close()

        # 2) external asyncio task.cancel() mid-run
        data2 = tmp_path / "data_cancel"
        prov2 = _SwarmFakeProvider(data2)
        sess2 = BrowserSession(provider=prov2, artifact_dir=tmp_path / "art_cancel")
        runner2 = ActuatorRunner(node_manager=nm, capture_step_frames=False)
        task2 = asyncio.create_task(runner2.run(wf_slow, session=sess2))
        while prov2.tracker.active_sessions < 3:
            await asyncio.sleep(0.01)
        runner2.request_stop()
        task2.cancel()
        res2 = await asyncio.wait_for(task2, timeout=5.0)
        assert res2.status == "stopped"
        assert prov2.tracker.active_sessions == 0
        eph2 = data2 / "ephemeral-profiles"
        assert len(eph2_check := list(eph2.iterdir())) == 0 if eph2.exists() else True
        await sess2.close()

    asyncio.run(_run())


def test_swarm_worker_launch_failure_retries_records_errors_and_honors_failfast(tmp_path: Path) -> None:
    nm = _setup_cloak_nm(tmp_path, cap=4)

    class _FlakyLaunchProvider(_SwarmFakeProvider):
        def __init__(self, data_dir: Path, *, fail_times: int, **kwargs: Any) -> None:
            super().__init__(data_dir, **kwargs)
            self.fail_times = fail_times
            if not hasattr(self.tracker, "launch_attempts"):
                self.tracker.launch_attempts = 0  # type: ignore[attr-defined]

        def spawn_isolated(self, **kwargs: Any) -> _FlakyLaunchProvider:
            self.tracker.spawn_calls.append(dict(kwargs))
            merged = merge_fingerprint_configs(self.fingerprint_config, kwargs.get("fingerprint_config"))
            child = _FlakyLaunchProvider(
                self.data_dir,
                fail_times=self.fail_times,
                tracker=self.tracker,
                fingerprint_config=merged,
                user_data_dir=kwargs.get("user_data_dir"),
                force_ephemeral=bool(kwargs.get("force_ephemeral", True)),
                default_profile_name=kwargs.get("profile_name"),
            )
            self.tracker.child_providers.append(child)
            return child

        async def new_context(self, **context_kwargs: Any) -> _SwarmFakeContext:
            self.tracker.launch_attempts += 1  # type: ignore[attr-defined]
            attempt_no = int(self.tracker.launch_attempts)  # type: ignore[attr-defined]
            if attempt_no <= self.fail_times:
                raise RuntimeError(f"proxy bootstrap failed attempt {attempt_no}")
            return await super().new_context(**context_kwargs)

    def _make_wf(dispatch_mode: str, *, retry_on_error: int, fail_fast: bool) -> GFlowWorkflow:
        return GFlowWorkflow.model_validate(
            {
                "id": f"wf_launch_{dispatch_mode}_{retry_on_error}_{fail_fast}",
                "name": "Launch Failure Accounting",
                "nodes": [
                    {"id": "start", "slug": "start", "type": "flow.start", "label": "Start", "config": {"browserMode": "lazy"}},
                    {
                        "id": "swarm1",
                        "slug": "swarm1",
                        "type": "cloak.swarm_pool",
                        "label": "Swarm",
                        "config": {
                            "dispatchMode": dispatch_mode,
                            "items": ["only_one"],
                            "concurrency": 1,
                            "retryOnError": retry_on_error,
                            "failFast": fail_fast,
                            "collectFrom": "py1",
                        },
                    },
                    {
                        "id": "py1",
                        "slug": "py1",
                        "type": "code.script",
                        "label": "Run",
                        "parentId": "swarm1",
                        "config": {
                            "runtime": "purePython",
                            "code": "async def run(ctx):\n    return {'ok': True, 'attempt': ctx.vars['$swarm']['attempt']}\n",
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "start", "target": "swarm1"}],
            }
        )

    async def _run() -> None:
        runner = ActuatorRunner(node_manager=nm, capture_step_frames=False)

        for mode in ("worker_pool", "per_item"):
            # 1) Retry succeeds on 2nd attempt after initial _open_worker_session failure
            prov_rec = _FlakyLaunchProvider(tmp_path / f"rec_{mode}", fail_times=1)
            sess_rec = BrowserSession(provider=prov_rec, artifact_dir=tmp_path / f"art_rec_{mode}")
            res_rec = await runner.run(_make_wf(mode, retry_on_error=1, fail_fast=False), session=sess_rec)
            assert res_rec.status == "completed", res_rec.error
            out_rec = res_rec.nodeOutputs["swarm1"]
            assert out_rec["succeeded"] == 1
            assert out_rec["failed"] == 0
            assert out_rec["errors"] == []
            assert out_rec["collected"] == [{"ok": True, "attempt": 2}]
            await sess_rec.close()

            # 2) Permanent _open_worker_session failure with failFast=False increments failed & errors
            prov_err = _FlakyLaunchProvider(tmp_path / f"err_{mode}", fail_times=5)
            sess_err = BrowserSession(provider=prov_err, artifact_dir=tmp_path / f"art_err_{mode}")
            res_err = await runner.run(_make_wf(mode, retry_on_error=0, fail_fast=False), session=sess_err)
            assert res_err.status == "completed", res_err.error
            out_err = res_err.nodeOutputs["swarm1"]
            assert out_err["succeeded"] == 0
            assert out_err["failed"] == 1
            assert len(out_err["errors"]) == 1
            assert "proxy bootstrap failed attempt 1" in out_err["errors"][0]["error"]
            assert prov_err.tracker.active_sessions == 0
            await sess_err.close()

            # 3) _open_worker_session failure with failFast=True fails the workflow
            prov_ff = _FlakyLaunchProvider(tmp_path / f"ff_{mode}", fail_times=5)
            sess_ff = BrowserSession(provider=prov_ff, artifact_dir=tmp_path / f"art_ff_{mode}")
            res_ff = await runner.run(_make_wf(mode, retry_on_error=0, fail_fast=True), session=sess_ff)
            assert res_ff.status == "failed"
            assert "proxy bootstrap failed attempt 1" in (res_ff.error or "")
            assert prov_ff.tracker.active_sessions == 0
            await sess_ff.close()

    asyncio.run(_run())

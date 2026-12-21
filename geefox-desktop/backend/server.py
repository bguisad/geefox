"""Standalone GeeFox Desktop backend service.

Wraps `geefox_actuator` without modifying any files in `geefox-actuator/`:
- Registers `local-chrome`, `local-edge`, and `cloakbrowser` providers dynamically;
- Mounts `/desktop/*` SQLite APIs for Rules, Task Center, and Runtime Environments;
- Supports `/api/actuator/*` & `/ws/actuator/*` path aliases and `/api/agent/*` proxy;
- Serves built frontend assets from `geefox-desktop/dist-web/` so Electron can load directly.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import csv
from datetime import datetime
from hmac import compare_digest, digest
import io
import json
import os
from pathlib import Path
import re
import smtplib
import subprocess
import sys
import time
from typing import Any, Callable, Literal
from urllib.parse import quote
import uuid

REPO_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_ROOT = Path(__file__).resolve().parents[1]
for src_dir in (
    DESKTOP_ROOT,
    DESKTOP_ROOT / "python_src",
    DESKTOP_ROOT.parent / "python_src",
    REPO_ROOT / "python_src",
    REPO_ROOT / "geefox-actuator" / "src",
    REPO_ROOT / "geefox-agent" / "src",
):
    if src_dir.exists() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, ValidationError
import uvicorn

from backend.cloakbrowser_installer import CloakBrowserInstaller
from backend.extension_bridge import ExtensionBridgeHub, _resolve_wake_lang
from backend.failure_notifications import ScheduleFailureNotifier
from backend.runtime_providers import (
    DesktopBrowserPool,
    DesktopChromiumProvider,
    bind_desktop_runtime_hook,
    cleanup_stale_ephemeral_profiles,
    create_provider_from_profile,
)
from backend.scheduler import (
    DesktopScheduler,
    _parse_dt,
    _resolve_tz,
    _to_utc_iso,
    compute_next_run,
    compute_preview_runs,
    normalize_schedule_config,
)
from backend.db_adapter import DatabaseAdapter
from backend.sidecar_ports import bind_sidecar_socket, read_sidecar_port, write_sidecar_status
from backend.store import DataSourceGroup, DesktopStore, MAX_TASK_PARALLELISM
from backend.task_queue import DesktopTaskQueue, TaskExecution, own_task_queue
from backend.updater import DesktopUpdaterService
from backend.windows_sidecars import contain_sidecar
from geefox_actuator.browser.fingerprint import reset_profile_seed
from geefox_actuator.browser.geoip import GeoIpDbManager
from geefox_actuator.browser.proxy import (
    ProxyResolverContext,
    ProxySpec,
    normalize_proxy_protocol,
    parse_proxy_url,
    test_proxy_egress,
)
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.engine.nodes.cache_nodes import delete_cache_refs, derive_cache_refs_from_workflow
from geefox_actuator.engine.nodes.cloak_nodes import ensure_cloak_engine
from geefox_actuator.engine.nodes.network_nodes import NotificationReceiptError, send_profile_notification
from geefox_actuator.engine.output_sinks import OutputEmitContext, deliver_to_profile, test_output_target
from geefox_actuator.models.events import ActuatorEvent, StepTrace
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_packages import NodeRegistry, validate_output
from geefox_actuator.protocol import get_node_spec_map
from geefox_actuator.server.app import create_actuator_app
from geefox_actuator.server.sessions import SessionActivity, SessionHub



from backend.context import (
    DesktopContext,
    make_emit_context as _make_emit_context,
    resolve_dispatch_proxy as _resolve_dispatch_proxy,
)
from backend.events import DesktopEventBus
from backend.routers import (
    build_data_router,
    build_proxies_router,
    build_rules_router,
    build_runtimes_router,
    build_schedules_router,
    build_tasks_router,
)
from backend.schemas import *  # noqa: F403

def _make_proxy_context(
    store: DesktopStore,
    request_override: dict[str, Any] | None = None,
) -> ProxyResolverContext:
    default_override: dict[str, Any] | None = None
    if isinstance(request_override, dict) and request_override:
        if request_override.get("direct") is True:
            default_override = {"direct": True}
        elif request_override.get("server") or request_override.get("host"):
            default_override = dict(request_override)
        else:
            pm = str(request_override.get("proxyMode") or "inherit").strip().lower()
            if pm == "direct":
                default_override = {"direct": True}
            elif pm == "default":
                prof = store.resolve_proxy("__default__")
                if not prof:
                    raise RuntimeError("任务指定的默认代理不存在或已被停用。")
                default_override = prof
            elif pm == "profile":
                prof = store.resolve_proxy(request_override.get("proxyId"))
                if not prof:
                    raise RuntimeError("任务指定的代理网络不存在或已被停用。")
                default_override = prof
    return ProxyResolverContext(
        resolve_profile=store.resolve_proxy,
        list_enabled_profiles=store.list_enabled_proxies_internal,
        default_override=default_override,
    )


_editor_run = ContextVar("desktop_editor_run", default=False)


def bind_editor_runtime(
    hub: SessionHub,
    store: DesktopStore,
    browsers: DesktopBrowserPool,
    extension_hub: ExtensionBridgeHub | None = None,
) -> None:
    use_session = hub.use

    @asynccontextmanager
    async def use(
        session_id: str | None,
        *,
        headless: bool = True,
        create: bool = True,
        fail_if_busy: bool = False,
        exclude_request_id: str | None = None,
        **kwargs: Any,
    ):
        async with use_session(
            session_id,
            headless=headless,
            create=create,
            fail_if_busy=fail_if_busy,
            exclude_request_id=exclude_request_id,
            **kwargs,
        ) as captured:
            if captured is None:
                yield None
                return
            sid = captured.session_id
            session = hub.sessions[sid]
            if _editor_run.get():
                selected = create_provider_from_profile(
                    store.get_runtime(),
                    pool=browsers,
                    data_dir=store.data_dir,
                    extension_hub=extension_hub,
                )
                selected.validate()
                selected_headless = bool(getattr(selected, "headless", False))
                if type(session.provider) is not type(selected) or not session.provider.can_reuse_for(selected):
                    old_generation = session.generation
                    await session.close()
                    renewed = BrowserSession(session_id=sid, provider=selected, headless=selected_headless, artifact_dir=hub.artifact_dir)
                    # Queued HTTP operations still hold the old object, but must serialize with this new session.
                    renewed.execution_lock = session.execution_lock
                    hub.sessions[sid] = session = renewed
                    hub.checkpoints.pop(sid, None)
                    hub.step_histories.pop(sid, None)
                    hub.activity[sid].debug_until = 0
                    await hub.broadcast(sid, {"event": "browser.reclaimed", "sessionId": sid, "generation": old_generation})
                session.headless = selected_headless
            yield session

    hub.use = use


class DesktopTaskRunner(ActuatorRunner):
    live_traces: list[StepTrace] | None = None
    live_datasets: dict[str, list[Any]] | None = None

    def __init__(self, execution: TaskExecution, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.execution = execution

    async def _wait_if_paused(self) -> None:
        await self.execution.wait_until_running()

    async def _exec_node_with_policy(self, node, *args, **kwargs):
        await self.execution.wait_until_running()
        # Built-in containers reach the same gate at their child nodes. An installed package runs as one step.
        spec = get_node_spec_map().get(node.type)
        if bool(spec and spec.get("isContainer")) and node.type not in self.node_packages:
            return await super()._exec_node_with_policy(node, *args, **kwargs)
        self.execution.active_steps += 1
        try:
            return await super()._exec_node_with_policy(node, *args, **kwargs)
        finally:
            self.execution.active_steps -= 1
            self.execution.acknowledge_pause()

    async def _exec_chain(self, entry_ids, compiled, session, scope, run_id, traces, datasets, node_outputs):
        if self.live_traces is None:
            self.live_traces = traces
            self.live_datasets = datasets
        await super()._exec_chain(entry_ids, compiled, session, scope, run_id, traces, datasets, node_outputs)


async def execute_desktop_task(
    execution: TaskExecution, store: DesktopStore, hub: SessionHub,
    registry: NodeRegistry, browsers: DesktopBrowserPool,
    node_manager: Any = None,
    extension_hub: ExtensionBridgeHub | None = None,
) -> None:
    record = execution.record
    run_id = record["runId"]
    started = time.perf_counter()
    await execution.wait_until_running()
    if execution.request.get("preflightError"):
        raise ValueError(execution.request["preflightError"])
    runtime = store.get_runtime(record["runtimeId"])
    if execution.request.get("headless") is not None:
        runtime = {**runtime, "headless": execution.request["headless"]}
    workflow_snapshot = record["workflowSnapshot"]
    workflow = GFlowWorkflow.model_validate(workflow_snapshot)
    provider = create_provider_from_profile(
        runtime,
        pool=browsers,
        data_dir=store.data_dir,
        extension_hub=extension_hub,
        task_group_key=run_id,
        task_group_title=str(record.get("ruleName") or workflow.name or "").strip() or run_id,
    )
    provider.validate()
    enabled_nodes = {node.id for node in workflow.nodes if not node.disabled}
    total_steps = len(enabled_nodes)
    shutdown_reason = "桌面服务关闭，任务已中断。"

    completed_nodes: set[str] = set()
    emitted_rows = 0
    last_checkpoint = 0.0
    checkpoint_timer: asyncio.TimerHandle | None = None
    current_label = "正在启动浏览器"

    def write_progress(*, checkpoint: bool = False) -> None:
        nonlocal checkpoint_timer, last_checkpoint
        traces = datasets = None
        if checkpoint:
            checkpoint_timer = None
            last_checkpoint = time.monotonic()
            traces = [trace.model_dump() for trace in runner.live_traces or []]
            datasets = runner.live_datasets
        store.update_task_progress(
            run_id, completed_steps=len(completed_nodes), total_steps=total_steps,
            current_label=current_label, total_rows=emitted_rows, traces=traces, datasets=datasets,
        )

    async def _on_event(evt: ActuatorEvent) -> None:
        nonlocal emitted_rows, current_label, checkpoint_timer
        nid = evt.nodeId
        if evt.event == "item.emitted" and isinstance(evt.output, dict):
            emitted_rows += int(evt.output.get("emittedCount") or 0)
        elif evt.event == "loop.iteration" and nid and isinstance(evt.output, dict):
            idx = evt.output.get("index")
            if isinstance(idx, int):
                execution.loop_iterations[nid] = max(execution.loop_iterations.get(nid, 0), idx + 1)
        elif evt.event in ("node.started", "node.completed", "node.failed", "node.skipped", "node.paused", "node.waiting_human", "node.resumed"):
            if evt.event == "node.started" and nid:
                execution.node_statuses[nid] = "running"
                execution.node_errors.pop(nid, None)
                if nid in execution.loop_iterations:
                    execution.loop_iterations[nid] = 0
                execution.active_nodes[nid] = {
                    "nodeId": nid,
                    "slug": evt.slug or nid,
                    "nodeType": evt.nodeType or "",
                    "label": evt.label or evt.slug or nid,
                    "status": "running",
                    "durationMs": 0.0,
                    "startedAt": evt.timestamp,
                    "pageUrl": evt.pageUrl,
                }
            elif evt.event == "node.waiting_human":
                if nid:
                    execution.node_statuses[nid] = "running"
                    if nid in execution.active_nodes and evt.pageUrl:
                        execution.active_nodes[nid]["pageUrl"] = evt.pageUrl
                execution.active_checkpoint = dict(evt.checkpointPrompt) if evt.checkpointPrompt else None
            elif evt.event == "node.resumed":
                execution.active_checkpoint = None
                if nid:
                    execution.node_statuses[nid] = "running"
            elif evt.event == "node.completed" and nid:
                execution.node_statuses[nid] = "success"
                if isinstance(evt.durationMs, (int, float)):
                    execution.node_durations[nid] = float(evt.durationMs)
                execution.active_nodes.pop(nid, None)
                if nid in enabled_nodes:
                    completed_nodes.add(nid)
            elif evt.event == "node.failed" and nid:
                execution.node_statuses[nid] = "error"
                execution.node_errors[nid] = evt.error or "Execution failed"
                execution.active_nodes.pop(nid, None)
            elif evt.event == "node.skipped" and nid:
                execution.node_statuses[nid] = "skipped"
                if evt.error:
                    execution.node_errors[nid] = evt.error
                execution.active_nodes.pop(nid, None)
            elif evt.event == "node.paused" and nid:
                execution.node_statuses[nid] = "idle"
                execution.active_nodes.pop(nid, None)

            status = {
                "node.started": "正在执行",
                "node.completed": "已完成",
                "node.failed": "执行失败",
                "node.skipped": "已跳过",
                "node.paused": "已暂停",
                "node.waiting_human": "等待人工介入",
                "node.resumed": "继续执行",
            }[evt.event]
            current_label = f"{status} {evt.label or evt.slug or ''}".strip()
        elif evt.event in ("run.completed", "run.failed", "run.stopped"):
            execution.active_checkpoint = None
            execution.active_nodes.clear()

        await hub.broadcast(session.session_id, evt.model_dump())

        if evt.event not in ("item.emitted", "node.started", "node.completed", "node.failed", "node.waiting_human", "node.resumed"):
            return
        if evt.event in ("node.failed", "node.waiting_human", "node.resumed") or time.monotonic() - last_checkpoint >= 1:
            if events is not None:
                events.publish("tasks.changed", {"runId": run_id, "event": evt.event})
            if checkpoint_timer is not None:
                checkpoint_timer.cancel()
            write_progress(checkpoint=True)
        else:
            write_progress()
            if checkpoint_timer is None:
                checkpoint_timer = asyncio.get_running_loop().call_later(
                    max(0, 1 - (time.monotonic() - last_checkpoint)), lambda: write_progress(checkpoint=True),
                )

    headless_flag = bool(runtime.get("headless", True))
    session_id = f"task_{run_id}"
    session = BrowserSession(session_id=session_id, provider=provider, headless=headless_flag, artifact_dir=hub.artifact_dir)

    runner = DesktopTaskRunner(
        execution,
        headless=headless_flag,
        artifact_dir=str(hub.artifact_dir),
        on_event=_on_event,
        capture_step_frames=True,
        capture_step_screenshots=store.capture_step_screenshots(),
        capture_step_inputs=True,
        node_packages=registry.packages,
        node_manager=node_manager,
        human_checkpoints=hub.human_checkpoints,
        allow_output_delivery=True,
        emit_context=_make_emit_context(
            store,
            run_id=run_id,
            rule_id=record["ruleId"],
            rule_name=record["ruleName"],
            schedule_id=record.get("scheduleId"),
            trigger_source=record.get("triggerSource") or "manual",
        ),
        proxy_context=_make_proxy_context(store, execution.request),
    )

    events = getattr(hub, '_desktop_events', None)
    execution.session_id = session_id
    execution.runner = runner
    execution.stop_browser_run = runner.request_stop
    async with hub.lock:
        hub.sessions[session_id] = session
        activity = hub.activity.setdefault(session_id, SessionActivity())
        activity.pending += 1
    try:
        async with session.execution_lock:
            res = await runner.run(workflow_snapshot, inputs=execution.request.get("inputs", {}), session=session)
        interrupted = execution.interrupted and res.status == "stopped"
        store.finalize_task_run(
            run_id, rule_id=record["ruleId"], status="failed" if interrupted else res.status,
            duration_ms=res.durationMs, traces=[t.model_dump() for t in res.traces], datasets=res.datasets,
            error_message=shutdown_reason if interrupted else res.error,
        )
    except asyncio.CancelledError:
        store.finalize_task_run(
            run_id, rule_id=record["ruleId"], status="failed" if execution.interrupted else "stopped",
            duration_ms=(time.perf_counter() - started) * 1000,
            traces=[trace.model_dump() for trace in runner.live_traces or []],
            datasets=runner.live_datasets or {}, error_message=shutdown_reason if execution.interrupted else None,
        )
        raise
    except Exception as exc:
        store.finalize_task_run(
            run_id, rule_id=record["ruleId"], status="failed", duration_ms=0.0,
            traces=[trace.model_dump() for trace in runner.live_traces or []], datasets=runner.live_datasets or {},
            error_message=str(exc),
        )
    finally:
        if checkpoint_timer is not None:
            checkpoint_timer.cancel()
        execution.active_checkpoint = None
        execution.active_nodes.clear()
        execution.runner = None
        async with hub.lock:
            if hub.sessions.get(session_id) is session:
                hub.sessions.pop(session_id, None)
            hub.activity.pop(session_id, None)
        await session.close()
        await hub.broadcast(
            session_id,
            {"event": "browser.reclaimed", "sessionId": session_id, "generation": session.generation},
        )
        if events is not None:
            events.publish("tasks.changed", {"runId": run_id, "event": "task.finished"})





def create_desktop_router(
    store: DesktopStore,
    queue: DesktopTaskQueue,
    browsers: DesktopBrowserPool,
    cloak_installer: CloakBrowserInstaller | None = None,
    scheduler: DesktopScheduler | None = None,
    node_manager: Any = None,
    updater_service: DesktopUpdaterService | None = None,
    geoip_manager: GeoIpDbManager | None = None,
    extension_hub: ExtensionBridgeHub | None = None,
    events: DesktopEventBus | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/desktop", tags=["desktop"])
    ctx = DesktopContext(
        store=store,
        queue=queue,
        browsers=browsers,
        installer=cloak_installer if cloak_installer is not None else CloakBrowserInstaller(),
        scheduler=scheduler,
        node_manager=node_manager,
        updater=updater_service if updater_service is not None else DesktopUpdaterService(store.data_dir),
        geoip_mgr=geoip_manager if geoip_manager is not None else GeoIpDbManager(store.data_dir),
        ext_hub=extension_hub if extension_hub is not None else ExtensionBridgeHub(store=store),
        events=events if events is not None else DesktopEventBus(),
    )

    @router.get("/ready")
    async def desktop_ready(request: Request) -> dict[str, Any]:
        health: dict[str, Any] = {"status": "ok", "service": "geefox-desktop"}
        challenge = request.headers.get("X-Geefox-Desktop-Challenge")
        if challenge is not None:
            token = os.environ.get("GEEFOX_DESKTOP_SHUTDOWN_TOKEN")
            if not token or len(challenge) != 32:
                raise HTTPException(status_code=403)
            health["proof"] = digest(token.encode(), f"geefox-desktop:{challenge}".encode(), "sha256").hex()
        return health

    @router.get("/health")
    async def desktop_health(request: Request) -> dict[str, Any]:
        health = await desktop_ready(request)
        try:
            active_rt = await asyncio.to_thread(store.get_runtime)
            ext_cfg = active_rt.get("extensionConfig") if isinstance(active_rt.get("extensionConfig"), dict) else {}
            target_browser = str(ext_cfg.get("targetBrowser") or "auto")
            is_ext = active_rt.get("kind") == "extension-bridge"
            health["activeRuntime"] = {
                "id": active_rt.get("id"),
                "name": active_rt.get("name"),
                "kind": active_rt.get("kind"),
                "extensionConnected": bool(ctx.ext_hub.pick_client(target_browser) is not None) if is_ext else False,
                "targetBrowser": target_browser if is_ext else None,
            }
        except Exception:
            pass
        return health

    @router.get("/events")
    async def desktop_events(request: Request) -> StreamingResponse:
        async def event_stream():
            yield "event: connected\ndata: {}\n\n"
            agen = ctx.events.subscribe()
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(agen.__anext__(), timeout=20.0)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    except StopAsyncIteration:
                        break
                    event_name, payload = item
                    yield f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                await agen.aclose()

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    def read_bootstrap(*, include_workflow: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        store.refresh_browser_installations()
        runtimes = store.list_runtimes()
        task_page = store.task_page(page_size=10)
        schedule_data = store.list_schedules()
        active_rt = next((r for r in runtimes if r["isDefault"]), runtimes[0] if runtimes else None)
        return {
            "status": "ok",
            "dataDir": str(store.data_dir),
            "rules": store.list_rules(include_workflow=include_workflow),
            "taskTotal": task_page["total"],
            "taskMaxParallel": task_page["maxParallel"],
            "taskCaptureStepScreenshots": task_page["captureStepScreenshots"],
            "skipAgentRunData": task_page["skipAgentRunData"],
            "schedulerSettings": store.scheduler_settings(),
            "missedSchedules": store.list_missed_alerts(),
            "schedules": schedule_data["schedules"],
            "scheduleStats": schedule_data["stats"],
            "storageStatus": store.storage_status(),
            "outputTargets": store.list_output_targets(),
            "proxies": store.list_proxies(),
            "dataStats": store.query_emitted_records(limit=1)["stats"],
            "runtimes": runtimes,
            "activeRuntime": active_rt,
        }, task_page

    @router.get("/bootstrap")
    async def desktop_bootstrap(summary: bool = Query(False)) -> dict[str, Any]:
        snapshot, task_page = await asyncio.to_thread(read_bootstrap, include_workflow=not summary)
        ctx.enrich_task_page(task_page)
        return {
            **snapshot,
            "tasks": task_page["tasks"],
            "taskStats": task_page["stats"],
            "pendingCheckpoints": task_page["pendingCheckpoints"],
        }

    router.include_router(build_rules_router(ctx))
    router.include_router(build_tasks_router(ctx))
    router.include_router(build_schedules_router(ctx))
    router.include_router(build_runtimes_router(ctx))
    router.include_router(build_data_router(ctx))
    router.include_router(build_proxies_router(ctx))
    return router


def create_desktop_app(
    data_dir: str | Path | None = None,
    dist_dir: str | Path | None = None,
    agent_url: str | None = None,
    report_boot_stage: Callable[[str], None] | None = None,
    agent_status_file: Path | None = None,
    listen_port: int | None = None,
) -> FastAPI:
    resolved_data = Path(data_dir or (DESKTOP_ROOT / "data")).resolve()
    resolved_dist = Path(dist_dir or (DESKTOP_ROOT / "dist-web")).resolve()
    if report_boot_stage is not None:
        report_boot_stage("database")
    store = DesktopStore(data_dir=resolved_data, report_boot_stage=report_boot_stage)
    if agent_url is None:
        agent_url = f"http://127.0.0.1:{int(os.environ.get('GEEFOX_DESKTOP_AGENT_PORT') or 8786)}"

    if report_boot_stage is not None:
        report_boot_stage("actuator")
    cleanup_stale_ephemeral_profiles(resolved_data)
    browsers = DesktopBrowserPool()
    extension_hub = ExtensionBridgeHub(store=store)
    extension_hub.set_listen_port(listen_port)
    cloak_installer = CloakBrowserInstaller()
    updater_service = DesktopUpdaterService(resolved_data)
    geoip_manager = GeoIpDbManager(resolved_data)
    events_bus = DesktopEventBus()

    core_app = create_actuator_app(
        artifact_dir=str(resolved_data / "artifacts"),
        default_capture_step_screenshots=store.capture_step_screenshots,
        skip_agent_run_data=store.skip_agent_run_data,
        emit_context_factory=lambda wf, src: _make_emit_context(
            store,
            run_id=None,
            rule_id=wf.id,
            rule_name=wf.name,
            schedule_id=None,
            trigger_source=src,
        ),
        proxy_context_factory=lambda override=None: _make_proxy_context(store, override),
    )
    hub: SessionHub = core_app.state.hub
    hub._desktop_events = events_bus
    bind_editor_runtime(hub, store, browsers, extension_hub=extension_hub)
    registry = core_app.state.registry
    node_manager = core_app.state.node_manager

    def _runtime_status_for_node_manager() -> dict[str, Any]:
        env_override = os.getenv("GEEFOX_CLOAKBROWSER_INSTALLED")
        try:
            cloak_rt = store.get_runtime("rt_cloakbrowser")
        except KeyError:
            cloak_rt = {}
        active_rt = store.get_runtime()
        if env_override is not None and env_override.strip() != "":
            installed = env_override.strip().lower() in ("1", "true", "yes", "on")
        else:
            installed = bool(
                (cloak_rt.get("installation") or {}).get("installed")
                or cloak_rt.get("connectionMode") == "connect"
            )
        return {
            "cloakbrowserInstalled": installed,
            "cloakbrowserActive": active_rt.get("kind") == "cloakbrowser",
            "activeRuntimeId": active_rt.get("id"),
            "activeRuntimeName": active_rt.get("name"),
        }

    node_manager.set_runtime_status_provider(_runtime_status_for_node_manager)
    failure_notifier = ScheduleFailureNotifier(store, node_manager)
    queue = DesktopTaskQueue(
        store,
        lambda execution: execute_desktop_task(
            execution,
            store,
            hub,
            registry,
            browsers,
            node_manager=node_manager,
            extension_hub=extension_hub,
        ),
        notify_failure_channels=failure_notifier.wake,
    )
    scheduler = DesktopScheduler(store, queue, browsers)
    core_lifespan = core_app.router.lifespan_context

    @asynccontextmanager
    async def desktop_lifespan(app: FastAPI):
        with own_task_queue(store.data_dir):
            unbind_runtime_hook = bind_desktop_runtime_hook(
                store.get_runtime,
                browsers,
                data_dir=store.data_dir,
                extension_hub=extension_hub,
            )
            store.recover_interrupted_tasks()
            async with core_lifespan(app):
                failure_notifier.wake()
                queue.start()
                scheduler.start()
                try:
                    yield
                finally:
                    events_bus.close()
                    unbind_runtime_hook()
                    cloak_installer.cancel()
                    geoip_manager.cancel()
                    await updater_service.cancel_download()
                    await scheduler.close()
                    await queue.close()
                    await failure_notifier.close()
                    await extension_hub.close_all()
                    await browsers.close_all()

    core_app.router.lifespan_context = desktop_lifespan
    desktop_router = create_desktop_router(
        store=store,
        queue=queue,
        browsers=browsers,
        cloak_installer=cloak_installer,
        scheduler=scheduler,
        node_manager=node_manager,
        updater_service=updater_service,
        geoip_manager=geoip_manager,
        extension_hub=extension_hub,
        events=events_bus,
    )
    core_app.include_router(desktop_router)
    core_app.state.desktop_store = store
    core_app.state.desktop_scheduler = scheduler
    core_app.state.extension_hub = extension_hub
    core_app.state.desktop_events = events_bus

    # Discover the owned Agent's bound port; do not forward requests to an unrelated listener.
    @core_app.api_route("/api/agent/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def proxy_agent(subpath: str, request: Request) -> Response:
        agent_origin = agent_url.rstrip("/")
        if agent_status_file is not None:
            agent_port = read_sidecar_port(agent_status_file)
            if agent_port is None:
                return Response(content='{"status":"offline"}', status_code=503, media_type="application/json")
            agent_origin = f"http://127.0.0.1:{agent_port}"
        target_url = f"{agent_origin}/{subpath}"
        body = await request.body()
        headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length", "accept-encoding")}
        headers["accept-encoding"] = "identity"
        client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0), trust_env=False)
        try:
            token = os.environ.get("GEEFOX_DESKTOP_SHUTDOWN_TOKEN", "")
            if not token:
                raise ValueError("Desktop Agent ownership is unavailable")
            challenge = uuid.uuid4().hex
            reply = await client.get(f"{agent_origin}/__desktop__/health",
                                     headers={"X-Geefox-Agent-Challenge": challenge}, timeout=1.5, follow_redirects=False)
            proof = digest(token.encode(), f"geefox-desktop-agent:{challenge}".encode(), "sha256").hex()
            signed = reply.json().get("proof") if reply.is_success else None
            if not isinstance(signed, str) or not compare_digest(signed.encode(), proof.encode()):
                raise ValueError("Unexpected Agent sidecar")
            req = client.build_request(request.method, target_url, content=body, headers=headers, params=request.query_params)
            resp = await client.send(req, stream=True)
            content_type = resp.headers.get("content-type", "")
            if "text/event-stream" in content_type:
                async def _stream():
                    try:
                        async for chunk in resp.aiter_raw():
                            yield chunk
                    except asyncio.CancelledError:
                        raise
                    except Exception as stream_exc:
                        err_payload = json.dumps(
                            {"type": "error", "content": f"Agent 本地流式连接中断：{stream_exc}"},
                            ensure_ascii=False,
                        )
                        yield f"event: agent\ndata: {err_payload}\n\n".encode("utf-8")
                    finally:
                        await resp.aclose()
                        await client.aclose()

                return StreamingResponse(
                    _stream(),
                    status_code=resp.status_code,
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache, no-transform",
                        "X-Accel-Buffering": "no",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
            data = await resp.aread()
            await resp.aclose()
            await client.aclose()
            return Response(content=data, status_code=resp.status_code, media_type=content_type)
        except BaseException as error:
            await client.aclose()
            if not isinstance(error, Exception):
                raise
            return Response(content='{"status":"offline"}', status_code=503, media_type="application/json")

    # ASGI path rewrite middleware so `/api/actuator/...` and `/ws/actuator/...` map directly to core_app routes
    inner_asgi = core_app.router

    _EDITOR_SESSION_ACTIONS = frozenset({
        "step", "recon", "inspect-dom", "inspect-api", "test-locator",
        "interact", "screenshot", "picker", "element-info", "replay", "run", "proxy",
    })

    class PathRewriteMiddleware:
        def __init__(self, app_inner):
            self.app_inner = app_inner

        async def __call__(self, scope, receive, send):
            if scope["type"] in ("http", "websocket"):
                path = scope.get("path", "")
                if path.startswith("/api/actuator/"):
                    scope = dict(scope)
                    scope["path"] = path[len("/api/actuator"):]
                elif path == "/api/actuator":
                    scope = dict(scope)
                    scope["path"] = "/"
                elif path.startswith("/ws/actuator/"):
                    scope = dict(scope)
                    scope["path"] = "/ws/" + path[len("/ws/actuator/"):]
                rewritten = scope.get("path", "")
                if scope["type"] == "http" and scope.get("method") in ("POST", "PUT") and (
                    rewritten == "/runs/stream"
                    or (
                        rewritten.startswith("/sessions/")
                        and rewritten.rstrip("/").rsplit("/", 1)[-1] in _EDITOR_SESSION_ACTIONS
                    )
                ):
                    token = _editor_run.set(True)
                    try:
                        await self.app_inner(scope, receive, send)
                    finally:
                        _editor_run.reset(token)
                    return
            await self.app_inner(scope, receive, send)

    core_app.add_middleware(PathRewriteMiddleware)

    # Serve packaged frontend UI from dist-web if built
    if resolved_dist.is_dir():
        assets_dir = resolved_dist / "assets"
        if assets_dir.is_dir():
            core_app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @core_app.get("/logo.svg")
        async def serve_logo() -> FileResponse:
            return FileResponse(resolved_dist / "logo.svg")

        @core_app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(resolved_dist / "index.html")

    return core_app


def main() -> None:
    contain_sidecar(os.environ.get("GEEFOX_DESKTOP_SHUTDOWN_TOKEN"), "actuator")
    parser = argparse.ArgumentParser(prog="geefox-desktop-server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", default=str(DESKTOP_ROOT / "data"))
    parser.add_argument("--dist-dir", default=str(DESKTOP_ROOT / "dist-web"))
    args = parser.parse_args()
    status_file = os.environ.get("GEEFOX_BACKEND_BOOT_STATUS")
    with bind_sidecar_socket(args.host, args.port) as listener:
        port = listener.getsockname()[1]

        def report(stage: str) -> None:
            write_sidecar_status(status_file, stage, port)

        report("starting")
        app = create_desktop_app(
            data_dir=args.data_dir,
            dist_dir=args.dist_dir,
            report_boot_stage=report,
            agent_status_file=Path(status_file + ".agent") if status_file else None,
            listen_port=port,
        )
        server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=port, log_level="info", timeout_graceful_shutdown=3))
        app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
        report("listening")
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()

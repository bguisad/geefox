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
from hmac import compare_digest, digest
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Literal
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

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, ValidationError
import uvicorn

from backend.cloakbrowser_installer import CloakBrowserInstaller
from backend.runtime_providers import DesktopBrowserPool, DesktopChromiumProvider, bind_desktop_runtime_hook, create_provider_from_profile
from backend.sidecar_ports import bind_sidecar_socket, read_sidecar_port, write_sidecar_status
from backend.store import DesktopStore, MAX_TASK_PARALLELISM
from backend.task_queue import DesktopTaskQueue, TaskExecution, own_task_queue
from backend.windows_sidecars import contain_sidecar
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.models.events import ActuatorEvent, StepTrace
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_packages import NodeRegistry, validate_output
from geefox_actuator.server.app import create_actuator_app
from geefox_actuator.server.sessions import SessionActivity, SessionHub


class RuleSaveRequest(BaseModel):
    workflow: dict[str, Any]
    runtimeId: str | None = None


class TaskTriggerRequest(BaseModel):
    ruleId: str
    runtimeId: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    headless: bool | None = None


class RuntimeUpdateRequest(BaseModel):
    connectionMode: Literal["launch", "local-cdp", "connect"] | None = None
    executablePath: str | None = None
    cdpEndpoint: str | None = None
    userDataDir: str | None = None
    tabIsolation: str | None = None
    headless: bool | None = None
    proxyUrl: str | None = None


class RuntimeProbeRequest(BaseModel):
    liveLaunch: bool = False


class TaskSettingsRequest(BaseModel):
    maxParallel: int | None = Field(default=None, strict=True, ge=1, le=MAX_TASK_PARALLELISM)
    captureStepScreenshots: bool | None = None


class AgentThreadSaveRequest(BaseModel):
    title: str = "新对话"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    lastStatus: str = "idle"
    preview: str = ""


_editor_run = ContextVar("desktop_editor_run", default=False)


def bind_editor_runtime(hub: SessionHub, store: DesktopStore, browsers: DesktopBrowserPool) -> None:
    use_session = hub.use

    @asynccontextmanager
    async def use(session_id: str | None, *, headless: bool = True, create: bool = True):
        async with use_session(session_id, headless=headless, create=create) as captured:
            if captured is None:
                yield None
                return
            sid = captured.session_id
            session = hub.sessions[sid]
            if _editor_run.get():
                selected = create_provider_from_profile(store.get_runtime(), pool=browsers)
                selected.validate()
                if not isinstance(session.provider, DesktopChromiumProvider) or not session.provider.can_reuse_for(selected):
                    old_generation = session.generation
                    await session.close()
                    renewed = BrowserSession(session_id=sid, provider=selected, headless=selected.headless, artifact_dir=hub.artifact_dir)
                    # Queued HTTP operations still hold the old object, but must serialize with this new session.
                    renewed.execution_lock = session.execution_lock
                    hub.sessions[sid] = session = renewed
                    hub.checkpoints.pop(sid, None)
                    hub.step_histories.pop(sid, None)
                    hub.activity[sid].debug_until = 0
                    await hub.broadcast(sid, {"event": "browser.reclaimed", "sessionId": sid, "generation": old_generation})
                session.headless = selected.headless
            yield session

    hub.use = use


class DesktopTaskRunner(ActuatorRunner):
    live_traces: list[StepTrace] | None = None
    live_datasets: dict[str, list[Any]] | None = None

    def __init__(self, execution: TaskExecution, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.execution = execution

    async def _exec_node_with_policy(self, node, *args, **kwargs):
        await self.execution.wait_until_running()
        # Built-in containers reach the same gate at their child nodes. An installed package runs as one step.
        if node.type in {"control.loop", "control.try_catch", "page.tab_scope"} and node.type not in self.node_packages:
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
) -> None:
    record = execution.record
    run_id = record["runId"]
    started = time.perf_counter()
    await execution.wait_until_running()
    runtime = store.get_runtime(record["runtimeId"])
    if execution.request.get("headless") is not None:
        runtime = {**runtime, "headless": execution.request["headless"]}
    workflow_snapshot = record["workflowSnapshot"]
    workflow = GFlowWorkflow.model_validate(workflow_snapshot)
    provider = create_provider_from_profile(runtime, pool=browsers)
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
    )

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



def create_desktop_router(
    store: DesktopStore,
    queue: DesktopTaskQueue,
    browsers: DesktopBrowserPool,
    cloak_installer: CloakBrowserInstaller | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/desktop", tags=["desktop"])
    installer = cloak_installer if cloak_installer is not None else CloakBrowserInstaller()

    @router.get("/health")
    async def desktop_health(request: Request) -> dict[str, str]:
        health = {"status": "ok", "service": "geefox-desktop"}
        challenge = request.headers.get("X-Geefox-Desktop-Challenge")
        if challenge is not None:
            token = os.environ.get("GEEFOX_DESKTOP_SHUTDOWN_TOKEN")
            if not token or len(challenge) != 32:
                raise HTTPException(status_code=403)
            health["proof"] = digest(token.encode(), f"geefox-desktop:{challenge}".encode(), "sha256").hex()
        return health

    def _enrich_task_page(page_data: dict[str, Any]) -> dict[str, Any]:
        pending = queue.pending_checkpoints()
        for item in page_data.get("tasks", ()):
            active = item.get("status") in ("queued", "running", "pausing", "paused")
            live = queue.live_summary(item["runId"]) if active else None
            item["sessionId"] = live["sessionId"] if live else None
            item["activeCheckpoint"] = live["activeCheckpoint"] if live else None
        stats = dict(page_data.get("stats") or {})
        stats["waitingHuman"] = len(pending)
        page_data["stats"] = stats
        page_data["pendingCheckpoints"] = pending
        return page_data

    def _enrich_task_detail(detail: dict[str, Any]) -> dict[str, Any]:
        active = detail.get("status") in ("queued", "running", "pausing", "paused")
        live = queue.live_detail(detail["runId"]) if active else None
        if live is None:
            detail["sessionId"] = None
            detail["activeCheckpoint"] = None
            detail["liveState"] = None
            return detail
        detail["sessionId"] = live["sessionId"]
        detail["activeCheckpoint"] = live["activeCheckpoint"]
        detail["liveState"] = live["liveState"]
        if live["traces"]:
            detail["traces"] = live["traces"]
        if live["datasets"] is not None:
            detail["datasets"] = live["datasets"]
            detail["totalRows"] = sum(len(rows) for rows in live["datasets"].values() if isinstance(rows, list))
        return detail

    @router.get("/bootstrap")
    async def desktop_bootstrap() -> dict[str, Any]:
        await asyncio.to_thread(store.refresh_browser_installations)
        runtimes = store.list_runtimes()
        task_page = _enrich_task_page(store.task_page())
        active_rt = next((r for r in runtimes if r["isDefault"]), runtimes[0] if runtimes else None)
        return {
            "status": "ok",
            "dataDir": str(store.data_dir),
            "rules": store.list_rules(),
            "tasks": task_page["tasks"],
            "taskStats": task_page["stats"],
            "taskTotal": task_page["total"],
            "taskMaxParallel": task_page["maxParallel"],
            "taskCaptureStepScreenshots": task_page["captureStepScreenshots"],
            "pendingCheckpoints": task_page["pendingCheckpoints"],
            "runtimes": runtimes,
            "activeRuntime": active_rt,
        }

    @router.get("/rules")
    async def list_rules() -> dict[str, Any]:
        return {"rules": store.list_rules()}

    @router.get("/rules/{rule_id}")
    async def get_rule(rule_id: str) -> dict[str, Any]:
        try:
            return store.get_rule(rule_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程。") from exc

    @router.post("/rules")
    async def create_or_save_rule(req: RuleSaveRequest) -> dict[str, Any]:
        return save_workflow(req.workflow, req.runtimeId)

    @router.put("/rules/{rule_id}")
    async def update_rule(rule_id: str, req: RuleSaveRequest) -> dict[str, Any]:
        wf = {**req.workflow, "id": rule_id}
        return save_workflow(wf, req.runtimeId)

    def save_workflow(workflow: dict[str, Any], runtime_id: str | None) -> dict[str, Any]:
        try:
            normalized = GFlowWorkflow.model_validate(workflow).model_dump(mode="json")
            if normalized["version"] != "1.0":
                raise HTTPException(status_code=422, detail="流程文件需要使用 GeeFox 1.0 格式。")
            for key in ("id", "name"):
                if key not in workflow:
                    normalized.pop(key)
            return store.save_rule(normalized, runtime_id=runtime_id)
        except ValidationError as exc:
            first = exc.errors(include_input=False)[0]
            field = ".".join(map(str, first["loc"]))
            raise HTTPException(status_code=422, detail=f"流程文件的数据格式不正确（{field}）。") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="所选浏览器运行环境不存在。") from exc

    @router.delete("/rules/{rule_id}")
    async def delete_rule(rule_id: str) -> dict[str, Any]:
        if not store.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="找不到要删除的流程。")
        return {"deleted": rule_id}

    @router.get("/rules/{rule_id}/agent-threads")
    async def list_agent_threads(rule_id: str) -> dict[str, Any]:
        return {"threads": store.list_agent_threads(rule_id)}

    @router.get("/rules/{rule_id}/agent-threads/{thread_id}")
    async def get_agent_thread(rule_id: str, thread_id: str) -> dict[str, Any]:
        record = store.get_agent_thread(rule_id, thread_id)
        if record is None:
            raise HTTPException(status_code=404, detail="找不到该对话记录。")
        return record

    @router.put("/rules/{rule_id}/agent-threads/{thread_id}")
    async def save_agent_thread(rule_id: str, thread_id: str, req: AgentThreadSaveRequest) -> dict[str, Any]:
        return store.save_agent_thread(
            rule_id,
            thread_id,
            title=req.title,
            messages=req.messages,
            last_status=req.lastStatus,
            preview=req.preview,
        )

    @router.delete("/rules/{rule_id}/agent-threads/{thread_id}")
    async def delete_agent_thread(rule_id: str, thread_id: str) -> dict[str, Any]:
        deleted = store.delete_agent_thread(rule_id, thread_id)
        return {"deleted": thread_id if deleted else None, "ruleId": rule_id}

    @router.get("/tasks")
    async def list_tasks(page: int = Query(1, ge=1), pageSize: int = Query(30, ge=1, le=100),
                         q: str = Query("", max_length=200),
                         status: Literal["queued", "running", "pausing", "paused", "completed", "failed", "stopped"] | None = None) -> dict[str, Any]:
        return _enrich_task_page(store.task_page(page=page, page_size=pageSize, query=q, status=status))

    @router.put("/tasks/settings")
    async def update_task_settings(req: TaskSettingsRequest) -> dict[str, Any]:
        if req.maxParallel is None and req.captureStepScreenshots is None:
            raise HTTPException(status_code=422, detail="请至少提供一项需要更新的任务设置。")
        if req.maxParallel is not None:
            store.set_max_parallel_tasks(req.maxParallel)
            queue.kick()
        if req.captureStepScreenshots is not None:
            store.set_capture_step_screenshots(req.captureStepScreenshots)
        return {
            "maxParallel": store.max_parallel_tasks(),
            "captureStepScreenshots": store.capture_step_screenshots(),
        }

    @router.get("/tasks/{run_id}")
    async def get_task(run_id: str) -> dict[str, Any]:
        try:
            return _enrich_task_detail(store.get_task(run_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到该任务执行记录。") from exc

    @router.post("/tasks/run", status_code=202)
    async def trigger_task_run(req: TaskTriggerRequest) -> dict[str, Any]:
        if not queue.accepting:
            raise HTTPException(status_code=503, detail="任务队列暂时不可用，请稍后重试。")
        try:
            rule = store.get_rule(req.ruleId)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到要执行的流程。") from exc

        try:
            runtime = store.get_runtime(req.runtimeId)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="所选浏览器运行环境不存在。") from exc
        if req.headless is not None:
            runtime = {**runtime, "headless": req.headless}
        workflow_snapshot = rule["workflow"]
        try:
            workflow = GFlowWorkflow.model_validate(workflow_snapshot)
            for field in workflow.inputs:
                value = req.inputs.get(field.name, field.default)
                if field.required and isinstance(value, str) and not value.strip():
                    value = None
                validate_output(value, field, field.name)
            provider = create_provider_from_profile(runtime, pool=browsers)
            provider.validate()
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="流程结构无效，请在编排器检查后再运行。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        run_id = f"run_{uuid.uuid4().hex[:16]}"
        task_record = store.create_task_run(
            run_id=run_id, rule_id=rule["id"], rule_name=rule["name"],
            runtime_id=runtime["id"], runtime_name=runtime["name"], workflow_snapshot=workflow_snapshot,
            queued_request={"inputs": req.inputs, "headless": req.headless},
        )
        queue.kick()
        return task_record

    @router.post("/tasks/{run_id}/stop")
    async def stop_task_run(run_id: str) -> dict[str, Any]:
        return {"stopping": queue.stop(run_id)}

    @router.post("/tasks/{run_id}/pause")
    async def pause_task_run(run_id: str) -> dict[str, bool]:
        if not queue.pause(run_id):
            raise HTTPException(status_code=409, detail="任务已结束或当前无法暂停。")
        return {"accepted": True}

    @router.post("/tasks/{run_id}/resume")
    async def resume_task_run(run_id: str) -> dict[str, bool]:
        if not queue.resume(run_id):
            raise HTTPException(status_code=409, detail="任务已结束或当前无需继续。")
        return {"accepted": True}

    @router.delete("/tasks/{run_id}")
    async def delete_task_run(run_id: str) -> dict[str, str]:
        try:
            if not store.delete_task(run_id):
                raise HTTPException(status_code=409, detail="请先取消排队或中断任务，再删除该记录。")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到该任务执行记录。") from exc
        return {"deleted": run_id}

    @router.get("/runtimes")
    async def list_runtimes() -> dict[str, Any]:
        await asyncio.to_thread(store.refresh_browser_installations)
        return {"runtimes": store.list_runtimes()}

    @router.put("/runtimes/{runtime_id}")
    async def update_runtime(runtime_id: str, req: RuntimeUpdateRequest) -> dict[str, Any]:
        try:
            patch = {k: v for k, v in req.model_dump().items() if v is not None}
            return store.update_runtime(runtime_id, patch)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的运行环境。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/runtimes/{runtime_id}/default")
    async def set_default_runtime(runtime_id: str) -> dict[str, Any]:
        try:
            runtimes = store.set_default_runtime(runtime_id)
            active = next((r for r in runtimes if r["isDefault"]), runtimes[0])
            return {"runtimes": runtimes, "activeRuntime": active}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的运行环境。") from exc

    @router.post("/runtimes/{runtime_id}/probe")
    async def probe_single_runtime(runtime_id: str, req: RuntimeProbeRequest | None = None) -> dict[str, Any]:
        try:
            await asyncio.to_thread(store.refresh_browser_installations)
            return await store.probe_runtime(runtime_id, live_launch=bool(req and req.liveLaunch), pool=browsers)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的运行环境。") from exc

    @router.post("/runtimes/probe-all")
    async def probe_all_runtimes(req: RuntimeProbeRequest | None = None) -> dict[str, Any]:
        live_launch = True if req is None else bool(req.liveLaunch)
        await asyncio.to_thread(store.refresh_browser_installations)
        runtimes = store.list_runtimes()
        await asyncio.gather(*(store.probe_runtime(rt["id"], live_launch=live_launch, pool=browsers) for rt in runtimes))
        return {"runtimes": store.list_runtimes()}

    def _require_cloak_runtime(runtime_id: str) -> None:
        if runtime_id != "rt_cloakbrowser":
            raise HTTPException(status_code=400, detail="仅 CloakBrowser 支持自动安装。")

    def _on_cloak_installed(_executable_path: str) -> None:
        store.clear_stale_executable_path("rt_cloakbrowser")
        store.refresh_browser_installations()

    @router.get("/runtimes/{runtime_id}/install")
    async def get_runtime_install_status(runtime_id: str) -> dict[str, Any]:
        _require_cloak_runtime(runtime_id)
        return installer.snapshot()

    @router.post("/runtimes/{runtime_id}/install")
    async def start_runtime_install(runtime_id: str) -> dict[str, Any]:
        _require_cloak_runtime(runtime_id)
        return installer.start(on_complete=_on_cloak_installed)

    @router.delete("/runtimes/{runtime_id}/install")
    async def cancel_runtime_install(runtime_id: str) -> dict[str, Any]:
        _require_cloak_runtime(runtime_id)
        return installer.cancel()

    @router.post("/shutdown")
    async def shutdown_desktop_backend(request: Request) -> dict[str, Any]:
        token = os.environ.get("GEEFOX_DESKTOP_SHUTDOWN_TOKEN", "")
        supplied = request.headers.get("X-Geefox-Desktop-Shutdown", "")
        if not token or not compare_digest(token.encode(), supplied.encode()):
            raise HTTPException(status_code=403, detail="无权关闭桌面服务。")
        shutdown = getattr(request.app.state, "request_shutdown", None)
        if shutdown is None:
            raise HTTPException(status_code=503, detail="桌面服务未提供关闭控制。")
        queue.accepting = False
        shutdown()
        return {"shuttingDown": True}

    return router


def create_desktop_app(
    data_dir: str | Path | None = None,
    dist_dir: str | Path | None = None,
    agent_url: str | None = None,
    report_boot_stage: Callable[[str], None] | None = None,
    agent_status_file: Path | None = None,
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
    browsers = DesktopBrowserPool()
    cloak_installer = CloakBrowserInstaller()

    core_app = create_actuator_app(
        artifact_dir=str(resolved_data / "artifacts"),
        default_capture_step_screenshots=store.capture_step_screenshots,
    )
    hub: SessionHub = core_app.state.hub
    bind_editor_runtime(hub, store, browsers)
    registry = core_app.state.registry
    node_manager = core_app.state.node_manager
    queue = DesktopTaskQueue(store, lambda execution: execute_desktop_task(execution, store, hub, registry, browsers, node_manager=node_manager))
    core_lifespan = core_app.router.lifespan_context

    @asynccontextmanager
    async def desktop_lifespan(app: FastAPI):
        with own_task_queue(store.data_dir):
            bind_desktop_runtime_hook(store.get_runtime, browsers)
            store.recover_interrupted_tasks()
            async with core_lifespan(app):
                queue.start()
                try:
                    yield
                finally:
                    cloak_installer.cancel()
                    await queue.close()

    core_app.router.lifespan_context = desktop_lifespan
    desktop_router = create_desktop_router(store=store, queue=queue, browsers=browsers, cloak_installer=cloak_installer)
    core_app.include_router(desktop_router)
    core_app.state.desktop_store = store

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
                if scope["type"] == "http" and scope.get("method") == "POST" and scope["path"] == "/runs/stream":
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
        )
        server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=port, log_level="info", timeout_graceful_shutdown=3))
        app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
        report("listening")
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()

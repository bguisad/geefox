"""FastAPI + WebSocket/SSE service for GeeFox Actuator (default port 8765)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.compiler import compile_workflow
from geefox_actuator.engine.debug import StepCheckpoint, StepReplayError
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.engine.nodes.context_nodes import resolve_navigation_url
from geefox_actuator.engine.resolver import resolve_value
from geefox_actuator.engine.scope import ExecutionScope, StateStore
from geefox_actuator.engine.step_context import StepHistory, picker_navigation
from geefox_actuator.models.events import ActuatorEvent, utc_now_iso
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.protocol import load_node_specs


class SessionCreateRequest(BaseModel):
    sessionId: str | None = None
    headless: bool = True


class ReconRequest(BaseModel):
    url: str | None = None
    waitUntil: str = "domcontentloaded"
    settleMs: int = 1200


class LocatorTestRequest(BaseModel):
    locator: dict[str, Any]
    captureScreenshot: bool = True


class PickElementRequest(BaseModel):
    x: float
    y: float
    includeAttributes: bool = False
    collection: bool = False
    relativeTo: str | None = None
    frameChain: list[str] = Field(default_factory=list)
    navigation: list[Literal["parent"] | int] = Field(default_factory=list, max_length=64)


class PickerPreviewRequest(BaseModel):
    workflow: GFlowWorkflow
    nodeId: str


class PreviewInput(BaseModel):
    kind: Literal["key", "text"]
    value: str


class PreviewActionRequest(BaseModel):
    action: Literal["click", "scroll", "back", "keyboard"]
    x: float = 0
    y: float = 0
    deltaX: float = 0
    deltaY: float = 0
    inputs: list[PreviewInput] = Field(default_factory=list, max_length=32)


class StepRunRequest(BaseModel):
    workflow: dict[str, Any]
    nodeId: str
    inputs: dict[str, Any] | None = None
    priorOutputs: dict[str, Any] = Field(default_factory=dict)
    sampleLimit: int | None = Field(default=None, ge=1, le=50)


class WorkflowRunRequest(BaseModel):
    workflow: dict[str, Any]
    inputs: dict[str, Any] = Field(default_factory=dict)
    sessionId: str | None = None
    headless: bool = True
    captureStepFrames: bool = True
    captureStepInputs: bool = False
    maxIterationsCap: int | None = Field(default=None, ge=1)
    sampleLimit: int | None = Field(default=None, ge=1, le=50)
    requestId: str | None = Field(default=None, min_length=1, max_length=80)


class ReplayStepRequest(BaseModel):
    workflow: GFlowWorkflow
    nodeId: str
    checkpointId: str


class SessionHub:
    def __init__(self, artifact_dir: str = "artifacts") -> None:
        self.artifact_dir = Path(artifact_dir).resolve()
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.sessions: dict[str, BrowserSession] = {}
        self.runners: dict[str, tuple[ActuatorRunner, asyncio.Task]] = {}
        self.checkpoints: dict[str, dict[str, StepCheckpoint]] = {}
        self.step_histories: dict[str, StepHistory] = {}
        self.ws_subscribers: dict[str, set[WebSocket]] = {}
        self.session_creation_lock = asyncio.Lock()

    async def get_or_create_session(self, session_id: str | None = None, headless: bool = True) -> BrowserSession:
        async with self.session_creation_lock:
            if session_id and session_id in self.sessions:
                return self.sessions[session_id]
            sess = BrowserSession(session_id=session_id, headless=headless, artifact_dir=self.artifact_dir)
            await sess.ensure_started()
            self.sessions[sess.session_id] = sess
            return sess

    async def broadcast(self, session_id: str, payload: dict[str, Any]) -> None:
        subs = list(self.ws_subscribers.get(session_id, set()))
        dead: list[WebSocket] = []
        for ws in subs:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_subscribers.get(session_id, set()).discard(ws)

    async def close_all(self) -> None:
        for sess in list(self.sessions.values()):
            await sess.close()
        self.sessions.clear()
        self.checkpoints.clear()
        self.step_histories.clear()


def create_actuator_app(artifact_dir: str = "artifacts") -> FastAPI:
    hub = SessionHub(artifact_dir=artifact_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await hub.close_all()

    app = FastAPI(
        title="GeeFox Actuator API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.hub = hub

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "geefox-actuator",
            "activeSessions": list(hub.sessions.keys()),
        }

    @app.get("/protocol/node-specs")
    async def node_specs() -> dict[str, Any]:
        return load_node_specs()

    @app.post("/validate")
    async def validate_workflow(payload: dict[str, Any]) -> dict[str, Any]:
        wf = GFlowWorkflow.model_validate(payload.get("workflow", payload))
        compiled = compile_workflow(wf)
        return {
            "valid": compiled.entry_node_id is not None,
            "entryNodeId": compiled.entry_node_id,
            "nodeCount": len(wf.nodes),
            "edgeCount": len(wf.edges),
            "warnings": compiled.warnings,
        }

    @app.post("/sessions")
    async def create_session(req: SessionCreateRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=req.sessionId, headless=req.headless)
        page = sess.current_page
        return {
            "sessionId": sess.session_id,
            "headless": sess.headless,
            "url": page.url,
        }

    @app.get("/sessions")
    async def list_sessions() -> dict[str, Any]:
        items = []
        for sid, s in hub.sessions.items():
            url = ""
            try:
                url = s.current_page.url
            except Exception:
                pass
            items.append({"sessionId": sid, "headless": s.headless, "url": url})
        return {"sessions": items}

    @app.delete("/sessions/{session_id}")
    async def close_session(session_id: str) -> dict[str, Any]:
        hub.checkpoints.pop(session_id, None)
        hub.step_histories.pop(session_id, None)
        sess = hub.sessions.pop(session_id, None)
        if sess:
            await sess.close()
        return {"closed": session_id}

    @app.get("/sessions/{session_id}/screenshot")
    async def session_screenshot(session_id: str, live: bool = False) -> dict[str, Any]:
        if live:
            session = hub.sessions.get(session_id)
            return await session.live_preview() if session else {"sessionId": session_id, "url": "", "screenshotBase64": None}
        sess = await hub.get_or_create_session(session_id=session_id)
        page = await sess.ensure_started()
        shot = await sess.capture_viewport_base64(quality=78)
        return {
            "sessionId": sess.session_id,
            "url": page.url,
            "title": await page.title(),
            "screenshotBase64": shot,
        }

    @app.post("/sessions/{session_id}/recon")
    async def session_recon(session_id: str, req: ReconRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        async with sess.execution_lock:
            report = await sess.recon_page(url=req.url, wait_until=req.waitUntil, settle_ms=req.settleMs)
        await hub.broadcast(
            sess.session_id,
            {
                "event": "viewport.frame",
                "runId": "recon",
                "sessionId": sess.session_id,
                "pageUrl": report["dom"].get("url", ""),
                "screenshotBase64": report.get("screenshotBase64"),
                "timestamp": utc_now_iso(),
            },
        )
        return report

    @app.post("/sessions/{session_id}/test-locator")
    async def session_test_locator(session_id: str, req: LocatorTestRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        res = await sess.test_locator(req.locator, capture_screenshot=req.captureScreenshot)
        if res.screenshotBase64:
            await hub.broadcast(
                sess.session_id,
                {
                    "event": "viewport.frame",
                    "runId": "locator_test",
                    "sessionId": sess.session_id,
                    "pageUrl": sess.current_page.url,
                    "screenshotBase64": res.screenshotBase64,
                    "timestamp": utc_now_iso(),
                },
            )
        return res.model_dump()

    @app.post("/sessions/{session_id}/pick-element")
    async def session_pick_element(session_id: str, req: PickElementRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        picked = await sess.pick_element(
            req.x, req.y, include_attributes=req.includeAttributes, collection=req.collection,
            relative_to=req.relativeTo, relative_frame_chain=req.frameChain,
            navigation=req.navigation,
        )
        return {"element": picked}

    @app.post("/sessions/{session_id}/picker-preview")
    async def prepare_picker_preview(session_id: str, req: PickerPreviewRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        async with sess.execution_lock:
            page = await sess.ensure_started()
            if page.url in ("", "about:blank") or page.url.startswith("chrome-error:"):
                navigation = picker_navigation(req.workflow, req.nodeId)
                if navigation is None:
                    raise HTTPException(status_code=422, detail="没有可用于点选的上游页面导航。请配置导航节点，或在上方打开网址。")
                history = hub.step_histories.get(session_id)
                scope = ExecutionScope(
                    inputs=history.inputs if history and history.workflow_id == req.workflow.id else None,
                    input_schema=req.workflow.inputs,
                    state_store=StateStore(req.workflow.stateSchema),
                )
                try:
                    target = resolve_navigation_url(navigation.config.get("url"), scope, page.url)
                    referer = str(resolve_value(navigation.config.get("referer", ""), scope) or "").strip()
                    sess.browser_revision += 1
                    await page.goto(target, wait_until="domcontentloaded",
                                    timeout=min(navigation.policy.timeoutMs, 35000), referer=referer or None)
                except (ValueError, PlaywrightError) as exc:
                    raise HTTPException(status_code=422, detail=f"无法打开「{navigation.label}」的页面：{str(exc).splitlines()[0]}") from exc
            return {"url": page.url, "screenshotBase64": await sess.capture_viewport_base64(quality=78)}

    @app.post("/sessions/{session_id}/preview-action")
    async def preview_action(session_id: str, req: PreviewActionRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        async with sess.execution_lock:
            sess.browser_revision += 1
            await sess.perform_preview_action(
                req.action, req.x, req.y, req.deltaX, req.deltaY,
                inputs=[(entry.kind, entry.value) for entry in req.inputs],
            )
            return {"url": sess.current_page.url, "screenshotBase64": await sess.capture_viewport_base64(quality=78)}

    @app.post("/sessions/{session_id}/step")
    async def session_run_step(session_id: str, req: StepRunRequest) -> dict[str, Any]:
        sess = await hub.get_or_create_session(session_id=session_id)
        workflow = GFlowWorkflow.model_validate(req.workflow)
        if req.sampleLimit is not None:
            node = next((node for node in workflow.nodes if node.id == req.nodeId), None)
            if not node or node.type != "extract.structured":
                raise HTTPException(status_code=422, detail="字段预览需要结构化提取节点。")

        async def _forward(evt: ActuatorEvent) -> None:
            await hub.broadcast(sess.session_id, evt.model_dump())

        runner = ActuatorRunner(
            headless=sess.headless,
            artifact_dir=str(hub.artifact_dir),
            on_event=_forward if req.sampleLimit is None else None,
            capture_step_frames=req.sampleLimit is None,
            capture_step_inputs=True,
            preview_limit=req.sampleLimit,
        )
        async with sess.execution_lock:
            try:
                if req.sampleLimit is not None or req.priorOutputs:
                    trace = await runner.run_single_step(workflow, req.nodeId, sess, req.inputs, req.priorOutputs)
                    traces, reused = [trace], False
                else:
                    history = hub.step_histories.get(session_id)
                    if (history is None or history.workflow_id != workflow.id
                        or (req.inputs is not None and req.inputs != history.inputs)):
                        history = hub.step_histories[session_id] = StepHistory(workflow.id, req.inputs or {})
                    trace, traces, reused = await runner.run_through_step(workflow, req.nodeId, sess, history)
                    if runner.checkpoints:
                        saved = hub.checkpoints.setdefault(session_id, {})
                        saved.update(runner.checkpoints)
                        while len(saved) > 20:
                            saved.pop(next(iter(saved)))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            shot = await sess.capture_viewport_base64(quality=75) if req.sampleLimit is None else None
        return {
            "trace": trace.model_dump(),
            "traces": [step.model_dump() for step in traces],
            "reusedContext": reused,
            "screenshotBase64": shot,
            "pageUrl": sess.current_page.url,
        }

    async def execute_workflow(req: WorkflowRunRequest, on_event=None) -> dict[str, Any]:
        sess = await hub.get_or_create_session(req.sessionId, headless=req.headless) if req.sessionId else None

        async def _forward(evt: ActuatorEvent) -> None:
            if on_event:
                await on_event(evt)
            if sess and (on_event is None or req.requestId is None):
                await hub.broadcast(sess.session_id, evt.model_dump())

        runner = ActuatorRunner(
            headless=req.headless,
            artifact_dir=str(hub.artifact_dir),
            on_event=_forward,
            capture_step_frames=req.captureStepFrames,
            max_iterations_cap=req.maxIterationsCap if req.sampleLimit is None else min(req.maxIterationsCap or req.sampleLimit, req.sampleLimit),
            capture_step_inputs=req.captureStepInputs,
            preview_limit=req.sampleLimit,
        )
        request_id = req.requestId
        if request_id:
            if request_id in hub.runners:
                raise HTTPException(status_code=409, detail="这个运行请求已启动。")
            task = asyncio.current_task()
            assert task is not None
            hub.runners[request_id] = (runner, task)
        try:
            if sess:
                async with sess.execution_lock:
                    workflow = GFlowWorkflow.model_validate(req.workflow)
                    runner.step_history = StepHistory(workflow.id, req.inputs)
                    hub.step_histories[sess.session_id] = runner.step_history
                    result = await runner.run(workflow, inputs=req.inputs, session=sess)
                    if req.captureStepInputs:
                        hub.checkpoints[sess.session_id] = runner.checkpoints
            else:
                result = await runner.run(req.workflow, inputs=req.inputs)
            return result.model_dump()
        finally:
            if request_id:
                hub.runners.pop(request_id, None)

    @app.post("/runs")
    async def run_workflow_sync(req: WorkflowRunRequest) -> dict[str, Any]:
        return await execute_workflow(req)

    @app.post("/runs/{request_id}/stop")
    async def stop_workflow(request_id: str) -> dict[str, bool]:
        active = hub.runners.get(request_id)
        if active is None:
            return {"stopping": False}
        runner, task = active
        if not task.cancelling():
            runner.request_stop()
            task.cancel()
        return {"stopping": True}

    @app.post("/sessions/{session_id}/replay-step")
    async def replay_step(session_id: str, req: ReplayStepRequest) -> dict[str, Any]:
        sess = hub.sessions.get(session_id)
        checkpoint = hub.checkpoints.get(session_id, {}).get(req.checkpointId)
        if sess is None or checkpoint is None:
            raise HTTPException(status_code=404, detail="步骤检查点不存在，请重新试跑。")

        async def forward(evt: ActuatorEvent) -> None:
            await hub.broadcast(session_id, evt.model_dump())

        runner = ActuatorRunner(on_event=forward, capture_step_frames=True, capture_step_inputs=True)
        try:
            async with sess.execution_lock:
                trace, recovery = await runner.replay_single_step(req.workflow, req.nodeId, sess, checkpoint)
        except StepReplayError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"trace": trace.model_dump(exclude={"checkpointId"}), "pageRecovery": recovery}

    @app.post("/runs/stream")
    async def run_workflow_stream(req: WorkflowRunRequest) -> EventSourceResponse:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def _on_evt(evt: ActuatorEvent) -> None:
            payload = evt.model_dump()
            await queue.put({"event": "trace", "data": json.dumps(payload, ensure_ascii=False, default=str)})

        async def _bg_run() -> None:
            try:
                res = await execute_workflow(req, on_event=_on_evt)
                await queue.put({"event": "result", "data": json.dumps(res, ensure_ascii=False, default=str)})
            except Exception as exc:
                await queue.put({"event": "error", "data": json.dumps({"error": str(exc)}, ensure_ascii=False)})
            finally:
                await queue.put(None)

        asyncio.create_task(_bg_run())

        async def _gen():
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item

        return EventSourceResponse(_gen(), ping=5)

    @app.websocket("/ws/sessions/{session_id}")
    async def session_ws(websocket: WebSocket, session_id: str) -> None:
        await websocket.accept()
        hub.ws_subscribers.setdefault(session_id, set()).add(websocket)
        try:
            sess = await hub.get_or_create_session(session_id=session_id)
            shot = await sess.capture_viewport_base64(quality=72)
            await websocket.send_json(
                {
                    "event": "viewport.frame",
                    "runId": "init",
                    "sessionId": sess.session_id,
                    "pageUrl": sess.current_page.url,
                    "screenshotBase64": shot,
                    "timestamp": utc_now_iso(),
                }
            )
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"event": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            hub.ws_subscribers.get(session_id, set()).discard(websocket)

    @app.get("/artifacts/{artifact_id}")
    async def serve_artifact(artifact_id: str) -> FileResponse:
        safe_name = Path(artifact_id).name
        target = hub.artifact_dir / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="Artifact not found")
        return FileResponse(target)

    return app


app = create_actuator_app()

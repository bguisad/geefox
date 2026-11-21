"""FastAPI + WebSocket/SSE service for GeeFox Actuator (default port 8765)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

from anyio import CancelScope
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.compiler import compile_workflow
from geefox_actuator.engine.debug import StepReplayError
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.engine.nodes.context_nodes import resolve_navigation_url
from geefox_actuator.engine.resolver import resolve_value
from geefox_actuator.engine.scope import ExecutionScope, StateStore
from geefox_actuator.engine.step_context import StepHistory, picker_navigation
from geefox_actuator.models.events import ActuatorEvent, utc_now_iso
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_packages import MAX_PACKAGE_BYTES, NodePackage, NodeRegistry, validate_package
from geefox_actuator.server.preview import PreviewStream, VIEWPORT_JS
from geefox_actuator.server.sessions import LEASE_SECONDS, SessionHub


class SessionCreateRequest(BaseModel):
    sessionId: str | None = None
    headless: bool = True


class PackageTrialRequest(BaseModel):
    package: NodePackage
    inputs: dict[str, Any] = Field(default_factory=dict)
    sessionId: str


class ReconRequest(BaseModel):
    url: str | None = None
    waitUntil: str = "domcontentloaded"
    settleMs: int = 1200


class LocatorTestRequest(BaseModel):
    locator: dict[str, Any]
    captureScreenshot: bool = True


class PreviewViewport(BaseModel):
    width: float
    height: float
    scrollX: float
    scrollY: float


class DiscoveryTarget(BaseModel):
    selector: str
    frameChain: list[str] = Field(default_factory=list)


class PickElementRequest(BaseModel):
    pageVersion: str | None = None
    viewport: PreviewViewport | None = None
    x: float
    y: float
    includeAttributes: bool = False
    collection: bool = False
    discover: DiscoveryTarget | None = None
    relativeTo: str | None = None
    relativeStrategy: Literal["css", "xpath"] = "css"
    frameChain: list[str] = Field(default_factory=list)
    navigation: list[Literal["parent"] | int] = Field(default_factory=list, max_length=64)


class PickerPreviewRequest(BaseModel):
    workflow: GFlowWorkflow
    nodeId: str
    captureScreenshot: bool = True


class PreviewNavigateRequest(BaseModel):
    url: str


class PreviewInput(BaseModel):
    kind: Literal["key", "text"]
    value: str


class PreviewActionRequest(BaseModel):
    pageVersion: str | None = None
    viewport: PreviewViewport | None = None
    captureScreenshot: bool = True
    action: Literal["click", "scroll", "back", "forward", "home", "keyboard", "move", "leave", "down", "up", "cancel"]
    gestureId: str | None = Field(default=None, min_length=1, max_length=64)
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


def page_version_check(session: BrowserSession, expected: str | None) -> None:
    if expected is None:
        return
    try:
        if session.page_version == expected:
            return
    except RuntimeError:
        pass
    raise HTTPException(status_code=409, detail="浏览器画面已更新，请在新画面上重新操作。")


def create_actuator_app(artifact_dir: str = "artifacts") -> FastAPI:
    hub = SessionHub(artifact_dir=artifact_dir)
    registry = NodeRegistry(Path(artifact_dir) / "node-packages")
    preview_streams: dict[str, PreviewStream] = {}

    async def verify_viewport(session: BrowserSession, expected: PreviewViewport | None) -> None:
        if expected is None:
            return
        actual = await session.current_page.evaluate(VIEWPORT_JS)
        if any(abs(actual[key] - value) > 1 for key, value in expected.model_dump().items()):
            raise HTTPException(409, "网页位置已变化，请等画面更新后重新操作。")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        sweeper = asyncio.create_task(hub.sweep())
        try:
            yield
        finally:
            sweeper.cancel()
            with suppress(asyncio.CancelledError):
                await sweeper
            await hub.close_all()

    async def active_session(session_id: str):
        async with hub.use(session_id) as session:
            async with session.temporary_pages():
                yield session

    async def existing_session(session_id: str):
        async with hub.use(session_id, create=False) as session:
            if session is None:
                raise HTTPException(status_code=409, detail="浏览器现场已回收，请重新打开页面或试跑。")
            yield session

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
        return registry.catalog()

    @app.post("/node-packages/export")
    async def export_node_package(package: NodePackage) -> Response:
        try:
            validate_package(package)
            registry.resolve(package.type, {**registry.packages, package.type: package})
            data = package.encode()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(data, media_type="application/zip")

    async def read_node_package(request: Request) -> NodePackage:
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_PACKAGE_BYTES:
                raise HTTPException(413, "节点包超过大小限制。")
        try:
            return NodePackage.decode(bytes(data))
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/node-packages/inspect")
    async def inspect_node_package(request: Request) -> dict[str, Any]:
        package = await read_node_package(request)
        try:
            validate_package(package)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return package.spec(available=False, preferred=False)

    @app.post("/node-packages")
    async def install_node_package(request: Request) -> dict[str, Any]:
        package = await read_node_package(request)
        try:
            registry.install(package)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"type": package.type, "catalog": registry.catalog()}

    @app.get("/node-packages/schema")
    async def node_package_schema() -> dict[str, Any]:
        return NodePackage.model_json_schema()

    @app.get("/node-packages/{node_type}")
    async def get_node_package(node_type: str) -> NodePackage:
        if package := registry.packages.get(node_type):
            return package
        raise HTTPException(404, "找不到此封装节点版本。")

    @app.delete("/node-packages/{node_type}")
    async def remove_node_package(node_type: str) -> dict[str, Any]:
        try:
            registry.remove(node_type)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        return registry.catalog()

    @app.post("/node-packages/test")
    async def test_node_package(req: PackageTrialRequest) -> dict[str, Any]:
        package = req.package
        packages = {**registry.packages, package.type: package}
        try:
            validate_package(package)
            registry.resolve(package.type, packages)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        workflow = GFlowWorkflow.model_validate({
            "id": "package-draft", "nodes": [{"id": "draft", "slug": "draft", "type": package.type,
                                             "label": package.node.label, "config": {
                                                 key: {"$kind": "literal", "value": value} for key, value in req.inputs.items()
                                             }}],
        })
        async with hub.use(req.sessionId) as sess:
            runner = ActuatorRunner(artifact_dir=artifact_dir, capture_step_inputs=True, max_iterations_cap=3,
                                    preview_limit=5, node_packages=packages)
            return (await runner.run(workflow, session=sess)).model_dump()

    @app.post("/validate")
    async def validate_workflow(payload: dict[str, Any]) -> dict[str, Any]:
        wf = GFlowWorkflow.model_validate(payload.get("workflow", payload))
        compiled = compile_workflow(wf, set(registry.packages))
        error = None
        try:
            ActuatorRunner(node_packages=registry.packages)._compile(wf)
        except ValueError as exc:
            error = str(exc)
            compiled.warnings.append(error)
        return {
            "valid": compiled.entry_node_id is not None and error is None,
            "entryNodeId": compiled.entry_node_id,
            "nodeCount": len(wf.nodes),
            "edgeCount": len(wf.edges),
            "warnings": compiled.warnings,
        }

    @app.post("/sessions")
    async def create_session(req: SessionCreateRequest) -> dict[str, Any]:
        async with hub.use(req.sessionId, headless=req.headless) as sess:
            page = await sess.ensure_started()
            return {"sessionId": sess.session_id, "headless": sess.headless, "url": page.url}

    @app.put("/sessions/{session_id}/leases/{lease_id}")
    async def renew_session_lease(session_id: str, lease_id: str) -> dict[str, int]:
        await hub.set_lease(session_id, lease_id, active=True)
        return {"expiresInSeconds": LEASE_SECONDS}

    @app.delete("/sessions/{session_id}/leases/{lease_id}", status_code=204)
    async def release_session_lease(session_id: str, lease_id: str) -> None:
        await hub.set_lease(session_id, lease_id, active=False)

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
        if not await hub.delete(session_id):
            raise HTTPException(status_code=409, detail="浏览器正在使用，请在当前操作结束后重试。")
        return {"closed": session_id}

    async def snapshot(session_id: str, *, live: bool = False) -> dict[str, Any]:
        empty = {"sessionId": session_id, "url": "", "screenshotBase64": None, "pageVersion": None}
        sess = hub.sessions.get(session_id)
        if sess is None:
            return empty
        if live:
            result = await sess.live_preview()
            return result if hub.sessions.get(session_id) is sess else empty
        try:
            url, version = sess.current_page.url, sess.page_version
        except RuntimeError:
            return empty
        shot = await sess.capture_viewport_base64(quality=78)
        if hub.sessions.get(session_id) is not sess:
            return empty
        return {"sessionId": session_id, "url": url, "pageVersion": version, "screenshotBase64": shot}

    @app.get("/sessions/{session_id}/screenshot")
    async def session_screenshot(session_id: str, live: bool = False) -> dict[str, Any]:
        return await snapshot(session_id, live=live)

    @app.get("/sessions/{session_id}/preview-navigation")
    async def preview_navigation(session_id: str) -> dict[str, Any]:
        if session := hub.sessions.get(session_id):
            with suppress(RuntimeError):
                return await session.preview_navigation()
        return {"url": "", "pageVersion": None, "canGoBack": False, "canGoForward": False, "supportsPointerDrag": True}

    @app.post("/sessions/{session_id}/recon")
    async def session_recon(session_id: str, req: ReconRequest, sess: BrowserSession = Depends(active_session)) -> dict[str, Any]:
        report = await sess.recon_page(url=req.url, wait_until=req.waitUntil, settle_ms=req.settleMs)
        await hub.broadcast(
            sess.session_id,
            {
                "event": "viewport.frame",
                "runId": "recon",
                "sessionId": sess.session_id,
                "pageUrl": report["dom"].get("url", ""),
                "pageVersion": report["pageVersion"],
                "screenshotBase64": report.get("screenshotBase64"),
                "timestamp": utc_now_iso(),
            },
        )
        return report

    @app.post("/sessions/{session_id}/test-locator")
    async def session_test_locator(session_id: str, req: LocatorTestRequest, sess: BrowserSession = Depends(active_session)) -> dict[str, Any]:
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
    async def session_pick_element(session_id: str, req: PickElementRequest, sess: BrowserSession = Depends(existing_session)) -> dict[str, Any]:
        page_version_check(sess, req.pageVersion)
        await verify_viewport(sess, req.viewport)
        picked = await sess.pick_element(
            req.x, req.y, include_attributes=req.includeAttributes, collection=req.collection,
            relative_to=req.relativeTo, relative_frame_chain=req.frameChain, relative_strategy=req.relativeStrategy,
            navigation=req.navigation, discover=req.discover is not None,
        )
        page_version_check(sess, req.pageVersion)
        await verify_viewport(sess, req.viewport)
        if req.discover and (not picked or picked["cssSelector"] != req.discover.selector
                             or picked["frameChain"] != req.discover.frameChain):
            raise HTTPException(409, "选中的元素已变化，请重新点选后再查找。")
        return {"element": picked}

    @app.post("/sessions/{session_id}/picker-preview")
    async def prepare_picker_preview(session_id: str, req: PickerPreviewRequest, sess: BrowserSession = Depends(active_session)) -> dict[str, Any]:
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
        result = {"url": page.url, "pageVersion": sess.page_version}
        if req.captureScreenshot:
            result["screenshotBase64"] = await sess.capture_viewport_base64(quality=78)
        return result

    @app.post("/sessions/{session_id}/preview-navigate")
    async def preview_navigate(req: PreviewNavigateRequest, sess: BrowserSession = Depends(active_session)) -> dict[str, Any]:
        target = req.url.strip()
        if not target.startswith(("http://", "https://", "file://")):
            raise HTTPException(422, "请输入完整的网页地址。")
        await sess.cancel_preview_pointer()
        page = await sess.ensure_started()
        try:
            await page.goto(target, wait_until="commit", timeout=15000)
        except PlaywrightError as exc:
            raise HTTPException(422, f"无法打开网页：{str(exc).splitlines()[0]}") from exc
        return {"url": page.url, "pageVersion": sess.page_version}

    @app.post("/sessions/{session_id}/preview-action")
    async def preview_action(session_id: str, req: PreviewActionRequest) -> dict[str, Any]:
        if req.action in ("down", "up", "cancel") and not req.gestureId:
            raise HTTPException(422, "鼠标操作缺少手势标识。")
        async with hub.use(session_id, create=req.action == "home") as sess:
            if sess is None:
                raise HTTPException(409, "浏览器现场已回收，请重新打开页面或试跑。")
            if req.action not in ("up", "cancel"):
                page_version_check(sess, req.pageVersion)
            if req.action in ("click", "down"):
                await verify_viewport(sess, req.viewport)
                page_version_check(sess, req.pageVersion)
            if req.action not in ("move", "leave", "cancel"):
                sess.browser_revision += 1
            try:
                await sess.perform_preview_action(
                    req.action, req.x, req.y, req.deltaX, req.deltaY,
                    inputs=[(entry.kind, entry.value) for entry in req.inputs],
                    gesture_id=req.gestureId,
                )
            except PlaywrightError as exc:
                raise HTTPException(422, f"网页操作失败：{str(exc).splitlines()[0]}") from exc
            try:
                result = {"url": sess.current_page.url, "pageVersion": sess.page_version}
            except RuntimeError:
                if req.action in ("up", "cancel"):
                    return {"url": "", "pageVersion": None}
                raise
            if req.action in ("back", "forward", "home"):
                result.update(await sess.preview_navigation())
            if req.captureScreenshot:
                result["screenshotBase64"] = await sess.capture_viewport_base64(quality=78)
            return result

    @app.post("/sessions/{session_id}/step")
    async def session_run_step(session_id: str, req: StepRunRequest, sess: BrowserSession = Depends(active_session)) -> dict[str, Any]:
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
            node_packages=registry.packages,
        )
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
                    hub.retain_checkpoint(session_id)
                    while len(saved) > 20:
                        saved.pop(next(iter(saved)))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            url, version = sess.current_page.url, sess.page_version
        except RuntimeError:
            url, version = "", None
        shot = await sess.capture_viewport_base64(quality=75) if req.sampleLimit is None else None
        return {
            "trace": trace.model_dump(),
            "traces": [step.model_dump() for step in traces],
            "reusedContext": reused,
            "screenshotBase64": shot,
            "pageUrl": url,
            "pageVersion": version,
        }

    async def execute_workflow(req: WorkflowRunRequest, on_event=None) -> dict[str, Any]:

        async def _forward(evt: ActuatorEvent) -> None:
            if on_event:
                await on_event(evt)
            if req.sessionId and (on_event is None or req.requestId is None):
                await hub.broadcast(req.sessionId, evt.model_dump())

        runner = ActuatorRunner(
            headless=req.headless,
            artifact_dir=str(hub.artifact_dir),
            on_event=_forward,
            capture_step_frames=req.captureStepFrames,
            max_iterations_cap=req.maxIterationsCap if req.sampleLimit is None else min(req.maxIterationsCap or req.sampleLimit, req.sampleLimit),
            capture_step_inputs=req.captureStepInputs,
            preview_limit=req.sampleLimit,
            node_packages=registry.packages,
        )
        request_id = req.requestId
        if request_id:
            if request_id in hub.runners:
                raise HTTPException(status_code=409, detail="这个运行请求已启动。")
            task = asyncio.current_task()
            assert task is not None
            hub.runners[request_id] = (runner, task)
        try:
            if req.sessionId:
                async with hub.use(req.sessionId, headless=req.headless) as sess:
                    workflow = GFlowWorkflow.model_validate(req.workflow)
                    runner.step_history = StepHistory(workflow.id, req.inputs)
                    hub.step_histories[sess.session_id] = runner.step_history
                    result = await runner.run(workflow, inputs=req.inputs, session=sess)
                    if req.captureStepInputs:
                        hub.checkpoints[sess.session_id] = runner.checkpoints
                        if runner.checkpoints:
                            hub.retain_checkpoint(sess.session_id)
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
    async def replay_step(session_id: str, req: ReplayStepRequest, sess: BrowserSession = Depends(existing_session)) -> dict[str, Any]:
        checkpoint = hub.checkpoints.get(session_id, {}).get(req.checkpointId)
        if checkpoint is None:
            raise HTTPException(status_code=404, detail="步骤检查点不存在，请重新试跑。")

        async def forward(evt: ActuatorEvent) -> None:
            await hub.broadcast(session_id, evt.model_dump())

        runner = ActuatorRunner(on_event=forward, capture_step_frames=True, capture_step_inputs=True,
                                artifact_dir=artifact_dir, node_packages=registry.packages)
        try:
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

    @app.websocket("/ws/preview/{session_id}")
    async def preview_ws(websocket: WebSocket, session_id: str, mini: bool = False) -> None:
        await websocket.accept()
        stream = preview_streams.get(session_id)
        if stream is None:
            stream = preview_streams[session_id] = PreviewStream(lambda: hub.sessions.get(session_id))
        queue = stream.subscribe(interactive=not mini)
        acknowledged = asyncio.Event()

        async def receive() -> None:
            while True:
                if await websocket.receive_text() == "frame.ack":
                    acknowledged.set()

        async def send() -> None:
            await websocket.send_json({"type": "ready"})
            while True:
                packet = await queue.get()
                if packet is None:
                    await websocket.send_json({"type": "empty"})
                else:
                    acknowledged.clear()
                    await websocket.send_bytes(packet)
                    await asyncio.wait_for(acknowledged.wait(), timeout=6)
                    if mini:
                        await asyncio.sleep(1 / 8)

        tasks = [asyncio.create_task(receive()), asyncio.create_task(send())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Keep cleanup running when the ASGI connection is cancelled during disconnect.
            with CancelScope(shield=True):
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await stream.unsubscribe(queue)
                if not stream.subscribers:
                    preview_streams.pop(session_id, None)
                with suppress(RuntimeError, WebSocketDisconnect, OSError):
                    await websocket.close()

    @app.websocket("/ws/sessions/{session_id}")
    async def session_ws(websocket: WebSocket, session_id: str) -> None:
        await websocket.accept()
        hub.subscribe(session_id, websocket)
        switched_workflow = False
        try:
            await websocket.send_json({"event": "browser.snapshot", **await snapshot(session_id)})
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"event": "pong"})
        except WebSocketDisconnect as exc:
            switched_workflow = exc.code == 4001
        finally:
            hub.unsubscribe(session_id, websocket, switched_workflow=switched_workflow)

    @app.get("/artifacts/{artifact_id}")
    async def serve_artifact(artifact_id: str) -> FileResponse:
        safe_name = Path(artifact_id).name
        target = hub.artifact_dir / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="Artifact not found")
        return FileResponse(target)

    return app


app = create_actuator_app()

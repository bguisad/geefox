"""Core ExecutionKernel (`ActuatorRunner`) for GFlow IR v1."""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from geefox_actuator.browser.locator import resolve_smart_locator
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.compiler import (
    CompiledWorkflow,
    LoopBreakSignal,
    LoopContinueSignal,
    compile_workflow,
)
from geefox_actuator.engine.debug import StepCheckpoint, StepReplayError, inspect_step_inputs
from geefox_actuator.engine.nodes.ai_doc_nodes import exec_ai_llm, exec_doc_ocr, exec_doc_parse
from geefox_actuator.engine.nodes.cache_nodes import exec_io_cache
from geefox_actuator.engine.nodes.context_nodes import (
    exec_flow_start,
    exec_page_emulate,
    exec_page_navigate,
    exec_page_network_tap,
    exec_page_storage,
    resolve_navigation_url,
)
from geefox_actuator.engine.nodes.control_nodes import canonical_loop_mode, eval_branch_condition, trigger_loop_exit
from geefox_actuator.engine.output_sinks import OutputEmitContext
from geefox_actuator.engine.nodes.data_nodes import (
    _unwrap_items_if_envelope,
    exec_code_script,
    exec_data_batch,
    exec_data_text_parse,
    exec_data_transform,
    exec_output_emit,
)
from geefox_actuator.engine.nodes.extract_nodes import (
    exec_extract_api_tap,
    exec_extract_element_info,
    exec_extract_media,
    exec_extract_scalar,
    exec_extract_structured,
    exec_extract_table,
)
from geefox_actuator.engine.nodes.interact_nodes import (
    exec_interact_click,
    exec_interact_dom_patch,
    exec_interact_focus,
    exec_interact_form,
    exec_interact_input,
    exec_interact_keyboard,
    exec_interact_pointer,
    exec_interact_scroll_mouse,
)
from geefox_actuator.engine.nodes.network_nodes import exec_net_http_request, exec_net_notify, exec_net_proxy
from geefox_actuator.engine.nodes.storage_system_nodes import exec_io_database, exec_io_file, exec_system_shell
from geefox_actuator.engine.nodes.wait_nodes import exec_wait_assert, exec_wait_until
from geefox_actuator.engine.custom_nodes import (
    exec_http_template_node,
    exec_python_handler_node,
    resolve_custom_profile,
)
from geefox_actuator.engine.resolver import evaluate_safe_expression, resolve_value
from geefox_actuator.engine.scope import ExecutionScope, StateStore
from geefox_actuator.engine.step_context import StepBoundary, StepHistory, StepReached, parent_scopes, step_path, step_signature
from geefox_actuator.models.events import ActuatorEvent, StepTrace, WorkflowRunResult
from geefox_actuator.models.ir import GFlowNode, GFlowWorkflow
from geefox_actuator.node_packages import InstalledCustomNode, NodePackage, NodeRegistry, TYPE, validate_output, validate_value

EventCallback = Callable[[ActuatorEvent], Awaitable[None] | None]

_LINEAR_EXECUTORS = {
    "flow.start": exec_flow_start,
    "page.navigate": exec_page_navigate,
    "page.network_tap": exec_page_network_tap,
    "page.emulate": exec_page_emulate,
    "page.storage": exec_page_storage,
    "interact.click": exec_interact_click,
    "interact.input": exec_interact_input,
    "interact.form": exec_interact_form,
    "interact.scroll_mouse": exec_interact_scroll_mouse,
    "interact.dom_patch": exec_interact_dom_patch,
    "interact.focus": exec_interact_focus,
    "interact.keyboard": exec_interact_keyboard,
    "interact.pointer": exec_interact_pointer,
    "wait.until": exec_wait_until,
    "wait.assert": exec_wait_assert,
    "extract.structured": exec_extract_structured,
    "extract.scalar": exec_extract_scalar,
    "extract.api_tap": exec_extract_api_tap,
    "extract.media": exec_extract_media,
    "extract.element_info": exec_extract_element_info,
    "extract.table": exec_extract_table,
    "data.transform": exec_data_transform,
    "data.text_parse": exec_data_text_parse,
    "data.batch": exec_data_batch,
    "doc.parse": exec_doc_parse,
    "code.script": exec_code_script,
}

_MANAGER_EXECUTORS = {
    "net.http_request": exec_net_http_request,
    "net.proxy": exec_net_proxy,
    "net.notify": exec_net_notify,
    "io.cache": exec_io_cache,
    "ai.llm": exec_ai_llm,
    "doc.ocr": exec_doc_ocr,
    "io.file": exec_io_file,
    "io.database": exec_io_database,
    "system.shell": exec_system_shell,
}

_REPLAY_EXCLUDED = {"flow.start", "page.network_tap", "extract.media", "code.script", "control.human_checkpoint", "system.shell", "net.notify", "net.proxy"}
_READ_ONLY_REPLAY = {
    "extract.scalar", "extract.element_info", "extract.structured", "extract.table",
    "data.transform", "data.text_parse", "data.batch", "doc.parse",
}
_BROWSER_MUTATIONS = {
    "flow.start", "page.navigate", "page.emulate", "page.network_tap", "page.storage",
    "code.script", "control.loop", "net.proxy",
}


def _supports_replay(node_type: str) -> bool:
    return node_type == "page.tab_scope" or (
        (node_type in _LINEAR_EXECUTORS or node_type in _MANAGER_EXECUTORS)
        and node_type not in _REPLAY_EXCLUDED
    )


class ActuatorRunner:
    """Executes GFlow workflows on a Playwright BrowserSession."""

    def __init__(
        self,
        headless: bool = True,
        artifact_dir: str = "artifacts",
        on_event: EventCallback | None = None,
        capture_step_frames: bool = False,
        capture_step_screenshots: bool | None = None,
        max_iterations_cap: int | None = None,
        capture_step_inputs: bool = False,
        preview_limit: int | None = None,
        node_packages: dict[str, NodePackage] | None = None,
        node_manager: Any = None,
        human_checkpoints: dict[str, tuple[asyncio.Event, dict[str, Any]]] | None = None,
        auto_skip_human_checkpoint: bool = False,
        allow_output_delivery: bool = True,
        emit_context: OutputEmitContext | None = None,
        proxy_context: Any = None,
    ) -> None:
        self.headless = headless
        self.artifact_dir = artifact_dir
        self.on_event = on_event
        self.capture_step_frames = capture_step_frames
        self.capture_step_screenshots = (
            capture_step_frames if capture_step_screenshots is None else capture_step_screenshots
        )
        self.max_iterations_cap = max_iterations_cap
        self.capture_step_inputs = capture_step_inputs
        self.preview_limit = preview_limit
        self.restricted_replay = False
        self.node_packages = (node_packages if node_packages is not None
                              else NodeRegistry(Path(artifact_dir) / "node-packages").packages)
        self.node_manager = node_manager
        self.human_checkpoints = human_checkpoints
        self.auto_skip_human_checkpoint = auto_skip_human_checkpoint
        self.allow_output_delivery = allow_output_delivery
        self.emit_context = emit_context
        self.proxy_context = proxy_context
        self.checkpoints: dict[str, StepCheckpoint] = {}
        self.step_history: StepHistory | None = None
        self._step_target: str | None = None
        self._step_path: set[str] | None = None
        self._step_containers: set[str | None] = set()
        self._stop_requested = False

    def _compile(self, workflow: GFlowWorkflow) -> CompiledWorkflow:
        for node in workflow.nodes:
            if not node.disabled and TYPE.fullmatch(node.type):
                package = NodeRegistry.resolve(node.type, self.node_packages)
                if node.packageDigest and node.packageDigest != package.digest:
                    raise ValueError(f"节点「{node.label}」需要重新安装原始版本 {node.type}。")
        return compile_workflow(workflow, set(self.node_packages))

    def _check_nodes_availability(self, compiled: CompiledWorkflow, target_ids: set[str] | None = None) -> None:
        if self.node_manager is None:
            return
        custom_bundles = {
            pkg.bundle.bundle_key: pkg.bundle
            for pkg in self.node_packages.values()
            if isinstance(pkg, InstalledCustomNode)
        }
        if custom_bundles and hasattr(self.node_manager, "sync_custom_packages"):
            self.node_manager.sync_custom_packages(custom_bundles, self.node_packages)
        for node in compiled.workflow.nodes:
            if node.disabled:
                continue
            if target_ids is not None and node.id not in target_ids:
                continue
            pkg = self.node_packages.get(node.type)
            custom_spec = pkg.spec(available=True, preferred=False) if pkg else None
            avail = self.node_manager.node_availability(node.type, custom_spec=custom_spec)
            if not avail.get("usable", True):
                raise ValueError(f"节点「{node.label}」({node.type}) 当前不可用：{avail.get('reason') or '请在节点管理器中配置并启用。'}")

    def request_stop(self) -> None:
        self._stop_requested = True

    async def _emit(self, evt: ActuatorEvent) -> None:
        if self.on_event is None:
            return
        res = self.on_event(evt)
        if asyncio.iscoroutine(res):
            await res

    async def run(
        self,
        workflow_raw: GFlowWorkflow | dict[str, Any],
        inputs: dict[str, Any] | None = None,
        session: BrowserSession | None = None,
    ) -> WorkflowRunResult:
        workflow = (
            workflow_raw
            if isinstance(workflow_raw, GFlowWorkflow)
            else GFlowWorkflow.model_validate(workflow_raw)
        )
        self.checkpoints.clear()
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        owns_session = session is None
        active_session = session or BrowserSession(headless=self.headless, artifact_dir=self.artifact_dir)

        state_store = StateStore(workflow.stateSchema)
        root_scope = ExecutionScope(
            inputs=inputs,
            input_schema=workflow.inputs,
            state_store=state_store,
            local_bindings={"$workflow": {"id": workflow.id, "name": workflow.name}},
        )
        traces: list[StepTrace] = []
        datasets: dict[str, list[Any]] = {}
        node_outputs: dict[str, Any] = {}
        t0 = time.perf_counter()
        if self.capture_step_frames:
            await active_session.start_preview(run_id)

        try:
            active_session.set_browser_disabled(False)
            override = getattr(self.proxy_context, "default_override", None) if self.proxy_context is not None else None
            if isinstance(override, dict) and override:
                from geefox_actuator.browser.proxy import ProxySpec

                if override.get("direct"):
                    await active_session.switch_proxy(None, apply_scope="all", preserve_state=False)
                else:
                    await active_session.switch_proxy(
                        ProxySpec.from_dict(override),
                        apply_scope="all",
                        preserve_state=False,
                    )
            compiled = self._compile(workflow)
            self._check_nodes_availability(compiled)
            await self._emit(ActuatorEvent(event="run.started", runId=run_id, sessionId=active_session.session_id))
            if not compiled.entry_node_id:
                raise ValueError("Workflow has no executable entry node.")

            async with active_session.temporary_pages():
                await self._exec_chain(
                    entry_ids=[compiled.entry_node_id],
                    compiled=compiled,
                    session=active_session,
                    scope=root_scope,
                    run_id=run_id,
                    traces=traces,
                    datasets=datasets,
                    node_outputs=node_outputs,
                )

            status = "stopped" if self._stop_requested else "completed"
            duration_ms = round((time.perf_counter() - t0) * 1000, 1)
            shot = await active_session.capture_viewport_base64() if self.capture_step_frames else None
            await self._emit(
                ActuatorEvent(
                    event="run.stopped" if self._stop_requested else "run.completed",
                    runId=run_id,
                    sessionId=active_session.session_id,
                    durationMs=duration_ms,
                    screenshotBase64=shot,
                )
            )
            return WorkflowRunResult(
                runId=run_id,
                workflowId=workflow.id,
                status=status,  # type: ignore[arg-type]
                durationMs=duration_ms,
                datasets=datasets,
                state=state_store.snapshot(),
                nodeOutputs=node_outputs,
                traces=traces,
                artifacts=active_session.artifacts.records,
            )
        except asyncio.CancelledError:
            if not self._stop_requested:
                raise
            duration_ms = round((time.perf_counter() - t0) * 1000, 1)
            await self._emit(ActuatorEvent(
                event="run.stopped", runId=run_id, sessionId=active_session.session_id, durationMs=duration_ms,
            ))
            return WorkflowRunResult(
                runId=run_id, workflowId=workflow.id, status="stopped", durationMs=duration_ms,
                datasets=datasets, state=state_store.snapshot(), nodeOutputs=node_outputs,
                traces=traces, artifacts=active_session.artifacts.records,
            )
        except Exception as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000, 1)
            await self._emit(
                ActuatorEvent(
                    event="run.failed",
                    runId=run_id,
                    sessionId=active_session.session_id,
                    durationMs=duration_ms,
                    error=str(exc),
                )
            )
            return WorkflowRunResult(
                runId=run_id,
                workflowId=workflow.id,
                status="failed",
                durationMs=duration_ms,
                datasets=datasets,
                state=state_store.snapshot(),
                nodeOutputs=node_outputs,
                traces=traces,
                artifacts=active_session.artifacts.records,
                error=str(exc),
            )
        finally:
            if self.emit_context and self.emit_context.attach_cache_refs:
                try:
                    backfill = state_store.collect_post_emit_cache_refs()
                    if backfill:
                        self.emit_context.attach_cache_refs(backfill)
                except Exception:
                    pass
            active_session.set_browser_disabled(False)
            active_session.clear_preview_source(run_id)
            if owns_session:
                await active_session.close()

    async def run_through_step(
        self, workflow: GFlowWorkflow, node_id: str, session: BrowserSession, history: StepHistory,
    ) -> tuple[StepTrace, list[StepTrace], bool]:
        compiled = self._compile(workflow)
        node = compiled.nodes_by_id.get(node_id)
        if not node or node.disabled:
            raise ValueError("该节点不存在或已停用。")
        self.step_history = history
        self._step_target = node_id
        self._step_path = step_path(compiled, node_id)
        self._step_containers = parent_scopes(compiled, node_id)
        self._check_nodes_availability(compiled, self._step_path)
        session.set_browser_disabled(False)
        page = session.current_page if session.is_started else None
        scope = ExecutionScope(
            inputs=history.inputs,
            input_schema=workflow.inputs,
            state_store=StateStore(workflow.stateSchema),
            local_bindings={"$workflow": {"id": workflow.id, "name": workflow.name}},
        )
        entries: list[str] = []
        reused = False
        for boundary in reversed(history.boundaries.values()):
            saved = boundary.checkpoint
            previous = compiled.nodes_by_id.get(saved.node_id)
            current_url = page.url if page else None
            if (saved.expired or saved.page is not page or saved.page_url != current_url
                or boundary.browser_revision != session.browser_revision
                or not previous or previous.id == node_id or previous.id not in self._step_path
                or previous.parentId not in self._step_containers):
                continue
            targets = list(dict.fromkeys(
                target for target in compiled.next_targets(previous.id, boundary.handle)
                if target in self._step_path and compiled.nodes_by_id[target].parentId == previous.parentId
            ))
            if len(targets) != 1:
                continue
            prefix = step_path(compiled, previous.id)
            required = step_path(compiled, targets[0], include_target_body=False) - {targets[0]}
            if required <= prefix and step_signature(compiled, prefix) == boundary.signature:
                scope = saved.scope.copy_for_replay()
                entries = targets
                reused = True
                break
        if not reused:
            entry = compiled.entry_node_id
            if entry and entry in self._step_path:
                entries = [entry]
            else:
                roots = [candidate for candidate in compiled.children_by_parent.get(None, [])
                         if candidate.id in self._step_path and not candidate.disabled
                         and not any(edge.source in self._step_path for edge in compiled.incoming.get(candidate.id, []))]
                entries = [candidate.id for candidate in sorted(roots, key=lambda value: (value.position.x, value.position.y))]

        traces: list[StepTrace] = []
        run_id = f"step_{uuid.uuid4().hex[:8]}"
        await session.start_preview(run_id)
        prev_allow_delivery = self.allow_output_delivery
        self.allow_output_delivery = False
        try:
            await self._exec_chain(entries, compiled, session, scope, run_id, traces, {}, {})
        except StepReached:
            pass
        except Exception as exc:
            if not any(trace.status == "error" for trace in traces):
                raise ValueError(str(exc)) from exc
        finally:
            self.allow_output_delivery = prev_allow_delivery
            session.set_browser_disabled(False)
            session.clear_preview_source(run_id)

        target = next((trace for trace in reversed(traces) if trace.nodeId == node_id), None)
        if target is None:
            blocked = next((trace for trace in reversed(traces) if trace.status == "error"), None)
            error = (f"前置节点「{blocked.label}」执行失败：{blocked.error}" if blocked
                     else "未执行到此节点。请检查连线、分支条件或循环输入。")
            target = StepTrace(nodeId=node.id, slug=node.slug, nodeType=node.type, label=node.label,
                               status="error", durationMs=0, error=error,
                               pageUrl=session.current_page.url if session.is_started else None)
            traces.append(target)
        return target, traces, reused

    def _remember_step_boundary(
        self, node: GFlowNode, handle: str, compiled: CompiledWorkflow, session: BrowserSession, scope: ExecutionScope,
    ) -> None:
        if self.step_history is None or (node.parentId and self._step_target is None):
            return
        try:
            page = session.current_page if session.is_started else None
            snapshot = scope.copy_for_replay()
        except (RuntimeError, TypeError, ValueError, RecursionError):
            return
        saved = StepCheckpoint(node.id, node.parentId, snapshot, page, page.url if page else None, time.monotonic())
        self.step_history.remember(
            StepBoundary(saved, step_signature(compiled, step_path(compiled, node.id)), handle, session.browser_revision)
        )

    async def run_single_step(
        self,
        workflow_raw: GFlowWorkflow | dict[str, Any],
        node_id: str,
        session: BrowserSession,
        inputs: dict[str, Any] | None = None,
        prior_outputs: dict[str, Any] | None = None,
        replay_scope: ExecutionScope | None = None,
    ) -> StepTrace:
        """Interactive single-node step execution on a live BrowserSession."""
        workflow = (
            workflow_raw
            if isinstance(workflow_raw, GFlowWorkflow)
            else GFlowWorkflow.model_validate(workflow_raw)
        )
        compiled = self._compile(workflow)
        node = compiled.nodes_by_id.get(node_id)
        if node is None:
            raise ValueError(f"Node '{node_id}' not found in workflow.")
        self._check_nodes_availability(compiled, {node_id})

        if replay_scope is None:
            scope = ExecutionScope(
                inputs=inputs,
                input_schema=workflow.inputs,
                state_store=StateStore(workflow.stateSchema),
                local_bindings={"$workflow": {"id": workflow.id, "name": workflow.name}},
            )
            for k, v in (prior_outputs or {}).items():
                scope.set_output(k, k, v)
        else:
            scope = replay_scope.copy_for_replay()

        traces: list[StepTrace] = []
        datasets: dict[str, list[Any]] = {}
        node_outputs: dict[str, Any] = {}
        run_id = f"step_{uuid.uuid4().hex[:8]}"
        if self.capture_step_frames:
            await session.start_preview(run_id)
        prev_allow_delivery = self.allow_output_delivery
        self.allow_output_delivery = False
        try:
            await self._exec_node_with_policy(
                node=node,
                compiled=compiled,
                session=session,
                scope=scope,
                run_id=run_id,
                traces=traces,
                datasets=datasets,
                node_outputs=node_outputs,
                probe_tab_open=replay_scope is not None and node.type == "page.tab_scope",
            )
        except Exception:
            if not traces or traces[-1].nodeId != node_id or traces[-1].status != "error":
                raise
        finally:
            self.allow_output_delivery = prev_allow_delivery
            session.clear_preview_source(run_id)
        return traces[-1]

    async def replay_single_step(
        self,
        workflow: GFlowWorkflow,
        node_id: str,
        session: BrowserSession,
        checkpoint: StepCheckpoint,
    ) -> tuple[StepTrace, str]:
        prev_allow_delivery = self.allow_output_delivery
        self.allow_output_delivery = False
        try:
            return await self._replay_single_step_inner(workflow, node_id, session, checkpoint)
        finally:
            self.allow_output_delivery = prev_allow_delivery

    async def _replay_single_step_inner(
        self,
        workflow: GFlowWorkflow,
        node_id: str,
        session: BrowserSession,
        checkpoint: StepCheckpoint,
    ) -> tuple[StepTrace, str]:
        if checkpoint.composite_path:
            return await self._replay_composite_step(workflow, node_id, session, checkpoint)
        node = next((entry for entry in workflow.nodes if entry.id == node_id), None)
        if checkpoint.expired or node_id != checkpoint.node_id or not node or node.disabled:
            raise StepReplayError("没有可用的步骤检查点，请重新试跑。")
        if node.parentId != checkpoint.parent_id:
            raise StepReplayError("节点作用域已变化，请重新试跑以建立新的上下文。")
        if not _supports_replay(node.type):
            raise StepReplayError(f"{node.type} 需要通过完整试跑验证。")

        if checkpoint.page is None and (not session.is_started or node.type == "page.tab_scope"):
            return await self.run_single_step(
                workflow, node_id, session, replay_scope=checkpoint.scope
            ), "live"

        live_page = await session.ensure_started()
        if checkpoint.page is live_page and not live_page.is_closed() and live_page.url == checkpoint.page_url:
            return await self.run_single_step(
                workflow, node_id, session, replay_scope=checkpoint.scope
            ), "live"
        if checkpoint.scope.loop_element is not None:
            raise StepReplayError("原 DOM 循环元素已不可用，请重新试跑以定位该元素。")
        if (
            not node.type.startswith(("extract.", "wait."))
            and node.type not in ("data.transform", "data.text_parse", "data.batch", "doc.parse", "net.http_request", "io.cache", "ai.llm", "doc.ocr", "io.file", "io.database")
        ):
            raise StepReplayError("原页面现场已失效，请重新建立页面后再试跑此步骤。")
        url = checkpoint.page_url
        if url and url != "about:blank" and not url.startswith(("http://", "https://", "file://")):
            raise StepReplayError("原页面无法从其地址重新打开，请重新试跑。")

        assert session.context is not None
        page = await session.context.new_page()
        session.push_page(page)
        try:
            if url and url != "about:blank":
                await page.goto(url, wait_until="domcontentloaded", timeout=10000)
            return await self.run_single_step(
                workflow, node_id, session, replay_scope=checkpoint.scope
            ), "reopened"
        finally:
            await session.pop_page()

    async def _replay_composite_step(
        self, workflow: GFlowWorkflow, node_id: str, session: BrowserSession, checkpoint: StepCheckpoint,
    ) -> tuple[StepTrace, str]:
        if checkpoint.expired or node_id != checkpoint.composite_path[0][0]:
            raise StepReplayError("封装节点的步骤检查点已失效，请重新试跑。")
        for owner_id, node_type, digest, parent_id, config in checkpoint.composite_path:
            owner = next((entry for entry in workflow.nodes if entry.id == owner_id), None)
            package = self.node_packages.get(node_type)
            if (not owner or owner.disabled or owner.type != node_type or owner.parentId != parent_id
                or owner.config != config or not package or package.digest != digest):
                raise StepReplayError("封装节点版本、配置或作用域已变化，请重新试跑。")
            try:
                self._compile(workflow)
            except ValueError as exc:
                raise StepReplayError(str(exc)) from exc
            workflow = package.graph
        try:
            current = session.current_page if session.is_started else None
        except RuntimeError:
            current = None
        if checkpoint.page is None:
            if current is not None or session.browser_revision != checkpoint.browser_revision:
                raise StepReplayError("内部步骤的浏览器现场已变化，请重新试跑封装节点。")
        elif (
            checkpoint.page.is_closed()
            or current is not checkpoint.page
            or session.page_version != checkpoint.page_version
            or session.browser_revision != checkpoint.browser_revision
        ):
            raise StepReplayError("内部步骤的浏览器现场已变化，请重新试跑封装节点。")
        target = next((entry for entry in workflow.nodes if entry.id == checkpoint.node_id), None)
        if not target or target.type not in _READ_ONLY_REPLAY:
            raise StepReplayError("此内部步骤需要重新运行封装节点。")
        self.on_event = None
        return await self.run_single_step(workflow, target.id, session, replay_scope=checkpoint.scope), "live"

    async def _exec_chain(
        self,
        entry_ids: list[str],
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
    ) -> None:
        visited_in_chain: set[str] = set()
        queue = list(entry_ids)

        while queue and not self._stop_requested:
            nid = queue.pop(0)
            if nid in visited_in_chain:
                continue
            visited_in_chain.add(nid)

            node = compiled.nodes_by_id.get(nid)
            if node is None or node.disabled:
                continue
            if self._step_path is not None and nid not in self._step_path:
                continue
            next_handle = await self._exec_node_with_policy(
                node=node,
                compiled=compiled,
                session=session,
                scope=scope,
                run_id=run_id,
                traces=traces,
                datasets=datasets,
                node_outputs=node_outputs,
            )
            if next_handle is not None and traces[-1].nodeId == nid and traces[-1].status == "success":
                self._remember_step_boundary(node, next_handle, compiled, session, scope)
            if nid == self._step_target:
                raise StepReached
            if next_handle is None:
                continue
            for nxt in compiled.next_targets(nid, next_handle):
                if nxt not in visited_in_chain:
                    queue.append(nxt)

    async def _exec_node_with_policy(
        self,
        node: GFlowNode,
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
        probe_tab_open: bool = False,
    ) -> str | None:
        if node.type in _BROWSER_MUTATIONS or node.type.startswith("interact."):
            session.browser_revision += 1
        if node.policy.jitterDelayMs and len(node.policy.jitterDelayMs) == 2:
            lo, hi = node.policy.jitterDelayMs
            if hi > 0:
                await asyncio.sleep(random.randint(max(0, lo), max(lo, hi)) / 1000.0)

        if self.capture_step_frames:
            session.mark_preview_source(run_id)
        await self._emit(
            ActuatorEvent(
                event="node.started",
                runId=run_id,
                sessionId=session.session_id,
                nodeId=node.id,
                slug=node.slug,
                nodeType=node.type,
                label=node.label,
            )
        )

        t0 = time.perf_counter()
        attempts = max(1, node.policy.retryCount + 1)
        last_err: Exception | None = None
        input_preview = None
        checkpoint = None
        children: list[StepTrace] = []
        package = self.node_packages.get(node.type)
        if package and getattr(package, "implementation", "composite") == "composite":
            attempts = 1

        for attempt in range(attempts):
            if self.capture_step_inputs:
                try:
                    original_page = session.current_page
                except RuntimeError:
                    original_page = None
                input_preview = inspect_step_inputs(node, scope, original_page, package.spec(available=True, preferred=False) if package else None)
                if _supports_replay(node.type) and (not self.restricted_replay or node.type in _READ_ONLY_REPLAY):
                    try:
                        replay_scope = scope.copy_for_replay()
                    except (TypeError, ValueError, RecursionError):
                        checkpoint = None
                    else:
                        checkpoint = StepCheckpoint(
                            node.id, node.parentId, replay_scope, original_page, input_preview["pageBefore"], time.monotonic(),
                            page_version=session.page_version if original_page else None, browser_revision=session.browser_revision,
                        )
            before_dispatch = len(traces)
            step_logs: list[str] = []
            try:
                output, next_handle = await self._dispatch_node(
                    node=node,
                    compiled=compiled,
                    session=session,
                    scope=scope,
                    run_id=run_id,
                    traces=traces,
                    datasets=datasets,
                    node_outputs=node_outputs,
                    probe_tab_open=probe_tab_open,
                    child_traces=children,
                    step_logs=step_logs,
                )
                duration_ms = round((time.perf_counter() - t0) * 1000, 1)
                scope.set_output(node.slug, node.id, output)
                node_outputs[node.slug] = output

                page_url = None
                try:
                    page_url = session.current_page.url
                except Exception:
                    pass

                trace = StepTrace(
                    nodeId=node.id,
                    slug=node.slug,
                    nodeType=node.type,
                    label=node.label,
                    status="success",
                    durationMs=duration_ms,
                    output=output,
                    pageUrl=page_url,
                    iteration=input_preview["iteration"] if input_preview else None,
                    inputPreview=input_preview,
                    diagnostics={"logs": step_logs} if step_logs else None,
                    children=children if children else None,
                )
                traces.append(trace)

                shot = await session.capture_viewport_base64() if self.capture_step_screenshots else None
                if shot:
                    try:
                        trace.screenshotArtifact = session.artifacts.save_bytes(
                            base64.b64decode(shot), f"{run_id}_{node.slug}.jpg", "image/jpeg"
                        )
                    except OSError:
                        pass
                await self._emit(
                    ActuatorEvent(
                        event="node.completed",
                        runId=run_id,
                        sessionId=session.session_id,
                        nodeId=node.id,
                        slug=node.slug,
                        nodeType=node.type,
                        label=node.label,
                        durationMs=duration_ms,
                        output=output,
                        pageUrl=page_url,
                        screenshotBase64=shot,
                    )
                )
                return next_handle
            except StepReached:
                await self._emit(ActuatorEvent(
                    event="node.paused", runId=run_id, sessionId=session.session_id,
                    nodeId=node.id, slug=node.slug, nodeType=node.type, label=node.label,
                ))
                raise
            except (LoopBreakSignal, LoopContinueSignal):
                raise
            except Exception as exc:
                last_err = exc
                if node.type == "page.tab_scope" and len(traces) > before_dispatch:
                    checkpoint = None  # The child trace identifies the failed step.
                if attempt < attempts - 1:
                    await asyncio.sleep(node.policy.retryBackoffMs / 1000.0)

        assert last_err is not None
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        loop_context = scope.to_eval_dict().get("$loop")
        diagnostics = {}
        if isinstance(loop_context, dict):
            loop_item = loop_context.get("item")
            diagnostics["loopItemType"] = type(loop_item).__name__
            if isinstance(loop_item, dict):
                diagnostics["loopItemKeys"] = list(loop_item)[:20]
        try:
            failure_page = session.current_page.url
        except RuntimeError:
            failure_page = None
        trace_context = {
            "pageUrl": failure_page,
            "iteration": loop_context.get("index") if isinstance(loop_context, dict) else None,
            "diagnostics": diagnostics or None,
            "inputPreview": input_preview,
            "children": children if children else None,
        }
        failure_shot = await session.capture_viewport_base64() if self.capture_step_screenshots else None
        if failure_shot:
            try:
                trace_context["screenshotArtifact"] = session.artifacts.save_bytes(
                    base64.b64decode(failure_shot), f"{run_id}_{node.slug}_failed.jpg", "image/jpeg",
                )
            except OSError:
                pass
        if checkpoint is not None:
            checkpoint_id = uuid.uuid4().hex
            self.checkpoints[checkpoint_id] = checkpoint
            if len(self.checkpoints) > 8:
                self.checkpoints.pop(next(iter(self.checkpoints)))
            trace_context["checkpointId"] = checkpoint_id

        if node.policy.onError in ("continue_with_null", "fallback_value"):
            fb = None if node.policy.onError == "continue_with_null" else node.policy.fallbackValue
            scope.set_output(node.slug, node.id, fb)
            node_outputs[node.slug] = fb
            traces.append(
                StepTrace(
                    nodeId=node.id,
                    slug=node.slug,
                    nodeType=node.type,
                    label=node.label,
                    status="skipped",
                    durationMs=duration_ms,
                    output=fb,
                    error=str(last_err),
                    **trace_context,
                )
            )
            await self._emit(
                ActuatorEvent(
                    event="node.skipped",
                    runId=run_id,
                    sessionId=session.session_id,
                    nodeId=node.id,
                    slug=node.slug,
                    nodeType=node.type,
                    error=str(last_err),
                )
            )
            return "out"

        traces.append(
            StepTrace(
                nodeId=node.id,
                slug=node.slug,
                nodeType=node.type,
                label=node.label,
                status="error",
                durationMs=duration_ms,
                error=str(last_err),
                **trace_context,
            )
        )
        await self._emit(
            ActuatorEvent(
                event="node.failed",
                runId=run_id,
                sessionId=session.session_id,
                nodeId=node.id,
                slug=node.slug,
                nodeType=node.type,
                label=node.label,
                durationMs=duration_ms,
                error=str(last_err),
                screenshotBase64=failure_shot,
            )
        )
        raise last_err

    async def _dispatch_node(
        self,
        node: GFlowNode,
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
        probe_tab_open: bool = False,
        child_traces: list[StepTrace] | None = None,
        step_logs: list[str] | None = None,
    ) -> tuple[Any, str | None]:
        nt = node.type
        if package := self.node_packages.get(nt):
            impl = getattr(package, "implementation", "composite")
            if impl == "http_template" and isinstance(package, InstalledCustomNode):
                return await exec_http_template_node(
                    node, package, session, scope, node_manager=self.node_manager
                ), "out"
            if impl == "python_handler" and isinstance(package, InstalledCustomNode):
                out, logs = await exec_python_handler_node(
                    node, package, session, scope, node_manager=self.node_manager
                )
                if step_logs is not None and logs:
                    step_logs.extend(logs)
                return out, "out"
            return await self._exec_composite(node, package, session, scope, run_id,
                                              child_traces if child_traces is not None else []), "out"
        if nt == "extract.structured" and self.preview_limit is not None:
            return await exec_extract_structured(node, session, scope, preview_limit=self.preview_limit), "out"
        if nt == "flow.start":
            return await exec_flow_start(node, session, scope, proxy_context=self.proxy_context), "out"
        if nt in ("net.http_request", "net.proxy"):
            mgr_executor = _MANAGER_EXECUTORS[nt]
            return await mgr_executor(
                node,
                session,
                scope,
                node_manager=self.node_manager,
                proxy_context=self.proxy_context,
            ), "out"
        executor = _LINEAR_EXECUTORS.get(nt)
        if executor:
            return await executor(node, session, scope), "out"
        mgr_executor = _MANAGER_EXECUTORS.get(nt)
        if mgr_executor:
            return await mgr_executor(node, session, scope, node_manager=self.node_manager), "out"
        if nt == "control.human_checkpoint":
            return await self._exec_human_checkpoint(node, session, scope, run_id), "out"
        if nt == "page.tab_scope":
            return await self._exec_tab_scope(
                node, compiled, session, scope, run_id, traces, datasets, node_outputs, probe_tab_open,
            ), "out"
        if nt == "control.branch":
            matched, handle = eval_branch_condition(node, scope)
            return {"matched": matched, "branch": handle}, handle
        if nt == "control.loop_exit":
            try:
                trigger_loop_exit(node, scope)
            except (LoopBreakSignal, LoopContinueSignal) as signal:
                if node.id != self._step_target:
                    raise
                return {"action": "break" if isinstance(signal, LoopBreakSignal) else "continue",
                        "reason": signal.reason}, None
            return {}, None
        if nt == "control.loop":
            res = await self._exec_loop(node, compiled, session, scope, run_id, traces, datasets, node_outputs)
            return res, "out"
        if nt == "control.try_catch":
            res = await self._exec_try_catch(node, compiled, session, scope, run_id, traces, datasets, node_outputs)
            return res, "out"
        if nt == "output.emit":
            out = await exec_output_emit(
                node,
                session,
                scope,
                datasets,
                preview_limit=self.preview_limit,
                allow_output_delivery=self.allow_output_delivery and self._step_target is None,
                emit_context=self.emit_context,
                run_id=run_id,
            )
            await self._emit(
                ActuatorEvent(
                    event="item.emitted",
                    runId=run_id,
                    sessionId=session.session_id,
                    nodeId=node.id,
                    slug=node.slug,
                    output=out,
                )
            )
            return out, "out"

        raise ValueError(f"Unsupported node type: '{nt}'")

    async def _exec_human_checkpoint(
        self,
        node: GFlowNode,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
    ) -> dict[str, Any]:
        cfg = node.config
        title = str(resolve_value(cfg.get("title", "等待人工完成操作"), scope) or "等待人工完成操作")
        instructions = str(resolve_value(cfg.get("instructions", ""), scope) or "")
        open_browser_view = bool(resolve_value(cfg.get("openBrowserView", True), scope))
        timeout_seconds = max(5, int(resolve_value(cfg.get("timeoutSeconds", 300), scope) or 300))
        raw_fields = resolve_value(cfg.get("inputFields", []), scope)
        if isinstance(raw_fields, str) and raw_fields.strip():
            raw_fields = json.loads(raw_fields)
        fields_list = [f for f in (raw_fields if isinstance(raw_fields, list) else []) if isinstance(f, dict)]

        if self.auto_skip_human_checkpoint or self.human_checkpoints is None:
            defaults = {
                str(f["key"]): f.get("default", "")
                for f in fields_list
                if f.get("key")
            }
            return {"resumed": True, "userInputs": defaults, "waitedMs": 0.0, "timedOut": False}

        checkpoint_id = f"hcp_{uuid.uuid4().hex[:10]}"
        wait_event = asyncio.Event()
        result_box: dict[str, Any] = {}
        session.awaiting_human = True
        t0 = time.perf_counter()
        try:
            self.human_checkpoints[checkpoint_id] = (wait_event, result_box)
            page_url = session.current_page.url if session.is_started else None
            shot = await session.capture_viewport_base64() if self.capture_step_frames else None
            await self._emit(
                ActuatorEvent(
                    event="node.waiting_human",
                    runId=run_id,
                    sessionId=session.session_id,
                    nodeId=node.id,
                    slug=node.slug,
                    nodeType=node.type,
                    label=node.label,
                    pageUrl=page_url,
                    screenshotBase64=shot,
                    checkpointPrompt={
                        "checkpointId": checkpoint_id,
                        "nodeId": node.id,
                        "nodeLabel": node.label,
                        "pageUrl": page_url,
                        "title": title,
                        "instructions": instructions,
                        "openBrowserView": open_browser_view,
                        "inputFields": fields_list,
                        "timeoutSeconds": timeout_seconds,
                    },
                )
            )

            try:
                await asyncio.wait_for(wait_event.wait(), timeout=timeout_seconds)
            except TimeoutError:
                raise ValueError(f"人工介入等待超时（超过 {timeout_seconds} 秒未响应）。") from None
        finally:
            self.human_checkpoints.pop(checkpoint_id, None)
            session.awaiting_human = False
            async with session.preview_lock:
                pass

        if result_box.get("action") == "cancel":
            raise ValueError("用户中止了当前人工介入节点，流程已停止。")

        waited_ms = round((time.perf_counter() - t0) * 1000, 1)
        await self._emit(
            ActuatorEvent(
                event="node.resumed",
                runId=run_id,
                sessionId=session.session_id,
                nodeId=node.id,
                slug=node.slug,
                nodeType=node.type,
                label=node.label,
            )
        )
        return {
            "resumed": True,
            "userInputs": result_box.get("userInputs") or {},
            "waitedMs": waited_ms,
            "timedOut": False,
        }

    async def _exec_composite(
        self, node: GFlowNode, package: NodePackage, session: BrowserSession,
        scope: ExecutionScope, run_id: str, traces: list[StepTrace],
    ) -> dict[str, Any]:
        values = {}
        for param in package.node.params:
            value = resolve_value(node.config[param.key], scope) if param.key in node.config else param.default
            validate_value(value, param.kind, param.label, param.required)
            values[param.key] = value
        if package.node.requiresPage:
            try:
                page = session.current_page
            except RuntimeError:
                page = None
            if not page or page.url == "about:blank":
                raise ValueError(f"「{node.label}」需要先打开网页。")
        parent_values = scope.to_eval_dict()
        bindings = {key: parent_values[key] for key in ("$loop", "$tab") if key in parent_values}
        if isinstance(package, InstalledCustomNode) and package.config_schema_obj():
            cfg_vals = resolve_custom_profile(package, node.config, scope, self.node_manager)
            bindings["$config"] = cfg_vals
            bindings["config"] = cfg_vals
        local = ExecutionScope(inputs=values, state_store=StateStore(package.graph.stateSchema),
                               local_bindings=bindings, loop_element=scope.loop_element)
        child = ActuatorRunner(
            artifact_dir=self.artifact_dir, capture_step_inputs=True,
            max_iterations_cap=self.max_iterations_cap, preview_limit=self.preview_limit,
            node_packages=self.node_packages, node_manager=self.node_manager,
            human_checkpoints=self.human_checkpoints, auto_skip_human_checkpoint=self.auto_skip_human_checkpoint,
        )
        child.restricted_replay = True
        compiled = child._compile(package.graph)
        async with asyncio.timeout(node.policy.timeoutMs / 1000):
            try:
                await child._exec_chain([package.node.entryId], compiled, session, local, run_id, traces, {}, {})
            except Exception as exc:
                failed = next((trace for trace in reversed(traces) if trace.status == "error"), None)
                raise ValueError(f"{failed.label} · {exc}" if failed else str(exc)) from exc
            finally:
                scope.state_store.merge_cache_writes(local.state_store.cache_writes)
                frame = (node.id, node.type, package.digest, node.parentId, node.config)
                for key, checkpoint in child.checkpoints.items():
                    checkpoint.composite_path = (frame, *checkpoint.composite_path)
                    self.checkpoints[key] = checkpoint
                while len(self.checkpoints) > 8:
                    self.checkpoints.pop(next(iter(self.checkpoints)))
        if not any(trace.nodeId == package.node.exitId and trace.status in ("success", "skipped") for trace in traces):
            raise ValueError("封装节点未到达声明的出口，请检查分支。")
        result = {}
        for output in package.node.outputs:
            value = resolve_value({"$kind": "ref", "path": output.path}, local)
            validate_output(value, output, output.name)
            result[output.name] = value
        return result

    async def _exec_tab_scope(
        self,
        node: GFlowNode,
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
        probe_tab_open: bool = False,
    ) -> dict[str, Any]:
        parent_page = await session.ensure_started()
        cfg = node.config
        mode = str(resolve_value(cfg.get("mode", "newTab"), scope) or "newTab")
        wait_until = str(resolve_value(cfg.get("waitUntil", "domcontentloaded"), scope) or "domcontentloaded")
        auto_close = bool(resolve_value(cfg.get("autoClose", True), scope))
        timeout = node.policy.timeoutMs

        target_url = ""
        if mode == "capturePopup":
            trig_spec = resolve_value(cfg.get("triggerLocator", {}), scope)
            loc, _ = await resolve_smart_locator(parent_page, trig_spec, loop_element=scope.loop_element)
            async with parent_page.expect_popup(timeout=timeout) as popup_info:
                await loc.click(timeout=timeout)
            new_page = await popup_info.value
        else:
            target_url = resolve_navigation_url(cfg.get("url", ""), scope, parent_page.url, allow_blank=True)
            assert session.context is not None
            new_page = await session.context.new_page()

        session.push_page(new_page)
        completed = False
        try:
            if mode == "capturePopup":
                await new_page.wait_for_load_state(wait_until, timeout=timeout)  # type: ignore[arg-type]
            elif target_url:
                await new_page.goto(target_url, wait_until=wait_until, timeout=timeout)  # type: ignore[arg-type]
            entry_ids = [] if probe_tab_open else compiled.container_entry_ids(node.id)
            if entry_ids:
                child_scope = scope.fork({"$tab": {"url": new_page.url}})
                await self._exec_chain(entry_ids, compiled, session, child_scope, run_id, traces, datasets, node_outputs)
            result = {
                "tabUrl": new_page.url if not new_page.is_closed() else "",
                "tabTitle": await new_page.title() if not new_page.is_closed() else "",
            }
            completed = True
            return result
        finally:
            await session.pop_page(close_tab=probe_tab_open or auto_close or not completed)

    async def _exec_try_catch(
        self,
        node: GFlowNode,
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
    ) -> dict[str, Any]:
        entry_ids = compiled.container_entry_ids(node.id)
        try:
            if entry_ids:
                await self._exec_chain(entry_ids, compiled, session, scope.fork(), run_id, traces, datasets, node_outputs)
            return {"ok": True, "error": None}
        except (LoopBreakSignal, LoopContinueSignal, StepReached):
            raise
        except Exception as exc:
            err_shot = None
            if node.config.get("captureScreenshotOnError", True):
                try:
                    page = session.current_page
                    if not page.is_closed():
                        raw = await page.screenshot(type="jpeg", quality=75, animations="disabled")
                        err_shot = session.artifacts.save_bytes(raw, f"error_{node.slug}.jpg")
                except Exception:
                    pass

            err_payload = {
                "message": str(exc),
                "nodeSlug": node.slug,
                "screenshot": err_shot,
            }
            catch_targets = compiled.next_targets(node.id, "catch")
            if catch_targets:
                catch_scope = scope.fork({"$error": err_payload, "error": err_payload})
                await self._exec_chain(catch_targets, compiled, session, catch_scope, run_id, traces, datasets, node_outputs)
            return {"ok": False, "error": err_payload}

    async def _exec_loop(
        self,
        node: GFlowNode,
        compiled: CompiledWorkflow,
        session: BrowserSession,
        scope: ExecutionScope,
        run_id: str,
        traces: list[StepTrace],
        datasets: dict[str, list[Any]],
        node_outputs: dict[str, Any],
    ) -> dict[str, Any]:
        cfg = node.config
        loop_mode = canonical_loop_mode(resolve_value(cfg.get("loopMode", "forEachData"), scope))
        max_iters = max(1, int(resolve_value(cfg.get("maxIterations", 10), scope) or 10))
        if self.max_iterations_cap is not None:
            max_iters = min(max_iters, self.max_iterations_cap)

        collect_expr = str(cfg.get("collectFrom") or "").strip()
        entry_ids = compiled.container_entry_ids(node.id)
        collected: list[Any] = []
        iterations_ran = 0

        async def _run_one_iteration(
            idx: int,
            item: Any,
            total_hint: int,
            iter_session: BrowserSession,
            loop_el: Any = None,
        ) -> None:
            nonlocal iterations_ran
            loop_ctx = {
                "item": item,
                "index": idx,
                "page": idx + 1,
                "isFirst": idx == 0,
                "isLast": idx == total_hint - 1 if total_hint > 0 else False,
            }
            iter_scope = scope.fork(
                bindings={"$loop": loop_ctx, "loop": loop_ctx, node.slug: loop_ctx},
                loop_element=loop_el,
            )
            await self._emit(
                ActuatorEvent(
                    event="loop.iteration",
                    runId=run_id,
                    sessionId=iter_session.session_id,
                    nodeId=node.id,
                    slug=node.slug,
                    output={"index": idx, "item": item if not loop_el else f"<Element #{idx}>"},
                )
            )
            if entry_ids:
                await self._exec_chain(entry_ids, compiled, iter_session, iter_scope, run_id, traces, datasets, node_outputs)
            iterations_ran += 1
            if collect_expr:
                val = evaluate_safe_expression(collect_expr, iter_scope)
                unwrapped = _unwrap_items_if_envelope(val)
                if isinstance(unwrapped, list):
                    collected.extend(unwrapped)
                elif unwrapped is not None:
                    collected.append(unwrapped)

        if loop_mode == "forEachData":
            raw_items = _unwrap_items_if_envelope(resolve_value(cfg.get("items"), scope))
            data_list = list(raw_items) if isinstance(raw_items, (list, tuple)) else ([] if raw_items is None else [raw_items])
            data_list = data_list[:max_iters]
            concurrency = max(1, int(resolve_value(cfg.get("concurrency", 1), scope) or 1))

            if concurrency > 1 and len(data_list) > 1 and node.id not in self._step_containers:
                await session.ensure_started()
                sem = asyncio.Semaphore(concurrency)

                async def _concurrent_worker(idx: int, item: Any) -> None:
                    async with sem:
                        if self._stop_requested:
                            return
                        assert session.context is not None
                        worker_sess = BrowserSession(
                            session_id=session.session_id,
                            provider=session.provider,
                            headless=session.headless,
                            artifact_dir=str(session.artifacts.root_dir),
                        )
                        worker_sess.context = session.context
                        worker_sess.artifacts = session.artifacts
                        worker_sess.network_taps = session.network_taps
                        session.share_preview_with(worker_sess)
                        worker_page = await session.context.new_page()
                        worker_sess.push_page(worker_page)
                        worker_sess._started = True
                        try:
                            await _run_one_iteration(idx, item, len(data_list), worker_sess)
                            worker_sess.transfer_retained_pages_to(session)
                        except (LoopBreakSignal, LoopContinueSignal):
                            return
                        finally:
                            await worker_sess.close_pages()

                workers = [asyncio.create_task(_concurrent_worker(i, item)) for i, item in enumerate(data_list)]
                try:
                    await asyncio.gather(*workers)
                finally:
                    for worker in workers:
                        if not worker.done():
                            worker.cancel()
                    await asyncio.gather(*workers, return_exceptions=True)
            else:
                for idx, item in enumerate(data_list):
                    if self._stop_requested:
                        break
                    try:
                        await _run_one_iteration(idx, item, len(data_list), session)
                    except LoopContinueSignal:
                        continue
                    except LoopBreakSignal:
                        break

        elif loop_mode == "forEachElement":
            page = await session.ensure_started()
            el_spec = resolve_value(cfg.get("elementLocator", {}), scope)
            raw_loc, _ = await resolve_smart_locator(page, el_spec, loop_element=scope.loop_element, apply_nth=False)
            total_els = min(await raw_loc.count(), max_iters)
            for idx in range(total_els):
                if self._stop_requested:
                    break
                try:
                    await _run_one_iteration(idx, {"index": idx}, total_els, session, loop_el=raw_loc.nth(idx))
                except LoopContinueSignal:
                    continue
                except LoopBreakSignal:
                    break

        elif loop_mode == "pagination":
            page = await session.ensure_started()
            page_wait_ms = max(0, int(resolve_value(cfg.get("pageWaitMs", 1200), scope) or 1200))
            for page_idx in range(max_iters):
                if self._stop_requested:
                    break
                try:
                    await _run_one_iteration(page_idx, {"page": page_idx + 1, "url": page.url}, max_iters, session)
                except LoopContinueSignal:
                    pass
                except LoopBreakSignal:
                    break

                if page_idx >= max_iters - 1:
                    break

                next_spec = resolve_value(cfg.get("nextPageLocator", {}), scope)
                if not str(next_spec.get("selector") or "").strip():
                    break
                next_loc, _ = await resolve_smart_locator(page, next_spec, apply_nth=True)
                try:
                    if await next_loc.count() == 0 or not await next_loc.is_visible():
                        break
                    is_disabled = await next_loc.evaluate(
                        """el => el.hasAttribute('disabled')
                            || el.getAttribute('aria-disabled') === 'true'
                            || (typeof el.className === 'string' && el.className.toLowerCase().includes('disabled'))"""
                    )
                    if is_disabled:
                        break
                    await next_loc.scroll_into_view_if_needed(timeout=3000)
                    try:
                        await next_loc.click(timeout=min(node.policy.timeoutMs, 8000))
                    except Exception:
                        await next_loc.click(force=True, timeout=5000)
                    await page.wait_for_load_state("domcontentloaded", timeout=node.policy.timeoutMs)
                    if page_wait_ms > 0:
                        await asyncio.sleep(page_wait_ms / 1000.0)
                except Exception:
                    break

        elif loop_mode == "while":
            expr = str(cfg.get("whileExpression") or "").strip()
            for idx in range(max_iters):
                if self._stop_requested or not expr:
                    break
                if not bool(evaluate_safe_expression(expr, scope)):
                    break
                try:
                    await _run_one_iteration(idx, idx, max_iters, session)
                except LoopContinueSignal:
                    continue
                except LoopBreakSignal:
                    break

        elif loop_mode == "count":
            for idx in range(max_iters):
                if self._stop_requested:
                    break
                try:
                    await _run_one_iteration(idx, idx, max_iters, session)
                except LoopContinueSignal:
                    continue
                except LoopBreakSignal:
                    break
        else:
            raise ValueError(f"未知循环模式 {loop_mode!r}，请使用 forEachData、forEachElement、pagination、while 或 count。")

        return {"iterations": iterations_ran, "collected": collected}

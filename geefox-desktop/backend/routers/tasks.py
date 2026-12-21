"""Task queue, execution control, settings, and notification test routes."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime
import io
import json
import os
import smtplib
import subprocess
import time
from typing import Any, Literal
from urllib.parse import quote
import uuid

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, StreamingResponse
import httpx
from pydantic import ValidationError

from backend.context import (
    DesktopContext,
    build_tabular_columns,
    make_emit_context,
    resolve_dispatch_proxy,
    sanitize_excel_sheet_title,
)
from backend.db_adapter import DatabaseAdapter
from backend.extension_bridge import _resolve_wake_lang
from backend.runtime_providers import create_provider_from_profile
from backend.scheduler import (
    _parse_dt,
    _resolve_tz,
    _to_utc_iso,
    compute_next_run,
    compute_preview_runs,
    normalize_schedule_config,
)
from backend.schemas import *  # noqa: F403
from backend.store import DataSourceGroup
from geefox_actuator.browser.fingerprint import reset_profile_seed
from geefox_actuator.browser.proxy import (
    ProxySpec,
    normalize_proxy_protocol,
    parse_proxy_url,
    test_proxy_egress,
)
from geefox_actuator.engine.nodes.cache_nodes import delete_cache_refs, derive_cache_refs_from_workflow
from geefox_actuator.engine.nodes.cloak_nodes import ensure_cloak_engine
from geefox_actuator.engine.nodes.network_nodes import NotificationReceiptError, send_profile_notification
from geefox_actuator.engine.output_sinks import deliver_to_profile, test_output_target
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_packages import validate_output

def build_tasks_router(ctx: DesktopContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store
    queue = ctx.queue
    browsers = ctx.browsers
    installer = ctx.installer
    scheduler = ctx.scheduler
    node_manager = ctx.node_manager
    updater = ctx.updater
    geoip_mgr = ctx.geoip_mgr
    ext_hub = ctx.ext_hub
    events = ctx.events
    _enrich_task_page = ctx.enrich_task_page
    _enrich_task_detail = ctx.enrich_task_detail
    _resolve_dispatch_proxy = resolve_dispatch_proxy
    _make_emit_context = make_emit_context
    _sanitize_excel_sheet_title = sanitize_excel_sheet_title
    _build_tabular_columns = build_tabular_columns
    save_workflow = ctx.save_workflow

    @router.get("/tasks")
    async def list_tasks(page: int = Query(1, ge=1), pageSize: int = Query(10, ge=1, le=100),
                         q: str = Query("", max_length=200),
                         status: Literal["queued", "running", "pausing", "paused", "completed", "failed", "stopped"] | None = None) -> dict[str, Any]:
        task_page = await asyncio.to_thread(store.task_page, page=page, page_size=pageSize, query=q, status=status)
        return _enrich_task_page(task_page)

    @router.get("/tasks/settings")
    def get_task_settings() -> dict[str, Any]:
        return {
            "maxParallel": store.max_parallel_tasks(),
            "captureStepScreenshots": store.capture_step_screenshots(),
            "skipAgentRunData": store.skip_agent_run_data(),
            "schedulerSettings": store.scheduler_settings(),
        }

    @router.put("/tasks/settings")
    async def update_task_settings(req: TaskSettingsRequest) -> dict[str, Any]:
        scheduler_patch = (
            req.schedulerSettings.model_dump(exclude_none=True)
            if req.schedulerSettings is not None
            else {}
        )
        task_values = (req.maxParallel, req.captureStepScreenshots, req.skipAgentRunData)
        if not scheduler_patch and all(value is None for value in task_values):
            raise HTTPException(status_code=422, detail="请至少提供一项需要更新的任务设置。")
        if req.maxParallel is not None:
            store.set_max_parallel_tasks(req.maxParallel)
            queue.kick()
        if req.captureStepScreenshots is not None:
            store.set_capture_step_screenshots(req.captureStepScreenshots)
        if scheduler_patch:
            try:
                store.set_scheduler_settings(scheduler_patch)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if scheduler is not None:
                scheduler.notify()
        if req.skipAgentRunData is not None:
            store.set_skip_agent_run_data(req.skipAgentRunData)
        return get_task_settings()

    @router.get("/tasks/{run_id}")
    async def get_task(run_id: str) -> dict[str, Any]:
        try:
            return _enrich_task_detail(await asyncio.to_thread(store.get_task, run_id))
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
            provider = create_provider_from_profile(runtime, pool=browsers, data_dir=store.data_dir)
            ensure_cloak_engine(workflow, provider.kind, node_manager=node_manager)
            provider.validate()
            pm, pid, pname = _resolve_dispatch_proxy(store, req.proxyMode, req.proxyId)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="流程结构无效，请在编排器检查后再运行。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        run_id = f"run_{uuid.uuid4().hex[:16]}"
        task_record = store.create_task_run(
            run_id=run_id, rule_id=rule["id"], rule_name=rule["name"],
            runtime_id=runtime["id"], runtime_name=runtime["name"], workflow_snapshot=workflow_snapshot,
            queued_request={
                "inputs": req.inputs,
                "headless": req.headless,
                "proxyMode": pm,
                "proxyId": pid,
            },
            proxy_mode=pm,
            proxy_id=pid,
            proxy_name=pname,
        )
        queue.kick()
        return task_record

    @router.post("/tasks/stop-all")
    async def stop_all_active_tasks() -> dict[str, Any]:
        stopped_ids: set[str] = set()
        # 1. Cancel all queued tasks first so they do not claim freed slots.
        while True:
            queued_batch = store.task_page(page=1, page_size=200, status="queued").get("tasks") or []
            if not queued_batch:
                break
            progressed = False
            for item in queued_batch:
                rid = item.get("runId")
                if rid and store.cancel_queued_task(rid):
                    stopped_ids.add(rid)
                    progressed = True
            if not progressed:
                break

        # 2. Request stop on every active running/paused task and wait briefly for cleanup.
        active_tasks: list[asyncio.Task[Any]] = []
        for rid, (_, task) in list(queue._active.items()):  # noqa: SLF001
            if queue.stop(rid):
                stopped_ids.add(rid)
                active_tasks.append(task)
        if active_tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*active_tasks, return_exceptions=True), timeout=3.0)
            except asyncio.TimeoutError:
                pass

        # 3. Clean up any remaining non-queued active rows not tracked by the in-memory pool.
        for status_filter in ("running", "pausing", "paused"):
            remaining = store.task_page(page=1, page_size=200, status=status_filter).get("tasks") or []
            for item in remaining:
                rid = item.get("runId")
                if not rid or queue.stop(rid):
                    if rid:
                        stopped_ids.add(rid)
                    continue
                try:
                    store.finalize_task_run(
                        rid,
                        rule_id=item["ruleId"],
                        status="stopped",
                        duration_ms=0.0,
                        traces=[],
                        datasets={},
                    )
                    stopped_ids.add(rid)
                except Exception:
                    pass
        return {"stoppedCount": len(stopped_ids)}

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
        events.publish("tasks.changed", {"runId": run_id, "action": "delete"})
        return {"deleted": run_id}

    @router.post("/notification-profiles/test-send")
    async def send_test_notification(req: NotificationTestSendRequest) -> dict[str, bool]:
        if node_manager is None:
            raise HTTPException(status_code=503, detail="通知配置服务暂不可用。")
        try:
            values, existing_id = node_manager.prepare_profile_test_values(
                "net.notify", req.values, profile_id=req.profileId, clear_secrets=req.clearSecrets,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="无法读取已保存的通知凭据，请重新配置。") from exc
        if req.profileId is not None and existing_id is None:
            raise HTTPException(status_code=404, detail="所选通知配置已删除。")
        provider = values.get("provider")
        if provider not in ("feishu", "dingtalk", "wecom", "webhook", "smtp", "tuitui"):
            raise HTTPException(status_code=422, detail="不支持此通知通道类型。")
        missing = node_manager.validate_profile_values("net.notify", values)
        if missing:
            raise HTTPException(status_code=422, detail=f"缺少通知配置必填项：{', '.join(missing)}。")
        if provider == "smtp":
            port = str(values["smtpPort"])
            if not port.isascii() or not port.isdigit() or len(port) > 5 or not 1 <= int(port) <= 65535:
                raise HTTPException(status_code=422, detail="SMTP 端口必须是 1 到 65535 之间的整数。")
        elif provider != "tuitui":
            try:
                url = httpx.URL(str(values["webhookUrl"]).strip())
            except httpx.InvalidURL as exc:
                raise HTTPException(status_code=422, detail="Webhook URL 格式无效。") from exc
            if url.scheme not in ("http", "https") or not url.host:
                raise HTTPException(status_code=422, detail="Webhook URL 必须是完整的 HTTP 或 HTTPS 地址。")
        try:
            await send_profile_notification(
                values, "GeeFox 任务失败测试", "这是一条测试通知，用于验证计划任务失败通知。", verify_receipt=True,
            )
        except NotificationReceiptError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            raise HTTPException(status_code=502, detail=f"通知服务返回 HTTP {exc.response.status_code}。") from exc
        except smtplib.SMTPResponseException as exc:
            raise HTTPException(status_code=502, detail=f"邮件服务返回 SMTP {exc.smtp_code}。") from exc
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise HTTPException(status_code=504, detail="发送超时，请检查通知渠道是否已收到消息。") from exc
        except Exception as exc:
            # Remote replies and transport exceptions can contain a signed URL or SMTP credentials.
            raise HTTPException(status_code=502, detail="通知渠道未确认接收，请检查通道地址、凭据和接收设置。") from exc
        return {"ok": True}


    return router

"""Schedule CRUD, preview, manual trigger, and missed-alert routes."""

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
from geefox_actuator.engine.nodes.network_nodes import NotificationReceiptError, send_profile_notification
from geefox_actuator.engine.output_sinks import deliver_to_profile, test_output_target
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.node_packages import validate_output

def build_schedules_router(ctx: DesktopContext) -> APIRouter:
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

    def _prepare_schedule_payload(req: ScheduleUpsertRequest) -> dict[str, Any]:
        notify_ids = None
        if req.failureNotifyProfileIds is not None:
            notify_ids = list(dict.fromkeys(i.strip() for i in req.failureNotifyProfileIds if i.strip()))
            if notify_ids:
                profiles = node_manager.list_masked_profiles("net.notify") if node_manager else []
                available = {p["id"] for p in profiles if p["valid"]}
                if any(profile_id not in available for profile_id in notify_ids):
                    raise HTTPException(status_code=422, detail="所选通知配置已删除或缺少必填项，请重新选择。")
        if req.workflow is not None:
            wf = {**req.workflow, "id": req.ruleId}
            rule = save_workflow(wf, None)
        else:
            try:
                rule = store.get_rule(req.ruleId)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="找不到关联的采集流程。") from exc

        runtime_id = req.runtimeId or None
        if runtime_id is not None:
            try:
                store.get_runtime(runtime_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="所选浏览器运行环境不存在。") from exc

        try:
            pm, pid, _pname = _resolve_dispatch_proxy(store, req.proxyMode, req.proxyId)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            workflow = GFlowWorkflow.model_validate(rule["workflow"])
            for field in workflow.inputs:
                value = req.inputs.get(field.name, field.default)
                if field.required and isinstance(value, str) and not value.strip():
                    value = None
                validate_output(value, field, field.name)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="流程结构无效，请在编排器检查后再配置计划。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            normalized_config = normalize_schedule_config(req.mode, req.config, timezone_name=req.timezone)
            preview = compute_preview_runs(req.mode, normalized_config, timezone_name=req.timezone, count=5)
            next_dt = (
                compute_next_run(req.mode, normalized_config, timezone_name=req.timezone, apply_jitter=True)
                if req.enabled
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if req.enabled and next_dt is None:
            raise HTTPException(status_code=422, detail="计划任务的下一次触发时间已过，请调整时间范围后再启用。")

        summary = preview["summary"]
        name = (req.name or "").strip() or f"{rule['name']} · {summary}"
        if len(name) > 120:
            name = name[:117] + "..."
        return {
            "name": name,
            "rule_id": rule["id"],
            "enabled": req.enabled,
            "status": "active" if req.enabled else "paused",
            "mode": req.mode,
            "config": normalized_config,
            "summary": summary,
            "timezone_name": req.timezone or "local",
            "runtime_id": runtime_id,
            "inputs": req.inputs,
            "headless": req.headless,
            "overlap_policy": req.overlapPolicy,
            "misfire_policy": req.misfirePolicy,
            "misfire_grace_sec": req.misfireGraceSec,
            "next_run_at": _to_utc_iso(next_dt) if next_dt is not None else None,
            "created_by": req.createdBy or "user",
            "failure_notify_profile_ids": notify_ids,
            "proxy_mode": pm,
            "proxy_id": pid,
            "previewRuns": preview["nextRuns"],
        }

    @router.post("/schedules/preview")
    async def preview_schedule(req: SchedulePreviewRequest) -> dict[str, Any]:
        try:
            return compute_preview_runs(req.mode, req.config, timezone_name=req.timezone, count=req.count)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/schedules")
    def list_schedules(
        rule_id: str | None = None,
        status: Literal["all", "active", "paused", "completed", "missed"] | None = None,
        q: str = Query("", max_length=200),
    ) -> dict[str, Any]:
        data = store.list_schedules(rule_id=rule_id, status=status, query=q)
        data["missedSchedules"] = store.list_missed_alerts()
        return data

    @router.get("/schedules/{schedule_id}")
    async def get_schedule(schedule_id: str) -> dict[str, Any]:
        try:
            return store.get_schedule(schedule_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的计划任务。") from exc

    @router.post("/schedules", status_code=201)
    async def create_schedule(req: ScheduleUpsertRequest) -> dict[str, Any]:
        prepared = _prepare_schedule_payload(req)
        preview_runs = prepared.pop("previewRuns")
        created = store.create_schedule(**prepared)
        if scheduler is not None:
            scheduler.notify()
        return {**created, "previewRuns": preview_runs}

    @router.put("/schedules/{schedule_id}")
    async def update_schedule(schedule_id: str, req: ScheduleUpsertRequest) -> dict[str, Any]:
        prepared = _prepare_schedule_payload(req)
        preview_runs = prepared.pop("previewRuns")
        prepared.pop("created_by", None)
        try:
            updated = store.update_schedule(schedule_id, **prepared)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的计划任务。") from exc
        if scheduler is not None:
            scheduler.notify()
        return {**updated, "previewRuns": preview_runs}

    @router.patch("/schedules/{schedule_id}/enabled")
    async def set_schedule_enabled(schedule_id: str, req: ScheduleEnabledRequest) -> dict[str, Any]:
        try:
            current = store.get_schedule(schedule_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的计划任务。") from exc

        if req.enabled:
            try:
                anchor = _parse_dt(current["createdAt"], _resolve_tz(current.get("timezone")))
            except Exception:
                anchor = None
            try:
                next_dt = compute_next_run(
                    current["mode"],
                    current["config"],
                    timezone_name=current.get("timezone") or "local",
                    anchor=anchor,
                    apply_jitter=True,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if next_dt is None:
                raise HTTPException(status_code=422, detail="该计划任务的触发时间已过期，请编辑时间配置后再启用。")
            updated = store.set_schedule_enabled(
                schedule_id,
                True,
                status="active",
                next_run_at=_to_utc_iso(next_dt),
            )
        else:
            updated = store.set_schedule_enabled(
                schedule_id,
                False,
                status="paused",
                next_run_at=None,
            )

        if scheduler is not None:
            scheduler.notify()
        return updated

    @router.post("/schedules/{schedule_id}/run-now", status_code=202)
    async def run_schedule_now(schedule_id: str) -> dict[str, Any]:
        if scheduler is None or not queue.accepting:
            raise HTTPException(status_code=503, detail="任务调度器暂时不可用，请稍后重试。")
        try:
            return await scheduler.trigger_now(schedule_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的计划任务。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/schedules/missed/run", status_code=202)
    async def run_missed_schedules(req: MissedScheduleActionRequest) -> dict[str, Any]:
        if scheduler is None or not queue.accepting:
            raise HTTPException(status_code=503, detail="任务调度器暂时不可用，请稍后重试。")
        alerts = store.list_missed_alerts()
        if req.scheduleIds is not None:
            target_set = set(req.scheduleIds)
            targets = [item for item in alerts if item["scheduleId"] in target_set]
        else:
            targets = alerts

        dispatched: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for item in targets:
            sid = item["scheduleId"]
            try:
                res = await scheduler.trigger_now(sid)
                task = res["task"]
                dispatched.append(
                    {
                        "scheduleId": sid,
                        "scheduleName": item["scheduleName"],
                        "runId": task["runId"],
                    }
                )
            except (KeyError, ValueError, RuntimeError) as exc:
                errors.append({"scheduleId": sid, "error": str(exc)})
        return {
            "dispatched": dispatched,
            "errors": errors,
            "missedSchedules": store.list_missed_alerts(),
        }

    @router.post("/schedules/missed/dismiss")
    async def dismiss_missed_schedules(req: MissedScheduleActionRequest) -> dict[str, Any]:
        dismissed = store.dismiss_missed_alerts(req.scheduleIds)
        return {
            "dismissed": dismissed,
            "missedSchedules": store.list_missed_alerts(),
        }

    @router.delete("/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str) -> dict[str, str]:
        if not store.delete_schedule(schedule_id):
            raise HTTPException(status_code=404, detail="找不到要删除的计划任务。")
        if scheduler is not None:
            scheduler.notify()
        events.publish("schedules.changed", {"scheduleId": schedule_id, "action": "delete"})
        return {"deleted": schedule_id}


    return router

"""Proxy profiles CRUD, batch operations, and egress test routes."""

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

def build_proxies_router(ctx: DesktopContext) -> APIRouter:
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

    @router.get("/proxies")
    def list_proxies(
        enabledOnly: bool = False,
        groupName: str | None = None,
        q: str = Query("", max_length=200),
    ) -> dict[str, Any]:
        return {
            "proxies": store.list_proxies(
                enabled_only=enabledOnly,
                group_name=groupName,
                query=q,
            )
        }

    @router.post("/proxies", status_code=201)
    def create_proxy(req: ProxySaveRequest) -> dict[str, Any]:
        try:
            proxy = store.create_proxy(
                name=req.name,
                protocol=req.protocol,
                host=req.host,
                port=req.port,
                username=req.username,
                password="" if req.clearPassword else (req.password or ""),
                bypass=req.bypass,
                group_name=req.groupName,
                enabled=req.enabled,
                is_default=req.isDefault,
            )
            return {"proxy": proxy, "proxies": store.list_proxies()}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/proxies/import", status_code=201)
    def import_proxies(req: ProxyImportRequest) -> dict[str, Any]:
        try:
            return store.bulk_create_proxies(
                req.text,
                default_protocol=req.defaultProtocol,
                group_name=req.groupName,
                enabled=req.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/proxies/test")
    async def test_proxy_draft(req: ProxyTestRequest) -> dict[str, Any]:
        try:
            if req.rawLine and req.rawLine.strip():
                spec = parse_proxy_url(req.rawLine.strip(), default_protocol=req.protocol)
            else:
                existing_pw = ""
                if req.proxyId:
                    try:
                        saved = await asyncio.to_thread(store.get_proxy, req.proxyId, include_secrets=True)
                        existing_pw = str(saved.get("password") or "")
                    except KeyError as exc:
                        raise HTTPException(status_code=404, detail=f"找不到代理网络 '{req.proxyId}'。") from exc
                pw = "" if req.clearPassword else (req.password if req.password not in (None, "") else existing_pw)
                host = req.host.strip()
                if not host or not (1 <= int(req.port) <= 65535):
                    raise ValueError("请填写有效的代理主机和端口（1–65535）。")
                spec = ProxySpec(
                    protocol=normalize_proxy_protocol(req.protocol),
                    host=host,
                    port=int(req.port),
                    username=req.username.strip(),
                    password=pw,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        result = await test_proxy_egress(spec)
        return {"result": result}

    @router.post("/proxies/test-all")
    async def test_all_proxies() -> dict[str, Any]:
        saved_list = await asyncio.to_thread(store.list_proxies, include_secrets=True)
        sem = asyncio.Semaphore(5)

        async def _probe(item: dict[str, Any]) -> None:
            async with sem:
                res = await test_proxy_egress(ProxySpec.from_dict(item))
                await asyncio.to_thread(store.save_proxy_test_result, item["id"], res)

        await asyncio.gather(*(_probe(item) for item in saved_list), return_exceptions=True)
        return {"proxies": await asyncio.to_thread(store.list_proxies)}

    @router.post("/proxies/batch/enabled")
    def batch_set_proxies_enabled(req: ProxyBatchEnabledRequest) -> dict[str, Any]:
        updated = store.bulk_set_proxies_enabled(req.ids, req.enabled)
        return {"updated": updated, "enabled": req.enabled, "proxies": store.list_proxies()}

    @router.post("/proxies/batch/delete")
    def batch_delete_proxies(req: ProxyBatchIdsRequest) -> dict[str, Any]:
        deleted = store.bulk_delete_proxies(req.ids)
        return {"deleted": deleted, "proxies": store.list_proxies()}

    @router.post("/proxies/batch/test")
    async def batch_test_proxies(req: ProxyBatchIdsRequest) -> dict[str, Any]:
        id_set = {str(pid).strip() for pid in req.ids if str(pid).strip()}
        profiles = await asyncio.to_thread(store.list_proxies, include_secrets=True)
        saved_list = [p for p in profiles if p["id"] in id_set]
        sem = asyncio.Semaphore(5)
        ok_count = 0
        failed_count = 0

        async def _probe(item: dict[str, Any]) -> None:
            nonlocal ok_count, failed_count
            async with sem:
                try:
                    res = await test_proxy_egress(ProxySpec.from_dict(item))
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
                await asyncio.to_thread(store.save_proxy_test_result, item["id"], res)
                if res.get("ok"):
                    ok_count += 1
                else:
                    failed_count += 1

        await asyncio.gather(*(_probe(item) for item in saved_list), return_exceptions=True)
        return {
            "tested": len(saved_list),
            "okCount": ok_count,
            "failedCount": failed_count,
            "proxies": await asyncio.to_thread(store.list_proxies),
        }

    @router.put("/proxies/{proxy_id}")
    def update_proxy(proxy_id: str, req: ProxyUpdateRequest) -> dict[str, Any]:
        try:
            proxy = store.update_proxy(
                proxy_id,
                name=req.name,
                protocol=req.protocol,
                host=req.host,
                port=req.port,
                username=req.username,
                password=req.password,
                clear_password=req.clearPassword,
                bypass=req.bypass,
                group_name=req.groupName,
                enabled=req.enabled,
                is_default=req.isDefault,
            )
            return {"proxy": proxy, "proxies": store.list_proxies()}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"找不到代理网络 '{proxy_id}'。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/proxies/{proxy_id}")
    def delete_proxy(proxy_id: str) -> dict[str, Any]:
        if not store.delete_proxy(proxy_id):
            raise HTTPException(status_code=404, detail=f"找不到代理网络 '{proxy_id}'。")
        return {"deleted": True, "id": proxy_id, "proxies": store.list_proxies()}

    @router.post("/proxies/{proxy_id}/default")
    def set_default_proxy(proxy_id: str) -> dict[str, Any]:
        try:
            proxies = store.set_default_proxy(proxy_id)
            return {"proxies": proxies}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"找不到代理网络 '{proxy_id}'。") from exc

    @router.post("/proxies/{proxy_id}/test")
    async def test_saved_proxy(proxy_id: str) -> dict[str, Any]:
        try:
            saved = await asyncio.to_thread(store.get_proxy, proxy_id, include_secrets=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"找不到代理网络 '{proxy_id}'。") from exc
        result = await test_proxy_egress(ProxySpec.from_dict(saved))
        updated = await asyncio.to_thread(store.save_proxy_test_result, proxy_id, result)
        return {"proxy": updated, "result": result}

    return router

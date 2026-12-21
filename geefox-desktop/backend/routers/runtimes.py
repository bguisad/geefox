"""Runtime profile, browser extension bridge, GeoIP, updater, and shutdown routes."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime
from hmac import compare_digest
import io
import json
import os
from pathlib import Path
import smtplib
import subprocess
import sys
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

def build_runtimes_router(ctx: DesktopContext) -> APIRouter:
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

    @router.get("/runtimes")
    def list_runtimes() -> dict[str, Any]:
        store.refresh_browser_installations()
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
            return await store.probe_runtime(
                runtime_id,
                live_launch=bool(req and req.liveLaunch),
                pool=browsers,
                extension_hub=ext_hub,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的运行环境。") from exc

    @router.post("/runtimes/probe-all")
    async def probe_all_runtimes(req: RuntimeProbeRequest | None = None) -> dict[str, Any]:
        live_launch = True if req is None else bool(req.liveLaunch)
        await asyncio.to_thread(store.refresh_browser_installations)
        runtimes = store.list_runtimes()

        async def _probe_one(rt: dict[str, Any]) -> None:
            use_live = live_launch
            if rt.get("kind") == "extension-bridge" and use_live:
                ext_cfg = rt.get("extensionConfig") if isinstance(rt.get("extensionConfig"), dict) else {}
                if ext_hub.pick_client(str(ext_cfg.get("targetBrowser") or "auto")) is None:
                    use_live = False
            await store.probe_runtime(rt["id"], live_launch=use_live, pool=browsers, extension_hub=ext_hub)

        await asyncio.gather(*(_probe_one(rt) for rt in runtimes))
        return {"runtimes": store.list_runtimes()}

    @router.websocket("/ws/extension")
    async def extension_bridge_ws(websocket: WebSocket) -> None:
        await ext_hub.handle_websocket(websocket)

    @router.get("/extension/wake", response_class=HTMLResponse)
    async def extension_wake_page(
        request: Request,
        token: str = "",
        runtimeId: str = "rt_extension_bridge",
        lang: str = "",
    ) -> HTMLResponse:
        if request.url.port:
            ext_hub.set_listen_port(request.url.port)
        port = request.url.port or ext_hub.listen_port or 8765
        effective_lang = _resolve_wake_lang(lang, request.headers.get("accept-language"))
        return HTMLResponse(
            ext_hub.render_wake_html(
                wake_token=token,
                port=port,
                runtime_id=runtimeId or "rt_extension_bridge",
                lang=effective_lang,
            )
        )

    @router.get("/extension/status")
    async def extension_bridge_status(request: Request) -> dict[str, Any]:
        if ext_hub.listen_port is None and request.url.port:
            ext_hub.set_listen_port(request.url.port)
        return ext_hub.status_snapshot()

    @router.post("/extension/pair")
    async def pair_extension(request: Request, req: ExtensionPairRequest | None = None) -> dict[str, Any]:
        if ext_hub.listen_port is None and request.url.port:
            ext_hub.set_listen_port(request.url.port)
        rt_id = req.runtimeId if req and req.runtimeId else "rt_extension_bridge"
        rt_cfg: dict[str, Any] = {}
        exe_path = ""
        try:
            rt = store.get_runtime(rt_id)
            if isinstance(rt.get("extensionConfig"), dict):
                rt_cfg = rt["extensionConfig"]
            exe_path = str(rt.get("executablePath") or "").strip()
        except KeyError:
            pass
        target_browser = req.targetBrowser if (req and req.targetBrowser is not None) else str(rt_cfg.get("targetBrowser") or "auto")
        profile_dir = req.profileDirectory if (req and req.profileDirectory is not None) else str(rt_cfg.get("profileDirectory") or "")
        executable = req.executablePath if (req and req.executablePath is not None) else (exe_path or None)
        try:
            return await ext_hub.trigger_one_click_pair(
                target_browser=target_browser,
                profile_directory=profile_dir,
                executable_path=executable,
                runtime_id=rt_id,
                port_override=ext_hub.listen_port or request.url.port,
                lang=req.lang if req else None,
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/extension/open-folder")
    async def open_extension_folder() -> dict[str, Any]:
        try:
            target = ext_hub.prepare_extension_dir()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"打开扩展目录失败: {exc}") from exc
        if not target.is_dir():
            raise HTTPException(status_code=404, detail="找不到内置扩展目录。")
        try:
            if sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(str(target))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"打开扩展目录失败: {exc}") from exc
        return {"ok": True, "path": str(target)}

    @router.post("/extension/disconnect")
    async def disconnect_extension_tabs(req: ExtensionDisconnectRequest | None = None) -> dict[str, Any]:
        await ext_hub.disconnect_all(close_owned=bool(req and req.closeOwned))
        return {"ok": True}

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

    @router.post("/runtimes/{runtime_id}/reset-seed")
    async def reset_runtime_persistent_seed(runtime_id: str) -> dict[str, Any]:
        if runtime_id != "rt_cloakbrowser":
            raise HTTPException(status_code=400, detail="仅 CloakBrowser 支持持久设备指纹种子管理。")
        rt = store.get_runtime(runtime_id)
        udd = str(rt.get("userDataDir") or "").strip()
        if not udd:
            raise HTTPException(status_code=422, detail="请先配置 CloakBrowser 的浏览器数据目录。")
        seed = await asyncio.to_thread(reset_profile_seed, Path(udd).expanduser())
        return {"seed": seed, "runtime": store.get_runtime(runtime_id)}

    @router.get("/geoip/status")
    async def get_geoip_status() -> dict[str, Any]:
        return geoip_mgr.snapshot()

    @router.post("/geoip/download")
    async def start_geoip_download() -> dict[str, Any]:
        return geoip_mgr.start_download()

    @router.delete("/geoip/download")
    async def cancel_geoip_download() -> dict[str, Any]:
        return geoip_mgr.cancel()

    @router.delete("/geoip/database")
    async def delete_geoip_database() -> dict[str, Any]:
        try:
            return geoip_mgr.delete()
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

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

    # ── Storage Engine & Connector Profiles ──────────────────────────────────

    async def _updater_payload(state: dict[str, Any], include_active_tasks: bool) -> dict[str, Any]:
        if not include_active_tasks:
            return state
        return {**state, "activeTaskCount": await asyncio.to_thread(store.active_task_count)}

    @router.get("/updater/state")
    async def get_updater_state(includeActiveTasks: bool = True) -> dict[str, Any]:
        return await _updater_payload(updater.snapshot(), includeActiveTasks)

    @router.post("/updater/check")
    async def check_for_updates(req: UpdaterCheckRequest, includeActiveTasks: bool = True) -> dict[str, Any]:
        state = await updater.check_for_updates(
            current_version=req.currentVersion,
            target_key=req.targetKey,
            network_mode=req.networkMode,
            source=req.source,
        )
        return await _updater_payload(state, includeActiveTasks)

    @router.post("/updater/download")
    async def download_update(req: UpdaterDownloadRequest | None = None, includeActiveTasks: bool = True) -> dict[str, Any]:
        try:
            state = await updater.start_download(network_mode=req.networkMode if req else None)
            return await _updater_payload(state, includeActiveTasks)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/updater/cancel")
    async def cancel_update_download(includeActiveTasks: bool = True) -> dict[str, Any]:
        return await _updater_payload(await updater.cancel_download(), includeActiveTasks)

    @router.post("/updater/cleanup")
    async def cleanup_old_updates(req: UpdaterCleanupRequest) -> dict[str, Any]:
        return await asyncio.to_thread(updater.cleanup_old_updates, req.currentVersion)


    return router

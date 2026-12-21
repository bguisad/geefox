"""Shared runtime context and helpers passed to Desktop API routers."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from geefox_actuator.browser.geoip import GeoIpDbManager
from geefox_actuator.engine.output_sinks import OutputEmitContext
from geefox_actuator.models.ir import GFlowWorkflow

from backend.cloakbrowser_installer import CloakBrowserInstaller
from backend.events import DesktopEventBus
from backend.extension_bridge import ExtensionBridgeHub
from backend.runtime_providers import DesktopBrowserPool
from backend.scheduler import DesktopScheduler
from backend.store import DesktopStore
from backend.task_queue import DesktopTaskQueue
from backend.updater import DesktopUpdaterService

_ILLEGAL_XLSX_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ILLEGAL_SHEET_TITLE_RE = re.compile(r"[\[\]:*?/\\]")


def sanitize_excel_sheet_title(raw_name: str, used_lower: set[str]) -> str:
    cleaned = _ILLEGAL_XLSX_RE.sub("", str(raw_name or ""))
    cleaned = _ILLEGAL_SHEET_TITLE_RE.sub("_", cleaned).strip(" '")
    base = (cleaned or "数据表")[:31].rstrip(" '") or "数据表"
    candidate = base
    idx = 2
    while candidate.lower() in used_lower:
        suffix = f"_{idx}"
        prefix = base[: max(1, 31 - len(suffix))].rstrip(" '") or "sheet"
        candidate = f"{prefix}{suffix}"
        idx += 1
    used_lower.add(candidate.lower())
    return candidate


def build_tabular_columns(rows: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    payload_cols: list[str] = []
    seen_cols: set[str] = set()
    has_scalar = False
    for r in rows:
        p = r.get("payload")
        if isinstance(p, dict):
            for k in p.keys():
                ks = str(k)
                if ks not in seen_cols:
                    seen_cols.add(ks)
                    payload_cols.append(ks)
        else:
            has_scalar = True
    if has_scalar and "value" not in seen_cols:
        payload_cols.append("value")
        seen_cols.add("value")
    meta_cols = [c for c in ("_dataset", "_ruleName", "_runId", "_emittedAt") if c not in seen_cols]
    return payload_cols, meta_cols


def make_emit_context(
    store: DesktopStore,
    *,
    run_id: str | None,
    rule_id: str,
    rule_name: str,
    schedule_id: str | None = None,
    trigger_source: str = "manual",
) -> OutputEmitContext:
    return OutputEmitContext(
        run_id=run_id,
        rule_id=rule_id,
        rule_name=rule_name,
        schedule_id=schedule_id,
        trigger_source=trigger_source,
        persist_records=store.insert_emitted_records,
        attach_cache_refs=store.attach_emitted_record_cache_refs,
        resolve_target=store.resolve_output_target,
        storage_summary=lambda: store.storage_status()["activeSummary"],
    )


def resolve_dispatch_proxy(
    store: DesktopStore,
    proxy_mode: str | None,
    proxy_id: str | None,
) -> tuple[str, str | None, str | None]:
    pm = str(proxy_mode or "inherit").strip().lower()
    if pm not in ("inherit", "default", "profile", "direct"):
        raise ValueError("代理策略无效。")
    if pm == "direct":
        return "direct", None, "强制直连"
    if pm == "default":
        prof = store.resolve_proxy("__default__")
        if not prof:
            raise ValueError("当前未设置默认代理，或默认代理已被停用。")
        return "default", None, f"默认 · {prof['name']}"
    if pm == "profile":
        pid = str(proxy_id or "").strip()
        if not pid:
            raise ValueError("请选择具体代理网络配置。")
        prof = store.resolve_proxy(pid)
        if not prof:
            raise ValueError("所选代理网络不存在或已被停用。")
        return "profile", prof["id"], prof["name"]
    return "inherit", None, None


@dataclass
class DesktopContext:
    store: DesktopStore
    queue: DesktopTaskQueue
    browsers: DesktopBrowserPool
    installer: CloakBrowserInstaller
    scheduler: DesktopScheduler | None
    node_manager: Any
    updater: DesktopUpdaterService
    geoip_mgr: GeoIpDbManager
    ext_hub: ExtensionBridgeHub
    events: DesktopEventBus

    def enrich_task_page(self, page_data: dict[str, Any]) -> dict[str, Any]:
        pending = self.queue.pending_checkpoints()
        for item in page_data.get("tasks", ()):
            active = item.get("status") in ("queued", "running", "pausing", "paused")
            live = self.queue.live_summary(item["runId"]) if active else None
            item["sessionId"] = live["sessionId"] if live else None
            item["activeCheckpoint"] = live["activeCheckpoint"] if live else None
        stats = dict(page_data.get("stats") or {})
        stats["waitingHuman"] = len(pending)
        page_data["stats"] = stats
        page_data["pendingCheckpoints"] = pending
        return page_data

    def enrich_task_detail(self, detail: dict[str, Any]) -> dict[str, Any]:
        active = detail.get("status") in ("queued", "running", "pausing", "paused")
        live = self.queue.live_detail(detail["runId"]) if active else None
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
            detail["totalRows"] = sum(
                len(rows) for rows in live["datasets"].values() if isinstance(rows, list)
            )
        return detail

    def save_workflow(
        self,
        workflow: dict[str, Any],
        runtime_id: str | None,
        *,
        source: str = "manual",
        note: str = "",
        group_name: str | None = None,
        tags: list[str] | None = None,
        create_version: bool = True,
    ) -> dict[str, Any]:
        try:
            normalized = GFlowWorkflow.model_validate(workflow).model_dump(mode="json")
            if normalized["version"] != "1.0":
                raise HTTPException(status_code=422, detail="流程文件需要使用 GeeFox 1.0 格式。")
            for key in ("id", "name"):
                if key not in workflow:
                    normalized.pop(key)
            saved = self.store.save_rule(
                normalized,
                runtime_id=runtime_id,
                source=source,
                note=note,
                group_name=group_name,
                tags=tags,
                create_version=create_version,
            )
            self.events.publish("rules.changed", {"ruleId": saved["id"], "action": "save"})
            return saved
        except ValidationError as exc:
            first = exc.errors(include_input=False)[0]
            field = ".".join(map(str, first["loc"]))
            raise HTTPException(status_code=422, detail=f"流程文件的数据格式不正确（{field}）。") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="所选浏览器运行环境不存在。") from exc

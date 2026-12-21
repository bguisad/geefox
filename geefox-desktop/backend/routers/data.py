"""Storage engine, output targets, and Data Center records routes."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime
import io
import json
import os
import re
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
    _ILLEGAL_XLSX_RE,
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

def build_data_router(ctx: DesktopContext) -> APIRouter:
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

    @router.get("/storage")
    def get_storage_status() -> dict[str, Any]:
        return store.storage_status()

    @router.post("/storage/test")
    async def test_storage_connection(req: StorageConfigRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                DatabaseAdapter.test_connection,
                req.model_dump(exclude={"migrateData"}),
                store.data_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/storage")
    async def update_storage_engine(req: StorageConfigRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                store.reconfigure_storage,
                req.model_dump(exclude={"migrateData"}),
                migrate_data=req.migrateData,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/output-targets")
    async def list_output_targets(kind: str | None = Query(default=None)) -> dict[str, Any]:
        return {"targets": store.list_output_targets(kind=kind)}

    @router.post("/output-targets", status_code=201)
    async def create_output_target(req: OutputTargetSaveRequest) -> dict[str, Any]:
        try:
            target = store.create_output_target(
                name=req.name,
                kind=req.kind,
                config=req.config,
                is_default=req.isDefault,
            )
            return {"target": target}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/output-targets/{target_id}")
    async def update_output_target(target_id: str, req: OutputTargetUpdateRequest) -> dict[str, Any]:
        try:
            target = store.update_output_target(
                target_id,
                name=req.name,
                config=req.config,
                is_default=req.isDefault,
            )
            return {"target": target}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/output-targets/{target_id}")
    async def delete_output_target(target_id: str) -> dict[str, Any]:
        if not store.delete_output_target(target_id):
            raise HTTPException(status_code=404, detail=f"未找到输出连接器 '{target_id}'。")
        return {"deleted": True, "id": target_id}

    @router.post("/output-targets/test")
    async def test_output_target_profile(req: OutputTargetTestRequest) -> dict[str, Any]:
        try:
            existing_cfg: dict[str, Any] | None = None
            if req.targetId:
                saved = store.get_output_target(req.targetId, include_secrets=True)
                if saved["kind"] != req.kind:
                    raise ValueError("连接器类型与已保存配置不一致。")
                existing_cfg = saved["config"]
            cfg = store._normalize_output_target_config(req.kind, req.config, existing=existing_cfg)
            return await test_output_target(req.kind, cfg)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Data Center ──────────────────────────────────────────────────────────

    @router.get("/data/records")
    async def list_data_records(
        query: str = Query(default=""),
        ruleId: str | None = Query(default=None),
        datasetName: str | None = Query(default=None),
        runId: str | None = Query(default=None),
        triggerSource: str | None = Query(default=None),
        sourceGroup: DataSourceGroup | None = Query(default=None),
        hasDeliveryError: bool | None = Query(default=None),
        dateFrom: str | None = Query(default=None),
        dateTo: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return store.query_emitted_records(
            query=query,
            rule_id=ruleId,
            dataset_name=datasetName,
            run_id=runId,
            trigger_source=triggerSource,
            source_group=sourceGroup,
            has_delivery_error=hasDeliveryError,
            date_from=dateFrom,
            date_to=dateTo,
            limit=limit,
            offset=offset,
        )

    @router.get("/data/records/{record_id}")
    async def get_data_record(record_id: str) -> dict[str, Any]:
        try:
            return {"record": store.get_emitted_record(record_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/data/records/export")
    async def export_data_records(req: DataRecordsExportRequest) -> Response:
        records = store.select_emitted_records(
            record_ids=req.ids,
            query=req.query,
            rule_id=req.ruleId,
            dataset_name=req.datasetName,
            run_id=req.runId,
            trigger_source=req.triggerSource,
            source_group=req.sourceGroup,
            has_delivery_error=req.hasDeliveryError,
            date_from=req.dateFrom,
            date_to=req.dateTo,
        )
        if not records:
            raise HTTPException(status_code=400, detail="没有可导出的采集数据。")

        ext = req.format
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ds_part = re.sub(r"[^a-zA-Z0-9_-]+", "_", (req.datasetName or "geefox_data"))[:32].strip("_") or "geefox_data"
        ascii_filename = f"{ds_part}_{stamp}.{ext}"
        utf8_filename = f"{(req.datasetName or 'geefox_data')}_{stamp}.{ext}".replace("/", "_").replace("\\", "_")

        if ext in ("json", "jsonl"):
            export_items = [
                {
                    "id": r["id"],
                    "ruleId": r["ruleId"],
                    "ruleName": r["ruleName"],
                    "datasetName": r["datasetName"],
                    "runId": r["runId"],
                    "triggerSource": r["triggerSource"],
                    "sourceGroup": r["sourceGroup"],
                    "emittedAt": r["emittedAt"],
                    "payload": r["payload"],
                }
                for r in records
            ]
            if ext == "jsonl":
                content = "\n".join(json.dumps(item, ensure_ascii=False, default=str) for item in export_items).encode("utf-8")
                mime = "application/x-ndjson; charset=utf-8"
            else:
                content = json.dumps(export_items, ensure_ascii=False, indent=2, default=str).encode("utf-8")
                mime = "application/json; charset=utf-8"
        else:
            def _cell_str(v: Any) -> str:
                if v is None:
                    return ""
                if isinstance(v, (dict, list)):
                    raw_s = json.dumps(v, ensure_ascii=False, default=str)
                else:
                    raw_s = str(v)
                return _ILLEGAL_XLSX_RE.sub("", raw_s)

            if ext == "csv":
                payload_cols, meta_cols = _build_tabular_columns(records)
                headers = [*payload_cols, *meta_cols]
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=headers)
                writer.writeheader()
                for r in records:
                    p = r.get("payload")
                    row_dict: dict[str, Any] = {}
                    if isinstance(p, dict):
                        for c in payload_cols:
                            if c == "value" and c not in p:
                                row_dict[c] = ""
                            else:
                                v = p.get(c)
                                row_dict[c] = json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v
                    else:
                        row_dict["value"] = json.dumps(p, ensure_ascii=False, default=str) if isinstance(p, (dict, list)) else p
                    if "_dataset" in meta_cols:
                        row_dict["_dataset"] = r["datasetName"]
                    if "_ruleName" in meta_cols:
                        row_dict["_ruleName"] = r["ruleName"]
                    if "_runId" in meta_cols:
                        row_dict["_runId"] = r["runId"]
                    if "_emittedAt" in meta_cols:
                        row_dict["_emittedAt"] = r["emittedAt"]
                    writer.writerow(row_dict)
                content = buf.getvalue().encode("utf-8-sig")
                mime = "text/csv; charset=utf-8"
            else:
                from openpyxl import Workbook

                grouped: dict[str, list[dict[str, Any]]] = {}
                for r in records:
                    ds_key = str(r.get("datasetName") or "").strip() or "default"
                    grouped.setdefault(ds_key, []).append(r)

                wb = Workbook(write_only=True)
                used_titles: set[str] = set()
                for ds_name, group_rows in grouped.items():
                    group_payload_cols, group_meta_cols = _build_tabular_columns(group_rows)
                    group_headers = [*group_payload_cols, *group_meta_cols]
                    ws = wb.create_sheet(title=_sanitize_excel_sheet_title(ds_name, used_titles))
                    ws.append([_ILLEGAL_XLSX_RE.sub("", h) for h in group_headers])
                    for r in group_rows:
                        p = r.get("payload")
                        vals: list[Any] = []
                        for c in group_payload_cols:
                            if isinstance(p, dict):
                                v = p.get(c)
                            elif c == "value":
                                v = p
                            else:
                                v = None
                            if v is None or isinstance(v, (int, float, bool)):
                                vals.append(v)
                            else:
                                vals.append(_cell_str(v))
                        for mc in group_meta_cols:
                            if mc == "_dataset":
                                vals.append(_cell_str(r["datasetName"]))
                            elif mc == "_ruleName":
                                vals.append(_cell_str(r["ruleName"]))
                            elif mc == "_runId":
                                vals.append(_cell_str(r["runId"]))
                            elif mc == "_emittedAt":
                                vals.append(_cell_str(r["emittedAt"]))
                        ws.append(vals)
                out_buf = io.BytesIO()
                wb.save(out_buf)
                content = out_buf.getvalue()
                mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                sheet_count = len(grouped)

        resp_headers = {
            "Content-Disposition": f'attachment; filename="{ascii_filename}"; filename*=UTF-8\'\'{quote(utf8_filename)}',
            "X-Export-Count": str(len(records)),
        }
        if ext == "xlsx":
            resp_headers["X-Export-Sheets"] = str(sheet_count)

        return Response(
            content=content,
            media_type=mime,
            headers=resp_headers,
        )

    @router.post("/data/records/delete")
    async def delete_data_records(req: DataRecordsDeleteRequest) -> dict[str, Any]:
        max_snapshot = 50000
        records = store.select_emitted_records(
            record_ids=req.ids,
            query=req.query,
            rule_id=req.ruleId,
            dataset_name=req.datasetName,
            run_id=req.runId,
            trigger_source=req.triggerSource,
            source_group=req.sourceGroup,
            has_delivery_error=req.hasDeliveryError,
            date_from=req.dateFrom,
            date_to=req.dateTo,
            max_rows=max_snapshot,
        )
        if not records:
            return {
                "deleted": 0,
                "cacheDeleted": 0,
                "cacheAttempted": 0,
                "cacheErrors": [],
                "stats": store.query_emitted_records(limit=1)["stats"],
            }

        if req.ids is None and len(records) >= max_snapshot:
            deleted = store.delete_emitted_records(
                query=req.query,
                rule_id=req.ruleId,
                dataset_name=req.datasetName,
                run_id=req.runId,
                trigger_source=req.triggerSource,
                source_group=req.sourceGroup,
                has_delivery_error=req.hasDeliveryError,
                date_from=req.dateFrom,
                date_to=req.dateTo,
            )
        else:
            deleted = store.delete_emitted_records(record_ids=[str(r["id"]) for r in records])

        cache_res: dict[str, Any] = {"attempted": 0, "deleted": 0, "errors": []}
        if req.deleteCache and node_manager is not None:
            all_refs: list[dict[str, Any]] = []
            rules_cache: dict[str, dict[str, Any] | None] = {}
            for rec in records:
                stored_refs = rec.get("cacheRefs") or []
                if stored_refs:
                    all_refs.extend(stored_refs)
                    continue
                rid = str(rec.get("ruleId") or "").strip()
                if not rid:
                    continue
                if rid not in rules_cache:
                    try:
                        rules_cache[rid] = store.get_rule(rid)
                    except KeyError:
                        rules_cache[rid] = None
                rule_rec = rules_cache[rid]
                wf = (rule_rec or {}).get("workflow") if isinstance(rule_rec, dict) else None
                if isinstance(wf, dict):
                    all_refs.extend(derive_cache_refs_from_workflow(wf, rec.get("payload"), node_manager))
            if all_refs:
                cache_res = await delete_cache_refs(node_manager, all_refs)

        return {
            "deleted": deleted,
            "cacheDeleted": int(cache_res.get("deleted") or 0),
            "cacheAttempted": int(cache_res.get("attempted") or 0),
            "cacheErrors": list(cache_res.get("errors") or []),
            "stats": store.query_emitted_records(limit=1)["stats"],
        }

    @router.post("/data/records/redeliver")
    async def redeliver_data_records(req: DataRecordsRedeliverRequest) -> dict[str, Any]:
        try:
            profile = store.get_output_target(req.targetId, include_secrets=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        records = store.select_emitted_records(
            record_ids=req.ids,
            query=req.query,
            rule_id=req.ruleId,
            dataset_name=req.datasetName,
            run_id=req.runId,
            trigger_source=req.triggerSource,
            source_group=req.sourceGroup,
            has_delivery_error=req.hasDeliveryError,
            date_from=req.dateFrom,
            date_to=req.dateTo,
            max_rows=5000,
        )
        if not records:
            raise HTTPException(status_code=400, detail="没有符合条件的待补推数据。")

        groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
        for rec in records:
            key = (
                str(rec["ruleId"]),
                str(rec["ruleName"]),
                str(rec["datasetName"]),
                str(rec["runId"]),
                str(rec["nodeId"]),
            )
            groups.setdefault(key, []).append(rec)

        succeeded = 0
        failed = 0
        summary_receipts: list[dict[str, Any]] = []
        for (rule_id, rule_name, dataset_name, run_id, node_id), grp in groups.items():
            ctx = _make_emit_context(
                store,
                run_id=run_id,
                rule_id=rule_id,
                rule_name=rule_name,
                schedule_id=grp[0].get("scheduleId"),
                trigger_source=grp[0].get("triggerSource") or "manual",
            )
            deliver_fn = getattr(sys.modules.get("backend.server"), "deliver_to_profile", deliver_to_profile)
            receipt = await deliver_fn(
                profile,
                [item["payload"] for item in grp],
                context=ctx,
                run_id=run_id,
                dataset_name=dataset_name,
                node_id=node_id,
                overrides=req.overrides,
                delivery_mode=req.deliveryMode,
                wrap_envelope=req.wrapEnvelope,
            )
            summary_receipts.append(receipt)
            is_ok = receipt.get("status") == "ok"
            if is_ok:
                succeeded += len(grp)
            else:
                failed += len(grp)
            per_rec_receipt = {
                **receipt,
                "count": 1 if is_ok else 0,
                "redelivery": True,
            }
            for item in grp:
                store.append_record_delivery(item["id"], per_rec_receipt)

        return {
            "attempted": len(records),
            "succeeded": succeeded,
            "failed": failed,
            "receipts": summary_receipts,
        }

    # ── Proxy Network Profiles ────────────────────────────────────────────────


    return router

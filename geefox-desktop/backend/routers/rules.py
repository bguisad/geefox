"""Rules, metadata batch operations, version history, and agent-threads routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from backend.context import DesktopContext
from backend.schemas import (
    AgentThreadSaveRequest,
    RuleBatchDeleteRequest,
    RuleBatchMetaRequest,
    RuleMetaUpdateRequest,
    RuleSaveRequest,
)


def build_rules_router(ctx: DesktopContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    @router.get("/rules")
    async def list_rules(summary: bool = Query(False)) -> dict[str, Any]:
        return {"rules": store.list_rules(include_workflow=not summary)}

    @router.get("/rules/{rule_id}")
    async def get_rule(rule_id: str) -> dict[str, Any]:
        try:
            return store.get_rule(rule_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程。") from exc

    @router.post("/rules")
    async def create_or_save_rule(req: RuleSaveRequest) -> dict[str, Any]:
        return ctx.save_workflow(
            req.workflow,
            req.runtimeId,
            source=req.source,
            note=req.note,
            group_name=req.groupName,
            tags=req.tags,
            create_version=req.createVersion,
        )

    @router.put("/rules/{rule_id}")
    async def update_rule(rule_id: str, req: RuleSaveRequest) -> dict[str, Any]:
        wf = {**req.workflow, "id": rule_id}
        return ctx.save_workflow(
            wf,
            req.runtimeId,
            source=req.source,
            note=req.note,
            group_name=req.groupName,
            tags=req.tags,
            create_version=req.createVersion,
        )

    @router.patch("/rules/{rule_id}/meta")
    async def update_rule_meta(rule_id: str, req: RuleMetaUpdateRequest) -> dict[str, Any]:
        try:
            saved = store.update_rule_meta(rule_id, group_name=req.groupName, tags=req.tags)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程。") from exc
        ctx.events.publish("rules.changed", {"ruleId": rule_id, "action": "meta"})
        return saved

    @router.post("/rules/batch/meta")
    async def batch_update_rules_meta(req: RuleBatchMetaRequest) -> dict[str, Any]:
        updated = store.batch_update_rules_meta(
            req.ruleIds,
            group_name=req.groupName,
            set_tags=req.setTags,
            add_tags=req.addTags,
            remove_tags=req.removeTags,
        )
        ctx.events.publish("rules.changed", {"action": "batch_meta", "count": updated})
        return {"updated": updated}

    @router.post("/rules/batch/delete")
    async def batch_delete_rules(req: RuleBatchDeleteRequest) -> dict[str, Any]:
        deleted = store.batch_delete_rules(req.ruleIds)
        ctx.events.publish("rules.changed", {"action": "batch_delete", "count": deleted})
        ctx.events.publish("schedules.changed", {"action": "rules_deleted"})
        return {"deleted": deleted}

    @router.get("/rules/{rule_id}/versions")
    async def list_rule_versions(rule_id: str) -> dict[str, Any]:
        try:
            return {"versions": store.list_rule_versions(rule_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程。") from exc

    @router.get("/rules/{rule_id}/versions/{version_id}")
    async def get_rule_version(rule_id: str, version_id: str) -> dict[str, Any]:
        try:
            return store.get_rule_version(rule_id, version_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程版本。") from exc

    @router.post("/rules/{rule_id}/versions/{version_id}/rollback")
    async def rollback_rule_version(rule_id: str, version_id: str) -> dict[str, Any]:
        try:
            saved = store.rollback_rule_version(rule_id, version_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到指定的流程或版本。") from exc
        ctx.events.publish("rules.changed", {"ruleId": rule_id, "action": "rollback"})
        return saved

    @router.delete("/rules/{rule_id}")
    async def delete_rule(rule_id: str) -> dict[str, Any]:
        if not store.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="找不到要删除的流程。")
        ctx.events.publish("rules.changed", {"ruleId": rule_id, "action": "delete"})
        ctx.events.publish("schedules.changed", {"action": "rule_deleted", "ruleId": rule_id})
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

    return router

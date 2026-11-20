"""Bridge Agent tool calls to the connected browser's workflow library."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from uuid import uuid4


_WORKSPACE_ACTIONS = {
    "workspace_list_workflows": ("list", "List saved workflows in this workbench with their IDs, titles, node counts and active ID.", []),
    "workspace_create_workflow": ("create", "Create, save, and open a separate workflow with a fresh ID. Keeps existing workflows intact.", []),
    "workspace_open_workflow": ("open", "Open a saved workflow by its exact ID. Save any current edits before switching.", ["workflowId"]),
    "workspace_rename_workflow": ("rename", "Rename a workflow by its exact ID without switching canvases.", ["workflowId", "name"]),
    "workspace_delete_workflow": ("delete", "Delete exactly one workflow by ID. Use only for an explicit deletion requested by the current user; resolve ambiguous titles first.", ["workflowId"]),
}
_WORKFLOW_PARAMETERS = {
    "workflowId": {"type": "string", "description": "Exact ID from the workflow list or shown active workflow ID."},
    "name": {"type": "string", "description": "Human-readable workflow title."},
}
WORKSPACE_TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object",
            "properties": {key: _WORKFLOW_PARAMETERS[key] for key in (["name"] if action == "create" else required)},
            "required": required,
            "additionalProperties": False,
        },
    }}
    for name, (action, description, required) in _WORKSPACE_ACTIONS.items()
]
WORKSPACE_TOOL_NAMES = set(_WORKSPACE_ACTIONS)
CREATE_WORKFLOW_TOOL = "workspace_create_workflow"

_NEW_WORKFLOW_REQUEST = re.compile(
    r"^\s*(?:(?:请|麻烦|帮我|给我|替我)\s*)*(?:新建|创建|新增)\s*"
    r"(?:(?:一|1)\s*[个条]\s*)?(?:新(?:的)?\s*)?(?:工作|采集|爬虫)?流程"
    r"(?=\s|$|[，。；：、,.!:;]|然后|并|叫|名为|名称)"
    r"|^\s*(?:please\s+)?(?:create|start|make)\s+(?:a\s+)?new\s+(?:workflow|flow)\b",
    re.IGNORECASE,
)


def requests_new_workflow(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    match = _NEW_WORKFLOW_REQUEST.match(text)
    return bool(match and not text[match.end():].lstrip().startswith(("还是", "是否", "吗", "？", "?")))


def requests_deletion(text: Any) -> bool:
    return isinstance(text, str) and bool(re.search(r"删|移除|\b(?:delet(?:e|ing)|remove|discard|trash)\b", text, re.IGNORECASE))


def workflow_operation(name: str, args: dict[str, Any]) -> dict[str, Any]:
    action, _, required = _WORKSPACE_ACTIONS[name]
    fields = {}
    for key in (["name"] if action == "create" else required):
        value = args.get(key)
        if value is None and action == "create":
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"流程操作需要有效的 {key}。")
        fields[key] = value.strip()
    return {"action": action, **fields}


class WorkflowOperations:
    def __init__(self) -> None:
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    def begin(self) -> tuple[str, asyncio.Future[dict[str, Any]]]:
        request_id = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        return request_id, future

    def complete(self, request_id: str, result: dict[str, Any]) -> bool:
        future = self.pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(result)
        return True

    def finish(self, request_id: str) -> None:
        future = self.pending.pop(request_id, None)
        if future is not None and not future.done():
            future.cancel()

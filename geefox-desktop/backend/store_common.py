"""Shared constants and pure workflow helpers for DesktopStore repositories."""

from __future__ import annotations

import json
from typing import Any, Literal
from urllib.parse import urlsplit

from geefox_actuator.models.ir import GFlowWorkflow

DataSourceGroup = Literal["manual", "schedule", "agent"]
NON_MANUAL_DATA_SOURCES = ("schedule", "agent")

RUNTIME_NAMES = {
    "rt_local_edge": "本地Edge环境",
    "rt_local_chrome": "本地Chrome环境",
    "rt_cloakbrowser": "本地CloakBrowser环境",
    "rt_extension_bridge": "GeeFox 插件连接",
}
RUNTIME_TAGS = {
    "rt_local_edge": "默认推荐",
    "rt_local_chrome": "默认推荐",
    "rt_cloakbrowser": "指纹浏览器",
    "rt_extension_bridge": "真实浏览器",
}
RUNTIME_DESCRIPTIONS = {
    "local-chrome": "使用本机安装的 Chrome，支持本地启动和本地 CDP 连接。",
    "local-edge": "使用本机安装的 Edge，支持本地启动和本地 CDP 连接。",
    "cloakbrowser": "CloakBrowser 是一款开源的指纹浏览器，可以随机/自定义指纹，适用于反爬对抗。",
    "extension-bridge": "通过「GeeFox」扩展直接接管您日常使用的 Chrome/Edge 浏览器，保留真实登录态、Cookie 与扩展插件，零冲突执行自动化流程。",
}
LOCAL_RUNTIME_FEATURES = ("本地启动", "CDP连接")
RUNTIME_FEATURES = {
    "local-chrome": LOCAL_RUNTIME_FEATURES,
    "local-edge": LOCAL_RUNTIME_FEATURES,
    "cloakbrowser": (*LOCAL_RUNTIME_FEATURES, "随机指纹"),
    "extension-bridge": ("一键配对", "真实登录态", "零端口冲突"),
}
TAB_ISOLATION = "任务和调试会话各用独立浏览器上下文。新会话可读取同一资料目录已保存的登录状态。"
DEFAULT_TASK_PARALLELISM = 3
MAX_TASK_PARALLELISM = 8
DEFAULT_CAPTURE_STEP_SCREENSHOTS = True
VALID_RECURRING_MISFIRE_POLICIES = ("skip", "run_once_if_within", "ask")
VALID_MISFIRE_GRACE_MINUTES = (0, 15, 30, 120, 1440)
VALID_STARTUP_CATCHUP_DELAYS = (0, 10, 15, 30, 60)
DEFAULT_SCHEDULER_SETTINGS: dict[str, Any] = {
    "recurringMisfirePolicy": "skip",
    "misfireGraceMinutes": 30,
    "detectSleepWakeMisfire": False,
    "startupCatchupDelaySec": 0,
}
VALID_OUTPUT_TARGET_KINDS = ("kafka", "rabbitmq", "redis_stream", "webhook")
OUTPUT_TARGET_SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "kafka": ("saslPassword",),
    "rabbitmq": ("password",),
    "redis_stream": ("password",),
    "webhook": ("authToken",),
}
MAX_RULE_VERSIONS = 20
MIGRATION_TABLES: tuple[str, ...] = (
    "schema_meta",
    "runtime_profiles",
    "rules",
    "rule_versions",
    "task_runs",
    "task_failure_notifications",
    "desktop_settings",
    "desktop_preferences",
    "agent_conversations",
    "scheduled_jobs",
    "missed_schedule_alerts",
    "output_target_profiles",
    "emitted_records",
    "proxy_profiles",
)
DEFAULT_RUNTIME_PRIORITY = (
    ("rt_cloakbrowser", "cloakbrowser"),
    ("rt_local_chrome", "local-chrome"),
    ("rt_local_edge", "local-edge"),
)


def select_default_runtime_id(installations: dict[str, dict[str, Any]]) -> str:
    """Choose the default runtime for fresh installs in priority: CloakBrowser > Chrome > Edge."""
    for runtime_id, kind in DEFAULT_RUNTIME_PRIORITY:
        if installations.get(kind, {}).get("installed"):
            return runtime_id
    return "rt_local_edge"


def extract_target_domain(workflow: dict[str, Any]) -> str:
    for node in workflow.get("nodes", []):
        if node.get("type") == "page.navigate":
            url_cfg = node.get("config", {}).get("url")
            raw = url_cfg.get("value") if isinstance(url_cfg, dict) else url_cfg
            if isinstance(raw, str) and raw.strip():
                url = raw.strip()
                if not url.startswith(("http://", "https://", "file://")):
                    url = "https://" + url
                try:
                    host = urlsplit(url).hostname
                except ValueError:
                    continue  # A draft may contain an address that is still being edited.
                if host:
                    return host
    return "local.workflow"


def read_workflow(raw: str) -> dict[str, Any]:
    workflow = json.loads(raw)
    if any(key not in workflow for key in ("version", "inputs", "nodes", "edges", "stateSchema")) or any(
        "position" not in node or "config" not in node for node in workflow["nodes"]
    ):
        # Earlier Desktop API saves accepted omitted Core defaults. Fill them when exposing old files to the UI.
        return GFlowWorkflow.model_validate(workflow).model_dump(mode="json")
    return workflow


def normalize_rule_tags(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        tag = str(item or "").strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag[:48])
        if len(out) >= 24:
            break
    return out


def parse_rule_tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return normalize_rule_tags(raw)
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return normalize_rule_tags(parsed)
    except (ValueError, TypeError):
        return []


def build_workflow_preview(workflow: dict[str, Any]) -> dict[str, Any]:
    """Build a compact geometry-only workflow preview for list cards & version thumbnails."""
    nodes_out: list[dict[str, Any]] = []
    for node in workflow.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        item: dict[str, Any] = {
            "id": str(node.get("id") or ""),
            "type": str(node.get("type") or ""),
            "label": str(node.get("label") or ""),
            "parentId": node.get("parentId"),
            "position": node.get("position") or {"x": 0, "y": 0},
        }
        if "width" in node and node["width"] is not None:
            item["width"] = node["width"]
        if "height" in node and node["height"] is not None:
            item["height"] = node["height"]
        if "size" in node and node["size"] is not None:
            item["size"] = node["size"]
        nodes_out.append(item)
    edges_out: list[dict[str, Any]] = []
    for edge in workflow.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        edges_out.append(
            {
                "id": str(edge.get("id") or ""),
                "source": str(edge.get("source") or ""),
                "target": str(edge.get("target") or ""),
            }
        )
    return {
        "id": str(workflow.get("id") or ""),
        "name": str(workflow.get("name") or ""),
        "description": str(workflow.get("description") or ""),
        "version": str(workflow.get("version") or "1.0"),
        "inputs": workflow.get("inputs") or [],
        "nodes": nodes_out,
        "edges": edges_out,
    }


def canonical_workflow_json(workflow: dict[str, Any]) -> str:
    return json.dumps(workflow, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

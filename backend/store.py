"""Local SQLite store (WAL mode) for GeeFox Desktop rules, task runs, and runtime profiles."""

from __future__ import annotations

import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable
from urllib.parse import urlsplit
import uuid

from geefox_actuator.models.events import utc_now_iso
from geefox_actuator.models.ir import GFlowWorkflow
from backend.runtime_providers import (
    DesktopBrowserPool, browser_executable_file, create_provider_from_profile, discover_local_browsers,
    probe_browser_profile, runtime_connection_mode,
)


RUNTIME_NAMES = {
    "rt_local_edge": "本地Edge环境",
    "rt_local_chrome": "本地Chrome环境",
    "rt_cloakbrowser": "本地CloakBrowser环境",
}
RUNTIME_TAGS = {
    "rt_local_edge": "默认推荐",
    "rt_local_chrome": "默认推荐",
    "rt_cloakbrowser": "指纹浏览器",
}
RUNTIME_DESCRIPTIONS = {
    "local-chrome": "使用本机安装的 Chrome，支持本地启动和本地 CDP 连接。",
    "local-edge": "使用本机安装的 Edge，支持本地启动和本地 CDP 连接。",
    "cloakbrowser": "CloakBrowser 是一款开源的指纹浏览器，可以随机/自定义指纹，适用于反爬对抗。",
}
LOCAL_RUNTIME_FEATURES = ("本地启动", "CDP连接")
RUNTIME_FEATURES = {
    "local-chrome": LOCAL_RUNTIME_FEATURES,
    "local-edge": LOCAL_RUNTIME_FEATURES,
    "cloakbrowser": (*LOCAL_RUNTIME_FEATURES, "随机指纹"),
}
TAB_ISOLATION = "任务和调试会话各用独立浏览器上下文。新会话可读取同一资料目录已保存的登录状态。"
DEFAULT_TASK_PARALLELISM = 3
MAX_TASK_PARALLELISM = 8
DEFAULT_CAPTURE_STEP_SCREENSHOTS = True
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


def _legacy_seed_workflows() -> list[tuple[str, str, dict[str, Any]]]:
    hn_wf = {
        "version": "1.0",
        "id": "rule_hn_hot",
        "name": "Hacker News 首页热榜与评论深度采集",
        "description": "使用本地 Chrome 采集 Hacker News 热门技术文章标题、链接与评分。",
        "inputs": [],
        "stateSchema": [],
        "nodes": [
            {
                "id": "n_start",
                "slug": "start",
                "type": "flow.start",
                "label": "流程入口与环境",
                "position": {"x": 60, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {"viewportWidth": 1440, "viewportHeight": 900, "locale": "zh-CN", "timezoneId": "Asia/Shanghai"},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "n_nav",
                "slug": "open_hn",
                "type": "page.navigate",
                "label": "打开 HN 热榜首页",
                "position": {"x": 340, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {"action": "goto", "url": "https://news.ycombinator.com", "waitUntil": "domcontentloaded"},
                "policy": {"timeoutMs": 30000, "retryCount": 1, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "n_wait",
                "slug": "wait_rows",
                "type": "wait.until",
                "label": "等待文章列表挂载",
                "position": {"x": 620, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {"mode": "selector", "state": "visible", "locator": {"primary": {"strategy": "css", "value": "tr.athing"}, "fallbacks": []}},
                "policy": {"timeoutMs": 15000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "n_ext",
                "slug": "extract_news",
                "type": "extract.structured",
                "label": "提取热榜文章列表",
                "position": {"x": 900, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {
                    "mode": "list",
                    "itemLocator": {"primary": {"strategy": "css", "value": "tr.athing"}, "fallbacks": []},
                    "fields": [
                        {"name": "title", "selector": ".titleline > a", "extract": "innerText", "type": "string"},
                        {"name": "url", "selector": ".titleline > a", "extract": "href", "type": "url"},
                        {"name": "rank", "selector": ".rank", "extract": "innerText", "type": "string"},
                    ],
                },
                "policy": {"timeoutMs": 20000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "n_emit",
                "slug": "emit_news",
                "type": "output.emit",
                "label": "标准结果输出",
                "position": {"x": 1180, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {
                    "datasetName": "hn_articles",
                    "items": {"$kind": "ref", "source": "node", "slug": "extract_news", "path": "items"},
                    "dedupeKey": "url",
                    "exportFile": False,
                },
                "policy": {"timeoutMs": 15000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "n_start", "target": "n_nav", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "e2", "source": "n_nav", "target": "n_wait", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "e3", "source": "n_wait", "target": "n_ext", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "e4", "source": "n_ext", "target": "n_emit", "sourceHandle": "out", "targetHandle": "in"},
        ],
    }

    books_wf = {
        "version": "1.0",
        "id": "rule_books_paginated",
        "name": "Books to Scrape 图书目录自动翻页采集",
        "description": "演示分页循环容器与多字段图书卡片结构化提取。",
        "inputs": [],
        "stateSchema": [],
        "nodes": [
            {
                "id": "b_start",
                "slug": "start",
                "type": "flow.start",
                "label": "流程入口与环境",
                "position": {"x": 50, "y": 150},
                "parentId": None,
                "disabled": False,
                "config": {"viewportWidth": 1440, "viewportHeight": 900},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "b_nav",
                "slug": "open_catalog",
                "type": "page.navigate",
                "label": "打开图书目录首页",
                "position": {"x": 320, "y": 150},
                "parentId": None,
                "disabled": False,
                "config": {"action": "goto", "url": "https://books.toscrape.com", "waitUntil": "domcontentloaded"},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "b_loop",
                "slug": "page_loop",
                "type": "control.loop",
                "label": "自动翻页循环容器 (2页)",
                "position": {"x": 590, "y": 60},
                "width": 560,
                "height": 240,
                "parentId": None,
                "disabled": False,
                "config": {"mode": "count", "maxIterations": 2},
                "policy": {"timeoutMs": 60000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "b_ext",
                "slug": "extract_books",
                "type": "extract.structured",
                "label": "提取当页图书卡片",
                "position": {"x": 28, "y": 82},
                "parentId": "b_loop",
                "disabled": False,
                "config": {
                    "mode": "list",
                    "itemLocator": {"primary": {"strategy": "css", "value": "article.product_pod"}, "fallbacks": []},
                    "fields": [
                        {"name": "title", "selector": "h3 a", "extract": "attribute", "attribute": "title", "type": "string"},
                        {"name": "price", "selector": ".price_color", "extract": "innerText", "type": "string"},
                        {"name": "link", "selector": "h3 a", "extract": "href", "type": "url"},
                    ],
                },
                "policy": {"timeoutMs": 20000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "b_emit",
                "slug": "emit_books",
                "type": "output.emit",
                "label": "写入图书数据集",
                "position": {"x": 290, "y": 82},
                "parentId": "b_loop",
                "disabled": False,
                "config": {
                    "datasetName": "books_catalog",
                    "items": {"$kind": "ref", "source": "node", "slug": "extract_books", "path": "items"},
                    "dedupeKey": "link",
                    "exportFile": False,
                },
                "policy": {"timeoutMs": 15000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
        ],
        "edges": [
            {"id": "be1", "source": "b_start", "target": "b_nav", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "be2", "source": "b_nav", "target": "b_loop", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "be3", "source": "b_ext", "target": "b_emit", "sourceHandle": "out", "targetHandle": "in"},
        ],
    }

    quotes_wf = {
        "version": "1.0",
        "id": "rule_quotes_cloak",
        "name": "高风控站点动态名言与标签反检测采集",
        "description": "绑定开源 CloakBrowser 反检测内核，提取动态渲染的名言、作者与标签。",
        "inputs": [],
        "stateSchema": [],
        "nodes": [
            {
                "id": "q_start",
                "slug": "start",
                "type": "flow.start",
                "label": "流程入口 (CloakBrowser)",
                "position": {"x": 60, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {"viewportWidth": 1440, "viewportHeight": 900},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "q_nav",
                "slug": "open_quotes",
                "type": "page.navigate",
                "label": "打开动态渲染页",
                "position": {"x": 340, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {"action": "goto", "url": "https://quotes.toscrape.com/js/", "waitUntil": "domcontentloaded"},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "q_ext",
                "slug": "extract_quotes",
                "type": "extract.structured",
                "label": "提取名言与作者",
                "position": {"x": 620, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {
                    "mode": "list",
                    "itemLocator": {"primary": {"strategy": "css", "value": "div.quote"}, "fallbacks": []},
                    "fields": [
                        {"name": "quote", "selector": "span.text", "extract": "innerText", "type": "string"},
                        {"name": "author", "selector": "small.author", "extract": "innerText", "type": "string"},
                    ],
                },
                "policy": {"timeoutMs": 20000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "q_emit",
                "slug": "emit_quotes",
                "type": "output.emit",
                "label": "标准结果输出",
                "position": {"x": 900, "y": 140},
                "parentId": None,
                "disabled": False,
                "config": {
                    "datasetName": "quotes_dataset",
                    "items": {"$kind": "ref", "source": "node", "slug": "extract_quotes", "path": "items"},
                    "dedupeKey": "quote",
                    "exportFile": False,
                },
                "policy": {"timeoutMs": 15000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
        ],
        "edges": [
            {"id": "qe1", "source": "q_start", "target": "q_nav", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "qe2", "source": "q_nav", "target": "q_ext", "sourceHandle": "out", "targetHandle": "in"},
            {"id": "qe3", "source": "q_ext", "target": "q_emit", "sourceHandle": "out", "targetHandle": "in"},
        ],
    }

    return [
        ("rule_hn_hot", "rt_local_chrome", hn_wf),
        ("rule_books_paginated", "rt_local_edge", books_wf),
        ("rule_quotes_cloak", "rt_cloakbrowser", quotes_wf),
    ]


def _upgrade_sample(workflow: dict[str, Any]) -> dict[str, Any]:
    workflow = deepcopy(workflow)
    if workflow["id"] == "rule_quotes_cloak":
        workflow.update(name="动态名言与标签采集", description="提取动态渲染页面中的名言、作者和标签。")
    for node in workflow["nodes"]:
        config = node["config"]
        if node["type"] == "wait.until":
            node["config"] = {"waitMode": "selectorState", "elementState": config["state"],
                              "locator": {"selector": config["locator"]["primary"]["value"]}}
        elif node["type"] == "control.loop":
            node["config"] = {"loopMode": "pagination", "maxIterations": 2,
                              "nextPageLocator": {"selector": "li.next > a"}}
        elif node["type"] == "extract.structured":
            config["containerLocator"] = {"selector": config.pop("itemLocator")["primary"]["value"]}
            for field in config["fields"]:
                source = field.pop("extract")
                field["source"] = "resolvedUrl" if source == "href" else source
        elif node["type"] == "output.emit":
            binding = config["items"]
            node["config"] = {"datasetName": config["datasetName"],
                              "source": {"$kind": "ref", "path": f"{binding['slug']}.{binding['path']}"},
                              "exportFormat": "none"}
    return workflow


def _seed_workflows() -> list[tuple[str, str, dict[str, Any]]]:
    return [(rule_id, runtime, _upgrade_sample(workflow)) for rule_id, runtime, workflow in _legacy_seed_workflows()]


class DesktopStore:
    def __init__(self, data_dir: str | Path, *, report_boot_stage: Callable[[str], None] | None = None) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "desktop.db"
        self._lock = threading.RLock()
        self._browser_installations: dict[str, dict[str, Any]] = {}
        if report_boot_stage is not None:
            report_boot_stage("browsers")
        self.refresh_browser_installations()
        self._init_db()

    def refresh_browser_installations(self) -> None:
        self._browser_installations = discover_local_browsers()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_profiles (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    logo_key TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    features_json TEXT NOT NULL,
                    executable_path TEXT NOT NULL,
                    connection_mode TEXT NOT NULL DEFAULT 'launch',
                    cdp_endpoint TEXT NOT NULL,
                    user_data_dir TEXT NOT NULL,
                    tab_isolation TEXT NOT NULL,
                    headless INTEGER NOT NULL DEFAULT 1,
                    proxy_url TEXT NOT NULL DEFAULT '',
                    last_probe_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    target_domain TEXT NOT NULL,
                    runtime_id TEXT NOT NULL,
                    node_count INTEGER NOT NULL,
                    last_run_id TEXT,
                    last_run_status TEXT NOT NULL DEFAULT 'idle',
                    last_run_rows INTEGER NOT NULL DEFAULT 0,
                    last_run_at TEXT,
                    workflow_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_runs (
                    run_id TEXT PRIMARY KEY,
                    rule_id TEXT NOT NULL,
                    rule_name TEXT NOT NULL,
                    runtime_id TEXT NOT NULL,
                    runtime_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress_text TEXT NOT NULL,
                    total_steps INTEGER NOT NULL DEFAULT 0,
                    completed_steps INTEGER NOT NULL DEFAULT 0,
                    total_rows INTEGER NOT NULL DEFAULT 0,
                    duration_ms REAL NOT NULL DEFAULT 0,
                    error_message TEXT,
                    workflow_snapshot_json TEXT NOT NULL,
                    traces_json TEXT NOT NULL,
                    datasets_json TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS desktop_settings (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(runtime_profiles)")}
            if "connection_mode" not in columns:
                self._migrate_runtime_modes(conn)
            conn.execute(
                """
                UPDATE runtime_profiles SET connection_mode = 'local-cdp', last_probe_json = '{}'
                WHERE kind IN ('local-chrome', 'local-edge') AND connection_mode = 'connect'
                """,
            )
            conn.execute(
                """
                UPDATE runtime_profiles SET connection_mode = 'launch', last_probe_json = '{}'
                WHERE kind = 'cloakbrowser' AND connection_mode != 'launch'
                """,
            )
            for runtime_id, tag in RUNTIME_TAGS.items():
                conn.execute(
                    "UPDATE runtime_profiles SET tag = ? WHERE id = ? AND tag != ?",
                    (tag, runtime_id, tag),
                )
            count = conn.execute("SELECT COUNT(*) FROM runtime_profiles").fetchone()[0]
            if count == 0:
                self._seed_initial_data(conn)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._migrate_task_history(conn)
            if version < 2:
                conn.execute("UPDATE runtime_profiles SET tab_isolation = ?", (TAB_ISOLATION,))
                for rule_id, _, legacy in _legacy_seed_workflows():
                    row = conn.execute("SELECT workflow_json FROM rules WHERE id = ?", (rule_id,)).fetchone()
                    if row and json.loads(row["workflow_json"]) == legacy:
                        fixed = _upgrade_sample(legacy)
                        conn.execute(
                            "UPDATE rules SET name = ?, description = ?, workflow_json = ? WHERE id = ?",
                            (fixed["name"], fixed["description"], json.dumps(fixed, ensure_ascii=False), rule_id),
                        )
            task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(task_runs)")}
            if "execution_started_at" not in task_columns:
                conn.execute("ALTER TABLE task_runs ADD COLUMN execution_started_at TEXT")
                conn.execute("UPDATE task_runs SET execution_started_at = started_at WHERE status != 'queued'")
            if "request_json" not in task_columns:
                conn.execute("ALTER TABLE task_runs ADD COLUMN request_json TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS task_runs_status_idx ON task_runs(status)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_conversations (
                    id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    messages_json TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    last_status TEXT NOT NULL DEFAULT 'idle',
                    preview TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (rule_id, id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS agent_conversations_rule_idx ON agent_conversations(rule_id, updated_at DESC)"
            )
            if version < 3:
                conn.execute("PRAGMA user_version = 3")

    @staticmethod
    def _migrate_task_history(conn: sqlite3.Connection) -> None:
        conn.executemany(
            "DELETE FROM task_runs WHERE run_id = ? AND rule_id = ?",
            (("run_seed01", "rule_hn_hot"), ("run_seed02", "rule_books_paginated"), ("run_seed03", "rule_quotes_cloak")),
        )
        conn.execute(
            """
            UPDATE rules SET last_run_id = NULL, last_run_status = 'idle', last_run_rows = 0, last_run_at = NULL
            WHERE last_run_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM task_runs WHERE rule_id = rules.id)
            """
        )
        conn.execute(
            """
            UPDATE rules SET last_run_id = latest.run_id, last_run_status = latest.status,
                last_run_rows = latest.total_rows, last_run_at = latest.started_at
            FROM task_runs AS latest
            WHERE rules.id = latest.rule_id AND latest.rowid IN (SELECT max(rowid) FROM task_runs GROUP BY rule_id)
            """
        )

    def recover_interrupted_tasks(self) -> None:
        now = utc_now_iso()
        reason = "桌面服务在任务执行期间关闭，任务已中断。"
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE task_runs SET status = 'failed', progress_text = completed_steps || ' / ' || total_steps || ' 步 · 执行中断',
                    total_rows = (SELECT coalesce(sum(json_array_length(value)), 0) FROM json_each(datasets_json) WHERE type = 'array'),
                    error_message = ?, finished_at = ?, request_json = NULL WHERE status IN ('running', 'pausing', 'paused')
                """,
                (reason, now),
            )
            conn.execute(
                """
                UPDATE rules SET last_run_status = task_runs.status, last_run_rows = task_runs.total_rows
                FROM task_runs WHERE rules.last_run_id = task_runs.run_id AND task_runs.finished_at = ?
                """,
                (now,),
            )

    def _migrate_runtime_modes(self, conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE runtime_profiles ADD COLUMN connection_mode TEXT NOT NULL DEFAULT 'launch'")
        default_endpoints = {"rt_local_chrome": "http://127.0.0.1:9222", "rt_local_edge": "http://127.0.0.1:9223"}
        for row in conn.execute("SELECT * FROM runtime_profiles").fetchall():
            endpoint = row["cdp_endpoint"].strip()
            previous_probe = json.loads(row["last_probe_json"])
            has_endpoint = endpoint.startswith(("http://", "https://", "ws://", "wss://"))
            use_cdp = has_endpoint and (
                endpoint != default_endpoints.get(row["id"]) or previous_probe.get("mode") == "cdp-attached"
            )
            profile_dir = row["user_data_dir"] or str(self.data_dir / "profiles" / row["id"])
            tag = "开源浏览器" if row["kind"] == "cloakbrowser" else row["tag"]
            features = RUNTIME_FEATURES.get(row["kind"])
            conn.execute(
                """
                UPDATE runtime_profiles SET connection_mode = ?, summary = ?, tag = ?, features_json = ?,
                    tab_isolation = ?, user_data_dir = ?, last_probe_json = '{}' WHERE id = ?
                """,
                ("connect" if use_cdp else "launch", RUNTIME_DESCRIPTIONS.get(row["kind"], row["summary"]),
                 tag, json.dumps(features, ensure_ascii=False) if features is not None else row["features_json"],
                 TAB_ISOLATION, profile_dir, row["id"]),
            )

    def _seed_initial_data(self, conn: sqlite3.Connection) -> None:
        now = utc_now_iso()
        profiles_dir = self.data_dir / "profiles"

        default_runtime_id = select_default_runtime_id(self._browser_installations)
        runtime_defaults = [
            ("rt_local_edge", "local-edge", "edge", RUNTIME_TAGS["rt_local_edge"], int(default_runtime_id == "rt_local_edge"),
             "http://127.0.0.1:9223", "edge-profile"),
            ("rt_local_chrome", "local-chrome", "chrome", RUNTIME_TAGS["rt_local_chrome"], int(default_runtime_id == "rt_local_chrome"),
             "http://127.0.0.1:9222", "chrome-profile"),
            ("rt_cloakbrowser", "cloakbrowser", "cloak", RUNTIME_TAGS["rt_cloakbrowser"], int(default_runtime_id == "rt_cloakbrowser"),
             "", "cloak-profile-01"),
        ]
        runtimes = [
            {
                "id": runtime_id, "name": RUNTIME_NAMES[runtime_id], "kind": kind, "logo_key": logo, "tag": tag, "is_default": default,
                "summary": RUNTIME_DESCRIPTIONS[kind],
                "features": RUNTIME_FEATURES[kind],
                "executable_path": "",
                "cdp_endpoint": endpoint,
                "user_data_dir": str(profiles_dir / profile),
                "tab_isolation": TAB_ISOLATION,
                "headless": 1,
                "proxy_url": "",
            }
            for runtime_id, kind, logo, tag, default, endpoint, profile in runtime_defaults
        ]

        for rt in runtimes:
            conn.execute(
                """
                INSERT INTO runtime_profiles (
                    id, name, kind, logo_key, tag, is_default, summary, features_json,
                    executable_path, cdp_endpoint, user_data_dir, tab_isolation,
                    headless, proxy_url, last_probe_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rt["id"],
                    rt["name"],
                    rt["kind"],
                    rt["logo_key"],
                    rt["tag"],
                    rt["is_default"],
                    rt["summary"],
                    json.dumps(rt["features"], ensure_ascii=False),
                    rt["executable_path"],
                    rt["cdp_endpoint"],
                    rt["user_data_dir"],
                    rt["tab_isolation"],
                    rt["headless"],
                    rt["proxy_url"],
                    "{}",
                    now,
                ),
            )

        for rule_id, runtime_id, workflow in _seed_workflows():
            conn.execute(
                """
                INSERT INTO rules (id, name, description, target_domain, runtime_id, node_count,
                    workflow_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rule_id, workflow["name"], workflow.get("description", ""), extract_target_domain(workflow),
                 runtime_id, len(workflow["nodes"]), json.dumps(workflow, ensure_ascii=False), now, now),
            )

    def list_runtimes(self) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn, conn:
            rows = conn.execute(
                """
                SELECT * FROM runtime_profiles
                ORDER BY CASE id
                    WHEN 'rt_local_edge' THEN 0
                    WHEN 'rt_local_chrome' THEN 1
                    WHEN 'rt_cloakbrowser' THEN 2
                    ELSE 3
                END, rowid ASC
                """
            ).fetchall()
            return [self._row_to_runtime(r) for r in rows]

    def get_runtime(self, runtime_id: str | None = None) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn, conn:
            if runtime_id:
                row = conn.execute("SELECT * FROM runtime_profiles WHERE id = ?", (runtime_id,)).fetchone()
                if row:
                    return self._row_to_runtime(row)
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            row = conn.execute("SELECT * FROM runtime_profiles WHERE is_default = 1 LIMIT 1").fetchone()
            if not row:
                row = conn.execute("SELECT * FROM runtime_profiles LIMIT 1").fetchone()
            return self._row_to_runtime(row)

    def set_default_runtime(self, runtime_id: str) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn, conn:
            exists = conn.execute("SELECT 1 FROM runtime_profiles WHERE id = ?", (runtime_id,)).fetchone()
            if not exists:
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            conn.execute("UPDATE runtime_profiles SET is_default = CASE WHEN id = ? THEN 1 ELSE 0 END", (runtime_id,))
        return self.list_runtimes()

    def update_runtime(self, runtime_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute("SELECT * FROM runtime_profiles WHERE id = ?", (runtime_id,)).fetchone()
            if not cur:
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            exe = str(patch.get("executablePath", cur["executable_path"]))
            mode = runtime_connection_mode(cur["kind"], str(patch.get("connectionMode", cur["connection_mode"])))
            cdp = str(patch.get("cdpEndpoint", cur["cdp_endpoint"]))
            udd = str(patch.get("userDataDir", cur["user_data_dir"]))
            iso = str(patch.get("tabIsolation", cur["tab_isolation"]))
            headless = int(bool(patch.get("headless", bool(cur["headless"]))))
            proxy = str(patch.get("proxyUrl", cur["proxy_url"]))
            provider = create_provider_from_profile({
                "kind":cur["kind"], "connectionMode": mode, "executablePath": exe,
                "cdpEndpoint": cdp, "userDataDir": udd,
            })
            provider.validate()
            changed = (
                exe != cur["executable_path"]
                or mode != cur["connection_mode"]
                or cdp != cur["cdp_endpoint"]
                or udd != cur["user_data_dir"]
                or iso != cur["tab_isolation"]
                or headless != int(bool(cur["headless"]))
                or proxy != cur["proxy_url"]
            )
            if changed:
                conn.execute(
                    """
                    UPDATE runtime_profiles
                    SET executable_path = ?, connection_mode = ?, cdp_endpoint = ?, user_data_dir = ?,
                        tab_isolation = ?, headless = ?, proxy_url = ?, last_probe_json = '{}', updated_at = ?
                    WHERE id = ?
                    """,
                    (exe, mode, cdp, udd, iso, headless, proxy, utc_now_iso(), runtime_id),
                )
        self.refresh_browser_installations()
        return self.get_runtime(runtime_id)

    def clear_stale_executable_path(self, runtime_id: str) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute("SELECT executable_path FROM runtime_profiles WHERE id = ?", (runtime_id,)).fetchone()
            if not cur:
                return
            exe = str(cur["executable_path"] or "").strip()
            if exe and not browser_executable_file(exe):
                conn.execute(
                    "UPDATE runtime_profiles SET executable_path = '', last_probe_json = '{}', updated_at = ? WHERE id = ?",
                    (utc_now_iso(), runtime_id),
                )

    async def probe_runtime(
        self, runtime_id: str, *, live_launch: bool = False, pool: DesktopBrowserPool | None = None,
    ) -> dict[str, Any]:
        rt = self.get_runtime(runtime_id)
        report = await probe_browser_profile(rt, live_launch=live_launch, pool=pool)
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE runtime_profiles SET last_probe_json = ? WHERE id = ? AND updated_at = ?",
                (json.dumps(report, ensure_ascii=False), rt["id"], rt["updatedAt"]),
            )
        return self.get_runtime(rt["id"])

    def _row_to_runtime(self, row: sqlite3.Row) -> dict[str, Any]:
        kind = row["kind"]
        features = RUNTIME_FEATURES.get(kind)
        discovered = self._browser_installations.get(kind)
        installation = None
        if discovered is not None:
            configured = row["executable_path"].strip()
            configured_file = browser_executable_file(configured) if configured else None
            executable = configured_file or discovered["executablePath"]
            installation = {
                "installed": executable is not None,
                "executablePath": executable,
                "configuredPathMissing": bool(configured and not configured_file),
                "packageInstalled": discovered.get("packageInstalled", False),
            }
        return {
            "id": row["id"],
            "name": RUNTIME_NAMES.get(row["id"], row["name"]),
            "kind": row["kind"],
            "logoKey": row["logo_key"],
            "tag": RUNTIME_TAGS.get(row["id"], row["tag"]),
            "isDefault": bool(row["is_default"]),
            "summary": RUNTIME_DESCRIPTIONS.get(row["kind"], row["summary"]),
            "features": list(features) if features is not None else json.loads(row["features_json"]),
            "executablePath": row["executable_path"],
            "connectionMode": row["connection_mode"],
            "cdpEndpoint": row["cdp_endpoint"],
            "userDataDir": row["user_data_dir"],
            "tabIsolation": row["tab_isolation"],
            "headless": bool(row["headless"]),
            "proxyUrl": row["proxy_url"],
            "probe": json.loads(row["last_probe_json"]),
            "installation": installation,
            "updatedAt": row["updated_at"],
        }

    def list_rules(self) -> list[dict[str, Any]]:
        runtimes = {r["id"]: r for r in self.list_runtimes()}
        default_rt = next((r for r in runtimes.values() if r["isDefault"]), None)
        with self._lock, closing(self._connect()) as conn, conn:
            rows = conn.execute("SELECT * FROM rules ORDER BY updated_at DESC").fetchall()
            return [self._row_to_rule(r, runtimes, default_rt) for r in rows]

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        runtimes = {r["id"]: r for r in self.list_runtimes()}
        default_rt = next((r for r in runtimes.values() if r["isDefault"]), None)
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            if not row:
                raise KeyError(f"Rule '{rule_id}' not found.")
            return self._row_to_rule(row, runtimes, default_rt)

    def save_rule(self, workflow: dict[str, Any], runtime_id: str | None = None) -> dict[str, Any]:
        now = utc_now_iso()
        rule_id = str(workflow.get("id") or "").strip() or f"rule_{uuid.uuid4().hex[:12]}"
        workflow["id"] = rule_id
        name = str(workflow.get("name") or "").strip() or "未命名流程"
        workflow["name"] = name
        desc = str(workflow.get("description") or "").strip()
        domain = extract_target_domain(workflow)
        node_count = len(workflow.get("nodes", []))
        default_rt = self.get_runtime(runtime_id)

        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            effective_rt_id = runtime_id or (existing["runtime_id"] if existing else default_rt["id"])
            if existing:
                conn.execute(
                    """
                    UPDATE rules
                    SET name = ?, description = ?, target_domain = ?, runtime_id = ?,
                        node_count = ?, workflow_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        desc,
                        domain,
                        effective_rt_id,
                        node_count,
                        json.dumps(workflow, ensure_ascii=False),
                        now,
                        rule_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO rules (
                        id, name, description, target_domain, runtime_id, node_count,
                        last_run_id, last_run_status, last_run_rows, last_run_at,
                        workflow_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, 'idle', 0, NULL, ?, ?, ?)
                    """,
                    (
                        rule_id,
                        name,
                        desc,
                        domain,
                        effective_rt_id,
                        node_count,
                        json.dumps(workflow, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
        return self.get_rule(rule_id)

    def delete_rule(self, rule_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM agent_conversations WHERE rule_id = ?", (rule_id,))
            cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    @staticmethod
    def _row_to_rule(
        row: sqlite3.Row,
        runtimes: dict[str, dict[str, Any]],
        default_rt: dict[str, Any] | None,
    ) -> dict[str, Any]:
        rt = default_rt or runtimes.get(row["runtime_id"]) or {
            "id": "rt_local_chrome", "name": RUNTIME_NAMES["rt_local_chrome"], "logoKey": "chrome",
        }
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "targetDomain": row["target_domain"],
            "runtimeId": rt["id"],
            "runtimeName": rt["name"],
            "runtimeLogoKey": rt.get("logoKey", "chrome"),
            "nodeCount": row["node_count"],
            "lastRunId": row["last_run_id"],
            "lastRunStatus": row["last_run_status"],
            "lastRunRows": row["last_run_rows"],
            "lastRunAt": row["last_run_at"],
            "workflow": read_workflow(row["workflow_json"]),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_tasks(self) -> list[dict[str, Any]]:
        return self.task_page()["tasks"]

    def max_parallel_tasks(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT value FROM desktop_settings WHERE key = 'task_parallelism'").fetchone()
            return max(1, min(MAX_TASK_PARALLELISM, row["value"])) if row else DEFAULT_TASK_PARALLELISM

    def set_max_parallel_tasks(self, value: int) -> None:
        if not 1 <= value <= MAX_TASK_PARALLELISM:
            raise ValueError("任务并发上限超出范围。")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO desktop_settings (key, value) VALUES ('task_parallelism', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (value,),
            )

    def capture_step_screenshots(self) -> bool:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT value FROM desktop_settings WHERE key = 'capture_step_screenshots'").fetchone()
            return bool(row["value"]) if row is not None else DEFAULT_CAPTURE_STEP_SCREENSHOTS

    def set_capture_step_screenshots(self, enabled: bool) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO desktop_settings (key, value) VALUES ('capture_step_screenshots', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (1 if enabled else 0,),
            )

    def task_page(self, *, page: int = 1, page_size: int = 30, query: str = "", status: str | None = None) -> dict[str, Any]:
        query = query.strip().lower()
        criteria: list[str] = []
        parameters: list[str] = []
        if query:
            criteria.append("(instr(lower(run_id), ?) OR instr(lower(rule_name), ?) OR instr(lower(runtime_name), ?))")
            parameters.extend((query, query, query))
        if status is not None:
            criteria.append("status = ?")
            parameters.append(status)
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        with self._lock, closing(self._connect()) as conn, conn:
            stats = conn.execute(
                """
                SELECT count(*) AS total, count(*) FILTER (WHERE status IN ('running', 'pausing')) AS running,
                    count(*) FILTER (WHERE status = 'paused') AS paused,
                    count(*) FILTER (WHERE status = 'queued') AS queued,
                    count(*) FILTER (WHERE status = 'completed') AS completed,
                    count(*) FILTER (WHERE status = 'failed') AS failed,
                    coalesce(sum(total_rows), 0) AS totalRows FROM task_runs
                """
            ).fetchone()
            total = conn.execute(f"SELECT count(*) FROM task_runs {where}", parameters).fetchone()[0] if criteria else stats["total"]
            page = min(page, max(1, (total + page_size - 1) // page_size))
            rows = conn.execute(
                f"""
                SELECT run_id, rule_id, rule_name, runtime_id, runtime_name, status,
                       progress_text, total_steps, completed_steps, total_rows,
                       duration_ms, error_message, started_at, execution_started_at, finished_at,
                       CASE WHEN status = 'queued' THEN (SELECT count(*) FROM task_runs AS earlier
                           WHERE earlier.status = 'queued' AND earlier.rowid <= task_runs.rowid) END AS queue_position
                FROM task_runs {where}
                ORDER BY CASE WHEN status IN ('running', 'pausing', 'paused') THEN 0 WHEN status = 'queued' THEN 1 ELSE 2 END,
                         CASE WHEN status = 'queued' THEN rowid END, started_at DESC, rowid DESC
                LIMIT ? OFFSET ?
                """,
                (*parameters, page_size, (page - 1) * page_size),
            ).fetchall()
            tasks = [
                {
                    "runId": r["run_id"],
                    "ruleId": r["rule_id"],
                    "ruleName": r["rule_name"],
                    "runtimeId": r["runtime_id"],
                    "runtimeName": r["runtime_name"],
                    "status": r["status"],
                    "progressText": r["progress_text"],
                    "totalSteps": r["total_steps"],
                    "completedSteps": r["completed_steps"],
                    "totalRows": r["total_rows"],
                    "durationMs": r["duration_ms"],
                    "errorMessage": r["error_message"],
                    "queuedAt": r["started_at"],
                    "startedAt": r["execution_started_at"],
                    "queuePosition": r["queue_position"],
                    "finishedAt": r["finished_at"],
                }
                for r in rows
            ]
            return {"tasks": tasks, "page": page, "pageSize": page_size, "total": total, "stats": dict(stats),
                    "maxParallel": self.max_parallel_tasks(), "captureStepScreenshots": self.capture_step_screenshots()}

    def get_task(self, run_id: str) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn, conn:
            r = conn.execute(
                """SELECT *, CASE WHEN status = 'queued' THEN (SELECT count(*) FROM task_runs AS earlier
                       WHERE earlier.status = 'queued' AND earlier.rowid <= task_runs.rowid) END AS queue_position
                   FROM task_runs WHERE run_id = ?""", (run_id,),
            ).fetchone()
            if not r:
                raise KeyError(f"Task run '{run_id}' not found.")
            return {
                "runId": r["run_id"],
                "ruleId": r["rule_id"],
                "ruleName": r["rule_name"],
                "runtimeId": r["runtime_id"],
                "runtimeName": r["runtime_name"],
                "status": r["status"],
                "progressText": r["progress_text"],
                "totalSteps": r["total_steps"],
                "completedSteps": r["completed_steps"],
                "totalRows": r["total_rows"],
                "durationMs": r["duration_ms"],
                "errorMessage": r["error_message"],
                "workflowSnapshot": read_workflow(r["workflow_snapshot_json"]),
                "traces": json.loads(r["traces_json"]),
                "datasets": json.loads(r["datasets_json"]),
                "queuedAt": r["started_at"],
                "startedAt": r["execution_started_at"],
                "queuePosition": r["queue_position"],
                "finishedAt": r["finished_at"],
            }

    def create_task_run(
        self,
        *,
        run_id: str,
        rule_id: str,
        rule_name: str,
        runtime_id: str,
        runtime_name: str,
        workflow_snapshot: dict[str, Any],
        queued_request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        total_steps = len([n for n in workflow_snapshot.get("nodes", []) if not n.get("disabled")])
        queued = queued_request is not None
        status = "queued" if queued else "running"
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO task_runs (
                    run_id, rule_id, rule_name, runtime_id, runtime_name, status,
                    progress_text, total_steps, completed_steps, total_rows, duration_ms,
                    error_message, workflow_snapshot_json, traces_json, datasets_json,
                    started_at, finished_at, execution_started_at, request_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, NULL, ?, '[]', '{}', ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    rule_id,
                    rule_name,
                    runtime_id,
                    runtime_name,
                    status,
                    "等待运行" if queued else f"0 / {total_steps} 步 · 正在启动浏览器",
                    total_steps,
                    json.dumps(workflow_snapshot, ensure_ascii=False),
                    now,
                    None if queued else now,
                    json.dumps(queued_request, ensure_ascii=False) if queued else None,
                ),
            )
            conn.execute(
                "UPDATE rules SET last_run_id = ?, last_run_status = ?, last_run_rows = 0, last_run_at = ? WHERE id = ?",
                (run_id, status, now, rule_id),
            )
        return self.get_task(run_id)

    def claim_next_task(self, limit: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            running = conn.execute("SELECT count(*) FROM task_runs WHERE status IN ('running', 'pausing', 'paused')").fetchone()[0]
            if running >= limit:
                return None
            row = conn.execute(
                "SELECT run_id, request_json FROM task_runs WHERE status = 'queued' ORDER BY rowid LIMIT 1",
            ).fetchone()
            if row is None:
                return None
            run_id = row["run_id"]
            now = utc_now_iso()
            conn.execute(
                """UPDATE task_runs SET status = 'running', execution_started_at = ?,
                   progress_text = '0 / ' || total_steps || ' 步 · 正在启动浏览器' WHERE run_id = ?""", (now, run_id),
            )
            conn.execute("UPDATE rules SET last_run_status = 'running' WHERE last_run_id = ?", (run_id,))
        return self.get_task(run_id), json.loads(row["request_json"] or "{}")

    def cancel_queued_task(self, run_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            result = conn.execute(
                """UPDATE task_runs SET status = 'stopped', progress_text = '已取消排队', finished_at = ?, request_json = NULL
                   WHERE run_id = ? AND status = 'queued'""", (utc_now_iso(), run_id),
            )
            if result.rowcount:
                conn.execute("UPDATE rules SET last_run_status = 'stopped' WHERE last_run_id = ?", (run_id,))
            return bool(result.rowcount)

    def task_status(self, run_id: str) -> str | None:
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT status FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
            return row["status"] if row is not None else None

    def set_task_state(self, run_id: str, expected: tuple[str, ...], status: str) -> bool:
        placeholders = ", ".join("?" for _ in expected)
        with self._lock, closing(self._connect()) as conn, conn:
            result = conn.execute(
                f"UPDATE task_runs SET status = ? WHERE run_id = ? AND status IN ({placeholders})",
                (status, run_id, *expected),
            )
            if result.rowcount:
                conn.execute("UPDATE rules SET last_run_status = ? WHERE last_run_id = ?", (status, run_id))
            return bool(result.rowcount)

    def delete_task(self, run_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT rule_id, status FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["status"] not in ("completed", "failed", "stopped"):
                return False
            rule_id = row["rule_id"]
            conn.execute("DELETE FROM task_runs WHERE run_id = ?", (run_id,))
            latest = conn.execute(
                "SELECT run_id, status, total_rows, started_at FROM task_runs WHERE rule_id = ? ORDER BY rowid DESC LIMIT 1",
                (rule_id,),
            ).fetchone()
            last_run = tuple(latest) if latest is not None else (None, "idle", 0, None)
            conn.execute(
                "UPDATE rules SET last_run_id = ?, last_run_status = ?, last_run_rows = ?, last_run_at = ? WHERE id = ? AND last_run_id = ?",
                (*last_run, rule_id, run_id),
            )
            return True

    def update_task_progress(
        self,
        run_id: str,
        *,
        completed_steps: int,
        total_steps: int,
        current_label: str,
        total_rows: int,
        traces: list[dict[str, Any]] | None = None,
        datasets: dict[str, list[Any]] | None = None,
    ) -> None:
        completed_steps = min(completed_steps, total_steps)
        progress = f"{completed_steps} / {total_steps} 步 · {current_label}"
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE task_runs
                SET completed_steps = ?, progress_text = ?, total_rows = ?,
                    traces_json = coalesce(?, traces_json), datasets_json = coalesce(?, datasets_json)
                WHERE run_id = ? AND status IN ('running', 'pausing', 'paused')
                """,
                (completed_steps, progress, total_rows,
                 json.dumps(traces, ensure_ascii=False, default=str) if traces is not None else None,
                 json.dumps(datasets, ensure_ascii=False, default=str) if datasets is not None else None, run_id),
            )

    def finalize_task_run(
        self,
        run_id: str,
        *,
        rule_id: str,
        status: str,
        duration_ms: float,
        traces: list[dict[str, Any]],
        datasets: dict[str, list[Any]],
        error_message: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        total_rows = sum(len(rows) for rows in datasets.values() if isinstance(rows, list))
        completed_steps = len({t.get("nodeId") for t in traces if t.get("status") == "success"})
        failed_step = next((t for t in traces if t.get("status") == "error"), None)
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute("SELECT total_steps FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
            total_steps = cur["total_steps"] if cur else completed_steps
            completed_steps = min(completed_steps, total_steps)
            if status == "completed":
                progress = f"{completed_steps} / {total_steps} 步 · 执行完成"
            elif status == "stopped":
                progress = f"{completed_steps} / {total_steps} 步 · 已手动停止"
            else:
                fail_label = failed_step.get("label") if failed_step else "执行异常"
                progress = f"{completed_steps} / {total_steps} 步 · {fail_label} 失败"

            finished = conn.execute(
                """
                UPDATE task_runs
                SET status = ?, progress_text = ?, completed_steps = ?, total_steps = ?,
                    total_rows = ?, duration_ms = ?, error_message = ?,
                    traces_json = ?, datasets_json = ?, finished_at = ?, request_json = NULL
                WHERE run_id = ? AND status IN ('running', 'pausing', 'paused')
                """,
                (
                    status,
                    progress,
                    completed_steps,
                    total_steps,
                    total_rows,
                    round(duration_ms, 1),
                    error_message,
                    json.dumps(traces, ensure_ascii=False, default=str),
                    json.dumps(datasets, ensure_ascii=False, default=str),
                    now,
                    run_id,
                ),
            )
            if finished.rowcount:
                conn.execute(
                    "UPDATE rules SET last_run_status = ?, last_run_rows = ? WHERE id = ? AND last_run_id = ?",
                    (status, total_rows, rule_id, run_id),
                )
        return self.get_task(run_id)

    @staticmethod
    def _agent_row_to_summary(row: Any) -> dict[str, Any]:
        return {
            "id": str(row[0]),
            "ruleId": str(row[1]),
            "title": str(row[2]),
            "messageCount": int(row[3] or 0),
            "lastStatus": str(row[4] or "idle"),
            "preview": str(row[5] or ""),
            "createdAt": str(row[6]),
            "updatedAt": str(row[7]),
        }

    def list_agent_threads(self, rule_id: str) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, rule_id, title, message_count, last_status, preview, created_at, updated_at
                FROM agent_conversations
                WHERE rule_id = ?
                ORDER BY updated_at DESC, rowid DESC
                """,
                (rule_id,),
            ).fetchall()
        return [self._agent_row_to_summary(row) for row in rows]

    def get_agent_thread(self, rule_id: str, thread_id: str) -> dict[str, Any] | None:
        import json as _json

        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT id, rule_id, title, message_count, last_status, preview, created_at, updated_at, messages_json
                FROM agent_conversations
                WHERE rule_id = ? AND id = ?
                """,
                (rule_id, thread_id),
            ).fetchone()
        if row is None:
            return None
        record = self._agent_row_to_summary(row)
        try:
            parsed = _json.loads(row[8])
            record["messages"] = parsed if isinstance(parsed, list) else []
        except Exception:
            record["messages"] = []
        return record

    def save_agent_thread(
        self,
        rule_id: str,
        thread_id: str,
        *,
        title: str,
        messages: list[dict[str, Any]],
        last_status: str = "idle",
        preview: str = "",
    ) -> dict[str, Any]:
        from datetime import datetime, timezone
        import json as _json

        now = datetime.now(timezone.utc).isoformat()
        safe_messages = [item for item in messages if isinstance(item, dict)]
        clean_title = (title or "").strip()[:120] or "新对话"
        clean_status = last_status if last_status in {"idle", "running", "done", "error"} else "idle"
        clean_preview = (preview or "").strip()[:240]
        messages_json = _json.dumps(safe_messages, ensure_ascii=False)
        msg_count = len(safe_messages)
        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT created_at FROM agent_conversations WHERE rule_id = ? AND id = ?",
                (rule_id, thread_id),
            ).fetchone()
            created_at = str(existing[0]) if existing else now
            conn.execute(
                """
                INSERT INTO agent_conversations (
                    id, rule_id, title, messages_json, message_count, last_status, preview, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id, id) DO UPDATE SET
                    title = excluded.title,
                    messages_json = excluded.messages_json,
                    message_count = excluded.message_count,
                    last_status = excluded.last_status,
                    preview = excluded.preview,
                    updated_at = excluded.updated_at
                """,
                (
                    thread_id,
                    rule_id,
                    clean_title,
                    messages_json,
                    msg_count,
                    clean_status,
                    clean_preview,
                    created_at,
                    now,
                ),
            )
        return {
            "id": thread_id,
            "ruleId": rule_id,
            "title": clean_title,
            "messageCount": msg_count,
            "lastStatus": clean_status,
            "preview": clean_preview,
            "createdAt": created_at,
            "updatedAt": now,
            "messages": safe_messages,
        }

    def delete_agent_thread(self, rule_id: str, thread_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "DELETE FROM agent_conversations WHERE rule_id = ? AND id = ?",
                (rule_id, thread_id),
            )
            return cur.rowcount > 0

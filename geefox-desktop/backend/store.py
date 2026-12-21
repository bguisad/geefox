"""GeeFox Desktop storage facade composing domain repositories over SQLite/MySQL/PostgreSQL."""

from __future__ import annotations

import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable

from geefox_actuator.models.events import utc_now_iso

from backend.db_adapter import (
    DEFAULT_STORAGE_CONFIG,
    DBConnection,
    DatabaseAdapter,
    describe_storage_engine,
    load_storage_config,
    mask_storage_config,
    save_storage_config,
)
from backend.repos import (
    ProxiesStoreMixin,
    RecordsStoreMixin,
    RulesStoreMixin,
    RuntimesStoreMixin,
    SchedulesStoreMixin,
    TasksStoreMixin,
)
from backend.extension_bridge import normalize_extension_config
from backend.runtime_providers import (
    DesktopBrowserPool,
    browser_executable_file,
    create_provider_from_profile,
    discover_local_browsers,
    probe_browser_profile,
    runtime_connection_mode,
)
from geefox_actuator.browser.fingerprint import normalize_fingerprint_config, read_profile_seed
from backend.store_common import (
    DEFAULT_CAPTURE_STEP_SCREENSHOTS,
    DEFAULT_RUNTIME_PRIORITY,
    DEFAULT_SCHEDULER_SETTINGS,
    DEFAULT_TASK_PARALLELISM,
    DataSourceGroup,
    LOCAL_RUNTIME_FEATURES,
    MAX_RULE_VERSIONS,
    MAX_TASK_PARALLELISM,
    MIGRATION_TABLES,
    NON_MANUAL_DATA_SOURCES,
    OUTPUT_TARGET_SECRET_FIELDS,
    RUNTIME_DESCRIPTIONS,
    RUNTIME_FEATURES,
    RUNTIME_NAMES,
    RUNTIME_TAGS,
    TAB_ISOLATION,
    VALID_MISFIRE_GRACE_MINUTES,
    VALID_OUTPUT_TARGET_KINDS,
    VALID_RECURRING_MISFIRE_POLICIES,
    VALID_STARTUP_CATCHUP_DELAYS,
    build_workflow_preview,
    extract_target_domain,
    normalize_rule_tags,
    parse_rule_tags,
    read_workflow,
    select_default_runtime_id,
)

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


class DesktopStore(
    RulesStoreMixin,
    TasksStoreMixin,
    SchedulesStoreMixin,
    ProxiesStoreMixin,
    RecordsStoreMixin,
    RuntimesStoreMixin,
):
    def __init__(self, data_dir: str | Path, *, report_boot_stage: Callable[[str], None] | None = None) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "desktop.db"
        self._lock = threading.RLock()
        self._browser_installations: dict[str, dict[str, Any]] = {}
        self.storage_warning: str | None = None
        if report_boot_stage is not None:
            report_boot_stage("browsers")
        self.refresh_browser_installations()
        configured = load_storage_config(self.data_dir)
        self._configured_storage = dict(configured)
        self._db = DatabaseAdapter(self.data_dir, configured)
        try:
            self._init_db()
        except Exception as exc:
            if self._db.engine == "sqlite":
                raise
            self.storage_warning = f"无法连接配置的 {describe_storage_engine(configured)}（{exc}），已临时回退至本地 SQLite。"
            self._db = DatabaseAdapter(self.data_dir, {**DEFAULT_STORAGE_CONFIG, "engine": "sqlite"})
            self._init_db()

    @property
    def engine(self) -> str:
        return self._db.engine

    @property
    def storage_config(self) -> dict[str, Any]:
        return dict(self._db.config)

    def refresh_browser_installations(self) -> None:
        self._browser_installations = discover_local_browsers()

    def _connect(self) -> DBConnection:
        return self._db.connect()

    def _ensure_schema_on(self, adapter: DatabaseAdapter, *, seed_if_empty: bool = True) -> None:
        t = adapter.t
        pk = adapter.pk_str
        s_str = adapter.short_str
        l_txt = adapter.long_text
        flt = adapter.float_type
        big = adapter.bigint_type

        with closing(adapter.connect()) as conn:
            with conn:
                adapter.ensure_sqlite_wal(conn)
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("schema_meta")} (
                        meta_key {pk} PRIMARY KEY,
                        meta_value {s_str} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("runtime_profiles")} (
                        id {pk} PRIMARY KEY,
                        name {s_str} NOT NULL,
                        kind {pk} NOT NULL,
                        logo_key {pk} NOT NULL,
                        tag {s_str} NOT NULL,
                        is_default INTEGER NOT NULL DEFAULT 0,
                        summary {l_txt} NOT NULL,
                        features_json {l_txt} NOT NULL,
                        executable_path {l_txt} NOT NULL,
                        connection_mode {pk} NOT NULL DEFAULT 'launch',
                        cdp_endpoint {l_txt} NOT NULL,
                        user_data_dir {l_txt} NOT NULL,
                        tab_isolation {l_txt} NOT NULL,
                        headless INTEGER NOT NULL DEFAULT 1,
                        proxy_url {s_str} NOT NULL DEFAULT '',
                        fingerprint_config_json {l_txt},
                        last_probe_json {l_txt} NOT NULL,
                        updated_at {pk} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("rules")} (
                        id {pk} PRIMARY KEY,
                        name {s_str} NOT NULL,
                        description {l_txt} NOT NULL,
                        target_domain {s_str} NOT NULL,
                        runtime_id {pk} NOT NULL,
                        node_count INTEGER NOT NULL,
                        group_name {s_str} NOT NULL DEFAULT '',
                        tags_json {l_txt} NOT NULL DEFAULT '[]',
                        current_version INTEGER NOT NULL DEFAULT 1,
                        last_run_id {pk},
                        last_run_status {pk} NOT NULL DEFAULT 'idle',
                        last_run_rows INTEGER NOT NULL DEFAULT 0,
                        last_run_at {pk},
                        workflow_json {l_txt} NOT NULL,
                        created_at {pk} NOT NULL,
                        updated_at {pk} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("task_runs")} (
                        run_id {pk} PRIMARY KEY,
                        rule_id {pk} NOT NULL,
                        rule_name {s_str} NOT NULL,
                        runtime_id {pk} NOT NULL,
                        runtime_name {s_str} NOT NULL,
                        status {pk} NOT NULL,
                        progress_text {s_str} NOT NULL,
                        total_steps INTEGER NOT NULL DEFAULT 0,
                        completed_steps INTEGER NOT NULL DEFAULT 0,
                        total_rows INTEGER NOT NULL DEFAULT 0,
                        duration_ms {flt} NOT NULL DEFAULT 0,
                        error_message {l_txt},
                        workflow_snapshot_json {l_txt} NOT NULL,
                        traces_json {l_txt} NOT NULL,
                        datasets_json {l_txt} NOT NULL,
                        started_at {pk} NOT NULL,
                        finished_at {pk},
                        execution_started_at {pk},
                        request_json {l_txt},
                        trigger_source {pk} NOT NULL DEFAULT 'manual',
                        schedule_id {pk},
                        schedule_name {s_str},
                        queue_seq {big} NOT NULL DEFAULT 0
                    )
                    """
                )
                if adapter.engine == "sqlite":
                    conn.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS {t("desktop_settings")} (
                            key TEXT PRIMARY KEY,
                            value INTEGER NOT NULL
                        )
                        """
                    )
                else:
                    conn.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS {t("desktop_settings")} (
                            { "`key`" if adapter.engine == "mysql" else '"key"' } {pk} PRIMARY KEY,
                            value INTEGER NOT NULL
                        )
                        """
                    )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("agent_conversations")} (
                        id {pk} NOT NULL,
                        rule_id {pk} NOT NULL,
                        title {s_str} NOT NULL,
                        messages_json {l_txt} NOT NULL,
                        message_count INTEGER NOT NULL DEFAULT 0,
                        last_status {pk} NOT NULL DEFAULT 'idle',
                        preview {l_txt} NOT NULL,
                        created_at {pk} NOT NULL,
                        updated_at {pk} NOT NULL,
                        PRIMARY KEY (rule_id, id)
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("scheduled_jobs")} (
                        id {pk} PRIMARY KEY,
                        name {s_str} NOT NULL,
                        rule_id {pk} NOT NULL,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        status {pk} NOT NULL DEFAULT 'active',
                        mode {pk} NOT NULL,
                        config_json {l_txt} NOT NULL,
                        summary_text {s_str} NOT NULL DEFAULT '',
                        timezone {pk} NOT NULL DEFAULT 'local',
                        runtime_id {pk},
                        inputs_json {l_txt} NOT NULL,
                        headless INTEGER,
                        overlap_policy {pk} NOT NULL DEFAULT 'skip',
                        misfire_policy {pk} NOT NULL DEFAULT 'skip',
                        misfire_grace_sec INTEGER NOT NULL DEFAULT 1800,
                        next_run_at {pk},
                        last_triggered_at {pk},
                        last_trigger_status {pk},
                        last_run_id {pk},
                        last_error {l_txt},
                        run_count INTEGER NOT NULL DEFAULT 0,
                        skip_count INTEGER NOT NULL DEFAULT 0,
                        created_by {pk} NOT NULL DEFAULT 'user',
                        created_at {pk} NOT NULL,
                        updated_at {pk} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("desktop_preferences")} (
                        { "`key`" if adapter.engine == "mysql" else ('"key"' if adapter.engine == "postgresql" else "key") } {pk} PRIMARY KEY,
                        value_json {l_txt} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("missed_schedule_alerts")} (
                        schedule_id {pk} PRIMARY KEY,
                        schedule_name {s_str} NOT NULL,
                        rule_id {pk} NOT NULL,
                        rule_name {s_str} NOT NULL,
                        mode {pk} NOT NULL,
                        scheduled_at {pk} NOT NULL,
                        missed_count INTEGER NOT NULL DEFAULT 1,
                        reason {pk} NOT NULL DEFAULT 'startup',
                        detected_at {pk} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("output_target_profiles")} (
                        id {pk} PRIMARY KEY,
                        name {s_str} NOT NULL,
                        kind {pk} NOT NULL,
                        config_json {l_txt} NOT NULL,
                        is_default INTEGER NOT NULL DEFAULT 0,
                        created_at {pk} NOT NULL,
                        updated_at {pk} NOT NULL
                    )
                    """
                )
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("emitted_records")} (
                        id {pk} PRIMARY KEY,
                        run_id {pk} NOT NULL,
                        rule_id {pk} NOT NULL,
                        rule_name {s_str} NOT NULL,
                        schedule_id {pk},
                        trigger_source {pk} NOT NULL DEFAULT 'manual',
                        node_id {pk} NOT NULL,
                        dataset_name {pk} NOT NULL,
                        record_index INTEGER NOT NULL DEFAULT 0,
                        payload_json {l_txt} NOT NULL,
                        preview_text {s_str} NOT NULL DEFAULT '',
                        deliveries_json {l_txt} NOT NULL,
                        has_delivery_error INTEGER NOT NULL DEFAULT 0,
                        emitted_at {pk} NOT NULL,
                        cache_refs_json {l_txt}
                    )
                    """
                )

                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("proxy_profiles")} (
                        id {pk} PRIMARY KEY,
                        name {s_str} NOT NULL,
                        protocol {pk} NOT NULL,
                        host {s_str} NOT NULL,
                        port INTEGER NOT NULL,
                        username {s_str} NOT NULL DEFAULT '',
                        password {s_str} NOT NULL DEFAULT '',
                        bypass {l_txt} NOT NULL,
                        group_name {s_str} NOT NULL DEFAULT '',
                        enabled INTEGER NOT NULL DEFAULT 1,
                        is_default INTEGER NOT NULL DEFAULT 0,
                        last_test_json {l_txt} NOT NULL,
                        created_at {pk} NOT NULL,
                        updated_at {pk} NOT NULL
                    )
                    """
                )

                # Legacy column migrations (existing SQLite desktop.db upgrades)
                rt_columns = adapter.table_columns(conn, "runtime_profiles")
                if "connection_mode" not in rt_columns:
                    self._migrate_runtime_modes(conn, adapter)
                if "fingerprint_config_json" not in rt_columns:
                    conn.execute(f"ALTER TABLE {t('runtime_profiles')} ADD COLUMN fingerprint_config_json {l_txt}")
                    conn.execute(f"UPDATE {t('runtime_profiles')} SET fingerprint_config_json = '{{}}' WHERE fingerprint_config_json IS NULL")

                task_columns = adapter.table_columns(conn, "task_runs")
                if "execution_started_at" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN execution_started_at {pk}")
                    conn.execute(f"UPDATE {t('task_runs')} SET execution_started_at = started_at WHERE status != 'queued'")
                if "request_json" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN request_json {l_txt}")
                if "trigger_source" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN trigger_source {pk} NOT NULL DEFAULT 'manual'")
                if "schedule_id" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN schedule_id {pk}")
                if "schedule_name" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN schedule_name {s_str}")
                if "queue_seq" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN queue_seq {big} NOT NULL DEFAULT 0")
                    if adapter.engine == "sqlite":
                        conn.execute(f"UPDATE {t('task_runs')} SET queue_seq = rowid WHERE queue_seq = 0")
                if "proxy_mode" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN proxy_mode {pk} NOT NULL DEFAULT 'inherit'")
                if "proxy_id" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN proxy_id {pk}")
                if "proxy_name" not in task_columns:
                    conn.execute(f"ALTER TABLE {t('task_runs')} ADD COLUMN proxy_name {s_str}")

                sch_columns = adapter.table_columns(conn, "scheduled_jobs")
                if "failure_policy_json" not in sch_columns:
                    conn.execute(f"ALTER TABLE {t('scheduled_jobs')} ADD COLUMN failure_policy_json {l_txt}")
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("task_failure_notifications")} (
                        run_id {pk} NOT NULL, profile_id {pk} NOT NULL, channel_order INTEGER NOT NULL,
                        profile_name {s_str}, status {pk} NOT NULL, error_message {l_txt},
                        PRIMARY KEY (run_id, profile_id)
                    )
                    """
                )
                if "proxy_mode" not in sch_columns:
                    conn.execute(f"ALTER TABLE {t('scheduled_jobs')} ADD COLUMN proxy_mode {pk} NOT NULL DEFAULT 'inherit'")
                if "proxy_id" not in sch_columns:
                    conn.execute(f"ALTER TABLE {t('scheduled_jobs')} ADD COLUMN proxy_id {pk}")

                rule_columns = adapter.table_columns(conn, "rules")
                if "group_name" not in rule_columns:
                    conn.execute(f"ALTER TABLE {t('rules')} ADD COLUMN group_name {s_str} NOT NULL DEFAULT ''")
                if "tags_json" not in rule_columns:
                    conn.execute(f"ALTER TABLE {t('rules')} ADD COLUMN tags_json {l_txt} NOT NULL DEFAULT '[]'")
                if "current_version" not in rule_columns:
                    conn.execute(f"ALTER TABLE {t('rules')} ADD COLUMN current_version INTEGER NOT NULL DEFAULT 1")
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {t("rule_versions")} (
                        id {pk} PRIMARY KEY,
                        rule_id {pk} NOT NULL,
                        version INTEGER NOT NULL,
                        name {s_str} NOT NULL,
                        description {l_txt} NOT NULL,
                        node_count INTEGER NOT NULL,
                        source {pk} NOT NULL DEFAULT 'manual',
                        note {s_str} NOT NULL DEFAULT '',
                        workflow_json {l_txt} NOT NULL,
                        created_at {pk} NOT NULL
                    )
                    """
                )

                rec_columns = adapter.table_columns(conn, "emitted_records")
                if "cache_refs_json" not in rec_columns:
                    conn.execute(f"ALTER TABLE {t('emitted_records')} ADD COLUMN cache_refs_json {l_txt}")

                # Indexes across all 3 engines
                adapter.create_index_safe(conn, "task_runs_status_idx", "task_runs", "status")
                adapter.create_index_safe(conn, "idx_task_failure_notify_status", "task_failure_notifications", "status")
                adapter.create_index_safe(conn, "idx_task_runs_schedule_status", "task_runs", "schedule_id, status")
                adapter.create_index_safe(conn, "idx_task_runs_queue_seq", "task_runs", "queue_seq")
                adapter.create_index_safe(conn, "agent_conversations_rule_idx", "agent_conversations", "rule_id, updated_at")
                adapter.create_index_safe(conn, "idx_scheduled_jobs_due", "scheduled_jobs", "enabled, status, next_run_at")
                adapter.create_index_safe(conn, "idx_scheduled_jobs_rule", "scheduled_jobs", "rule_id")
                adapter.create_index_safe(conn, "idx_emitted_records_time", "emitted_records", "emitted_at")
                adapter.create_index_safe(conn, "idx_emitted_records_rule_ds", "emitted_records", "rule_id, dataset_name, emitted_at")
                adapter.create_index_safe(conn, "idx_emitted_records_run", "emitted_records", "run_id, record_index")
                adapter.create_index_safe(conn, "idx_proxy_profiles_enabled_default", "proxy_profiles", "enabled, is_default")
                adapter.create_index_safe(conn, "idx_proxy_profiles_group", "proxy_profiles", "group_name")
                adapter.create_index_safe(conn, "idx_rule_versions_rule_ver", "rule_versions", "rule_id, version")
                adapter.create_index_safe(conn, "idx_rules_group_name", "rules", "group_name")

                # SQLite-only historical migrations and normalizations
                conn.execute(
                    f"""
                    UPDATE {t("runtime_profiles")} SET connection_mode = 'local-cdp', last_probe_json = '{{}}'
                    WHERE kind IN ('local-chrome', 'local-edge') AND connection_mode = 'connect'
                    """,
                )
                conn.execute(
                    f"""
                    UPDATE {t("runtime_profiles")} SET connection_mode = 'launch', last_probe_json = '{{}}'
                    WHERE kind = 'cloakbrowser' AND connection_mode != 'launch'
                    """,
                )
                conn.execute(
                    f"""
                    UPDATE {t("runtime_profiles")} SET connection_mode = 'connect', headless = 0
                    WHERE kind = 'extension-bridge' AND (connection_mode != 'connect' OR headless != 0)
                    """,
                )
                for runtime_id, tag in RUNTIME_TAGS.items():
                    conn.execute(
                        f"UPDATE {t('runtime_profiles')} SET tag = ? WHERE id = ? AND tag != ?",
                        (tag, runtime_id, tag),
                    )

                if seed_if_empty:
                    count = conn.execute(f"SELECT COUNT(*) FROM {t('runtime_profiles')}").fetchone()[0]
                    if count == 0:
                        self._seed_initial_data(conn, adapter)
                    else:
                        self._ensure_extension_bridge_runtime(conn, adapter)

                if adapter.engine == "sqlite":
                    version = conn.execute("PRAGMA user_version").fetchone()[0]
                    if version == 0:
                        self._migrate_task_history(conn)
                    if version < 2:
                        conn.execute(f"UPDATE {t('runtime_profiles')} SET tab_isolation = ?", (TAB_ISOLATION,))
                        for rule_id, _, legacy in _legacy_seed_workflows():
                            row = conn.execute(f"SELECT workflow_json FROM {t('rules')} WHERE id = ?", (rule_id,)).fetchone()
                            if row and json.loads(row["workflow_json"]) == legacy:
                                fixed = _upgrade_sample(legacy)
                                conn.execute(
                                    f"UPDATE {t('rules')} SET name = ?, description = ?, workflow_json = ? WHERE id = ?",
                                    (fixed["name"], fixed["description"], json.dumps(fixed, ensure_ascii=False), rule_id),
                                )
                    if version < 6:
                        conn.execute("PRAGMA user_version = 6")
                adapter.upsert(
                    conn,
                    "schema_meta",
                    ("meta_key",),
                    {"meta_key": "schema_version", "meta_value": "6"},
                )

    def _init_db(self) -> None:
        with self._lock:
            self._ensure_schema_on(self._db, seed_if_empty=True)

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
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"UPDATE {self._db.t('task_failure_notifications')} SET status = 'unknown', error_message = ? WHERE status = 'sending'",
                ("发送期间服务中断，送达状态未知。",),
            )
            active_rows = conn.execute(
                f"""
                SELECT run_id, completed_steps, total_steps, datasets_json, trigger_source, request_json
                FROM {tbl_tasks}
                WHERE status IN ('running', 'pausing', 'paused')
                """
            ).fetchall()
            for r in active_rows:
                if r["trigger_source"] == "schedule":
                    self._enqueue_failure_notifications(conn, r["run_id"], r["request_json"])
                try:
                    datasets = json.loads(r["datasets_json"] or "{}")
                    total_rows = sum(
                        len(v) for v in datasets.values() if isinstance(v, list)
                    ) if isinstance(datasets, dict) else 0
                except Exception:
                    total_rows = 0
                progress = f"{int(r['completed_steps'] or 0)} / {int(r['total_steps'] or 0)} 步 · 执行中断"
                conn.execute(
                    f"""
                    UPDATE {tbl_tasks}
                    SET status = 'failed', progress_text = ?, total_rows = ?,
                        error_message = ?, finished_at = ?, request_json = NULL
                    WHERE run_id = ?
                    """,
                    (progress, total_rows, reason, now, r["run_id"]),
                )
                conn.execute(
                    f"UPDATE {tbl_rules} SET last_run_status = 'failed', last_run_rows = ? WHERE last_run_id = ?",
                    (total_rows, r["run_id"]),
                )

    def _migrate_runtime_modes(self, conn: DBConnection, adapter: DatabaseAdapter) -> None:
        tbl_rt = adapter.t("runtime_profiles")
        conn.execute(f"ALTER TABLE {tbl_rt} ADD COLUMN connection_mode {adapter.pk_str} NOT NULL DEFAULT 'launch'")
        default_endpoints = {"rt_local_chrome": "http://127.0.0.1:9222", "rt_local_edge": "http://127.0.0.1:9223"}
        for row in conn.execute(f"SELECT * FROM {tbl_rt}").fetchall():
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
                f"""
                UPDATE {tbl_rt} SET connection_mode = ?, summary = ?, tag = ?, features_json = ?,
                    tab_isolation = ?, user_data_dir = ?, last_probe_json = '{{}}' WHERE id = ?
                """,
                ("connect" if use_cdp else "launch", RUNTIME_DESCRIPTIONS.get(row["kind"], row["summary"]),
                 tag, json.dumps(features, ensure_ascii=False) if features is not None else row["features_json"],
                 TAB_ISOLATION, profile_dir, row["id"]),
            )

    def _ensure_extension_bridge_runtime(self, conn: DBConnection, adapter: DatabaseAdapter | None = None) -> None:
        adp = adapter or self._db
        tbl_rt = adp.t("runtime_profiles")
        exists = conn.execute(f"SELECT 1 FROM {tbl_rt} WHERE id = 'rt_extension_bridge'").fetchone()
        if exists is not None:
            return
        now = utc_now_iso()
        conn.execute(
            f"""
            INSERT INTO {tbl_rt} (
                id, name, kind, logo_key, tag, is_default, summary, features_json,
                executable_path, connection_mode, cdp_endpoint, user_data_dir, tab_isolation,
                headless, proxy_url, fingerprint_config_json, last_probe_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rt_extension_bridge",
                RUNTIME_NAMES["rt_extension_bridge"],
                "extension-bridge",
                "geefox",
                RUNTIME_TAGS["rt_extension_bridge"],
                0,
                RUNTIME_DESCRIPTIONS["extension-bridge"],
                json.dumps(RUNTIME_FEATURES["extension-bridge"], ensure_ascii=False),
                "",
                "connect",
                "",
                "",
                TAB_ISOLATION,
                0,
                "",
                json.dumps(normalize_extension_config(None), ensure_ascii=False),
                "{}",
                now,
            ),
        )

    def _seed_initial_data(self, conn: DBConnection, adapter: DatabaseAdapter | None = None) -> None:
        adp = adapter or self._db
        tbl_rt = adp.t("runtime_profiles")
        tbl_rules = adp.t("rules")
        now = utc_now_iso()
        profiles_dir = self.data_dir / "profiles"

        default_runtime_id = select_default_runtime_id(self._browser_installations)
        runtime_defaults = [
            ("rt_local_edge", "local-edge", "edge", RUNTIME_TAGS["rt_local_edge"], int(default_runtime_id == "rt_local_edge"),
             "launch", "http://127.0.0.1:9223", str(profiles_dir / "edge-profile"), 1, "{}"),
            ("rt_local_chrome", "local-chrome", "chrome", RUNTIME_TAGS["rt_local_chrome"], int(default_runtime_id == "rt_local_chrome"),
             "launch", "http://127.0.0.1:9222", str(profiles_dir / "chrome-profile"), 1, "{}"),
            ("rt_cloakbrowser", "cloakbrowser", "cloak", RUNTIME_TAGS["rt_cloakbrowser"], int(default_runtime_id == "rt_cloakbrowser"),
             "launch", "", str(profiles_dir / "cloak-profile-01"), 1, "{}"),
            ("rt_extension_bridge", "extension-bridge", "geefox", RUNTIME_TAGS["rt_extension_bridge"], int(default_runtime_id == "rt_extension_bridge"),
             "connect", "", "", 0, json.dumps(normalize_extension_config(None), ensure_ascii=False)),
        ]
        runtimes = [
            {
                "id": runtime_id, "name": RUNTIME_NAMES[runtime_id], "kind": kind, "logo_key": logo, "tag": tag, "is_default": default,
                "summary": RUNTIME_DESCRIPTIONS[kind],
                "features": RUNTIME_FEATURES[kind],
                "executable_path": "",
                "connection_mode": conn_mode,
                "cdp_endpoint": endpoint,
                "user_data_dir": user_data_dir,
                "tab_isolation": TAB_ISOLATION,
                "headless": headless_flag,
                "proxy_url": "",
                "fingerprint_config_json": fp_json,
            }
            for runtime_id, kind, logo, tag, default, conn_mode, endpoint, user_data_dir, headless_flag, fp_json in runtime_defaults
        ]

        for rt in runtimes:
            conn.execute(
                f"""
                INSERT INTO {tbl_rt} (
                    id, name, kind, logo_key, tag, is_default, summary, features_json,
                    executable_path, connection_mode, cdp_endpoint, user_data_dir, tab_isolation,
                    headless, proxy_url, fingerprint_config_json, last_probe_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    rt["connection_mode"],
                    rt["cdp_endpoint"],
                    rt["user_data_dir"],
                    rt["tab_isolation"],
                    rt["headless"],
                    rt["proxy_url"],
                    rt["fingerprint_config_json"],
                    "{}",
                    now,
                ),
            )

        for rule_id, runtime_id, workflow in _seed_workflows():
            conn.execute(
                f"""
                INSERT INTO {tbl_rules} (id, name, description, target_domain, runtime_id, node_count,
                    workflow_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rule_id, workflow["name"], workflow.get("description", ""), extract_target_domain(workflow),
                 runtime_id, len(workflow["nodes"]), json.dumps(workflow, ensure_ascii=False), now, now),
            )


    # ── Storage Engine Configuration & Migration ─────────────────────────────

    def storage_status(self) -> dict[str, Any]:
        table_counts: dict[str, int] = {}
        with self._lock, closing(self._connect()) as conn:
            for tbl in MIGRATION_TABLES:
                row = conn.execute(f"SELECT count(*) AS cnt FROM {self._db.t(tbl)}").fetchone()
                table_counts[tbl] = int(row["cnt"] or 0) if row else 0
        return {
            "config": mask_storage_config(self._configured_storage),
            "activeEngine": self._db.engine,
            "activeSummary": describe_storage_engine(self._db.config),
            "warning": self.storage_warning,
            "tableCounts": table_counts,
            "dbPath": str(self.db_path) if self._db.engine == "sqlite" else None,
        }

    def reconfigure_storage(
        self,
        new_config: dict[str, Any],
        *,
        migrate_data: bool = True,
    ) -> dict[str, Any]:
        from backend.db_adapter import normalize_storage_config

        table_pks: dict[str, tuple[str, ...]] = {
            "schema_meta": ("meta_key",),
            "runtime_profiles": ("id",),
            "rules": ("id",),
            "rule_versions": ("id",),
            "task_runs": ("run_id",),
            "task_failure_notifications": ("run_id", "profile_id"),
            "desktop_settings": ("key",),
            "desktop_preferences": ("key",),
            "agent_conversations": ("rule_id", "id"),
            "scheduled_jobs": ("id",),
            "missed_schedule_alerts": ("schedule_id",),
            "output_target_profiles": ("id",),
            "emitted_records": ("id",),
            "proxy_profiles": ("id",),
        }

        existing = load_storage_config(self.data_dir)
        fallback_pw = (
            existing.get("password", "")
            if new_config.get("engine") == existing.get("engine")
            and new_config.get("host", existing.get("host")) == existing.get("host")
            and new_config.get("username", existing.get("username")) == existing.get("username")
            else ""
        )
        normalized = normalize_storage_config(new_config, fallback_password=fallback_pw)
        DatabaseAdapter.test_connection(normalized, self.data_dir)

        new_adapter = DatabaseAdapter(self.data_dir, normalized)
        self._ensure_schema_on(new_adapter, seed_if_empty=not migrate_data)

        migrated_counts: dict[str, int] = {}
        with self._lock:
            if migrate_data:
                with closing(self._connect()) as src_conn, closing(new_adapter.connect()) as dst_conn:
                    with dst_conn:
                        for tbl in MIGRATION_TABLES:
                            pks = table_pks[tbl]
                            src_tbl = self._db.t(tbl)
                            rows = src_conn.execute(f"SELECT * FROM {src_tbl}").fetchall()
                            count = 0
                            for r in rows:
                                cols = list(r.keys())
                                payload = {c: r[c] for c in cols}
                                new_adapter.upsert(dst_conn, tbl, pks, payload)
                                count += 1
                            migrated_counts[tbl] = count

            saved = save_storage_config(self.data_dir, normalized)
            self._configured_storage = dict(saved)
            self._db = DatabaseAdapter(self.data_dir, saved)
            self.db_path = self._db.db_path
            self.storage_warning = None

        status = self.storage_status()
        status["migratedCounts"] = migrated_counts
        return status

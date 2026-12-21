"""Task queue, history, settings, and failure notification repository mixin."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timezone
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit
import uuid

from geefox_actuator.browser.fingerprint import normalize_fingerprint_config, read_profile_seed
from geefox_actuator.models.events import utc_now_iso

from backend.db_adapter import DBConnection
from backend.extension_bridge import normalize_extension_config
from backend.runtime_providers import browser_executable_file, runtime_connection_mode
from backend.store_common import (
    DEFAULT_CAPTURE_STEP_SCREENSHOTS,
    DEFAULT_SCHEDULER_SETTINGS,
    DEFAULT_TASK_PARALLELISM,
    DataSourceGroup,
    MAX_TASK_PARALLELISM,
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
    read_workflow,
)

class TasksStoreMixin:
    def list_tasks(self) -> list[dict[str, Any]]:
        return self.task_page()["tasks"]

    def max_parallel_tasks(self) -> int:
        tbl = self._db.t("desktop_settings")
        kcol = self._db._ident("key")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT value FROM {tbl} WHERE {kcol} = 'task_parallelism'").fetchone()
            return max(1, min(MAX_TASK_PARALLELISM, row["value"])) if row else DEFAULT_TASK_PARALLELISM

    def set_max_parallel_tasks(self, value: int) -> None:
        if not 1 <= value <= MAX_TASK_PARALLELISM:
            raise ValueError("任务并发上限超出范围。")
        with self._lock, closing(self._connect()) as conn, conn:
            self._db.upsert(conn, "desktop_settings", ("key",), {"key": "task_parallelism", "value": int(value)})

    def _bool_setting(self, key: str, default: bool) -> bool:
        tbl = self._db.t("desktop_settings")
        kcol = self._db._ident("key")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT value FROM {tbl} WHERE {kcol} = ?", (key,)).fetchone()
            return bool(row["value"]) if row is not None else default

    def _set_bool_setting(self, key: str, enabled: bool) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            self._db.upsert(conn, "desktop_settings", ("key",), {"key": key, "value": int(enabled)})

    def capture_step_screenshots(self) -> bool:
        return self._bool_setting("capture_step_screenshots", DEFAULT_CAPTURE_STEP_SCREENSHOTS)

    def set_capture_step_screenshots(self, enabled: bool) -> None:
        self._set_bool_setting("capture_step_screenshots", enabled)

    def skip_agent_run_data(self) -> bool:
        return self._bool_setting("skip_agent_run_data", True)

    def set_skip_agent_run_data(self, enabled: bool) -> None:
        self._set_bool_setting("skip_agent_run_data", enabled)

    @staticmethod
    def _coerce_scheduler_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
        merged = {**DEFAULT_SCHEDULER_SETTINGS, **(raw if isinstance(raw, dict) else {})}
        policy = merged.get("recurringMisfirePolicy")
        if policy not in VALID_RECURRING_MISFIRE_POLICIES:
            policy = DEFAULT_SCHEDULER_SETTINGS["recurringMisfirePolicy"]
        grace = merged.get("misfireGraceMinutes")
        if isinstance(grace, bool) or not isinstance(grace, int) or not (0 <= grace <= 10080):
            grace = DEFAULT_SCHEDULER_SETTINGS["misfireGraceMinutes"]
        delay = merged.get("startupCatchupDelaySec")
        if isinstance(delay, bool) or not isinstance(delay, int) or not (0 <= delay <= 300):
            delay = DEFAULT_SCHEDULER_SETTINGS["startupCatchupDelaySec"]
        return {
            "recurringMisfirePolicy": policy,
            "misfireGraceMinutes": grace,
            "detectSleepWakeMisfire": bool(merged.get("detectSleepWakeMisfire")),
            "startupCatchupDelaySec": delay,
        }

    def get_or_create_extension_pair_token(self) -> str:
        tbl = self._db.t("desktop_preferences")
        kcol = self._db._ident("key")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(
                f"SELECT value_json FROM {tbl} WHERE {kcol} = 'extension_pair_token'"
            ).fetchone()
            if row is not None:
                try:
                    parsed = json.loads(row["value_json"])
                    token = str((parsed or {}).get("token") or "").strip()
                    if token:
                        return token
                except Exception:
                    pass
            token = secrets.token_urlsafe(32)
            self._db.upsert(
                conn,
                "desktop_preferences",
                ("key",),
                {"key": "extension_pair_token", "value_json": json.dumps({"token": token})},
            )
            return token

    def scheduler_settings(self) -> dict[str, Any]:
        tbl = self._db.t("desktop_preferences")
        kcol = self._db._ident("key")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"SELECT value_json FROM {tbl} WHERE {kcol} = 'scheduler_policy'"
            ).fetchone()
        if row is None:
            return dict(DEFAULT_SCHEDULER_SETTINGS)
        try:
            parsed = json.loads(row["value_json"])
        except Exception:
            parsed = None
        return self._coerce_scheduler_settings(parsed)

    def set_scheduler_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        candidate = {**self.scheduler_settings(), **(patch or {})}
        policy = candidate.get("recurringMisfirePolicy")
        if policy not in VALID_RECURRING_MISFIRE_POLICIES:
            raise ValueError("周期计划离线错过策略无效。")
        grace = candidate.get("misfireGraceMinutes")
        if isinstance(grace, bool) or not isinstance(grace, int) or not (0 <= grace <= 10080):
            raise ValueError("自动补跑宽限时长必须为 0–10080 的整数分钟。")
        sleep_wake = candidate.get("detectSleepWakeMisfire")
        if not isinstance(sleep_wake, bool):
            raise ValueError("休眠唤醒迟到检测开关必须为布尔值。")
        delay = candidate.get("startupCatchupDelaySec")
        if isinstance(delay, bool) or not isinstance(delay, int) or not (0 <= delay <= 300):
            raise ValueError("启动/唤醒补跑缓冲延迟必须为 0–300 的整数秒。")
        cleaned = {
            "recurringMisfirePolicy": policy,
            "misfireGraceMinutes": grace,
            "detectSleepWakeMisfire": sleep_wake,
            "startupCatchupDelaySec": delay,
        }
        with self._lock, closing(self._connect()) as conn, conn:
            self._db.upsert(
                conn,
                "desktop_preferences",
                ("key",),
                {"key": "scheduler_policy", "value_json": json.dumps(cleaned, ensure_ascii=False)},
            )
        return cleaned

    def active_task_count(self) -> int:
        table = self._db.t("task_runs")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT count(*) FROM {table} WHERE status IN ('queued', 'running', 'pausing', 'paused')").fetchone()
            return int(row[0])

    def task_page(self, *, page: int = 1, page_size: int = 10, query: str = "", status: str | None = None) -> dict[str, Any]:
        query = query.strip().lower()
        tbl_tasks = self._db.t("task_runs")
        criteria: list[str] = []
        parameters: list[str] = []
        if query:
            pat = self._db.escape_like(query)
            sched_expr = self._db.like_expr("coalesce(schedule_name, '')")
            criteria.append(
                f"({self._db.like_expr('run_id')} OR {self._db.like_expr('rule_name')} "
                f"OR {self._db.like_expr('runtime_name')} OR {sched_expr})"
            )
            parameters.extend((pat, pat, pat, pat))
        if status is not None:
            criteria.append("status = ?")
            parameters.append(status)
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        with self._lock, closing(self._connect()) as conn, conn:
            stats = conn.execute(
                f"""
                SELECT count(*) AS total,
                    coalesce(sum(case when status in ('running', 'pausing') then 1 else 0 end), 0) AS running,
                    coalesce(sum(case when status = 'paused' then 1 else 0 end), 0) AS paused,
                    coalesce(sum(case when status = 'queued' then 1 else 0 end), 0) AS queued,
                    coalesce(sum(case when status = 'completed' then 1 else 0 end), 0) AS completed,
                    coalesce(sum(case when status = 'failed' then 1 else 0 end), 0) AS failed,
                    coalesce(sum(total_rows), 0) AS totalRows FROM {tbl_tasks}
                """
            ).fetchone()
            total = conn.execute(f"SELECT count(*) FROM {tbl_tasks} {where}", parameters).fetchone()[0] if criteria else stats["total"]
            page = min(page, max(1, (total + page_size - 1) // page_size))
            rows = conn.execute(
                f"""
                SELECT run_id, rule_id, rule_name, runtime_id, runtime_name, status,
                       progress_text, total_steps, completed_steps, total_rows,
                       duration_ms, error_message, started_at, execution_started_at, finished_at,
                       trigger_source, schedule_id, schedule_name, proxy_mode, proxy_id, proxy_name,
                       CASE WHEN status = 'queued' THEN (SELECT count(*) FROM {tbl_tasks} AS earlier
                           WHERE earlier.status = 'queued' AND earlier.queue_seq <= {tbl_tasks}.queue_seq) END AS queue_position
                FROM {tbl_tasks} {where}
                ORDER BY CASE WHEN status IN ('running', 'pausing', 'paused') THEN 0 WHEN status = 'queued' THEN 1 ELSE 2 END,
                         CASE WHEN status = 'queued' THEN queue_seq END, started_at DESC, queue_seq DESC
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
                    "triggerSource": r["trigger_source"] or "manual",
                    "scheduleId": r["schedule_id"],
                    "scheduleName": r["schedule_name"],
                    "proxyMode": r["proxy_mode"] or "inherit",
                    "proxyId": r["proxy_id"],
                    "proxyName": r["proxy_name"],
                    "queuedAt": r["started_at"],
                    "startedAt": r["execution_started_at"],
                    "queuePosition": r["queue_position"],
                    "finishedAt": r["finished_at"],
                }
                for r in rows
            ]
            return {"tasks": tasks, "page": page, "pageSize": page_size, "total": total, "stats": dict(stats),
                    "maxParallel": self.max_parallel_tasks(), "captureStepScreenshots": self.capture_step_screenshots(),
                    "skipAgentRunData": self.skip_agent_run_data()}

    def get_task(self, run_id: str) -> dict[str, Any]:
        tbl_tasks = self._db.t("task_runs")
        with self._lock, closing(self._connect()) as conn, conn:
            r = conn.execute(
                f"""SELECT *, CASE WHEN status = 'queued' THEN (SELECT count(*) FROM {tbl_tasks} AS earlier
                       WHERE earlier.status = 'queued' AND earlier.queue_seq <= {tbl_tasks}.queue_seq) END AS queue_position
                   FROM {tbl_tasks} WHERE run_id = ?""", (run_id,),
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
                "triggerSource": r["trigger_source"] or "manual",
                "scheduleId": r["schedule_id"],
                "scheduleName": r["schedule_name"],
                "proxyMode": r["proxy_mode"] or "inherit",
                "proxyId": r["proxy_id"],
                "proxyName": r["proxy_name"],
                "workflowSnapshot": read_workflow(r["workflow_snapshot_json"]),
                "failureNotifications": [
                    {"profileId": n["profile_id"], "profileName": n["profile_name"],
                     "status": n["status"], "error": n["error_message"]}
                    for n in conn.execute(
                        f"""SELECT profile_id, profile_name, status, error_message
                            FROM {self._db.t('task_failure_notifications')} WHERE run_id = ? ORDER BY channel_order""",
                        (run_id,),
                    ).fetchall()
                ] if r["trigger_source"] == "schedule" and r["status"] == "failed" else [],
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
        trigger_source: str = "manual",
        schedule_id: str | None = None,
        schedule_name: str | None = None,
        proxy_mode: str = "inherit",
        proxy_id: str | None = None,
        proxy_name: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        total_steps = len([n for n in workflow_snapshot.get("nodes", []) if not n.get("disabled")])
        queued = queued_request is not None
        status = "queued" if queued else "running"
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            seq_row = conn.execute(f"SELECT coalesce(max(queue_seq), 0) AS mx FROM {tbl_tasks}").fetchone()
            next_seq = int(seq_row["mx"] or 0) + 1
            conn.execute(
                f"""
                INSERT INTO {tbl_tasks} (
                    run_id, rule_id, rule_name, runtime_id, runtime_name, status,
                    progress_text, total_steps, completed_steps, total_rows, duration_ms,
                    error_message, workflow_snapshot_json, traces_json, datasets_json,
                    started_at, finished_at, execution_started_at, request_json,
                    trigger_source, schedule_id, schedule_name, queue_seq,
                    proxy_mode, proxy_id, proxy_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, NULL, ?, '[]', '{{}}', ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    trigger_source or "manual",
                    schedule_id,
                    schedule_name,
                    next_seq,
                    proxy_mode or "inherit",
                    proxy_id,
                    proxy_name,
                ),
            )
            conn.execute(
                f"UPDATE {tbl_rules} SET last_run_id = ?, last_run_status = ?, last_run_rows = 0, last_run_at = ? WHERE id = ?",
                (run_id, status, now, rule_id),
            )
        return self.get_task(run_id)

    def claim_next_task(self, limit: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.begin_immediate()
            running = conn.execute(f"SELECT count(*) FROM {tbl_tasks} WHERE status IN ('running', 'pausing', 'paused')").fetchone()[0]
            if running >= limit:
                return None
            row = conn.execute(
                f"SELECT run_id, total_steps, request_json FROM {tbl_tasks} WHERE status = 'queued' ORDER BY queue_seq LIMIT 1",
            ).fetchone()
            if row is None:
                return None
            run_id = row["run_id"]
            now = utc_now_iso()
            progress = f"0 / {int(row['total_steps'] or 0)} 步 · 正在启动浏览器"
            conn.execute(
                f"""UPDATE {tbl_tasks} SET status = 'running', execution_started_at = ?,
                   progress_text = ? WHERE run_id = ?""", (now, progress, run_id),
            )
            conn.execute(f"UPDATE {tbl_rules} SET last_run_status = 'running' WHERE last_run_id = ?", (run_id,))
        return self.get_task(run_id), json.loads(row["request_json"] or "{}")

    def cancel_queued_task(self, run_id: str) -> bool:
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            result = conn.execute(
                f"""UPDATE {tbl_tasks} SET status = 'stopped', progress_text = '已取消排队', finished_at = ?, request_json = NULL
                   WHERE run_id = ? AND status = 'queued'""", (utc_now_iso(), run_id),
            )
            if result.rowcount:
                conn.execute(f"UPDATE {tbl_rules} SET last_run_status = 'stopped' WHERE last_run_id = ?", (run_id,))
            return bool(result.rowcount)

    def task_status(self, run_id: str) -> str | None:
        tbl_tasks = self._db.t("task_runs")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT status FROM {tbl_tasks} WHERE run_id = ?", (run_id,)).fetchone()
            return row["status"] if row is not None else None

    def set_task_state(self, run_id: str, expected: tuple[str, ...], status: str) -> bool:
        placeholders = ", ".join("?" for _ in expected)
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            result = conn.execute(
                f"UPDATE {tbl_tasks} SET status = ? WHERE run_id = ? AND status IN ({placeholders})",
                (status, run_id, *expected),
            )
            if result.rowcount:
                conn.execute(f"UPDATE {tbl_rules} SET last_run_status = ? WHERE last_run_id = ?", (status, run_id))
            return bool(result.rowcount)

    def delete_task(self, run_id: str) -> bool:
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.begin_immediate()
            row = conn.execute(f"SELECT rule_id, status FROM {tbl_tasks} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["status"] not in ("completed", "failed", "stopped"):
                return False
            rule_id = row["rule_id"]
            conn.execute(f"DELETE FROM {self._db.t('task_failure_notifications')} WHERE run_id = ?", (run_id,))
            conn.execute(f"DELETE FROM {tbl_tasks} WHERE run_id = ?", (run_id,))
            latest = conn.execute(
                f"SELECT run_id, status, total_rows, started_at FROM {tbl_tasks} WHERE rule_id = ? ORDER BY queue_seq DESC, started_at DESC LIMIT 1",
                (rule_id,),
            ).fetchone()
            last_run = tuple(latest) if latest is not None else (None, "idle", 0, None)
            conn.execute(
                f"UPDATE {tbl_rules} SET last_run_id = ?, last_run_status = ?, last_run_rows = ?, last_run_at = ? WHERE id = ? AND last_run_id = ?",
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
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        completed_steps = min(completed_steps, total_steps)
        progress = f"{completed_steps} / {total_steps} 步 · {current_label}"
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                UPDATE {tbl_tasks}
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
        tbl_tasks = self._db.t("task_runs")
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"SELECT total_steps, trigger_source, request_json FROM {tbl_tasks} WHERE run_id = ?", (run_id,),
            ).fetchone()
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
                f"""
                UPDATE {tbl_tasks}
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
                if status == "failed" and cur["trigger_source"] == "schedule":
                    self._enqueue_failure_notifications(conn, run_id, cur["request_json"])
                conn.execute(
                    f"UPDATE {tbl_rules} SET last_run_status = ?, last_run_rows = ? WHERE id = ? AND last_run_id = ?",
                    (status, total_rows, rule_id, run_id),
                )
        return self.get_task(run_id)

    def _enqueue_failure_notifications(self, conn: DBConnection, run_id: str, request_json: str | None) -> None:
        ids = json.loads(request_json or "{}").get("failureNotifyProfileIds", [])
        conn.executemany(
            f"""INSERT INTO {self._db.t('task_failure_notifications')} (run_id, profile_id, channel_order, status)
                VALUES (?, ?, ?, 'pending')""",
            [(run_id, profile_id, i) for i, profile_id in enumerate(dict.fromkeys(ids)) if profile_id],
        )

    def claim_failure_notification(self) -> dict[str, Any] | None:
        notices, runs = self._db.t("task_failure_notifications"), self._db.t("task_runs")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.begin_immediate()
            row = conn.execute(
                f"""SELECT n.run_id, n.profile_id, r.schedule_name, r.rule_name, r.error_message
                    FROM {notices} n JOIN {runs} r ON r.run_id = n.run_id
                    WHERE n.status = 'pending' ORDER BY r.finished_at, n.run_id, n.channel_order LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            claimed = conn.execute(
                f"UPDATE {notices} SET status = 'sending' WHERE run_id = ? AND profile_id = ? AND status = 'pending'",
                (row["run_id"], row["profile_id"]),
            )
            return dict(row) if claimed.rowcount else None

    def finish_failure_notification(
        self, run_id: str, profile_id: str, status: str, *, name: str | None = None, error: str | None = None,
    ) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""UPDATE {self._db.t('task_failure_notifications')} SET status = ?, profile_name = ?, error_message = ?
                    WHERE run_id = ? AND profile_id = ? AND status = 'sending'""",
                (status, name, error, run_id, profile_id),
            )


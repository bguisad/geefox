"""Scheduled jobs and missed-schedule alert repository mixin."""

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

class SchedulesStoreMixin:
    def _schedule_select(self) -> str:
        t_jobs = self._db.t("scheduled_jobs")
        t_rules = self._db.t("rules")
        t_rt = self._db.t("runtime_profiles")
        t_runs = self._db.t("task_runs")
        t_px = self._db.t("proxy_profiles")
        return f"""
            SELECT s.*,
                   r.name AS rule_name,
                   r.target_domain AS target_domain,
                   rt.name AS runtime_name,
                   px.name AS proxy_profile_name,
                   tr.status AS last_run_status,
                   tr.total_rows AS last_run_rows,
                   tr.duration_ms AS last_run_duration_ms
            FROM {t_jobs} AS s
            LEFT JOIN {t_rules} AS r ON r.id = s.rule_id
            LEFT JOIN {t_rt} AS rt ON rt.id = s.runtime_id
            LEFT JOIN {t_px} AS px ON px.id = s.proxy_id
            LEFT JOIN {t_runs} AS tr ON tr.run_id = s.last_run_id
        """

    @staticmethod
    def _row_to_schedule(row: Any) -> dict[str, Any]:
        try:
            config = json.loads(row["config_json"] or "{}")
            if not isinstance(config, dict):
                config = {}
        except Exception:
            config = {}
        try:
            inputs = json.loads(row["inputs_json"] or "{}")
            if not isinstance(inputs, dict):
                inputs = {}
        except Exception:
            inputs = {}
        proxy_mode = str(row["proxy_mode"] or "inherit")
        proxy_id = row["proxy_id"]
        if proxy_mode == "default":
            proxy_name: str | None = "使用默认代理"
        elif proxy_mode == "profile":
            proxy_name = row["proxy_profile_name"] or "已删除代理"
        elif proxy_mode == "direct":
            proxy_name = "强制直连"
        else:
            proxy_name = None
        return {
            "id": row["id"],
            "name": row["name"],
            "ruleId": row["rule_id"],
            "ruleName": row["rule_name"] or "已删除流程",
            "targetDomain": row["target_domain"] or "",
            "enabled": bool(row["enabled"]),
            "status": row["status"],
            "mode": row["mode"],
            "config": config,
            "summary": row["summary_text"] or "",
            "timezone": row["timezone"] or "local",
            "runtimeId": row["runtime_id"],
            "runtimeName": row["runtime_name"] if row["runtime_id"] else None,
            "proxyMode": proxy_mode,
            "proxyId": proxy_id,
            "proxyName": proxy_name,
            "inputs": inputs,
            "failureNotifyProfileIds": json.loads(row["failure_policy_json"] or "{}").get("profiles", []),
            "headless": None if row["headless"] is None else bool(row["headless"]),
            "overlapPolicy": row["overlap_policy"] or "skip",
            "misfirePolicy": row["misfire_policy"] or "skip",
            "misfireGraceSec": int(row["misfire_grace_sec"] if row["misfire_grace_sec"] is not None else 1800),
            "nextRunAt": row["next_run_at"],
            "lastTriggeredAt": row["last_triggered_at"],
            "lastTriggerStatus": row["last_trigger_status"],
            "lastRunId": row["last_run_id"],
            "lastRunStatus": row["last_run_status"],
            "lastRunRows": row["last_run_rows"],
            "lastRunDurationMs": row["last_run_duration_ms"],
            "lastError": row["last_error"],
            "runCount": int(row["run_count"] or 0),
            "skipCount": int(row["skip_count"] or 0),
            "createdBy": row["created_by"] or "user",
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_schedules(
        self,
        *,
        rule_id: str | None = None,
        status: str | None = None,
        query: str = "",
    ) -> dict[str, Any]:
        q = query.strip()
        criteria: list[str] = []
        params: list[Any] = []
        if rule_id:
            criteria.append("s.rule_id = ?")
            params.append(rule_id)
        if status and status != "all":
            criteria.append("s.status = ?")
            params.append(status)
        if q:
            like_q = self._db.escape_like(q)
            rname_expr = self._db.like_expr("coalesce(r.name, '')")
            sum_expr = self._db.like_expr("coalesce(s.summary_text, '')")
            criteria.append(
                f"({self._db.like_expr('s.name')} OR {rname_expr} "
                f"OR {sum_expr} OR {self._db.like_expr('s.id')})"
            )
            params.extend((like_q, like_q, like_q, like_q))
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        t_jobs = self._db.t("scheduled_jobs")
        with self._lock, closing(self._connect()) as conn:
            stats_row = conn.execute(
                f"""
                SELECT count(*) AS total,
                       coalesce(sum(case when enabled = 1 and status = 'active' then 1 else 0 end), 0) AS active_count,
                       coalesce(sum(case when status = 'paused' then 1 else 0 end), 0) AS paused_count,
                       coalesce(sum(case when status = 'completed' then 1 else 0 end), 0) AS completed_count,
                       coalesce(sum(case when status = 'missed' then 1 else 0 end), 0) AS missed_count,
                       coalesce(sum(run_count), 0) AS total_runs
                FROM {t_jobs}
                """
            ).fetchone()
            next_row = conn.execute(
                f"""
                SELECT next_run_at
                FROM {t_jobs}
                WHERE enabled = 1 AND status = 'active' AND next_run_at IS NOT NULL
                ORDER BY next_run_at ASC
                LIMIT 1
                """
            ).fetchone()
            rows = conn.execute(
                f"""
                {self._schedule_select()}
                {where}
                ORDER BY CASE WHEN s.enabled = 1 AND s.status = 'active' THEN 0 ELSE 1 END,
                         CASE WHEN s.next_run_at IS NULL THEN 1 ELSE 0 END,
                         s.next_run_at ASC,
                         s.updated_at DESC
                """,
                params,
            ).fetchall()
        stats = {
            "total": int(stats_row["total"] or 0),
            "active": int(stats_row["active_count"] or 0),
            "paused": int(stats_row["paused_count"] or 0),
            "completed": int(stats_row["completed_count"] or 0),
            "missed": int(stats_row["missed_count"] or 0),
            "totalRuns": int(stats_row["total_runs"] or 0),
            "nextRunAt": next_row["next_run_at"] if next_row else None,
        }
        return {"schedules": [self._row_to_schedule(r) for r in rows], "stats": stats}

    def get_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"{self._schedule_select()} WHERE s.id = ?", (schedule_id,)).fetchone()
            if row is None:
                raise KeyError(f"Schedule '{schedule_id}' not found.")
            return self._row_to_schedule(row)

    def create_schedule(
        self,
        *,
        name: str,
        rule_id: str,
        enabled: bool,
        status: str,
        mode: str,
        config: dict[str, Any],
        summary: str,
        timezone_name: str = "local",
        runtime_id: str | None = None,
        inputs: dict[str, Any] | None = None,
        headless: bool | None = None,
        overlap_policy: str = "skip",
        misfire_policy: str = "skip",
        misfire_grace_sec: int = 1800,
        next_run_at: str | None = None,
        created_by: str = "user",
        failure_notify_profile_ids: list[str] | None = None,
        proxy_mode: str = "inherit",
        proxy_id: str | None = None,
        schedule_id: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        sid = schedule_id or f"sch_{uuid.uuid4().hex[:12]}"
        now = created_at or utc_now_iso()
        t_jobs = self._db.t("scheduled_jobs")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                INSERT INTO {t_jobs} (
                    id, name, rule_id, enabled, status, mode, config_json, summary_text,
                    timezone, runtime_id, inputs_json, headless, overlap_policy, misfire_policy,
                    misfire_grace_sec, next_run_at, last_triggered_at, last_trigger_status,
                    last_run_id, last_error, run_count, skip_count, created_by, proxy_mode, proxy_id,
                    created_at, updated_at, failure_policy_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, 0, 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    name,
                    rule_id,
                    1 if enabled else 0,
                    status,
                    mode,
                    json.dumps(config, ensure_ascii=False),
                    summary,
                    timezone_name,
                    runtime_id,
                    json.dumps(inputs or {}, ensure_ascii=False),
                    None if headless is None else (1 if headless else 0),
                    overlap_policy,
                    misfire_policy,
                    int(misfire_grace_sec),
                    next_run_at,
                    created_by,
                    proxy_mode or "inherit",
                    proxy_id,
                    now,
                    now,
                    json.dumps({"profiles": failure_notify_profile_ids or []}),
                ),
            )
        return self.get_schedule(sid)

    def update_schedule(
        self,
        schedule_id: str,
        *,
        name: str,
        rule_id: str,
        enabled: bool,
        status: str,
        mode: str,
        config: dict[str, Any],
        summary: str,
        timezone_name: str = "local",
        runtime_id: str | None = None,
        inputs: dict[str, Any] | None = None,
        headless: bool | None = None,
        overlap_policy: str = "skip",
        misfire_policy: str = "skip",
        misfire_grace_sec: int = 1800,
        next_run_at: str | None = None,
        proxy_mode: str = "inherit",
        proxy_id: str | None = None,
        failure_notify_profile_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        t_jobs = self._db.t("scheduled_jobs")
        t_alerts = self._db.t("missed_schedule_alerts")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"""
                UPDATE {t_jobs}
                SET name = ?, rule_id = ?, enabled = ?, status = ?, mode = ?, config_json = ?,
                    summary_text = ?, timezone = ?, runtime_id = ?, inputs_json = ?, headless = ?,
                    overlap_policy = ?, misfire_policy = ?, misfire_grace_sec = ?,
                    next_run_at = ?, proxy_mode = ?, proxy_id = ?, last_error = NULL, updated_at = ?,
                    failure_policy_json = coalesce(?, failure_policy_json)
                WHERE id = ?
                """,
                (
                    name,
                    rule_id,
                    1 if enabled else 0,
                    status,
                    mode,
                    json.dumps(config, ensure_ascii=False),
                    summary,
                    timezone_name,
                    runtime_id,
                    json.dumps(inputs or {}, ensure_ascii=False),
                    None if headless is None else (1 if headless else 0),
                    overlap_policy,
                    misfire_policy,
                    int(misfire_grace_sec),
                    next_run_at,
                    proxy_mode or "inherit",
                    proxy_id,
                    now,
                    json.dumps({"profiles": failure_notify_profile_ids}) if failure_notify_profile_ids is not None else None,
                    schedule_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Schedule '{schedule_id}' not found.")
            conn.execute(f"DELETE FROM {t_alerts} WHERE schedule_id = ?", (schedule_id,))
        return self.get_schedule(schedule_id)

    def set_schedule_enabled(
        self,
        schedule_id: str,
        enabled: bool,
        *,
        status: str,
        next_run_at: str | None,
    ) -> dict[str, Any]:
        t_jobs = self._db.t("scheduled_jobs")
        t_alerts = self._db.t("missed_schedule_alerts")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"""
                UPDATE {t_jobs}
                SET enabled = ?, status = ?, next_run_at = ?, last_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (1 if enabled else 0, status, next_run_at, utc_now_iso(), schedule_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Schedule '{schedule_id}' not found.")
            conn.execute(f"DELETE FROM {t_alerts} WHERE schedule_id = ?", (schedule_id,))
        return self.get_schedule(schedule_id)

    def delete_schedule(self, schedule_id: str) -> bool:
        t_jobs = self._db.t("scheduled_jobs")
        t_alerts = self._db.t("missed_schedule_alerts")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(f"DELETE FROM {t_alerts} WHERE schedule_id = ?", (schedule_id,))
            cur = conn.execute(f"DELETE FROM {t_jobs} WHERE id = ?", (schedule_id,))
            return cur.rowcount > 0

    def list_due_schedules(self, now_iso: str) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                {self._schedule_select()}
                WHERE s.enabled = 1 AND s.status = 'active'
                  AND s.next_run_at IS NOT NULL AND s.next_run_at <= ?
                ORDER BY s.next_run_at ASC
                """,
                (now_iso,),
            ).fetchall()
            return [self._row_to_schedule(r) for r in rows]

    def get_earliest_next_run_at(self) -> str | None:
        t_jobs = self._db.t("scheduled_jobs")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"""
                SELECT next_run_at FROM {t_jobs}
                WHERE enabled = 1 AND status = 'active' AND next_run_at IS NOT NULL
                ORDER BY next_run_at ASC LIMIT 1
                """
            ).fetchone()
            return str(row["next_run_at"]) if row and row["next_run_at"] else None

    def has_active_run_for_schedule(self, schedule_id: str) -> bool:
        t_runs = self._db.t("task_runs")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"SELECT 1 FROM {t_runs} WHERE schedule_id = ? AND status IN ('queued', 'running', 'pausing', 'paused') LIMIT 1",
                (schedule_id,),
            ).fetchone()
            return row is not None

    def record_schedule_dispatch(
        self,
        schedule_id: str,
        *,
        run_id: str,
        triggered_at: str,
        next_run_at: str | None,
        status: str,
        enabled: bool,
        update_next: bool = True,
    ) -> dict[str, Any]:
        t_jobs = self._db.t("scheduled_jobs")
        t_alerts = self._db.t("missed_schedule_alerts")
        with self._lock, closing(self._connect()) as conn, conn:
            if update_next:
                conn.execute(
                    f"""
                    UPDATE {t_jobs}
                    SET last_triggered_at = ?, last_trigger_status = 'dispatched', last_run_id = ?,
                        last_error = NULL, run_count = run_count + 1,
                        next_run_at = ?, status = ?, enabled = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (triggered_at, run_id, next_run_at, status, 1 if enabled else 0, utc_now_iso(), schedule_id),
                )
            else:
                conn.execute(
                    f"""
                    UPDATE {t_jobs}
                    SET last_triggered_at = ?, last_trigger_status = 'dispatched', last_run_id = ?,
                        last_error = NULL, run_count = run_count + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (triggered_at, run_id, utc_now_iso(), schedule_id),
                )
            conn.execute(f"DELETE FROM {t_alerts} WHERE schedule_id = ?", (schedule_id,))
        return self.get_schedule(schedule_id)

    def record_schedule_skip(
        self,
        schedule_id: str,
        *,
        trigger_status: str,
        triggered_at: str,
        next_run_at: str | None,
        status: str,
        enabled: bool,
        error: str | None = None,
    ) -> dict[str, Any]:
        t_jobs = self._db.t("scheduled_jobs")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                UPDATE {t_jobs}
                SET last_triggered_at = ?, last_trigger_status = ?, last_error = ?,
                    skip_count = skip_count + CASE WHEN ? = 'skipped_overlap' THEN 1 ELSE 0 END,
                    next_run_at = ?, status = ?, enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    triggered_at,
                    trigger_status,
                    error,
                    trigger_status,
                    next_run_at,
                    status,
                    1 if enabled else 0,
                    utc_now_iso(),
                    schedule_id,
                ),
            )
        return self.get_schedule(schedule_id)

    def update_schedule_next_run(
        self,
        schedule_id: str,
        *,
        next_run_at: str | None,
        status: str,
        enabled: bool,
        last_trigger_status: str | None = None,
        last_error: str | None = None,
    ) -> None:
        t_jobs = self._db.t("scheduled_jobs")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                UPDATE {t_jobs}
                SET next_run_at = ?, status = ?, enabled = ?,
                    last_trigger_status = coalesce(?, last_trigger_status),
                    last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_run_at, status, 1 if enabled else 0, last_trigger_status, last_error, utc_now_iso(), schedule_id),
            )

    def upsert_missed_alert(
        self,
        *,
        schedule_id: str,
        schedule_name: str,
        rule_id: str,
        rule_name: str,
        mode: str,
        scheduled_at: str,
        missed_count: int = 1,
        reason: str = "startup",
    ) -> None:
        t_alerts = self._db.t("missed_schedule_alerts")
        clean_count = max(1, int(missed_count))
        now = utc_now_iso()
        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(
                f"SELECT scheduled_at, missed_count FROM {t_alerts} WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
            if existing is not None:
                if existing["scheduled_at"] == scheduled_at:
                    final_count = max(int(existing["missed_count"] or 0), clean_count)
                else:
                    final_count = int(existing["missed_count"] or 0) + clean_count
            else:
                final_count = clean_count
            self._db.upsert(
                conn,
                "missed_schedule_alerts",
                ("schedule_id",),
                {
                    "schedule_id": schedule_id,
                    "schedule_name": schedule_name,
                    "rule_id": rule_id,
                    "rule_name": rule_name,
                    "mode": mode,
                    "scheduled_at": scheduled_at,
                    "missed_count": final_count,
                    "reason": reason,
                    "detected_at": now,
                },
            )

    def list_missed_alerts(self) -> list[dict[str, Any]]:
        t_alerts = self._db.t("missed_schedule_alerts")
        t_jobs = self._db.t("scheduled_jobs")
        t_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT m.schedule_id, s.name AS schedule_name, m.rule_id,
                       coalesce(r.name, m.rule_name) AS rule_name,
                       m.mode, m.scheduled_at, m.missed_count, m.reason, m.detected_at
                FROM {t_alerts} m
                INNER JOIN {t_jobs} s ON s.id = m.schedule_id
                LEFT JOIN {t_rules} r ON r.id = m.rule_id
                ORDER BY m.scheduled_at DESC
                """
            ).fetchall()
        return [
            {
                "scheduleId": row["schedule_id"],
                "scheduleName": row["schedule_name"],
                "ruleId": row["rule_id"],
                "ruleName": row["rule_name"],
                "mode": row["mode"],
                "scheduledAt": row["scheduled_at"],
                "missedCount": int(row["missed_count"] or 1),
                "reason": row["reason"] or "startup",
                "detectedAt": row["detected_at"],
            }
            for row in rows
        ]

    def dismiss_missed_alerts(self, schedule_ids: list[str] | None = None) -> int:
        t_alerts = self._db.t("missed_schedule_alerts")
        with self._lock, closing(self._connect()) as conn, conn:
            if schedule_ids is None:
                cur = conn.execute(f"DELETE FROM {t_alerts}")
                return int(cur.rowcount or 0)
            cleaned = [sid for sid in schedule_ids if isinstance(sid, str) and sid.strip()]
            if not cleaned:
                return 0
            placeholders = ", ".join("?" for _ in cleaned)
            cur = conn.execute(
                f"DELETE FROM {t_alerts} WHERE schedule_id IN ({placeholders})",
                cleaned,
            )
            return int(cur.rowcount or 0)


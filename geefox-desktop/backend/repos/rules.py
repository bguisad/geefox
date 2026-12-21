"""Rules repository mixin with lightweight summaries, group/tag metadata, batch ops, and version history."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from typing import Any
import uuid

from geefox_actuator.models.events import utc_now_iso

from backend.db_adapter import DBConnection
from backend.store_common import (
    MAX_RULE_VERSIONS,
    RUNTIME_NAMES,
    build_workflow_preview,
    canonical_workflow_json,
    extract_target_domain,
    normalize_rule_tags,
    parse_rule_tags,
    read_workflow,
)


def _row_val(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


class RulesStoreMixin:
    """Mixin providing rule CRUD, summary projections, metadata batching, and version snapshots."""

    def list_rules(self, *, include_workflow: bool = True) -> list[dict[str, Any]]:
        runtimes = {r["id"]: r for r in self.list_runtimes()}
        default_rt = next((r for r in runtimes.values() if r["isDefault"]), None)
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            summaries = self._rule_schedule_summaries(conn)
            rows = conn.execute(f"SELECT * FROM {tbl_rules} ORDER BY updated_at DESC").fetchall()
            return [
                self._row_to_rule(
                    r,
                    runtimes,
                    default_rt,
                    summaries.get(r["id"]),
                    include_workflow=include_workflow,
                )
                for r in rows
            ]

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        runtimes = {r["id"]: r for r in self.list_runtimes()}
        default_rt = next((r for r in runtimes.values() if r["isDefault"]), None)
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT * FROM {tbl_rules} WHERE id = ?", (rule_id,)).fetchone()
            if not row:
                raise KeyError(f"Rule '{rule_id}' not found.")
            summaries = self._rule_schedule_summaries(conn, rule_id=rule_id)
            return self._row_to_rule(
                row,
                runtimes,
                default_rt,
                summaries.get(rule_id),
                include_workflow=True,
            )

    def _insert_rule_version_locked(
        self,
        conn: DBConnection,
        *,
        rule_id: str,
        version: int,
        name: str,
        description: str,
        node_count: int,
        source: str,
        note: str,
        workflow_json: str,
        created_at: str,
    ) -> dict[str, Any]:
        tbl_ver = self._db.t("rule_versions")
        version_id = f"rv_{uuid.uuid4().hex[:12]}"
        clean_source = str(source or "manual").strip()[:32] or "manual"
        clean_note = str(note or "").strip()[:240]
        conn.execute(
            f"""
            INSERT INTO {tbl_ver} (
                id, rule_id, version, name, description, node_count,
                source, note, workflow_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                rule_id,
                int(version),
                name,
                description,
                int(node_count),
                clean_source,
                clean_note,
                workflow_json,
                created_at,
            ),
        )
        # Retain only the latest MAX_RULE_VERSIONS snapshots per rule.
        old_rows = conn.execute(
            f"""
            SELECT id FROM {tbl_ver}
            WHERE rule_id = ?
            ORDER BY version DESC, created_at DESC
            """,
            (rule_id,),
        ).fetchall()
        for stale in old_rows[MAX_RULE_VERSIONS:]:
            conn.execute(f"DELETE FROM {tbl_ver} WHERE id = ?", (stale["id"],))
        return {
            "id": version_id,
            "ruleId": rule_id,
            "version": int(version),
            "source": clean_source,
            "note": clean_note,
            "createdAt": created_at,
        }

    def save_rule(
        self,
        workflow: dict[str, Any],
        runtime_id: str | None = None,
        *,
        source: str = "manual",
        note: str = "",
        group_name: str | None = None,
        tags: list[str] | None = None,
        create_version: bool = True,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        rule_id = str(workflow.get("id") or "").strip() or f"rule_{uuid.uuid4().hex[:12]}"
        workflow["id"] = rule_id
        name = str(workflow.get("name") or "").strip() or "未命名流程"
        workflow["name"] = name
        desc = str(workflow.get("description") or "").strip()
        domain = extract_target_domain(workflow)
        node_count = len(workflow.get("nodes", []))
        default_rt = self.get_runtime(runtime_id)
        tbl_rules = self._db.t("rules")
        tbl_ver = self._db.t("rule_versions")
        wf_json = json.dumps(workflow, ensure_ascii=False)
        wf_canon = canonical_workflow_json(workflow)

        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(f"SELECT * FROM {tbl_rules} WHERE id = ?", (rule_id,)).fetchone()
            effective_rt_id = runtime_id or (existing["runtime_id"] if existing else default_rt["id"])
            if existing:
                effective_group = (
                    str(group_name).strip()[:64]
                    if group_name is not None
                    else str(_row_val(existing, "group_name", "") or "")
                )
                effective_tags = (
                    normalize_rule_tags(tags)
                    if tags is not None
                    else parse_rule_tags(_row_val(existing, "tags_json", "[]"))
                )
                prev_version = int(_row_val(existing, "current_version", 1) or 1)
                prev_raw = existing["workflow_json"]
                latest_ver_row = conn.execute(
                    f"""
                    SELECT version, workflow_json FROM {tbl_ver}
                    WHERE rule_id = ?
                    ORDER BY version DESC, created_at DESC
                    LIMIT 1
                    """,
                    (rule_id,),
                ).fetchone()
                if not latest_ver_row:
                    # Seed initial baseline snapshot before applying an update on legacy rules.
                    self._insert_rule_version_locked(
                        conn,
                        rule_id=rule_id,
                        version=prev_version,
                        name=existing["name"],
                        description=existing["description"],
                        node_count=existing["node_count"],
                        source="baseline",
                        note="",
                        workflow_json=prev_raw,
                        created_at=existing["updated_at"],
                    )
                    latest_ver_num = prev_version
                    latest_ver_raw = prev_raw
                else:
                    latest_ver_num = int(latest_ver_row["version"])
                    latest_ver_raw = latest_ver_row["workflow_json"]

                should_create_version = False
                if create_version:
                    # Compare against the latest version snapshot (not draft workflow_json),
                    # because auto-saves may have already persisted draft edits without creating a snapshot.
                    try:
                        latest_canon = canonical_workflow_json(json.loads(latest_ver_raw))
                    except (ValueError, TypeError):
                        latest_canon = latest_ver_raw
                    should_create_version = wf_canon != latest_canon

                next_version = max(prev_version, latest_ver_num) + 1 if should_create_version else prev_version
                conn.execute(
                    f"""
                    UPDATE {tbl_rules}
                    SET name = ?, description = ?, target_domain = ?, runtime_id = ?,
                        node_count = ?, group_name = ?, tags_json = ?, current_version = ?,
                        workflow_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        desc,
                        domain,
                        effective_rt_id,
                        node_count,
                        effective_group,
                        json.dumps(effective_tags, ensure_ascii=False),
                        next_version,
                        wf_json,
                        now,
                        rule_id,
                    ),
                )
                if should_create_version:
                    self._insert_rule_version_locked(
                        conn,
                        rule_id=rule_id,
                        version=next_version,
                        name=name,
                        description=desc,
                        node_count=node_count,
                        source=source,
                        note=note,
                        workflow_json=wf_json,
                        created_at=now,
                    )
            else:
                effective_group = str(group_name or "").strip()[:64]
                effective_tags = normalize_rule_tags(tags) if tags is not None else []
                conn.execute(
                    f"""
                    INSERT INTO {tbl_rules} (
                        id, name, description, target_domain, runtime_id, node_count,
                        group_name, tags_json, current_version,
                        last_run_id, last_run_status, last_run_rows, last_run_at,
                        workflow_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, 'idle', 0, NULL, ?, ?, ?)
                    """,
                    (
                        rule_id,
                        name,
                        desc,
                        domain,
                        effective_rt_id,
                        node_count,
                        effective_group,
                        json.dumps(effective_tags, ensure_ascii=False),
                        wf_json,
                        now,
                        now,
                    ),
                )
                self._insert_rule_version_locked(
                    conn,
                    rule_id=rule_id,
                    version=1,
                    name=name,
                    description=desc,
                    node_count=node_count,
                    source=source,
                    note=note,
                    workflow_json=wf_json,
                    created_at=now,
                )
        return self.get_rule(rule_id)

    def update_rule_meta(
        self,
        rule_id: str,
        *,
        group_name: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        tbl_rules = self._db.t("rules")
        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(f"SELECT * FROM {tbl_rules} WHERE id = ?", (rule_id,)).fetchone()
            if not existing:
                raise KeyError(f"Rule '{rule_id}' not found.")
            next_group = (
                str(group_name).strip()[:64]
                if group_name is not None
                else str(_row_val(existing, "group_name", "") or "")
            )
            next_tags = (
                normalize_rule_tags(tags)
                if tags is not None
                else parse_rule_tags(_row_val(existing, "tags_json", "[]"))
            )
            conn.execute(
                f"UPDATE {tbl_rules} SET group_name = ?, tags_json = ? WHERE id = ?",
                (next_group, json.dumps(next_tags, ensure_ascii=False), rule_id),
            )
        return self.get_rule(rule_id)

    def batch_update_rules_meta(
        self,
        rule_ids: list[str],
        *,
        group_name: str | None = None,
        set_tags: list[str] | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
    ) -> int:
        ids = [str(rid).strip() for rid in rule_ids if str(rid).strip()]
        if not ids:
            return 0
        tbl_rules = self._db.t("rules")
        updated = 0
        with self._lock, closing(self._connect()) as conn, conn:
            for rid in dict.fromkeys(ids):
                row = conn.execute(f"SELECT * FROM {tbl_rules} WHERE id = ?", (rid,)).fetchone()
                if not row:
                    continue
                next_group = (
                    str(group_name).strip()[:64]
                    if group_name is not None
                    else str(_row_val(row, "group_name", "") or "")
                )
                current_tags = parse_rule_tags(_row_val(row, "tags_json", "[]"))
                if set_tags is not None:
                    next_tags = normalize_rule_tags(set_tags)
                else:
                    merged = list(current_tags)
                    if add_tags:
                        merged.extend(add_tags)
                    next_tags = normalize_rule_tags(merged)
                    if remove_tags:
                        drop = {str(t).strip() for t in remove_tags if str(t).strip()}
                        next_tags = [t for t in next_tags if t not in drop]
                conn.execute(
                    f"UPDATE {tbl_rules} SET group_name = ?, tags_json = ? WHERE id = ?",
                    (next_group, json.dumps(next_tags, ensure_ascii=False), rid),
                )
                updated += 1
        return updated

    def delete_rule(self, rule_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(f"DELETE FROM {self._db.t('rule_versions')} WHERE rule_id = ?", (rule_id,))
            conn.execute(f"DELETE FROM {self._db.t('agent_conversations')} WHERE rule_id = ?", (rule_id,))
            conn.execute(f"DELETE FROM {self._db.t('missed_schedule_alerts')} WHERE rule_id = ?", (rule_id,))
            conn.execute(f"DELETE FROM {self._db.t('scheduled_jobs')} WHERE rule_id = ?", (rule_id,))
            cur = conn.execute(f"DELETE FROM {self._db.t('rules')} WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def batch_delete_rules(self, rule_ids: list[str]) -> int:
        ids = [str(rid).strip() for rid in rule_ids if str(rid).strip()]
        if not ids:
            return 0
        deleted = 0
        with self._lock, closing(self._connect()) as conn, conn:
            for rid in dict.fromkeys(ids):
                conn.execute(f"DELETE FROM {self._db.t('rule_versions')} WHERE rule_id = ?", (rid,))
                conn.execute(f"DELETE FROM {self._db.t('agent_conversations')} WHERE rule_id = ?", (rid,))
                conn.execute(f"DELETE FROM {self._db.t('missed_schedule_alerts')} WHERE rule_id = ?", (rid,))
                conn.execute(f"DELETE FROM {self._db.t('scheduled_jobs')} WHERE rule_id = ?", (rid,))
                cur = conn.execute(f"DELETE FROM {self._db.t('rules')} WHERE id = ?", (rid,))
                deleted += cur.rowcount
        return deleted

    def list_rule_versions(self, rule_id: str) -> list[dict[str, Any]]:
        tbl_rules = self._db.t("rules")
        tbl_ver = self._db.t("rule_versions")
        with self._lock, closing(self._connect()) as conn, conn:
            rule = conn.execute(f"SELECT id FROM {tbl_rules} WHERE id = ?", (rule_id,)).fetchone()
            if not rule:
                raise KeyError(f"Rule '{rule_id}' not found.")
            rows = conn.execute(
                f"""
                SELECT * FROM {tbl_ver}
                WHERE rule_id = ?
                ORDER BY version DESC, created_at DESC
                """,
                (rule_id,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    wf = read_workflow(r["workflow_json"])
                    preview = build_workflow_preview(wf)
                except Exception:
                    preview = None
                out.append(
                    {
                        "id": r["id"],
                        "ruleId": r["rule_id"],
                        "version": int(r["version"]),
                        "name": r["name"],
                        "description": r["description"],
                        "nodeCount": int(r["node_count"]),
                        "source": r["source"],
                        "note": r["note"],
                        "createdAt": r["created_at"],
                        "workflowPreview": preview,
                    }
                )
            return out

    def get_rule_version(self, rule_id: str, version_id: str) -> dict[str, Any]:
        tbl_ver = self._db.t("rule_versions")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(
                f"SELECT * FROM {tbl_ver} WHERE rule_id = ? AND id = ?",
                (rule_id, version_id),
            ).fetchone()
            if not row:
                raise KeyError(f"Version '{version_id}' not found for rule '{rule_id}'.")
            wf = read_workflow(row["workflow_json"])
            return {
                "id": row["id"],
                "ruleId": row["rule_id"],
                "version": int(row["version"]),
                "name": row["name"],
                "description": row["description"],
                "nodeCount": int(row["node_count"]),
                "source": row["source"],
                "note": row["note"],
                "createdAt": row["created_at"],
                "workflow": wf,
            }

    def rollback_rule_version(self, rule_id: str, version_id: str) -> dict[str, Any]:
        target = self.get_rule_version(rule_id, version_id)
        wf = dict(target["workflow"])
        wf["id"] = rule_id
        now = utc_now_iso()
        tbl_rules = self._db.t("rules")
        domain = extract_target_domain(wf)
        name = str(wf.get("name") or "").strip() or "未命名流程"
        desc = str(wf.get("description") or "").strip()
        node_count = len(wf.get("nodes", []))
        wf_json = json.dumps(wf, ensure_ascii=False)
        note = f"回滚自 v{target['version']}"

        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(f"SELECT * FROM {tbl_rules} WHERE id = ?", (rule_id,)).fetchone()
            if not existing:
                raise KeyError(f"Rule '{rule_id}' not found.")
            prev_version = int(_row_val(existing, "current_version", 1) or 1)
            next_version = prev_version + 1
            conn.execute(
                f"""
                UPDATE {tbl_rules}
                SET name = ?, description = ?, target_domain = ?,
                    node_count = ?, current_version = ?,
                    workflow_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (name, desc, domain, node_count, next_version, wf_json, now, rule_id),
            )
            self._insert_rule_version_locked(
                conn,
                rule_id=rule_id,
                version=next_version,
                name=name,
                description=desc,
                node_count=node_count,
                source="rollback",
                note=note,
                workflow_json=wf_json,
                created_at=now,
            )
        return self.get_rule(rule_id)

    def _rule_schedule_summaries(
        self, conn: DBConnection, *, rule_id: str | None = None
    ) -> dict[str, dict[str, Any]]:
        tbl_sch = self._db.t("scheduled_jobs")
        where = "WHERE rule_id = ?" if rule_id else ""
        params: tuple[Any, ...] = (rule_id,) if rule_id else ()
        rows = conn.execute(
            f"""
            SELECT rule_id, enabled, status, next_run_at, summary_text
            FROM {tbl_sch}
            {where}
            ORDER BY CASE WHEN next_run_at IS NULL THEN 1 ELSE 0 END, next_run_at ASC
            """,
            params,
        ).fetchall()
        summaries: dict[str, dict[str, Any]] = {}
        for r in rows:
            rid = r["rule_id"]
            item = summaries.setdefault(
                rid,
                {
                    "totalScheduleCount": 0,
                    "activeScheduleCount": 0,
                    "nextScheduledRunAt": None,
                    "nextScheduleSummary": None,
                },
            )
            item["totalScheduleCount"] += 1
            if bool(r["enabled"]) and r["status"] == "active":
                item["activeScheduleCount"] += 1
                if item["nextScheduledRunAt"] is None and r["next_run_at"]:
                    item["nextScheduledRunAt"] = r["next_run_at"]
                    item["nextScheduleSummary"] = r["summary_text"] or None
        return summaries

    @staticmethod
    def _row_to_rule(
        row: sqlite3.Row,
        runtimes: dict[str, dict[str, Any]],
        default_rt: dict[str, Any] | None,
        schedule_summary: dict[str, Any] | None = None,
        *,
        include_workflow: bool = True,
    ) -> dict[str, Any]:
        rt = default_rt or runtimes.get(row["runtime_id"]) or {
            "id": "rt_local_chrome",
            "name": RUNTIME_NAMES["rt_local_chrome"],
            "logoKey": "chrome",
        }
        summary = schedule_summary or {}
        wf = read_workflow(row["workflow_json"])
        item: dict[str, Any] = {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "targetDomain": row["target_domain"],
            "runtimeId": rt["id"],
            "runtimeName": rt["name"],
            "runtimeLogoKey": rt.get("logoKey", "chrome"),
            "nodeCount": row["node_count"],
            "groupName": str(_row_val(row, "group_name", "") or ""),
            "tags": parse_rule_tags(_row_val(row, "tags_json", "[]")),
            "currentVersion": int(_row_val(row, "current_version", 1) or 1),
            "lastRunId": row["last_run_id"],
            "lastRunStatus": row["last_run_status"],
            "lastRunRows": row["last_run_rows"],
            "lastRunAt": row["last_run_at"],
            "activeScheduleCount": summary.get("activeScheduleCount", 0),
            "totalScheduleCount": summary.get("totalScheduleCount", 0),
            "nextScheduledRunAt": summary.get("nextScheduledRunAt"),
            "nextScheduleSummary": summary.get("nextScheduleSummary"),
            "inputs": wf.get("inputs") or [],
            "workflowPreview": build_workflow_preview(wf),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }
        if include_workflow:
            item["workflow"] = wf
        return item

"""Runtime profiles and Agent conversation thread repository mixin."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit
import uuid

from geefox_actuator.browser.fingerprint import normalize_fingerprint_config, read_profile_seed
from geefox_actuator.models.events import utc_now_iso

from backend.db_adapter import DBConnection
from backend.extension_bridge import normalize_extension_config
from backend.runtime_providers import (
    DesktopBrowserPool,
    browser_executable_file,
    create_provider_from_profile,
    probe_browser_profile,
    runtime_connection_mode,
)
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

class RuntimesStoreMixin:
    def list_runtimes(self) -> list[dict[str, Any]]:
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            rows = conn.execute(
                f"""
                SELECT * FROM {tbl_rt}
                ORDER BY CASE id
                    WHEN 'rt_local_edge' THEN 0
                    WHEN 'rt_local_chrome' THEN 1
                    WHEN 'rt_cloakbrowser' THEN 2
                    ELSE 3
                END, id ASC
                """
            ).fetchall()
            return [self._row_to_runtime(r) for r in rows]

    def get_runtime(self, runtime_id: str | None = None) -> dict[str, Any]:
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            if runtime_id:
                row = conn.execute(f"SELECT * FROM {tbl_rt} WHERE id = ?", (runtime_id,)).fetchone()
                if row:
                    return self._row_to_runtime(row)
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            row = conn.execute(f"SELECT * FROM {tbl_rt} WHERE is_default = 1 LIMIT 1").fetchone()
            if not row:
                row = conn.execute(f"SELECT * FROM {tbl_rt} LIMIT 1").fetchone()
            return self._row_to_runtime(row)

    def set_default_runtime(self, runtime_id: str) -> list[dict[str, Any]]:
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            exists = conn.execute(f"SELECT 1 FROM {tbl_rt} WHERE id = ?", (runtime_id,)).fetchone()
            if not exists:
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            conn.execute(f"UPDATE {tbl_rt} SET is_default = CASE WHEN id = ? THEN 1 ELSE 0 END", (runtime_id,))
        return self.list_runtimes()

    def update_runtime(self, runtime_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(f"SELECT * FROM {tbl_rt} WHERE id = ?", (runtime_id,)).fetchone()
            if not cur:
                raise KeyError(f"Runtime profile '{runtime_id}' not found.")
            exe = str(patch.get("executablePath", cur["executable_path"]))
            mode = runtime_connection_mode(cur["kind"], str(patch.get("connectionMode", cur["connection_mode"])))
            cdp = str(patch.get("cdpEndpoint", cur["cdp_endpoint"]))
            udd = str(patch.get("userDataDir", cur["user_data_dir"]))
            iso = str(patch.get("tabIsolation", cur["tab_isolation"]))
            headless = 0 if cur["kind"] == "extension-bridge" else int(bool(patch.get("headless", bool(cur["headless"]))))
            proxy = str(patch.get("proxyUrl", cur["proxy_url"]))

            raw_cur_fp = cur["fingerprint_config_json"] if "fingerprint_config_json" in cur.keys() else "{}"
            try:
                cur_fp_dict = json.loads(raw_cur_fp or "{}")
            except (TypeError, ValueError):
                cur_fp_dict = {}
            cur_fp_norm = normalize_fingerprint_config(cur_fp_dict) if cur["kind"] == "cloakbrowser" else None
            cur_ext_norm = normalize_extension_config(cur_fp_dict) if cur["kind"] == "extension-bridge" else None
            fp_json = raw_cur_fp or "{}"
            fp_changed = False
            next_fp_norm = cur_fp_norm
            next_ext_norm = cur_ext_norm
            if cur["kind"] == "cloakbrowser" and isinstance(patch.get("fingerprintConfig"), dict):
                next_fp_norm = normalize_fingerprint_config(patch["fingerprintConfig"])
                if next_fp_norm != cur_fp_norm:
                    fp_changed = True
                    fp_json = json.dumps(next_fp_norm, ensure_ascii=False)
            elif cur["kind"] == "extension-bridge":
                ext_patch = patch.get("extensionConfig") if isinstance(patch.get("extensionConfig"), dict) else patch.get("fingerprintConfig")
                if isinstance(ext_patch, dict):
                    next_ext_norm = normalize_extension_config(ext_patch)
                    if next_ext_norm != cur_ext_norm or not raw_cur_fp or raw_cur_fp == "{}":
                        fp_changed = True
                        fp_json = json.dumps(next_ext_norm, ensure_ascii=False)

            provider = create_provider_from_profile({
                "kind": cur["kind"], "connectionMode": mode, "executablePath": exe,
                "cdpEndpoint": cdp, "userDataDir": udd,
                "fingerprintConfig": next_fp_norm,
                "extensionConfig": next_ext_norm,
            }, data_dir=self.data_dir)
            provider.validate()
            changed = (
                exe != cur["executable_path"]
                or mode != cur["connection_mode"]
                or cdp != cur["cdp_endpoint"]
                or udd != cur["user_data_dir"]
                or iso != cur["tab_isolation"]
                or headless != int(bool(cur["headless"]))
                or proxy != cur["proxy_url"]
                or fp_changed
            )
            if changed:
                conn.execute(
                    f"""
                    UPDATE {tbl_rt}
                    SET executable_path = ?, connection_mode = ?, cdp_endpoint = ?, user_data_dir = ?,
                        tab_isolation = ?, headless = ?, proxy_url = ?, fingerprint_config_json = ?,
                        last_probe_json = '{{}}', updated_at = ?
                    WHERE id = ?
                    """,
                    (exe, mode, cdp, udd, iso, headless, proxy, fp_json, utc_now_iso(), runtime_id),
                )
        self.refresh_browser_installations()
        return self.get_runtime(runtime_id)

    def clear_stale_executable_path(self, runtime_id: str) -> None:
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(f"SELECT executable_path FROM {tbl_rt} WHERE id = ?", (runtime_id,)).fetchone()
            if not cur:
                return
            exe = str(cur["executable_path"] or "").strip()
            if exe and not browser_executable_file(exe):
                conn.execute(
                    f"UPDATE {tbl_rt} SET executable_path = '', last_probe_json = '{{}}', updated_at = ? WHERE id = ?",
                    (utc_now_iso(), runtime_id),
                )

    async def probe_runtime(
        self,
        runtime_id: str,
        *,
        live_launch: bool = False,
        pool: DesktopBrowserPool | None = None,
        extension_hub: Any = None,
    ) -> dict[str, Any]:
        rt = self.get_runtime(runtime_id)
        report = await probe_browser_profile(
            rt,
            live_launch=live_launch,
            pool=pool,
            data_dir=self.data_dir,
            extension_hub=extension_hub,
        )
        tbl_rt = self._db.t("runtime_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"UPDATE {tbl_rt} SET last_probe_json = ? WHERE id = ? AND updated_at = ?",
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
        fingerprint_config = None
        extension_config = None
        persistent_seed = None
        if kind == "cloakbrowser":
            raw_fp = row["fingerprint_config_json"] if "fingerprint_config_json" in row.keys() else "{}"
            try:
                parsed_fp = json.loads(raw_fp or "{}")
            except (TypeError, ValueError):
                parsed_fp = {}
            fingerprint_config = normalize_fingerprint_config(parsed_fp)
            try:
                udd_str = str(row["user_data_dir"] or "").strip()
                if udd_str:
                    persistent_seed = read_profile_seed(Path(udd_str).expanduser())
            except OSError:
                persistent_seed = None
        elif kind == "extension-bridge":
            raw_ext = row["fingerprint_config_json"] if "fingerprint_config_json" in row.keys() else "{}"
            try:
                parsed_ext = json.loads(raw_ext or "{}")
            except (TypeError, ValueError):
                parsed_ext = {}
            extension_config = normalize_extension_config(parsed_ext)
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
            "headless": False if kind == "extension-bridge" else bool(row["headless"]),
            "proxyUrl": row["proxy_url"],
            "fingerprintConfig": fingerprint_config,
            "extensionConfig": extension_config,
            "persistentSeed": persistent_seed,
            "probe": json.loads(row["last_probe_json"]),
            "installation": installation,
            "updatedAt": row["updated_at"],
        }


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
        tbl = self._db.t("agent_conversations")
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT id, rule_id, title, message_count, last_status, preview, created_at, updated_at
                FROM {tbl}
                WHERE rule_id = ?
                ORDER BY updated_at DESC, id DESC
                """,
                (rule_id,),
            ).fetchall()
        return [self._agent_row_to_summary(row) for row in rows]

    def get_agent_thread(self, rule_id: str, thread_id: str) -> dict[str, Any] | None:
        import json as _json

        tbl = self._db.t("agent_conversations")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"""
                SELECT id, rule_id, title, message_count, last_status, preview, created_at, updated_at, messages_json
                FROM {tbl}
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
        tbl = self._db.t("agent_conversations")
        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(
                f"SELECT created_at FROM {tbl} WHERE rule_id = ? AND id = ?",
                (rule_id, thread_id),
            ).fetchone()
            created_at = str(existing[0]) if existing else now
            self._db.upsert(
                conn,
                "agent_conversations",
                ("rule_id", "id"),
                {
                    "id": thread_id,
                    "rule_id": rule_id,
                    "title": clean_title,
                    "messages_json": messages_json,
                    "message_count": msg_count,
                    "last_status": clean_status,
                    "preview": clean_preview,
                    "created_at": created_at,
                    "updated_at": now,
                },
                update_cols=("title", "messages_json", "message_count", "last_status", "preview", "updated_at"),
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
        tbl = self._db.t("agent_conversations")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"DELETE FROM {tbl} WHERE rule_id = ? AND id = ?",
                (rule_id, thread_id),
            )
            return cur.rowcount > 0


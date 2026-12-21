"""Proxy profiles CRUD, batching, and test-result repository mixin."""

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

class ProxiesStoreMixin:
    @staticmethod
    def _parse_proxy_test_json(raw: Any) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) and parsed else None
        except Exception:
            return None

    @classmethod
    def _row_to_proxy(cls, row: Any, *, include_secrets: bool = False) -> dict[str, Any]:
        pw = str(row["password"] or "")
        return {
            "id": row["id"],
            "name": row["name"],
            "protocol": row["protocol"],
            "host": row["host"],
            "port": int(row["port"]),
            "username": row["username"] or "",
            "password": pw if include_secrets else "",
            "hasPassword": bool(pw),
            "passwordMasked": "••••••" if pw else "",
            "bypass": row["bypass"] or "",
            "groupName": row["group_name"] or "",
            "enabled": bool(row["enabled"]),
            "isDefault": bool(row["is_default"]),
            "lastTest": cls._parse_proxy_test_json(row["last_test_json"]),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_proxies(
        self,
        *,
        enabled_only: bool = False,
        group_name: str | None = None,
        query: str = "",
        include_secrets: bool = False,
    ) -> list[dict[str, Any]]:
        t_px = self._db.t("proxy_profiles")
        criteria: list[str] = []
        params: list[Any] = []
        if enabled_only:
            criteria.append("enabled = 1")
        if group_name and group_name.strip():
            criteria.append("group_name = ?")
            params.append(group_name.strip())
        q = query.strip().lower()
        if q:
            pat = self._db.escape_like(q)
            criteria.append(
                f"({self._db.like_expr('name')} OR {self._db.like_expr('host')} "
                f"OR {self._db.like_expr('group_name')} OR {self._db.like_expr('protocol')})"
            )
            params.extend((pat, pat, pat, pat))
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM {t_px} {where} ORDER BY is_default DESC, enabled DESC, updated_at DESC",
                params,
            ).fetchall()
        return [self._row_to_proxy(r, include_secrets=include_secrets) for r in rows]

    def get_proxy(self, proxy_id: str, *, include_secrets: bool = False) -> dict[str, Any]:
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT * FROM {t_px} WHERE id = ?", (proxy_id,)).fetchone()
        if row is None:
            raise KeyError(f"Proxy '{proxy_id}' not found.")
        return self._row_to_proxy(row, include_secrets=include_secrets)

    def resolve_proxy(self, proxy_id: str | None) -> dict[str, Any] | None:
        pid = str(proxy_id or "").strip()
        if not pid:
            return None
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn:
            if pid == "__default__":
                row = conn.execute(
                    f"SELECT * FROM {t_px} WHERE is_default = 1 AND enabled = 1 LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT * FROM {t_px} WHERE id = ? AND enabled = 1 LIMIT 1",
                    (pid,),
                ).fetchone()
        return self._row_to_proxy(row, include_secrets=True) if row is not None else None

    def list_enabled_proxies_internal(self, group_name: str | None = None) -> list[dict[str, Any]]:
        return self.list_proxies(enabled_only=True, group_name=group_name, include_secrets=True)

    def create_proxy(
        self,
        *,
        name: str = "",
        protocol: str = "http",
        host: str = "",
        port: int = 0,
        username: str = "",
        password: str = "",
        bypass: str = "",
        group_name: str = "",
        enabled: bool = True,
        is_default: bool = False,
    ) -> dict[str, Any]:
        from geefox_actuator.browser.proxy import normalize_proxy_protocol

        norm_proto = normalize_proxy_protocol(protocol)
        clean_host = str(host or "").strip()
        if not clean_host:
            raise ValueError("代理主机地址不能为空。")
        try:
            port_num = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("代理端口必须为整数。") from exc
        if not (1 <= port_num <= 65535):
            raise ValueError("代理端口必须在 1–65535 之间。")
        clean_name = str(name or "").strip() or f"{clean_host}:{port_num}"
        pid = f"px_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            if is_default:
                conn.execute(f"UPDATE {t_px} SET is_default = 0")
            self._db.upsert(
                conn,
                "proxy_profiles",
                ("id",),
                {
                    "id": pid,
                    "name": clean_name[:200],
                    "protocol": norm_proto,
                    "host": clean_host[:240],
                    "port": port_num,
                    "username": str(username or "").strip()[:200],
                    "password": str(password or "")[:240],
                    "bypass": str(bypass or "").strip(),
                    "group_name": str(group_name or "").strip()[:100],
                    "enabled": 1 if enabled else 0,
                    "is_default": 1 if is_default else 0,
                    "last_test_json": "{}",
                    "created_at": now,
                    "updated_at": now,
                },
            )
        return self.get_proxy(pid)

    def update_proxy(
        self,
        proxy_id: str,
        *,
        name: str | None = None,
        protocol: str | None = None,
        host: str | None = None,
        port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        clear_password: bool = False,
        bypass: str | None = None,
        group_name: str | None = None,
        enabled: bool | None = None,
        is_default: bool | None = None,
    ) -> dict[str, Any]:
        from geefox_actuator.browser.proxy import normalize_proxy_protocol

        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT * FROM {t_px} WHERE id = ?", (proxy_id,)).fetchone()
            if row is None:
                raise KeyError(f"Proxy '{proxy_id}' not found.")
            next_proto = row["protocol"] if protocol is None else normalize_proxy_protocol(protocol)
            next_host = str(row["host"] if host is None else host).strip()
            if not next_host:
                raise ValueError("代理主机地址不能为空。")
            next_port = int(row["port"]) if port is None else int(port)
            if not (1 <= next_port <= 65535):
                raise ValueError("代理端口必须在 1–65535 之间。")
            next_user = str(row["username"] if username is None else username).strip()
            if clear_password:
                next_pw = ""
            elif password is not None and password != "":
                next_pw = str(password)
            else:
                next_pw = str(row["password"] or "")
            next_name = str(row["name"] if name is None else name).strip() or f"{next_host}:{next_port}"
            next_bypass = str(row["bypass"] if bypass is None else bypass).strip()
            next_group = str(row["group_name"] if group_name is None else group_name).strip()
            next_enabled = bool(row["enabled"]) if enabled is None else bool(enabled)
            next_default = bool(row["is_default"]) if is_default is None else bool(is_default)

            endpoint_changed = (
                next_proto != row["protocol"]
                or next_host != row["host"]
                or next_port != int(row["port"])
                or next_user != (row["username"] or "")
                or next_pw != (row["password"] or "")
            )
            last_test_json = "{}" if endpoint_changed else (row["last_test_json"] or "{}")

            if next_default:
                conn.execute(f"UPDATE {t_px} SET is_default = 0 WHERE id != ?", (proxy_id,))

            self._db.upsert(
                conn,
                "proxy_profiles",
                ("id",),
                {
                    "id": proxy_id,
                    "name": next_name[:200],
                    "protocol": next_proto,
                    "host": next_host[:240],
                    "port": next_port,
                    "username": next_user[:200],
                    "password": next_pw[:240],
                    "bypass": next_bypass,
                    "group_name": next_group[:100],
                    "enabled": 1 if next_enabled else 0,
                    "is_default": 1 if next_default else 0,
                    "last_test_json": last_test_json,
                    "created_at": row["created_at"],
                    "updated_at": utc_now_iso(),
                },
                update_cols=(
                    "name", "protocol", "host", "port", "username", "password",
                    "bypass", "group_name", "enabled", "is_default", "last_test_json", "updated_at",
                ),
            )
        return self.get_proxy(proxy_id)

    def delete_proxy(self, proxy_id: str) -> bool:
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(f"DELETE FROM {t_px} WHERE id = ?", (proxy_id,))
            return int(cur.rowcount or 0) > 0

    def bulk_set_proxies_enabled(self, proxy_ids: list[str], enabled: bool) -> int:
        cleaned = list(dict.fromkeys(str(pid).strip() for pid in proxy_ids if str(pid).strip()))
        if not cleaned:
            return 0
        t_px = self._db.t("proxy_profiles")
        now = utc_now_iso()
        flag = 1 if enabled else 0
        updated = 0
        with self._lock, closing(self._connect()) as conn, conn:
            for start in range(0, len(cleaned), 400):
                chunk = cleaned[start:start + 400]
                placeholders = ", ".join("?" for _ in chunk)
                cur = conn.execute(
                    f"UPDATE {t_px} SET enabled = ?, updated_at = ? WHERE id IN ({placeholders})",
                    [flag, now, *chunk],
                )
                updated += int(cur.rowcount or 0)
        return updated

    def bulk_delete_proxies(self, proxy_ids: list[str]) -> int:
        cleaned = list(dict.fromkeys(str(pid).strip() for pid in proxy_ids if str(pid).strip()))
        if not cleaned:
            return 0
        t_px = self._db.t("proxy_profiles")
        deleted = 0
        with self._lock, closing(self._connect()) as conn, conn:
            for start in range(0, len(cleaned), 400):
                chunk = cleaned[start:start + 400]
                placeholders = ", ".join("?" for _ in chunk)
                cur = conn.execute(f"DELETE FROM {t_px} WHERE id IN ({placeholders})", chunk)
                deleted += int(cur.rowcount or 0)
        return deleted

    def set_default_proxy(self, proxy_id: str) -> list[dict[str, Any]]:
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT id FROM {t_px} WHERE id = ?", (proxy_id,)).fetchone()
            if row is None:
                raise KeyError(f"Proxy '{proxy_id}' not found.")
            conn.execute(f"UPDATE {t_px} SET is_default = 0")
            conn.execute(
                f"UPDATE {t_px} SET is_default = 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), proxy_id),
            )
        return self.list_proxies()

    def bulk_create_proxies(
        self,
        text: str,
        *,
        default_protocol: str = "http",
        group_name: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        from geefox_actuator.browser.proxy import parse_bulk_proxies

        specs, errors = parse_bulk_proxies(text, default_protocol=default_protocol)
        created: list[dict[str, Any]] = []
        for spec in specs:
            created.append(
                self.create_proxy(
                    name=spec.name or f"{spec.host}:{spec.port}",
                    protocol=spec.protocol,
                    host=spec.host,
                    port=spec.port,
                    username=spec.username,
                    password=spec.password,
                    bypass=spec.bypass,
                    group_name=group_name,
                    enabled=enabled,
                    is_default=False,
                )
            )
        return {"created": created, "errors": errors, "proxies": self.list_proxies()}

    def save_proxy_test_result(self, proxy_id: str, test_result: dict[str, Any]) -> dict[str, Any]:
        t_px = self._db.t("proxy_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"UPDATE {t_px} SET last_test_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(test_result, ensure_ascii=False), utc_now_iso(), proxy_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Proxy '{proxy_id}' not found.")
        return self.get_proxy(proxy_id)


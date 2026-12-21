"""Output target profiles and emitted records repository mixin."""

from __future__ import annotations

import json
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit
import uuid

from geefox_actuator.browser.fingerprint import normalize_fingerprint_config, read_profile_seed
from geefox_actuator.models.events import utc_now_iso

from backend.db_adapter import DBConnection, describe_storage_engine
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

class RecordsStoreMixin:
    @staticmethod
    def _normalize_output_target_config(
        kind: str,
        raw: dict[str, Any] | None,
        *,
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in VALID_OUTPUT_TARGET_KINDS:
            raise ValueError(f"不支持的输出目标类型：{kind}")
        src = dict(raw or {})
        prev = dict(existing or {})
        for field in OUTPUT_TARGET_SECRET_FIELDS.get(kind, ()):
            clear_flag = f"clear{field[0].upper()}{field[1:]}"
            if src.pop(clear_flag, False):
                src[field] = ""
            elif field in src and src[field] not in (None, ""):
                src[field] = str(src[field])
            else:
                src[field] = str(prev.get(field) or "")

        if kind == "kafka":
            raw_servers = src.get("bootstrapServers") or ""
            if isinstance(raw_servers, list):
                servers = ",".join(str(x).strip() for x in raw_servers if str(x).strip())
            else:
                servers = str(raw_servers).strip()
            if not servers:
                raise ValueError("Kafka Bootstrap Servers 不能为空（例如 127.0.0.1:9092）。")
            return {
                "bootstrapServers": servers,
                "topic": str(src.get("topic") or "").strip(),
                "acks": str(src.get("acks") or "all").strip() or "all",
                "compressionType": str(src.get("compressionType") or "none").strip() or "none",
                "securityProtocol": str(src.get("securityProtocol") or "PLAINTEXT").strip() or "PLAINTEXT",
                "saslMechanism": str(src.get("saslMechanism") or "PLAIN").strip() or "PLAIN",
                "saslUsername": str(src.get("saslUsername") or "").strip(),
                "saslPassword": str(src.get("saslPassword") or ""),
            }

        if kind == "rabbitmq":
            url = str(src.get("url") or "").strip()
            host = str(src.get("host") or "").strip()
            if not url and not host:
                raise ValueError("RabbitMQ 请填写 AMQP URL 或主机地址。")
            try:
                port = int(src.get("port") or 5672)
            except (TypeError, ValueError) as exc:
                raise ValueError("RabbitMQ 端口必须为整数。") from exc
            return {
                "url": url,
                "host": host or "127.0.0.1",
                "port": port,
                "virtualHost": str(src.get("virtualHost") or "/").strip() or "/",
                "username": str(src.get("username") or "guest").strip(),
                "password": str(src.get("password") or ""),
                "ssl": bool(src.get("ssl", False)),
                "exchange": str(src.get("exchange") or "").strip(),
                "routingKey": str(src.get("routingKey") or "").strip(),
                "queue": str(src.get("queue") or "").strip(),
                "persistent": bool(src.get("persistent", True)),
            }

        if kind == "redis_stream":
            host = str(src.get("host") or "").strip()
            if not host:
                raise ValueError("Redis Stream 主机地址不能为空。")
            try:
                port = int(src.get("port") or 6379)
                db = int(src.get("db") or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("Redis 端口与 DB 索引必须为整数。") from exc
            raw_max_len = src.get("maxLen")
            max_len: int | None = None
            if raw_max_len not in (None, "", 0, "0"):
                try:
                    max_len = max(1, int(raw_max_len))
                except (TypeError, ValueError) as exc:
                    raise ValueError("Redis Stream maxLen 必须为正整数。") from exc
            return {
                "host": host,
                "port": port,
                "db": db,
                "username": str(src.get("username") or "").strip(),
                "password": str(src.get("password") or ""),
                "ssl": bool(src.get("ssl", False)),
                "streamKey": str(src.get("streamKey") or "").strip(),
                "maxLen": max_len,
            }

        # webhook
        url = str(src.get("url") or "").strip()
        if not url or not url.startswith(("http://", "https://")):
            raise ValueError("Webhook URL 必须以 http:// 或 https:// 开头。")
        headers = src.get("headers") if isinstance(src.get("headers"), dict) else {}
        clean_headers = {str(k).strip(): str(v) for k, v in headers.items() if str(k).strip()}
        try:
            timeout_sec = max(1, min(120, int(src.get("timeoutSec") or 15)))
        except (TypeError, ValueError):
            timeout_sec = 15
        return {
            "url": url,
            "method": "PUT" if str(src.get("method") or "POST").upper() == "PUT" else "POST",
            "headers": clean_headers,
            "authType": str(src.get("authType") or "none").strip() or "none",
            "authHeaderName": str(src.get("authHeaderName") or "X-API-Key").strip() or "X-API-Key",
            "authToken": str(src.get("authToken") or ""),
            "timeoutSec": timeout_sec,
        }

    @staticmethod
    def _mask_output_target_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
        masked = deepcopy(config)
        for field in OUTPUT_TARGET_SECRET_FIELDS.get(kind, ()):
            secret_val = str(masked.pop(field, "") or "")
            cap = f"{field[0].upper()}{field[1:]}"
            masked[f"has{cap}"] = bool(secret_val)
            masked[f"{field}Masked"] = "••••••" if secret_val else ""
            masked[field] = ""
        return masked

    @classmethod
    def _summarize_output_target(cls, kind: str, config: dict[str, Any]) -> str:
        if kind == "kafka":
            topic = f" · {config.get('topic')}" if config.get("topic") else ""
            return f"{config.get('bootstrapServers', '')}{topic}"
        if kind == "rabbitmq":
            dest = config.get("queue") or (f"{config.get('exchange')}/{config.get('routingKey')}" if config.get("exchange") else config.get("routingKey"))
            suffix = f" · {dest}" if dest else ""
            if config.get("url"):
                return f"AMQP URL{suffix}"
            return f"{config.get('host', '127.0.0.1')}:{config.get('port', 5672)}{config.get('virtualHost', '/')}{suffix}"
        if kind == "redis_stream":
            stream = f" · {config.get('streamKey')}" if config.get("streamKey") else ""
            return f"{config.get('host', '127.0.0.1')}:{config.get('port', 6379)}/{config.get('db', 0)}{stream}"
        if kind == "webhook":
            return f"{config.get('method', 'POST')} {config.get('url', '')}"
        return ""

    @classmethod
    def _row_to_output_target(cls, row: Any, *, include_secrets: bool = False) -> dict[str, Any]:
        kind = str(row["kind"])
        try:
            cfg = json.loads(row["config_json"] or "{}")
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        exposed_cfg = deepcopy(cfg) if include_secrets else cls._mask_output_target_config(kind, cfg)
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": kind,
            "config": exposed_cfg,
            "summary": cls._summarize_output_target(kind, cfg),
            "isDefault": bool(row["is_default"]),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_output_targets(
        self,
        *,
        kind: str | None = None,
        include_secrets: bool = False,
    ) -> list[dict[str, Any]]:
        t_targets = self._db.t("output_target_profiles")
        criteria: list[str] = []
        params: list[Any] = []
        if kind and kind != "all":
            criteria.append("kind = ?")
            params.append(kind)
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM {t_targets} {where} ORDER BY kind ASC, is_default DESC, updated_at DESC",
                params,
            ).fetchall()
        return [self._row_to_output_target(r, include_secrets=include_secrets) for r in rows]

    def get_output_target(self, target_id: str, *, include_secrets: bool = False) -> dict[str, Any]:
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT * FROM {t_targets} WHERE id = ?", (target_id,)).fetchone()
        if row is None:
            raise KeyError(f"Output target '{target_id}' not found.")
        return self._row_to_output_target(row, include_secrets=include_secrets)

    def resolve_output_target(self, target_id: str | None, kind: str) -> dict[str, Any] | None:
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn:
            row = None
            if target_id:
                row = conn.execute(
                    f"SELECT * FROM {t_targets} WHERE id = ? AND kind = ?",
                    (target_id, kind),
                ).fetchone()
            if row is None and not target_id:
                row = conn.execute(
                    f"SELECT * FROM {t_targets} WHERE kind = ? ORDER BY is_default DESC, created_at ASC LIMIT 1",
                    (kind,),
                ).fetchone()
        return self._row_to_output_target(row, include_secrets=True) if row is not None else None

    def configured_output_target_kinds(self) -> list[str]:
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(f"SELECT DISTINCT kind FROM {t_targets}").fetchall()
        return [str(r["kind"]) for r in rows if r["kind"] in VALID_OUTPUT_TARGET_KINDS]

    def create_output_target(
        self,
        *,
        name: str,
        kind: str,
        config: dict[str, Any],
        is_default: bool = False,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("连接器名称不能为空。")
        normalized_cfg = self._normalize_output_target_config(kind, config)
        tid = f"otgt_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            has_existing = conn.execute(
                f"SELECT 1 FROM {t_targets} WHERE kind = ? LIMIT 1",
                (kind,),
            ).fetchone()
            effective_default = bool(is_default or has_existing is None)
            if effective_default:
                conn.execute(f"UPDATE {t_targets} SET is_default = 0 WHERE kind = ?", (kind,))
            self._db.upsert(
                conn,
                "output_target_profiles",
                ("id",),
                {
                    "id": tid,
                    "name": clean_name[:240],
                    "kind": kind,
                    "config_json": json.dumps(normalized_cfg, ensure_ascii=False),
                    "is_default": 1 if effective_default else 0,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        return self.get_output_target(tid)

    def update_output_target(
        self,
        target_id: str,
        *,
        name: str | None = None,
        config: dict[str, Any] | None = None,
        is_default: bool | None = None,
    ) -> dict[str, Any]:
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT * FROM {t_targets} WHERE id = ?", (target_id,)).fetchone()
            if row is None:
                raise KeyError(f"Output target '{target_id}' not found.")
            kind = str(row["kind"])
            existing_cfg = json.loads(row["config_json"] or "{}")
            clean_name = row["name"] if name is None else name.strip()
            if not clean_name:
                raise ValueError("连接器名称不能为空。")
            next_cfg = (
                existing_cfg
                if config is None
                else self._normalize_output_target_config(kind, config, existing=existing_cfg)
            )
            next_default = bool(row["is_default"]) if is_default is None else bool(is_default)
            if next_default:
                conn.execute(f"UPDATE {t_targets} SET is_default = 0 WHERE kind = ? AND id != ?", (kind, target_id))
            self._db.upsert(
                conn,
                "output_target_profiles",
                ("id",),
                {
                    "id": target_id,
                    "name": clean_name[:240],
                    "kind": kind,
                    "config_json": json.dumps(next_cfg, ensure_ascii=False),
                    "is_default": 1 if next_default else 0,
                    "created_at": row["created_at"],
                    "updated_at": utc_now_iso(),
                },
                update_cols=("name", "config_json", "is_default", "updated_at"),
            )
        return self.get_output_target(target_id)

    def delete_output_target(self, target_id: str) -> bool:
        t_targets = self._db.t("output_target_profiles")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT kind, is_default FROM {t_targets} WHERE id = ?", (target_id,)).fetchone()
            if row is None:
                return False
            cur = conn.execute(f"DELETE FROM {t_targets} WHERE id = ?", (target_id,))
            if bool(row["is_default"]):
                replacement = conn.execute(
                    f"SELECT id FROM {t_targets} WHERE kind = ? ORDER BY created_at ASC LIMIT 1",
                    (row["kind"],),
                ).fetchone()
                if replacement is not None:
                    conn.execute(f"UPDATE {t_targets} SET is_default = 1 WHERE id = ?", (replacement["id"],))
            return int(cur.rowcount or 0) > 0


    @staticmethod
    def _summarize_record_payload(payload: Any) -> str:
        if isinstance(payload, dict):
            parts: list[str] = []
            for k, v in payload.items():
                if len(parts) >= 4:
                    break
                if isinstance(v, (dict, list)):
                    text = json.dumps(v, ensure_ascii=False, default=str)
                elif v is None:
                    continue
                else:
                    text = str(v).replace("\n", " ").strip()
                if not text:
                    continue
                if len(text) > 48:
                    text = text[:45] + "..."
                parts.append(f"{k}: {text}")
            joined = " · ".join(parts) if parts else json.dumps(payload, ensure_ascii=False, default=str)
        elif isinstance(payload, list):
            joined = json.dumps(payload, ensure_ascii=False, default=str)
        else:
            joined = "" if payload is None else str(payload)
        joined = joined.replace("\r", " ").replace("\n", " ").strip()
        return joined[:217] + "..." if len(joined) > 220 else joined

    @staticmethod
    def _delivery_receipt_key(receipt: dict[str, Any]) -> str:
        kind = str(receipt.get("kind") or "")
        target_id = str(receipt.get("targetId") or "").strip()
        if target_id:
            return f"{kind}:id:{target_id}"
        return f"{kind}:dest:{receipt.get('destination') or ''}"

    @classmethod
    def _compute_has_delivery_error(cls, deliveries: list[dict[str, Any]]) -> int:
        latest: dict[str, dict[str, Any]] = {}
        for item in deliveries:
            if not isinstance(item, dict):
                continue
            latest[cls._delivery_receipt_key(item)] = item
        return 1 if any(d.get("status") == "error" for d in latest.values()) else 0

    @staticmethod
    def _parse_cache_refs(raw: Any) -> list[dict[str, Any]]:
        try:
            parsed = json.loads(raw or "[]")
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict) and item.get("key")]
        except Exception:
            pass
        return []

    @classmethod
    def _row_to_emitted_record(cls, row: Any, *, include_payload: bool = True) -> dict[str, Any]:
        try:
            payload = json.loads(row["payload_json"] or "null")
        except Exception:
            payload = row["payload_json"]
        try:
            deliveries = json.loads(row["deliveries_json"] or "[]")
            if not isinstance(deliveries, list):
                deliveries = []
        except Exception:
            deliveries = []
        try:
            raw_cache_refs = row["cache_refs_json"]
        except (KeyError, IndexError, TypeError):
            raw_cache_refs = None
        cache_refs = cls._parse_cache_refs(raw_cache_refs)
        trigger_source = row["trigger_source"] or "manual"
        out = {
            "id": row["id"],
            "runId": row["run_id"],
            "ruleId": row["rule_id"],
            "ruleName": row["rule_name"],
            "scheduleId": row["schedule_id"],
            "triggerSource": trigger_source,
            "sourceGroup": trigger_source if trigger_source in NON_MANUAL_DATA_SOURCES else "manual",
            "nodeId": row["node_id"],
            "datasetName": row["dataset_name"],
            "recordIndex": int(row["record_index"] or 0),
            "previewText": row["preview_text"] or "",
            "deliveries": deliveries,
            "hasDeliveryError": bool(row["has_delivery_error"]),
            "emittedAt": row["emitted_at"],
            "cacheRefs": cache_refs,
        }
        if include_payload:
            out["payload"] = payload
        return out

    def insert_emitted_records(
        self,
        *,
        run_id: str,
        rule_id: str,
        rule_name: str,
        schedule_id: str | None = None,
        trigger_source: str = "manual",
        node_id: str,
        dataset_name: str,
        items: list[Any],
        deliveries: list[dict[str, Any]] | None = None,
        emitted_at: str | None = None,
        cache_refs_per_item: list[list[dict[str, Any]]] | None = None,
    ) -> list[str]:
        if not items:
            return []
        ts = emitted_at or utc_now_iso()
        deliveries_list = [d for d in (deliveries or []) if isinstance(d, dict)]
        has_err = self._compute_has_delivery_error(deliveries_list)
        deliveries_raw = json.dumps(deliveries_list, ensure_ascii=False, default=str)
        clean_rule = (rule_name or rule_id or "未命名流程")[:240]
        clean_ds = (dataset_name or "default")[:180]
        clean_src = (trigger_source or "manual")[:48]
        t_rec = self._db.t("emitted_records")
        rows_to_insert: list[tuple[Any, ...]] = []
        record_ids: list[str] = []
        for idx, item in enumerate(items):
            rec_id = f"rec_{uuid.uuid4().hex[:12]}"
            record_ids.append(rec_id)
            item_refs = (
                cache_refs_per_item[idx]
                if cache_refs_per_item is not None and idx < len(cache_refs_per_item)
                else []
            )
            refs_clean = [r for r in item_refs if isinstance(r, dict) and r.get("key")]
            rows_to_insert.append(
                (
                    rec_id,
                    run_id,
                    rule_id,
                    clean_rule,
                    schedule_id,
                    clean_src,
                    node_id,
                    clean_ds,
                    idx,
                    json.dumps(item, ensure_ascii=False, default=str),
                    self._summarize_record_payload(item),
                    deliveries_raw,
                    has_err,
                    ts,
                    json.dumps(refs_clean, ensure_ascii=False, default=str),
                )
            )
        with self._lock, closing(self._connect()) as conn, conn:
            conn.executemany(
                f"""
                INSERT INTO {t_rec} (
                    id, run_id, rule_id, rule_name, schedule_id, trigger_source,
                    node_id, dataset_name, record_index, payload_json, preview_text,
                    deliveries_json, has_delivery_error, emitted_at, cache_refs_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
        return record_ids

    def attach_emitted_record_cache_refs(self, updates: dict[str, list[dict[str, Any]]]) -> int:
        if not updates:
            return 0
        t_rec = self._db.t("emitted_records")
        updated = 0
        with self._lock, closing(self._connect()) as conn, conn:
            for record_id, extra_refs in updates.items():
                if not extra_refs:
                    continue
                row = conn.execute(f"SELECT cache_refs_json FROM {t_rec} WHERE id = ?", (record_id,)).fetchone()
                if row is None:
                    continue
                existing = self._parse_cache_refs(row["cache_refs_json"])
                merged: list[dict[str, Any]] = []
                seen: set[tuple[str, str]] = set()
                for ref in [*existing, *extra_refs]:
                    if not isinstance(ref, dict):
                        continue
                    key = str(ref.get("key") or "").strip()
                    if not key:
                        continue
                    pid = str(ref.get("profileId") or "").strip()
                    pair = (pid, key)
                    if pair in seen:
                        continue
                    seen.add(pair)
                    merged.append(ref)
                if len(merged) != len(existing):
                    conn.execute(
                        f"UPDATE {t_rec} SET cache_refs_json = ? WHERE id = ?",
                        (json.dumps(merged, ensure_ascii=False, default=str), record_id),
                    )
                    updated += 1
        return updated

    @staticmethod
    def _parse_date_bound(raw: str | None, *, end_of_day: bool = False) -> str | None:
        if not raw or not str(raw).strip():
            return None
        val = str(raw).strip()
        try:
            if len(val) == 10 and val[4] == "-" and val[7] == "-":
                dt = datetime.strptime(val, "%Y-%m-%d")
                if end_of_day:
                    dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
                return dt.astimezone().astimezone(timezone.utc).isoformat()
            parsed = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            return val

    def _build_emitted_where(
        self,
        *,
        query: str = "",
        rule_id: str | None = None,
        dataset_name: str | None = None,
        run_id: str | None = None,
        trigger_source: str | None = None,
        source_group: DataSourceGroup | None = None,
        has_delivery_error: bool | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> tuple[str, list[Any]]:
        criteria: list[str] = []
        params: list[Any] = []
        if rule_id and rule_id != "all":
            criteria.append("rule_id = ?")
            params.append(rule_id)
        if dataset_name and dataset_name != "all":
            criteria.append("dataset_name = ?")
            params.append(dataset_name)
        if run_id:
            criteria.append("run_id = ?")
            params.append(run_id)
        if trigger_source and trigger_source != "all":
            criteria.append("trigger_source = ?")
            params.append(trigger_source)
        if source_group == "manual":
            criteria.append("trigger_source NOT IN (?, ?)")
            params.extend(NON_MANUAL_DATA_SOURCES)
        elif source_group is not None:
            criteria.append("trigger_source = ?")
            params.append(source_group)
        if has_delivery_error is True:
            criteria.append("has_delivery_error = 1")
        elif has_delivery_error is False:
            criteria.append("has_delivery_error = 0")
        bound_from = self._parse_date_bound(date_from, end_of_day=False)
        bound_to = self._parse_date_bound(date_to, end_of_day=True)
        if bound_from:
            criteria.append("emitted_at >= ?")
            params.append(bound_from)
        if bound_to:
            criteria.append("emitted_at <= ?")
            params.append(bound_to)
        q = query.strip()
        if q:
            like_q = self._db.escape_like(q)
            criteria.append(
                f"({self._db.like_expr('preview_text')} OR {self._db.like_expr('payload_json')} "
                f"OR {self._db.like_expr('rule_name')} OR {self._db.like_expr('dataset_name')} "
                f"OR {self._db.like_expr('run_id')})"
            )
            params.extend((like_q, like_q, like_q, like_q, like_q))
        where = f"WHERE {' AND '.join(criteria)}" if criteria else ""
        return where, params

    def query_emitted_records(
        self,
        *,
        query: str = "",
        rule_id: str | None = None,
        dataset_name: str | None = None,
        run_id: str | None = None,
        trigger_source: str | None = None,
        source_group: DataSourceGroup | None = None,
        has_delivery_error: bool | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        t_rec = self._db.t("emitted_records")
        where, params = self._build_emitted_where(
            query=query,
            rule_id=rule_id,
            dataset_name=dataset_name,
            run_id=run_id,
            trigger_source=trigger_source,
            source_group=source_group,
            has_delivery_error=has_delivery_error,
            date_from=date_from,
            date_to=date_to,
        )
        local_today_utc = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as conn:
            stats_row = conn.execute(
                f"""
                SELECT count(*) AS total_records,
                       coalesce(sum(case when emitted_at >= ? then 1 else 0 end), 0) AS today_records,
                       coalesce(sum(case when has_delivery_error = 1 then 1 else 0 end), 0) AS delivery_errors
                FROM {t_rec}
                """,
                (local_today_utc,),
            ).fetchone()
            ds_count_row = conn.execute(
                f"SELECT count(*) AS cnt FROM (SELECT rule_id, dataset_name FROM {t_rec} GROUP BY rule_id, dataset_name) AS ds"
            ).fetchone()
            rule_rows = conn.execute(
                f"""
                SELECT rule_id, max(rule_name) AS rule_name, count(*) AS cnt
                FROM {t_rec}
                GROUP BY rule_id
                ORDER BY cnt DESC, rule_name ASC
                """
            ).fetchall()
            ds_rows = conn.execute(
                f"""
                SELECT dataset_name, rule_id, count(*) AS cnt
                FROM {t_rec}
                GROUP BY dataset_name, rule_id
                ORDER BY cnt DESC, dataset_name ASC
                """
            ).fetchall()
            total_row = conn.execute(f"SELECT count(*) AS cnt FROM {t_rec} {where}", params).fetchone()
            page_rows = conn.execute(
                f"""
                SELECT * FROM {t_rec}
                {where}
                ORDER BY emitted_at DESC, record_index DESC
                LIMIT ? OFFSET ?
                """,
                [*params, max(1, min(200, int(limit))), max(0, int(offset))],
            ).fetchall()

            columns: list[str] = []
            if rule_id or dataset_name:
                sample_rows = page_rows[:100]
                seen_cols: set[str] = set()
                for row in sample_rows:
                    try:
                        parsed = json.loads(row["payload_json"] or "null")
                    except Exception:
                        parsed = None
                    if isinstance(parsed, dict):
                        for k in parsed.keys():
                            key_str = str(k)
                            if key_str not in seen_cols:
                                seen_cols.add(key_str)
                                columns.append(key_str)
                                if len(columns) >= 24:
                                    break
                    if len(columns) >= 24:
                        break

        return {
            "records": [self._row_to_emitted_record(r, include_payload=True) for r in page_rows],
            "total": int(total_row["cnt"] or 0),
            "columns": columns,
            "stats": {
                "totalRecords": int(stats_row["total_records"] or 0),
                "todayRecords": int(stats_row["today_records"] or 0),
                "datasetCount": int(ds_count_row["cnt"] or 0),
                "deliveryErrorCount": int(stats_row["delivery_errors"] or 0),
                "storageEngine": self._db.engine,
                "storageSummary": describe_storage_engine(self._db.config),
            },
            "ruleOptions": [
                {"ruleId": r["rule_id"], "ruleName": r["rule_name"], "count": int(r["cnt"] or 0)}
                for r in rule_rows
            ],
            "datasetOptions": [
                {"datasetName": r["dataset_name"], "ruleId": r["rule_id"], "count": int(r["cnt"] or 0)}
                for r in ds_rows
            ],
        }

    def get_emitted_record(self, record_id: str) -> dict[str, Any]:
        t_rec = self._db.t("emitted_records")
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"SELECT * FROM {t_rec} WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise KeyError(f"Record '{record_id}' not found.")
        return self._row_to_emitted_record(row, include_payload=True)

    def select_emitted_records(
        self,
        *,
        record_ids: list[str] | None = None,
        query: str = "",
        rule_id: str | None = None,
        dataset_name: str | None = None,
        run_id: str | None = None,
        trigger_source: str | None = None,
        source_group: DataSourceGroup | None = None,
        has_delivery_error: bool | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        max_rows: int = 50000,
    ) -> list[dict[str, Any]]:
        t_rec = self._db.t("emitted_records")
        with self._lock, closing(self._connect()) as conn:
            if record_ids is not None:
                cleaned = [str(rid).strip() for rid in record_ids if str(rid).strip()]
                if not cleaned:
                    return []
                out: list[dict[str, Any]] = []
                for start in range(0, len(cleaned), 400):
                    chunk = cleaned[start:start + 400]
                    placeholders = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM {t_rec} WHERE id IN ({placeholders}) ORDER BY emitted_at DESC, record_index ASC",
                        chunk,
                    ).fetchall()
                    out.extend(self._row_to_emitted_record(r, include_payload=True) for r in rows)
                return out[:max_rows]
            where, params = self._build_emitted_where(
                query=query,
                rule_id=rule_id,
                dataset_name=dataset_name,
                run_id=run_id,
                trigger_source=trigger_source,
                source_group=source_group,
                has_delivery_error=has_delivery_error,
                date_from=date_from,
                date_to=date_to,
            )
            rows = conn.execute(
                f"SELECT * FROM {t_rec} {where} ORDER BY emitted_at DESC, record_index ASC LIMIT ?",
                [*params, max(1, int(max_rows))],
            ).fetchall()
            return [self._row_to_emitted_record(r, include_payload=True) for r in rows]

    def delete_emitted_records(
        self,
        *,
        record_ids: list[str] | None = None,
        query: str = "",
        rule_id: str | None = None,
        dataset_name: str | None = None,
        run_id: str | None = None,
        trigger_source: str | None = None,
        source_group: DataSourceGroup | None = None,
        has_delivery_error: bool | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> int:
        t_rec = self._db.t("emitted_records")
        with self._lock, closing(self._connect()) as conn, conn:
            if record_ids is not None:
                cleaned = [str(rid).strip() for rid in record_ids if str(rid).strip()]
                if not cleaned:
                    return 0
                deleted = 0
                for start in range(0, len(cleaned), 400):
                    chunk = cleaned[start:start + 400]
                    placeholders = ", ".join("?" for _ in chunk)
                    cur = conn.execute(f"DELETE FROM {t_rec} WHERE id IN ({placeholders})", chunk)
                    deleted += int(cur.rowcount or 0)
                return deleted
            where, params = self._build_emitted_where(
                query=query,
                rule_id=rule_id,
                dataset_name=dataset_name,
                run_id=run_id,
                trigger_source=trigger_source,
                source_group=source_group,
                has_delivery_error=has_delivery_error,
                date_from=date_from,
                date_to=date_to,
            )
            cur = conn.execute(f"DELETE FROM {t_rec} {where}", params)
            return int(cur.rowcount or 0)

    def append_record_delivery(self, record_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        t_rec = self._db.t("emitted_records")
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(f"SELECT deliveries_json FROM {t_rec} WHERE id = ?", (record_id,)).fetchone()
            if row is None:
                raise KeyError(f"Record '{record_id}' not found.")
            try:
                deliveries = json.loads(row["deliveries_json"] or "[]")
                if not isinstance(deliveries, list):
                    deliveries = []
            except Exception:
                deliveries = []
            deliveries.append(dict(receipt))
            has_err = self._compute_has_delivery_error(deliveries)
            conn.execute(
                f"UPDATE {t_rec} SET deliveries_json = ?, has_delivery_error = ? WHERE id = ?",
                (json.dumps(deliveries, ensure_ascii=False, default=str), has_err, record_id),
            )
        return self.get_emitted_record(record_id)


"""Tests for Data Center ↔ Cache Database association and cascade deletion."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

DESKTOP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_ROOT.parent
for p in (DESKTOP_ROOT, REPO_ROOT / "geefox-actuator" / "src", REPO_ROOT / "geefox-agent" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backend.server import _make_emit_context, create_desktop_app
from backend.store import DesktopStore
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner


def _make_dedup_emit_workflow(
    rule_id: str,
    *,
    profile_id: str,
    items: list[dict],
    write_mode: str = "claimNx",
    post_emit_set_batch: bool = False,
) -> dict:
    if post_emit_set_batch:
        return {
            "id": rule_id,
            "name": "先入库后写缓存流程",
            "nodes": [
                {"id": "start", "slug": "start", "label": "Start", "type": "flow.start", "config": {"browserMode": "none"}},
                {
                    "id": "emit",
                    "slug": "emit",
                    "label": "标准输出",
                    "type": "output.emit",
                    "config": {
                        "datasetName": "post_items",
                        "source": items,
                        "outputTargets": ["local_db"],
                    },
                },
                {
                    "id": "mark",
                    "slug": "mark",
                    "label": "后置标记缓存",
                    "type": "io.cache",
                    "config": {
                        "profileId": profile_id,
                        "operation": "setBatch",
                        "namespace": "post_dedup",
                        "items": items,
                        "itemKeyExpr": "url",
                        "hashKey": True,
                    },
                },
            ],
            "edges": [
                {"id": "e1", "source": "start", "target": "emit"},
                {"id": "e2", "source": "emit", "target": "mark"},
            ],
        }

    return {
        "id": rule_id,
        "name": "去重采集流程",
        "nodes": [
            {"id": "start", "slug": "start", "label": "Start", "type": "flow.start", "config": {"browserMode": "none"}},
            {
                "id": "filter",
                "slug": "filter",
                "label": "增量去重",
                "type": "io.cache",
                "config": {
                    "profileId": profile_id,
                    "operation": "filterNew",
                    "namespace": "articles",
                    "items": items,
                    "itemKeyExpr": "url",
                    "writeMode": write_mode,
                    "hashKey": True,
                },
            },
            {
                "id": "loop",
                "slug": "loop",
                "label": "遍历新条目",
                "type": "control.loop",
                "config": {
                    "loopMode": "forEachData",
                    "items": "{{ filter.freshItems }}",
                    "maxIterations": 10,
                },
            },
            {
                "id": "compose",
                "slug": "compose",
                "label": "重组对象",
                "type": "data.transform",
                "parentId": "loop",
                "config": {
                    "operation": "composeObject",
                    "fields": [
                        {"key": "headline", "value": "{{ loop.item.title }}"},
                        {"key": "articleLink", "value": "{{ loop.item.url }}"},
                    ],
                },
            },
            {
                "id": "append",
                "slug": "append",
                "label": "累计结果",
                "type": "data.transform",
                "parentId": "loop",
                "config": {
                    "operation": "appendState",
                    "stateKey": "items",
                    "inputValue": "{{ compose.value }}",
                },
            },
            {
                "id": "emit",
                "slug": "emit",
                "label": "标准输出",
                "type": "output.emit",
                "config": {
                    "datasetName": "articles_ds",
                    "source": "{{ $state.items }}",
                    "outputTargets": ["local_db"],
                },
            },
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "filter"},
            {"id": "e2", "source": "filter", "target": "loop"},
            {"id": "e3", "source": "compose", "target": "append"},
            {"id": "e4", "source": "loop", "target": "emit"},
        ],
    }


def _count_cache_rows(db_path: Path) -> int:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()
        return int(row[0] if row else 0)


@pytest.mark.asyncio
async def test_filter_new_emit_cascade_delete_and_preserve(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        store: DesktopStore = app.state.desktop_store
        nm = app.state.node_manager
        nm.save_profile(
            "builtin.cache",
            "prof_sqlite",
            name="本地缓存",
            is_default=True,
            enable_after_save=True,
            values={"driver": "sqlite_local", "dbName": "assoc.db", "keyPrefix": "gf", "defaultTtlSeconds": 3600},
        )
        cache_db = nm.root.parent / "cache" / "assoc.db"

        items = [
            {"id": 1, "title": "First Article", "url": "https://example.test/a1"},
            {"id": 2, "title": "Second Article", "url": "https://example.test/a2"},
        ]
        wf = _make_dedup_emit_workflow("rule_dedup_1", profile_id="prof_sqlite", items=items, write_mode="claimNx")
        runner = ActuatorRunner(
            headless=True,
            capture_step_frames=False,
            node_manager=nm,
            allow_output_delivery=True,
            emit_context=_make_emit_context(store, run_id="run_1", rule_id=wf["id"], rule_name=wf["name"]),
        )
        res1 = await runner.run(wf, session=BrowserSession(artifact_dir=tmp_path / "sess1"))
        assert res1.status == "completed", res1.error
        assert res1.nodeOutputs["filter"]["freshCount"] == 2
        assert _count_cache_rows(cache_db) == 2

        listed = client.get("/desktop/data/records", params={"ruleId": wf["id"]}).json()
        assert listed["total"] == 2
        recs_by_url = {r["payload"]["articleLink"]: r for r in listed["records"]}
        for url, rec in recs_by_url.items():
            assert len(rec["cacheRefs"]) == 1
            assert rec["cacheRefs"][0]["rawKey"] == url
            assert rec["cacheRefs"][0]["profileId"] == "prof_sqlite"

        # Deleting first record with default deleteCache (omitted -> defaults to True) clears ONLY its cache key
        rec1 = recs_by_url["https://example.test/a1"]
        del1 = client.post("/desktop/data/records/delete", json={"ids": [rec1["id"]]}).json()
        assert del1["deleted"] == 1
        assert del1["cacheDeleted"] == 1
        assert del1["cacheAttempted"] == 1
        assert del1["cacheErrors"] == []
        assert _count_cache_rows(cache_db) == 1

        # Re-running workflow should pick up ONLY https://example.test/a1 as fresh!
        runner2 = ActuatorRunner(
            headless=True,
            capture_step_frames=False,
            node_manager=nm,
            allow_output_delivery=True,
            emit_context=_make_emit_context(store, run_id="run_2", rule_id=wf["id"], rule_name=wf["name"]),
        )
        res2 = await runner2.run(wf, session=BrowserSession(artifact_dir=tmp_path / "sess2"))
        assert res2.status == "completed"
        assert res2.nodeOutputs["filter"]["freshCount"] == 1
        assert res2.nodeOutputs["filter"]["freshItems"][0]["url"] == "https://example.test/a1"
        assert res2.nodeOutputs["filter"]["cachedCount"] == 1

        # Deleting second record with deleteCache=False deletes DB record while PRESERVING cache entry
        rec2 = recs_by_url["https://example.test/a2"]
        del2 = client.post(
            "/desktop/data/records/delete",
            json={"ids": [rec2["id"]], "deleteCache": False},
        ).json()
        assert del2["deleted"] == 1
        assert del2["cacheDeleted"] == 0
        assert del2["cacheAttempted"] == 0
        assert _count_cache_rows(cache_db) == 2  # both cached after run_2

        # Re-running again still skips both since both cache entries remained
        res3 = await runner2.run(wf, session=BrowserSession(artifact_dir=tmp_path / "sess3"))
        assert res3.status == "completed"
        assert res3.nodeOutputs["filter"]["freshCount"] == 0
        assert res3.nodeOutputs["filter"]["cachedCount"] == 2


@pytest.mark.asyncio
async def test_post_emit_set_batch_and_legacy_fallback_and_broken_profile(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        store: DesktopStore = app.state.desktop_store
        nm = app.state.node_manager
        nm.save_profile(
            "builtin.cache",
            "prof_post",
            name="后置缓存",
            is_default=True,
            enable_after_save=True,
            values={"driver": "sqlite_local", "dbName": "post.db", "keyPrefix": "gf", "defaultTtlSeconds": 3600},
        )
        cache_db = nm.root.parent / "cache" / "post.db"

        # 1. Post-emit io.cache(setBatch) backfills cache_refs_json on ActuatorRunner completion
        items = [{"url": "https://post.test/101", "name": "Post Item"}]
        wf_post = _make_dedup_emit_workflow("rule_post_emit", profile_id="prof_post", items=items, post_emit_set_batch=True)
        runner = ActuatorRunner(
            headless=True,
            capture_step_frames=False,
            node_manager=nm,
            allow_output_delivery=True,
            emit_context=_make_emit_context(store, run_id="run_post", rule_id=wf_post["id"], rule_name=wf_post["name"]),
        )
        res = await runner.run(wf_post, session=BrowserSession(artifact_dir=tmp_path / "sess_post"))
        assert res.status == "completed", res.error
        assert _count_cache_rows(cache_db) == 1

        records = store.select_emitted_records(run_id="run_post")
        assert len(records) == 1
        assert len(records[0]["cacheRefs"]) == 1
        assert records[0]["cacheRefs"][0]["rawKey"] == "https://post.test/101"

        del_post = client.post("/desktop/data/records/delete", json={"ids": [records[0]["id"]], "deleteCache": True}).json()
        assert del_post["deleted"] == 1
        assert del_post["cacheDeleted"] == 1
        assert _count_cache_rows(cache_db) == 0

        # 2. Legacy records (no cache_refs_json stored) derive refs from saved rule workflow
        legacy_wf = _make_dedup_emit_workflow(
            "rule_legacy_saved",
            profile_id="prof_post",
            items=[{"url": "https://legacy.test/old1"}],
            write_mode="markImmediately",
        )
        store.save_rule(legacy_wf)
        runner_leg = ActuatorRunner(
            headless=True,
            capture_step_frames=False,
            node_manager=nm,
            allow_output_delivery=False,
        )
        # Write into cache directly via workflow without persisting DB record first
        await runner_leg.run(legacy_wf, session=BrowserSession(artifact_dir=tmp_path / "sess_leg"))
        assert _count_cache_rows(cache_db) == 1

        # Simulate historical DB record emitted before cacheRefs column existed
        legacy_ids = store.insert_emitted_records(
            run_id="run_old_legacy",
            rule_id=legacy_wf["id"],
            rule_name=legacy_wf["name"],
            node_id="emit",
            dataset_name="articles_ds",
            items=[{"title": "Old", "url": "https://legacy.test/old1"}],
            cache_refs_per_item=None,
        )
        assert store.get_emitted_record(legacy_ids[0])["cacheRefs"] == []
        del_leg = client.post("/desktop/data/records/delete", json={"ids": legacy_ids, "deleteCache": True}).json()
        assert del_leg["deleted"] == 1
        assert del_leg["cacheDeleted"] == 1
        assert _count_cache_rows(cache_db) == 0

        # 3. Missing/broken cache profile during delete is non-fatal (DB row still deleted, cacheErrors reported)
        broken_ids = store.insert_emitted_records(
            run_id="run_broken",
            rule_id="rule_broken",
            rule_name="Broken",
            node_id="emit",
            dataset_name="ds",
            items=[{"url": "https://broken.test/x"}],
            cache_refs_per_item=[[{"profileId": "missing_profile", "key": "gf:ns:abc", "rawKey": "https://broken.test/x"}]],
        )
        del_broken = client.post("/desktop/data/records/delete", json={"ids": broken_ids, "deleteCache": True}).json()
        assert del_broken["deleted"] == 1
        assert del_broken["cacheAttempted"] == 1
        assert del_broken["cacheDeleted"] == 0
        assert len(del_broken["cacheErrors"]) == 1


def test_emitted_records_schema_upgrade_and_storage_migration_preserves_cache_refs(tmp_path: Path) -> None:
    # Build an older emitted_records table lacking cache_refs_json and verify DesktopStore upgrades it
    old_dir = tmp_path / "legacy_upgrade"
    old_dir.mkdir(parents=True, exist_ok=True)
    db_file = old_dir / "desktop.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            """
            CREATE TABLE emitted_records (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                rule_id TEXT NOT NULL,
                rule_name TEXT NOT NULL,
                schedule_id TEXT,
                trigger_source TEXT NOT NULL DEFAULT 'manual',
                node_id TEXT NOT NULL,
                dataset_name TEXT NOT NULL,
                record_index INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                preview_text TEXT NOT NULL DEFAULT '',
                deliveries_json TEXT NOT NULL,
                has_delivery_error INTEGER NOT NULL DEFAULT 0,
                emitted_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO emitted_records (
                id, run_id, rule_id, rule_name, schedule_id, trigger_source, node_id,
                dataset_name, record_index, payload_json, preview_text, deliveries_json,
                has_delivery_error, emitted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("rec_old_1", "r1", "rule1", "Rule1", None, "manual", "n1", "ds1", 0, '{"title":"Old"}', "Old", "[]", 0, "2026-01-01T00:00:00Z"),
        )

    store = DesktopStore(old_dir)
    old_rec = store.get_emitted_record("rec_old_1")
    assert old_rec["cacheRefs"] == []

    # Storage migration preserves cache_refs_json
    ref = [{"profileId": "p1", "namespace": "ns", "key": "gf:ns:xyz", "rawKey": "https://x.test"}]
    new_ids = store.insert_emitted_records(
        run_id="r2",
        rule_id="rule1",
        rule_name="Rule1",
        node_id="n1",
        dataset_name="ds1",
        items=[{"url": "https://x.test"}],
        cache_refs_per_item=[ref],
    )
    store.reconfigure_storage({"engine": "sqlite", "tablePrefix": "migr_"}, migrate_data=True)
    migrated = store.get_emitted_record(new_ids[0])
    assert len(migrated["cacheRefs"]) == 1
    assert migrated["cacheRefs"][0]["key"] == "gf:ns:xyz"

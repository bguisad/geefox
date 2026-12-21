"""Tests for DesktopStore modular refactor, rule scale metadata, version snapshots, and SSE event bus."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest

DESKTOP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_ROOT.parent
for p in (DESKTOP_ROOT, REPO_ROOT / "geefox-actuator" / "src", REPO_ROOT / "geefox-agent" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backend.events import DesktopEventBus
from backend.server import create_desktop_app
from backend.store import DesktopStore, MAX_RULE_VERSIONS


def _sample_workflow(rule_id: str, name: str, url: str = "https://example.com") -> dict:
    return {
        "version": "1.0",
        "id": rule_id,
        "name": name,
        "description": f"desc for {name}",
        "inputs": [{"name": "keyword", "type": "string", "required": False, "default": "demo"}],
        "stateSchema": [],
        "nodes": [
            {
                "id": "n1",
                "slug": "start",
                "type": "flow.start",
                "label": "Start",
                "position": {"x": 40, "y": 100},
                "parentId": None,
                "disabled": False,
                "config": {"viewportWidth": 1280, "viewportHeight": 800},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
            {
                "id": "n2",
                "slug": "open",
                "type": "page.navigate",
                "label": "Open",
                "position": {"x": 280, "y": 100},
                "parentId": None,
                "disabled": False,
                "config": {"action": "goto", "url": url, "waitUntil": "domcontentloaded"},
                "policy": {"timeoutMs": 30000, "retryCount": 0, "retryBackoffMs": 1000, "jitterDelayMs": [0, 0], "onError": "fail"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "out", "targetHandle": "in"},
        ],
    }


def test_rules_summary_meta_batch_and_versions_api(tmp_path: Path):
    app = create_desktop_app(data_dir=tmp_path, dist_dir=tmp_path / "no-dist")
    with TestClient(app) as client:
        # 1. Create rule with group/tags/source
        wf = _sample_workflow("rule_scale_1", "Source One", "https://one.example.com")
        res = client.post(
            "/desktop/rules",
            json={"workflow": wf, "source": "manual", "note": "initial", "groupName": "Forums", "tags": ["tor", "news", "tor"]},
        )
        assert res.status_code == 200, res.text
        created = res.json()
        assert created["groupName"] == "Forums"
        assert created["tags"] == ["tor", "news"]
        assert created["currentVersion"] == 1
        assert "workflow" in created
        assert "workflowPreview" in created

        # 2. Summary endpoint omits heavy workflow field while preserving preview & inputs
        summary_res = client.get("/desktop/rules?summary=1")
        assert summary_res.status_code == 200
        s_rule = next(r for r in summary_res.json()["rules"] if r["id"] == "rule_scale_1")
        assert "workflow" not in s_rule
        assert s_rule["workflowPreview"]["nodes"][0]["id"] == "n1"
        assert "config" not in s_rule["workflowPreview"]["nodes"][0]
        assert s_rule["inputs"][0]["name"] == "keyword"
        assert s_rule["groupName"] == "Forums"
        assert s_rule["tags"] == ["tor", "news"]

        # Bootstrap summary mode also omits heavy workflow blobs
        boot_summary = client.get("/desktop/bootstrap?summary=1")
        assert boot_summary.status_code == 200
        assert all("workflow" not in r for r in boot_summary.json()["rules"])

        # Default full /desktop/rules stays 100% backward compatible
        full_res = client.get("/desktop/rules")
        assert full_res.status_code == 200
        assert all("workflow" in r for r in full_res.json()["rules"])

        # 3. Metadata update does NOT bump version
        meta_res = client.patch("/desktop/rules/rule_scale_1/meta", json={"groupName": "Markets", "tags": ["onion"]})
        assert meta_res.status_code == 200
        assert meta_res.json()["currentVersion"] == 1
        assert meta_res.json()["groupName"] == "Markets"
        assert meta_res.json()["tags"] == ["onion"]

        # 4. Saving identical workflow does NOT create duplicate version
        dup_save = client.put("/desktop/rules/rule_scale_1", json={"workflow": wf})
        assert dup_save.status_code == 200
        assert dup_save.json()["currentVersion"] == 1

        # 5. Saving modified workflow creates v2
        wf2 = deepcopy(wf)
        wf2["name"] = "Source One v2"
        wf2["nodes"][1]["config"]["url"] = "https://two.example.com"
        v2_res = client.put("/desktop/rules/rule_scale_1", json={"workflow": wf2, "source": "agent", "note": "updated URL"})
        assert v2_res.status_code == 200
        assert v2_res.json()["currentVersion"] == 2

        vers_res = client.get("/desktop/rules/rule_scale_1/versions")
        assert vers_res.status_code == 200
        versions = vers_res.json()["versions"]
        assert [v["version"] for v in versions] == [2, 1]
        assert versions[0]["source"] == "agent"
        assert versions[0]["note"] == "updated URL"
        assert "workflow" not in versions[0]
        assert versions[0]["workflowPreview"]["name"] == "Source One v2"

        v1_id = versions[1]["id"]
        v1_detail = client.get(f"/desktop/rules/rule_scale_1/versions/{v1_id}")
        assert v1_detail.status_code == 200
        assert v1_detail.json()["workflow"]["name"] == "Source One"

        # 6. Non-destructive rollback creates v3 with source='rollback'
        rb_res = client.post(f"/desktop/rules/rule_scale_1/versions/{v1_id}/rollback")
        assert rb_res.status_code == 200
        rb = rb_res.json()
        assert rb["currentVersion"] == 3
        assert rb["name"] == "Source One"
        assert rb["targetDomain"] == "one.example.com"
        vers_after = client.get("/desktop/rules/rule_scale_1/versions").json()["versions"]
        assert [v["version"] for v in vers_after] == [3, 2, 1]
        assert vers_after[0]["source"] == "rollback"
        assert "v1" in vers_after[0]["note"]

        # 7. Batch meta & batch delete
        wf_b = _sample_workflow("rule_scale_2", "Source Two")
        client.post("/desktop/rules", json={"workflow": wf_b})
        batch_meta = client.post(
            "/desktop/rules/batch/meta",
            json={"ruleIds": ["rule_scale_1", "rule_scale_2"], "groupName": "BatchGrp", "addTags": ["urgent", "tor"]},
        )
        assert batch_meta.status_code == 200 and batch_meta.json()["updated"] == 2
        r2 = client.get("/desktop/rules/rule_scale_2").json()
        assert r2["groupName"] == "BatchGrp" and set(r2["tags"]) == {"urgent", "tor"}

        batch_rm_tag = client.post(
            "/desktop/rules/batch/meta",
            json={"ruleIds": ["rule_scale_2"], "removeTags": ["tor"]},
        )
        assert batch_rm_tag.status_code == 200
        assert client.get("/desktop/rules/rule_scale_2").json()["tags"] == ["urgent"]

        batch_del = client.post("/desktop/rules/batch/delete", json={"ruleIds": ["rule_scale_1", "rule_scale_2"]})
        assert batch_del.status_code == 200 and batch_del.json()["deleted"] == 2
        assert client.get("/desktop/rules/rule_scale_1").status_code == 404
        assert client.get("/desktop/rules/rule_scale_1/versions").status_code == 404


def test_rule_draft_save_skips_version_until_commit(tmp_path: Path):
    app = create_desktop_app(data_dir=tmp_path, dist_dir=tmp_path / "no-dist")
    with TestClient(app) as client:
        wf = _sample_workflow("rule_draft_1", "Draft Rule", "https://draft.example.com")
        res = client.post("/desktop/rules", json={"workflow": wf, "source": "manual"})
        assert res.status_code == 200
        assert res.json()["currentVersion"] == 1

        # Multiple autosave / streaming agent drafts update workflow without creating snapshots
        draft1 = deepcopy(wf)
        draft1["name"] = "Draft Rule step 1"
        r1 = client.put("/desktop/rules/rule_draft_1", json={"workflow": draft1, "source": "autosave", "createVersion": False})
        assert r1.status_code == 200 and r1.json()["currentVersion"] == 1

        draft2 = deepcopy(draft1)
        draft2["name"] = "Draft Rule step 2"
        draft2["nodes"][1]["config"]["url"] = "https://draft2.example.com"
        r2 = client.put("/desktop/rules/rule_draft_1", json={"workflow": draft2, "source": "agent", "createVersion": False})
        assert r2.status_code == 200 and r2.json()["currentVersion"] == 1
        assert r2.json()["name"] == "Draft Rule step 2"
        assert len(client.get("/desktop/rules/rule_draft_1/versions").json()["versions"]) == 1

        # Manual save / agent turn completion / exit save commits a SINGLE snapshot (compared vs v1 snapshot!)
        committed = client.put(
            "/desktop/rules/rule_draft_1",
            json={"workflow": draft2, "source": "agent", "note": "Agent 编排完成", "createVersion": True},
        )
        assert committed.status_code == 200 and committed.json()["currentVersion"] == 2
        versions = client.get("/desktop/rules/rule_draft_1/versions").json()["versions"]
        assert [v["version"] for v in versions] == [2, 1]
        assert versions[0]["source"] == "agent" and versions[0]["note"] == "Agent 编排完成"

        # Exiting right after committing the exact same workflow does NOT create a duplicate v3
        dup = client.put(
            "/desktop/rules/rule_draft_1",
            json={"workflow": draft2, "source": "manual", "note": "退出保存", "createVersion": True},
        )
        assert dup.status_code == 200 and dup.json()["currentVersion"] == 2
        assert len(client.get("/desktop/rules/rule_draft_1/versions").json()["versions"]) == 2


def test_rule_version_retention_pruning(tmp_path: Path):
    store = DesktopStore(data_dir=tmp_path)
    wf = _sample_workflow("rule_prune", "Prune v1")
    store.save_rule(wf)
    for i in range(2, MAX_RULE_VERSIONS + 7):
        wf_i = deepcopy(wf)
        wf_i["name"] = f"Prune v{i}"
        store.save_rule(wf_i)
    versions = store.list_rule_versions("rule_prune")
    assert len(versions) == MAX_RULE_VERSIONS
    assert versions[0]["version"] == MAX_RULE_VERSIONS + 6
    assert versions[-1]["version"] == 7


def test_extension_tab_grouping_forwards_task_metadata():
    from unittest.mock import AsyncMock, MagicMock
    from backend.extension_bridge import ExtensionBrowserProvider, VirtualCDPServer

    async def run():
        p1 = ExtensionBrowserProvider(
            extension_config={"targetBrowser": "chrome", "tabOpenMode": "background"},
            task_group_key="run_1",
            task_group_title="暗网论坛采集",
        )
        p2 = ExtensionBrowserProvider(
            extension_config={"targetBrowser": "chrome", "tabOpenMode": "background"},
            task_group_key="run_2",
            task_group_title="新闻源采集",
        )
        assert p1.can_reuse_for(p2) is False

        client = MagicMock()
        client.is_connected = True
        calls: list[tuple[str, dict]] = []

        async def fake_rpc(method: str, params: dict, timeout: float = 10.0):
            calls.append((method, params))
            if method == "create_tab":
                return {"tabId": 101, "targetId": "tg_101", "url": params.get("url", "about:blank"), "title": ""}
            return {"ok": True}

        client.rpc = AsyncMock(side_effect=fake_rpc)
        client.register_cdp_server = MagicMock()
        client.unregister_cdp_server = MagicMock()

        srv = VirtualCDPServer(
            client,
            tab_open_mode="background",
            task_group_key="run_1",
            task_group_title="暗网论坛采集",
        )
        ws = MagicMock()
        ws.send = AsyncMock()
        srv._connections.add(ws)

        await srv._dispatch_cdp_message(ws, {"id": 1, "method": "Target.createTarget", "params": {"url": "https://example.com"}})
        create_call = next(params for method, params in calls if method == "create_tab")
        assert create_call["groupKey"] == "run_1"
        assert create_call["groupTitle"] == "暗网论坛采集"

        await srv.close(close_owned_tabs=True)
        assert any(method == "release_task_group" and params.get("groupKey") == "run_1" for method, params in calls)

    asyncio.run(run())


def test_event_bus_publish_subscribe_and_close():
    async def run():
        bus = DesktopEventBus(max_queue_size=16)
        agen = bus.subscribe()
        # Prime subscriber registration by starting a task waiting for first event
        task = asyncio.create_task(agen.__anext__())
        await asyncio.sleep(0.01)
        bus.publish("tasks.changed", {"runId": "r1"})
        event, payload = await asyncio.wait_for(task, timeout=1.0)
        assert event == "tasks.changed"
        assert payload["runId"] == "r1"
        assert payload["seq"] == 1
        bus.close()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(agen.__anext__(), timeout=1.0)

    asyncio.run(run())

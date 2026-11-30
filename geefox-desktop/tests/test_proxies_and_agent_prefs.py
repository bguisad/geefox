"""Desktop tests for Proxy Network CRUD/tests, task/schedule proxy persistence, and Agent preferences."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

DESKTOP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_ROOT.parent
for p in (DESKTOP_ROOT, REPO_ROOT / "geefox-actuator" / "src", REPO_ROOT / "geefox-agent" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backend import agent_server
from backend.scheduler import DesktopScheduler
from backend.server import create_desktop_app
from backend.store import DesktopStore
from geefox_agent import config as core_config


def test_desktop_proxy_crud_masking_bulk_import_and_migration(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        store: DesktopStore = app.state.desktop_store
        boot = client.get("/desktop/bootstrap")
        assert boot.status_code == 200
        assert boot.json()["proxies"] == []

        # Create proxy with password — public API masks secret
        created = client.post(
            "/desktop/proxies",
            json={
                "name": "HK Gateway",
                "protocol": "socks5",
                "host": "10.10.1.2",
                "port": 1080,
                "username": "alice",
                "password": "s3cr3t-password",
                "groupName": "asia",
                "enabled": True,
                "isDefault": False,
            },
        )
        assert created.status_code == 201
        px = created.json()["proxy"]
        assert px["password"] == ""
        assert px["hasPassword"] is True
        assert px["passwordMasked"] == "••••••"
        assert store.get_proxy(px["id"], include_secrets=True)["password"] == "s3cr3t-password"

        # Update without password preserves existing secret; clearPassword wipes it
        upd = client.put(f"/desktop/proxies/{px['id']}", json={"name": "HK Gateway Updated"})
        assert upd.status_code == 200
        assert upd.json()["proxy"]["hasPassword"] is True
        assert store.get_proxy(px["id"], include_secrets=True)["password"] == "s3cr3t-password"

        cleared = client.put(f"/desktop/proxies/{px['id']}", json={"clearPassword": True})
        assert cleared.status_code == 200
        assert cleared.json()["proxy"]["hasPassword"] is False

        # Bulk import mixed valid + invalid lines
        imp = client.post(
            "/desktop/proxies/import",
            json={
                "text": "http://10.0.0.1:8080\ninvalid_line\n东京|socks5h://u1:p1@10.0.0.2:1081",
                "defaultProtocol": "http",
                "groupName": "batch",
                "enabled": True,
            },
        )
        assert imp.status_code == 201
        imp_data = imp.json()
        assert len(imp_data["created"]) == 2
        assert len(imp_data["errors"]) == 1 and imp_data["errors"][0]["line"] == 2
        second_id = imp_data["created"][0]["id"]

        # Set default toggles exclusivity
        client.post(f"/desktop/proxies/{px['id']}/default").raise_for_status()
        client.post(f"/desktop/proxies/{second_id}/default").raise_for_status()
        all_px = client.get("/desktop/proxies").json()["proxies"]
        defaults = [item["id"] for item in all_px if item["isDefault"]]
        assert defaults == [second_id]

        # Test endpoint persists lastTest result
        fake_probe = {
            "ok": True,
            "ipv4": "198.51.100.7",
            "ipv6": None,
            "ipv4LatencyMs": 42,
            "ipv6LatencyMs": None,
            "latencyMs": 42,
            "countryCode": "JP",
            "region": "Tokyo",
            "city": "Tokyo",
            "timezone": "Asia/Tokyo",
            "checkedAt": "2026-11-30T10:00:00+00:00",
            "error": None,
        }
        with patch("backend.server.test_proxy_egress", new_callable=AsyncMock, return_value=fake_probe):
            tested = client.post(f"/desktop/proxies/{px['id']}/test")
            assert tested.status_code == 200
            assert tested.json()["proxy"]["lastTest"]["ipv4"] == "198.51.100.7"
            assert tested.json()["proxy"]["lastTest"]["countryCode"] == "JP"

        # Storage migration carries proxy_profiles cleanly
        sw = client.put("/desktop/storage", json={"engine": "sqlite", "tablePrefix": "px_", "migrateData": True})
        assert sw.status_code == 200
        assert sw.json()["migratedCounts"]["proxy_profiles"] == 3
        assert len(client.get("/desktop/proxies").json()["proxies"]) == 3


def test_task_and_schedule_proxy_validation_and_persistence(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        store: DesktopStore = app.state.desktop_store
        rules = store.list_rules()
        rule_id = rules[0]["id"]
        rt_id = store.list_runtimes()[0]["id"]

        # Selecting 'default' before any default proxy exists -> 422
        bad_task = client.post(
            "/desktop/tasks/run",
            json={"ruleId": rule_id, "runtimeId": rt_id, "proxyMode": "default"},
        )
        assert bad_task.status_code == 422

        # Add default proxy & second enabled proxy
        p_def = store.create_proxy(
            name="Default US", protocol="http", host="127.0.0.1", port=7890, enabled=True, is_default=True
        )
        p_alt = store.create_proxy(
            name="Alt JP", protocol="socks5", host="127.0.0.1", port=1080, enabled=True, is_default=False
        )

        # Schedule with 'default' proxy
        sch_resp = client.post(
            "/desktop/schedules",
            json={
                "name": "定时走默认代理",
                "ruleId": rule_id,
                "enabled": True,
                "mode": "interval",
                "config": {"every": 30, "unit": "minutes"},
                "proxyMode": "default",
            },
        )
        assert sch_resp.status_code == 201
        sch = sch_resp.json()
        assert sch["proxyMode"] == "default"
        assert sch["proxyName"] == "使用默认代理"

        # Update schedule to specific profile
        upd_sch = client.put(
            f"/desktop/schedules/{sch['id']}",
            json={
                "name": "定时走日本节点",
                "ruleId": rule_id,
                "enabled": True,
                "mode": "interval",
                "config": {"every": 30, "unit": "minutes"},
                "proxyMode": "profile",
                "proxyId": p_alt["id"],
            },
        )
        assert upd_sch.status_code == 200
        assert upd_sch.json()["proxyMode"] == "profile"
        assert upd_sch.json()["proxyId"] == p_alt["id"]
        assert upd_sch.json()["proxyName"] == "Alt JP"

        # Scheduler dispatch attaches schedule proxy onto task_run & queued_request
        scheduler: DesktopScheduler = app.state.desktop_scheduler
        enqueued = scheduler._enqueue_schedule_run(
            store.get_schedule(sch["id"]),
            advance_schedule=False,
        )
        assert enqueued["proxyMode"] == "profile"
        assert enqueued["proxyId"] == p_alt["id"]
        assert enqueued["proxyName"] == "Alt JP"

        # Direct task trigger with 'default' resolves current default name
        t_resp = client.post(
            "/desktop/tasks/run",
            json={"ruleId": rule_id, "runtimeId": rt_id, "proxyMode": "default"},
        )
        assert t_resp.status_code == 202
        t_body = t_resp.json()
        assert t_body["proxyMode"] == "default"
        assert t_body["proxyName"] == f"默认 · {p_def['name']}"


def test_agent_preferences_persistence_without_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_path = tmp_path / ".agent-settings.json"
    monkeypatch.setattr(core_config, "_SETTINGS_FILE", settings_path)
    monkeypatch.setattr(core_config, "_CURRENT_SETTINGS", None)

    app = agent_server.create_desktop_agent("http://127.0.0.1:8765")
    with TestClient(app) as client:
        g1 = client.get("/config")
        assert g1.status_code == 200
        d1 = g1.json()
        assert d1["autoQualityTest"] is True
        assert d1["autoSchedulePrompt"] is True

        # Toggle ONLY preferences without configuring API key
        p1 = client.put("/config", json={"autoQualityTest": False, "autoSchedulePrompt": False})
        assert p1.status_code == 200
        pd = p1.json()
        assert pd["autoQualityTest"] is False
        assert pd["autoSchedulePrompt"] is False

        # Re-create fresh app from persisted disk file
    monkeypatch.setattr(core_config, "_CURRENT_SETTINGS", None)
    app2 = agent_server.create_desktop_agent("http://127.0.0.1:8765")
    with TestClient(app2) as client2:
        d2 = client2.get("/config").json()
        assert d2["autoQualityTest"] is False
        assert d2["autoSchedulePrompt"] is False


def test_proxy_batch_operations(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        store: DesktopStore = app.state.desktop_store
        p1 = store.create_proxy(name="P1", protocol="http", host="10.0.0.1", port=8001, enabled=True)
        p2 = store.create_proxy(name="P2", protocol="socks5", host="10.0.0.2", port=8002, enabled=True)
        p3 = store.create_proxy(name="P3", protocol="http", host="10.0.0.3", port=8003, enabled=True)

        # Batch disable P1 & P2, leaving P3 enabled
        r_dis = client.post("/desktop/proxies/batch/enabled", json={"ids": [p1["id"], p2["id"]], "enabled": False})
        assert r_dis.status_code == 200
        assert r_dis.json()["updated"] == 2
        by_id = {p["id"]: p for p in r_dis.json()["proxies"]}
        assert by_id[p1["id"]]["enabled"] is False
        assert by_id[p2["id"]]["enabled"] is False
        assert by_id[p3["id"]]["enabled"] is True

        # Batch enable P1
        r_en = client.post("/desktop/proxies/batch/enabled", json={"ids": [p1["id"]], "enabled": True})
        assert r_en.status_code == 200
        assert r_en.json()["updated"] == 1
        by_id2 = {p["id"]: p for p in r_en.json()["proxies"]}
        assert by_id2[p1["id"]]["enabled"] is True

        # Batch test P1 & P3 only
        async def fake_probe(spec):
            if spec.host == "10.0.0.1":
                return {"ok": True, "ipv4": "203.0.113.10", "latencyMs": 31, "countryCode": "US", "error": None}
            return {"ok": False, "error": "timeout"}

        with patch("backend.server.test_proxy_egress", side_effect=fake_probe):
            r_test = client.post("/desktop/proxies/batch/test", json={"ids": [p1["id"], p3["id"]]})
            assert r_test.status_code == 200
            tb = r_test.json()
            assert tb["tested"] == 2
            assert tb["okCount"] == 1
            assert tb["failedCount"] == 1
            by_id3 = {p["id"]: p for p in tb["proxies"]}
            assert by_id3[p1["id"]]["lastTest"]["ok"] is True
            assert by_id3[p2["id"]]["lastTest"] is None
            assert by_id3[p3["id"]]["lastTest"]["ok"] is False

        # Batch delete P1 & P2, leaving only P3
        r_del = client.post("/desktop/proxies/batch/delete", json={"ids": [p1["id"], p2["id"]]})
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] == 2
        remaining = r_del.json()["proxies"]
        assert [p["id"] for p in remaining] == [p3["id"]]

"""Tests for standalone GeeFox Desktop backend wrapper inside `geefox-desktop/`."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest

DESKTOP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_ROOT.parent
for p in (DESKTOP_ROOT, REPO_ROOT / "geefox-actuator" / "src", REPO_ROOT / "geefox-agent" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from fastapi.testclient import TestClient
from backend.runtime_providers import DesktopChromiumProvider, create_provider_from_profile, discover_local_browsers, probe_browser_profile
from backend.server import create_desktop_app
from backend.sidecar_ports import bind_sidecar_socket, read_sidecar_port, write_sidecar_status
from backend.store import DesktopStore, _legacy_seed_workflows, select_default_runtime_id
from backend import agent_server, cloakbrowser_installer, runtime_providers, windows_sidecars
from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.models.events import WorkflowRunResult
from geefox_actuator.server.sessions import SessionActivity


def wait_until(predicate, timeout: float = 4) -> None:
    deadline = monotonic() + timeout
    while not predicate():
        if monotonic() >= deadline:
            pytest.fail("Timed out waiting for the Desktop queue")
        sleep(.025)


def test_desktop_providers_and_api(tmp_path: Path) -> None:
    discovered = discover_local_browsers()
    assert {"local-chrome", "local-edge", "cloakbrowser"} <= set(discovered.keys())

    p_chrome = create_provider_from_profile({"kind": "local-chrome", "headless": True})
    assert isinstance(p_chrome, DesktopChromiumProvider)
    assert p_chrome.channel == "chrome"

    p_edge = create_provider_from_profile({"kind": "local-edge", "headless": True})
    assert isinstance(p_edge, DesktopChromiumProvider)
    assert p_edge.channel == "msedge"

    p_cloak = create_provider_from_profile({"kind": "cloakbrowser", "headless": True})
    assert isinstance(p_cloak, DesktopChromiumProvider)
    assert p_cloak.channel is None

    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        # Both direct /desktop/bootstrap and /api/actuator/desktop/bootstrap work via PathRewriteMiddleware
        resp = client.get("/api/actuator/desktop/bootstrap")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["tasks"] == []
        assert all(rule["lastRunStatus"] == "idle" for rule in data["rules"])
        assert [r["name"] for r in data["runtimes"]] == ["本地Edge环境", "本地Chrome环境", "本地CloakBrowser环境"]
        assert [r["tag"] for r in data["runtimes"]] == ["默认推荐", "默认推荐", "指纹浏览器"]
        assert [r["features"] for r in data["runtimes"]] == [
            ["本地启动", "CDP连接"], ["本地启动", "CDP连接"], ["本地启动", "CDP连接", "随机指纹"],
        ]
        assert data["runtimes"][2]["summary"] == "CloakBrowser 是一款开源的指纹浏览器，可以随机/自定义指纹，适用于反爬对抗。"
        assert data["activeRuntime"]["id"] == select_default_runtime_id(discover_local_browsers())

        # Switch default runtime
        sw = client.post("/api/actuator/desktop/runtimes/rt_cloakbrowser/default")
        assert sw.status_code == 200
        assert sw.json()["activeRuntime"]["id"] == "rt_cloakbrowser"

        # Probe runtime
        pr = client.post("/api/actuator/desktop/runtimes/rt_local_chrome/probe", json={"liveLaunch": False})
        assert pr.status_code == 200
        assert pr.json()["probe"]["status"] == "not-tested"
        assert "latencyMs" not in pr.json()["probe"]

        # Task replay detail
        rule = data["rules"][0]
        run_id = "run_replay_test"
        app.state.desktop_store.create_task_run(
            run_id=run_id, rule_id=rule["id"], rule_name=rule["name"], runtime_id=rule["runtimeId"],
            runtime_name=rule["runtimeName"], workflow_snapshot=rule["workflow"],
        )
        td = client.get(f"/api/actuator/desktop/tasks/{run_id}")
        assert td.status_code == 200
        assert "workflowSnapshot" in td.json()


def test_task_history_upgrade_and_recovery(tmp_path: Path) -> None:
    store = DesktopStore(tmp_path)
    hn = store.get_rule("rule_hn_hot")
    books = store.get_rule("rule_books_paginated")

    def create_task(run_id: str, rule: dict) -> None:
        store.create_task_run(
            run_id=run_id, rule_id=rule["id"], rule_name=rule["name"], runtime_id=rule["runtimeId"],
            runtime_name=rule["runtimeName"], workflow_snapshot=rule["workflow"],
        )

    create_task("run_seed01", hn)
    create_task("run_seed02", books)
    create_task("run_older", hn)
    create_task("run_newer", hn)
    store.finalize_task_run("run_newer", rule_id=hn["id"], status="completed", duration_ms=20,
                            traces=[], datasets={"rows": [{"title": "Real result"}]})
    store.finalize_task_run("run_older", rule_id=hn["id"], status="failed", duration_ms=50, traces=[], datasets={})
    latest = store.get_rule(hn["id"])
    assert (latest["lastRunId"], latest["lastRunStatus"], latest["lastRunRows"]) == ("run_newer", "completed", 1)

    database = sqlite3.connect(store.db_path)
    with database:
        database.execute("PRAGMA user_version = 0")
        database.execute("UPDATE rules SET last_run_id = 'run_older' WHERE id = ?", (hn["id"],))
    database.close()

    migrated = DesktopStore(tmp_path)
    assert migrated.get_rule(hn["id"])["lastRunId"] == "run_newer"
    assert migrated.get_rule(books["id"])["lastRunStatus"] == "idle"
    assert {item["runId"] for item in migrated.list_tasks()} == {"run_older", "run_newer"}
    assert migrated.get_task("run_newer")["datasets"] == {"rows": [{"title": "Real result"}]}

    create_task("run_interrupted", hn)
    store.update_task_progress("run_interrupted", completed_steps=2, total_steps=4, current_label="测试", total_rows=0)
    app = create_desktop_app(data_dir=tmp_path)
    with TestClient(app) as client:
        task = client.get("/desktop/tasks/run_interrupted").json()
        assert task["status"] == "failed"
        assert task["completedSteps"] == 2
        assert "执行中断" in task["progressText"]
        assert task["finishedAt"]
        assert client.get(f"/desktop/rules/{hn['id']}").json()["lastRunId"] == "run_interrupted"
        assert client.get(f"/desktop/rules/{hn['id']}").json()["lastRunStatus"] == "failed"
        assert client.get("/desktop/tasks/run_newer").json()["status"] == "completed"


def test_boot_detects_browser_binaries_and_preserves_saved_paths(tmp_path, monkeypatch) -> None:
    chrome = tmp_path / "chrome.exe"
    edge = tmp_path / "msedge.exe"
    chrome.touch()
    old_chrome = tmp_path / "old" / "chrome.exe"
    old_chrome.parent.mkdir()
    old_chrome.touch()

    paths = {"local-chrome": [chrome], "local-edge": [edge], "cloakbrowser": []}
    monkeypatch.setattr(runtime_providers, "_candidate_paths", paths.__getitem__)
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "cloakbrowser" else find_spec(name))

    store = DesktopStore(tmp_path / "data")
    store.update_runtime("rt_local_chrome", {"executablePath": str(old_chrome)})
    old_chrome.unlink()

    stages = []
    app = create_desktop_app(data_dir=store.data_dir, report_boot_stage=stages.append)
    assert stages == ["database", "browsers", "actuator"]
    with TestClient(app) as client:
        edge_info, chrome_info, cloak_info = client.get("/desktop/bootstrap").json()["runtimes"]
        assert chrome_info["executablePath"] == str(old_chrome)
        assert chrome_info["installation"] == {
            "installed": True, "executablePath": str(chrome), "configuredPathMissing": True, "packageInstalled": False,
        }
        assert not edge_info["installation"]["installed"]
        assert not cloak_info["installation"]["installed"]
        assert cloak_info["installation"]["packageInstalled"]

        edge.touch()
        report = client.post("/desktop/runtimes/rt_local_edge/probe", json={"liveLaunch": False}).json()
        assert report["installation"]["installed"]
        assert report["probe"]["status"] == "not-tested"


def test_default_runtime_and_explicit_task_override(tmp_path, monkeypatch) -> None:
    app = create_desktop_app(data_dir=tmp_path)
    captured = []

    async def finish(self, workflow, *, inputs, session):
        captured.append(session.provider.channel)
        return WorkflowRunResult(runId="internal", workflowId=workflow["id"], status="completed", durationMs=10)

    monkeypatch.setattr(ActuatorRunner, "run", finish)
    with TestClient(app) as client:
        rule = client.get("/desktop/bootstrap").json()["rules"][0]
        assert client.post("/desktop/runtimes/rt_local_edge/default").status_code == 200
        assert BrowserSession(artifact_dir=tmp_path).provider.channel == "msedge"
        assert client.get(f"/desktop/rules/{rule['id']}").json()["runtimeId"] == "rt_local_edge"
        assert client.post("/desktop/tasks/run", json={"ruleId": rule["id"]}).json()["runtimeId"] == "rt_local_edge"
        response = client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "runtimeId": "rt_local_chrome"})
        assert response.json()["runtimeId"] == "rt_local_chrome"
        assert client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "runtimeId": "missing"}).status_code == 404
        wait_until(lambda: len(captured) == 2)
    assert captured == ["msedge", "chrome"]


def test_task_search_covers_every_page_and_prioritizes_active_runs(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path)
    store = app.state.desktop_store
    rule = store.list_rules()[0]
    with TestClient(app) as client:
        for run_id in ("audit_running", "audit_old", "audit_new"):
            store.create_task_run(run_id=run_id, rule_id=rule["id"], rule_name=rule["name"], runtime_id=rule["runtimeId"],
                                  runtime_name=rule["runtimeName"], workflow_snapshot=rule["workflow"])
            if run_id != "audit_running":
                store.finalize_task_run(run_id, rule_id=rule["id"], status="completed", duration_ms=10, traces=[], datasets={})
        first = client.get("/desktop/tasks?pageSize=1").json()
        assert first["total"] == 3 and first["stats"]["running"] == 1
        assert first["tasks"][0]["runId"] == "audit_running"
        last = client.get("/desktop/tasks?pageSize=1&page=3").json()
        assert last["tasks"][0]["runId"] == "audit_old"
        found = client.get("/desktop/tasks?pageSize=1&q=audit_old").json()
        assert found["total"] == 1 and found["tasks"][0]["runId"] == "audit_old"
        completed = client.get("/desktop/tasks?pageSize=1&page=9&status=completed").json()
        assert completed["total"] == 2 and completed["page"] == 2
        assert completed["tasks"][0]["runId"] == "audit_old"
        assert completed["stats"]["total"] == 3 and completed["stats"]["running"] == 1
        assert client.get("/desktop/tasks?q=audit_running&status=completed").json()["tasks"] == []
        assert client.get("/desktop/tasks?q=audit_old&status=completed").json()["total"] == 1
        assert client.get("/desktop/tasks?status=invalid").status_code == 422


def test_queue_fifo_cancel_and_change_parallelism(tmp_path: Path, monkeypatch) -> None:
    started = []
    gates = {index: Event() for index in range(1, 7)}

    async def run(self, workflow, *, inputs, session):
        index = inputs["index"]
        started.append(index)
        while not gates[index].is_set():
            await asyncio.sleep(.02)
        return WorkflowRunResult(runId="internal", workflowId=workflow["id"], status="completed", durationMs=25)

    monkeypatch.setattr(ActuatorRunner, "run", run)
    app = create_desktop_app(data_dir=tmp_path)
    with TestClient(app) as client:
        assert client.post("/desktop/shutdown").status_code == 403
        assert client.get("/desktop/tasks").json()["maxParallel"] == 3
        assert client.put("/desktop/tasks/settings", json={"maxParallel": 0}).status_code == 422
        assert client.put("/desktop/tasks/settings", json={"maxParallel": 9}).status_code == 422
        assert client.put("/desktop/tasks/settings", json={"maxParallel": 2}).status_code == 200
        rule = client.get("/desktop/rules").json()["rules"][0]
        runs = {}
        for index in gates:
            response = client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "inputs": {"index": index}})
            assert response.status_code == 202
            runs[index] = response.json()["runId"]

        def task(index):
            return client.get(f"/desktop/tasks/{runs[index]}").json()

        wait_until(lambda: started == [1, 2])
        page = client.get("/desktop/tasks").json()
        assert page["maxParallel"] == 2 and page["stats"]["running"] == 2 and page["stats"]["queued"] == 4
        assert task(3)["queuePosition"] == 1 and task(6)["queuePosition"] == 4
        assert client.post(f"/desktop/tasks/{runs[3]}/stop").json()["stopping"]
        assert task(3)["status"] == "stopped" and task(3)["startedAt"] is None
        assert task(4)["queuePosition"] == 1

        assert client.put("/desktop/tasks/settings", json={"maxParallel": 1}).json()["maxParallel"] == 1
        gates[2].set()
        wait_until(lambda: task(2)["status"] == "completed")
        assert task(4)["status"] == "queued"
        gates[1].set()
        wait_until(lambda: started == [1, 2, 4])
        assert client.put("/desktop/tasks/settings", json={"maxParallel": 2}).status_code == 200
        wait_until(lambda: started == [1, 2, 4, 5])
        assert task(6)["queuePosition"] == 1
        for index in (4, 5, 6):
            gates[index].set()
        wait_until(lambda: task(6)["status"] == "completed")
        assert started == [1, 2, 4, 5, 6]


def test_queue_resume_does_not_restart_interrupted_work(tmp_path: Path, monkeypatch) -> None:
    launches = []
    release = Event()

    async def run(self, workflow, *, inputs, session):
        launches.append((inputs["index"], session.provider.headless))
        while not release.is_set():
            await asyncio.sleep(.02)
        return WorkflowRunResult(runId="internal", workflowId=workflow["id"], status="completed", durationMs=20)

    monkeypatch.setattr(ActuatorRunner, "run", run)
    app = create_desktop_app(data_dir=tmp_path)
    rule = app.state.desktop_store.list_rules()[0]
    with TestClient(app) as client:
        client.put("/desktop/tasks/settings", json={"maxParallel": 1}).raise_for_status()
        first = client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "inputs": {"index": 1}}).json()
        second = client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "inputs": {"index": 2}, "headless": False}).json()
        wait_until(lambda: len(launches) == 1)
        assert client.get(f"/desktop/tasks/{second['runId']}").json()["status"] == "queued"
        with pytest.raises(RuntimeError, match="另一 GeeFox Desktop"):
            with TestClient(create_desktop_app(data_dir=tmp_path)):
                pytest.fail("A second scheduler opened the same database")

    store = DesktopStore(tmp_path)
    assert store.get_task(first["runId"])["status"] == "failed"
    assert store.get_task(second["runId"])["status"] == "queued"
    release.set()
    with TestClient(create_desktop_app(data_dir=tmp_path)) as client:
        wait_until(lambda: client.get(f"/desktop/tasks/{second['runId']}").json()["status"] == "completed")
        assert client.get("/desktop/tasks").json()["maxParallel"] == 1
    assert launches == [(1, True), (2, False)]


def test_task_controls_pause_at_a_step_and_delete_finished_history(tmp_path, monkeypatch) -> None:
    first_step_started = Event()
    allow_boundary = Event()
    second_step_started = Event()

    async def execute_step(self, node):
        if node.slug == "first":
            first_step_started.set()
            while not allow_boundary.is_set():
                await asyncio.sleep(.01)
        else:
            second_step_started.set()
            await asyncio.Event().wait()

    async def run(self, workflow, *, inputs, session):
        for slug in ("first", "second"):
            await self._exec_node_with_policy(SimpleNamespace(slug=slug, type="flow.wait"))

    monkeypatch.setattr(ActuatorRunner, "_exec_node_with_policy", execute_step)
    monkeypatch.setattr(ActuatorRunner, "run", run)
    app = create_desktop_app(data_dir=tmp_path)
    with TestClient(app) as client:
        client.put("/desktop/tasks/settings", json={"maxParallel": 1}).raise_for_status()
        rule = client.get("/desktop/rules").json()["rules"][0]
        rule_url = f"/desktop/rules/{rule['id']}"

        def submit():
            response = client.post("/desktop/tasks/run", json={"ruleId": rule["id"]})
            response.raise_for_status()
            return f"/desktop/tasks/{response.json()['runId']}"

        running = submit()
        queued = submit()
        wait_until(first_step_started.is_set)
        assert client.post(f"{running}/pause").status_code == 200
        assert client.get(running).json()["status"] == "pausing"
        assert client.delete(running).status_code == 409
        assert client.delete(queued).status_code == 409
        allow_boundary.set()
        wait_until(lambda: client.get(running).json()["status"] == "paused")
        assert not second_step_started.is_set()
        assert client.get(queued).json()["status"] == "queued"
        assert client.get("/desktop/tasks").json()["stats"]["paused"] == 1

        assert client.post(f"{queued}/stop").json()["stopping"]
        assert client.delete(queued).status_code == 200
        assert client.get(queued).status_code == 404
        assert client.get(rule_url).json()["lastRunStatus"] == "paused"

        assert client.post(f"{running}/resume").status_code == 200
        wait_until(second_step_started.is_set)
        assert client.get(running).json()["status"] == "running"
        assert client.post(f"{running}/stop").json()["stopping"]
        wait_until(lambda: client.get(running).json()["status"] == "stopped")
        assert client.delete(running).status_code == 200
        assert client.get(rule_url).json()["lastRunStatus"] == "idle"
        assert client.get("/desktop/tasks").json()["total"] == 0


def test_tasks_validate_inputs_before_recording_and_samples_upgrade_selectively(tmp_path: Path) -> None:
    from copy import deepcopy

    store = DesktopStore(tmp_path)
    rule_id, _, example = _legacy_seed_workflows()[0]
    custom_id, _, custom = _legacy_seed_workflows()[1]
    custom = deepcopy(custom)
    custom["nodes"][1]["config"]["url"] = "https://local.invalid/saved-by-user"
    store.save_rule(example)
    store.save_rule(custom)
    database = sqlite3.connect(store.db_path)
    database.execute("PRAGMA user_version = 1")
    database.close()

    app = create_desktop_app(data_dir=tmp_path)
    with TestClient(app) as client:
        upgraded = client.get(f"/desktop/rules/{rule_id}").json()["workflow"]
        assert upgraded["nodes"][2]["config"]["locator"]["selector"] == "tr.athing"
        assert client.get(f"/desktop/rules/{custom_id}").json()["workflow"] == custom

        workflow = {**upgraded, "inputs": [{"name": "url", "type": "url", "required": True}]}
        assert client.post("/desktop/rules", json={"workflow": workflow}).status_code == 200
        missing = client.post("/desktop/tasks/run", json={"ruleId": rule_id})
        assert missing.status_code == 422 and "url" in missing.json()["detail"]
        assert client.get("/desktop/tasks").json()["total"] == 0
        assert client.post("/desktop/rules", json={"workflow": {"nodes": None}}).status_code == 422


def test_saved_minimal_workflow_has_layout_defaults_for_the_workbench(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path)
    minimal = {"id": "minimal", "nodes": [{"id": "start", "slug": "start", "type": "flow.start", "label": "开始"}]}
    app.state.desktop_store.save_rule(minimal)
    with TestClient(app) as client:
        legacy = client.get("/desktop/rules/minimal").json()["workflow"]
        assert legacy["nodes"][0]["position"] == {"x": 0.0, "y": 0.0}
        saved = client.post("/desktop/rules", json={"workflow": {**minimal, "id": "new-minimal"}}).json()["workflow"]
        assert saved["version"] == "1.0" and saved["edges"] == []
        assert saved["nodes"][0]["position"] == {"x": 0.0, "y": 0.0}


def test_configuration_changes_preserve_agent_session(tmp_path, monkeypatch) -> None:
    edge = tmp_path / "msedge.exe"
    edge.touch()
    monkeypatch.setattr(runtime_providers, "_candidate_paths", {"local-edge": [edge], "local-chrome": [], "cloakbrowser": []}.__getitem__)
    app = create_desktop_app(data_dir=tmp_path / "data")
    hub = app.state.hub
    close = AsyncMock()

    class Session:
        session_id = "active-preview"
        generation = "generation"

    session = Session()
    session.close = close
    with TestClient(app) as client:
        hub.sessions[session.session_id] = session
        hub.activity[session.session_id] = SessionActivity(pending=1, leases={"agent": float("inf")})
        saved = client.put("/desktop/runtimes/rt_local_edge", json={
            "connectionMode": "local-cdp",
        })
        assert saved.status_code == 200 and saved.json()["probe"] == {}
        assert saved.json()["connectionMode"] == "local-cdp"
        assert client.post("/desktop/runtimes/rt_local_edge/default").status_code == 200
        assert hub.sessions[session.session_id] is session
        assert close.await_count == 0
    assert close.await_count == 1


def test_editor_run_reuses_the_session_only_while_runtime_is_current(tmp_path, monkeypatch) -> None:
    seen = []

    async def run(self, workflow, *, inputs, session):
        seen.append((session.provider.channel, session.headless, session.provider.headless))
        return WorkflowRunResult(runId="fixture", workflowId=workflow.id, status="completed", durationMs=1)

    monkeypatch.setattr(ActuatorRunner, "run", run)
    app = create_desktop_app(data_dir=tmp_path)
    hub = app.state.hub
    initial_channel = {
        "rt_cloakbrowser": None,
        "rt_local_chrome": "chrome",
        "rt_local_edge": "msedge",
    }[app.state.desktop_store.get_runtime()["id"]]
    with TestClient(app) as client:
        rule = client.get("/desktop/rules").json()["rules"][0]
        payload = {"workflow": rule["workflow"], "sessionId": "editor-fixture", "captureStepInputs": True}

        def editor_run():
            response = client.post("/api/actuator/runs/stream", json=payload)
            assert '"status": "completed"' in response.text, response.text

        editor_run()
        previous = hub.sessions["editor-fixture"]
        editor_run()
        assert hub.sessions["editor-fixture"] is previous
        assert seen[-1] == (initial_channel, True, True)

        client.put("/desktop/runtimes/rt_local_edge", json={"headless": False, "connectionMode": "launch"}).raise_for_status()
        client.post("/desktop/runtimes/rt_local_edge/default").raise_for_status()
        assert hub.sessions["editor-fixture"] is previous
        # Non-editor callers can finish using their existing browser session.
        assert client.post("/api/actuator/runs", json=payload).json()["status"] == "completed"
        assert seen[-1][0] == initial_channel

        editor_run()
        current = hub.sessions["editor-fixture"]
        assert current is not previous and current.execution_lock is previous.execution_lock
        assert seen[-1] == ("msedge", False, False)
        current.provider._context_closed = True
        editor_run()
        assert hub.sessions["editor-fixture"] is not current
        assert seen[-1] == ("msedge", False, False)


def test_sidecar_reports_an_available_port_when_the_preferred_port_is_busy(tmp_path: Path) -> None:
    status_path = tmp_path / "owned-sidecar.txt"
    with socket.create_server(("127.0.0.1", 0)) as occupied:
        preferred = occupied.getsockname()[1]
        with bind_sidecar_socket("127.0.0.1", preferred) as listener:
            actual = listener.getsockname()[1]
            assert actual > 0 and actual != preferred
            write_sidecar_status(str(status_path), "starting", actual)
            assert read_sidecar_port(status_path) is None
            write_sidecar_status(str(status_path), "listening", actual)
            assert read_sidecar_port(status_path) == actual


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
@pytest.mark.parametrize("owner_exits", [False, True])
def test_windows_sidecar_cleanup_stops_only_its_process_tree(tmp_path: Path, owner_exits: bool) -> None:
    token = uuid4().hex
    marker = tmp_path / "descendant-pid.txt"
    api = windows_sidecars._kernel()
    script = """
import subprocess, sys, time
from pathlib import Path
from backend.windows_sidecars import contain_sidecar
contain_sidecar(sys.argv[1], 'actuator')
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])
Path(sys.argv[2]).write_text(str(child.pid), encoding='ascii')
time.sleep(25)
"""
    unrelated = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(25)"])
    owner = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(25)"])
    parent = subprocess.Popen([sys.executable, "-B", "-c", script, token, str(marker)], cwd=DESKTOP_ROOT,
                              env={**os.environ, "GEEFOX_DESKTOP_OWNER_PID": str(owner.pid)})
    child_handle = None
    try:
        wait_until(lambda: marker.is_file() and marker.stat().st_size > 0)
        child_pid = int(marker.read_text(encoding="ascii"))
        child_handle = api.OpenProcess(0x100001, False, child_pid)
        assert child_handle and api.WaitForSingleObject(child_handle, 0) == 258
        if owner_exits:
            owner.terminate()
        else:
            windows_sidecars.terminate_sidecars(token)
        assert parent.wait(timeout=3) == (1 if owner_exits else 0)
        assert api.WaitForSingleObject(child_handle, 3000) == 0
        assert unrelated.poll() is None
    finally:
        if child_handle:
            api.CloseHandle(child_handle)
        for process in (parent, unrelated, owner):
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=3)


def test_tcp_listener_is_not_a_connected_chromium() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        report = asyncio.run(probe_browser_profile({
            "kind": "cdp",
            "connectionMode": "connect",
            "cdpEndpoint": f"ws://127.0.0.1:{listener.getsockname()[1]}/not-cdp",
        }, live_launch=True))
    assert report["mode"] == "connect" and report["status"] == "error"
    assert "webdriver" not in report


def test_existing_runtime_data_migration(tmp_path) -> None:
    old = DesktopStore(tmp_path)
    with sqlite3.connect(old.db_path) as database:
        database.execute("ALTER TABLE runtime_profiles DROP COLUMN connection_mode")
        database.execute("UPDATE runtime_profiles SET last_probe_json = ? WHERE id = 'rt_local_chrome'", (
            '{"status":"online","webdriver":false}',
        ))
        database.execute("UPDATE runtime_profiles SET cdp_endpoint = ? WHERE id = 'rt_local_edge'", (
            "ws://127.0.0.1:9991/configured",
        ))
    database.close()
    new = DesktopStore(tmp_path)
    assert [r["id"] for r in new.list_runtimes()] == ["rt_local_edge", "rt_local_chrome", "rt_cloakbrowser"]
    assert new.get_runtime("rt_local_chrome")["connectionMode"] == "launch"
    assert new.get_runtime("rt_local_chrome")["probe"] == {}
    assert new.get_runtime("rt_local_edge")["connectionMode"] == "local-cdp"
    assert new.get_runtime("rt_local_edge")["cdpEndpoint"] == "ws://127.0.0.1:9991/configured"


def test_desktop_agent_cannot_override_actuator_or_use_local_fallback(monkeypatch) -> None:
    agent = agent_server.core_agent
    server = agent_server.core_server
    for module, names in ((agent, ("ActuatorToolkit",)), (server, ("GeeFoxRuleAgent", "get_llm_settings", "update_llm_settings"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    monkeypatch.setattr(agent_server, "get_llm_settings", lambda: agent_server.LLMSettings(actuatorUrl="http://127.0.0.1:8765"))
    monkeypatch.setattr(agent.GeeFoxRuleAgent, "stream_session", lambda self, **kwargs: kwargs)
    monkeypatch.setattr(agent_server.ActuatorToolkit, "_use_remote_actuator", AsyncMock(return_value=False))
    url = "http://127.0.0.1:18785"
    app = agent_server.create_desktop_agent(url)
    assert TestClient(app).get("/config").json()["actuatorUrl"] == url
    result = server.GeeFoxRuleAgent().stream_session(llm_override={"actuatorUrl": "http://127.0.0.1:8765"})
    assert result["llm_override"]["actuatorUrl"] == url
    with pytest.raises(RuntimeError, match="Desktop"):
        asyncio.run(agent_server.DesktopActuatorToolkit(graph_builder=agent.CanvasGraphBuilder())._use_remote_actuator())


def test_desktop_agent_settings_are_saved_and_failed_writes_are_reported(tmp_path, monkeypatch) -> None:
    agent = agent_server.core_agent
    server = agent_server.core_server
    for module, names in ((agent, ("ActuatorToolkit",)), (server, ("GeeFoxRuleAgent", "get_llm_settings", "update_llm_settings"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    path = tmp_path / "agent-settings.json"
    monkeypatch.setattr(agent_server.core_config, "_SETTINGS_FILE", path)
    monkeypatch.setattr(agent_server.core_config, "_CURRENT_SETTINGS", None)
    key = "test-model-key-for-local-fixture"
    client = TestClient(agent_server.create_desktop_agent("http://127.0.0.1:19876"))
    response = client.put("/config", json={
        "baseUrl": "http://127.0.0.1:12345/v1", "model": "fixture-model", "apiKey": key, "temperature": 0.5,
    })
    assert response.status_code == 200
    assert response.json()["hasApiKey"] is True
    assert response.json()["apiKeyMasked"] == key[:6] + "*" * (len(key) - 12) + key[-6:]
    assert key not in response.text
    assert json.loads(path.read_text(encoding="utf-8"))["apiKey"] == key
    assert client.put("/config", json={"model": "renamed-model", "apiKey": ""}).status_code == 200
    assert json.loads(path.read_text(encoding="utf-8"))["apiKey"] == key
    monkeypatch.setattr(agent_server.core_config, "_SETTINGS_FILE", tmp_path / "missing" / "agent.json")
    assert client.put("/config", json={"model": "unsaved-model"}).status_code == 500
    assert client.get("/config").json()["model"] == "renamed-model"


def test_desktop_agent_lists_and_tests_models_with_draft_settings(monkeypatch) -> None:
    import httpx

    agent = agent_server.core_agent
    server = agent_server.core_server
    for module, names in ((agent, ("ActuatorToolkit",)), (server, ("GeeFoxRuleAgent", "get_llm_settings", "update_llm_settings"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    monkeypatch.setattr(agent_server, "get_llm_settings", lambda: agent_server.LLMSettings(
        baseUrl="http://provider.example/v1", apiKey="local-fixture-credential",
    ))
    calls = []

    def provider(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer local-fixture-credential"
        calls.append(request.url.path)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [
                {"id": "example-model", "object": "model", "created": 0, "owned_by": "fixture"},
            ]})
        assert json.loads(request.content)["messages"] == [{"role": "user", "content": "hi"}]
        assert json.loads(request.content)["model"] == "example-model"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=
            'data: {"id":"fixture","object":"chat.completion.chunk","created":0,"model":"example-model",'
            '"choices":[{"index":0,"delta":{"content":"Hello"},"finish_reason":null}]}\n\ndata: [DONE]\n\n')

    openai_client = agent_server.AsyncOpenAI

    def make_client(**kwargs):
        return openai_client(**{**kwargs, "http_client": httpx.AsyncClient(transport=httpx.MockTransport(provider))})

    monkeypatch.setattr(agent_server, "AsyncOpenAI", make_client)
    test = TestClient(agent_server.create_desktop_agent("http://127.0.0.1:19876"))
    assert test.post("/config/models", json={"baseUrl": "http://other.example/v1"}).status_code == 422
    assert not calls
    config = {"baseUrl": "http://provider.example/v1"}
    assert test.post("/config/models", json=config).json() == {"models": ["example-model"]}
    response = test.post("/config/test", json={**config, "model": "example-model", "temperature": 0.4})
    assert response.status_code == 200
    assert response.json()["firstTokenMs"] >= 0
    assert calls == ["/v1/models", "/v1/chat/completions"]


def test_initial_default_runtime_priority(tmp_path: Path, monkeypatch) -> None:
    cloak = tmp_path / "cloak" / "chrome.exe"
    chrome = tmp_path / "chrome" / "chrome.exe"
    edge = tmp_path / "edge" / "msedge.exe"
    for p in (cloak, chrome, edge):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()

    cases = [
        ("all", {"cloakbrowser": [cloak], "local-chrome": [chrome], "local-edge": [edge]}, "rt_cloakbrowser"),
        ("chrome_edge", {"cloakbrowser": [], "local-chrome": [chrome], "local-edge": [edge]}, "rt_local_chrome"),
        ("edge_only", {"cloakbrowser": [], "local-chrome": [], "local-edge": [edge]}, "rt_local_edge"),
        ("none", {"cloakbrowser": [], "local-chrome": [], "local-edge": []}, "rt_local_edge"),
    ]
    for name, table, expected in cases:
        monkeypatch.setattr(runtime_providers, "_candidate_paths", table.__getitem__)
        store = DesktopStore(tmp_path / f"db_{name}")
        assert store.get_runtime()["id"] == expected

    # Verify cloakbrowser subdirectories skip staging dirs and prefer newer versions
    monkeypatch.undo()
    cache = tmp_path / "cloak_cache"
    (cache / "chromium-146.0.7680.177.5").mkdir(parents=True)
    older = cache / "chromium-146.0.7680.177.5" / "chrome.exe"
    older.touch()
    (cache / "chromium-146.0.7680.177.10").mkdir(parents=True)
    newer = cache / "chromium-146.0.7680.177.10" / "chrome.exe"
    newer.touch()
    partial = cache / "chromium-999.0.0.0.partial-abc"
    partial.mkdir(parents=True)
    (partial / "chrome.exe").touch()
    monkeypatch.setenv("CLOAKBROWSER_CACHE_DIR", str(cache))
    detected = runtime_providers.detect_executable_path("cloakbrowser")
    assert detected == str(newer)


def test_cloakbrowser_installer_flow(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import io
    import tarfile
    from threading import Thread
    import zipfile

    _, archive_name, rel_binary = cloakbrowser_installer.get_platform_spec()
    payload_buf = io.BytesIO()
    raw_payload = os.urandom(128 * 1024)
    if archive_name.endswith(".zip"):
        with zipfile.ZipFile(payload_buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr(f"cloakbrowser-dist/{rel_binary}", raw_payload)
    else:
        with tarfile.open(fileobj=payload_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(f"cloakbrowser-dist/{rel_binary}")
            info.size = len(raw_payload)
            tf.addfile(info, io.BytesIO(raw_payload))
    archive_bytes = payload_buf.getvalue()
    valid_sha = hashlib.sha256(archive_bytes).hexdigest()
    slow_gate = Event()
    mode = {"sums": "valid", "slow": False}

    class MockReleaseHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            host = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/releases":
                body = json.dumps([{
                    "tag_name": "chromium-v146.0.7680.177.5",
                    "draft": False,
                    "assets": [
                        {"name": archive_name, "browser_download_url": f"{host}/{archive_name}"},
                        {"name": "SHA256SUMS", "browser_download_url": f"{host}/SHA256SUMS"},
                    ],
                }]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/SHA256SUMS":
                digest = valid_sha if mode["sums"] == "valid" else ("0" * 64)
                body = f"version=146.0.7680.177.5\n{digest}  {archive_name}\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == f"/{archive_name}":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(archive_bytes)))
                self.end_headers()
                if mode["slow"]:
                    half = max(1, len(archive_bytes) // 2)
                    self.wfile.write(archive_bytes[:half])
                    self.wfile.flush()
                    slow_gate.wait(timeout=3.0)
                    try:
                        self.wfile.write(archive_bytes[half:])
                        self.wfile.flush()
                    except OSError:
                        pass
                else:
                    self.wfile.write(archive_bytes)
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockReleaseHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cache_dir = tmp_path / "cloak_cache"
        monkeypatch.setenv("CLOAKBROWSER_CACHE_DIR", str(cache_dir))
        monkeypatch.setenv("GEEFOX_CLOAKBROWSER_RELEASES_API", f"http://127.0.0.1:{server.server_port}/releases")
        monkeypatch.delenv("GEEFOX_CLOAKBROWSER_PATH", raising=False)
        monkeypatch.delenv("CLOAKBROWSER_BINARY_PATH", raising=False)

        app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
        with TestClient(app) as client:
            assert client.post("/desktop/runtimes/rt_local_chrome/install").status_code == 400
            assert client.get("/desktop/runtimes/rt_cloakbrowser/install").json()["state"] == "idle"

            # 1) Bad checksum fails cleanly and keeps cache clean
            mode["sums"] = "bad"
            assert client.post("/desktop/runtimes/rt_cloakbrowser/install").status_code == 200
            wait_until(lambda: client.get("/desktop/runtimes/rt_cloakbrowser/install").json()["state"] != "running", timeout=10)
            failed = client.get("/desktop/runtimes/rt_cloakbrowser/install").json()
            assert failed["state"] == "error"
            assert "校验失败" in (failed["error"] or "")
            assert not (cache_dir / "chromium-146.0.7680.177.5" / rel_binary).exists()

            # 2) Cancellation cleans up staging/temp files
            mode["sums"] = "valid"
            mode["slow"] = True
            slow_gate.clear()
            assert client.post("/desktop/runtimes/rt_cloakbrowser/install").status_code == 200
            wait_until(lambda: client.get("/desktop/runtimes/rt_cloakbrowser/install").json()["downloadedBytes"] > 0, timeout=5)
            assert client.delete("/desktop/runtimes/rt_cloakbrowser/install").status_code == 200
            slow_gate.set()
            wait_until(lambda: client.get("/desktop/runtimes/rt_cloakbrowser/install").json()["state"] != "running", timeout=5)
            cancelled = client.get("/desktop/runtimes/rt_cloakbrowser/install").json()
            assert cancelled["state"] == "cancelled"
            assert not any(p.name.startswith("cloakbrowser-") for p in cache_dir.glob("*"))

            # 3) Full successful download -> SHA-256 verify -> extract -> bootstrap installed=True
            mode["slow"] = False
            assert client.post("/desktop/runtimes/rt_cloakbrowser/install").status_code == 200
            wait_until(lambda: client.get("/desktop/runtimes/rt_cloakbrowser/install").json()["state"] != "running", timeout=10)
            done = client.get("/desktop/runtimes/rt_cloakbrowser/install").json()
            assert done["state"] == "completed"
            assert done["progress"] == 100
            expected_bin = cache_dir / "chromium-146.0.7680.177.5" / rel_binary
            assert expected_bin.is_file()
            assert done["executablePath"] == str(expected_bin)

            runtimes = client.get("/desktop/bootstrap").json()["runtimes"]
            cloak_rt = next(r for r in runtimes if r["id"] == "rt_cloakbrowser")
            assert cloak_rt["installation"]["installed"] is True
            assert cloak_rt["installation"]["executablePath"] == str(expected_bin)
    finally:
        slow_gate.set()
        server.shutdown()
        server.server_close()


def test_runtime_default_headless_and_unchanged_save_preserves_probe(tmp_path: Path, monkeypatch) -> None:
    chrome = tmp_path / "chrome.exe"
    chrome.touch()
    missing_edge = tmp_path / "missing" / "msedge.exe"
    paths = {"local-chrome": [chrome], "local-edge": [missing_edge], "cloakbrowser": []}
    monkeypatch.setattr(runtime_providers, "_candidate_paths", paths.__getitem__)

    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    store = app.state.desktop_store
    with TestClient(app) as client:
        boot = client.get("/desktop/bootstrap").json()
        assert all(rt["headless"] is True for rt in boot["runtimes"])

        probe_payload = {
            "status": "online",
            "mode": "launch",
            "checkedAt": "2026-11-27T07:00:00+00:00",
            "kernelVersion": "Chrome 135.0.0.0",
        }
        with sqlite3.connect(store.db_path) as conn:
            conn.execute(
                "UPDATE runtime_profiles SET last_probe_json = ? WHERE id = 'rt_local_chrome'",
                (json.dumps(probe_payload),),
            )
            conn.execute(
                "UPDATE runtime_profiles SET executable_path = ? WHERE id = 'rt_local_edge'",
                (str(missing_edge),),
            )

        # Unchanged empty save and identical-value save must preserve probe report
        empty_save = client.put("/desktop/runtimes/rt_local_chrome", json={})
        assert empty_save.status_code == 200
        assert empty_save.json()["probe"] == probe_payload

        rt = empty_save.json()
        same_save = client.put("/desktop/runtimes/rt_local_chrome", json={
            "executablePath": rt["executablePath"],
            "connectionMode": rt["connectionMode"],
            "cdpEndpoint": rt["cdpEndpoint"],
            "userDataDir": rt["userDataDir"],
            "tabIsolation": rt["tabIsolation"],
            "headless": rt["headless"],
            "proxyUrl": rt["proxyUrl"],
        })
        assert same_save.status_code == 200
        assert same_save.json()["probe"] == probe_payload

        # Changing a field resets probe report
        changed_save = client.put("/desktop/runtimes/rt_local_chrome", json={"headless": False})
        assert changed_save.status_code == 200
        assert changed_save.json()["headless"] is False
        assert changed_save.json()["probe"] == {}

        # Uninstalled Edge with stale saved executable path reports uninstalled + configuredPathMissing
        refreshed = client.get("/desktop/bootstrap").json()["runtimes"]
        edge_rt = next(item for item in refreshed if item["id"] == "rt_local_edge")
        assert edge_rt["installation"]["installed"] is False
        assert edge_rt["installation"]["configuredPathMissing"] is True

        # CloakBrowser always enforces launch connection mode (both via API save and legacy DB normalization)
        cloak_exe = tmp_path / "cloak.exe"
        cloak_exe.touch()
        cloak_put = client.put(
            "/desktop/runtimes/rt_cloakbrowser",
            json={"connectionMode": "connect", "executablePath": str(cloak_exe)},
        )
        assert cloak_put.status_code == 200
        assert cloak_put.json()["connectionMode"] == "launch"

    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE runtime_profiles SET connection_mode = 'connect', tag = '系统自带' WHERE id = 'rt_cloakbrowser'")
    reopened = DesktopStore(tmp_path / "data")
    cloak_after = reopened.get_runtime("rt_cloakbrowser")
    assert cloak_after["connectionMode"] == "launch"
    assert cloak_after["tag"] == "指纹浏览器"


def test_cloakbrowser_macos_linux_resolution_and_safe_tar_symlinks(tmp_path: Path, monkeypatch) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import io
    import tarfile
    from threading import Thread

    installer = cloakbrowser_installer.CloakBrowserInstaller()

    good_tar = tmp_path / "good-darwin.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        d = tarfile.TarInfo("cloakbrowser-darwin-arm64/Chromium.app/Contents/Frameworks/Versions/145")
        d.type = tarfile.DIRTYPE
        d.mode = 0o755
        tf.addfile(d)

        core_bytes = b"core-framework"
        cf = tarfile.TarInfo("cloakbrowser-darwin-arm64/Chromium.app/Contents/Frameworks/Versions/145/Core")
        cf.size = len(core_bytes)
        tf.addfile(cf, io.BytesIO(core_bytes))

        bin_bytes = b"chromium-macho"
        bf = tarfile.TarInfo("cloakbrowser-darwin-arm64/Chromium.app/Contents/MacOS/Chromium")
        bf.size = len(bin_bytes)
        bf.mode = 0o755
        tf.addfile(bf, io.BytesIO(bin_bytes))

        sym = tarfile.TarInfo("cloakbrowser-darwin-arm64/Chromium.app/Contents/Frameworks/Versions/Current")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "145"
        tf.addfile(sym)

    staging = tmp_path / "staging"
    staging.mkdir()
    installer._extract_tar(good_tar, staging, Event())
    cloakbrowser_installer._flatten_single_subdir(staging)
    assert (staging / "Chromium.app/Contents/MacOS/Chromium").is_file()
    current_link = staging / "Chromium.app/Contents/Frameworks/Versions/Current"
    assert current_link.is_symlink()
    assert (current_link / "Core").read_bytes() == b"core-framework"

    bad_tar = tmp_path / "bad-escape.tar.gz"
    with tarfile.open(bad_tar, "w:gz") as tf:
        bad_sym = tarfile.TarInfo("cloakbrowser-darwin-arm64/escape")
        bad_sym.type = tarfile.SYMTYPE
        bad_sym.linkname = "../../../outside"
        tf.addfile(bad_sym)

    bad_staging = tmp_path / "bad_staging"
    bad_staging.mkdir()
    with pytest.raises(RuntimeError, match="越界链接"):
        installer._extract_tar(bad_tar, bad_staging, Event())

    releases_payload = [
        {"tag_name": f"chromium-v150.0.0.{i}-pro", "draft": False, "assets": [{"name": "SHA256SUMS", "browser_download_url": "https://example/sums"}]}
        for i in range(35)
    ] + [
        {
            "tag_name": "chromium-v146.0.7680.177.5",
            "draft": False,
            "assets": [
                {"name": "cloakbrowser-linux-x64.tar.gz", "browser_download_url": "https://dl.example/linux-x64.tar.gz"},
                {"name": "cloakbrowser-linux-arm64.tar.gz", "browser_download_url": "https://dl.example/linux-arm64.tar.gz"},
            ],
        },
        {
            "tag_name": "chromium-v145.0.7632.109.2",
            "draft": False,
            "assets": [
                {"name": "cloakbrowser-darwin-arm64.tar.gz", "browser_download_url": "https://dl.example/darwin-arm64.tar.gz"},
                {"name": "cloakbrowser-darwin-x64.tar.gz", "browser_download_url": "https://dl.example/darwin-x64.tar.gz"},
            ],
        },
    ]

    class ReleasesHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            body = json.dumps(releases_payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), ReleasesHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("GEEFOX_CLOAKBROWSER_RELEASES_API", f"http://127.0.0.1:{srv.server_port}/releases")
        ver_da, url_da, _ = cloakbrowser_installer._resolve_release("darwin-arm64", "cloakbrowser-darwin-arm64.tar.gz")
        ver_dx, url_dx, _ = cloakbrowser_installer._resolve_release("darwin-x64", "cloakbrowser-darwin-x64.tar.gz")
        ver_lx, url_lx, _ = cloakbrowser_installer._resolve_release("linux-x64", "cloakbrowser-linux-x64.tar.gz")
        ver_la, url_la, _ = cloakbrowser_installer._resolve_release("linux-arm64", "cloakbrowser-linux-arm64.tar.gz")
        assert (ver_da, url_da) == ("145.0.7632.109.2", "https://dl.example/darwin-arm64.tar.gz")
        assert (ver_dx, url_dx) == ("145.0.7632.109.2", "https://dl.example/darwin-x64.tar.gz")
        assert (ver_lx, url_lx) == ("146.0.7680.177.5", "https://dl.example/linux-x64.tar.gz")
        assert (ver_la, url_la) == ("146.0.7680.177.5", "https://dl.example/linux-arm64.tar.gz")
    finally:
        srv.shutdown()
        srv.server_close()


def test_local_cdp_windows_no_sandbox_and_direct_ws_endpoint(tmp_path: Path, monkeypatch) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    expected_ws = "ws://127.0.0.1:54321/devtools/browser/test-id"

    class VersionHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            assert self.path == "/json/version"
            body = json.dumps({"webSocketDebuggerUrl": expected_ws}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), VersionHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    captured: dict[str, object] = {}

    class FakeProc:
        pid = 43210
        returncode = None

        def terminate(self):
            self.returncode = 0

        def kill(self):
            self.returncode = -9

        async def wait(self):
            self.returncode = 0
            return 0

    class FakeSession:
        async def send(self, method: str):
            assert method == "SystemInfo.getProcessInfo"
            return {"processInfo": [{"type": "browser", "id": 43210}]}

        async def detach(self):
            return None

    class FakeBrowser:
        contexts = [object()]

        async def new_browser_cdp_session(self):
            return FakeSession()

    class FakeChromium:
        async def connect_over_cdp(self, endpoint: str, *, timeout: int):
            captured["endpoint"] = endpoint
            captured["timeout"] = timeout
            return FakeBrowser()

    async def fake_spawn(exe, *args, **kwargs):
        captured["exe"] = exe
        captured["args"] = list(args)
        return FakeProc()

    monkeypatch.setattr(runtime_providers.sys, "platform", "win32")
    monkeypatch.setattr(runtime_providers.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(runtime_providers, "_available_local_port", lambda: srv.server_port)
    monkeypatch.setattr(runtime_providers.asyncio, "create_subprocess_exec", fake_spawn)

    fake_pw = SimpleNamespace(chromium=FakeChromium())
    try:
        browser, proc = asyncio.run(
            runtime_providers._open_local_cdp(
                fake_pw,
                tmp_path,
                {"executable_path": "chrome.exe", "headless": True},
                explicit_port=True,
            )
        )
        assert browser.contexts
        assert proc.pid == 43210
        assert captured["endpoint"] == expected_ws
        assert captured["timeout"] == 15000
        args = captured["args"]
        assert "--no-sandbox" in args
        assert "--no-first-run" in args
        assert "--no-default-browser-check" in args
        assert "--headless=new" in args
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_node_manager_proxy_and_shared_execution(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        pkg_res = client.get("/api/actuator/node-manager/packages")
        assert pkg_res.status_code == 200
        pkgs = {p["id"]: p for p in pkg_res.json()["packages"]}
        assert pkgs["builtin.core"]["enabled"] is True
        assert pkgs["builtin.cache"]["status"] == "needs_config"

        save_res = client.put(
            "/api/actuator/node-manager/configs/builtin.cache/profiles/prof_desk",
            json={
                "name": "桌面本地缓存",
                "isDefault": True,
                "enableAfterSave": True,
                "values": {"driver": "sqlite_local", "dbName": "desk_cache.db"},
            },
        )
        assert save_res.status_code == 200
        assert app.state.node_manager.node_availability("io.cache")["usable"] is True

        run_res = client.post(
            "/api/actuator/runs",
            json={
                "captureStepFrames": False,
                "workflow": {
                    "nodes": [
                        {"id": "start", "slug": "start", "label": "Start", "type": "flow.start", "config": {"browserMode": "none"}},
                        {"id": "c1", "slug": "c1", "label": "Cache", "type": "io.cache", "config": {
                            "operation": "set", "key": "desktop_proxy_key", "value": "ok",
                        }},
                    ],
                    "edges": [{"id": "e1", "source": "start", "target": "c1"}],
                },
            },
        )
        assert run_res.status_code == 200
        body = run_res.json()
        assert body["status"] == "completed", body.get("error")
        assert body["traces"][-1]["output"]["written"] is True


def test_desktop_task_human_checkpoint_live_state_and_preview_interaction(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class PageHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            html = (
                "<!doctype html><html><body style='margin:0'>"
                "<button id='cp-btn' style='position:fixed;inset:0;width:100%;height:100%;font-size:28px' "
                "onclick=\"this.textContent='TASK_BACKEND_OPERATED'\">WAIT</button>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    page_url = f"http://127.0.0.1:{srv.server_port}/"

    workflow = {
        "version": "1.0",
        "id": "rule_task_human_live",
        "name": "任务中心人工介入联调测试",
        "inputs": [],
        "stateSchema": [],
        "nodes": [
            {"id": "start", "slug": "start", "type": "flow.start", "label": "入口"},
            {"id": "nav", "slug": "nav", "type": "page.navigate", "label": "打开网页", "config": {
                "action": "goto", "url": page_url, "waitUntil": "domcontentloaded",
            }},
            {"id": "cp", "slug": "cp", "type": "control.human_checkpoint", "label": "人工点击操作", "config": {
                "title": "请点击按钮", "instructions": "请在实时浏览器中点击按钮", "openBrowserView": True, "timeoutSeconds": 60,
            }},
            {"id": "ext", "slug": "ext", "type": "extract.scalar", "label": "读取结果", "config": {
                "locator": {"strategy": "css", "selector": "#cp-btn"}, "source": "innerText",
            }},
            {"id": "emit", "slug": "emit", "type": "output.emit", "label": "输出结果", "config": {
                "datasetName": "items",
                "source": [{"result": {"$kind": "ref", "path": "ext"}}],
                "exportFormat": "none",
            }},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "nav"},
            {"id": "e2", "source": "nav", "target": "cp"},
            {"id": "e3", "source": "cp", "target": "ext"},
            {"id": "e4", "source": "ext", "target": "emit"},
        ],
    }

    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    try:
        with TestClient(app) as client:
            runtimes = client.get("/desktop/runtimes").json()["runtimes"]
            installed = {r["id"]: r for r in runtimes if (r.get("installation") or {}).get("installed")}
            runtime_id = (
                "rt_local_chrome" if "rt_local_chrome" in installed
                else "rt_local_edge" if "rt_local_edge" in installed
                else None
            )
            save_resp = client.post("/desktop/rules", json={"workflow": workflow})
            assert save_resp.status_code == 200, save_resp.text
            run_payload = {"ruleId": "rule_task_human_live", "headless": True}
            if runtime_id:
                run_payload["runtimeId"] = runtime_id
            run_resp = client.post("/desktop/tasks/run", json=run_payload)
            assert run_resp.status_code == 202, run_resp.text
            run_id = run_resp.json()["runId"]
            session_id = f"task_{run_id}"

            wait_until(
                lambda: len(client.get("/desktop/tasks").json().get("pendingCheckpoints") or []) == 1,
                timeout=25,
            )
            task_page = client.get("/desktop/tasks").json()
            assert task_page["stats"]["waitingHuman"] == 1
            pending = task_page["pendingCheckpoints"][0]
            assert pending["runId"] == run_id
            checkpoint_id = pending["checkpoint"]["checkpointId"]
            task_row = next(t for t in task_page["tasks"] if t["runId"] == run_id)
            assert task_row["sessionId"] == session_id
            assert task_row["activeCheckpoint"]["checkpointId"] == checkpoint_id

            boot = client.get("/desktop/bootstrap").json()
            assert len(boot["pendingCheckpoints"]) == 1 and boot["pendingCheckpoints"][0]["runId"] == run_id

            detail = client.get(f"/desktop/tasks/{run_id}").json()
            assert detail["sessionId"] == session_id
            assert detail["activeCheckpoint"]["checkpointId"] == checkpoint_id
            live_state = detail["liveState"]
            assert live_state["nodeStatuses"]["nav"] == "success"
            assert live_state["nodeStatuses"]["cp"] == "running"
            assert any(t["nodeId"] == "cp" and t["status"] == "running" for t in detail["traces"])

            shot = client.get(f"/api/actuator/sessions/{session_id}/screenshot").json()
            assert shot["pageVersion"]
            click_resp = client.post(
                f"/api/actuator/sessions/{session_id}/preview-action",
                json={"action": "click", "x": 300, "y": 240, "pageVersion": shot["pageVersion"], "captureScreenshot": True},
            )
            assert click_resp.status_code == 200, click_resp.text

            resolve_resp = client.post(
                f"/api/actuator/human-checkpoints/{checkpoint_id}/resolve",
                json={"action": "resume", "userInputs": {}},
            )
            assert resolve_resp.status_code == 200

            wait_until(lambda: client.get(f"/desktop/tasks/{run_id}").json()["status"] == "completed", timeout=15)
            final_detail = client.get(f"/desktop/tasks/{run_id}").json()
            assert final_detail["activeCheckpoint"] is None
            assert final_detail["liveState"] is None
            assert final_detail["datasets"]["items"] == [{"result": "TASK_BACKEND_OPERATED"}]
            assert client.get("/desktop/tasks").json()["stats"]["waitingHuman"] == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_agent_conversation_history_scoped_per_rule_and_deleted_with_rule(tmp_path: Path) -> None:
    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    with TestClient(app) as client:
        template_wf = client.get("/desktop/rules").json()["rules"][0]["workflow"]
        for rid, name in (("rule_agent_a", "流程 A"), ("rule_agent_b", "流程 B")):
            resp = client.post("/desktop/rules", json={"workflow": {**template_wf, "id": rid, "name": name}})
            assert resp.status_code == 200, resp.text

        t1_msgs = [
            {"id": "u1", "role": "user", "parts": [{"type": "text", "content": "帮我抓取标题"}]},
            {"id": "a1", "role": "assistant", "parts": [{"type": "text", "content": "好的，已添加到流程 A"}]},
        ]
        t2_msgs = [
            {"id": "u2", "role": "user", "parts": [{"type": "text", "content": "补充翻页提取"}]},
            {"id": "a2", "role": "assistant", "parts": [{"type": "text", "content": "已增加下一页循环"}]},
        ]
        tb_msgs = [
            {"id": "ub", "role": "user", "parts": [{"type": "text", "content": "流程 B 的需求"}]},
            {"id": "ab", "role": "assistant", "parts": [{"type": "text", "content": "流程 B 已规划完成"}]},
        ]

        r1 = client.put(
            "/desktop/rules/rule_agent_a/agent-threads/thr_a1",
            json={"title": "对话 1", "messages": t1_msgs, "lastStatus": "done", "preview": "好的，已添加到流程 A"},
        )
        assert r1.status_code == 200, r1.text
        created_at_a1 = r1.json()["createdAt"]
        sleep(0.015)

        r2 = client.put(
            "/desktop/rules/rule_agent_a/agent-threads/thr_a2",
            json={"title": "对话 2", "messages": t2_msgs, "lastStatus": "done", "preview": "已增加下一页循环"},
        )
        assert r2.status_code == 200, r2.text

        rb = client.put(
            "/desktop/rules/rule_agent_b/agent-threads/thr_b1",
            json={"title": "流程 B 对话", "messages": tb_msgs, "lastStatus": "done", "preview": "流程 B 已规划完成"},
        )
        assert rb.status_code == 200, rb.text

        list_a = client.get("/api/actuator/desktop/rules/rule_agent_a/agent-threads").json()["threads"]
        assert [t["id"] for t in list_a] == ["thr_a2", "thr_a1"]
        assert all(t["ruleId"] == "rule_agent_a" for t in list_a)

        list_b = client.get("/desktop/rules/rule_agent_b/agent-threads").json()["threads"]
        assert [t["id"] for t in list_b] == ["thr_b1"]

        full_a1 = client.get("/desktop/rules/rule_agent_a/agent-threads/thr_a1").json()
        assert full_a1["messages"] == t1_msgs

        updated_msgs = [*t1_msgs, {"id": "u1b", "role": "user", "parts": [{"type": "text", "content": "继续对话 1"}]}]
        upd_a1 = client.put(
            "/desktop/rules/rule_agent_a/agent-threads/thr_a1",
            json={"title": "对话 1", "messages": updated_msgs, "lastStatus": "done", "preview": "继续对话 1"},
        ).json()
        assert upd_a1["createdAt"] == created_at_a1
        assert upd_a1["messageCount"] == 3
        assert client.get("/desktop/rules/rule_agent_a/agent-threads").json()["threads"][0]["id"] == "thr_a1"

        del_one = client.delete("/desktop/rules/rule_agent_a/agent-threads/thr_a1")
        assert del_one.status_code == 200
        assert client.get("/desktop/rules/rule_agent_a/agent-threads/thr_a1").status_code == 404
        assert [t["id"] for t in client.get("/desktop/rules/rule_agent_a/agent-threads").json()["threads"]] == ["thr_a2"]

        del_rule = client.delete("/desktop/rules/rule_agent_a")
        assert del_rule.status_code == 200
        assert client.get("/desktop/rules/rule_agent_a/agent-threads").json()["threads"] == []
        assert [t["id"] for t in client.get("/desktop/rules/rule_agent_b/agent-threads").json()["threads"]] == ["thr_b1"]


def test_task_step_screenshots_setting_default_toggle_and_execution(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class PageHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            body = b"<html><body><h1>Step Shot Target</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    target_url = f"http://127.0.0.1:{srv.server_port}/"

    app = create_desktop_app(data_dir=tmp_path / "data", dist_dir=tmp_path / "dist-web")
    try:
        with TestClient(app) as client:
            boot = client.get("/desktop/bootstrap").json()
            assert boot["taskCaptureStepScreenshots"] is True
            assert client.get("/desktop/tasks").json()["captureStepScreenshots"] is True

            # Backward compatibility: updating maxParallel alone must keep captureStepScreenshots intact
            put_parallel = client.put("/desktop/tasks/settings", json={"maxParallel": 4})
            assert put_parallel.status_code == 200
            assert put_parallel.json() == {"maxParallel": 4, "captureStepScreenshots": True}

            workflow = {
                "version": "1.0",
                "id": "rule_step_shots",
                "name": "步骤截图开关测试",
                "description": "测试开启和关闭执行时截图",
                "inputs": [],
                "stateSchema": [],
                "nodes": [
                    {
                        "id": "s_start",
                        "slug": "start",
                        "type": "flow.start",
                        "label": "流程入口",
                        "position": {"x": 50, "y": 100},
                        "config": {"viewportWidth": 1280, "viewportHeight": 800},
                    },
                    {
                        "id": "s_nav",
                        "slug": "nav",
                        "type": "page.navigate",
                        "label": "打开测试页",
                        "position": {"x": 320, "y": 100},
                        "config": {"action": "goto", "url": target_url, "waitUntil": "domcontentloaded"},
                    },
                ],
                "edges": [{"id": "e1", "source": "s_start", "target": "s_nav", "sourceHandle": "out", "targetHandle": "in"}],
            }
            saved_rule = client.post("/desktop/rules", json={"workflow": workflow})
            assert saved_rule.status_code == 200, saved_rule.text

            # Disable step screenshots and run a real task
            put_off = client.put("/desktop/tasks/settings", json={"captureStepScreenshots": False})
            assert put_off.status_code == 200
            assert put_off.json() == {"maxParallel": 4, "captureStepScreenshots": False}
            assert client.get("/desktop/bootstrap").json()["taskCaptureStepScreenshots"] is False

            run_off = client.post("/desktop/tasks/run", json={"ruleId": "rule_step_shots", "headless": True})
            assert run_off.status_code == 202, run_off.text
            run_id_off = run_off.json()["runId"]
            wait_until(lambda: client.get(f"/desktop/tasks/{run_id_off}").json()["status"] == "completed", timeout=20)
            detail_off = client.get(f"/desktop/tasks/{run_id_off}").json()
            nav_trace_off = next(t for t in detail_off["traces"] if t["nodeId"] == "s_nav")
            assert nav_trace_off["screenshotArtifact"] is None

            # Re-enable step screenshots and run again
            put_on = client.put("/desktop/tasks/settings", json={"captureStepScreenshots": True})
            assert put_on.status_code == 200
            assert put_on.json()["captureStepScreenshots"] is True

            run_on = client.post("/desktop/tasks/run", json={"ruleId": "rule_step_shots", "headless": True})
            assert run_on.status_code == 202, run_on.text
            run_id_on = run_on.json()["runId"]
            wait_until(lambda: client.get(f"/desktop/tasks/{run_id_on}").json()["status"] == "completed", timeout=20)
            detail_on = client.get(f"/desktop/tasks/{run_id_on}").json()
            nav_trace_on = next(t for t in detail_on["traces"] if t["nodeId"] == "s_nav")
            assert nav_trace_on["screenshotArtifact"] is not None
            assert nav_trace_on["screenshotArtifact"]["url"]
    finally:
        srv.shutdown()
        srv.server_close()

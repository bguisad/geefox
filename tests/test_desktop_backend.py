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
from backend.store import DesktopStore, _legacy_seed_workflows
from backend import agent_server, runtime_providers, windows_sidecars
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
        assert [r["features"] for r in data["runtimes"]] == [
            ["本地启动", "CDP连接"], ["本地启动", "CDP连接"], ["本地启动", "CDP连接", "随机指纹"],
        ]
        assert data["runtimes"][2]["summary"] == "CloakBrowser 是一款开源的指纹浏览器，可以随机/自定义指纹，适用于反爬对抗。"
        assert data["activeRuntime"]["id"] == "rt_local_chrome"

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
        second = client.post("/desktop/tasks/run", json={"ruleId": rule["id"], "inputs": {"index": 2}, "headless": True}).json()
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
    assert launches == [(1, False), (2, True)]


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


def test_configuration_changes_preserve_agent_session(tmp_path) -> None:
    app = create_desktop_app(data_dir=tmp_path)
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
        assert seen[-1] == ("chrome", False, False)

        client.put("/desktop/runtimes/rt_local_edge", json={"headless": True, "connectionMode": "launch"}).raise_for_status()
        client.post("/desktop/runtimes/rt_local_edge/default").raise_for_status()
        assert hub.sessions["editor-fixture"] is previous
        # Non-editor callers can finish using their existing browser session.
        assert client.post("/api/actuator/runs", json=payload).json()["status"] == "completed"
        assert seen[-1][0] == "chrome"

        editor_run()
        current = hub.sessions["editor-fixture"]
        assert current is not previous and current.execution_lock is previous.execution_lock
        assert seen[-1] == ("msedge", True, True)
        current.provider._context_closed = True
        editor_run()
        assert hub.sessions["editor-fixture"] is not current
        assert seen[-1] == ("msedge", True, True)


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

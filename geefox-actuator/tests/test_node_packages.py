import httpx
import pytest

from geefox_actuator.node_packages import NodePackage
from geefox_actuator.server.app import create_actuator_app
from geefox_agent.graph_builder import CanvasGraphBuilder


def make_package(version="1.0.0"):
    return NodePackage.model_validate({
        "manifest": {"id": "custom.test.clean_text", "version": version},
        "node": {
            "label": "清洗文本", "description": "整理列表项文本",
            "entryId": "read", "exitId": "format",
            "params": [{"key": "text", "label": "原文", "kind": "string", "required": True}],
            "outputs": [{"name": "value", "type": "string", "path": "format.value.text", "required": True}],
        },
        "graph": {
            "nodes": [
                {"id": "read", "slug": "read", "type": "data.transform", "label": "准备数据",
                 "config": {"operation": "composeObject", "fields": {"text": "{{$input.text}}"}}},
                {"id": "format", "slug": "format", "type": "data.transform", "label": "整理文本",
                 "config": {"operation": "composeObject", "fields": {"text": "{{read.value.text}}!"}}},
            ],
            "edges": [{"id": "read-format", "source": "read", "target": "format"}],
        },
    })


@pytest.mark.asyncio
async def test_package_roundtrip_catalog_pin_and_nested_trace(tmp_path):
    app = create_actuator_app(str(tmp_path))
    package = make_package()
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        bundle = await client.post("/node-packages/export", json=package.model_dump(mode="json"))
        bundle.raise_for_status()
        assert NodePackage.decode(bundle.content).digest == package.digest
        installed = await client.post("/node-packages", content=bundle.content)
        installed.raise_for_status()
        catalog = installed.json()["catalog"]["nodes"]
        builder = CanvasGraphBuilder(installed_specs=catalog)
        assert builder.search_custom_nodes("清洗")[0]["type"] == package.type
        custom, _ = builder.upsert_node("clean", package.type, config={"text": "你好"})
        assert custom["packageDigest"] == package.digest
        workflow = {"nodes": [custom]}

        run = await client.post("/runs", json={"workflow": workflow})
        report = run.json()
        assert report["status"] == "completed", report
        assert report["nodeOutputs"] == {"clean": {"value": "你好!"}}
        assert [trace["slug"] for trace in report["traces"][0]["children"]] == ["read", "format"]

        newer = make_package("1.1.0")
        await client.post("/node-packages", content=newer.encode())
        specs = (await client.get("/protocol/node-specs")).json()["nodes"]
        assert [spec["type"] for spec in specs if spec.get("preferred")] == [newer.type]

        await client.delete(f"/node-packages/{package.type}")
        missing = (await client.post("/runs", json={"workflow": workflow})).json()
        assert missing["status"] == "failed" and package.type in missing["error"]
        changed = make_package()
        changed.node.description = "不同内容"
        await client.post("/node-packages", content=changed.encode())
        invalid = (await client.post("/runs", json={"workflow": workflow})).json()
        assert invalid["status"] == "failed" and "原始版本" in invalid["error"]


def test_package_install_rejects_code_and_cyclic_dependencies(tmp_path):
    from geefox_actuator.node_packages import NodeRegistry

    registry = NodeRegistry(tmp_path)
    package = make_package()
    package.graph.nodes[0].type = "code.script"
    with pytest.raises(ValueError, match="不能用于封装"):
        registry.install(package)
    package.graph.nodes[0].type = package.type
    package.manifest.dependencies = [package.type]
    package.manifest.dependencyDigests = {package.type: package.digest}
    with pytest.raises(ValueError, match="自身"):
        registry.install(package)
    assert not registry.packages


@pytest.mark.asyncio
async def test_nested_composite_checkpoint_finds_the_failing_internal_step(tmp_path):
    app = create_actuator_app(str(tmp_path))
    child = make_package()
    child.graph.nodes[1].config = {
        "operation": "jmespath", "inputValue": "{{read.value.text}}", "expression": "[",
    }
    parent = NodePackage.model_validate({
        "manifest": {"id": "custom.test.outer", "version": "1.0.0", "dependencies": [child.type],
                     "dependencyDigests": {child.type: child.digest}},
        "node": {"label": "外层封装", "entryId": "inner", "exitId": "inner"},
        "graph": {"nodes": [{"id": "inner", "slug": "inner", "type": child.type, "label": "内层封装",
                             "config": {"text": "example"}, "packageDigest": child.digest}]},
    })
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        missing = await client.post("/node-packages", content=parent.encode())
        assert missing.status_code == 422 and child.type in missing.json()["detail"]
        (await client.post("/node-packages", content=child.encode())).raise_for_status()
        (await client.post("/node-packages", content=parent.encode())).raise_for_status()
        workflow = {"nodes": [
            {"id": "start", "slug": "start", "type": "flow.start", "label": "入口"},
            {"id": "outer", "slug": "outer", "type": parent.type, "label": "外层封装"},
        ], "edges": [{"id": "start-outer", "source": "start", "target": "outer"}]}
        report = (await client.post("/runs", json={
            "workflow": workflow, "sessionId": "node-test", "captureStepInputs": True,
        })).json()
        assert report["status"] == "failed", report
        failed = report["traces"][-1]["children"][0]["children"][-1]
        assert failed["nodeId"] == "format" and failed["checkpointId"]
        replay = await client.post("/sessions/node-test/replay-step", json={
            "workflow": workflow, "nodeId": "outer", "checkpointId": failed["checkpointId"],
        })
        replay.raise_for_status()
        assert replay.json()["trace"]["nodeId"] == "format"
        await client.delete(f"/node-packages/{child.type}")
        rejected = await client.post("/sessions/node-test/replay-step", json={
            "workflow": workflow, "nodeId": "outer", "checkpointId": failed["checkpointId"],
        })
        assert rejected.status_code == 409

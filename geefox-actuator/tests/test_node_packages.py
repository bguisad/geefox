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


def _start_v2_test_http_server():
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            auth = self.headers.get("Authorization", "")
            if self.path == "/health":
                body = json.dumps({"ok": True, "auth": auth}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if auth != "Bearer sec-xyz-123":
                body = json.dumps({"error": "unauthorized"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/v1/users"):
                body = json.dumps({
                    "code": 0,
                    "data": {"id": 42, "name": "Alice", "role": "admin"},
                }).encode("utf-8")
            elif self.path.startswith("/v1/orders"):
                body = json.dumps({
                    "code": 0,
                    "data": {"items": [{"id": "ord-1", "amount": 99}], "total": 1},
                }).encode("utf-8")
            else:
                body = json.dumps({"error": "not found"}).encode("utf-8")
                self.send_response(404)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


@pytest.mark.asyncio
async def test_bundle_v2_http_template_shared_profile_sandbox_and_roundtrip(tmp_path):
    server, base_url = _start_v2_test_http_server()
    try:
        pkg_id = "custom.crm.suite"
        bundle = {
            "manifest": {
                "formatVersion": 2,
                "coreContract": "1.0",
                "kind": "package",
                "id": pkg_id,
                "name": "CRM 测试套件",
                "version": "1.0.0",
                "description": "包含双节点共享加密配置的 HTTP 模板节点包",
                "author": "QA",
                "icon": "Send",
                "themeColor": "#4f7cff",
                "permissions": ["network"],
                "packageConfigSchema": {
                    "title": "CRM 共享凭据",
                    "description": "填写 Base URL 与 Bearer Token",
                    "supportsProfiles": True,
                    "allowNodeOverride": True,
                    "testable": True,
                    "testProbe": {"method": "GET", "path": "/health", "headers": [], "expectedStatusMax": 299},
                    "fields": [
                        {"key": "baseUrl", "label": "Base URL", "kind": "string", "required": True, "default": ""},
                        {"key": "apiKey", "label": "API Token", "kind": "secret", "required": True, "default": ""},
                    ],
                },
                "dependencies": [],
                "dependencyDigests": {},
            },
            "nodes": [
                {
                    "id": f"{pkg_id}.get_user",
                    "slug": "get_user",
                    "label": "查询客户",
                    "description": "查询单个客户信息",
                    "category": "network",
                    "keywords": ["crm", "user"],
                    "requiresPage": False,
                    "implementation": "http_template",
                    "params": [{"key": "userId", "label": "客户 ID", "kind": "string", "required": True, "default": "42"}],
                    "outputs": [
                        {"name": "userName", "type": "string", "required": True, "description": "客户姓名"},
                        {"name": "role", "type": "string", "required": False, "description": "角色"},
                    ],
                    "httpTemplate": {
                        "method": "GET",
                        "url": "/v1/users/{{$input.userId}}",
                        "query": [],
                        "headers": [],
                        "auth": {"type": "bearer", "tokenExpr": "{{$config.apiKey}}", "headerName": "", "usernameExpr": "", "passwordExpr": ""},
                        "bodyMode": "none",
                        "bodyForm": [],
                        "bodyText": "",
                        "multipartFields": [],
                        "responseFormat": "json",
                        "timeoutSeconds": 10.0,
                        "inheritBrowserSession": False,
                        "outputMappings": [
                            {"name": "userName", "type": "string", "expression": "data.name", "required": True},
                            {"name": "role", "type": "string", "expression": "data.role", "required": False},
                        ],
                    },
                },
                {
                    "id": f"{pkg_id}.list_orders",
                    "slug": "list_orders",
                    "label": "查询订单列表",
                    "description": "获取订单列表",
                    "category": "network",
                    "keywords": ["crm", "orders"],
                    "requiresPage": False,
                    "implementation": "http_template",
                    "params": [],
                    "outputs": [{"name": "total", "type": "number", "required": True, "description": "总数"}],
                    "httpTemplate": {
                        "method": "GET",
                        "url": "/v1/orders",
                        "query": [],
                        "headers": [],
                        "auth": {"type": "bearer", "tokenExpr": "{{$config.apiKey}}", "headerName": "", "usernameExpr": "", "passwordExpr": ""},
                        "bodyMode": "none",
                        "bodyForm": [],
                        "bodyText": "",
                        "multipartFields": [],
                        "responseFormat": "json",
                        "timeoutSeconds": 10.0,
                        "inheritBrowserSession": False,
                        "outputMappings": [
                            {"name": "total", "type": "number", "expression": "data.total", "required": True},
                        ],
                    },
                },
            ],
        }

        app = create_actuator_app(str(tmp_path))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            exported = await client.post("/node-packages/v2/export", json=bundle)
            exported.raise_for_status()

            inspected = await client.post("/node-packages/inspect", content=exported.content)
            inspected.raise_for_status()
            inspect_data = inspected.json()
            assert inspect_data["formatVersion"] == 2
            assert inspect_data["requiresConfig"] is True
            assert len(inspect_data["nodes"]) == 2

            sandbox = await client.post("/node-packages/v2/test", json={
                "bundle": bundle,
                "nodeId": f"{pkg_id}.get_user",
                "inputs": {"userId": "42"},
                "configValues": {"baseUrl": base_url, "apiKey": "sec-xyz-123"},
            })
            sandbox.raise_for_status()
            assert sandbox.json()["status"] == "success", sandbox.json()
            assert sandbox.json()["output"] == {"userName": "Alice", "role": "admin"}

            installed = await client.post("/node-packages/v2/install", json={"bundle": bundle, "allowOverwrite": False})
            installed.raise_for_status()
            pkg_meta = next(p for p in installed.json()["catalog"]["packages"] if p["id"] == pkg_id)
            assert pkg_meta["status"] == "needs_config"
            assert pkg_meta["editable"] is True
            assert pkg_meta["exportable"] is True

            probe = await client.post(f"/node-manager/configs/{pkg_id}/test", json={
                "values": {"baseUrl": base_url, "apiKey": "sec-xyz-123"},
            })
            probe.raise_for_status()
            assert probe.json()["ok"] is True

            saved = await client.put(f"/node-manager/configs/{pkg_id}/profiles/new", json={
                "name": "生产环境",
                "values": {"baseUrl": base_url, "apiKey": "sec-xyz-123"},
                "isDefault": True,
                "enableAfterSave": True,
                "testResult": {"status": "ok"},
            })
            saved.raise_for_status()
            pkg_after = next(p for p in saved.json()["catalog"]["packages"] if p["id"] == pkg_id)
            assert pkg_after["status"] == "available"

            specs = (await client.get("/protocol/node-specs")).json()["nodes"]
            custom_types = {s["type"] for s in specs if s.get("managerPackageId") == pkg_id}
            assert custom_types == {f"{pkg_id}.get_user@1.0.0", f"{pkg_id}.list_orders@1.0.0"}

            workflow = {
                "nodes": [
                    {
                        "id": "u1",
                        "slug": "u1",
                        "type": f"{pkg_id}.get_user@1.0.0",
                        "label": "查客户",
                        "config": {"userId": "42"},
                    },
                    {
                        "id": "o1",
                        "slug": "o1",
                        "type": f"{pkg_id}.list_orders@1.0.0",
                        "label": "查订单",
                        "config": {},
                    },
                ],
                "edges": [{"id": "u1-o1", "source": "u1", "target": "o1"}],
            }
            run = (await client.post("/runs", json={"workflow": workflow})).json()
            assert run["status"] == "completed", run
            assert run["nodeOutputs"]["u1"] == {"userName": "Alice", "role": "admin"}
            assert run["nodeOutputs"]["o1"] == {"total": 1}

            dl = await client.get(f"/node-packages/bundle/{pkg_id}/export")
            dl.raise_for_status()
            assert len(dl.content) > 100

            deleted = await client.delete(f"/node-packages/bundle/{pkg_id}")
            deleted.raise_for_status()
            assert not any(p["id"] == pkg_id for p in deleted.json()["catalog"]["packages"])
    finally:
        server.shutdown()


@pytest.mark.asyncio
async def test_bundle_v2_python_handler_permissions_and_sandbox(tmp_path):
    server, base_url = _start_v2_test_http_server()
    try:
        pkg_id = "custom.py.echo"
        code = (
            "async def run(ctx):\n"
            "    ctx.log('starting python custom handler')\n"
            "    resp = await ctx.http.get(ctx.config['baseUrl'].rstrip('/') + '/health')\n"
            "    return {'ok': resp.status_code == 200, 'echo': ctx.inputs.get('msg', '')}\n\n"
            "def test_config(config):\n"
            "    if not str(config.get('baseUrl', '')).startswith('http'):\n"
            "        raise ValueError('baseUrl must start with http')\n"
            "    return 'python test_config ok'\n"
        )
        bundle = {
            "manifest": {
                "formatVersion": 2,
                "coreContract": "1.0",
                "kind": "single",
                "id": pkg_id,
                "name": "Python 自定义节点",
                "version": "1.0.0",
                "description": "测试声明式权限与 ctx.log",
                "author": "QA",
                "icon": "Code2",
                "themeColor": "#8b5cf6",
                "permissions": [],
                "packageConfigSchema": {
                    "title": "Python 节点配置",
                    "description": "测试 test_config 探针",
                    "supportsProfiles": True,
                    "allowNodeOverride": True,
                    "testable": True,
                    "fields": [{"key": "baseUrl", "label": "Base URL", "kind": "string", "required": True, "default": ""}],
                },
                "dependencies": [],
                "dependencyDigests": {},
            },
            "nodes": [
                {
                    "id": pkg_id,
                    "slug": "echo",
                    "label": "Python 探测",
                    "description": "调用 ctx.http 并输出日志",
                    "category": "data",
                    "keywords": ["python"],
                    "requiresPage": False,
                    "implementation": "python_handler",
                    "params": [{"key": "msg", "label": "消息", "kind": "string", "required": True, "default": "hi"}],
                    "outputs": [
                        {"name": "ok", "type": "boolean", "required": True},
                        {"name": "echo", "type": "string", "required": True},
                    ],
                    "pythonHandler": {
                        "code": code,
                        "entryFunction": "run",
                        "testFunction": "test_config",
                    },
                },
            ],
        }

        app = create_actuator_app(str(tmp_path))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            denied = (await client.post("/node-packages/v2/test", json={
                "bundle": bundle,
                "nodeId": pkg_id,
                "inputs": {"msg": "hello"},
                "configValues": {"baseUrl": base_url},
            })).json()
            assert denied["status"] == "error"
            assert "network" in (denied["error"] or "")

            bundle["manifest"]["permissions"] = ["network"]
            allowed = (await client.post("/node-packages/v2/test", json={
                "bundle": bundle,
                "nodeId": pkg_id,
                "inputs": {"msg": "hello"},
                "configValues": {"baseUrl": base_url},
            })).json()
            assert allowed["status"] == "success", allowed
            assert allowed["output"] == {"ok": True, "echo": "hello"}
            assert "starting python custom handler" in allowed["logs"]

            (await client.post("/node-packages/v2/install", json={"bundle": bundle, "allowOverwrite": False})).raise_for_status()
            probe = await client.post(f"/node-manager/configs/{pkg_id}/test", json={
                "values": {"baseUrl": base_url},
            })
            probe.raise_for_status()
            assert probe.json()["ok"] is True
            assert "python test_config ok" in probe.json()["detail"]
    finally:
        server.shutdown()

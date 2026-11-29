"""Actuator-Powered Recon, Live Selector Testing, and Workflow Dry-Run Toolkit.

Every page exploration and selector verification operation executes inside
`geefox-actuator`'s real Playwright Chromium browser session (live JS rendering,
computed styles, NetworkTap XHR capture, and DOMDistiller) — never static curl!
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import suppress
from copy import deepcopy
from typing import Any
import httpx

from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.compiler import compile_workflow
from geefox_actuator.engine.debug import sample_value
from geefox_actuator.engine.kernel import ActuatorRunner
from geefox_actuator.models.ir import GFlowWorkflow
from geefox_actuator.server.sessions import workflow_session_id
from geefox_agent.graph_builder import CanvasGraphBuilder, ConnectionScopeError
from geefox_agent.quality import OutputReview, has_sample, output_samples, preview_rows, review_output


OPENAI_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "actuator_recon_page",
            "description": (
                "Launch/reuse geefox-actuator's real Playwright Chromium browser to render the target URL, "
                "wait for JS hydration, capture XHR/Fetch JSON APIs, and distill the live rendered DOM structure "
                "(repeating list/card selectors, candidate child fields with samples, pagination controls, detail landmarks, overlays)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Target URL to navigate and analyze (omit to re-distill current live page)"},
                    "waitUntil": {
                        "type": "string",
                        "enum": ["domcontentloaded", "load", "networkidle"],
                        "default": "domcontentloaded",
                    },
                    "settleMs": {"type": "integer", "default": 1200, "description": "Extra hydration wait in ms"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_interact_and_recon",
            "description": (
                "Perform an exploratory browser interaction in geefox-actuator (e.g. click a detail link, close a modal, "
                "click a tab, or scroll to trigger lazy loading) and immediately return the updated live DOM structure."
            ),
            "parameters": {
                "type": "object",
                "required": ["actionType"],
                "properties": {
                    "actionType": {
                        "type": "string",
                        "enum": ["click", "scrollBottom", "goto", "goBack", "removeOverlay"],
                    },
                    "selector": {"type": "string", "description": "CSS selector for click or removeOverlay"},
                    "url": {"type": "string", "description": "URL when actionType == goto"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_test_locator",
            "description": (
                "Test a candidate SmartLocator on the live rendered page inside geefox-actuator, visually highlight "
                "matched elements, and return exact matchedCount plus sample texts/hrefs before generating nodes."
            ),
            "parameters": {
                "type": "object",
                "required": ["selector"],
                "properties": {
                    "strategy": {
                        "type": "string",
                        "enum": ["css", "xpath", "role", "text", "label", "placeholder", "testId"],
                        "default": "css",
                    },
                    "selector": {"type": "string"},
                    "roleName": {"type": "string"},
                    "hasText": {"type": "string"},
                    "frameChain": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "canvas_set_workflow_meta",
            "description": "Set a clear human-readable title and description for the workflow on geefox-orchestrator.",
            "parameters": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "canvas_search_custom_nodes",
            "description": "Find installed composite nodes by label, purpose or keyword. Use an empty query to browse available custom nodes.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "canvas_describe_node",
            "description": "Read the exact node configuration, default values, conditional inputs, and output contract before using an unfamiliar node.",
            "parameters": {"type": "object", "required": ["type"], "properties": {"type": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "canvas_upsert_node",
            "description": (
                "Add a single GFlow node (or update an existing node by id) onto the geefox-orchestrator visual canvas "
                "and optionally wire it from an upstream node. Call this step-by-step so the user sees each node appear progressively!"
            ),
            "parameters": {
                "type": "object",
                "required": ["id", "type", "label", "config"],
                "properties": {
                    "id": {"type": "string", "description": "Clean semantic identifier, e.g. 'open_list', 'page_loop', 'extract_cards'"},
                    "slug": {"type": "string", "description": "Variable slug (defaults to id)"},
                    "type": {"type": "string", "description": "Must be a valid node type from protocol/node-specs.json"},
                    "label": {"type": "string", "description": "Concise Chinese label shown on the node card"},
                    "parentId": {"type": "string", "description": "Immediate container ID for nested nodes, or '' for the workflow root. An omitted parent preserves an existing node's location. For a new ordinary node it defaults to the upstream node's scope; output.emit defaults to the workflow root."},
                    "connectFromId": {"type": "string", "description": "Previous node ID with the same parentId. Omit for a container's first child, which starts automatically. For a step after a container, name the container itself, not its last child."},
                    "connectFromHandle": {
                        "type": "string",
                        "default": "out",
                        "description": "Source handle ('out', 'if_true', 'else', 'catch')",
                    },
                    "config": {"type": "object", "description": "Node configuration matching node-specs.json"},
                    "reason": {"type": "string", "description": "Short user-facing reason for this node or edit. For repairs, cite the observed input, output, or failure."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "canvas_remove_node",
            "description": "Remove an obsolete or incorrect node from the canvas.",
            "parameters": {
                "type": "object",
                "required": ["nodeId"],
                "properties": {"nodeId": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_dry_run_workflow",
            "description": (
                "Execute the current canvas workflow on geefox-actuator's real Playwright engine (capped to maxIterationsCap "
                "for fast verification) to verify every node runs cleanly and extracts non-empty structured data!"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "maxIterationsCap": {"type": "integer", "minimum": 1, "maximum": 10, "default": 2},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_inspect_step",
            "description": "Read a step from the last real dry-run: inputs, loop item, output sample, original lengths for shortened text previews, errors and replay checkpoint availability.",
            "parameters": {
                "type": "object", "required": ["nodeId"],
                "properties": {
                    "nodeId": {"type": "string", "description": "Node ID or slug"},
                    "iteration": {"type": "integer", "minimum": 0, "description": "Zero-based loop iteration"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_replay_step",
            "description": "Retry only the failed node with its recorded loop context and previous inputs. For a failure opening page.tab_scope, only open the tab and report its URL/title. If upstream inputs changed, rerun the workflow.",
            "parameters": {
                "type": "object", "required": ["nodeId"],
                "properties": {
                    "nodeId": {"type": "string", "description": "Failed node ID or slug"},
                    "iteration": {"type": "integer", "minimum": 0, "description": "Zero-based loop iteration"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "actuator_review_output",
            "description": "Review the latest dry-run samples against the user's request. Decide accept or repair, explain evidence, and provide checks validated against the full records, including original text lengths.",
            "parameters": {
                "type": "object", "required": ["runId", "decision", "reason"],
                "properties": {
                    "runId": {"type": "string"},
                    "decision": {"type": "string", "enum": ["accept", "repair"]},
                    "reason": {"type": "string", "description": "What the actual samples show and whether they match the requested output"},
                    "checks": {"type": "array", "items": {
                        "type": "object", "required": ["source", "name", "minRecords"],
                        "properties": {
                            "source": {"type": "string", "enum": ["dataset", "node"]},
                            "name": {"type": "string", "description": "Dataset name or extraction node slug from outputSamples"},
                            "minRecords": {"type": "integer", "minimum": 1},
                            "requiredFields": {"type": "array", "items": {"type": "string"}},
                            "uniqueBy": {"type": "string"},
                            "urlFields": {"type": "array", "items": {"type": "string"}},
                            "minTextLengths": {"type": "object", "additionalProperties": {"type": "integer"}},
                        },
                    }},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "agent_request_node_setup",
            "description": (
                "Notify the user when the workflow MUST use one or more [UNAVAILABLE] nodes that require configuration "
                "(e.g., Redis cache, OCR HTTP endpoint, LLM API key, notifications, SQL database, file root, shell whitelist) "
                "or need to be enabled in the Node Manager. Never add [UNAVAILABLE] nodes to the canvas; call this tool instead."
            ),
            "parameters": {
                "type": "object",
                "required": ["summary", "nodes"],
                "properties": {
                    "summary": {"type": "string", "description": "Short explanation of why these nodes are needed and what must be configured."},
                    "nodes": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["nodeType", "reason"],
                            "properties": {
                                "nodeType": {"type": "string", "description": "Exact node type such as 'io.cache' or 'doc.ocr'"},
                                "packageId": {"type": "string", "description": "Optional packageId from node catalog"},
                                "requiredAction": {
                                    "type": "string",
                                    "enum": ["configure_and_enable", "enable", "fix_config"],
                                    "default": "configure_and_enable",
                                },
                                "reason": {"type": "string", "description": "Why this node is required for the user's goal"},
                            },
                        },
                    },
                    "canProceedWithout": {"type": "boolean", "default": False},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "agent_ask_user",
            "description": (
                "Ask the user to choose between multiple valid technical or workflow design options BEFORE building nodes "
                "(e.g., Redis vs local SQLite cache, cache TTL expiry duration, which configured profile to use, deduplication write timing, "
                "notification channel, or target extraction scope). Renders an interactive choice card in chat."
            ),
            "parameters": {
                "type": "object",
                "required": ["title", "questions"],
                "properties": {
                    "title": {"type": "string", "description": "Card title summarizing the decision"},
                    "description": {"type": "string", "description": "Optional brief context explaining the tradeoff"},
                    "questions": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["id", "question", "options"],
                            "properties": {
                                "id": {"type": "string"},
                                "question": {"type": "string"},
                                "multiSelect": {"type": "boolean", "default": False},
                                "allowCustom": {"type": "boolean", "default": True},
                                "options": {
                                    "type": "array",
                                    "minItems": 2,
                                    "items": {
                                        "type": "object",
                                        "required": ["value", "label"],
                                        "properties": {
                                            "value": {"type": "string"},
                                            "label": {"type": "string"},
                                            "description": {"type": "string"},
                                            "recommended": {"type": "boolean", "default": False},
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
    },
]


class ActuatorToolkit:
    """Executes Agent tools against a remote or in-process GeeFox Actuator session."""

    def __init__(
        self,
        graph_builder: CanvasGraphBuilder,
        actuator_url: str = "http://127.0.0.1:8765",
        session_id: str | None = None,
        workspace_session_id: str | None = None,
        catalog: dict[str, Any] | None = None,
    ) -> None:
        self.graph = graph_builder
        self.actuator_url = actuator_url.rstrip("/")
        self.catalog = catalog or {}
        self._session_id = session_id or f"agent_{uuid.uuid4().hex}"
        self._workspace_session_id = workspace_session_id
        self._lease_id = f"agent-{uuid.uuid4().hex}"
        self._remote_leases: set[str] = set()
        self._lease_task: asyncio.Task | None = None
        self._local_session: BrowserSession | None = None
        self._debug_runner: ActuatorRunner | None = None
        self._last_run: dict[str, Any] | None = None
        self._last_run_ok = False
        self._last_graph: list[Any] | None = None

    def _graph_state(self) -> list[Any]:
        workflow = self.graph.snapshot_dict()
        return [workflow[key] for key in ("id", "nodes", "edges", "inputs", "stateSchema")]

    @property
    def session_id(self) -> str:
        if self._workspace_session_id:
            return workflow_session_id(self._workspace_session_id, self.graph.workflow.id)
        return self._session_id

    async def switch_workflow(self, workflow: GFlowWorkflow) -> None:
        if self._local_session is not None:
            await self._local_session.close()
            self._local_session = None
        self.graph.workflow = workflow
        self._last_run = None
        self._last_graph = None
        self._last_run_ok = False
        self._debug_runner = None

    async def _use_remote_actuator(self) -> bool:
        if self._local_session is not None:
            return False
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.put(self._lease_url(self.session_id))
                resp.raise_for_status()
        except httpx.HTTPError:
            if self.session_id in self._remote_leases:
                raise RuntimeError("与 Actuator 的连接中断，无法继续使用原来的浏览器现场。") from None
            return False
        self._remote_leases.add(self.session_id)
        if self._lease_task is None:
            self._lease_task = asyncio.create_task(self._renew_leases())
        return True

    def _lease_url(self, session_id: str) -> str:
        return f"{self.actuator_url}/sessions/{session_id}/leases/{self._lease_id}"

    async def _renew_leases(self) -> None:
        async with httpx.AsyncClient(timeout=3.0) as client:
            while True:
                await asyncio.sleep(12)
                await asyncio.gather(*(client.put(self._lease_url(sid)) for sid in self._remote_leases),
                                     return_exceptions=True)

    async def _get_local_session(self) -> BrowserSession:
        if self._local_session is None:
            self._local_session = BrowserSession(session_id=self.session_id, headless=True)
        return self._local_session

    async def close(self) -> None:
        if self._lease_task is not None:
            self._lease_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._lease_task
            self._lease_task = None
        if self._remote_leases:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await asyncio.gather(*(client.delete(self._lease_url(sid)) for sid in self._remote_leases),
                                     return_exceptions=True)
            self._remote_leases.clear()
        if self._local_session is not None:
            await self._local_session.close()
            self._local_session = None

    async def execute_tool(
        self,
        name: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        """Execute a tool and return `(tool_result_for_llm, graph_patches_for_ui, extra_ui_event)`."""
        if name == "actuator_recon_page":
            return await self._tool_recon_page(args)
        if name == "actuator_interact_and_recon":
            return await self._tool_interact_and_recon(args)
        if name == "actuator_test_locator":
            return await self._tool_test_locator(args)
        if name == "canvas_set_workflow_meta":
            patches = self.graph.set_meta(str(args.get("name", "爬虫流程")), str(args.get("description", "")))
            return {"ok": True, "name": self.graph.workflow.name}, patches, None
        if name == "canvas_describe_node":
            spec = self.graph.describe_node(args["type"])
            if spec is None:
                raise ValueError(f"节点类型 {args['type']!r} 未注册。")
            return {"ok": True, "spec": spec}, [], None
        if name == "canvas_search_custom_nodes":
            return {"ok": True, "nodes": self.graph.search_custom_nodes(str(args.get("query", "")))}, [], None
        if name == "agent_request_node_setup":
            return self._tool_request_node_setup(args)
        if name == "agent_ask_user":
            return self._tool_ask_user(args)
        if name == "canvas_upsert_node":
            node_type = str(args["type"])
            avail = self.graph.get_node_availability(node_type)
            if avail.get("usable") is False:
                return {
                    "ok": False,
                    "errorCode": "NODE_UNAVAILABLE",
                    "error": f"节点 {node_type} 当前不可用（{avail.get('reason') or '尚未配置或已停用'}）。禁止写入不可用节点，请调用 agent_request_node_setup 引导用户配置并开启该节点。",
                    "availability": avail,
                }, [], None
            checkpoint = self.graph.workflow.model_copy(deep=True)
            try:
                node_dict, patches = self.graph.upsert_node(
                    node_id=str(args["id"]),
                    node_type=str(args["type"]),
                    label=str(args.get("label", "")),
                    slug=str(args.get("slug") or args["id"]),
                    config=dict(args.get("config") or {}),
                    parent_id=args.get("parentId"),
                    connect_from_id=args.get("connectFromId"),
                    connect_from_handle=str(args.get("connectFromHandle", "out")),
                )
                issues = self.graph.scope_issues(node_dict["id"])
            except ConnectionScopeError as exc:
                self.graph.workflow = checkpoint
                return {"ok": False, "error": str(exc), "scopeIssues": [exc.issue]}, [], None
            except Exception:
                self.graph.workflow = checkpoint
                raise
            if issues:
                self.graph.workflow = checkpoint
                return {"ok": False, "error": issues[0]["message"], "scopeIssues": issues}, [], None
            parent_id = node_dict["parentId"]
            compiled = compile_workflow(self.graph.workflow)
            return {
                "ok": True,
                "nodeId": node_dict["id"],
                "slug": node_dict["slug"],
                "parentId": parent_id,
                "containerEntry": bool(parent_id and node_dict["id"] in compiled.container_entry_ids(parent_id)),
                "incoming": [
                    {"sourceId": edge.source, "sourceHandle": edge.sourceHandle}
                    for edge in compiled.incoming.get(node_dict["id"], [])
                ],
                "totalNodes": len(self.graph.workflow.nodes),
            }, patches, None
        if name == "canvas_remove_node":
            patches = self.graph.remove_node(str(args["nodeId"]))
            return {"ok": True, "removed": args["nodeId"]}, patches, None
        if name == "actuator_dry_run_workflow":
            return await self._tool_dry_run(args)
        if name == "actuator_inspect_step":
            return self._step_details(self._find_step(args)), [], None
        if name == "actuator_replay_step":
            return await self._tool_replay_step(args)
        if name == "actuator_review_output":
            return self._tool_review_output(args)

        return {"error": f"Unknown tool '{name}'"}, [], None

    async def _tool_recon_page(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        req_body = {
            "url": args.get("url"),
            "waitUntil": args.get("waitUntil", "domcontentloaded"),
            "settleMs": int(args.get("settleMs", 1200)),
        }
        if await self._use_remote_actuator():
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(f"{self.actuator_url}/sessions/{self.session_id}/recon", json=req_body)
                resp.raise_for_status()
                report = resp.json()
        else:
            sess = await self._get_local_session()
            report = await sess.recon_page(
                url=req_body["url"],
                wait_until=req_body["waitUntil"],
                settle_ms=req_body["settleMs"],
            )

        # Strip screenshot bytes from LLM context to keep token budget lean while forwarding summary to UI
        llm_summary = {
            "sessionId": report.get("sessionId"),
            "dom": report.get("dom"),
            "capturedJsonApis": report.get("capturedJsonApis", []),
        }
        ui_evt = {
            "type": "recon_summary",
            "recon": llm_summary,
        }
        return llm_summary, [], ui_evt

    async def _tool_interact_and_recon(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        action = str(args.get("actionType", "click"))
        selector = str(args.get("selector", ""))
        url = str(args.get("url", ""))

        # Construct a temporary 1-node GFlow step to run on the live Actuator session!
        step_node: dict[str, Any]
        if action == "goto":
            step_node = {
                "id": "_probe",
                "slug": "probe",
                "type": "page.navigate",
                "label": "探测跳转",
                "position": {"x": 0, "y": 0},
                "config": {"action": "goto", "url": url, "waitUntil": "domcontentloaded"},
            }
        elif action == "goBack":
            step_node = {
                "id": "_probe",
                "slug": "probe",
                "type": "page.navigate",
                "label": "探测后退",
                "position": {"x": 0, "y": 0},
                "config": {"action": "goBack", "waitUntil": "domcontentloaded"},
            }
        elif action == "scrollBottom":
            step_node = {
                "id": "_probe",
                "slug": "probe",
                "type": "interact.scroll_mouse",
                "label": "探测触底滚动",
                "position": {"x": 0, "y": 0},
                "config": {"action": "scrollToBottomUntilIdle", "maxScrolls": 3, "scrollPauseMs": 700},
            }
        elif action == "removeOverlay":
            step_node = {
                "id": "_probe",
                "slug": "probe",
                "type": "interact.dom_patch",
                "label": "清理遮挡",
                "position": {"x": 0, "y": 0},
                "config": {"action": "removeElements", "locator": {"strategy": "css", "selector": selector, "nth": "all"}},
            }
        else:
            step_node = {
                "id": "_probe",
                "slug": "probe",
                "type": "interact.click",
                "label": "探测点击",
                "position": {"x": 0, "y": 0},
                "config": {"locator": {"strategy": "css", "selector": selector, "nth": "first"}, "awaitNavigation": True},
            }

        mini_wf = {"version": "1.0", "id": "probe_wf", "name": "Probe", "nodes": [step_node], "edges": []}
        if await self._use_remote_actuator():
            async with httpx.AsyncClient(timeout=35.0) as client:
                await client.post(
                    f"{self.actuator_url}/sessions/{self.session_id}/step",
                    json={"workflow": mini_wf, "nodeId": "_probe"},
                )
        else:
            sess = await self._get_local_session()
            await ActuatorRunner(headless=True).run_single_step(mini_wf, "_probe", sess)

        return await self._tool_recon_page({"settleMs": 900})

    async def _tool_test_locator(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        loc = {
            "strategy": args.get("strategy", "css"),
            "selector": args.get("selector", ""),
            "roleName": args.get("roleName", ""),
            "hasText": args.get("hasText", ""),
            "frameChain": args.get("frameChain", []),
            "nth": "all",
        }
        if await self._use_remote_actuator():
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self.actuator_url}/sessions/{self.session_id}/test-locator",
                    json={"locator": loc, "captureScreenshot": True},
                )
                resp.raise_for_status()
                res = resp.json()
        else:
            sess = await self._get_local_session()
            res = (await sess.test_locator(loc, capture_screenshot=False)).model_dump()

        res.pop("screenshotBase64", None)
        res["ok"] = bool(res["matchedCount"]) and not res.get("error")
        if not res["ok"] and not res.get("error"):
            res["error"] = "定位器未命中，请检查当前页面和选择器。"
        return res, [], None

    def _find_step(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._last_run is None:
            raise ValueError("没有可读取的试跑结果，请先试跑当前流程。")
        node_id = args["nodeId"]
        iteration = args.get("iteration")
        matching = [
            trace for trace in self._last_run["traces"]
            if node_id in (trace["nodeId"], trace["slug"]) and (iteration is None or trace.get("iteration") == iteration)
        ]
        if not matching:
            raise ValueError(f"最近一次试跑没有执行步骤 {node_id!r}。请检查它的上游或指定迭代。")
        return next((step for step in matching if step.get("error")), matching[-1])

    def _step_details(self, trace: dict[str, Any]) -> dict[str, Any]:
        result = {
            key: trace.get(key) for key in
            ("nodeId", "slug", "label", "status", "pageUrl", "iteration", "diagnostics", "inputPreview")
        }
        result["stepError"] = sample_value(trace.get("error"))
        text_previews: list[dict[str, Any]] = []
        result["outputSample"] = sample_value(trace.get("output"), text_previews=text_previews)
        if text_previews:
            result["textPreviews"] = text_previews
        result["hasReplayCheckpoint"] = bool(self._step_checkpoint(trace))
        children = trace.get("children") or []
        if children:
            important = sorted(enumerate(children), key=lambda item: item[1].get("status") != "error")[:5]
            result["internalSteps"] = [self._step_details(child) for _, child in sorted(important)]
        return result

    def _step_checkpoint(self, trace: dict[str, Any]) -> str | None:
        if checkpoint := trace.get("checkpointId"):
            return checkpoint
        for child in reversed(trace.get("children") or []):
            if child.get("status") == "error" and (checkpoint := self._step_checkpoint(child)):
                return checkpoint
        return None

    async def _tool_replay_step(self, args: dict[str, Any]):
        step = self._find_step(args)
        checkpoint_id = self._step_checkpoint(step)
        if not checkpoint_id:
            raise ValueError("这个步骤没有失败检查点。请先试跑，或用 inspect_step 查看已有输出。")
        node_id = step["nodeId"]
        if self._debug_runner is not None:
            checkpoint = self._debug_runner.checkpoints.get(checkpoint_id)
            if checkpoint is None:
                raise ValueError("步骤检查点已失效，请重新试跑。")
            sess = await self._get_local_session()
            runner = ActuatorRunner(capture_step_inputs=True)
            trace, recovery = await runner.replay_single_step(self.graph.workflow, node_id, sess, checkpoint)
            raw = trace.model_dump()
        else:
            async with httpx.AsyncClient(timeout=55.0) as client:
                resp = await client.post(
                    f"{self.actuator_url}/sessions/{self.session_id}/replay-step",
                    json={"workflow": self.graph.snapshot_dict(), "nodeId": node_id, "checkpointId": checkpoint_id},
                )
                if resp.status_code in (404, 409):
                    raise ValueError(resp.json()["detail"])
                resp.raise_for_status()
                data = resp.json()
                raw, recovery = data["trace"], data["pageRecovery"]
        verified = raw["status"] == "success"
        details = self._step_details(raw)
        details.update(ok=verified, error=None if verified else details["stepError"], pageRecovery=recovery,
                       inputSource="previous_dry_run", hasReplayCheckpoint=False)
        if raw["nodeType"] == "page.tab_scope":
            details["replayMode"] = "tab_open"
        patches = [{"op": "pin_sample_output", "nodeId": node_id, "sampleOutput": raw["output"]}] if verified and step.get("checkpointId") else []
        return details, patches, None

    def _tool_request_node_setup(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        summary = str(args.get("summary") or "以下节点需要在节点管理器中完成配置并启用后才可继续。").strip()
        pkg_map = {p["id"]: p for p in (self.catalog.get("packages") or []) if isinstance(p, dict) and p.get("id")}
        raw_nodes = args.get("nodes") or []
        seen: set[str] = set()
        enriched: list[dict[str, Any]] = []
        for item in raw_nodes:
            if not isinstance(item, dict) or not item.get("nodeType"):
                continue
            nt = str(item["nodeType"]).strip()
            if nt in seen:
                continue
            seen.add(nt)
            spec = self.graph.describe_node(nt) or {}
            avail = self.graph.get_node_availability(nt)
            cfg_target = avail.get("configTarget") if isinstance(avail.get("configTarget"), dict) else {}
            pkg_id = str(item.get("packageId") or spec.get("managerPackageId") or spec.get("packageId") or cfg_target.get("packageId") or "builtin.core")
            pkg_meta = pkg_map.get(pkg_id, {})
            enriched.append({
                "nodeType": nt,
                "label": spec.get("label") or nt,
                "packageId": pkg_id,
                "packageName": pkg_meta.get("name") or pkg_id,
                "status": avail.get("status", "needs_config"),
                "usable": bool(avail.get("usable", False)),
                "missingFields": list(avail.get("missingFields") or []),
                "requiredAction": str(item.get("requiredAction") or "configure_and_enable"),
                "reason": str(item.get("reason") or avail.get("reason") or ""),
            })
        payload = {
            "summary": summary,
            "nodes": enriched,
            "canProceedWithout": bool(args.get("canProceedWithout", False)),
        }
        return {
            "ok": True,
            "awaitingUser": True,
            "summary": summary,
            "nodes": enriched,
            "instruction": "已向用户展示节点配置引导卡片。请简短说明需要在节点管理器完成哪些配置，然后结束本轮回复等待用户操作。",
        }, [], {"type": "node_setup_required", "payload": payload}

    def _tool_ask_user(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        title = str(args.get("title") or "请确认以下流程方案选项").strip()
        description = str(args.get("description") or "").strip()
        questions: list[dict[str, Any]] = []
        for idx, q in enumerate(args.get("questions") or []):
            if not isinstance(q, dict) or not q.get("question"):
                continue
            opts = [
                {
                    "value": str(o.get("value") or o.get("label") or ""),
                    "label": str(o.get("label") or o.get("value") or ""),
                    "description": str(o.get("description") or ""),
                    "recommended": bool(o.get("recommended", False)),
                }
                for o in (q.get("options") or [])
                if isinstance(o, dict) and (o.get("value") or o.get("label"))
            ]
            if not opts:
                continue
            questions.append({
                "id": str(q.get("id") or f"q_{idx + 1}"),
                "question": str(q["question"]),
                "multiSelect": bool(q.get("multiSelect", False)),
                "allowCustom": bool(q.get("allowCustom", True)),
                "options": opts,
            })
        if not questions:
            raise ValueError("agent_ask_user 至少需要包含一个有效问题及选项。")
        payload = {
            "title": title,
            "description": description,
            "questions": questions,
        }
        return {
            "ok": True,
            "awaitingUser": True,
            "title": title,
            "questionCount": len(questions),
            "instruction": "已向用户展示交互选择卡片。请简短提示用户点选后即可继续，然后结束本轮回复等待用户输入。",
        }, [], {"type": "user_question", "payload": payload}

    def _tool_review_output(self, args: dict[str, Any]):
        review = OutputReview.model_validate(args)
        if self._last_run is None or review.runId != self._last_run["runId"] or self._last_graph != self._graph_state():
            raise ValueError("请先试跑当前版本，再使用最新 runId 验收。")
        if not self._last_run_ok:
            raise ValueError("最近一次试跑未通过，请先修复并复跑。")
        expects_data = any(
            not node.disabled and (node.type.startswith("extract.") or node.type == "output.emit")
            for node in self.graph.workflow.nodes
        )
        report = review_output(review, self._last_run, expects_data)
        return report, [], {"type": "output_review", "report": report}

    async def _tool_dry_run(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        cap = min(10, max(1, int(args.get("maxIterationsCap", 2))))
        self._last_run_ok = False
        scope_issues = self.graph.scope_issues()
        if scope_issues:
            report = {"ok": False, "status": "failed", "stage": "preflight",
                      "error": scope_issues[0]["message"], "scopeIssues": scope_issues}
            return report, [], {"type": "dry_run_report", "report": report}
        graph = self._graph_state()
        wf_dict = deepcopy(self.graph.snapshot_dict())
        has_output = False
        for node in wf_dict["nodes"]:
            if node["type"] == "output.emit" and not node.get("disabled"):
                has_output = True
                node["config"].update(exportFormat="none", webhookUrl="")

        max_cp_timeout = max(
            (
                int((n.get("config") or {}).get("timeoutSeconds") or 300)
                for n in wf_dict["nodes"]
                if n.get("type") == "control.human_checkpoint" and not n.get("disabled")
            ),
            default=0,
        )
        run_timeout = max(90.0, float(max_cp_timeout) + 60.0) if max_cp_timeout else 90.0

        if await self._use_remote_actuator():
            self._debug_runner = None
            async with httpx.AsyncClient(timeout=run_timeout) as client:
                resp = await client.post(
                    f"{self.actuator_url}/runs",
                    json={
                        "workflow": wf_dict,
                        "sessionId": self.session_id,
                        "headless": True,
                        "captureStepFrames": True,
                        "captureStepInputs": True,
                        "maxIterationsCap": cap,
                        "autoSkipHumanCheckpoints": False,
                    },
                )
                resp.raise_for_status()
                run_res = resp.json()
        else:
            sess = await self._get_local_session()
            runner = ActuatorRunner(
                headless=True,
                max_iterations_cap=cap,
                capture_step_inputs=True,
                auto_skip_human_checkpoint=False,
            )
            run_res = (await runner.run(wf_dict, session=sess)).model_dump()
            self._debug_runner = runner

        traces = run_res.get("traces") or []
        # Emit pin_sample_output patches so Orchestrator populates live Variable Picker samples!
        patches: list[dict[str, Any]] = []
        extraction_samples: dict[str, Any] = {}
        for trace in traces:
            if trace.get("status") == "success" and trace.get("output") is not None:
                output = trace["output"]
                patches.append({
                    "op": "pin_sample_output",
                    "nodeId": trace["nodeId"],
                    "sampleOutput": output,
                })
                if trace.get("nodeType") == "extract.structured" and isinstance(output, dict):
                    rows = output.get("items") if "count" in output else None
                    first = next(iter(rows), {}) if isinstance(rows, list) else output
                    if isinstance(first, dict):
                        extraction_samples.setdefault(trace["slug"], {
                            "count": len(rows) if isinstance(rows, list) else int(has_sample(first)),
                            "keys": list(first)[:20],
                            "links": {key: str(value)[:240] for key, value in first.items()
                                      if key in ("url", "href", "link")},
                        })

        datasets = run_res.get("datasets") or {}
        dataset_preview = {name: preview_rows(rows) for name, rows in datasets.items()}
        execution_status = run_res["status"]
        error = run_res.get("error")
        if execution_status != "completed":
            error = error or f"试跑执行未完成（{execution_status}）。"
        elif has_output and not any(has_sample(rows) for rows in datasets.values()):
            error = "试跑没有产出有效记录。请检查列表提取、循环输入和 output.emit 的来源绑定。"
        elif not has_output and extraction_samples and not any(s["count"] for s in extraction_samples.values()):
            error = "结构化提取没有返回有效样本，请重新核对定位器和字段。"

        failed = next((step for step in traces if step.get("error")), None)
        failed_step = {**self._step_details(failed), "error": sample_value(failed["error"])} if failed else None
        self._last_run = run_res
        self._last_graph = graph
        self._last_run_ok = not error
        compact_report = {
            "ok": not error,
            "status": "failed" if error else execution_status,
            "executionStatus": execution_status,
            "durationMs": run_res.get("durationMs"),
            "error": error,
            "runId": run_res["runId"],
            "maxIterationsCap": cap,
            "failedStep": failed_step,
            "extractionSamples": extraction_samples,
            "datasets": dataset_preview,
            "outputSamples": output_samples(run_res),
            "stateCounts": {
                k: len(v) if isinstance(v, list) else 1
                for k, v in (run_res.get("state") or {}).items()
            },
            "stepSummary": [
                {key: t.get(key) for key in ("nodeId", "slug", "status", "iteration")}
                for t in traces[:60]
            ],
        }
        # Ensure JSON-serializable compactness
        compact_report = json.loads(json.dumps(compact_report, ensure_ascii=False, default=str))
        # The workbench needs complete records and trace details. Keep them out of the model's tool result.
        receipt = {
            "runId": run_res["runId"],
            "status": execution_status,
            "traces": traces,
            "datasets": datasets,
        }
        return compact_report, patches, {"type": "dry_run_report", "report": compact_report, "run": receipt}

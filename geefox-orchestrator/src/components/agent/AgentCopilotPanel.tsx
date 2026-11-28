import { StudioButton } from "@/components/ui/StudioButton";
import { Disclosure } from "@/components/ui/Disclosure";
import { Input, Modal } from "@arco-design/web-react";
import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  Bot,
  BrainCircuit,
  CheckCircle2,
  Compass,
  Loader2,
  PanelRightClose,
  Send,
  Settings2,
  ShieldCheck,
  Sparkles,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { patchWorkflow, useWorkflowStore, workspaceSessionId } from "@/store/useWorkflowStore";
import { listDrafts, saveDraft } from "@/engine/workflowDrafts";
import { AgentChanges, summarizeAgentChanges, type AgentChangesReport } from "./AgentChanges";
import { readSse } from "@/engine/sse";
import type { GFlowWorkflow, GraphPatchOp, RunReceipt, WorkflowOperation, WorkflowOperationResult } from "@/protocol/types";

interface LLMFormConfig {
  baseUrl: string;
  apiKey: string;
  model: string;
  temperature: number;
}

interface AgentFeedItem {
  id: string;
  role: "user" | "assistant";
  parts: AgentFeedPart[];
}

interface ReconSummary {
  dom?: {
    title?: string;
    repeatingCollections?: Array<{ containerSelector: string; itemCount: number }>;
    paginationControls?: unknown[];
  };
  capturedJsonApis?: unknown[];
}

interface DryRunReport {
  status: string;
  stage?: "preflight";
  durationMs?: number;
  error?: string | null;
  datasets?: Record<string, { totalCount: number }>;
  failedStep?: { slug: string; label: string; iteration?: number | null; hasReplayCheckpoint?: boolean } | null;
}

interface OutputReviewReport {
  status: "accepted" | "needs_repair";
  reason: string;
  issues: string[];
  checkedSources: Array<{ source: "dataset" | "node"; name: string; totalCount: number }>;
}

interface ToolArgs {
  id?: string;
  nodeId?: string;
  selector?: string;
  reason?: string;
  name?: string;
}

interface ToolResult {
  ok?: boolean;
  error?: string;
  stepError?: string | null;
  inputPreview?: Record<string, unknown> | null;
  outputSample?: unknown;
  textPreviews?: Array<{ path: Array<string | number>; originalLength: number; previewLength: number }>;
  pageRecovery?: "live" | "reopened";
  replayMode?: "tab_open";
  target?: { name: string };
}

type AgentEvent =
  | { type: "status"; content?: string }
  | { type: "thinking" | "done" }
  | { type: "text_delta"; content: string; turnId?: string }
  | { type: "text_discard"; turnId: string }
  | { type: "error"; content: string }
  | { type: "graph_patch"; patches: GraphPatchOp[] }
  | { type: "workflow_operation"; requestId: string; operation: WorkflowOperation }
  | { type: "recon_summary"; recon: ReconSummary }
  | { type: "dry_run_report"; report: DryRunReport; run?: RunReceipt }
  | { type: "output_review"; report: OutputReviewReport }
  | { type: "tool_call"; toolName: string; toolArgs: ToolArgs }
  | { type: "tool_result"; toolName: string; toolResult: ToolResult | null };

type AgentFeedPart =
  | { type: "changes"; report: AgentChangesReport }
  | { type: "text"; content: string; turnId?: string }
  | { type: "error"; content: string }
  | { type: "tool_call"; toolName: string; toolArgs: ToolArgs; result?: ToolResult | null }
  | Extract<AgentEvent, { type: "recon_summary" | "dry_run_report" | "output_review" }>;

function applyAgentEvent(parts: AgentFeedPart[], event: AgentEvent): AgentFeedPart[] {
  switch (event.type) {
    case "text_delta": {
      if (!event.content) return parts;
      const last = parts.at(-1);
      if (last?.type === "text" && last.turnId === event.turnId) {
        return [...parts.slice(0, -1), { type: "text", content: last.content + event.content, turnId: event.turnId }];
      }
      return [...parts, { type: "text", content: event.content, turnId: event.turnId }];
    }
    case "text_discard": {
      const next = parts.filter((part) => !(part.type === "text" && part.turnId === event.turnId));
      return next.length === parts.length ? parts : next;
    }
    case "tool_call":
    case "recon_summary":
    case "output_review":
      return [...parts, event];
    case "dry_run_report":
      return [...parts, { type: event.type, report: event.report }];
    case "tool_result": {
      const index = parts.findIndex((part) =>
        part.type === "tool_call" && part.toolName === event.toolName && part.result === undefined
      );
      return index < 0 ? parts : parts.map((part, i) =>
        i === index && part.type === "tool_call" ? { ...part, result: event.toolResult } : part
      );
    }
    case "error":
      return [...parts, { type: "error", content: event.content }];
    default:
      return parts;
  }
}

const STORAGE_KEY = "geefox_llm_config_v1";

const MARKDOWN_PLUGINS = [remarkGfm];
const QUICK_PROMPTS = [
  "帮我爬取 https://www.baidu.com 上的最新热搜的标题和url",
  "帮我爬取 https://blog.netlab.360.com 的最新的十条文章的详情",
];
const BROWSER_TOOLS = new Set(["actuator_recon_page", "actuator_interact_and_recon", "actuator_test_locator"]);
const TOOL_LABELS: Record<string, string> = {
  actuator_recon_page: "勘探页面",
  actuator_interact_and_recon: "操作并检查页面",
  actuator_test_locator: "验证元素定位",
  canvas_set_workflow_meta: "更新流程信息",
  workspace_list_workflows: "查看流程列表",
  workspace_create_workflow: "新建流程",
  workspace_open_workflow: "打开流程",
  workspace_rename_workflow: "重命名流程",
  workspace_delete_workflow: "删除流程",
  canvas_describe_node: "查看节点参数",
  canvas_search_custom_nodes: "搜索自定义节点",
  canvas_upsert_node: "写入节点",
  canvas_remove_node: "移除节点",
  actuator_dry_run_workflow: "真机试跑",
  actuator_inspect_step: "检查步骤",
  actuator_replay_step: "单步复验",
  actuator_review_output: "验收采集结果",
};

function AgentThinking() {
  return <div className="agent-thinking" role="status">
    <BrainCircuit size={15} strokeWidth={1.7} aria-hidden="true" />
    <span>思考中</span>
    <span className="agent-thinking-dots" aria-hidden="true"><i /><i /><i /></span>
  </div>;
}

function AgentReport({ icon: Icon, heading, note, status, children }: {
  icon: LucideIcon; heading: string; note?: string; status?: "success" | "error" | "warning"; children?: React.ReactNode;
}) {
  return <section className="agent-report">
    <header><Icon size={15} aria-hidden="true" /><h3>{heading}</h3>
      {note && <span className="agent-report-note" data-status={status}>{note}</span>}
    </header>
    {children && <div className="agent-report-body">{children}</div>}
  </section>;
}

function AgentFeedEntry({ part, streaming, activeText, markdown }: {
  part: AgentFeedPart; streaming: boolean; activeText?: boolean; markdown: boolean;
}) {
  switch (part.type) {
    case "changes":
      return <AgentChanges report={part.report} />;
    case "text":
      return markdown ? (
        <div className="copilot-markdown" data-streaming={activeText ? "true" : undefined}>
          <ReactMarkdown
            remarkPlugins={MARKDOWN_PLUGINS}
            skipHtml
            disallowedElements={["img"]}
            components={{
              table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
              a: ({ node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
            }}
          >{part.content}</ReactMarkdown>
        </div>
      ) : <div className="copilot-user-text">{part.content}</div>;
    case "error":
      return (
        <div role="alert" className="agent-alert"><AlertCircle size={16} aria-hidden="true" /><p>{part.content}</p></div>
      );
    case "tool_call": {
      const inspected = part.toolName === "actuator_inspect_step" || part.toolName === "actuator_replay_step";
      const result = part.result;
      const target = result?.target?.name || part.toolArgs?.name || part.toolArgs?.id || part.toolArgs?.nodeId || part.toolArgs?.selector;
      const failure = result?.error || result?.ok === false;
      return (
        <div className="agent-tool">
          <div className="agent-tool-row">
            <span className="agent-tool-icon"><Wrench size={13} aria-hidden="true" /></span>
            <div className="agent-tool-copy">
              <span data-tooltip={part.toolName}>{TOOL_LABELS[part.toolName] ?? part.toolName}</span>
              {target && <code data-tooltip={target}>{target}</code>}
            </div>
            {result !== undefined ? (
              failure ? <AlertCircle size={15} role="img" aria-label="工具执行失败" className="agent-tool-failed" />
                : <CheckCircle2 size={15} role="img" aria-label="工具执行完成" className="agent-tool-completed" />
            ) : streaming ? (
              <Loader2 size={15} role="img" aria-label="工具执行中" className="agent-tool-running animate-spin" />
            ) : null}
          </div>
          {result && (inspected || result.error) && (
            <Disclosure className="agent-tool-details" label={inspected ? "查看步骤输入和输出" : "错误详情"}>
              {result.pageRecovery && (
                <p>
                  {result.pageRecovery === "live" ? "使用原浏览器页面" : "已从原页面地址重新打开"}
                  {result.replayMode === "tab_open" && " · 验证标签页打开"}
                </p>
              )}
              {(result.stepError || result.error) && <p>{result.stepError || result.error}</p>}
              {result.inputPreview && (
                <div>
                  <span>执行输入</span>
                  <pre className="copilot-debug-output">{JSON.stringify(result.inputPreview, null, 2)}</pre>
                </div>
              )}
              {result.outputSample !== undefined && (
                <div>
                  <span>输出预览</span>
                  <pre className="copilot-debug-output">{JSON.stringify(result.outputSample, null, 2)}</pre>
                  {result.textPreviews?.map(({ path, originalLength, previewLength }) => (
                    <p key={JSON.stringify(path)}>
                      <code>{path.join(".") || "输出值"}</code> · 原文 {originalLength} 字符，预览 {previewLength} 字符
                    </p>
                  ))}
                </div>
              )}
            </Disclosure>
          )}
        </div>
      );
    }
    case "recon_summary": {
      const { dom, capturedJsonApis } = part.recon;
      if (!dom) return null;
      const collection = dom.repeatingCollections?.[0];
      return (
        <AgentReport icon={Compass} heading="页面勘探">
          {dom.title && <p>{dom.title}</p>}
          <dl className="agent-report-metrics">
            <div><dt>重复卡片组</dt><dd>{dom.repeatingCollections?.length ?? 0}</dd></div>
            <div><dt>翻页控件</dt><dd>{dom.paginationControls?.length ?? 0}</dd></div>
            <div><dt>JSON 接口</dt><dd>{capturedJsonApis?.length ?? 0}</dd></div>
          </dl>
          {collection && (
            <p><code>{collection.containerSelector}</code> · {collection.itemCount} 项</p>
          )}
        </AgentReport>
      );
    }
    case "dry_run_report": {
      const report = part.report;
      const completed = report.status === "completed";
      const outcome = report.stage === "preflight" ? "作用域问题" : completed ? "完成" : "失败";
      return (
        <AgentReport icon={Activity} heading={report.stage === "preflight" ? "试跑前检查" : "真机试跑"}
          status={completed ? "success" : "error"}
          note={report.durationMs == null ? outcome : `${outcome} · ${Math.round(report.durationMs)} ms`}>
          {report.error && <p>{report.error}</p>}
          {report.failedStep && (
            <p>
              <code>{report.failedStep.slug}</code>
              {report.failedStep.iteration != null && ` · 第 ${report.failedStep.iteration + 1} 轮`}
              {report.failedStep.hasReplayCheckpoint && " · 可单步复验"}
            </p>
          )}
          {Object.entries(report.datasets ?? {}).map(([name, info]) => (
            <p key={name}><code>{name}</code> · <strong>{info.totalCount}</strong> 条记录</p>
          ))}
        </AgentReport>
      );
    }
    case "output_review": {
      const report = part.report;
      const accepted = report.status === "accepted";
      return (
        <AgentReport icon={ShieldCheck} heading="数据验收" note={accepted ? "通过" : "待修复"}
          status={accepted ? "success" : "warning"}>
          {report.reason && <p>{report.reason}</p>}
          {report.checkedSources.map((source, index) => (
            <p key={index}><code>{source.name}</code> · 已检查 {source.totalCount} 条样本</p>
          ))}
          {report.issues.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4">
              {report.issues.map((issue, index) => <li key={index}>{issue}</li>)}
            </ul>
          )}
        </AgentReport>
      );
    }
  }
}

export function AgentCopilotPanel({ onCollapse, onFailure, onWorkflowOperation }: {
  onCollapse: () => void; onFailure: (failed: boolean) => void;
  onWorkflowOperation: (operation: WorkflowOperation) => WorkflowOperationResult;
}) {
  const isRunning = useWorkflowStore((s) => s.isRunning);
  const streaming = useWorkflowStore((s) => s.agentStreaming);
  const agentOnline = useWorkflowStore((s) => s.agentOnline);
  const [settingsDraft, setSettingsDraft] = useState<LLMFormConfig | null>(null);
  const [settingsError, setSettingsError] = useState("");
  const [savingSettings, setSavingSettings] = useState(false);
  const [hasServerKey, setHasServerKey] = useState(false);
  const [llmCfg, setLlmCfg] = useState<LLMFormConfig>(() => {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved) return JSON.parse(saved);
    } catch {
      // ignore
    }
    return {
      baseUrl: "https://api.openai.com/v1",
      apiKey: "",
      model: "gpt-4o",
      temperature: 0.2,
    };
  });

  const [input, setInput] = useState("");
  const [feed, setFeed] = useState<AgentFeedItem[]>([]);
  const [thinking, setThinking] = useState(false);
  const failed = !streaming && Boolean(feed.at(-1)?.parts.some((part) => part.type === "error"));
  useEffect(() => onFailure(failed), [failed, onFailure]);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const requestRef = useRef<AbortController | null>(null);

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    if (!agentOnline) return;
    const controller = new AbortController();
    fetch("/api/agent/config", { signal: controller.signal })
      .then((r) => {
        if (!r.ok) throw new Error(`Agent HTTP ${r.status}`);
        return r.json();
      })
      .then((d) => {
        setHasServerKey(Boolean(d.hasApiKey));
        setLlmCfg((prev) => ({
          ...prev,
          baseUrl: prev.apiKey ? prev.baseUrl : d.baseUrl || prev.baseUrl,
          model: prev.apiKey ? prev.model : d.model || prev.model,
          temperature: prev.apiKey ? prev.temperature : d.temperature ?? prev.temperature,
        }));
      })
      .catch(() => {});
    return () => controller.abort();
  }, [agentOnline]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [feed, streaming, thinking]);

  const saveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settingsDraft || savingSettings) return;
    setSettingsError("");
    setSavingSettings(true);
    try {
      const resp = await fetch("/api/agent/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...settingsDraft,
          baseUrl: settingsDraft.baseUrl.trim(),
          apiKey: settingsDraft.apiKey.trim(),
          model: settingsDraft.model.trim(),
        }),
      });
      if (!resp.ok) throw new Error(`模型配置保存失败（HTTP ${resp.status}）`);
      const d = await resp.json();
      setHasServerKey(Boolean(d.hasApiKey));
      setLlmCfg({ baseUrl: d.baseUrl, model: d.model, temperature: d.temperature, apiKey: "" });
      try { localStorage.removeItem(STORAGE_KEY); } catch { /* Storage may be unavailable. */ }
      setSettingsDraft(null);
    } catch (error) {
      setSettingsError(error instanceof Error ? error.message : "模型配置保存失败");
    } finally {
      setSavingSettings(false);
    }
  };

  const sendPrompt = async (promptText?: string) => {
    const content = (promptText ?? input).trim();
    const state = useWorkflowStore.getState();
    if (!content || state.agentStreaming || state.isRunning) return;
    const controller = new AbortController();
    requestRef.current = controller;
    state.setAgentStreaming(true);
    setThinking(true);
    setInput("");

    const userItem: AgentFeedItem = {
      id: `u_${Date.now()}`,
      role: "user",
      parts: [{ type: "text", content }],
    };
    const asstId = `a_${Date.now()}`;
    const asstItem: AgentFeedItem = {
      id: asstId,
      role: "assistant",
      parts: [],
    };

    setFeed((prev) => [...prev, userItem, asstItem]);
    const historyMessages = [
      ...feed.flatMap((item) => {
        if (item.parts.some((part) => part.type === "error")) return [];
        const text = item.parts.flatMap((part) => part.type === "text" ? [part.content] : []).join("\n\n");
        return text ? [{ role: item.role, content: text }] : [];
      }),
      { role: "user", content },
    ];

    const receiveEvent = (event: AgentEvent) => {
      if (event.type === "status") {
        setThinking(event.content === "thinking");
        return;
      }
      if (event.type === "thinking") return;
      if (event.type === "tool_result" || event.type === "text_discard") setThinking(true);
      if (event.type === "tool_call" || event.type === "done" || event.type === "error"
        || (event.type === "text_delta" && event.content.trim())) setThinking(false);
      setFeed((items) => {
        const item = items.at(-1);
        if (item?.id !== asstId) return items;
        const parts = applyAgentEvent(item.parts, event);
        return parts === item.parts ? items : [...items.slice(0, -1), { ...item, parts }];
      });
    };
    const reducedMotion = typeof window !== "undefined"
      && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    let pendingChars: string[] = [];
    let pendingTurnId: string | undefined;
    let frameHandle: { kind: "raf" | "timer"; id: number } | null = null;
    let lastTick = 0;
    let charBudget = 0;
    let drainWaiters: Array<() => void> = [];
    const resolveDrainWaiters = () => {
      const waiters = drainWaiters;
      drainWaiters = [];
      for (const resolve of waiters) resolve();
    };
    const cancelPendingFrame = () => {
      if (frameHandle === null) return;
      if (frameHandle.kind === "raf") window.cancelAnimationFrame(frameHandle.id);
      else window.clearTimeout(frameHandle.id);
      frameHandle = null;
    };
    const dropPendingText = (turnId?: string) => {
      if (turnId === undefined || pendingTurnId === turnId) {
        cancelPendingFrame();
        pendingChars = [];
        pendingTurnId = undefined;
        lastTick = 0;
        charBudget = 0;
        resolveDrainWaiters();
      }
    };
    const schedulePendingStep = () => {
      if (frameHandle !== null || !pendingChars.length || controller.signal.aborted) return;
      if (typeof document !== "undefined" && document.hidden) {
        frameHandle = { kind: "timer", id: window.setTimeout(stepPendingText, 16) };
      } else {
        frameHandle = { kind: "raf", id: window.requestAnimationFrame(stepPendingText) };
      }
    };
    const stepPendingText = () => {
      frameHandle = null;
      if (!pendingChars.length || controller.signal.aborted) {
        lastTick = 0;
        charBudget = 0;
        resolveDrainWaiters();
        return;
      }
      const now = performance.now();
      if (lastTick === 0) {
        lastTick = now;
        charBudget = Math.max(charBudget, 1);
      } else {
        const dtSec = Math.min(0.05, Math.max(0.004, (now - lastTick) / 1000));
        lastTick = now;
        const charsPerSec = Math.min(420, Math.max(90, pendingChars.length * 0.65));
        charBudget += dtSec * charsPerSec;
      }
      const take = Math.min(pendingChars.length, Math.floor(charBudget));
      if (take >= 1) {
        const chunk = pendingChars.splice(0, take).join("");
        charBudget -= take;
        const turnId = pendingTurnId;
        if (!pendingChars.length) {
          pendingTurnId = undefined;
          lastTick = 0;
          charBudget = 0;
        }
        receiveEvent({ type: "text_delta", content: chunk, turnId });
      }
      if (pendingChars.length > 0) schedulePendingStep();
      else resolveDrainWaiters();
    };
    const drainPendingText = (): Promise<void> => {
      if (!pendingChars.length || controller.signal.aborted) return Promise.resolve();
      schedulePendingStep();
      return new Promise((resolve) => {
        drainWaiters.push(resolve);
      });
    };
    let hasCheckpoint = false;
    const reasons = new Map<string, string>();
    let pendingReason: string | undefined;
    let pendingNodeId: string | undefined;
    let dryRunWorkflow: GFlowWorkflow | undefined;
    let baseline = state.workflow;
    let agentWorkflow = baseline;
    const currentAgentWorkflow = () => {
      const active = useWorkflowStore.getState().workflow;
      return active.id === agentWorkflow.id ? active : agentWorkflow;
    };
    const reportChanges = (workflow: GFlowWorkflow) => {
      if (!hasCheckpoint || workflow.id !== baseline.id) return;
      const report = summarizeAgentChanges(baseline, workflow, reasons);
      setFeed((items) => {
        const item = items.at(-1);
        return item?.id === asstId ? [...items.slice(0, -1), { ...item, parts: [...item.parts, { type: "changes", report }] }] : items;
      });
    };

    const onAbort = () => { dropPendingText(); };
    controller.signal.addEventListener("abort", onAbort, { once: true });
    try {
      const resp = await fetch("/api/agent/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          messages: historyMessages,
          workflow: state.workflow,
          workflowManagement: true,
          sessionId: state.sessionId,
          workspaceSessionId,
          llmConfig: llmCfg.apiKey ? llmCfg : undefined,
        }),
      });

      if (!resp.ok || !resp.body) {
        throw new Error(`Agent HTTP ${resp.status} — 请确认 geefox-agent (:8766) 已启动`);
      }

      let receivedTerminal = false;
      for await (const { data } of readSse(resp.body)) {
        const evt = data as AgentEvent;
        if (evt.type === "text_delta") {
          if (!evt.content) continue;
          if (reducedMotion) {
            receiveEvent(evt);
          } else {
            if (pendingChars.length > 0 && pendingTurnId !== evt.turnId) {
              await drainPendingText();
              controller.signal.throwIfAborted();
            }
            pendingTurnId = evt.turnId;
            pendingChars.push(...Array.from(evt.content));
            schedulePendingStep();
          }
          continue;
        }
        if (evt.type === "text_discard") {
          dropPendingText(evt.turnId);
          receiveEvent(evt);
          continue;
        }
        if (evt.type !== "thinking" && pendingChars.length > 0) {
          await drainPendingText();
          controller.signal.throwIfAborted();
        }
        if (evt.type === "workflow_operation") {
          controller.signal.throwIfAborted();
          const previous = currentAgentWorkflow();
          const result = onWorkflowOperation(evt.operation);
          if (result.ok) {
            const active = result.workflow;
            if (active && active.id !== previous.id) {
              if (evt.operation.action !== "delete") reportChanges(previous);
              agentWorkflow = baseline = active;
              state.setAgentStreaming(true, active.id);
              hasCheckpoint = false;
              reasons.clear();
              dryRunWorkflow = undefined;
            } else if (!hasCheckpoint) {
              baseline = currentAgentWorkflow();
            }
          }
          const ack = await fetch(`/api/agent/workflow-operations/${encodeURIComponent(evt.requestId)}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(result),
            signal: controller.signal,
          });
          if (!ack.ok) throw new Error("Agent 未收到流程操作结果，已停止后续编排。");
          continue;
        }
        if (evt.type === "tool_call") {
          pendingReason = evt.toolArgs?.reason;
          pendingNodeId = evt.toolArgs?.id ?? evt.toolArgs?.nodeId;
          if (BROWSER_TOOLS.has(evt.toolName) && useWorkflowStore.getState().workflow.id === agentWorkflow.id) state.followBrowser();
          if (evt.toolName === "actuator_dry_run_workflow") dryRunWorkflow = currentAgentWorkflow();
        }
        if (evt.type === "dry_run_report" && evt.run) state.applyRunResult(evt.run, dryRunWorkflow, true);
        if (evt.type === "graph_patch" && Array.isArray(evt.patches) && evt.patches.length) {
          for (const patch of evt.patches) {
            const nodeId = patch.node?.id ?? patch.nodeId;
            if (nodeId && pendingReason && ["add_node", "update_node", "remove_node"].includes(patch.op)) reasons.set(nodeId, pendingReason);
          }
          const checkpoint = !hasCheckpoint && evt.patches.some((patch) => patch.op !== "pin_sample_output");
          const added = evt.patches.filter((patch) => patch.op === "add_node").at(-1);
          const updated = evt.patches.filter((patch) => patch.op === "update_node");
          const focusId = (added ?? updated.find((patch) => patch.node?.id === pendingNodeId || patch.node?.slug === pendingNodeId)
            ?? updated[0])?.node?.id;
          const active = useWorkflowStore.getState().workflow;
          if (active.id === agentWorkflow.id) {
            state.applyGraphPatches(evt.patches, { checkpoint, focusId });
            agentWorkflow = useWorkflowStore.getState().workflow;
          } else {
            const saved = listDrafts().find(({ workflow }) => workflow.id === agentWorkflow.id)?.workflow ?? agentWorkflow;
            agentWorkflow = patchWorkflow(saved, evt.patches).workflow;
            if (agentWorkflow !== saved) saveDraft(agentWorkflow, false);
          }
          if (checkpoint) hasCheckpoint = true;
        }
        if (evt.type === "done" || evt.type === "error") receivedTerminal = true;
        receiveEvent(evt);
        if (receivedTerminal) break;
      }
      if (!receivedTerminal) throw new Error("Agent 连接提前结束，已收到的画布改动仍可撤销。");
    } catch (error) {
      if (controller.signal.aborted) {
        dropPendingText();
      } else if (pendingChars.length > 0) {
        const remaining = pendingChars.join("");
        const turnId = pendingTurnId;
        dropPendingText();
        receiveEvent({ type: "text_delta", content: remaining, turnId });
      }
      const message = controller.signal.aborted ? "已停止生成。"
        : error instanceof Error ? error.message : "Agent 请求失败";
      receiveEvent({ type: "error", content: message });
    } finally {
      controller.signal.removeEventListener("abort", onAbort);
      dropPendingText();
      reportChanges(currentAgentWorkflow());
      requestRef.current = null;
      setThinking(false);
      state.setAgentStreaming(false);
    }
  };

  const keyReady = Boolean(llmCfg.apiKey.trim()) || hasServerKey;

  return (
    <div className="flex flex-1 flex-col overflow-hidden relative">
      {/* Agent Sub-header */}
      <div className="copilot-header">
        <div className="flex items-center gap-2 min-w-0">
          <span className="node-symbol"><Sparkles size={17} aria-hidden="true" /></span>
          <div className="min-w-0 truncate">
            <h2 id="agent-panel-title" className="text-sm font-semibold text-slate-100">GeeFox Agent</h2>
            <div className="font-mono text-[10px] text-slate-400 truncate">
              {llmCfg.model} · {keyReady ? "已就绪" : "待配 API Key"}
            </div>
          </div>
        </div>
        <StudioButton
          type="button"
          onClick={() => {
            setSettingsError("");
            setSettingsDraft({ ...llmCfg });
          }}
          className={`studio-icon-button ${keyReady ? "" : "text-amber-300"}`}
          aria-label="模型设置" title="模型设置"
        >
          <Settings2 size={17} />
        </StudioButton>
        <StudioButton className="studio-icon-button" aria-label="收起 GeeFox Agent" title="收起 GeeFox Agent"
          aria-controls="workflow-agent" aria-expanded={true} onClick={onCollapse}><PanelRightClose size={17} /></StudioButton>
      </div>

      {/* Chat & Recon Stream */}
      <div ref={scrollRef} className="copilot-feed">
        {!feed.length && <section className="copilot-welcome" aria-label="GeeFox Agent 简介">
          <span className="copilot-welcome-icon"><Bot size={25} strokeWidth={1.65} aria-hidden="true" /></span>
          <h3>GeeFox Agent</h3>
          <p>我可以帮你勘探网页、搭建采集流程，并试跑检查结果。</p>
        </section>}
        {feed.map((msg) => (
            <div
              key={msg.id}
              className="copilot-message" data-role={msg.role}
            >
              {msg.parts.map((part, index) => (
                <AgentFeedEntry key={index} part={part} streaming={streaming && msg === feed.at(-1)}
                  activeText={streaming && msg === feed.at(-1) && index === msg.parts.length - 1 && !thinking}
                  markdown={msg.role === "assistant"} />
              ))}
              {msg.role === "assistant" && msg === feed.at(-1) && streaming && thinking && <AgentThinking />}
            </div>
        ))}

      </div>

      {!feed.length && <div className="copilot-examples">
        <p>快速试一试</p>
        {QUICK_PROMPTS.map((prompt) => (
          <StudioButton key={prompt} className="copilot-example" disabled={isRunning} onClick={() => sendPrompt(prompt)}>
            <Sparkles size={14} aria-hidden="true" /><span>{prompt}</span>
          </StudioButton>
        ))}
      </div>}
      {/* Input Box */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          sendPrompt();
        }}
        className="copilot-composer"
      >
        <textarea
          rows={2}
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              sendPrompt();
            }
          }}
          aria-label="采集需求"
          placeholder="描述你想爬取的一切"
          className="copilot-input"
        />
        <div className="copilot-send-row">
          {streaming ? (
            <StudioButton type="button" onClick={() => requestRef.current?.abort()}
              className="studio-button">
              停止生成
            </StudioButton>
          ) : (
          <StudioButton
            type="submit"
            disabled={isRunning || !input.trim()}
            className="studio-button primary-button"
            title="Enter 发送 · Shift+Enter 换行"
          >
            <Send className="h-3.5 w-3.5" /> 发送
          </StudioButton>
          )}
        </div>
      </form>

      {/* OpenAI-Compatible Settings Modal */}
      {settingsDraft && (
        <Modal visible title="OpenAI-Compatible 模型配置" footer={null} className="workbench-modal"
          maskClosable={!savingSettings} closable={!savingSettings} onCancel={() => { if (!savingSettings) setSettingsDraft(null); }}>
          <form
            onSubmit={saveSettings}
            className="space-y-3"
          >

            <div className="space-y-2 text-xs">
              <div>
                <label htmlFor="llm-base-url" className="block text-[11px] text-slate-400 mb-1">API Base URL</label>
                <Input
                  id="llm-base-url"
                  type="url"
                  required
                  value={settingsDraft.baseUrl}
                  onChange={(baseUrl) => setSettingsDraft({ ...settingsDraft, baseUrl })}
                  placeholder="https://api.openai.com/v1"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                />
              </div>

              <div>
                <label htmlFor="llm-key" className="block text-[11px] text-slate-400 mb-1">
                  API Key {hasServerKey && !settingsDraft.apiKey && "(后端已配置，留空则沿用)"}
                </label>
                <Input.Password
                  id="llm-key"
                  value={settingsDraft.apiKey}
                  onChange={(apiKey) => setSettingsDraft({ ...settingsDraft, apiKey })}
                  placeholder="sk-..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                />
              </div>

              <div className="grid grid-cols-3 gap-2">
                <div className="col-span-2">
                  <label htmlFor="llm-model" className="block text-[11px] text-slate-400 mb-1">Model 名称</label>
                  <Input
                    id="llm-model"
                    required
                    value={settingsDraft.model}
                    onChange={(model) => setSettingsDraft({ ...settingsDraft, model })}
                    placeholder="gpt-4o / deepseek-chat / gemini-2.5-pro"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                  />
                </div>
                <div>
                  <label htmlFor="llm-temperature" className="block text-[11px] text-slate-400 mb-1">Temperature</label>
                  <Input
                    id="llm-temperature"
                    type="number"
                    step="any"
                    min="0"
                    max="2"
                    value={String(settingsDraft.temperature)}
                    onChange={(temperature) => setSettingsDraft({ ...settingsDraft, temperature: Number(temperature) })}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 font-mono text-xs text-slate-100"
                  />
                </div>
              </div>
            </div>

            {settingsError && <p role="alert" className="text-xs text-rose-300">{settingsError}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <StudioButton
                type="button"
                disabled={savingSettings}
                onClick={() => setSettingsDraft(null)}
                className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300"
              >
                取消
              </StudioButton>
              <StudioButton
                type="submit"
                disabled={savingSettings}
                className="studio-button primary-button"
              >
                保存并生效
              </StudioButton>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

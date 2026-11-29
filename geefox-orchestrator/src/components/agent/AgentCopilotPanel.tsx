import { StudioButton } from "@/components/ui/StudioButton";
import { Disclosure } from "@/components/ui/Disclosure";
import { Input, Modal } from "@arco-design/web-react";
import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Bot,
  BrainCircuit,
  CheckCircle2,
  Compass,
  HelpCircle,
  History,
  Loader2,
  MessageSquarePlus,
  PanelRightClose,
  Send,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import {
  useAgentChatStore,
  type AgentFeedItem,
  type AgentFeedPart,
  type AgentThreadSummary,
  type LLMFormConfig,
  type NodeSetupPayload,
  type ToolArgs,
  type ToolResult,
  type UserQuestionItem,
  type UserQuestionPayload,
} from "@/store/useAgentChatStore";
import { AgentChanges } from "./AgentChanges";
import { useNodeCatalog } from "@/engine/nodePackages";
import { openNodeManager } from "@/store/useNodeManagerStore";
import { NODE_SPEC_MAP, type WorkflowOperation, type WorkflowOperationResult } from "@/protocol/types";

const EMPTY_THREADS: AgentThreadSummary[] = [];
const EMPTY_FEED: AgentFeedItem[] = [];

function formatThreadTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

const STORAGE_KEY = "geefox_llm_config_v1";

const MARKDOWN_PLUGINS = [remarkGfm];
const QUICK_PROMPTS = [
  "帮我爬取 https://www.baidu.com 上的最新热搜的标题和url",
  "帮我爬取 https://blog.netlab.360.com 的最新的十条文章的详情",
];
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
  agent_request_node_setup: "检查节点配置",
  agent_ask_user: "确认方案选项",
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

function NodeSetupCard({
  payload,
  disabled,
  previouslyAnswered = false,
  onContinue,
}: {
  payload: NodeSetupPayload;
  disabled: boolean;
  previouslyAnswered?: boolean;
  onContinue: (reply: string) => void;
}) {
  useNodeCatalog();
  const [continued, setContinued] = useState(previouslyAnswered);
  useEffect(() => {
    if (previouslyAnswered) setContinued(true);
  }, [previouslyAnswered]);
  const items = payload.nodes ?? [];
  const allReady = items.length > 0 && items.every((item) => NODE_SPEC_MAP[item.nodeType]?.availability?.usable ?? item.usable);

  return (
    <section className="agent-setup-card" aria-label="所需节点配置引导">
      <header className="agent-setup-head">
        <AlertTriangle size={15} aria-hidden="true" />
        <div>
          <h3>需要先配置并启用节点</h3>
          {payload.summary && <p>{payload.summary}</p>}
        </div>
      </header>
      <div className="agent-setup-list">
        {items.map((item) => {
          const live = NODE_SPEC_MAP[item.nodeType]?.availability;
          const status = live?.status ?? item.status;
          const usable = live ? live.usable : item.usable;
          const reason = live?.reason || item.reason;
          const statusText = usable
            ? "已就绪"
            : status === "needs_config"
              ? "待配置"
              : status === "config_invalid"
                ? "配置异常"
                : status === "disabled"
                  ? "已停用"
                  : "不可用";
          return (
            <div key={item.nodeType} className="agent-setup-row" data-usable={usable ? "true" : "false"}>
              <div className="agent-setup-row-info">
                <div className="agent-setup-row-title">
                  <strong>{item.label || item.nodeType}</strong>
                  <code>{item.nodeType}</code>
                  <span className="nm-status-pill" data-status={usable ? "available" : status}>{statusText}</span>
                </div>
                {reason && <p>{reason}</p>}
              </div>
              <StudioButton
                type="button"
                className="studio-button"
                onClick={() => openNodeManager({
                  packageId: item.packageId,
                  nodeType: item.nodeType,
                  openConfig: true,
                  guideMessage: reason || payload.summary,
                  workflowContext: useWorkflowStore.getState().workflow,
                })}
              >
                <SlidersHorizontal size={13} /><span>去配置</span>
              </StudioButton>
            </div>
          );
        })}
      </div>
      <div className="agent-setup-actions">
        <StudioButton
          type="button"
          className={`studio-button ${allReady ? "primary-button" : ""}`}
          disabled={disabled || continued}
          onClick={() => {
            setContinued(true);
            onContinue("我已在节点管理器完成所需节点的配置并启用，请继续为我编排流程。");
          }}
        >
          <CheckCircle2 size={14} /><span>{continued ? "已通知 Agent 继续" : allReady ? "配置已就绪，继续编排" : "我已配置完成，继续编排"}</span>
        </StudioButton>
      </div>
    </section>
  );
}

function AgentQuestionCard({
  payload,
  disabled,
  previouslyAnswered = false,
  onSubmit,
}: {
  payload: UserQuestionPayload;
  disabled: boolean;
  previouslyAnswered?: boolean;
  onSubmit: (reply: string) => void;
}) {
  const [selections, setSelections] = useState<Record<string, string[]>>({});
  const [customInputs, setCustomInputs] = useState<Record<string, string>>({});
  const [submitted, setSubmitted] = useState(previouslyAnswered);
  useEffect(() => {
    if (previouslyAnswered) setSubmitted(true);
  }, [previouslyAnswered]);
  const questions = payload.questions ?? [];
  const canSubmit = questions.length > 0 && questions.every((q) =>
    (selections[q.id]?.length ?? 0) > 0 || Boolean(customInputs[q.id]?.trim()),
  );

  const toggleOption = (q: UserQuestionItem, optValue: string) => {
    if (submitted || disabled) return;
    setSelections((prev) => {
      const cur = prev[q.id] ?? [];
      if (!q.multiSelect) return { ...prev, [q.id]: [optValue] };
      return {
        ...prev,
        [q.id]: cur.includes(optValue) ? cur.filter((v) => v !== optValue) : [...cur, optValue],
      };
    });
  };

  const handleSubmit = () => {
    if (!canSubmit || submitted || disabled) return;
    const lines = questions.map((q) => {
      const chosen = (selections[q.id] ?? []).map((val) => q.options.find((o) => o.value === val)?.label ?? val);
      const custom = customInputs[q.id]?.trim();
      if (custom) chosen.push(custom);
      return `- ${q.question}：${chosen.join("、")}`;
    });
    setSubmitted(true);
    onSubmit(`我的选择如下：\n${lines.join("\n")}\n请按以上选择继续为我编排流程。`);
  };

  return (
    <section className="agent-question-card" aria-label={payload.title || "方案选项确认"}>
      <header className="agent-question-head">
        <HelpCircle size={15} aria-hidden="true" />
        <div>
          <h3>{payload.title || "请确认实现方案"}</h3>
          {payload.description && <p>{payload.description}</p>}
        </div>
      </header>
      <div className="agent-question-list">
        {questions.map((q) => {
          const picked = selections[q.id] ?? [];
          return (
            <div key={q.id} className="agent-question-block">
              <div className="agent-question-title">
                <span>{q.question}</span>
                {q.multiSelect && <small>可多选</small>}
              </div>
              <div className="agent-question-options">
                {q.options.map((opt) => {
                  const selected = picked.includes(opt.value);
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      disabled={disabled || submitted}
                      data-selected={selected ? "true" : undefined}
                      className="agent-question-option"
                      onClick={() => toggleOption(q, opt.value)}
                    >
                      <div className="agent-question-option-top">
                        <strong>{opt.label}</strong>
                        {opt.recommended && <span className="agent-question-rec">推荐</span>}
                      </div>
                      {opt.description && <p>{opt.description}</p>}
                    </button>
                  );
                })}
              </div>
              {q.allowCustom !== false && (
                <div className="agent-question-custom">
                  <Input
                    size="small"
                    disabled={disabled || submitted}
                    value={customInputs[q.id] ?? ""}
                    onChange={(val) => setCustomInputs((prev) => ({ ...prev, [q.id]: val }))}
                    placeholder="或输入自定义要求（可选）"
                  />
                </div>
              )}
            </div>
          );
        })}
      </div>
      <div className="agent-question-footer">
        <StudioButton
          type="button"
          className="studio-button primary-button"
          disabled={disabled || submitted || !canSubmit}
          onClick={handleSubmit}
        >
          <Send size={13} /><span>{submitted ? "已提交选择" : "提交选择并继续"}</span>
        </StudioButton>
      </div>
    </section>
  );
}

function AgentFeedEntry({ part, streaming, activeText, markdown, interactionDisabled, previouslyAnswered, onSendReply }: {
  part: AgentFeedPart; streaming: boolean; activeText?: boolean; markdown: boolean;
  interactionDisabled: boolean; previouslyAnswered?: boolean; onSendReply: (text: string) => void;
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
    case "node_setup_required":
      return (
        <NodeSetupCard
          payload={part.payload}
          disabled={interactionDisabled}
          previouslyAnswered={previouslyAnswered}
          onContinue={onSendReply}
        />
      );
    case "user_question":
      return (
        <AgentQuestionCard
          payload={part.payload}
          disabled={interactionDisabled}
          previouslyAnswered={previouslyAnswered}
          onSubmit={onSendReply}
        />
      );
  }
}

export function AgentCopilotPanel({ onCollapse, onFailure, onWorkflowOperation }: {
  onCollapse: () => void; onFailure: (failed: boolean) => void;
  onWorkflowOperation: (operation: WorkflowOperation) => WorkflowOperationResult;
}) {
  const workflowId = useWorkflowStore((s) => s.workflow.id);
  const isRunning = useWorkflowStore((s) => s.isRunning);
  const streaming = useWorkflowStore((s) => s.agentStreaming);
  const agentOnline = useWorkflowStore((s) => s.agentOnline);
  const ensureWorkflowLoaded = useAgentChatStore((s) => s.ensureWorkflowLoaded);
  const threads = useAgentChatStore((s) => s.threadsByWorkflow[workflowId] ?? EMPTY_THREADS);
  const activeThreadId = useAgentChatStore((s) => s.activeThreadIdByWorkflow[workflowId] ?? null);
  const activeRecord = useAgentChatStore((s) => (activeThreadId ? s.threadCache[`${workflowId}::${activeThreadId}`] : undefined));
  const feed = activeRecord?.messages ?? EMPTY_FEED;
  const input = useAgentChatStore((s) => s.draftInputByWorkflow[workflowId] ?? "");
  const streamingWorkflowId = useAgentChatStore((s) => s.streamingWorkflowId);
  const streamingThreadId = useAgentChatStore((s) => s.streamingThreadId);
  const thinkingState = useAgentChatStore((s) => s.thinking);
  const loadingThreads = useAgentChatStore((s) => s.loadingWorkflowId === workflowId);
  const isThisThreadStreaming = Boolean(streaming && streamingWorkflowId === workflowId && activeThreadId === streamingThreadId);
  const thinking = isThisThreadStreaming && thinkingState;
  const setInput = (value: string) => useAgentChatStore.getState().setDraftInput(workflowId, value);

  const [historyOpen, setHistoryOpen] = useState(false);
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

  const failed = !isThisThreadStreaming && Boolean(feed.at(-1)?.parts.some((part) => part.type === "error"));
  useEffect(() => onFailure(failed), [failed, onFailure]);

  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setHistoryOpen(false);
    void ensureWorkflowLoaded(workflowId);
  }, [workflowId, ensureWorkflowLoaded]);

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
  }, [feed, isThisThreadStreaming, thinking, activeThreadId]);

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
    await useAgentChatStore.getState().sendPrompt({
      promptText,
      workflow: useWorkflowStore.getState().workflow,
      llmCfg,
      onWorkflowOperation: async (evt) => {
        const result = onWorkflowOperation(evt.operation);
        return result;
      },
    });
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
        <div className="flex items-center gap-1 shrink-0">
          <StudioButton
            type="button"
            className="studio-icon-button"
            aria-label="新建对话"
            title="新建对话"
            disabled={streaming || isRunning}
            onClick={() => {
              useAgentChatStore.getState().startNewThread(workflowId);
              setHistoryOpen(false);
            }}
          >
            <MessageSquarePlus size={16} />
          </StudioButton>
          <StudioButton
            type="button"
            className="studio-icon-button copilot-history-btn"
            aria-label="历史对话"
            aria-expanded={historyOpen}
            title={`当前流程历史对话 (${threads.length})`}
            data-active={historyOpen ? "true" : undefined}
            onClick={() => setHistoryOpen((open) => !open)}
          >
            <History size={16} />
            {threads.length > 0 && <span className="copilot-history-badge">{threads.length}</span>}
          </StudioButton>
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
      </div>

      {historyOpen && (
        <section className="copilot-history-panel" aria-label="当前流程历史对话">
          <div className="copilot-history-head">
            <span>当前流程历史对话（{threads.length}）</span>
            <StudioButton
              type="button"
              className="studio-icon-button"
              aria-label="关闭历史对话"
              onClick={() => setHistoryOpen(false)}
            >
              <X size={14} />
            </StudioButton>
          </div>
          {!threads.length ? (
            <div className="copilot-history-empty">
              {loadingThreads ? "正在加载历史对话…" : "当前流程暂无历史对话，发送需求后会自动保存。"}
            </div>
          ) : (
            <div className="copilot-history-list">
              {threads.map((thread) => {
                const selected = thread.id === activeThreadId;
                return (
                  <div
                    key={thread.id}
                    className="copilot-history-row"
                    data-active={selected ? "true" : undefined}
                  >
                    <button
                      type="button"
                      className="copilot-history-pick"
                      onClick={() => {
                        void useAgentChatStore.getState().selectThread(workflowId, thread.id);
                        setHistoryOpen(false);
                      }}
                    >
                      <strong className="copilot-history-title">{thread.title || "新对话"}</strong>
                      {thread.preview && <span className="copilot-history-preview">{thread.preview}</span>}
                      <span className="copilot-history-meta">
                        {Math.max(1, Math.ceil(thread.messageCount / 2))} 轮 · {formatThreadTime(thread.updatedAt)}
                      </span>
                    </button>
                    <StudioButton
                      type="button"
                      className="studio-icon-button copilot-history-delete"
                      aria-label={`删除对话 ${thread.title}`}
                      title="删除这条对话"
                      disabled={streaming && streamingWorkflowId === workflowId && streamingThreadId === thread.id}
                      onClick={() => void useAgentChatStore.getState().deleteThread(workflowId, thread.id)}
                    >
                      <Trash2 size={13} />
                    </StudioButton>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* Chat & Recon Stream */}
      <div ref={scrollRef} className="copilot-feed">
        {!feed.length && <section className="copilot-welcome" aria-label="GeeFox Agent 简介">
          <span className="copilot-welcome-icon"><Bot size={25} strokeWidth={1.65} aria-hidden="true" /></span>
          <h3>GeeFox Agent</h3>
          <p>我可以帮你勘探网页、搭建采集流程，并试跑检查结果。</p>
        </section>}
        {feed.map((msg) => (
            <div
              key={`${activeThreadId ?? "new"}-${msg.id}`}
              className="copilot-message" data-role={msg.role}
            >
              {msg.parts.map((part, index) => (
                <AgentFeedEntry key={`${activeThreadId ?? "new"}-${msg.id}-${index}`} part={part}
                  streaming={isThisThreadStreaming && msg === feed.at(-1)}
                  activeText={isThisThreadStreaming && msg === feed.at(-1) && index === msg.parts.length - 1 && !thinking}
                  markdown={msg.role === "assistant"}
                  interactionDisabled={streaming || isRunning || msg !== feed.at(-1)}
                  previouslyAnswered={msg !== feed.at(-1)}
                  onSendReply={(text) => void sendPrompt(text)} />
              ))}
              {msg.role === "assistant" && msg === feed.at(-1) && isThisThreadStreaming && thinking && <AgentThinking />}
            </div>
        ))}

      </div>

      {!feed.length && <div className="copilot-examples">
        <p>快速试一试</p>
        {QUICK_PROMPTS.map((prompt) => (
          <StudioButton key={prompt} className="copilot-example" disabled={streaming || isRunning} onClick={() => sendPrompt(prompt)}>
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
            <StudioButton type="button" onClick={() => useAgentChatStore.getState().abortStream()}
              className="studio-button">
              {isThisThreadStreaming ? "停止生成" : "停止当前任务"}
            </StudioButton>
          ) : (
          <StudioButton
            type="submit"
            disabled={streaming || isRunning || !input.trim()}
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

import { useEffect, useRef, useState } from "react";
import { Switch } from "@arco-design/web-react";
import {
  Activity, Blocks, CalendarClock, Check, CheckCircle2, CircleAlert, Clock, Copy, Database, Download, ExternalLink, Eye,
  FilePlus2, FolderOpen, Globe, Loader2, Pause, Pencil, Play, Search, ShieldAlert, Sparkles, Square, Trash2, Upload, Wrench, X, XCircle,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { StudioPagination } from "@/components/ui/StudioPagination";
import { BrowserLogo } from "./BrowserLogos";
import { DesktopRuleThumbnail } from "./DesktopRuleThumbnail";
import { DesktopPageHeading } from "./DesktopPageHeading";
import { SETTINGS_SAVED_TITLE, type OperationNotice } from "./DesktopNotice";
import { formatDuration } from "./formatDuration";
import { formatScheduleTimeShort } from "./scheduleTypes";
import type { GFlowWorkflow, HumanCheckpointPrompt, StepTrace } from "@/protocol/types";
import type { NodeExecStatus } from "@/store/useWorkflowStore";

export interface DesktopRuntimeProfile {
  id: string;
  name: string;
  kind: string;
  logoKey: string;
  tag: string;
  isDefault: boolean;
  summary: string;
  features: string[];
  executablePath: string;
  connectionMode: "launch" | "local-cdp" | "connect";
  cdpEndpoint: string;
  userDataDir: string;
  tabIsolation: string;
  headless: boolean;
  proxyUrl: string;
  installation?: {
    installed: boolean;
    executablePath: string | null;
    configuredPathMissing: boolean;
    packageInstalled: boolean;
  } | null;
  probe: {
    status?: "online" | "error" | "not-tested";
    checkedAt?: string;
    mode?: DesktopRuntimeProfile["connectionMode"];
    latencyMs?: number | string;
    kernelVersion?: string;
    webdriver?: boolean | null;
    headless?: boolean | null;
    error?: string;
  };
  updatedAt: string;
}

export interface DesktopRuleRecord {
  id: string;
  name: string;
  description: string;
  targetDomain: string;
  nodeCount: number;
  lastRunId: string | null;
  lastRunStatus: string;
  lastRunRows: number;
  lastRunAt: string | null;
  activeScheduleCount?: number;
  totalScheduleCount?: number;
  nextScheduledRunAt?: string | null;
  nextScheduleSummary?: string | null;
  workflow: GFlowWorkflow;
  createdAt: string;
  updatedAt: string;
}

export type DesktopTaskStatus = "queued" | "running" | "pausing" | "paused" | "completed" | "failed" | "stopped";
export type DesktopTaskAction = "stop" | "pause" | "resume" | "delete";
export type DesktopTaskStatusFilter = "all" | DesktopTaskStatus;

const TASK_STATUS_OPTIONS: ReadonlyArray<{ value: DesktopTaskStatusFilter; label: string }> = [
  { value: "all", label: "全部状态" },
  { value: "queued", label: "排队中" },
  { value: "running", label: "运行中" },
  { value: "pausing", label: "正在暂停" },
  { value: "paused", label: "已暂停" },
  { value: "completed", label: "已完成" },
  { value: "failed", label: "执行失败" },
  { value: "stopped", label: "已停止 / 已取消" },
];

export function isActiveTaskStatus(status: DesktopTaskStatus) {
  return status === "queued" || status === "running" || status === "pausing" || status === "paused";
}

export interface PendingTaskCheckpoint {
  runId: string;
  ruleId: string;
  ruleName: string;
  runtimeName: string;
  sessionId?: string | null;
  checkpoint: HumanCheckpointPrompt;
}

export interface DesktopTaskLiveState {
  nodeStatuses: Record<string, NodeExecStatus>;
  nodeDurations: Record<string, number>;
  nodeErrors: Record<string, string>;
  loopIterations: Record<string, number>;
  activeNodeIds: string[];
}

export interface DesktopTaskSummary {
  runId: string;
  ruleId: string;
  ruleName: string;
  runtimeId: string;
  runtimeName: string;
  status: DesktopTaskStatus;
  progressText: string;
  totalSteps: number;
  completedSteps: number;
  totalRows: number;
  durationMs: number;
  errorMessage?: string | null;
  triggerSource?: "manual" | "schedule";
  scheduleId?: string | null;
  scheduleName?: string | null;
  proxyMode?: string | null;
  proxyId?: string | null;
  proxyName?: string | null;
  queuedAt: string;
  startedAt: string | null;
  queuePosition: number | null;
  finishedAt?: string | null;
  sessionId?: string | null;
  activeCheckpoint?: HumanCheckpointPrompt | null;
}

export interface DesktopTaskDetail extends DesktopTaskSummary {
  workflowSnapshot: GFlowWorkflow;
  traces: StepTrace[];
  datasets: Record<string, any[]>;
  liveState?: DesktopTaskLiveState | null;
}

export function taskProgressText(task: DesktopTaskSummary) {
  if (task.activeCheckpoint) {
    return `等待人工介入 · ${task.activeCheckpoint.title || task.activeCheckpoint.nodeLabel || "请在实时浏览器中处理"}`;
  }
  if (task.status === "queued" && task.queuePosition) return `排队第 ${task.queuePosition} 位`;
  if (task.status === "pausing") return "当前节点结束后暂停";
  if (task.status === "paused") return `${task.completedSteps} / ${task.totalSteps} 步 · 等待继续`;
  return task.progressText;
}

export function DesktopTaskStatusBadge({ task }: { task: DesktopTaskSummary }) {
  if ((task.status === "running" || task.status === "pausing") && task.activeCheckpoint) {
    return <span className="desktop-badge desktop-badge-warning desktop-badge-human"><ShieldAlert size={12} />等待人工介入</span>;
  }
  switch (task.status) {
    case "completed":
      return <span className="desktop-badge desktop-badge-success"><Check size={12} />已完成</span>;
    case "running":
      return <span className="desktop-badge desktop-badge-accent"><Loader2 size={12} className="animate-spin" />运行中</span>;
    case "paused":
    case "pausing":
      return <span className="desktop-badge desktop-badge-warning"><Pause size={11} />{task.status === "paused" ? "已暂停" : "正在暂停"}</span>;
    case "queued":
      return <span className="desktop-badge desktop-badge-neutral"><Clock size={12} />排队中</span>;
    case "stopped":
      return <span className="desktop-badge desktop-badge-neutral"><Square size={11} />{task.startedAt ? "已停止" : "已取消"}</span>;
    case "failed":
      return <span className="desktop-badge desktop-badge-danger"><XCircle size={12} />执行失败</span>;
  }
}

export interface DesktopTaskStats {
  total: number;
  running: number;
  paused?: number;
  waitingHuman?: number;
  queued: number;
  completed: number;
  failed: number;
  totalRows: number;
}

export interface DesktopTaskPage {
  tasks: DesktopTaskSummary[];
  stats: DesktopTaskStats;
  total: number;
  page: number;
  pageSize: number;
  maxParallel: number;
  captureStepScreenshots?: boolean;
  pendingCheckpoints?: PendingTaskCheckpoint[];
}

export const EMPTY_TASK_STATS: DesktopTaskStats = { total: 0, running: 0, paused: 0, waitingHuman: 0, queued: 0, completed: 0, failed: 0, totalRows: 0 };

export function RulesManagerView({
  rules,
  activeAgentWorkflowIds,
  onEditRule,
  onRunRule,
  onScheduleRule,
  onCreateRule,
  onImportRule,
  onDuplicateRule,
  onDeleteRule,
  onOpenNodeManager,
  onNotice,
}: {
  rules: DesktopRuleRecord[];
  activeAgentWorkflowIds?: Readonly<Record<string, boolean>>;
  onEditRule: (rule: DesktopRuleRecord) => void;
  onRunRule: (rule: DesktopRuleRecord) => void;
  onScheduleRule: (rule: DesktopRuleRecord) => void;
  onCreateRule: () => void;
  onImportRule: (file: File) => void;
  onDuplicateRule: (rule: DesktopRuleRecord) => void;
  onDeleteRule: (rule: DesktopRuleRecord) => void;
  onOpenNodeManager: () => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const fileInput = useRef<HTMLInputElement>(null);
  const rulesScroll = useRef<HTMLDivElement>(null);

  const q = query.trim().toLowerCase();
  const filtered = rules.filter((rule) => rule.name.toLowerCase().includes(q) || rule.targetDomain.toLowerCase().includes(q));
  const pageSize = 12;
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const visiblePage = Math.min(page, pages);
  const visibleRules = filtered.slice((visiblePage - 1) * pageSize, visiblePage * pageSize);

  useEffect(() => {
    if (rulesScroll.current) rulesScroll.current.scrollTop = 0;
  }, [visiblePage, query]);

  const exportRuleJson = (rule: DesktopRuleRecord) => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(rule.workflow, null, 2)], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${rule.id}.gflow.json`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    onNotice({ state: "success", title: `已发起「${rule.name}」的导出。` });
  };

  return (
    <section className="desktop-page-view desktop-rules-view" aria-label="流程管理">
      <DesktopPageHeading title="流程管理" description="新建、导入和编辑采集流程，或选择一个流程发起任务。" />
      <div className="desktop-surface-card desktop-rules-panel">
        <div className="desktop-panel-toolbar">
          <div className="desktop-search-box">
            <Search size={14} />
            <input
              type="text"
              placeholder="搜索流程名称或目标域名..."
              aria-label="搜索流程"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setPage(1); }}
            />
          </div>

          <div className="flex items-center gap-2">
            <StudioButton className="studio-button" onClick={onOpenNodeManager}>
              <Blocks size={14} />
              <span>节点管理器</span>
            </StudioButton>
            <input
              ref={fileInput}
              hidden
              type="file"
              accept=".json,application/json"
              onChange={(e) => {
                const f = e.currentTarget.files?.[0];
                e.currentTarget.value = "";
                if (f) onImportRule(f);
              }}
            />
            <StudioButton className="studio-button" onClick={() => fileInput.current?.click()}>
              <Upload size={14} />
              <span>导入流程</span>
            </StudioButton>
            <StudioButton className="studio-button primary-button" onClick={onCreateRule}>
              <FilePlus2 size={15} />
              <span>新建流程</span>
            </StudioButton>
          </div>
        </div>

        <div className="desktop-rules-grid" ref={rulesScroll} tabIndex={0} role="region" aria-label="流程列表">
          {visibleRules.length === 0 && <p className="desktop-rules-empty" role="status">
            {rules.length ? "没有匹配的流程。" : "暂无流程，您可以新建流程或导入流程。"}
          </p>}
          {visibleRules.map((rule) => {
            const statusBadge =
              rule.lastRunStatus === "completed" ? (
                <span className="desktop-badge desktop-badge-success">
                  <CheckCircle2 size={11} />
                  <span>{rule.lastRunRows} 条</span>
                </span>
              ) : rule.lastRunStatus === "pausing" || rule.lastRunStatus === "paused" ? (
                <span className="desktop-badge desktop-badge-warning"><Pause size={11} />{rule.lastRunStatus === "paused" ? "已暂停" : "正在暂停"}</span>
              ) : rule.lastRunStatus === "running" ? (
                <span className="desktop-badge desktop-badge-accent">
                  <Loader2 size={11} className="animate-spin" />
                  <span>运行中</span>
                </span>
              ) : rule.lastRunStatus === "queued" ? (
                <span className="desktop-badge desktop-badge-neutral"><Clock size={11} />排队中</span>
              ) : rule.lastRunStatus === "stopped" ? (
                <span className="desktop-badge desktop-badge-neutral">已停止</span>
              ) : rule.lastRunStatus === "failed" ? (
                <span className="desktop-badge desktop-badge-danger">
                  <XCircle size={11} />
                  <span>上次异常</span>
                </span>
              ) : (
                <span className="desktop-badge desktop-badge-neutral">待运行</span>
              );

            const isAgentActive = Boolean(activeAgentWorkflowIds?.[rule.id]);
            const hasSchedule = (rule.activeScheduleCount ?? 0) > 0;

            return (
              <article key={rule.id} className="desktop-rule-card">
                <div className="desktop-rule-preview">
                  <StudioButton className="desktop-rule-preview-link" aria-label={"打开流程 " + rule.name} onClick={() => onEditRule(rule)}>
                    <DesktopRuleThumbnail workflow={rule.workflow} />
                  </StudioButton>
                  {(isAgentActive || hasSchedule) && (
                    <div className="desktop-rule-badges-left">
                      {isAgentActive && (
                        <span className="desktop-badge desktop-badge-agent" role="status">
                          <Sparkles size={11} className="desktop-agent-badge-icon" aria-hidden="true" />
                          <span>Agent编排中</span>
                        </span>
                      )}
                      {hasSchedule && (
                        <button
                          type="button"
                          className="desktop-badge desktop-badge-schedule desktop-rule-schedule-pill"
                          title={rule.nextScheduleSummary || "管理计划任务"}
                          onClick={(e) => {
                            e.stopPropagation();
                            onScheduleRule(rule);
                          }}
                        >
                          <CalendarClock size={11} />
                          <span>
                            计划中{rule.nextScheduledRunAt ? ` · ${formatScheduleTimeShort(rule.nextScheduledRunAt)}` : ""}
                          </span>
                        </button>
                      )}
                    </div>
                  )}
                  <div className="desktop-rule-badges-right">{statusBadge}</div>
                  <div className="desktop-rule-preview-actions">
                    <StudioButton className="studio-button primary-button" aria-label={"编辑流程 " + rule.name} onClick={() => onEditRule(rule)}>
                      <Pencil size={13} />
                      <span>编辑流程</span>
                    </StudioButton>
                    <StudioButton className="studio-button" aria-label={"运行 " + rule.name} onClick={() => onRunRule(rule)}>
                      <Play size={13} />
                      <span>运行</span>
                    </StudioButton>
                  </div>
                </div>

                <div className="desktop-rule-body">
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <h3 className="desktop-rule-title" data-tooltip={rule.name} onClick={() => onEditRule(rule)}>
                        {rule.name}
                      </h3>
                      <div className="flex items-center gap-1 shrink-0">
                        <StudioButton
                          className="studio-icon-button !w-7 !h-7 desktop-rule-schedule-btn"
                          data-scheduled={(rule.activeScheduleCount ?? 0) > 0 ? "true" : undefined}
                          title={(rule.totalScheduleCount ?? 0) > 0 ? `管理计划任务 (${rule.activeScheduleCount ?? 0} 生效中)` : "设置计划任务"}
                          aria-label={"设置计划任务 " + rule.name}
                          onClick={() => onScheduleRule(rule)}
                        >
                          <CalendarClock size={13} />
                        </StudioButton>
                        <StudioButton
                          className="studio-icon-button !w-7 !h-7"
                          title="复制流程"
                          aria-label="复制流程"
                          onClick={() => onDuplicateRule(rule)}
                        >
                          <Copy size={13} />
                        </StudioButton>
                        <StudioButton
                          className="studio-icon-button !w-7 !h-7"
                          title="导出流程"
                          aria-label="导出流程"
                          onClick={() => exportRuleJson(rule)}
                        >
                          <Download size={13} />
                        </StudioButton>
                        <StudioButton
                          className="studio-icon-button !w-7 !h-7 hover:!text-[var(--danger)]"
                          title={isAgentActive ? "Agent 正在编排中，暂不可删除" : "删除流程"}
                          aria-label="删除流程"
                          disabled={isAgentActive}
                          onClick={() => onDeleteRule(rule)}
                        >
                          <Trash2 size={13} />
                        </StudioButton>
                      </div>
                    </div>
                    <div className="desktop-rule-meta">
                      <Globe size={12} />
                      <span>{rule.targetDomain}</span>
                      <span>·</span>
                      <span>{rule.nodeCount} 个节点</span>
                    </div>
                  </div>

                  <div className="desktop-rule-footer">
                    <span>{rule.lastRunAt ? `最近执行: ${new Date(rule.lastRunAt).toLocaleTimeString()}` : "尚未执行"}</span>
                    <time>更新于 {new Date(rule.updatedAt).toLocaleTimeString()}</time>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
        {pages > 1 && (
          <StudioPagination
            as="footer"
            className="desktop-pagination"
            ariaLabel="流程分页"
            page={visiblePage}
            totalPages={pages}
            totalItems={filtered.length}
            itemUnit="个流程"
            onPageChange={setPage}
          />
        )}
      </div>
    </section>
  );
}

export function TaskCenterView({
  result,
  query,
  status,
  onSearch,
  onStatusChange,
  onPage,
  loading,
  onOpenTaskDetail,
  onTaskAction,
  onDeleteTask,
  pendingAction,
  onCreateTask,
}: {
  result: DesktopTaskPage;
  query: string;
  status: DesktopTaskStatusFilter;
  onSearch: (query: string) => void;
  onStatusChange: (status: DesktopTaskStatusFilter) => void;
  onPage: (page: number) => void;
  loading: boolean;
  onOpenTaskDetail: (runId: string, options?: { focusCheckpoint?: boolean }) => void;
  onTaskAction: (task: DesktopTaskSummary, action: Exclude<DesktopTaskAction, "delete">) => void;
  onDeleteTask: (task: DesktopTaskSummary) => void;
  pendingAction: { runId: string; action: DesktopTaskAction } | null;
  onCreateTask: () => void;
}) {
  const { tasks, stats, page, pageSize, total, pendingCheckpoints } = result;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const tableScroll = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (tableScroll.current) tableScroll.current.scrollTop = 0;
  }, [page, query, status]);

  return (
    <section className="desktop-page-view desktop-task-view" aria-label="任务中心">
      <DesktopPageHeading title="任务中心" description="查看任务排队、执行进度和采集结果。" />
      <div className="desktop-kpi-grid">
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">运行中任务</div>
            <div className="flex items-baseline gap-2 mt-0.5 whitespace-nowrap">
              <strong className="desktop-kpi-value text-[var(--accent-ink)]">{stats.running}</strong>
              {(stats.waitingHuman ?? 0) > 0 && <span className="text-xs font-semibold text-[var(--warning)]">待人工 {stats.waitingHuman}</span>}
              {(stats.paused ?? 0) > 0 && <span className="text-xs text-[var(--muted)]">暂停 {stats.paused}</span>}
            </div>
          </div>
          <span className="desktop-kpi-icon" data-tone="accent" aria-hidden="true">
            <Activity size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">排队中</div>
            <div className="desktop-kpi-value">{stats.queued ?? 0}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="warning" aria-hidden="true">
            <Clock size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">已完成任务</div>
            <div className="desktop-kpi-value text-[var(--success)]">{stats.completed}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="success" aria-hidden="true">
            <CheckCircle2 size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">异常记录</div>
            <div className="desktop-kpi-value text-[var(--danger)]">{stats.failed}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="danger" aria-hidden="true">
            <XCircle size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">累计采集记录</div>
            <div className="desktop-kpi-value">{stats.totalRows}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="neutral" aria-hidden="true">
            <Database size={18} />
          </span>
        </div>
      </div>

      {(pendingCheckpoints?.length ?? 0) > 0 && (
        <div className="desktop-human-banner" role="alert">
          <div className="desktop-human-banner-list">
            {pendingCheckpoints!.map((item) => (
              <div key={`${item.runId}:${item.checkpoint.checkpointId}`} className="desktop-human-banner-row">
                <div className="desktop-human-banner-info">
                  <ShieldAlert size={16} className="shrink-0 text-[var(--warning)]" />
                  <div className="min-w-0">
                    <div className="desktop-human-banner-title">
                      <strong>{item.ruleName}</strong>
                      <span>等待人工介入 · {item.checkpoint.title || item.checkpoint.nodeLabel || "人工操作"}</span>
                    </div>
                    {item.checkpoint.instructions && (
                      <p className="desktop-human-banner-desc">{item.checkpoint.instructions}</p>
                    )}
                  </div>
                </div>
                <StudioButton
                  className="studio-button primary-button"
                  onClick={() => onOpenTaskDetail(item.runId, { focusCheckpoint: true })}
                >
                  <ShieldAlert size={13} /><span>立即处理</span>
                </StudioButton>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="desktop-surface-card desktop-task-panel" aria-busy={loading}>
        <div className="desktop-panel-toolbar">
          <div className="desktop-task-filters">
            <div className="desktop-search-box desktop-task-search">
              <Search size={14} />
              <input
                type="text"
                placeholder="搜索任务 ID、流程名称或运行环境..."
                aria-label="搜索任务"
                maxLength={200}
                value={query}
                onChange={(e) => onSearch(e.target.value)}
              />
            </div>
            <StudioSelect aria-label="任务状态" className="desktop-task-status-filter" value={status} onChange={onStatusChange}>
              {TASK_STATUS_OPTIONS.map(({ value, label }) => <StudioSelect.Option key={value} value={value}>{label}</StudioSelect.Option>)}
            </StudioSelect>
          </div>
          <StudioButton className="studio-button primary-button" aria-haspopup="dialog" onClick={onCreateTask}>
            <Play size={14} aria-hidden="true" /><span>发起任务</span>
          </StudioButton>
        </div>

        <div className="desktop-task-table-scroll" ref={tableScroll} tabIndex={0} role="region" aria-label="任务列表" data-empty={tasks.length === 0}>
          <table className="desktop-task-table">
            <thead>
              <tr>
                <th>状态</th>
                <th>任务 ID / 流程名称</th>
                <th>运行环境</th>
                <th>执行进度</th>
                <th>采集数据量</th>
                <th>提交 / 耗时</th>
                <th className="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((task) => {
                const submissionTime = task.queuedAt || task.startedAt;
                const active = isActiveTaskStatus(task.status);
                const paused = task.status === "paused" || task.status === "pausing";
                const waitingHuman = Boolean(task.activeCheckpoint);
                const busy = (action: DesktopTaskAction) => pendingAction?.runId === task.runId && pendingAction.action === action;
                return (
                  <tr
                    key={task.runId}
                    data-waiting-human={waitingHuman || undefined}
                    onClick={() => onOpenTaskDetail(task.runId, { focusCheckpoint: waitingHuman })}
                  >
                    <td><DesktopTaskStatusBadge task={task} /></td>
                    <td>
                      <div className="desktop-task-title" title={task.ruleName}>{task.ruleName}</div>
                      <div className="flex items-center gap-1.5 flex-wrap mt-0.5">
                        <span className="tabular-nums text-[11px] text-[var(--muted-quiet)]">#{task.runId}</span>
                        {task.triggerSource === "schedule" && (
                          <span className="desktop-badge desktop-badge-schedule" title={task.scheduleName || "由计划任务自动触发"}>
                            <CalendarClock size={10} />
                            <span>计划{task.scheduleName ? ` · ${task.scheduleName}` : ""}</span>
                          </span>
                        )}
                        {task.proxyName && (
                          <span className="desktop-badge desktop-badge-neutral" title={`本次代理策略：${task.proxyName}`}>
                            <Globe size={10} />
                            <span>{task.proxyName}</span>
                          </span>
                        )}
                      </div>
                    </td>
                    <td>
                      <span className="desktop-badge desktop-badge-neutral">{task.runtimeName}</span>
                    </td>
                    <td className={task.status === "failed" ? "text-[var(--danger)]" : undefined}>
                      {taskProgressText(task)}
                      {task.status === "failed" && task.errorMessage && (
                        <div className="desktop-task-error" data-tooltip={task.errorMessage}>{task.errorMessage}</div>
                      )}
                    </td>
                    <td className="tabular-nums font-semibold">{task.totalRows} 条</td>
                    <td className="tabular-nums text-[var(--muted)]">
                      <div>{submissionTime ? new Date(submissionTime).toLocaleString() : "—"}</div>
                      <div className="text-[11px]">{task.startedAt && !active ? formatDuration(task.durationMs) : "—"}</div>
                    </td>
                    <td className="text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="inline-flex items-center justify-end gap-1">
                        {waitingHuman && (
                          <StudioButton
                            className="studio-icon-button desktop-action-human"
                            title="人工介入"
                            aria-label={`人工介入 ${task.ruleName}`}
                            onClick={() => onOpenTaskDetail(task.runId, { focusCheckpoint: true })}
                          >
                            <ShieldAlert size={14} />
                          </StudioButton>
                        )}
                        {(task.status === "running" || paused) && (
                          <StudioButton
                            className="studio-icon-button"
                            title={paused ? "继续运行" : "暂停运行"}
                            aria-label={`${paused ? "继续运行" : "暂停运行"} ${task.ruleName}`}
                            disabled={pendingAction !== null}
                            onClick={() => onTaskAction(task, paused ? "resume" : "pause")}
                          >
                            {busy(paused ? "resume" : "pause") ? <Loader2 size={14} className="animate-spin" /> : paused ? <Play size={14} /> : <Pause size={14} />}
                          </StudioButton>
                        )}
                        {active && (
                          <StudioButton
                            className="studio-icon-button desktop-action-danger"
                            title={task.status === "queued" ? "取消排队" : "中断运行"}
                            aria-label={`${task.status === "queued" ? "取消排队" : "中断运行"} ${task.ruleName}`}
                            disabled={pendingAction !== null}
                            onClick={() => onTaskAction(task, "stop")}
                          >
                            {busy("stop") ? <Loader2 size={14} className="animate-spin" /> : <Square size={14} />}
                          </StudioButton>
                        )}
                        <StudioButton
                          className="studio-icon-button desktop-action-accent"
                          title="查看详情"
                          aria-label={`查看详情 ${task.ruleName}`}
                          onClick={() => onOpenTaskDetail(task.runId)}
                        >
                          <Eye size={14} />
                        </StudioButton>
                        {!active && (
                          <StudioButton
                            className="studio-icon-button desktop-action-danger"
                            title="删除任务"
                            aria-label={`删除任务 ${task.ruleName}`}
                            disabled={pendingAction !== null}
                            onClick={() => onDeleteTask(task)}
                          >
                            <Trash2 size={14} />
                          </StudioButton>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {tasks.length === 0 && <p className="desktop-task-empty" role="status">
            {loading ? "正在读取任务" : query.trim() || status !== "all" ? "没有匹配的任务" : "暂无任务，选择流程即可发起任务。"}
          </p>}
        </div>
        <StudioPagination
          as="footer"
          className="desktop-pagination"
          ariaLabel="任务分页"
          page={page}
          totalPages={pages}
          totalItems={total}
          itemUnit="条任务"
          disabled={loading}
          onPageChange={onPage}
        />
      </div>
    </section>
  );
}

const runtimeHeading = {
  title: "浏览器运行环境配置",
  description: "编排器、Agent 和任务默认共用此处的运行环境。发起任务时可以为本次执行另选环境。",
};

interface CloakInstallStatus {
  state: "idle" | "running" | "completed" | "cancelled" | "error";
  phase: string;
  progress: number;
  downloadedBytes: number;
  totalBytes: number;
  speedBytesPerSec: number;
  version: string | null;
  message: string;
  error: string | null;
  executablePath: string | null;
}

function runtimeShortName(kind: string): string {
  if (kind === "local-edge") return "Edge";
  if (kind === "local-chrome") return "Chrome";
  if (kind === "cloakbrowser") return "CloakBrowser";
  return "浏览器";
}

function officialDownloadUrl(kind: string): string | null {
  if (kind === "local-edge") return "https://explore.microsoft.com/edge/download";
  if (kind === "local-chrome") return "https://www.google.com/chrome/";
  return null;
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatSpeed(bps: number): string {
  if (bps <= 0) return "";
  if (bps < 1024 * 1024) return `${(bps / 1024).toFixed(0)} KB/s`;
  return `${(bps / (1024 * 1024)).toFixed(1)} MB/s`;
}

export function RuntimeEnvView({
  runtimes,
  bootstrapLive,
  onSetDefault,
  onUpdateRuntime,
  onProbeRuntime,
  onRefreshBootstrap,
  onNotice,
}: {
  runtimes: DesktopRuntimeProfile[];
  bootstrapLive: boolean;
  onSetDefault: (runtimeId: string) => Promise<void>;
  onUpdateRuntime: (runtimeId: string, patch: Partial<DesktopRuntimeProfile>) => Promise<void>;
  onProbeRuntime: (runtimeId: string) => Promise<DesktopRuntimeProfile>;
  onRefreshBootstrap: () => Promise<boolean>;
  onNotice: (notice: OperationNotice) => void;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [probing, setProbing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, Partial<DesktopRuntimeProfile>>>({});
  const [manualConfigIds, setManualConfigIds] = useState<Record<string, boolean>>({});
  const [cloakInstall, setCloakInstall] = useState<CloakInstallStatus | null>(null);
  const [pickingField, setPickingField] = useState<"executable" | "profile" | null>(null);
  const prevInstallState = useRef<CloakInstallStatus["state"] | null>(null);
  const defaultRuntime = runtimes.find((r) => r.isDefault) || runtimes[0];
  const current = (selectedId ? runtimes.find((r) => r.id === selectedId) : undefined) || defaultRuntime;

  const applyInstallSnapshot = (next: CloakInstallStatus, notifyOnFinish: boolean) => {
    const prev = prevInstallState.current;
    prevInstallState.current = next.state;
    setCloakInstall(next);
    if (next.state === "completed" && (prev === "running" || notifyOnFinish)) {
      setManualConfigIds((previous) => {
        if (!previous.rt_cloakbrowser) return previous;
        const copy = { ...previous };
        delete copy.rt_cloakbrowser;
        return copy;
      });
      void onRefreshBootstrap();
      if (notifyOnFinish) {
        onNotice({
          state: "success",
          title: "CloakBrowser 安装完成",
          detail: next.executablePath ? `已就绪：${next.executablePath}` : undefined,
        });
      }
    } else if (next.state === "error" && prev === "running" && notifyOnFinish) {
      onNotice({ state: "error", title: "CloakBrowser 安装失败", detail: next.error || undefined });
    }
  };

  useEffect(() => {
    let active = true;
    void onRefreshBootstrap();
    void fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { cache: "no-store" })
      .then((resp) => (resp.ok ? resp.json() : null))
      .then((data: CloakInstallStatus | null) => {
        if (!active || !data) return;
        prevInstallState.current = data.state;
        setCloakInstall(data);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [onRefreshBootstrap]);

  useEffect(() => {
    if (cloakInstall?.state !== "running") return;
    let active = true;
    const poll = () => {
      void fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { cache: "no-store" })
        .then((resp) => (resp.ok ? resp.json() : null))
        .then((data: CloakInstallStatus | null) => {
          if (active && data) applyInstallSnapshot(data, true);
        })
        .catch(() => {});
    };
    const timer = window.setInterval(poll, 450);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [cloakInstall?.state]);

  if (!current) return <section className="desktop-page-view" aria-label="运行环境配置">
    <DesktopPageHeading {...runtimeHeading} />
    <p role="status">正在等待后台服务读取浏览器运行环境。</p>
  </section>;

  const draft = drafts[current.id] ?? {};
  const isLocalBrowser = current.kind === "local-chrome" || current.kind === "local-edge";
  const isCloakBrowser = current.kind === "cloakbrowser";
  const savedMode = current.connectionMode ?? "launch";
  const effectiveMode = isCloakBrowser ? "launch" : isLocalBrowser && savedMode === "connect" ? "local-cdp" : savedMode;
  const config = { ...current, connectionMode: effectiveMode, ...draft };
  const installation = bootstrapLive ? current.installation : undefined;
  const updateDraft = (patch: Partial<DesktopRuntimeProfile>) => {
    setDrafts((previous) => ({ ...previous, [current.id]: { ...previous[current.id], ...patch } }));
  };
  const report = current.probe?.checkedAt && current.probe.mode === effectiveMode ? current.probe : undefined;
  const reportRows = report?.status === "online" ? [
    ["实际模式", report.mode === "local-cdp" ? "本地CDP连接"
      : report.mode === "connect" ? "连接已打开的浏览器" : isLocalBrowser ? "本地启动" : "启动本机浏览器"],
    ["连接耗时", report.latencyMs == null ? undefined : formatDuration(report.latencyMs)],
    ["浏览器版本", report.kernelVersion],
    ["navigator.webdriver", report.webdriver == null ? "未暴露" : String(report.webdriver)],
    ["运行形态", report.headless == null ? "未确认" : report.headless ? "无头" : "有窗口"],
  ] : [];

  const handleSave = async () => {
    setSaving(true);
    try {
      await onUpdateRuntime(current.id, draft);
      setDrafts((previous) => {
        if (previous[current.id] !== draft) return previous;
        const next = { ...previous };
        delete next[current.id];
        return next;
      });
      onNotice({ state: "success", title: SETTINGS_SAVED_TITLE });
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? error.message : "保存配置失败。" });
    } finally {
      setSaving(false);
    }
  };

  const handleProbe = async (id: string) => {
    setProbing(true);
    try {
      const updated = await onProbeRuntime(id);
      if (!updated.installation?.installed) {
        setManualConfigIds((previous) => {
          if (!previous[id]) return previous;
          const next = { ...previous };
          delete next[id];
          return next;
        });
      }
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? error.message : "环境检测失败。" });
    } finally {
      setProbing(false);
    }
  };

  const setDefault = async (id: string) => {
    try {
      await onSetDefault(id);
      onNotice({ state: "success", title: SETTINGS_SAVED_TITLE });
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? error.message : "切换默认环境失败。" });
    }
  };

  const desktopBridge = window.geefoxDesktop;
  const isManualConfig = Boolean(manualConfigIds[current.id]);
  const showCloakProgress = current.kind === "cloakbrowser" && cloakInstall !== null && (
    cloakInstall.state === "running"
    || (cloakInstall.state === "error" && !installation?.installed && !isManualConfig)
  );
  const showUninstalledCard = bootstrapLive && current.kind !== "cdp"
    && !installation?.installed && !isManualConfig;

  const handleInstallBrowser = async () => {
    const url = officialDownloadUrl(current.kind);
    if (url) {
      const opened = desktopBridge?.openExternalUrl
        ? await desktopBridge.openExternalUrl(url)
        : (window.open(url, "_blank", "noopener,noreferrer"), { ok: true as const });
      if ("error" in opened) {
        onNotice({ state: "error", title: `无法打开 ${runtimeShortName(current.kind)} 官方下载页`, detail: opened.error });
        return;
      }
      onNotice({
        state: "success",
        title: `已打开 ${runtimeShortName(current.kind)} 官方下载页面`,
        detail: "安装完成后可点击「重新检测」刷新环境状态。",
      });
      return;
    }
    if (current.kind !== "cloakbrowser") return;
    try {
      const resp = await fetch(`/api/actuator/desktop/runtimes/${encodeURIComponent(current.id)}/install`, {
        method: "POST",
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail || "启动 CloakBrowser 安装失败。");
      }
      const data: CloakInstallStatus = await resp.json();
      setManualConfigIds((previous) => {
        if (!previous[current.id]) return previous;
        const copy = { ...previous };
        delete copy[current.id];
        return copy;
      });
      applyInstallSnapshot(data, true);
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? error.message : "启动 CloakBrowser 安装失败。" });
    }
  };

  const handleCancelCloakInstall = async () => {
    try {
      const resp = await fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { method: "DELETE" });
      if (!resp.ok) return;
      const data: CloakInstallStatus = await resp.json();
      applyInstallSnapshot(data, false);
      onNotice({ state: "stopped", title: "已取消 CloakBrowser 安装" });
    } catch {
      onNotice({ state: "error", title: "取消安装失败" });
    }
  };

  const pickBrowserPath = async (field: "executable" | "profile") => {
    const pick = field === "executable"
      ? desktopBridge?.chooseBrowserExecutable
      : desktopBridge?.chooseBrowserProfileDirectory;
    if (!pick || pickingField !== null) return;
    setPickingField(field);
    try {
      const currentValue = field === "executable"
        ? (config.executablePath || installation?.executablePath || undefined)
        : (config.userDataDir || undefined);
      const choice = await pick(currentValue);
      if (!choice) return;
      if ("error" in choice) throw new Error(choice.error);
      updateDraft(field === "executable" ? { executablePath: choice.path } : { userDataDir: choice.path });
    } catch (error) {
      onNotice({
        state: "error",
        title: field === "executable" ? "选择浏览器可执行文件失败" : "选择浏览器数据目录失败",
        detail: error instanceof Error ? error.message : undefined,
      });
    } finally {
      setPickingField(null);
    }
  };

  return (
    <section className="desktop-page-view" aria-label="运行环境配置">
      <DesktopPageHeading {...runtimeHeading} />

      <div className="desktop-runtime-cards-grid">
        {runtimes.map((rt) => {
          const active = rt.id === current.id;
          const local = bootstrapLive ? rt.installation : undefined;
          return (
            <article
              key={rt.id}
              className="desktop-runtime-vertical-card"
              data-active={active}
              onClick={() => setSelectedId(rt.id)}
            >
              <div className="absolute top-3.5 right-3.5">
                <span className={`desktop-badge ${rt.isDefault ? "desktop-badge-success" : "desktop-badge-neutral"}`}>
                  <span>{rt.isDefault ? "默认环境" : rt.tag}</span>
                </span>
              </div>
              <div className="desktop-browser-logo-wrap">
                <BrowserLogo kind={rt.logoKey} size={42} />
              </div>
              <h3 className="text-base font-bold tracking-tight text-[var(--fg)]">{rt.name}</h3>
              <span className={`desktop-badge mt-2 ${local?.installed ? "desktop-badge-success" : "desktop-badge-neutral"}`}>
                {rt.kind === "cdp" ? "外部连接" : !local ? "等待检测" : local.installed ? "已安装" : "未安装"}
              </span>
              <p className="text-xs mt-2 leading-relaxed flex-1 text-[var(--muted)]">{rt.summary}</p>
              <div className="flex flex-wrap items-center justify-center gap-1.5 mt-3.5">
                {rt.features.map((f) => (
                  <span key={f} className="desktop-badge desktop-badge-neutral text-[10px]">
                    {f}
                  </span>
                ))}
              </div>
              <div
                className="w-full pt-3.5 mt-4 border-t border-[var(--line)] flex items-center justify-between gap-2"
                onClick={(e) => e.stopPropagation()}
              >
                {rt.isDefault ? (
                  <span className="text-xs font-semibold inline-flex items-center gap-1 text-[var(--success)]">
                    <Check size={13} />
                    <span>当前默认环境</span>
                  </span>
                ) : (() => {
                  const canSetDefault = rt.kind === "cdp" || Boolean(local?.installed);
                  return (
                    <StudioButton
                      className="studio-button !min-h-7 !px-2.5"
                      disabled={!canSetDefault}
                      title={!canSetDefault ? "请先安装或配置有效的浏览器路径" : undefined}
                      onClick={() => void setDefault(rt.id)}
                    >
                      <span>设为默认</span>
                    </StudioButton>
                  );
                })()}
                <StudioButton
                  className="studio-button !border-transparent !bg-transparent !px-1 text-[var(--accent-ink)]"
                  onClick={() => setSelectedId(rt.id)}
                >
                  <span>{active ? "当前选中" : "查看配置"}</span>
                </StudioButton>
              </div>
            </article>
          );
        })}
      </div>

      <div className="desktop-runtime-detail-grid">
        <div className="desktop-surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[var(--line)]">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-xl grid place-items-center bg-[var(--surface-raised)] border border-[var(--line)]">
                <BrowserLogo kind={current.logoKey} size={24} />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-bold text-[var(--fg)]">{current.name} · 参数配置</h3>
                  <span className={`desktop-badge ${current.isDefault ? "desktop-badge-success" : "desktop-badge-accent"}`}>
                    <span>{current.isDefault ? "全局默认" : current.tag}</span>
                  </span>
                </div>
                <p className="text-xs mt-0.5 text-[var(--muted)]">配置适用于新会话</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {!current.isDefault && (() => {
                const canSetCurrentDefault = current.kind === "cdp" || Boolean(installation?.installed);
                return (
                  <StudioButton
                    className="studio-button"
                    disabled={!canSetCurrentDefault}
                    title={!canSetCurrentDefault ? "请先安装或配置有效的浏览器路径" : undefined}
                    onClick={() => void setDefault(current.id)}
                  >
                    <span>设为默认运行环境</span>
                  </StudioButton>
                );
              })()}
              {!(showCloakProgress || showUninstalledCard) && (
                <StudioButton className="studio-button primary-button" disabled={saving} onClick={() => void handleSave()}>
                  <span>{saving ? "保存中..." : "保存配置"}</span>
                </StudioButton>
              )}
            </div>
          </div>

          {showCloakProgress && cloakInstall ? (
            <div className="desktop-runtime-missing-box desktop-install-panel">
              <div className="desktop-runtime-missing-icon">
                <BrowserLogo kind={current.logoKey} size={28} />
              </div>
              <div className="flex items-center justify-center gap-2">
                <h4>
                  {cloakInstall.state === "error" ? "CloakBrowser 安装失败" : "正在安装 CloakBrowser 浏览器环境"}
                </h4>
                {cloakInstall.version && (
                  <span className="desktop-badge desktop-badge-accent tabular-nums">v{cloakInstall.version}</span>
                )}
              </div>
              <p>
                {cloakInstall.state === "error"
                  ? (cloakInstall.error || cloakInstall.message || "安装过程出现异常，请重试或改为手动配置。")
                  : (cloakInstall.message || "正在准备下载 CloakBrowser...")}
              </p>
              {cloakInstall.state !== "error" && (
                <div className="desktop-install-progress-wrap">
                  <div
                    className="desktop-install-progress-track"
                    role="progressbar"
                    aria-label="CloakBrowser 安装进度"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={cloakInstall.progress}
                  >
                    <div
                      className="desktop-install-progress-fill"
                      style={{ width: `${Math.max(2, Math.min(100, cloakInstall.progress))}%` }}
                    />
                  </div>
                  <div className="desktop-install-progress-meta tabular-nums">
                    <span>
                      {cloakInstall.totalBytes > 0
                        ? `${formatBytes(cloakInstall.downloadedBytes)} / ${formatBytes(cloakInstall.totalBytes)}`
                        : cloakInstall.downloadedBytes > 0
                          ? `已下载 ${formatBytes(cloakInstall.downloadedBytes)}`
                          : "准备就绪"}
                      {cloakInstall.speedBytesPerSec > 0 ? ` · ${formatSpeed(cloakInstall.speedBytesPerSec)}` : ""}
                    </span>
                    <strong>{cloakInstall.progress}%</strong>
                  </div>
                </div>
              )}
              <div className="desktop-runtime-missing-actions">
                <StudioButton
                  className="studio-button"
                  onClick={() => setManualConfigIds((previous) => ({ ...previous, [current.id]: true }))}
                >
                  <Wrench size={14} aria-hidden="true" />
                  <span>手动配置</span>
                </StudioButton>
                {cloakInstall.state === "error" ? (
                  <StudioButton className="studio-button primary-button" onClick={() => void handleInstallBrowser()}>
                    <Download size={14} aria-hidden="true" />
                    <span>重试安装</span>
                  </StudioButton>
                ) : (
                  <StudioButton className="studio-button" onClick={() => void handleCancelCloakInstall()}>
                    <X size={14} aria-hidden="true" />
                    <span>取消安装</span>
                  </StudioButton>
                )}
              </div>
            </div>
          ) : showUninstalledCard ? (
            <div className="desktop-runtime-missing-box">
              <div className="desktop-runtime-missing-icon">
                <BrowserLogo kind={current.logoKey} size={28} />
              </div>
              <h4>未能在您的电脑上找到 {runtimeShortName(current.kind)} 浏览器环境</h4>
              <p>
                {installation?.configuredPathMissing && current.executablePath.trim()
                  ? `原配置的路径已失效（${current.executablePath}），可前往安装或点击手动配置重新指定路径。`
                  : current.kind === "cloakbrowser"
                    ? "可自动从 CloakBrowser 官方发布源下载并配置隐身 Chromium 环境，或手动指定本机可执行文件与数据目录。"
                    : `请前往 ${runtimeShortName(current.kind)} 官方页面下载安装，或手动配置本机可执行文件路径与数据目录。`}
              </p>
              <div className="desktop-runtime-missing-actions">
                <StudioButton
                  className="studio-button"
                  onClick={() => setManualConfigIds((previous) => ({ ...previous, [current.id]: true }))}
                >
                  <Wrench size={14} aria-hidden="true" />
                  <span>手动配置</span>
                </StudioButton>
                <StudioButton
                  className="studio-button primary-button"
                  disabled={probing}
                  onClick={() => void handleInstallBrowser()}
                >
                  {current.kind === "cloakbrowser"
                    ? <Download size={14} aria-hidden="true" />
                    : <ExternalLink size={14} aria-hidden="true" />}
                  <span>安装</span>
                </StudioButton>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5 text-xs">
              {!isCloakBrowser && (
                <div className="space-y-1.5 md:col-span-2">
                  <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-mode">连接方式</label>
                  <StudioSelect id="desktop-runtime-mode" aria-label="连接方式" style={{ width: "100%" }}
                    value={config.connectionMode} onChange={(connectionMode) => updateDraft({ connectionMode })}>
                    <StudioSelect.Option value="launch">{isLocalBrowser ? "本地启动" : "启动本机浏览器"}</StudioSelect.Option>
                    {isLocalBrowser
                      ? <StudioSelect.Option value="local-cdp">本地CDP连接</StudioSelect.Option>
                      : <StudioSelect.Option value="connect">连接已打开的浏览器</StudioSelect.Option>}
                  </StudioSelect>
                  {isLocalBrowser && <p className="text-[var(--muted)]">
                    {config.connectionMode === "local-cdp"
                      ? "Desktop 先启动浏览器，再自动连接它的本地调试端口。"
                      : "Playwright 直接启动浏览器。"}
                  </p>}
                </div>
              )}
              {config.connectionMode === "connect" ? (
                <label className="space-y-1.5 block md:col-span-2">
                  <span className="font-semibold text-[var(--fg)]">CDP 连接地址</span>
                  <input type="text" value={config.cdpEndpoint} className="desktop-field-input tabular-nums"
                    onChange={(e) => updateDraft({ cdpEndpoint: e.target.value })} />
                  <span className="block text-[var(--muted)]">沿用目标浏览器的资料和登录状态。连接失败会显示具体原因。</span>
                </label>
              ) : (
                <>
                  <div className="space-y-1.5 md:col-span-2">
                    <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-exe">浏览器可执行文件路径</label>
                    <div className="desktop-path-field">
                      <input id="desktop-runtime-exe" type="text" value={config.executablePath} className="desktop-field-input tabular-nums"
                        placeholder={installation?.executablePath || "输入浏览器可执行文件路径"}
                        onChange={(e) => updateDraft({ executablePath: e.target.value })} />
                      {desktopBridge?.chooseBrowserExecutable && (
                        <StudioButton
                          className="studio-button desktop-path-picker-btn"
                          type="button"
                          disabled={saving || pickingField !== null}
                          onClick={() => void pickBrowserPath("executable")}
                        >
                          {pickingField === "executable"
                            ? <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                            : <FolderOpen size={14} aria-hidden="true" />}
                          <span>选择文件</span>
                        </StudioButton>
                      )}
                    </div>
                    {installation?.configuredPathMissing && draft.executablePath === undefined && (
                      <span className="block text-[var(--warning)]">已保存的路径失效，请修改或清空后使用自动检测。</span>
                    )}
                    {!installation?.installed && installation?.packageInstalled && (
                      <span className="block text-[var(--muted)]">检测到 CloakBrowser 的 Python 包，请配置浏览器可执行文件。</span>
                    )}
                  </div>
                  <div className="space-y-1.5 md:col-span-2">
                    <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-profile-dir">浏览器数据目录</label>
                    <div className="desktop-path-field">
                      <input id="desktop-runtime-profile-dir" type="text" value={config.userDataDir} className="desktop-field-input tabular-nums"
                        onChange={(e) => updateDraft({ userDataDir: e.target.value })} />
                      {desktopBridge?.chooseBrowserProfileDirectory && (
                        <StudioButton
                          className="studio-button desktop-path-picker-btn"
                          type="button"
                          disabled={saving || pickingField !== null}
                          onClick={() => void pickBrowserPath("profile")}
                        >
                          {pickingField === "profile"
                            ? <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                            : <FolderOpen size={14} aria-hidden="true" />}
                          <span>选择文件夹</span>
                        </StudioButton>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Switch aria-label="无头运行" checked={config.headless} onChange={(headless) => updateDraft({ headless })} />
                    <span>无头运行</span>
                    <span className="desktop-runtime-help" role="img" tabIndex={0} aria-label="无头运行说明"
                      data-tooltip="开启后，浏览器在后台运行，不显示窗口。Chrome 和 Edge 在无头模式下通常会返回 navigator.webdriver = true。保存配置后可重新检测。">
                      <CircleAlert size={14} aria-hidden="true" />
                    </span>
                  </div>
                </>
              )}
            </div>
          )}

          <div className="p-3 rounded-lg flex items-center justify-between gap-3 text-xs bg-[var(--surface-inset)] border border-[var(--line)]">
            <div>
              <strong className="text-[var(--fg)]">标签页隔离　</strong>
              <span className="text-[var(--muted)]">{current.tabIsolation}</span>
            </div>
          </div>
        </div>

        <div className="desktop-surface-card p-5 space-y-3 bg-[var(--surface-raised)]">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span
                className={`w-2.5 h-2.5 rounded-full ${
                  report?.status === "error"
                    ? "bg-[var(--danger)]"
                    : report?.status === "online"
                      ? "bg-[var(--success)]"
                      : "bg-[var(--warning)]"
                }`}
              />
              <strong className="text-xs">环境体检</strong>
            </div>
            <StudioButton className="studio-button !min-h-7 !px-2.5" disabled={probing} onClick={() => void handleProbe(current.id)}>
              {probing ? <Loader2 size={12} className="animate-spin" /> : null}
              <span>{probing ? "检测中..." : "重新检测"}</span>
            </StudioButton>
          </div>
          <p className="text-xs text-[var(--muted)]">检测使用已保存的配置。</p>
          {report?.status === "error" && <p className="text-xs text-[var(--danger)] break-words">检测结果：{report.error || "检测失败"}</p>}
          {reportRows.length > 0 && <dl className="space-y-2.5 text-xs">
            {reportRows.map(([label, value]) => (
              <div key={label} className="p-2.5 rounded-lg bg-[var(--surface)] border border-[var(--line)]">
                <dt className="flex items-center gap-1.5 text-[var(--muted-quiet)]">
                  {label}
                  {label === "navigator.webdriver" && (
                    <span className="desktop-runtime-help" role="img" tabIndex={0} aria-label="navigator.webdriver 说明"
                      data-tooltip="这是浏览器实际返回的值，受无头模式和启动方式影响。有窗口时也可能返回 true，请以当前配置的检测结果为准。">
                      <CircleAlert size={14} aria-hidden="true" />
                    </span>
                  )}
                </dt>
                <dd className="font-semibold tabular-nums mt-0.5 break-words">{value || "—"}</dd>
              </div>
            ))}
          </dl>}
          {(!report || report.status === "not-tested") && <p className="text-xs text-[var(--muted)]">尚未实测</p>}
        </div>
      </div>
    </section>
  );
}

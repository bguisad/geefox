import { useEffect, useRef, useState } from "react";
import { Switch } from "@arco-design/web-react";
import {
  Activity, Blocks, CalendarClock, Check, CheckCircle2, CircleAlert, Clock, Copy, Database, Download, ExternalLink, Eye,
  FilePlus2, FolderOpen, Globe, Link2, Loader2, Pause, Pencil, Play, RefreshCw, Search, Share2, ShieldAlert, Sparkles, Square, Trash2, Unplug, Upload, Wrench, X, XCircle,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { StudioPagination } from "@/components/ui/StudioPagination";
import { BrowserLogo } from "../BrowserLogos";
import { DesktopPageHeading } from "../DesktopPageHeading";
import { DesktopTableSkeleton } from "../components/DesktopLoading";
import { GeoIpAcceleratorCard } from "../GeoIpAcceleratorCard";
import { SETTINGS_SAVED_TITLE, type OperationNotice } from "../DesktopNotice";
import { formatDuration } from "../formatDuration";
import { useI18n } from "@/i18n";
import {
  DEFAULT_CLOAK_FINGERPRINT_CONFIG,
  DEFAULT_EXTENSION_CONFIG,
  EMPTY_TASK_STATS,
  TASK_STATUS_OPTIONS,
  isActiveTaskStatus,
  taskProgressText,
  type CloakFingerprintConfig,
  type CloakProbeFingerprint,
  type DesktopRuleRecord,
  type DesktopRuntimeProfile,
  type DesktopTaskAction,
  type DesktopTaskDetail,
  type DesktopTaskLiveState,
  type DesktopTaskPage,
  type DesktopTaskStats,
  type DesktopTaskStatus,
  type DesktopTaskStatusFilter,
  type DesktopTaskSummary,
  type ExtensionBridgeStatus,
  type ExtensionClientStatus,
  type ExtensionRuntimeConfig,
  type ExtensionUserProfileOption,
  type PendingTaskCheckpoint,
} from "../desktopTypes";

export function DesktopTaskStatusBadge({ task }: { task: DesktopTaskSummary }) {
  const { t } = useI18n();
  if ((task.status === "running" || task.status === "pausing") && task.activeCheckpoint) {
    return <span className="desktop-badge desktop-badge-warning desktop-badge-human"><ShieldAlert size={12} />{t("等待人工介入")}</span>;
  }
  switch (task.status) {
    case "completed":
      return <span className="desktop-badge desktop-badge-success"><Check size={12} />{t("已完成")}</span>;
    case "running":
      return <span className="desktop-badge desktop-badge-accent"><Loader2 size={12} className="animate-spin" />{t("运行中")}</span>;
    case "paused":
    case "pausing":
      return <span className="desktop-badge desktop-badge-warning"><Pause size={11} />{task.status === "paused" ? t("已暂停") : t("正在暂停")}</span>;
    case "queued":
      return <span className="desktop-badge desktop-badge-neutral"><Clock size={12} />{t("排队中")}</span>;
    case "stopped":
      return <span className="desktop-badge desktop-badge-neutral"><Square size={11} />{task.startedAt ? t("已停止") : t("已取消")}</span>;
    case "failed":
      return <span className="desktop-badge desktop-badge-danger"><XCircle size={12} />{t("执行失败")}</span>;
  }
}


export function TaskCenterView({
  result,
  query,
  status,
  onSearch,
  onStatusChange,
  onPage,
  onPageSizeChange,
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
  onPageSizeChange?: (pageSize: number) => void;
  loading: boolean;
  onOpenTaskDetail: (runId: string, options?: { focusCheckpoint?: boolean }) => void;
  onTaskAction: (task: DesktopTaskSummary, action: Exclude<DesktopTaskAction, "delete">) => void;
  onDeleteTask: (task: DesktopTaskSummary) => void;
  pendingAction: { runId: string; action: DesktopTaskAction } | null;
  onCreateTask: () => void;
}) {
  const { t, formatDateTime, translateRuntimeMessage } = useI18n();
  const { tasks, stats, page, pageSize, total, pendingCheckpoints } = result;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const tableScroll = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (tableScroll.current) tableScroll.current.scrollTop = 0;
  }, [page, query, status]);

  return (
    <section className="desktop-page-view desktop-task-view" aria-label={t("任务中心")}>
      <DesktopPageHeading title={t("任务中心")} description={t("查看任务排队、执行进度和采集结果。")} />
      <div className="desktop-kpi-grid">
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">{t("运行中任务")}</div>
            <div className="flex items-baseline gap-2 mt-0.5 whitespace-nowrap">
              <strong className="desktop-kpi-value text-[var(--accent-ink)]">{stats.running}</strong>
              {(stats.waitingHuman ?? 0) > 0 && <span className="text-xs font-semibold text-[var(--warning)]">{t("待人工 {count}", { count: stats.waitingHuman ?? 0 })}</span>}
              {(stats.paused ?? 0) > 0 && <span className="text-xs text-[var(--muted)]">{t("暂停 {count}", { count: stats.paused ?? 0 })}</span>}
            </div>
          </div>
          <span className="desktop-kpi-icon" data-tone="accent" aria-hidden="true">
            <Activity size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">{t("排队中")}</div>
            <div className="desktop-kpi-value">{stats.queued ?? 0}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="warning" aria-hidden="true">
            <Clock size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">{t("已完成任务")}</div>
            <div className="desktop-kpi-value text-[var(--success)]">{stats.completed}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="success" aria-hidden="true">
            <CheckCircle2 size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">{t("异常记录")}</div>
            <div className="desktop-kpi-value text-[var(--danger)]">{stats.failed}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="danger" aria-hidden="true">
            <XCircle size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">{t("累计采集记录")}</div>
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
                      <span>{t("等待人工介入 · {target}", { target: item.checkpoint.title || item.checkpoint.nodeLabel || t("人工操作") })}</span>
                    </div>
                    {item.checkpoint.instructions && (
                      <p className="desktop-human-banner-desc">{translateRuntimeMessage(item.checkpoint.instructions)}</p>
                    )}
                  </div>
                </div>
                <StudioButton
                  className="studio-button primary-button"
                  onClick={() => onOpenTaskDetail(item.runId, { focusCheckpoint: true })}
                >
                  <ShieldAlert size={13} /><span>{t("立即处理")}</span>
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
                placeholder={t("搜索任务 ID、流程名称或运行环境...")}
                aria-label={t("搜索任务")}
                maxLength={200}
                value={query}
                onChange={(e) => onSearch(e.target.value)}
              />
            </div>
            <StudioSelect aria-label={t("任务状态")} className="desktop-task-status-filter" value={status} onChange={onStatusChange}>
              {TASK_STATUS_OPTIONS.map(({ value, label }) => <StudioSelect.Option key={value} value={value}>{t(label)}</StudioSelect.Option>)}
            </StudioSelect>
          </div>
          <StudioButton className="studio-button primary-button" aria-haspopup="dialog" onClick={onCreateTask}>
            <Play size={14} aria-hidden="true" /><span>{t("发起任务")}</span>
          </StudioButton>
        </div>

        <div className="desktop-task-table-scroll" ref={tableScroll} tabIndex={0} role="region" aria-label={t("任务列表")} data-empty={tasks.length === 0}>
          <table className="desktop-task-table">
            <thead>
              <tr>
                <th>{t("状态")}</th>
                <th>{t("任务 ID / 流程名称")}</th>
                <th>{t("运行环境")}</th>
                <th>{t("执行进度")}</th>
                <th>{t("采集数据量")}</th>
                <th>{t("提交 / 耗时")}</th>
                <th className="text-right">{t("操作")}</th>
              </tr>
            </thead>
            <tbody>
              {loading && tasks.length === 0 ? (
                <DesktopTableSkeleton columns={7} rows={6} />
              ) : tasks.map((task) => {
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
                          <span className="desktop-badge desktop-badge-schedule" title={task.scheduleName || t("由计划任务自动触发")}>
                            <CalendarClock size={10} />
                            <span>{t("计划")}{task.scheduleName ? ` · ${task.scheduleName}` : ""}</span>
                          </span>
                        )}
                        {task.proxyName && (
                          <span className="desktop-badge desktop-badge-neutral" title={t("本次代理策略：{name}", { name: translateRuntimeMessage(task.proxyName) })}>
                            <Globe size={10} />
                            <span>{translateRuntimeMessage(task.proxyName)}</span>
                          </span>
                        )}
                      </div>
                    </td>
                    <td>
                      <span className="desktop-badge desktop-badge-neutral">{translateRuntimeMessage(task.runtimeName)}</span>
                    </td>
                    <td className={task.status === "failed" ? "text-[var(--danger)]" : undefined}>
                      {task.activeCheckpoint || (task.status === "queued" && task.queuePosition) || task.status === "pausing" || task.status === "paused"
                        ? taskProgressText(task, t)
                        : translateRuntimeMessage(task.progressText)}
                      {task.status === "failed" && task.errorMessage && (
                        <div className="desktop-task-error" data-tooltip={translateRuntimeMessage(task.errorMessage)}>{translateRuntimeMessage(task.errorMessage)}</div>
                      )}
                    </td>
                    <td className="tabular-nums font-semibold">{t("{count} 条", { count: task.totalRows })}</td>
                    <td className="tabular-nums text-[var(--muted)]">
                      <div>{submissionTime ? formatDateTime(submissionTime) : "—"}</div>
                      <div className="text-[11px]">{task.startedAt && !active ? formatDuration(task.durationMs) : "—"}</div>
                    </td>
                    <td className="text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="inline-flex items-center justify-end gap-1">
                        {waitingHuman && (
                          <StudioButton
                            className="studio-icon-button desktop-action-human"
                            title={t("人工介入")}
                            aria-label={t("人工介入 {name}", { name: task.ruleName })}
                            onClick={() => onOpenTaskDetail(task.runId, { focusCheckpoint: true })}
                          >
                            <ShieldAlert size={14} />
                          </StudioButton>
                        )}
                        {(task.status === "running" || paused) && (
                          <StudioButton
                            className="studio-icon-button"
                            title={paused ? t("继续运行") : t("暂停运行")}
                            aria-label={paused ? t("继续运行 {name}", { name: task.ruleName }) : t("暂停运行 {name}", { name: task.ruleName })}
                            disabled={pendingAction !== null}
                            onClick={() => onTaskAction(task, paused ? "resume" : "pause")}
                          >
                            {busy(paused ? "resume" : "pause") ? <Loader2 size={14} className="animate-spin" /> : paused ? <Play size={14} /> : <Pause size={14} />}
                          </StudioButton>
                        )}
                        {active && (
                          <StudioButton
                            className="studio-icon-button desktop-action-danger"
                            title={task.status === "queued" ? t("取消排队") : t("中断运行")}
                            aria-label={task.status === "queued" ? t("取消排队 {name}", { name: task.ruleName }) : t("中断运行 {name}", { name: task.ruleName })}
                            disabled={pendingAction !== null}
                            onClick={() => onTaskAction(task, "stop")}
                          >
                            {busy("stop") ? <Loader2 size={14} className="animate-spin" /> : <Square size={14} />}
                          </StudioButton>
                        )}
                        <StudioButton
                          className="studio-icon-button desktop-action-accent"
                          title={t("查看详情")}
                          aria-label={t("查看详情 {name}", { name: task.ruleName })}
                          onClick={() => onOpenTaskDetail(task.runId)}
                        >
                          <Eye size={14} />
                        </StudioButton>
                        {!active && (
                          <StudioButton
                            className="studio-icon-button desktop-action-danger"
                            title={t("删除任务")}
                            aria-label={t("删除任务 {name}", { name: task.ruleName })}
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
          {!loading && tasks.length === 0 && <p className="desktop-task-empty" role="status">
            {query.trim() || status !== "all" ? t("没有匹配的任务") : t("暂无任务，选择流程即可发起任务。")}
          </p>}
        </div>
        <StudioPagination
          as="footer"
          className="desktop-pagination"
          ariaLabel={t("任务分页")}
          page={page}
          totalPages={pages}
          totalItems={total}
          itemUnit={t("条任务")}
          pageSize={pageSize}
          pageSizeOptions={[10, 20, 50, 100]}
          onPageSizeChange={onPageSizeChange}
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

function runtimeShortName(kind: string, translate: (key: string) => string): string {
  if (kind === "local-edge") return "Edge";
  if (kind === "local-chrome") return "Chrome";
  if (kind === "cloakbrowser") return "CloakBrowser";
  if (kind === "extension-bridge") return translate("GeeFox 插件");
  return translate("浏览器");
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


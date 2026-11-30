import { useEffect, useState } from "react";
import { Switch } from "@arco-design/web-react";
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  Loader2,
  PauseCircle,
  Pencil,
  Play,
  Plus,
  Repeat,
  Search,
  Timer,
  Trash2,
  XCircle,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { StudioPagination } from "@/components/ui/StudioPagination";
import { DesktopPageHeading } from "./DesktopPageHeading";
import type { DesktopCloseBehavior } from "./desktopPreferences";
import {
  SCHEDULE_MODE_LABELS,
  formatCountdown,
  formatScheduleDateTime,
  type DesktopScheduleRecord,
  type DesktopScheduleStats,
  type MissedScheduleAlert,
  type ScheduleStatus,
} from "./scheduleTypes";

type ScheduleStatusFilter = "all" | ScheduleStatus;

const SCHEDULE_PAGE_SIZE = 20;

const STATUS_OPTIONS: ReadonlyArray<{ value: ScheduleStatusFilter; label: string }> = [
  { value: "all", label: "全部状态" },
  { value: "active", label: "生效中" },
  { value: "paused", label: "已暂停" },
  { value: "completed", label: "已完成" },
  { value: "missed", label: "已错过" },
];

function ScheduleStatusTag({ status }: { status: ScheduleStatus }) {
  switch (status) {
    case "active":
      return <span className="desktop-badge desktop-badge-success"><Clock size={11} />生效中</span>;
    case "paused":
      return <span className="desktop-badge desktop-badge-neutral">已暂停</span>;
    case "completed":
      return <span className="desktop-badge desktop-badge-accent"><CheckCircle2 size={11} />已完成</span>;
    case "missed":
      return <span className="desktop-badge desktop-badge-warning"><AlertTriangle size={11} />已错过</span>;
  }
}

export function ScheduleManagerView({
  schedules,
  stats,
  missedSchedules,
  loading,
  closeBehavior,
  pendingActionId,
  missedActionBusy,
  onCreateSchedule,
  onEditSchedule,
  onToggleEnabled,
  onRunNow,
  onDeleteSchedule,
  onRunMissedSchedules,
  onDismissMissedSchedules,
  onOpenTaskDetail,
  onOpenGeneralSettings,
  onOpenScheduleSettings,
}: {
  schedules: DesktopScheduleRecord[];
  stats: DesktopScheduleStats;
  missedSchedules: MissedScheduleAlert[];
  loading: boolean;
  closeBehavior: DesktopCloseBehavior;
  pendingActionId: string | null;
  missedActionBusy?: boolean;
  onCreateSchedule: () => void;
  onEditSchedule: (schedule: DesktopScheduleRecord) => void;
  onToggleEnabled: (schedule: DesktopScheduleRecord, enabled: boolean) => void;
  onRunNow: (schedule: DesktopScheduleRecord) => void;
  onDeleteSchedule: (schedule: DesktopScheduleRecord) => void;
  onRunMissedSchedules: (scheduleIds?: string[]) => void;
  onDismissMissedSchedules: (scheduleIds?: string[]) => void;
  onOpenTaskDetail: (runId: string) => void;
  onOpenGeneralSettings: () => void;
  onOpenScheduleSettings: () => void;
}) {
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<ScheduleStatusFilter>("all");
  const [page, setPage] = useState(1);
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    setPage(1);
  }, [query, statusFilter]);

  const q = query.trim().toLowerCase();
  const filtered = schedules.filter((sch) => {
    if (statusFilter !== "all" && sch.status !== statusFilter) return false;
    if (!q) return true;
    return (
      sch.name.toLowerCase().includes(q)
      || sch.ruleName.toLowerCase().includes(q)
      || sch.summary.toLowerCase().includes(q)
      || sch.id.toLowerCase().includes(q)
    );
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / SCHEDULE_PAGE_SIZE));
  const visiblePage = Math.min(page, totalPages);
  const visibleSchedules = filtered.slice((visiblePage - 1) * SCHEDULE_PAGE_SIZE, visiblePage * SCHEDULE_PAGE_SIZE);

  const nextSchedule = schedules.find((s) => s.enabled && s.status === "active" && s.nextRunAt) ?? null;

  return (
    <section className="desktop-page-view desktop-schedule-view" aria-label="计划任务">
      <DesktopPageHeading
        title="计划任务"
        description="将采集流程按单次定时、固定间隔、日期时段窗口或 Cron 表达式自动周期下发。"
      />

      <div className="desktop-kpi-grid desktop-schedule-kpi-grid">
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">生效中计划</div>
            <div className="desktop-kpi-value text-[var(--accent-ink)]">{stats.active}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="accent" aria-hidden="true">
            <CalendarClock size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">已暂停 / 已结束</div>
            <div className="desktop-kpi-value">{stats.paused + stats.completed + stats.missed}</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="neutral" aria-hidden="true">
            <PauseCircle size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">累计自动下发</div>
            <div className="desktop-kpi-value text-[var(--success)]">{stats.totalRuns} 次</div>
          </div>
          <span className="desktop-kpi-icon" data-tone="success" aria-hidden="true">
            <Repeat size={18} />
          </span>
        </div>
        <div className="desktop-surface-card desktop-kpi-card">
          <div className="desktop-kpi-body">
            <div className="desktop-kpi-label">最近一次触发</div>
            <div className="desktop-kpi-value text-base truncate" title={nextSchedule ? nextSchedule.name : undefined}>
              {nextSchedule?.nextRunAt ? formatCountdown(nextSchedule.nextRunAt, nowMs) : "暂无待触发计划"}
            </div>
            {nextSchedule?.nextRunAt && (
              <div className="text-[11px] text-[var(--muted)] truncate mt-0.5">
                {nextSchedule.name} · {formatScheduleDateTime(nextSchedule.nextRunAt)}
              </div>
            )}
          </div>
          <span className="desktop-kpi-icon" data-tone="warning" aria-hidden="true">
            <Timer size={18} />
          </span>
        </div>
      </div>

      {missedSchedules.length > 0 && (
        <div className="desktop-schedule-missed-alert" role="region" aria-label="离线错过计划提醒">
          <div className="desktop-schedule-missed-head">
            <div className="flex items-center gap-2 min-w-0">
              <AlertTriangle size={15} className="shrink-0 text-[var(--warning)]" />
              <span className="text-xs font-semibold">
                离线或休眠期间有 {missedSchedules.length} 个计划任务错过触发，是否立即补跑 1 次？
              </span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <StudioButton className="studio-button" disabled={missedActionBusy} onClick={onOpenScheduleSettings}>
                调度设置
              </StudioButton>
              <StudioButton className="studio-button" disabled={missedActionBusy} onClick={() => onDismissMissedSchedules()}>
                全部忽略
              </StudioButton>
              <StudioButton
                className="studio-button primary-button"
                disabled={missedActionBusy}
                onClick={() => onRunMissedSchedules()}
              >
                {missedActionBusy ? "处理中…" : "全部补跑"}
              </StudioButton>
            </div>
          </div>
          <div className="desktop-schedule-missed-list">
            {missedSchedules.map((item) => (
              <div key={item.scheduleId} className="desktop-schedule-missed-item">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <strong className="text-xs truncate">{item.scheduleName}</strong>
                    {item.reason === "sleep_wake" && <span className="desktop-badge desktop-badge-neutral">休眠唤醒</span>}
                    {item.missedCount > 1 && (
                      <span className="desktop-badge desktop-badge-warning">错过 {item.missedCount} 次</span>
                    )}
                  </div>
                  <div className="text-[11px] text-[var(--muted)] truncate">
                    {item.ruleName} · 应触发：{formatScheduleDateTime(item.scheduledAt)}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <StudioButton
                    className="studio-button"
                    disabled={missedActionBusy}
                    onClick={() => onDismissMissedSchedules([item.scheduleId])}
                  >
                    忽略
                  </StudioButton>
                  <StudioButton
                    className="studio-button"
                    disabled={missedActionBusy}
                    onClick={() => onRunMissedSchedules([item.scheduleId])}
                  >
                    补跑 1 次
                  </StudioButton>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {stats.active > 0 && closeBehavior === "quit" && (
        <div className="desktop-schedule-tray-alert" role="status">
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle size={15} className="shrink-0 text-[var(--warning)]" />
            <span className="text-xs">
              当前退出默认行为为「退出程序」，关闭主窗口后计划任务将停止计时；建议改为「最小化程序」保持后台托盘运行。
            </span>
          </div>
          <StudioButton className="studio-button shrink-0" onClick={onOpenGeneralSettings}>
            前往设置
          </StudioButton>
        </div>
      )}

      <div className="desktop-surface-card desktop-task-panel" aria-busy={loading}>
        <div className="desktop-panel-toolbar">
          <div className="desktop-task-filters">
            <div className="desktop-search-box desktop-task-search">
              <Search size={14} />
              <input
                type="text"
                placeholder="搜索计划名称、关联流程或触发规则..."
                aria-label="搜索计划任务"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <StudioSelect
              aria-label="计划状态"
              className="desktop-task-status-filter"
              value={statusFilter}
              onChange={(val: ScheduleStatusFilter) => setStatusFilter(val)}
            >
              {STATUS_OPTIONS.map((opt) => (
                <StudioSelect.Option key={opt.value} value={opt.value}>{opt.label}</StudioSelect.Option>
              ))}
            </StudioSelect>
          </div>
          <StudioButton className="studio-button primary-button" aria-haspopup="dialog" onClick={onCreateSchedule}>
            <Plus size={14} aria-hidden="true" /><span>新建计划任务</span>
          </StudioButton>
        </div>

        <div className="desktop-task-table-scroll" tabIndex={0} role="region" aria-label="计划任务列表" data-empty={filtered.length === 0}>
          <table className="desktop-task-table desktop-schedule-table">
            <thead>
              <tr>
                <th>启用</th>
                <th>计划名称 / 关联流程</th>
                <th>触发规则</th>
                <th>下次触发</th>
                <th>最近执行结果</th>
                <th>统计</th>
                <th className="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {visibleSchedules.map((sch) => {
                const busy = pendingActionId === sch.id;
                const toggleDisabled = busy || (sch.status === "completed" && !sch.enabled && sch.mode === "once");
                return (
                  <tr key={sch.id} onClick={() => onEditSchedule(sch)}>
                    <td onClick={(e) => e.stopPropagation()}>
                      <div className="flex items-center gap-2">
                        <Switch
                          size="small"
                          checked={sch.enabled}
                          disabled={toggleDisabled}
                          aria-label={`启用计划 ${sch.name}`}
                          onChange={(checked) => onToggleEnabled(sch, checked)}
                        />
                        <ScheduleStatusTag status={sch.status} />
                      </div>
                    </td>
                    <td>
                      <div className="desktop-task-title" title={sch.name}>{sch.name}</div>
                      <div className="text-[11px] text-[var(--muted)] mt-0.5 flex items-center gap-1.5 flex-wrap">
                        <span>{sch.ruleName}</span>
                        <span>·</span>
                        <span>{sch.runtimeName || "默认环境"}</span>
                        {sch.proxyMode && sch.proxyMode !== "inherit" && (
                          <span className="desktop-badge desktop-badge-neutral">
                            {sch.proxyName || sch.proxyMode}
                          </span>
                        )}
                        {sch.createdBy === "agent" && (
                          <span className="desktop-badge desktop-badge-accent">Agent 创建</span>
                        )}
                      </div>
                    </td>
                    <td>
                      <div className="font-medium text-[var(--fg)]">{sch.summary}</div>
                      <div className="text-[11px] text-[var(--muted)] mt-0.5">
                        {SCHEDULE_MODE_LABELS[sch.mode]} · {sch.overlapPolicy === "queue" ? "重叠时排队" : "重叠时跳过本次"}
                      </div>
                    </td>
                    <td className="tabular-nums">
                      {sch.nextRunAt ? (
                        <>
                          <div className="font-medium">{formatScheduleDateTime(sch.nextRunAt)}</div>
                          <div className="text-[11px] text-[var(--accent-ink)]">{formatCountdown(sch.nextRunAt, nowMs)}</div>
                        </>
                      ) : (
                        <span className="text-[var(--muted)]">—</span>
                      )}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {sch.lastTriggerStatus === "skipped_overlap" ? (
                        <span className="desktop-badge desktop-badge-warning" title={sch.lastError || undefined}>
                          跳过本次（上次未结束）
                        </span>
                      ) : sch.lastTriggerStatus === "error" ? (
                        <span className="desktop-badge desktop-badge-danger" title={sch.lastError || undefined}>
                          <XCircle size={11} />触发失败
                        </span>
                      ) : sch.lastTriggerStatus === "missed" ? (
                        <span className="desktop-badge desktop-badge-warning" title={sch.lastError || undefined}>
                          已错过触发
                        </span>
                      ) : sch.lastRunId ? (
                        <button
                          type="button"
                          className="desktop-schedule-run-link"
                          onClick={() => onOpenTaskDetail(sch.lastRunId!)}
                        >
                          <span className={`desktop-badge ${
                            sch.lastRunStatus === "completed" ? "desktop-badge-success"
                              : sch.lastRunStatus === "failed" ? "desktop-badge-danger"
                                : "desktop-badge-accent"
                          }`}>
                            {sch.lastRunStatus === "completed" ? `已完成 · ${sch.lastRunRows ?? 0} 条`
                              : sch.lastRunStatus === "failed" ? "执行失败"
                                : sch.lastRunStatus || "已下发"}
                          </span>
                        </button>
                      ) : (
                        <span className="text-[var(--muted)]">尚未触发</span>
                      )}
                    </td>
                    <td className="tabular-nums text-[var(--muted)]">
                      <div>已触发 {sch.runCount} 次</div>
                      {sch.skipCount > 0 && <div className="text-[11px]">跳过 {sch.skipCount} 次</div>}
                    </td>
                    <td className="text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="inline-flex items-center justify-end gap-1">
                        <StudioButton
                          className="studio-icon-button desktop-action-accent"
                          title="立即执行"
                          aria-label={`立即执行 ${sch.name}`}
                          disabled={busy}
                          onClick={() => onRunNow(sch)}
                        >
                          {busy ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
                        </StudioButton>
                        <StudioButton
                          className="studio-icon-button"
                          title="编辑计划"
                          aria-label={`编辑计划 ${sch.name}`}
                          disabled={busy}
                          onClick={() => onEditSchedule(sch)}
                        >
                          <Pencil size={14} />
                        </StudioButton>
                        <StudioButton
                          className="studio-icon-button desktop-action-danger"
                          title="删除计划"
                          aria-label={`删除计划 ${sch.name}`}
                          disabled={busy}
                          onClick={() => onDeleteSchedule(sch)}
                        >
                          <Trash2 size={14} />
                        </StudioButton>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          {filtered.length === 0 && (
            <div className="desktop-task-empty">
              <div className="grid justify-items-center gap-2">
                <CalendarClock size={26} className="text-[var(--muted-quiet)]" />
                <p className="m-0">
                  {loading ? "正在加载计划任务…"
                    : schedules.length ? "没有匹配的计划任务。"
                      : "暂无计划任务，点击右上角「新建计划任务」即可设置定时自动运行。"}
                </p>
                {!loading && !schedules.length && (
                  <StudioButton className="studio-button primary-button" onClick={onCreateSchedule}>
                    <Plus size={14} /><span>新建计划任务</span>
                  </StudioButton>
                )}
              </div>
            </div>
          )}
        </div>
        {totalPages > 1 && (
          <StudioPagination
            as="footer"
            className="desktop-pagination"
            ariaLabel="计划任务分页"
            page={visiblePage}
            totalPages={totalPages}
            totalItems={filtered.length}
            itemUnit="条计划"
            onPageChange={setPage}
          />
        )}
      </div>
    </section>
  );
}

import { useEffect, useMemo, useRef, useState } from "react";
import { Input, Modal } from "@arco-design/web-react";
import {
  Blocks, CalendarClock, CheckCircle2, Clock, Copy, Download, FilePlus2, FolderKanban, Globe,
  History, LayoutGrid, List, Loader2, Pause, Pencil, Play, Search, Share2, Sparkles, Tag, Trash2, Upload, X, XCircle,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioPagination } from "@/components/ui/StudioPagination";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { DesktopRuleThumbnail } from "../DesktopRuleThumbnail";
import { DesktopPageHeading } from "../DesktopPageHeading";
import type { OperationNotice } from "../DesktopNotice";
import { formatScheduleTimeShort } from "../scheduleTypes";
import { useI18n } from "@/i18n";
import { readPreference, savePreference } from "@/engine/appearance";
import type { DesktopRuleRecord } from "../desktopTypes";
import { DesktopTopProgressBar } from "../components/DesktopLoading";
import { RuleVersionsModal } from "../components/RuleVersionsModal";

type RuleHealthFilter = "all" | "healthy" | "failed" | "zero_yield" | "running" | "idle";
type RuleViewMode = "grid" | "table";

function parseTagInput(text: string): string[] {
  return Array.from(new Set(text.split(/[,，]/).map((s) => s.trim()).filter(Boolean)));
}

function getRuleHealth(rule: DesktopRuleRecord): Exclude<RuleHealthFilter, "all"> {
  if (rule.lastRunStatus === "running" || rule.lastRunStatus === "queued" || rule.lastRunStatus === "pausing" || rule.lastRunStatus === "paused") {
    return "running";
  }
  if (rule.lastRunStatus === "failed") return "failed";
  if (rule.lastRunStatus === "completed") return rule.lastRunRows === 0 ? "zero_yield" : "healthy";
  return "idle";
}

export function RulesManagerView({
  rules,
  refreshing = false,
  activeAgentWorkflowIds,
  onEditRule,
  onRunRule,
  onScheduleRule,
  onCreateRule,
  onImportRule,
  onDuplicateRule,
  onShareRule,
  onDeleteRule,
  onOpenNodeManager,
  onExportRule,
  onBatchRun,
  onBatchExport,
  onBatchMeta,
  onBatchDelete,
  onRuleUpdated,
  onNotice,
}: {
  rules: DesktopRuleRecord[];
  refreshing?: boolean;
  activeAgentWorkflowIds?: Readonly<Record<string, boolean>>;
  onEditRule: (rule: DesktopRuleRecord) => void;
  onRunRule: (rule: DesktopRuleRecord) => void;
  onScheduleRule: (rule: DesktopRuleRecord) => void;
  onCreateRule: () => void;
  onImportRule: (file: File) => void;
  onDuplicateRule: (rule: DesktopRuleRecord) => void;
  onShareRule: (rule: DesktopRuleRecord) => void;
  onDeleteRule: (rule: DesktopRuleRecord) => void;
  onOpenNodeManager: () => void;
  onExportRule?: (rule: DesktopRuleRecord) => Promise<void> | void;
  onBatchRun?: (ruleIds: string[]) => Promise<void> | void;
  onBatchExport?: (ruleIds: string[]) => Promise<void> | void;
  onBatchMeta?: (payload: { ruleIds: string[]; groupName?: string; addTags?: string[]; setTags?: string[] }) => Promise<void>;
  onBatchDelete?: (ruleIds: string[]) => Promise<void>;
  onRuleUpdated?: (rule: DesktopRuleRecord) => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t, formatTime, translateRuntimeMessage } = useI18n();
  const [query, setQuery] = useState("");
  const [groupFilter, setGroupFilter] = useState<string>("__all__");
  const [tagFilter, setTagFilter] = useState<string>("__all__");
  const [healthFilter, setHealthFilter] = useState<RuleHealthFilter>("all");
  const [viewMode, setViewMode] = useState<RuleViewMode>(() =>
    readPreference("desktop.rules-view-mode") === "table" ? "table" : "grid",
  );
  const [page, setPage] = useState(1);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [versionRule, setVersionRule] = useState<DesktopRuleRecord | null>(null);
  const [batchMetaOpen, setBatchMetaOpen] = useState(false);
  const [batchGroup, setBatchGroup] = useState("");
  const [batchApplyGroup, setBatchApplyGroup] = useState(true);
  const [batchTagsText, setBatchTagsText] = useState("");
  const [batchTagMode, setBatchTagMode] = useState<"add" | "replace">("add");
  const [batchDeleteConfirm, setBatchDeleteConfirm] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const rulesScroll = useRef<HTMLDivElement>(null);
  const selectAllRef = useRef<HTMLInputElement>(null);

  const changeViewMode = (mode: RuleViewMode) => {
    setViewMode(mode);
    savePreference("desktop.rules-view-mode", mode);
  };

  const groups = useMemo(() => {
    const set = new Set<string>();
    for (const r of rules) if (r.groupName?.trim()) set.add(r.groupName.trim());
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [rules]);

  const allTags = useMemo(() => {
    const set = new Set<string>();
    for (const r of rules) for (const tag of r.tags ?? []) if (tag.trim()) set.add(tag.trim());
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [rules]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return rules.filter((rule) => {
      if (groupFilter === "__ungrouped__" && rule.groupName?.trim()) return false;
      if (groupFilter !== "__all__" && groupFilter !== "__ungrouped__" && (rule.groupName || "").trim() !== groupFilter) return false;
      if (tagFilter !== "__all__" && !(rule.tags ?? []).includes(tagFilter)) return false;
      if (healthFilter !== "all" && getRuleHealth(rule) !== healthFilter) return false;
      if (!q) return true;
      return (
        rule.name.toLowerCase().includes(q)
        || rule.targetDomain.toLowerCase().includes(q)
        || (rule.groupName || "").toLowerCase().includes(q)
        || (rule.tags ?? []).some((tag) => tag.toLowerCase().includes(q))
      );
    });
  }, [rules, query, groupFilter, tagFilter, healthFilter]);

  const pageSize = viewMode === "table" ? 24 : 12;
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const visiblePage = Math.min(page, pages);
  const visibleRules = filtered.slice((visiblePage - 1) * pageSize, visiblePage * pageSize);

  useEffect(() => {
    if (rulesScroll.current) rulesScroll.current.scrollTop = 0;
  }, [visiblePage, query, groupFilter, tagFilter, healthFilter, viewMode]);

  useEffect(() => {
    // Prune stale selections when rules are deleted or reloaded.
    const existing = new Set(rules.map((r) => r.id));
    setSelectedIds((prev) => {
      let changed = false;
      const next = new Set<string>();
      for (const id of prev) {
        if (existing.has(id)) next.add(id);
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [rules]);

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allFilteredSelected = filtered.length > 0 && filtered.every((r) => selectedIds.has(r.id));
  const someFilteredSelected = filtered.some((r) => selectedIds.has(r.id));
  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someFilteredSelected && !allFilteredSelected;
    }
  }, [someFilteredSelected, allFilteredSelected, viewMode]);
  const toggleSelectAllFiltered = () => {
    if (allFilteredSelected) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(filtered.map((r) => r.id)));
    }
  };

  const hasFilters = Boolean(query.trim() || groupFilter !== "__all__" || tagFilter !== "__all__" || healthFilter !== "all");
  const clearFilters = () => {
    setQuery("");
    setGroupFilter("__all__");
    setTagFilter("__all__");
    setHealthFilter("all");
    setPage(1);
  };

  const exportRuleJson = (rule: DesktopRuleRecord) => {
    if (onExportRule) {
      void onExportRule(rule);
      return;
    }
    if (!rule.workflow) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(rule.workflow, null, 2)], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${rule.id}.gflow.json`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    onNotice({ state: "success", title: t("已发起「{name}」的导出。", { name: rule.name }) });
  };

  const renderStatusBadge = (rule: DesktopRuleRecord) => {
    if (rule.lastRunStatus === "completed") {
      if (rule.lastRunRows === 0) {
        return (
          <span className="desktop-badge desktop-badge-warning">
            <Clock size={11} />
            <span>{t("零产出")}</span>
          </span>
        );
      }
      return (
        <span className="desktop-badge desktop-badge-success">
          <CheckCircle2 size={11} />
          <span>{t("{count} 条", { count: rule.lastRunRows })}</span>
        </span>
      );
    }
    if (rule.lastRunStatus === "pausing" || rule.lastRunStatus === "paused") {
      return (
        <span className="desktop-badge desktop-badge-warning">
          <Pause size={11} />
          {rule.lastRunStatus === "paused" ? t("已暂停") : t("正在暂停")}
        </span>
      );
    }
    if (rule.lastRunStatus === "running") {
      return (
        <span className="desktop-badge desktop-badge-accent">
          <Loader2 size={11} className="animate-spin" />
          <span>{t("运行中")}</span>
        </span>
      );
    }
    if (rule.lastRunStatus === "queued") {
      return <span className="desktop-badge desktop-badge-neutral"><Clock size={11} />{t("排队中")}</span>;
    }
    if (rule.lastRunStatus === "stopped") {
      return <span className="desktop-badge desktop-badge-neutral">{t("已停止")}</span>;
    }
    if (rule.lastRunStatus === "failed") {
      return (
        <span className="desktop-badge desktop-badge-danger">
          <XCircle size={11} />
          <span>{t("上次异常")}</span>
        </span>
      );
    }
    return <span className="desktop-badge desktop-badge-neutral">{t("待运行")}</span>;
  };

  const handleConfirmBatchMeta = async () => {
    if (!onBatchMeta || selectedIds.size === 0) return;
    setBatchBusy(true);
    try {
      const tags = parseTagInput(batchTagsText);
      await onBatchMeta({
        ruleIds: Array.from(selectedIds),
        ...(batchApplyGroup ? { groupName: batchGroup.trim() } : {}),
        ...(batchTagMode === "replace" ? { setTags: tags } : tags.length ? { addTags: tags } : {}),
      });
      setBatchMetaOpen(false);
      setBatchTagsText("");
      setBatchGroup("");
    } finally {
      setBatchBusy(false);
    }
  };

  const handleConfirmBatchDelete = async () => {
    if (!onBatchDelete || selectedIds.size === 0) return;
    setBatchBusy(true);
    try {
      await onBatchDelete(Array.from(selectedIds));
      setSelectedIds(new Set());
      setBatchDeleteConfirm(false);
    } finally {
      setBatchBusy(false);
    }
  };

  const selectedArray = Array.from(selectedIds);

  return (
    <section className="desktop-page-view desktop-rules-view" aria-label={t("流程管理")}>
      <DesktopPageHeading title={t("流程管理")} description={t("新建、分组、筛选和批量管理采集流程，支持版本快照与一键回滚。")} />
      <div className="desktop-surface-card desktop-rules-panel" aria-busy={refreshing}>
        <DesktopTopProgressBar active={refreshing} />
        <div className="desktop-panel-toolbar desktop-rules-toolbar">
          <div className="desktop-rules-filters">
            <div className="desktop-search-box desktop-rules-search">
              <Search size={14} className="shrink-0" />
              <input
                type="text"
                placeholder={t("搜索名称、域名、分组或标签...")}
                aria-label={t("搜索流程")}
                value={query}
                onChange={(e) => { setQuery(e.target.value); setPage(1); }}
              />
              {query && (
                <button
                  type="button"
                  className="desktop-search-clear"
                  aria-label={t("清除搜索")}
                  onClick={() => { setQuery(""); setPage(1); }}
                >
                  <X size={13} />
                </button>
              )}
            </div>
            <StudioSelect
              className="desktop-data-filter-select"
              aria-label={t("按分组筛选")}
              value={groupFilter}
              onChange={(v) => { setGroupFilter(v); setPage(1); }}
            >
              <StudioSelect.Option value="__all__">{t("全部分组")}</StudioSelect.Option>
              <StudioSelect.Option value="__ungrouped__">{t("未分组")}</StudioSelect.Option>
              {groups.map((g) => <StudioSelect.Option key={g} value={g}>{g}</StudioSelect.Option>)}
            </StudioSelect>
            {allTags.length > 0 && (
              <StudioSelect
                className="desktop-data-filter-select"
                aria-label={t("按标签筛选")}
                value={tagFilter}
                onChange={(v) => { setTagFilter(v); setPage(1); }}
              >
                <StudioSelect.Option value="__all__">{t("全部标签")}</StudioSelect.Option>
                {allTags.map((tag) => <StudioSelect.Option key={tag} value={tag}>{tag}</StudioSelect.Option>)}
              </StudioSelect>
            )}
            <StudioSelect
              className="desktop-data-filter-select"
              aria-label={t("按健康状态筛选")}
              value={healthFilter}
              onChange={(v) => { setHealthFilter(v as RuleHealthFilter); setPage(1); }}
            >
              <StudioSelect.Option value="all">{t("全部状态")}</StudioSelect.Option>
              <StudioSelect.Option value="healthy">{t("正常产出")}</StudioSelect.Option>
              <StudioSelect.Option value="failed">{t("上次异常")}</StudioSelect.Option>
              <StudioSelect.Option value="zero_yield">{t("零产出")}</StudioSelect.Option>
              <StudioSelect.Option value="running">{t("运行 / 排队中")}</StudioSelect.Option>
              <StudioSelect.Option value="idle">{t("待运行")}</StudioSelect.Option>
            </StudioSelect>
            {hasFilters && (
              <StudioButton className="studio-button" onClick={clearFilters}>
                <span>{t("重置")}</span>
              </StudioButton>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap shrink-0">
            <div className="desktop-data-view-toggle desktop-rules-view-toggle" role="group" aria-label={t("视图模式")}>
              <button
                type="button"
                className={viewMode === "grid" ? "is-active" : ""}
                aria-pressed={viewMode === "grid"}
                aria-label={t("卡片视图")}
                data-tooltip={t("卡片视图")}
                onClick={() => changeViewMode("grid")}
              >
                <LayoutGrid size={14} />
              </button>
              <button
                type="button"
                className={viewMode === "table" ? "is-active" : ""}
                aria-pressed={viewMode === "table"}
                aria-label={t("列表视图")}
                data-tooltip={t("列表视图")}
                onClick={() => changeViewMode("table")}
              >
                <List size={14} />
              </button>
            </div>
            <StudioButton className="studio-button" onClick={onOpenNodeManager}>
              <Blocks size={14} />
              <span>{t("节点管理器")}</span>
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
              <span>{t("导入流程")}</span>
            </StudioButton>
            <StudioButton className="studio-button primary-button" onClick={onCreateRule}>
              <FilePlus2 size={15} />
              <span>{t("新建流程")}</span>
            </StudioButton>
          </div>
        </div>

        {selectedIds.size > 0 && (
          <div className="desktop-rules-batch-bar" role="region" aria-label={t("批量操作")}>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="desktop-batch-count-pill tabular-nums">{t("已选 {count} 项", { count: selectedIds.size })}</span>
              <StudioButton className="studio-button desktop-clear-selection-btn" onClick={toggleSelectAllFiltered}>
                <span>{allFilteredSelected ? t("取消全选") : t("全选当前筛选 ({count})", { count: filtered.length })}</span>
              </StudioButton>
              <StudioButton className="studio-button desktop-clear-selection-btn" onClick={() => setSelectedIds(new Set())}>
                <X size={13} />
                <span>{t("清空选择")}</span>
              </StudioButton>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              {onBatchMeta && (
                <StudioButton className="studio-button" onClick={() => { setBatchGroup(""); setBatchTagsText(""); setBatchApplyGroup(true); setBatchTagMode("add"); setBatchMetaOpen(true); }}>
                  <FolderKanban size={13} />
                  <span>{t("设置分组/标签")}</span>
                </StudioButton>
              )}
              {onBatchRun && (
                <StudioButton className="studio-button" onClick={() => void onBatchRun(selectedArray)}>
                  <Play size={13} />
                  <span>{t("批量运行")}</span>
                </StudioButton>
              )}
              {onBatchExport && (
                <StudioButton className="studio-button" onClick={() => void onBatchExport(selectedArray)}>
                  <Download size={13} />
                  <span>{t("批量导出")}</span>
                </StudioButton>
              )}
              {onBatchDelete && (
                <StudioButton className="studio-button desktop-action-danger-btn" onClick={() => setBatchDeleteConfirm(true)}>
                  <Trash2 size={13} />
                  <span>{t("批量删除")}</span>
                </StudioButton>
              )}
            </div>
          </div>
        )}

        {viewMode === "grid" ? (
          <div
            className="desktop-rules-grid"
            data-selecting={selectedIds.size > 0 ? "true" : undefined}
            ref={rulesScroll}
            tabIndex={0}
            role="region"
            aria-label={t("流程列表")}
          >
            {visibleRules.length === 0 && (
              <p className="desktop-rules-empty" role="status">
                {rules.length ? t("没有匹配的流程。") : t("暂无流程，您可以新建流程或导入流程。")}
              </p>
            )}
            {visibleRules.map((rule) => {
              const isAgentActive = Boolean(activeAgentWorkflowIds?.[rule.id]);
              const hasSchedule = (rule.activeScheduleCount ?? 0) > 0;
              const checked = selectedIds.has(rule.id);
              const previewSource = rule.workflowPreview ?? rule.workflow;
              return (
                <article key={rule.id} className="desktop-rule-card" data-selected={checked ? "true" : undefined}>
                  <div className="desktop-rule-preview">
                    <StudioButton className="desktop-rule-preview-link" aria-label={t("打开流程 {name}", { name: rule.name })} onClick={() => onEditRule(rule)}>
                      <DesktopRuleThumbnail workflow={previewSource} />
                    </StudioButton>
                    {(isAgentActive || hasSchedule) && (
                      <div className="desktop-rule-badges-left">
                        {isAgentActive && (
                          <span className="desktop-badge desktop-badge-agent" role="status">
                            <Sparkles size={11} className="desktop-agent-badge-icon" aria-hidden="true" />
                            <span>{t("Agent编排中")}</span>
                          </span>
                        )}
                        {hasSchedule && (
                          <button
                            type="button"
                            className="desktop-badge desktop-badge-schedule desktop-rule-schedule-pill"
                            data-tooltip={rule.nextScheduleSummary ? translateRuntimeMessage(rule.nextScheduleSummary) : t("管理计划任务")}
                            onClick={(e) => {
                              e.stopPropagation();
                              onScheduleRule(rule);
                            }}
                          >
                            <CalendarClock size={11} />
                            <span>
                              {t("计划中")}{rule.nextScheduledRunAt ? ` · ${formatScheduleTimeShort(rule.nextScheduledRunAt)}` : ""}
                            </span>
                          </button>
                        )}
                      </div>
                    )}
                    <div className="desktop-rule-badges-right">{renderStatusBadge(rule)}</div>
                    <div className="desktop-rule-preview-actions">
                      <StudioButton className="studio-button primary-button" aria-label={t("编辑流程 {name}", { name: rule.name })} onClick={() => onEditRule(rule)}>
                        <Pencil size={13} />
                        <span>{t("编辑流程")}</span>
                      </StudioButton>
                      <StudioButton className="studio-button" aria-label={t("运行 {name}", { name: rule.name })} onClick={() => onRunRule(rule)}>
                        <Play size={13} />
                        <span>{t("运行")}</span>
                      </StudioButton>
                    </div>
                    <label
                      className="desktop-rule-select-check"
                      data-checked={checked ? "true" : undefined}
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="checkbox"
                        className="desktop-checkbox"
                        checked={checked}
                        aria-label={t("选择流程 {name}", { name: rule.name })}
                        onChange={() => toggleSelect(rule.id)}
                      />
                    </label>
                  </div>

                  <div className="desktop-rule-body">
                    <h3 className="desktop-rule-title">
                      <button type="button" data-tooltip={rule.name} onClick={() => onEditRule(rule)}>
                        {rule.name}
                      </button>
                    </h3>
                    <div className="desktop-rule-meta">
                      <Globe size={12} />
                      <span title={rule.targetDomain}>{rule.targetDomain}</span>
                      <span>·</span>
                      <span>{t("{count} 个节点", { count: rule.nodeCount })}</span>
                      <button
                        type="button"
                        className="desktop-rule-version-btn tabular-nums"
                        data-tooltip={t("查看版本历史与回滚")}
                        onClick={() => setVersionRule(rule)}
                      >
                        v{rule.currentVersion ?? 1}
                      </button>
                    </div>
                    {(rule.groupName || (rule.tags && rule.tags.length > 0)) && (
                      <div className="desktop-rule-labels">
                        {rule.groupName && (
                          <span className="desktop-badge desktop-badge-neutral" title={rule.groupName}>
                            <FolderKanban size={10} />
                            {rule.groupName}
                          </span>
                        )}
                        {(rule.tags ?? []).slice(0, 3).map((tag) => (
                          <span key={tag} className="desktop-badge desktop-badge-accent" title={tag}>
                            <Tag size={10} />
                            {tag}
                          </span>
                        ))}
                        {(rule.tags?.length ?? 0) > 3 && (
                          <span className="desktop-badge desktop-badge-neutral">+{(rule.tags?.length ?? 0) - 3}</span>
                        )}
                      </div>
                    )}
                    <div className="desktop-rule-card-actions">
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7 desktop-rule-schedule-btn"
                        data-scheduled={(rule.activeScheduleCount ?? 0) > 0 ? "true" : undefined}
                        data-tooltip={(rule.totalScheduleCount ?? 0) > 0 ? t("管理计划任务 ({count} 生效中)", { count: rule.activeScheduleCount ?? 0 }) : t("设置计划任务")}
                        aria-label={t("设置计划任务 {name}", { name: rule.name })}
                        onClick={() => onScheduleRule(rule)}
                      >
                        <CalendarClock size={13} />
                      </StudioButton>
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7"
                        data-tooltip={t("版本历史")}
                        aria-label={t("查看 {name} 版本历史", { name: rule.name })}
                        onClick={() => setVersionRule(rule)}
                      >
                        <History size={13} />
                      </StudioButton>
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7"
                        data-tooltip={t("复制流程")}
                        aria-label={t("复制流程")}
                        onClick={() => onDuplicateRule(rule)}
                      >
                        <Copy size={13} />
                      </StudioButton>
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7"
                        data-tooltip={t("导出流程")}
                        aria-label={t("导出流程")}
                        onClick={() => exportRuleJson(rule)}
                      >
                        <Download size={13} />
                      </StudioButton>
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7"
                        data-tooltip={t("分享为模板")}
                        aria-label={t("将「{name}」分享为模板", { name: rule.name })}
                        onClick={() => onShareRule(rule)}
                      >
                        <Share2 size={13} />
                      </StudioButton>
                      <StudioButton
                        className="studio-icon-button !w-7 !h-7 hover:!text-[var(--danger)]"
                        data-tooltip={isAgentActive ? t("Agent 正在编排中，暂不可删除") : t("删除流程")}
                        aria-label={t("删除流程")}
                        disabled={isAgentActive}
                        onClick={() => onDeleteRule(rule)}
                      >
                        <Trash2 size={13} />
                      </StudioButton>
                    </div>

                    <div className="desktop-rule-footer">
                      <span>{rule.lastRunAt ? t("最近执行: {time}", { time: formatTime(rule.lastRunAt) }) : t("尚未执行")}</span>
                      <time>{t("更新于 {time}", { time: formatTime(rule.updatedAt) })}</time>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        ) : (
          <div className="desktop-task-table-scroll" ref={rulesScroll} tabIndex={0} role="region" aria-label={t("流程列表")} data-empty={visibleRules.length === 0}>
            <table className="desktop-task-table desktop-rules-table">
              <thead>
                <tr>
                  <th style={{ width: 42 }}>
                    <input
                      ref={selectAllRef}
                      type="checkbox"
                      className="desktop-checkbox"
                      checked={allFilteredSelected}
                      disabled={filtered.length === 0}
                      aria-label={t("全选当前筛选流程")}
                      onChange={toggleSelectAllFiltered}
                    />
                  </th>
                  <th>{t("流程名称")}</th>
                  <th>{t("分组 / 标签")}</th>
                  <th>{t("状态")}</th>
                  <th>{t("版本")}</th>
                  <th>{t("计划")}</th>
                  <th>{t("最近执行")}</th>
                  <th className="text-right">{t("操作")}</th>
                </tr>
              </thead>
              <tbody>
                {visibleRules.map((rule) => {
                  const isAgentActive = Boolean(activeAgentWorkflowIds?.[rule.id]);
                  const checked = selectedIds.has(rule.id);
                  return (
                    <tr key={rule.id} data-selected={checked ? "true" : undefined}>
                      <td onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          className="desktop-checkbox"
                          checked={checked}
                          aria-label={t("选择流程 {name}", { name: rule.name })}
                          onChange={() => toggleSelect(rule.id)}
                        />
                      </td>
                      <td>
                        <button type="button" className="desktop-rule-table-title" onClick={() => onEditRule(rule)}>
                          <strong>{rule.name}</strong>
                          <small>{rule.targetDomain} · {t("{count} 个节点", { count: rule.nodeCount })}</small>
                        </button>
                      </td>
                      <td>
                        <div className="flex flex-wrap gap-1">
                          {rule.groupName ? <span className="desktop-badge desktop-badge-neutral">{rule.groupName}</span> : null}
                          {(rule.tags ?? []).map((tag) => (
                            <span key={tag} className="desktop-badge desktop-badge-accent">{tag}</span>
                          ))}
                          {!rule.groupName && !(rule.tags?.length) && <span className="text-[var(--muted)]">—</span>}
                        </div>
                      </td>
                      <td>{renderStatusBadge(rule)}</td>
                      <td>
                        <button
                          type="button"
                          className="desktop-rule-version-btn tabular-nums"
                          data-tooltip={t("查看版本历史")}
                          onClick={() => setVersionRule(rule)}
                        >
                          v{rule.currentVersion ?? 1}
                        </button>
                      </td>
                      <td>
                        {(rule.activeScheduleCount ?? 0) > 0
                          ? <span className="desktop-badge desktop-badge-schedule">{t("{count} 个生效中", { count: rule.activeScheduleCount ?? 0 })}</span>
                          : <span className="text-[var(--muted)]">—</span>}
                      </td>
                      <td className="text-[var(--muted)] whitespace-nowrap">
                        {rule.lastRunAt ? formatTime(rule.lastRunAt) : t("尚未执行")}
                      </td>
                      <td className="text-right">
                        <div className="inline-flex items-center justify-end gap-1">
                          <StudioButton className="studio-icon-button desktop-action-accent" data-tooltip={t("编辑流程")} aria-label={t("编辑流程 {name}", { name: rule.name })} onClick={() => onEditRule(rule)}>
                            <Pencil size={13} />
                          </StudioButton>
                          <StudioButton className="studio-icon-button" data-tooltip={t("运行")} aria-label={t("运行 {name}", { name: rule.name })} onClick={() => onRunRule(rule)}>
                            <Play size={13} />
                          </StudioButton>
                          <StudioButton className="studio-icon-button" data-tooltip={t("计划任务")} aria-label={t("设置计划任务 {name}", { name: rule.name })} onClick={() => onScheduleRule(rule)}>
                            <CalendarClock size={13} />
                          </StudioButton>
                          <StudioButton className="studio-icon-button" data-tooltip={t("版本历史")} aria-label={t("查看 {name} 版本历史", { name: rule.name })} onClick={() => setVersionRule(rule)}>
                            <History size={13} />
                          </StudioButton>
                          <StudioButton className="studio-icon-button" data-tooltip={t("导出流程")} aria-label={t("导出流程")} onClick={() => exportRuleJson(rule)}>
                            <Download size={13} />
                          </StudioButton>
                          <StudioButton className="studio-icon-button desktop-action-danger" disabled={isAgentActive} data-tooltip={t("删除流程")} aria-label={t("删除流程")} onClick={() => onDeleteRule(rule)}>
                            <Trash2 size={13} />
                          </StudioButton>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {visibleRules.length === 0 && (
              <p className="desktop-rules-empty" role="status">
                {rules.length ? t("没有匹配的流程。") : t("暂无流程，您可以新建流程或导入流程。")}
              </p>
            )}
          </div>
        )}

        <StudioPagination
          as="footer"
          className="desktop-pagination"
          ariaLabel={t("流程分页")}
          page={visiblePage}
          totalPages={pages}
          totalItems={filtered.length}
          itemUnit={t("个流程")}
          onPageChange={setPage}
        />
      </div>

      {versionRule && (
        <RuleVersionsModal
          rule={versionRule}
          onClose={() => setVersionRule(null)}
          onRolledBack={(updated) => onRuleUpdated?.(updated)}
          onNotice={onNotice}
        />
      )}

      {batchMetaOpen && (
        <Modal
          visible
          alignCenter
          focusLock
          className="workbench-modal"
          getChildrenPopupContainer={() => document.body}
          title={t("批量设置分组与标签（{count} 项）", { count: selectedIds.size })}
          onCancel={() => { if (!batchBusy) setBatchMetaOpen(false); }}
          footer={(
            <div className="workflow-delete-actions">
              <StudioButton className="studio-button" disabled={batchBusy} onClick={() => setBatchMetaOpen(false)}>{t("取消")}</StudioButton>
              <StudioButton className="studio-button primary-button" disabled={batchBusy} onClick={() => void handleConfirmBatchMeta()}>
                {batchBusy ? t("应用中…") : t("应用")}
              </StudioButton>
            </div>
          )}
        >
          <div className="grid gap-3">
            <div className="grid gap-1.5">
              <div className="flex items-center justify-between">
                <label htmlFor="batch-rule-group" className="text-[13px] font-medium">{t("分组名称")}</label>
                <label className="inline-flex items-center gap-1.5 text-xs text-[var(--muted)] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    className="desktop-checkbox"
                    checked={batchApplyGroup}
                    onChange={(e) => setBatchApplyGroup(e.target.checked)}
                  />
                  {t("更新分组")}
                </label>
              </div>
              <Input
                id="batch-rule-group"
                value={batchGroup}
                disabled={!batchApplyGroup || batchBusy}
                placeholder={t("例如：暗网论坛（留空表示取消分组）")}
                onChange={setBatchGroup}
              />
            </div>
            <div className="grid gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="batch-rule-tags" className="text-[13px] font-medium">{t("标签（逗号分隔）")}</label>
                <div className="desktop-data-view-toggle desktop-batch-mode-toggle" role="group" aria-label={t("标签更新方式")}>
                  <button
                    type="button"
                    className={batchTagMode === "add" ? "is-active" : ""}
                    aria-pressed={batchTagMode === "add"}
                    onClick={() => setBatchTagMode("add")}
                  >
                    {t("追加")}
                  </button>
                  <button
                    type="button"
                    className={batchTagMode === "replace" ? "is-active" : ""}
                    aria-pressed={batchTagMode === "replace"}
                    onClick={() => setBatchTagMode("replace")}
                  >
                    {t("覆盖")}
                  </button>
                </div>
              </div>
              <Input
                id="batch-rule-tags"
                value={batchTagsText}
                disabled={batchBusy}
                placeholder={t("例如：tor, high-priority")}
                onChange={setBatchTagsText}
              />
            </div>
          </div>
        </Modal>
      )}

      {batchDeleteConfirm && (
        <Modal
          visible
          alignCenter
          focusLock
          className="workbench-modal"
          title={t("确认批量删除 {count} 个流程？", { count: selectedIds.size })}
          onCancel={() => { if (!batchBusy) setBatchDeleteConfirm(false); }}
          footer={(
            <div className="workflow-delete-actions">
              <StudioButton className="studio-button" disabled={batchBusy} onClick={() => setBatchDeleteConfirm(false)}>{t("取消")}</StudioButton>
              <StudioButton className="studio-button desktop-action-danger-btn" disabled={batchBusy} onClick={() => void handleConfirmBatchDelete()}>
                {batchBusy ? t("删除中…") : t("确认删除")}
              </StudioButton>
            </div>
          )}
        >
          <p className="text-[13px] text-[var(--muted)] m-0">
            {t("删除后将同时移除这些流程关联的版本快照与计划任务，历史执行记录会保留。")}
          </p>
        </Modal>
      )}
    </section>
  );
}

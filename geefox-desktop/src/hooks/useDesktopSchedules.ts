import { useCallback, useEffect, useState } from "react";
import { useI18n } from "@/i18n";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import type { GFlowWorkflow } from "@/protocol/types";
import type { OperationNotice } from "../DesktopNotice";
import type { DesktopPage } from "../desktopPreferences";
import type { DesktopRuleRecord } from "../desktopTypes";
import type { InitialBootstrapPayload } from "../boot";
import {
  DEFAULT_SCHEDULER_SETTINGS,
  EMPTY_SCHEDULE_STATS,
  type DesktopScheduleRecord,
  type DesktopScheduleStats,
  type DesktopSchedulerSettings,
  type MissedScheduleAlert,
  type ScheduleDraftInput,
} from "../scheduleTypes";
import { requireSuccess } from "./useDesktopEvents";

export function useDesktopSchedules({
  initialBootstrap,
  bootstrapLive,
  sseConnected,
  navTab,
  setNavTab,
  writeRule,
  fetchBootstrap,
  onReloadTasks,
  onNotice,
}: {
  initialBootstrap?: InitialBootstrapPayload | null;
  bootstrapLive: boolean;
  sseConnected: boolean;
  navTab: string;
  setNavTab: (page: DesktopPage) => void;
  writeRule: (workflow: GFlowWorkflow) => Promise<boolean>;
  fetchBootstrap: () => Promise<boolean>;
  onReloadTasks: () => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t, translateRuntimeMessage } = useI18n();
  const [schedules, setSchedules] = useState<DesktopScheduleRecord[]>(
    () => initialBootstrap?.schedules ?? [],
  );
  const [scheduleStats, setScheduleStats] = useState<DesktopScheduleStats>(
    () => initialBootstrap?.scheduleStats ?? EMPTY_SCHEDULE_STATS,
  );
  const [schedulerSettings, setSchedulerSettings] = useState<DesktopSchedulerSettings>(
    () => initialBootstrap?.schedulerSettings ?? DEFAULT_SCHEDULER_SETTINGS,
  );
  const [missedSchedules, setMissedSchedules] = useState<MissedScheduleAlert[]>(
    () => initialBootstrap?.missedSchedules ?? [],
  );
  const [missedActionBusy, setMissedActionBusy] = useState(false);
  const [scheduleLoading, setScheduleLoading] = useState(false);
  const [pendingScheduleActionId, setPendingScheduleActionId] = useState<string | null>(null);
  const [pendingScheduleDelete, setPendingScheduleDelete] = useState<DesktopScheduleRecord | null>(null);
  const [deletingSchedule, setDeletingSchedule] = useState(false);
  const [scheduleModal, setScheduleModal] = useState<{
    editing?: DesktopScheduleRecord | null;
    ruleId?: string | null;
    initialDraft?: ScheduleDraftInput | null;
  } | null>(null);

  const fetchSchedules = useCallback(async () => {
    setScheduleLoading(true);
    try {
      const resp = await fetch("/api/actuator/desktop/schedules", {
        cache: "no-store",
        signal: AbortSignal.timeout(4500),
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (Array.isArray(data.schedules)) setSchedules(data.schedules);
      if (data.stats) setScheduleStats(data.stats);
      if (Array.isArray(data.missedSchedules)) setMissedSchedules(data.missedSchedules);
    } catch {
      // Keep existing schedules on transient failure.
    } finally {
      setScheduleLoading(false);
    }
  }, []);

  // Load schedules when opening the tab; fall back to 60s polling only when SSE is disconnected.
  useEffect(() => {
    if (!bootstrapLive) return;
    if (navTab === "schedules") void fetchSchedules();
    if (sseConnected) return;
    if (navTab !== "schedules" && scheduleStats.active === 0) return;
    const timer = window.setInterval(() => {
      void fetchSchedules();
      if (navTab === "rules") void fetchBootstrap();
    }, 60000);
    return () => window.clearInterval(timer);
  }, [bootstrapLive, sseConnected, navTab, scheduleStats.active, fetchSchedules, fetchBootstrap]);

  useEffect(() => {
    const onSchedulesChanged = () => {
      void fetchSchedules();
      void fetchBootstrap();
    };
    const onNavigate = (event: Event) => {
      const detail = (event as CustomEvent<{ page?: DesktopPage }>).detail;
      if (detail?.page) setNavTab(detail.page);
    };
    const onOpenScheduleModal = (event: Event) => {
      const detail =
        (
          event as CustomEvent<{
            scheduleId?: string;
            ruleId?: string;
            initialDraft?: ScheduleDraftInput;
          }>
        ).detail ?? {};
      void (async () => {
        const wfState = useWorkflowStore.getState();
        if (detail.ruleId && wfState.workflow.id === detail.ruleId) {
          await writeRule(wfState.workflow);
        }
        if (detail.scheduleId) {
          let target = schedules.find((s) => s.id === detail.scheduleId) ?? null;
          if (!target) {
            try {
              const resp = await fetch(`/api/actuator/desktop/schedules/${encodeURIComponent(detail.scheduleId)}`, {
                cache: "no-store",
              });
              if (resp.ok) target = await resp.json();
            } catch {
              // ignore
            }
          }
          if (target) {
            setScheduleModal({ editing: target, ruleId: target.ruleId });
            return;
          }
        }
        setScheduleModal({
          editing: null,
          ruleId: detail.ruleId ?? wfState.workflow.id ?? null,
          initialDraft: detail.initialDraft ?? null,
        });
      })();
    };
    window.addEventListener("geefox:schedules-changed", onSchedulesChanged);
    window.addEventListener("geefox:navigate", onNavigate);
    window.addEventListener("geefox:open-schedule-modal", onOpenScheduleModal);
    return () => {
      window.removeEventListener("geefox:schedules-changed", onSchedulesChanged);
      window.removeEventListener("geefox:navigate", onNavigate);
      window.removeEventListener("geefox:open-schedule-modal", onOpenScheduleModal);
    };
  }, [fetchSchedules, fetchBootstrap, schedules, setNavTab, writeRule]);

  const handleOpenScheduleForRule = useCallback(
    (rule: DesktopRuleRecord) => {
      const linked = schedules.filter((s) => s.ruleId === rule.id);
      if (linked.length === 1) {
        setScheduleModal({ editing: linked[0], ruleId: rule.id });
      } else if (linked.length > 1) {
        setNavTab("schedules");
      } else {
        setScheduleModal({ editing: null, ruleId: rule.id });
      }
    },
    [schedules, setNavTab],
  );

  const handleOpenScheduleForStudioWorkflow = useCallback(
    (workflow: GFlowWorkflow) => {
      void (async () => {
        const ok = await writeRule(workflow);
        if (!ok) {
          onNotice({ state: "error", title: t("保存当前流程失败，无法打开计划任务配置。") });
          return;
        }
        const linked = schedules.filter((s) => s.ruleId === workflow.id);
        if (linked.length === 1) {
          setScheduleModal({ editing: linked[0], ruleId: workflow.id });
        } else {
          setScheduleModal({ editing: null, ruleId: workflow.id });
        }
      })();
    },
    [onNotice, schedules, t, writeRule],
  );

  const handleToggleSchedule = async (schedule: DesktopScheduleRecord, enabled: boolean) => {
    if (pendingScheduleActionId) return;
    setPendingScheduleActionId(schedule.id);
    try {
      const resp = await fetch(`/api/actuator/desktop/schedules/${encodeURIComponent(schedule.id)}/enabled`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      await requireSuccess(resp, enabled ? t("启用计划任务失败") : t("暂停计划任务失败"));
      await Promise.all([fetchSchedules(), fetchBootstrap()]);
      onNotice({
        state: "success",
        title: enabled ? t("已启用「{name}」。", { name: schedule.name }) : t("已暂停「{name}」。", { name: schedule.name }),
      });
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("更新计划状态失败"),
      });
    } finally {
      setPendingScheduleActionId(null);
    }
  };

  const handleRunScheduleNow = async (schedule: DesktopScheduleRecord) => {
    if (pendingScheduleActionId) return;
    setPendingScheduleActionId(schedule.id);
    try {
      const resp = await fetch(`/api/actuator/desktop/schedules/${encodeURIComponent(schedule.id)}/run-now`, {
        method: "POST",
      });
      await requireSuccess(resp, t("立即触发失败"));
      onReloadTasks();
      await Promise.all([fetchSchedules(), fetchBootstrap()]);
      onNotice({
        state: "success",
        title: t("已立即下发「{name}」，可在任务中心查看进度。", { name: schedule.name }),
      });
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("立即触发失败"),
      });
    } finally {
      setPendingScheduleActionId(null);
    }
  };

  const handleDeleteSchedule = async (schedule: DesktopScheduleRecord) => {
    if (deletingSchedule) return;
    setDeletingSchedule(true);
    try {
      const resp = await fetch(`/api/actuator/desktop/schedules/${encodeURIComponent(schedule.id)}`, {
        method: "DELETE",
      });
      await requireSuccess(resp, t("删除计划任务失败"));
      setPendingScheduleDelete(null);
      setSchedules((current) => current.filter((item) => item.id !== schedule.id));
      setMissedSchedules((current) => current.filter((item) => item.scheduleId !== schedule.id));
      await Promise.all([fetchSchedules(), fetchBootstrap()]);
      onNotice({ state: "success", title: t("已删除计划「{name}」。", { name: schedule.name }) });
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("删除计划任务失败"),
      });
    } finally {
      setDeletingSchedule(false);
    }
  };

  const handleRunMissedSchedules = async (scheduleIds?: string[]) => {
    if (missedActionBusy) return;
    setMissedActionBusy(true);
    try {
      const resp = await fetch("/api/actuator/desktop/schedules/missed/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scheduleIds ? { scheduleIds } : {}),
      });
      await requireSuccess(resp, t("补跑计划任务失败"));
      const data = await resp.json();
      if (Array.isArray(data.missedSchedules)) setMissedSchedules(data.missedSchedules);
      onReloadTasks();
      await Promise.all([fetchSchedules(), fetchBootstrap()]);
      const count = Array.isArray(data.dispatched) ? data.dispatched.length : 0;
      const errCount = Array.isArray(data.errors) ? data.errors.length : 0;
      if (errCount > 0 && count === 0) {
        onNotice({
          state: "error",
          title: t("补跑计划任务失败"),
          detail: data.errors[0]?.error ? translateRuntimeMessage(String(data.errors[0].error)) : undefined,
        });
      } else {
        onNotice({
          state: "success",
          title:
            errCount > 0
              ? t("已补跑 {count} 个计划（{errCount} 个失败）", { count, errCount })
              : count === 1
                ? t("已入队补跑 1 个错过计划")
                : t("已入队补跑 {count} 个错过计划", { count }),
        });
      }
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("补跑计划任务失败"),
      });
    } finally {
      setMissedActionBusy(false);
    }
  };

  const handleDismissMissedSchedules = async (scheduleIds?: string[]) => {
    if (missedActionBusy) return;
    setMissedActionBusy(true);
    try {
      const resp = await fetch("/api/actuator/desktop/schedules/missed/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scheduleIds ? { scheduleIds } : {}),
      });
      await requireSuccess(resp, t("忽略错过提醒失败"));
      const data = await resp.json();
      if (Array.isArray(data.missedSchedules)) setMissedSchedules(data.missedSchedules);
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("忽略错过提醒失败"),
      });
    } finally {
      setMissedActionBusy(false);
    }
  };

  return {
    schedules,
    setSchedules,
    scheduleStats,
    setScheduleStats,
    schedulerSettings,
    setSchedulerSettings,
    missedSchedules,
    setMissedSchedules,
    missedActionBusy,
    scheduleLoading,
    pendingScheduleActionId,
    pendingScheduleDelete,
    setPendingScheduleDelete,
    deletingSchedule,
    scheduleModal,
    setScheduleModal,
    fetchSchedules,
    handleOpenScheduleForRule,
    handleOpenScheduleForStudioWorkflow,
    handleToggleSchedule,
    handleRunScheduleNow,
    handleDeleteSchedule,
    handleRunMissedSchedules,
    handleDismissMissedSchedules,
  };
}

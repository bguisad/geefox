import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { t as translateGlobal, translateRuntimeMessage as translateRuntimeGlobal, useI18n } from "@/i18n";
import { useWorkflowStore, type NodeExecStatus } from "@/store/useWorkflowStore";
import type { FieldSchema } from "@/protocol/types";
import type { OperationNotice } from "../DesktopNotice";
import type { ProxyDispatchMode } from "../proxyTypes";
import type { DesktopSchedulerSettings } from "../scheduleTypes";
import type { InitialBootstrapPayload } from "../boot";
import {
  EMPTY_TASK_STATS,
  isActiveTaskStatus,
  type DesktopRuleRecord,
  type DesktopTaskAction,
  type DesktopTaskDetail,
  type DesktopTaskPage,
  type DesktopTaskStatusFilter,
  type DesktopTaskSummary,
} from "../desktopTypes";
import { requireSuccess } from "./useDesktopEvents";

export const TASK_PAGE_SIZE = 10;

function parseTaskInputs(fields: FieldSchema[], values: Record<string, string>): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const field of fields) {
    const raw = values[field.name] ?? "";
    if (!raw.trim()) {
      if (field.required && field.default == null) {
        throw new Error(translateGlobal("请填写「{name}」。", { name: field.name }));
      }
      continue;
    }
    switch (field.type) {
      case "boolean":
        result[field.name] = raw === "true";
        break;
      case "number": {
        const value = Number(raw);
        if (!Number.isFinite(value)) {
          throw new Error(translateGlobal("「{name}」需要有效的数值。", { name: field.name }));
        }
        result[field.name] = value;
        break;
      }
      case "object":
      case "array":
      case "any": {
        try {
          const value: unknown = JSON.parse(raw);
          if (field.type === "array" && !Array.isArray(value)) throw new Error();
          if (field.type === "object" && (!value || typeof value !== "object" || Array.isArray(value))) throw new Error();
          result[field.name] = value;
        } catch {
          throw new Error(
            field.type === "array"
              ? translateGlobal("「{name}」需要有效的 JSON 数组。", { name: field.name })
              : field.type === "object"
                ? translateGlobal("「{name}」需要有效的 JSON 对象。", { name: field.name })
                : translateGlobal("「{name}」需要有效的 JSON 值。", { name: field.name }),
          );
        }
        break;
      }
      default:
        result[field.name] = raw;
    }
  }
  return result;
}

function hasPendingFailureNotifications(detail: DesktopTaskDetail) {
  return detail.failureNotifications?.some(({ status }) => status === "pending" || status === "sending");
}

export function showTaskResult(detail: DesktopTaskDetail, options?: { initial?: boolean }) {
  const state = useWorkflowStore.getState();
  if (isActiveTaskStatus(detail.status)) {
    const expectedSession = detail.sessionId || `task_${detail.runId}`;
    const nextStatuses: Record<string, NodeExecStatus> = {};
    const nextDurations: Record<string, number> = {};
    const nextErrors: Record<string, string> = {};
    const nextSamples: Record<string, any> = options?.initial ? {} : { ...state.pinnedSamples };
    const traces = detail.traces ?? [];
    for (const trace of traces) {
      nextStatuses[trace.nodeId] = trace.status;
      nextDurations[trace.nodeId] = trace.durationMs;
      if (trace.output !== undefined && trace.output !== null) nextSamples[trace.nodeId] = trace.output;
      if (trace.error) nextErrors[trace.nodeId] = trace.error;
    }
    if (detail.liveState) {
      Object.assign(nextStatuses, detail.liveState.nodeStatuses);
      Object.assign(nextDurations, detail.liveState.nodeDurations);
      Object.assign(nextErrors, detail.liveState.nodeErrors);
    }
    const autoFollow = options?.initial ? true : state.traceAutoFollow;
    const nextSelectedTrace = autoFollow
      ? (traces.length ? traces.length - 1 : null)
      : state.selectedTrace !== null && state.selectedTrace < traces.length
        ? state.selectedTrace
        : traces.length
          ? traces.length - 1
          : null;
    useWorkflowStore.setState({
      ...(state.sessionId !== expectedSession ? { sessionId: expectedSession } : {}),
      isRunning: detail.status === "running" || detail.status === "pausing",
      traces,
      datasets: detail.datasets ?? {},
      runSource: state.workflow,
      nodeStatuses: nextStatuses,
      nodeDurations: nextDurations,
      nodeErrors: nextErrors,
      loopIterations: detail.liveState?.loopIterations ?? state.loopIterations,
      pinnedSamples: nextSamples,
      activeHumanCheckpoint: detail.activeCheckpoint ?? null,
      selectedTrace: nextSelectedTrace,
      ...(options?.initial ? { traceAutoFollow: true } : {}),
    });
    return;
  }
  const keepManualTrace = state.traceAutoFollow === false;
  const selectedTrace = state.selectedTrace;
  state.applyRunResult(
    {
      runId: detail.runId,
      workflowId: detail.workflowSnapshot.id,
      status: detail.status === "completed" ? "completed" : detail.status === "stopped" ? "stopped" : "failed",
      traces: detail.traces,
      datasets: detail.datasets,
    },
    state.workflow,
    false,
  );
  useWorkflowStore.setState((current) => ({
    ...(current.centerView === "browser" ? { centerView: "flow" as const, bottomDockOpen: true } : {}),
    ...(keepManualTrace && selectedTrace !== null && selectedTrace < detail.traces.length ? { selectedTrace } : {}),
  }));
}

export function useDesktopTasks({
  initialBootstrap,
  sseConnected,
  navTab,
  setNavTab,
  onBootstrapRefresh,
  onSchedulerSettingsUpdated,
  onNotice,
}: {
  initialBootstrap?: InitialBootstrapPayload | null;
  sseConnected: boolean;
  navTab: string;
  setNavTab: (tab: any) => void;
  onBootstrapRefresh: () => Promise<boolean>;
  onSchedulerSettingsUpdated: (settings: DesktopSchedulerSettings) => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t } = useI18n();
  const [taskResult, setTaskResult] = useState<DesktopTaskPage>(() => ({
    tasks: initialBootstrap?.tasks ?? [],
    stats: initialBootstrap?.taskStats ?? EMPTY_TASK_STATS,
    total: initialBootstrap?.taskTotal ?? 0,
    page: 1,
    pageSize: TASK_PAGE_SIZE,
    maxParallel: initialBootstrap?.taskMaxParallel ?? 3,
    captureStepScreenshots: initialBootstrap?.taskCaptureStepScreenshots ?? true,
    skipAgentRunData: initialBootstrap?.skipAgentRunData ?? true,
    pendingCheckpoints: initialBootstrap?.pendingCheckpoints ?? [],
  }));
  const [taskPage, setTaskPage] = useState(1);
  const [taskPageSize, setTaskPageSize] = useState(TASK_PAGE_SIZE);
  const [taskQuery, setTaskQuery] = useState("");
  const [taskStatus, setTaskStatus] = useState<DesktopTaskStatusFilter>("all");
  const [taskRevision, setTaskRevision] = useState(0);
  const [taskLoading, setTaskLoading] = useState(false);
  const [taskListUnavailable, setTaskListUnavailable] = useState(false);
  const [taskDetailUnavailable, setTaskDetailUnavailable] = useState(false);
  const [pendingTaskAction, setPendingTaskAction] = useState<{ runId: string; action: DesktopTaskAction } | null>(null);
  const [pendingTaskDelete, setPendingTaskDelete] = useState<DesktopTaskSummary | null>(null);
  const [activeTaskDetail, setActiveTaskDetail] = useState<DesktopTaskDetail | null>(null);
  const [taskRule, setTaskRule] = useState<DesktopRuleRecord | null>(null);
  const [taskPickerOpen, setTaskPickerOpen] = useState(false);
  const [taskRuntimeId, setTaskRuntimeId] = useState("");
  const [taskProxyMode, setTaskProxyMode] = useState<ProxyDispatchMode>("inherit");
  const [taskProxyId, setTaskProxyId] = useState("");
  const [taskInputs, setTaskInputs] = useState<Record<string, string>>({});
  const [submittingTask, setSubmittingTask] = useState(false);

  const taskLimitEpoch = useRef(0);
  const replayRequest = useRef(0);
  const taskSubmission = useRef(false);

  const reloadTasks = useCallback(() => {
    setTaskRevision((rev) => rev + 1);
  }, []);

  useLayoutEffect(() => {
    if (navTab !== "tasks" && navTab !== "studio-readonly") replayRequest.current += 1;
  }, [navTab]);

  useEffect(() => {
    if (navTab === "studio-readonly") return;
    const state = useWorkflowStore.getState();
    if (state.sessionId.startsWith("task_")) {
      state.restoreWorkflowSession();
    }
  }, [navTab]);

  const hasActiveTasks =
    taskResult.stats.running > 0 ||
    taskResult.stats.queued > 0 ||
    (taskResult.stats.paused ?? 0) > 0 ||
    (taskResult.stats.waitingHuman ?? 0) > 0 ||
    (taskResult.pendingCheckpoints?.length ?? 0) > 0;
  const refreshTaskRows = navTab === "tasks";
  const refreshTaskTotals = !refreshTaskRows && hasActiveTasks;

  useEffect(() => {
    const onResolved = () => reloadTasks();
    window.addEventListener("geefox:human-checkpoint-resolved", onResolved);
    return () => window.removeEventListener("geefox:human-checkpoint-resolved", onResolved);
  }, [reloadTasks]);

  // SSE-driven refresh with slow fallback poll (12s) only when SSE is disconnected.
  useEffect(() => {
    if (!refreshTaskRows && !refreshTaskTotals) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const refresh = async () => {
      const limitEpoch = taskLimitEpoch.current;
      try {
        const params = new URLSearchParams(
          refreshTaskRows
            ? { page: String(taskPage), pageSize: String(taskPageSize), q: taskQuery.trim() }
            : { pageSize: "1" },
        );
        if (refreshTaskRows && taskStatus !== "all") params.set("status", taskStatus);
        const response = await fetch(`/api/actuator/desktop/tasks?${params}`, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4500)]),
          cache: "no-store",
        });
        await requireSuccess(response, t("任务列表读取失败"));
        const result: DesktopTaskPage = await response.json();
        if (!controller.signal.aborted) {
          setTaskResult((current) => ({
            ...(refreshTaskRows ? result : current),
            stats: result.stats,
            pendingCheckpoints: result.pendingCheckpoints ?? [],
            maxParallel: limitEpoch === taskLimitEpoch.current ? result.maxParallel : current.maxParallel,
            captureStepScreenshots:
              limitEpoch === taskLimitEpoch.current
                ? (result.captureStepScreenshots ?? current.captureStepScreenshots ?? true)
                : current.captureStepScreenshots,
            skipAgentRunData:
              limitEpoch === taskLimitEpoch.current ? (result.skipAgentRunData ?? current.skipAgentRunData) : current.skipAgentRunData,
          }));
          if (refreshTaskRows) setTaskListUnavailable(false);
        }
      } catch {
        if (!controller.signal.aborted && refreshTaskRows) setTaskListUnavailable(true);
      } finally {
        if (!controller.signal.aborted) {
          setTaskLoading(false);
          if (!sseConnected) {
            timer = window.setTimeout(refresh, 12000);
          }
        }
      }
    };
    setTaskLoading(refreshTaskRows);
    timer = window.setTimeout(refresh, refreshTaskRows && taskQuery ? 200 : 0);
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [refreshTaskRows, refreshTaskTotals, sseConnected, taskPage, taskPageSize, taskQuery, taskStatus, taskRevision, t]);

  const chooseTaskRuntime = useCallback((rule: DesktopRuleRecord) => {
    setTaskPickerOpen(false);
    setTaskRuntimeId("");
    setTaskProxyMode("inherit");
    setTaskProxyId("");
    const fields = rule.inputs ?? rule.workflow?.inputs ?? [];
    setTaskInputs(
      Object.fromEntries(
        fields.map((field) => [
          field.name,
          field.default == null
            ? ""
            : ["object", "array", "any"].includes(field.type)
              ? JSON.stringify(field.default)
              : String(field.default),
        ]),
      ),
    );
    setTaskRule(rule);
  }, []);

  const submitTask = useCallback(async () => {
    if (!taskRule || taskSubmission.current) return;
    taskSubmission.current = true;
    setSubmittingTask(true);
    try {
      const fields = taskRule.inputs ?? taskRule.workflow?.inputs ?? [];
      const inputs = parseTaskInputs(fields, taskInputs);
      if (taskProxyMode === "profile" && !taskProxyId) {
        throw new Error(t("请选择要使用的代理网络配置。"));
      }
      const response = await fetch("/api/actuator/desktop/tasks/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ruleId: taskRule.id,
          runtimeId: taskRuntimeId || undefined,
          inputs,
          proxyMode: taskProxyMode,
          proxyId: taskProxyMode === "profile" ? taskProxyId : undefined,
        }),
      });
      await requireSuccess(response, t("任务发起失败"));
      setTaskRule(null);
      onNotice({ state: "success", title: t("任务已提交。") });
      setTaskQuery("");
      setTaskStatus("all");
      setTaskPage(1);
      reloadTasks();
      setNavTab("tasks");
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeGlobal(error.message) : t("任务发起失败，请重试。"),
      });
    } finally {
      taskSubmission.current = false;
      setSubmittingTask(false);
    }
  }, [onNotice, reloadTasks, setNavTab, t, taskInputs, taskProxyId, taskProxyMode, taskRule, taskRuntimeId]);

  const openTaskReplayDetail = useCallback(
    async (runId: string, options?: { focusCheckpoint?: boolean }) => {
      const request = ++replayRequest.current;
      setTaskDetailUnavailable(false);
      try {
        const resp = await fetch(`/api/actuator/desktop/tasks/${encodeURIComponent(runId)}`, {
          signal: AbortSignal.timeout(4500),
          cache: "no-store",
        });
        await requireSuccess(resp, t("任务详情读取失败"));
        const detail: DesktopTaskDetail = await resp.json();
        if (request !== replayRequest.current) return;
        setActiveTaskDetail(detail);

        const live = isActiveTaskStatus(detail.status);
        const state = useWorkflowStore.getState();
        state.loadWorkflow(detail.workflowSnapshot, false, {
          sessionId: live ? detail.sessionId || `task_${detail.runId}` : undefined,
        });
        showTaskResult(detail, { initial: true });
        const traces = detail.traces ?? [];
        const firstErr = traces.findIndex((tr) => tr.status === "error");
        const openBrowser = Boolean(
          live && detail.activeCheckpoint && (options?.focusCheckpoint || detail.activeCheckpoint.openBrowserView),
        );
        useWorkflowStore.setState({
          centerView: openBrowser ? "browser" : "flow",
          bottomDockOpen: !openBrowser,
          bottomDockTab: "traces",
          traceAutoFollow: live,
          selectedTrace: live
            ? traces.length
              ? traces.length - 1
              : null
            : firstErr >= 0
              ? firstErr
              : traces.length
                ? traces.length - 1
                : null,
        });
        setNavTab("studio-readonly");
      } catch (error) {
        if (request === replayRequest.current) {
          onNotice({
            state: "error",
            title: error instanceof Error ? translateRuntimeGlobal(error.message) : t("任务详情读取失败。"),
          });
        }
      }
    },
    [onNotice, setNavTab, t],
  );

  const replayIsActive = Boolean(activeTaskDetail && isActiveTaskStatus(activeTaskDetail.status));
  const pendingReplay =
    navTab === "studio-readonly" &&
    activeTaskDetail &&
    (replayIsActive || hasPendingFailureNotifications(activeTaskDetail))
      ? activeTaskDetail.runId
      : null;

  // Replay detail updates on SSE taskRevision; falls back to 3s polling only when SSE is disconnected.
  useEffect(() => {
    if (!pendingReplay) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const poll = async () => {
      try {
        const response = await fetch(`/api/actuator/desktop/tasks/${encodeURIComponent(pendingReplay)}`, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4500)]),
          cache: "no-store",
        });
        await requireSuccess(response, t("任务详情刷新失败"));
        const detail: DesktopTaskDetail = await response.json();
        if (controller.signal.aborted) return;
        setActiveTaskDetail(detail);
        setTaskDetailUnavailable(false);
        if (replayIsActive) showTaskResult(detail);
        if (replayIsActive && !isActiveTaskStatus(detail.status)) {
          reloadTasks();
          void onBootstrapRefresh();
        }
        if (!isActiveTaskStatus(detail.status) && !hasPendingFailureNotifications(detail)) return;
      } catch {
        if (!controller.signal.aborted) setTaskDetailUnavailable(true);
      }
      if (!controller.signal.aborted && !sseConnected) {
        timer = window.setTimeout(poll, 3000);
      }
    };
    const onResolved = () => {
      if (timer !== undefined) window.clearTimeout(timer);
      void poll();
    };
    window.addEventListener("geefox:human-checkpoint-resolved", onResolved);
    timer = window.setTimeout(poll, sseConnected ? 0 : 800);
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
      window.removeEventListener("geefox:human-checkpoint-resolved", onResolved);
    };
  }, [pendingReplay, replayIsActive, sseConnected, taskRevision, onBootstrapRefresh, reloadTasks, t]);

  const handleTaskAction = useCallback(
    async (task: DesktopTaskSummary, action: DesktopTaskAction) => {
      if (pendingTaskAction !== null) return;
      setPendingTaskAction({ runId: task.runId, action });
      const failure = {
        stop: t("任务中断失败"),
        pause: t("任务暂停失败"),
        resume: t("任务恢复失败"),
        delete: t("任务删除失败"),
      }[action];
      try {
        const url = `/api/actuator/desktop/tasks/${encodeURIComponent(task.runId)}`;
        const response = await fetch(action === "delete" ? url : `${url}/${action}`, {
          method: action === "delete" ? "DELETE" : "POST",
          signal: AbortSignal.timeout(8000),
        });
        await requireSuccess(response, failure);
        if (action === "stop") {
          const { stopping } = await response.json();
          onNotice({
            state: "stopped",
            title: stopping
              ? task.status === "queued"
                ? t("已取消排队")
                : t("已请求中断运行")
              : t("任务已结束或当前无法中断。"),
          });
        } else if (action === "delete") {
          setPendingTaskDelete(null);
          if (taskResult.tasks.length === 1 && taskResult.page > 1) setTaskPage(taskResult.page - 1);
          void onBootstrapRefresh();
          onNotice({ state: "success", title: t("已删除任务记录") });
        } else {
          onNotice({ state: "success", title: action === "pause" ? t("当前节点结束后暂停") : t("任务已继续运行") });
        }
      } catch (error) {
        onNotice({
          state: "error",
          title: error instanceof Error ? translateRuntimeGlobal(error.message) : failure,
        });
      } finally {
        setPendingTaskAction(null);
        reloadTasks();
      }
    },
    [onBootstrapRefresh, onNotice, pendingTaskAction, reloadTasks, t, taskResult.page, taskResult.tasks.length],
  );

  const handleSaveTaskSettings = useCallback(
    async (settings: {
      maxParallel?: number;
      captureStepScreenshots?: boolean;
      skipAgentRunData?: boolean;
      schedulerSettings?: Partial<DesktopSchedulerSettings>;
    }) => {
      const response = await fetch("/api/actuator/desktop/tasks/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settings),
      });
      await requireSuccess(response, t("保存任务设置失败"));
      const saved = await response.json();
      taskLimitEpoch.current += 1;
      setTaskResult((current) => ({
        ...current,
        maxParallel: typeof saved.maxParallel === "number" ? saved.maxParallel : current.maxParallel,
        captureStepScreenshots:
          typeof saved.captureStepScreenshots === "boolean"
            ? saved.captureStepScreenshots
            : current.captureStepScreenshots,
        skipAgentRunData: saved.skipAgentRunData ?? current.skipAgentRunData,
      }));
      if (saved.schedulerSettings) {
        onSchedulerSettingsUpdated(saved.schedulerSettings);
      }
      reloadTasks();
    },
    [onSchedulerSettingsUpdated, reloadTasks, t],
  );

  return {
    taskResult,
    setTaskResult,
    taskLimitEpoch,
    taskPage,
    setTaskPage,
    taskPageSize,
    setTaskPageSize,
    taskQuery,
    setTaskQuery,
    taskStatus,
    setTaskStatus,
    taskLoading,
    taskListUnavailable,
    taskDetailUnavailable,
    pendingTaskAction,
    pendingTaskDelete,
    setPendingTaskDelete,
    activeTaskDetail,
    taskRule,
    setTaskRule,
    taskPickerOpen,
    setTaskPickerOpen,
    taskRuntimeId,
    setTaskRuntimeId,
    taskProxyMode,
    setTaskProxyMode,
    taskProxyId,
    setTaskProxyId,
    taskInputs,
    setTaskInputs,
    submittingTask,
    reloadTasks,
    chooseTaskRuntime,
    submitTask,
    openTaskReplayDetail,
    handleTaskAction,
    handleSaveTaskSettings,
  };
}

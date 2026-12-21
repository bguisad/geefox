import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import { useAgentChatStore } from "@/store/useAgentChatStore";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import { copyWorkflow, createWorkflow, parseWorkflow } from "@/engine/workflowDrafts";
import { getTemplateConfigBindings, makeLegacyTargetsExplicit } from "../../template-bindings.mjs";
import type { GFlowWorkflow, WorkflowOperation, WorkflowOperationResult } from "@/protocol/types";
import type { OperationNotice } from "../DesktopNotice";
import type { DesktopRuleRecord } from "../desktopTypes";
import type { InitialBootstrapPayload } from "../boot";
import { requireSuccess } from "./useDesktopEvents";

function sanitizeFilename(name: string): string {
  return name.replace(/[<>:"/\\|?*\u0000-\u001f]+/g, "_").trim() || "workflow";
}

function triggerJsonDownload(filename: string, payload: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function useDesktopRules({
  initialBootstrap,
  navTabRef,
  openEditor,
  setNavTab,
  onSchedulesRefresh,
  onReloadTasks,
  onNotice,
}: {
  initialBootstrap?: InitialBootstrapPayload | null;
  navTabRef: React.MutableRefObject<string>;
  openEditor: (workflow: GFlowWorkflow) => void;
  setNavTab: (tab: any) => void;
  onSchedulesRefresh: () => void;
  onReloadTasks: () => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t, translateRuntimeMessage } = useI18n();
  const liveAgentWorkflows = useAgentChatStore((s) => s.liveWorkflowsById);
  const [rules, setRules] = useState<DesktopRuleRecord[]>(
    () => (initialBootstrap?.rules as DesktopRuleRecord[] | undefined) ?? [],
  );
  const [rulesRefreshing, setRulesRefreshing] = useState(false);
  const [pendingRuleDelete, setPendingRuleDelete] = useState<DesktopRuleRecord | null>(null);
  const [deletingRule, setDeletingRule] = useState(false);

  const rulesRef = useRef(rules);
  rulesRef.current = rules;
  const ruleWriteEpoch = useRef(0);
  const ruleWrites = useRef<Promise<boolean>>(Promise.resolve(true));
  const detailCacheRef = useRef<Map<string, GFlowWorkflow>>(new Map());

  const invalidateDetail = useCallback((ruleId: string) => {
    detailCacheRef.current.delete(ruleId);
  }, []);

  const refreshRules = useCallback(async () => {
    const epoch = ruleWriteEpoch.current;
    setRulesRefreshing(true);
    try {
      const resp = await fetch("/api/actuator/desktop/rules?summary=1", {
        cache: "no-store",
        signal: AbortSignal.timeout(4500),
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (epoch === ruleWriteEpoch.current && Array.isArray(data.rules)) {
        setRules(data.rules);
      }
    } catch {
      // Keep existing rules on transient failure.
    } finally {
      setRulesRefreshing(false);
    }
  }, []);

  const fetchRuleDetail = useCallback(
    async (ruleId: string, options?: { force?: boolean }): Promise<GFlowWorkflow> => {
      if (!options?.force) {
        const cached = detailCacheRef.current.get(ruleId);
        if (cached) return cached;
      }
      const resp = await fetch(`/api/actuator/desktop/rules/${encodeURIComponent(ruleId)}`, {
        cache: "no-store",
        signal: AbortSignal.timeout(8000),
      });
      await requireSuccess(resp, t("读取流程详情失败"));
      const record: DesktopRuleRecord = await resp.json();
      if (!record.workflow) {
        throw new Error(t("流程内容缺失，请重试。"));
      }
      detailCacheRef.current.set(ruleId, record.workflow);
      setRules((current) =>
        current.map((item) => (item.id === record.id ? { ...item, ...record } : item)),
      );
      return record.workflow;
    },
    [t],
  );

  const resolveRuleWorkflow = useCallback(
    async (rule: DesktopRuleRecord): Promise<GFlowWorkflow> => {
      const live = useAgentChatStore.getState().liveWorkflowsById[rule.id];
      if (live) return live;
      const active = useWorkflowStore.getState().workflow;
      if (active.id === rule.id && active.nodes.length > 0) return active;
      if (rule.workflow) return rule.workflow;
      return fetchRuleDetail(rule.id);
    },
    [fetchRuleDetail],
  );

  const writeRule = useCallback(
    (workflow: GFlowWorkflow, meta?: { source?: string; note?: string; createVersion?: boolean }) => {
      const body = JSON.stringify({
        workflow,
        ...(meta?.source ? { source: meta.source } : {}),
        ...(meta?.note ? { note: meta.note } : {}),
        createVersion: meta?.createVersion ?? true,
      });
      const pending = ruleWrites.current.then(async () => {
        try {
          const response = await fetch(`/api/actuator/desktop/rules/${encodeURIComponent(workflow.id)}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body,
          });
          if (!response.ok) return false;
          const saved: DesktopRuleRecord = await response.json();
          ruleWriteEpoch.current += 1;
          if (saved.workflow) {
            detailCacheRef.current.set(saved.id, saved.workflow);
          } else {
            detailCacheRef.current.delete(saved.id);
          }
          setRules((current) => [saved, ...current.filter(({ id }) => id !== saved.id)]);
          return true;
        } catch {
          return false;
        }
      });
      ruleWrites.current = pending;
      return pending;
    },
    [],
  );

  useEffect(() => {
    const pendingMap = new Map<string, { wf: GFlowWorkflow; timer: number }>();
    const flushOne = (workflowId: string) => {
      const entry = pendingMap.get(workflowId);
      if (!entry) return;
      window.clearTimeout(entry.timer);
      pendingMap.delete(workflowId);
      void writeRule(entry.wf, { source: "agent", createVersion: false });
    };
    const onAgentWorkflowUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ workflow?: GFlowWorkflow; immediate?: boolean }>).detail;
      const wf = detail?.workflow;
      if (!wf?.id) return;
      ruleWriteEpoch.current += 1;
      detailCacheRef.current.set(wf.id, wf);
      setRules((current) => {
        if (!current.some((r) => r.id === wf.id)) return current;
        return current.map((r) =>
          r.id === wf.id
            ? { ...r, name: wf.name, description: wf.description ?? r.description, nodeCount: wf.nodes.length, workflow: wf }
            : r,
        );
      });
      const prev = pendingMap.get(wf.id);
      if (prev) window.clearTimeout(prev.timer);
      if (detail?.immediate) {
        pendingMap.delete(wf.id);
        void writeRule(wf, { source: "agent", createVersion: true, note: t("Agent 编排完成") });
        return;
      }
      const timer = window.setTimeout(() => flushOne(wf.id), 350);
      pendingMap.set(wf.id, { wf, timer });
    };
    window.addEventListener("geefox:agent-workflow-updated", onAgentWorkflowUpdated);
    return () => {
      window.removeEventListener("geefox:agent-workflow-updated", onAgentWorkflowUpdated);
      for (const workflowId of Array.from(pendingMap.keys())) {
        flushOne(workflowId);
      }
    };
  }, [t, writeRule]);

  const handleRuleUpdated = useCallback((updated: DesktopRuleRecord) => {
    ruleWriteEpoch.current += 1;
    if (updated.workflow) {
      detailCacheRef.current.set(updated.id, updated.workflow);
    } else {
      detailCacheRef.current.delete(updated.id);
    }
    setRules((current) => current.map((r) => (r.id === updated.id ? { ...r, ...updated } : r)));
  }, []);

  const handleCreateRule = useCallback(async () => {
    const wf = createWorkflow(t("新建流程"), true);
    if (!(await writeRule(wf, { source: "manual" }))) {
      onNotice({ state: "error", title: t("流程创建失败，请检查后台服务后重试。") });
      return;
    }
    const state = useWorkflowStore.getState();
    state.loadWorkflow(wf, false);
    state.setCenterView("flow");
    setNavTab("studio-edit");
    onNotice({ state: "success", title: t("已创建「{name}」。", { name: wf.name }) });
  }, [onNotice, setNavTab, t, writeRule]);

  const handleImportRule = useCallback(
    async (file: File) => {
      try {
        const imported = parseWorkflow(JSON.parse(await file.text()));
        const wf = imported.templateSetup || rulesRef.current.some((r) => r.id === imported.id) ? copyWorkflow(imported) : imported;
        const response = await fetch("/api/actuator/desktop/rules", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ workflow: wf, source: "import" }),
        });
        await requireSuccess(response, t("导入流程失败"));
        const saved: DesktopRuleRecord = await response.json();
        ruleWriteEpoch.current += 1;
        if (saved.workflow) detailCacheRef.current.set(saved.id, saved.workflow);
        setRules((current) => [saved, ...current.filter(({ id }) => id !== saved.id)]);
        if (wf.templateSetup && saved.workflow) {
          useWorkflowStore.getState().setCenterView("flow");
          openEditor(saved.workflow);
        }
        onNotice({ state: "success", title: t("已导入「{name}」。", { name: wf.name }) });
      } catch (error) {
        onNotice({
          state: "error",
          title:
            error instanceof SyntaxError
              ? t("文件不是有效的 JSON。")
              : error instanceof Error
                ? translateRuntimeMessage(error.message)
                : t("导入流程失败。"),
        });
      }
    },
    [onNotice, openEditor, t, translateRuntimeMessage],
  );

  const handleDuplicateRule = useCallback(
    async (rule: DesktopRuleRecord) => {
      try {
        const source = await resolveRuleWorkflow(rule);
        const copy = copyWorkflow(source);
        copy.name = t("{name} (副本)", { name: rule.name });
        const saved = await writeRule(copy, { source: "manual" });
        onNotice(
          saved
            ? { state: "success", title: t("已复制「{name}」。", { name: rule.name }) }
            : { state: "error", title: t("流程复制失败，请重试。") },
        );
      } catch (error) {
        onNotice({
          state: "error",
          title: error instanceof Error ? translateRuntimeMessage(error.message) : t("流程复制失败，请重试。"),
        });
      }
    },
    [onNotice, resolveRuleWorkflow, t, translateRuntimeMessage, writeRule],
  );

  const handleUseTemplate = useCallback(
    async (template: GFlowWorkflow) => {
      const workflow = copyWorkflow({ ...template, templateSetup: true });
      if (!template.templateSetup) {
        const nodes = structuredClone(workflow.nodes);
        const byId = new Map(nodes.map((node) => [node.id, node]));
        for (const node of nodes) makeLegacyTargetsExplicit(node.type, node.config);
        for (const { nodeId, key, kind } of getTemplateConfigBindings(nodes)) {
          const node = byId.get(nodeId)!;
          (node.templateSetup ??= []).push({ key, kind });
        }
        workflow.nodes = nodes;
      }
      if (!(await writeRule(workflow, { source: "import" }))) {
        onNotice({ state: "error", title: t("导入模板失败，请重试。") });
        return;
      }
      const state = useWorkflowStore.getState();
      state.setCenterView("flow");
      openEditor(workflow);
      onNotice({ state: "success", title: t("已导入「{name}」。", { name: workflow.name }) });
    },
    [onNotice, openEditor, t, writeRule],
  );

  const handleDeleteRule = useCallback(
    (rule: DesktopRuleRecord) => {
      const pending = ruleWrites.current.then(async () => {
        try {
          const response = await fetch(`/api/actuator/desktop/rules/${encodeURIComponent(rule.id)}`, { method: "DELETE" });
          await requireSuccess(response, t("流程删除失败"));
          ruleWriteEpoch.current += 1;
          invalidateDetail(rule.id);
          void useAgentChatStore.getState().deleteWorkflowHistory(rule.id);
          useWorkflowStore.getState().clearWorkflowRunState(rule.id);
          setRules((current) => current.filter(({ id }) => id !== rule.id));
          onSchedulesRefresh();
          onNotice({ state: "success", title: t("已删除「{name}」。", { name: rule.name }) });
          return true;
        } catch (error) {
          onNotice({
            state: "error",
            title: error instanceof Error ? translateRuntimeMessage(error.message) : t("流程删除失败，请重试。"),
          });
          return false;
        }
      });
      ruleWrites.current = pending;
      return pending;
    },
    [invalidateDetail, onNotice, onSchedulesRefresh, t, translateRuntimeMessage],
  );

  const handleExportRule = useCallback(
    async (rule: DesktopRuleRecord) => {
      try {
        const workflow = await resolveRuleWorkflow(rule);
        triggerJsonDownload(`${sanitizeFilename(rule.name)}.gflow.json`, workflow);
        onNotice({ state: "success", title: t("已导出「{name}」。", { name: rule.name }) });
      } catch (error) {
        onNotice({
          state: "error",
          title: error instanceof Error ? translateRuntimeMessage(error.message) : t("导出流程失败。"),
        });
      }
    },
    [onNotice, resolveRuleWorkflow, t, translateRuntimeMessage],
  );

  const handleBatchMeta = useCallback(
    async (payload: { ruleIds: string[]; groupName?: string; addTags?: string[]; setTags?: string[] }) => {
      const resp = await fetch("/api/actuator/desktop/rules/batch/meta", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await requireSuccess(resp, t("批量更新分组/标签失败"));
      const data = await resp.json();
      ruleWriteEpoch.current += 1;
      if (Array.isArray(data.rules)) {
        const byId = new Map<string, DesktopRuleRecord>(
          data.rules.map((r: DesktopRuleRecord) => [r.id, r]),
        );
        setRules((current) => current.map((item) => (byId.has(item.id) ? { ...item, ...byId.get(item.id)! } : item)));
      } else {
        await refreshRules();
      }
      onNotice({ state: "success", title: t("已更新 {count} 条流程的分组/标签。", { count: payload.ruleIds.length }) });
    },
    [onNotice, refreshRules, t],
  );

  const handleBatchDelete = useCallback(
    async (ruleIds: string[]) => {
      const resp = await fetch("/api/actuator/desktop/rules/batch/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ruleIds }),
      });
      await requireSuccess(resp, t("批量删除流程失败"));
      ruleWriteEpoch.current += 1;
      const deletedSet = new Set(ruleIds);
      for (const id of ruleIds) {
        invalidateDetail(id);
        void useAgentChatStore.getState().deleteWorkflowHistory(id);
        useWorkflowStore.getState().clearWorkflowRunState(id);
      }
      setRules((current) => current.filter((item) => !deletedSet.has(item.id)));
      onSchedulesRefresh();
      onNotice({ state: "success", title: t("已删除 {count} 条流程。", { count: ruleIds.length }) });
    },
    [invalidateDetail, onNotice, onSchedulesRefresh, t],
  );

  const handleBatchExport = useCallback(
    async (ruleIds: string[]) => {
      try {
        const workflows: GFlowWorkflow[] = [];
        for (const id of ruleIds) {
          const rule = rulesRef.current.find((r) => r.id === id);
          workflows.push(rule ? await resolveRuleWorkflow(rule) : await fetchRuleDetail(id));
        }
        triggerJsonDownload(`geefox-rules-export-${workflows.length}.json`, {
          exportedAt: new Date().toISOString(),
          count: workflows.length,
          workflows,
        });
        onNotice({ state: "success", title: t("已导出 {count} 条流程。", { count: workflows.length }) });
      } catch (error) {
        onNotice({
          state: "error",
          title: error instanceof Error ? translateRuntimeMessage(error.message) : t("批量导出失败。"),
        });
      }
    },
    [fetchRuleDetail, onNotice, resolveRuleWorkflow, t, translateRuntimeMessage],
  );

  const handleBatchRun = useCallback(
    async (ruleIds: string[]) => {
      let ok = 0;
      let failed = 0;
      for (const ruleId of ruleIds) {
        try {
          const resp = await fetch("/api/actuator/desktop/tasks/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ruleId }),
          });
          if (resp.ok) ok += 1;
          else failed += 1;
        } catch {
          failed += 1;
        }
      }
      onReloadTasks();
      if (ok > 0) {
        onNotice({
          state: "success",
          title:
            failed > 0
              ? t("已提交 {ok} 个任务（{failed} 个失败）", { ok, failed })
              : t("已批量提交 {ok} 个任务。", { ok }),
        });
      } else {
        onNotice({ state: "error", title: t("批量运行失败，请检查任务输入或运行环境。") });
      }
    },
    [onNotice, onReloadTasks, t],
  );

  const runDesktopWorkflowOperation = useCallback(
    async (operation: WorkflowOperation, originWorkflowId: string): Promise<WorkflowOperationResult> => {
      const state = useWorkflowStore.getState();
      if (state.manualRunWorkflowId === originWorkflowId || (state.isRunning && state.workflow.id === originWorkflowId)) {
        return { ok: false, error: t("请等待当前流程运行结束。") };
      }
      const liveMap = useAgentChatStore.getState().liveWorkflowsById;
      const summaryOfRule = (rule: DesktopRuleRecord) => {
        const live = liveMap[rule.id];
        if (live) return { id: live.id, name: live.name, nodeCount: live.nodes.length };
        if (state.workflow.id === rule.id) {
          return { id: state.workflow.id, name: state.workflow.name, nodeCount: state.workflow.nodes.length };
        }
        return { id: rule.id, name: rule.name, nodeCount: rule.nodeCount ?? rule.workflow?.nodes.length ?? 0 };
      };
      const summaryOf = (wf: GFlowWorkflow) => ({ id: wf.id, name: wf.name, nodeCount: wf.nodes.length });
      const currentActive = state.workflow;
      const currentRules = rulesRef.current;

      if (operation.action === "list") {
        return {
          ok: true,
          activeWorkflowId: originWorkflowId,
          workflows: currentRules.map(summaryOfRule),
        };
      }
      if (operation.action === "create") {
        const workflow = createWorkflow(operation.name?.trim() || undefined, true);
        if (!(await writeRule(workflow, { source: "agent" }))) {
          return { ok: false, error: t("新流程保存失败，请重试。") };
        }
        const latestState = useWorkflowStore.getState();
        if (navTabRef.current === "studio-edit" && latestState.workflow.id === originWorkflowId) {
          latestState.loadWorkflow(workflow, false);
          latestState.setCenterView("flow");
        }
        return { ok: true, activeWorkflowId: workflow.id, target: summaryOf(workflow), workflow };
      }

      const rule = currentRules.find(({ id }) => id === operation.workflowId);
      if (!rule) return { ok: false, error: t("没有找到指定流程，请重新查看流程列表。") };
      const target = await resolveRuleWorkflow(rule);

      if (operation.action === "open") {
        if ((state.activeAgentWorkflowIds[target.id] && target.id !== originWorkflowId) || target.id === state.manualRunWorkflowId) {
          return { ok: false, error: t("目标流程当前正在编排或运行中，请稍后再试。") };
        }
        const latestState = useWorkflowStore.getState();
        if (navTabRef.current === "studio-edit" && latestState.workflow.id === originWorkflowId) {
          if (latestState.workflow.id !== target.id) {
            latestState.loadWorkflow(target, false);
          }
          latestState.setCenterView("flow");
        }
        return { ok: true, activeWorkflowId: target.id, target: summaryOf(target), workflow: target };
      }

      if (operation.action === "rename") {
        const name = operation.name.trim();
        if (!name) return { ok: false, error: t("请填写新的流程名称。") };
        const renamed = { ...target, name };
        if (!(await writeRule(renamed, { source: "agent" }))) return { ok: false, error: t("流程重命名失败，请重试。") };
        const latestState = useWorkflowStore.getState();
        if (renamed.id === latestState.workflow.id) {
          latestState.updateWorkflowMeta({ name });
        }
        if (liveMap[renamed.id]) {
          useAgentChatStore.setState((s) => ({
            liveWorkflowsById: { ...s.liveWorkflowsById, [renamed.id]: renamed },
          }));
        }
        return { ok: true, activeWorkflowId: currentActive.id, target: summaryOf(renamed) };
      }

      if (rule.id === state.manualRunWorkflowId || (state.activeAgentWorkflowIds[rule.id] && rule.id !== originWorkflowId)) {
        return { ok: false, error: t("请等待目标流程编排或运行结束。") };
      }
      const deletingActive = rule.id === useWorkflowStore.getState().workflow.id && navTabRef.current === "studio-edit";
      if (!(await handleDeleteRule(rule))) {
        return { ok: false, error: t("流程删除失败，请重试。") };
      }
      if (deletingActive) {
        const latestState = useWorkflowStore.getState();
        const nextRule = rulesRef.current.find((entry) => entry.id !== rule.id);
        if (nextRule) {
          const nextWf = await resolveRuleWorkflow(nextRule);
          latestState.loadWorkflow(nextWf, false);
          latestState.setCenterView("flow");
        } else {
          latestState.clearCanvas();
          latestState.setCenterView("flow");
        }
      }
      const replacement = useWorkflowStore.getState().workflow;
      return { ok: true, activeWorkflowId: replacement.id, target: summaryOf(target), workflow: replacement };
    },
    [handleDeleteRule, navTabRef, resolveRuleWorkflow, t, writeRule],
  );

  const displayRules = useMemo(
    () =>
      rules.map((rule) => {
        const live = liveAgentWorkflows[rule.id];
        if (!live) return rule;
        return {
          ...rule,
          name: live.name,
          description: live.description ?? rule.description,
          nodeCount: live.nodes.length,
          workflow: live,
        };
      }),
    [rules, liveAgentWorkflows],
  );

  return {
    rules,
    setRules,
    displayRules,
    rulesRefreshing,
    ruleWriteEpoch,
    pendingRuleDelete,
    setPendingRuleDelete,
    deletingRule,
    setDeletingRule,
    refreshRules,
    fetchRuleDetail,
    resolveRuleWorkflow,
    writeRule,
    handleRuleUpdated,
    handleCreateRule,
    handleImportRule,
    handleDuplicateRule,
    handleUseTemplate,
    handleDeleteRule,
    handleExportRule,
    handleBatchMeta,
    handleBatchDelete,
    handleBatchExport,
    handleBatchRun,
    runDesktopWorkflowOperation,
  };
}

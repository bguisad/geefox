import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Modal } from "@arco-design/web-react";
import { Check, Download, FolderOpen, Save, Trash2, Upload } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { WorkflowThumbnail } from "@/components/WorkflowThumbnail";
import { copyWorkflow, deleteDraft, listDrafts, parseWorkflow, saveDraft, type WorkflowDraft } from "@/engine/workflowDrafts";
import type { GFlowWorkflow } from "@/protocol/types";
import { useWorkflowStore } from "@/store/useWorkflowStore";

export function WorkflowFiles({ busy, saveAnchor }: { busy: boolean; saveAnchor: HTMLElement | null }) {
  const fileInput = useRef<HTMLInputElement>(null);
  const files = useRef<HTMLDivElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const pending = useRef<GFlowWorkflow | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const skippingAutosave = useRef(false);
  const activeId = useWorkflowStore((state) => state.workflow.id);
  const [recent, setRecent] = useState<WorkflowDraft[] | null>(null);
  const [pendingDelete, setPendingDelete] = useState<GFlowWorkflow | null>(null);
  const [status, setStatus] = useState<"saving" | "saved" | "error" | null>(null);
  const [error, setError] = useState("");

  const persist = useCallback((workflow: GFlowWorkflow) => {
    window.clearTimeout(timer.current);
    try {
      const entries = saveDraft(workflow);
      if (pending.current?.id === workflow.id) pending.current = null;
      setStatus("saved");
      setRecent((current) => current === null ? null : entries);
    } catch {
      setStatus("error");
    }
  }, []);

  useEffect(() => {
    const flush = () => { if (pending.current) persist(pending.current); };
    const unsubscribe = useWorkflowStore.subscribe((current, previous) => {
      if (skippingAutosave.current || current.workflow === previous.workflow) return;
      if (pending.current && pending.current.id !== current.workflow.id) flush();
      pending.current = current.workflow;
      setStatus("saving");
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(flush, 300);
    });
    window.addEventListener("pagehide", flush);
    return () => {
      unsubscribe();
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [persist]);

  const menuOpen = recent !== null;
  useEffect(() => {
    if (!menuOpen || pendingDelete) return;
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !files.current?.contains(event.target)) setRecent(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      setRecent(null);
      menuButton.current?.focus();
    };
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("keydown", escape);
    };
  }, [menuOpen, pendingDelete]);

  const confirmDelete = () => {
    if (!pendingDelete || busy) return;
    try {
      const entries = deleteDraft(pendingDelete.id);
      if (pending.current?.id === pendingDelete.id) {
        pending.current = null;
        window.clearTimeout(timer.current);
      }
      const state = useWorkflowStore.getState();
      if (state.workflow.id === pendingDelete.id) {
        skippingAutosave.current = true;
        try {
          state.clearCanvas();
          state.setCenterView("flow");
        } finally {
          skippingAutosave.current = false;
        }
        setStatus(null);
      }
      useWorkflowStore.setState(({ past, future }) => ({
        past: past.filter((workflow) => workflow.id !== pendingDelete.id),
        future: future.filter((workflow) => workflow.id !== pendingDelete.id),
      }));
      setRecent(entries);
      setError("");
      setPendingDelete(null);
      requestAnimationFrame(() => menuButton.current?.focus());
    } catch {
      setError("删除失败，请检查浏览器存储后重试。");
      setPendingDelete(null);
    }
  };

  const download = () => {
    const { workflow } = useWorkflowStore.getState();
    const url = URL.createObjectURL(new Blob([JSON.stringify(workflow, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${workflow.id}.json`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const importFile = async (file: File) => {
    try {
      const imported = parseWorkflow(JSON.parse(await file.text()));
      const state = useWorkflowStore.getState();
      if (state.isRunning || state.agentStreaming) return;
      let collision = imported.id === state.workflow.id;
      try { collision ||= listDrafts().some(({ workflow }) => workflow.id === imported.id); }
      catch { /* Import can proceed when local storage is unavailable. */ }
      state.loadWorkflow(collision ? copyWorkflow(imported) : imported);
      state.setCenterView("flow");
      setRecent(null);
    } catch (cause) {
      setError(cause instanceof SyntaxError ? "文件不是有效的 JSON。" : cause instanceof Error ? cause.message : "导入失败。");
    }
  };

  const saveStatus = status === "saved" ? "已保存到此浏览器" : status === "saving" ? "正在保存"
    : status === "error" ? "保存失败，请重试或导出 JSON。" : "";

  return <div ref={files} className="workflow-files">
    {saveAnchor && createPortal(<>
      <StudioButton className="studio-button workflow-save-button" disabled={busy} data-save-state={status}
        aria-label="保存流程" title={saveStatus || "保存流程"} onClick={() => persist(useWorkflowStore.getState().workflow)}>
        {status === "saved" ? <Check size={14} /> : <Save size={14} />}<span>保存流程</span>
      </StudioButton>
      <span className="sr-only" aria-live="polite">{saveStatus}</span>
    </>, saveAnchor)}
    <StudioButton ref={menuButton} className="studio-button" disabled={busy} title="管理工作流" aria-label="流程"
      aria-expanded={menuOpen} aria-controls="workflow-file-list" onClick={() => {
        setError("");
        if (menuOpen) { setRecent(null); return; }
        try { setRecent(listDrafts()); }
        catch { setRecent([]); setError("无法读取浏览器草稿，仍可导入或导出 JSON。"); }
      }}>
      <FolderOpen size={15} /><span>流程</span>
    </StudioButton>
    <input ref={fileInput} hidden type="file" accept=".json,application/json" aria-label="选择工作流 JSON"
      onChange={(event) => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = "";
        setError("");
        if (file) void importFile(file);
      }} />
    {recent && <section id="workflow-file-list" className="workflow-files-menu" aria-label="工作流文件">
      <div className="workflow-files-heading">
        <h2>我的流程</h2>
        <StudioButton className="studio-icon-button" aria-label="导入 JSON" disabled={busy} onClick={() => fileInput.current?.click()}>
          <Upload size={15} />
        </StudioButton>
        <StudioButton className="studio-icon-button" aria-label="导出当前流程 JSON" disabled={busy} onClick={download}>
          <Download size={15} />
        </StudioButton>
      </div>
      {error && <p role="alert" className="workflow-files-error">{error}</p>}
      {!recent.length && <p className="workflow-files-empty">暂无已保存的流程</p>}
      <ul>
        {recent.map(({ workflow, savedAt }) => {
          const name = workflow.name || "未命名流程";
          const date = new Date(savedAt);
          return <li key={workflow.id} data-active={workflow.id === activeId}>
            <StudioButton className="workflow-file-row" disabled={busy} onClick={() => {
              const state = useWorkflowStore.getState();
              if (state.workflow.id !== workflow.id) state.loadWorkflow(workflow);
              state.setCenterView("flow");
              setRecent(null);
            }}>
              <WorkflowThumbnail workflow={workflow} />
              <span className="workflow-file-info">
                <strong data-tooltip={name}>{name}</strong>
                <time dateTime={date.toISOString()}>{date.toLocaleString()}</time>
              </span>
            </StudioButton>
            <StudioButton className="studio-icon-button workflow-delete-button" aria-label={`删除流程 ${name}`} title="删除流程"
              disabled={busy} onClick={() => setPendingDelete(workflow)}><Trash2 size={15} /></StudioButton>
          </li>;
        })}
      </ul>
    </section>}
    {pendingDelete && <Modal visible title="删除流程" className="workbench-modal workflow-delete-dialog"
      onCancel={() => setPendingDelete(null)} focusLock autoFocus
      footer={<div className="workflow-delete-actions">
        <StudioButton className="studio-button" onClick={() => setPendingDelete(null)}>取消</StudioButton>
        <StudioButton className="studio-button workflow-delete-confirm" disabled={busy} onClick={confirmDelete}>删除流程</StudioButton>
      </div>}>
      <p>「{pendingDelete.name || "未命名流程"}」将从此浏览器删除。</p>
    </Modal>}
  </div>;
}

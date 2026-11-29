import { useEffect, useState } from "react";
import { Input } from "@arco-design/web-react";
import { Eye, Loader2, Maximize2, Minimize2, Play, ShieldAlert, X } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { useWorkflowStore } from "@/store/useWorkflowStore";

export function HumanCheckpointOverlay() {
  const checkpoint = useWorkflowStore((s) => s.activeHumanCheckpoint);
  const centerView = useWorkflowStore((s) => s.centerView);
  const setCenterView = useWorkflowStore((s) => s.setCenterView);
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [minimized, setMinimized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!checkpoint) {
      setFormValues({});
      setMinimized(false);
      setError("");
      setBusy(false);
      return;
    }
    const defaults: Record<string, string> = {};
    for (const field of checkpoint.inputFields ?? []) {
      if (field.key) defaults[field.key] = String(field.default ?? "");
    }
    setFormValues(defaults);
    setError("");
    setBusy(false);
    if (checkpoint.openBrowserView) {
      setCenterView("browser");
      setMinimized((checkpoint.inputFields?.length ?? 0) === 0);
    } else {
      setMinimized(false);
    }
  }, [checkpoint?.checkpointId]);

  if (!checkpoint) return null;

  const resolve = async (action: "resume" | "cancel") => {
    setBusy(true);
    setError("");
    try {
      const resp = await fetch(`/api/actuator/human-checkpoints/${encodeURIComponent(checkpoint.checkpointId)}/resolve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, userInputs: formValues }),
      });
      if (!resp.ok) {
        const data = await resp.json().catch(() => null);
        throw new Error(data?.detail || `提交失败（HTTP ${resp.status}）`);
      }
      useWorkflowStore.setState({ activeHumanCheckpoint: null });
      window.dispatchEvent(new CustomEvent("geefox:human-checkpoint-resolved", { detail: { checkpointId: checkpoint.checkpointId, action } }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法联系执行器继续流程。");
    } finally {
      setBusy(false);
    }
  };

  const openLiveBrowser = () => {
    setCenterView("browser");
    setMinimized(true);
  };

  return (
    <div className="human-checkpoint-layer" role="region" aria-label={checkpoint.title || "等待人工完成操作"}>
      {minimized ? (
        <div className="human-checkpoint-bar">
          <div className="human-checkpoint-bar-info" data-tooltip={checkpoint.instructions || checkpoint.title}>
            <ShieldAlert size={16} className="human-checkpoint-icon" />
            <strong>{checkpoint.title || "等待人工完成操作"}</strong>
            {checkpoint.nodeLabel && <span>· {checkpoint.nodeLabel}</span>}
          </div>
          {error && <span className="human-checkpoint-bar-error" role="alert">{error}</span>}
          <div className="human-checkpoint-bar-actions">
            {checkpoint.openBrowserView && centerView !== "browser" && (
              <StudioButton type="button" className="studio-button" disabled={busy} onClick={openLiveBrowser}>
                <Eye size={13} /><span>查看实时浏览器</span>
              </StudioButton>
            )}
            <StudioButton type="button" className="studio-button" disabled={busy} onClick={() => setMinimized(false)}>
              <Maximize2 size={13} /><span>展开详情</span>
            </StudioButton>
            <StudioButton type="button" className="studio-button" disabled={busy} onClick={() => void resolve("cancel")}>
              <X size={13} /><span>中止流程</span>
            </StudioButton>
            <StudioButton type="button" className="studio-button primary-button" disabled={busy} onClick={() => void resolve("resume")}>
              {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
              <span>已完成操作，继续执行</span>
            </StudioButton>
          </div>
        </div>
      ) : (
        <section className="human-checkpoint-card">
          <header className="human-checkpoint-card-head">
            <div className="human-checkpoint-card-title">
              <ShieldAlert size={17} className="human-checkpoint-icon" />
              <span>{checkpoint.title || "等待人工完成操作"}</span>
            </div>
            <StudioButton
              type="button"
              className="studio-icon-button"
              aria-label="收起为悬浮条"
              title="收起为底部悬浮条，不遮挡操作画面"
              onClick={() => setMinimized(true)}
            >
              <Minimize2 size={15} />
            </StudioButton>
          </header>

          <div className="human-checkpoint-body">
            {checkpoint.nodeLabel && (
              <div className="human-checkpoint-meta">
                <span>当前节点：<strong>{checkpoint.nodeLabel}</strong></span>
                {checkpoint.pageUrl && <code data-tooltip={checkpoint.pageUrl}>{checkpoint.pageUrl}</code>}
              </div>
            )}
            {checkpoint.instructions && (
              <p className="human-checkpoint-instructions">{checkpoint.instructions}</p>
            )}
            {(checkpoint.inputFields?.length ?? 0) > 0 && (
              <div className="human-checkpoint-fields">
                {checkpoint.inputFields.map((field) => (
                  <label key={field.key} className="human-checkpoint-field">
                    <span>{field.label || field.key}{field.required && " *"}</span>
                    <Input
                      value={formValues[field.key] ?? ""}
                      placeholder={field.placeholder}
                      onChange={(val) => setFormValues((prev) => ({ ...prev, [field.key]: val }))}
                    />
                  </label>
                ))}
              </div>
            )}
            {error && <p className="text-xs text-rose-400" role="alert">{error}</p>}
          </div>

          <footer className="human-checkpoint-card-footer">
            {checkpoint.openBrowserView && (
              <StudioButton type="button" className="studio-button" disabled={busy} onClick={openLiveBrowser}>
                <Eye size={14} /><span>查看实时浏览器</span>
              </StudioButton>
            )}
            <div className="human-checkpoint-card-actions">
              <StudioButton type="button" className="studio-button" disabled={busy} onClick={() => void resolve("cancel")}>
                <X size={14} /><span>中止流程</span>
              </StudioButton>
              <StudioButton type="button" className="studio-button primary-button" disabled={busy} onClick={() => void resolve("resume")}>
                {busy ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
                <span>已完成操作，继续执行</span>
              </StudioButton>
            </div>
          </footer>
        </section>
      )}
    </div>
  );
}

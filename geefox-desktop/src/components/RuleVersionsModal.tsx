import { useEffect, useState } from "react";
import { Modal } from "@arco-design/web-react";
import { Download, History, Loader2, RotateCcw } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { useI18n } from "@/i18n";
import { DesktopRuleThumbnail } from "../DesktopRuleThumbnail";
import type { OperationNotice } from "../DesktopNotice";
import type { DesktopRuleRecord, DesktopRuleVersion } from "../desktopTypes";

function sourceMeta(source: string, t: (k: string) => string): { label: string; cls: string } {
  switch (source) {
    case "agent":
      return { label: t("Agent 修改"), cls: "desktop-badge desktop-badge-agent" };
    case "import":
      return { label: t("导入"), cls: "desktop-badge desktop-badge-accent" };
    case "rollback":
      return { label: t("回滚"), cls: "desktop-badge desktop-badge-warning" };
    case "baseline":
      return { label: t("基线快照"), cls: "desktop-badge desktop-badge-neutral" };
    default:
      return { label: t("手动保存"), cls: "desktop-badge desktop-badge-neutral" };
  }
}

export function RuleVersionsModal({
  rule,
  onClose,
  onBeforeRollback,
  onRolledBack,
  onNotice,
}: {
  rule: Pick<DesktopRuleRecord, "id" | "name">;
  onClose: () => void;
  onBeforeRollback?: () => Promise<void>;
  onRolledBack: (updated: DesktopRuleRecord) => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t, formatDateTime, translateRuntimeMessage } = useI18n();
  const [versions, setVersions] = useState<DesktopRuleVersion[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmTarget, setConfirmTarget] = useState<DesktopRuleVersion | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    fetch(`/api/actuator/desktop/rules/${encodeURIComponent(rule.id)}/versions`, {
      cache: "no-store",
      signal: controller.signal,
    })
      .then(async (resp) => {
        if (!resp.ok) {
          const data = await resp.json().catch(() => null);
          throw new Error(data?.detail || t("读取版本历史失败"));
        }
        return resp.json();
      })
      .then((data) => {
        if (!controller.signal.aborted) setVersions(data.versions ?? []);
      })
      .catch((err) => {
        if (!controller.signal.aborted && err?.name !== "AbortError") {
          setError(err instanceof Error ? translateRuntimeMessage(err.message) : t("读取版本历史失败"));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [rule.id, t, translateRuntimeMessage]);

  const handleRollback = async (ver: DesktopRuleVersion) => {
    setBusyId(ver.id);
    setError("");
    try {
      await onBeforeRollback?.();
      const resp = await fetch(
        `/api/actuator/desktop/rules/${encodeURIComponent(rule.id)}/versions/${encodeURIComponent(ver.id)}/rollback`,
        { method: "POST" },
      );
      if (!resp.ok) {
        const data = await resp.json().catch(() => null);
        throw new Error(data?.detail || t("回滚版本失败"));
      }
      const updated: DesktopRuleRecord = await resp.json();
      setConfirmTarget(null);
      onRolledBack(updated);
      onNotice({
        state: "success",
        title: t("已回滚至 v{version}（生成新版本 v{next}）", {
          version: ver.version,
          next: updated.currentVersion ?? ver.version + 1,
        }),
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? translateRuntimeMessage(err.message) : t("回滚版本失败"));
    } finally {
      setBusyId(null);
    }
  };

  const handleExport = async (ver: DesktopRuleVersion) => {
    setBusyId(ver.id);
    try {
      const resp = await fetch(
        `/api/actuator/desktop/rules/${encodeURIComponent(rule.id)}/versions/${encodeURIComponent(ver.id)}`,
        { cache: "no-store" },
      );
      if (!resp.ok) throw new Error(t("导出版本失败"));
      const detail: DesktopRuleVersion = await resp.json();
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(detail.workflow, null, 2)], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = `${rule.id}.v${ver.version}.gflow.json`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotice({ state: "success", title: t("已导出 v{version} 流程文件。", { version: ver.version }) });
    } catch (err) {
      setError(err instanceof Error ? translateRuntimeMessage(err.message) : t("导出版本失败"));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <Modal
        visible
        alignCenter
        focusLock
        autoFocus
        className="workbench-modal desktop-versions-modal"
        getChildrenPopupContainer={() => document.body}
        title={(
          <span className="inline-flex items-center gap-2">
            <History size={16} className="text-[var(--accent)]" />
            <span>{t("版本历史")} · {rule.name}</span>
          </span>
        )}
        onCancel={onClose}
        footer={(
          <div className="workflow-delete-actions">
            <StudioButton className="studio-button" onClick={onClose}>{t("关闭")}</StudioButton>
          </div>
        )}
      >
        <p className="desktop-versions-hint">
          {t("手动保存、退出流程编辑或 Agent 完成一次编排时会自动保存版本快照（每条流程保留最近 20 个版本）。回滚会生成一个新版本，不会丢失当前修改。")}
        </p>
        {error && <div className="desktop-version-error" role="alert">{error}</div>}
        {loading ? (
          <div className="desktop-view-loading" role="status">
            <Loader2 size={16} className="animate-spin" />
            <span>{t("正在读取版本历史…")}</span>
          </div>
        ) : versions.length === 0 ? (
          <p className="desktop-rules-empty">{t("暂无版本快照。")}</p>
        ) : (
          <ul className="desktop-version-list">
            {versions.map((ver, idx) => {
              const badge = sourceMeta(ver.source, t);
              const isCurrent = idx === 0;
              return (
                <li key={ver.id} className="desktop-version-item" data-current={isCurrent ? "true" : undefined}>
                  <div className="desktop-version-thumb">
                    <DesktopRuleThumbnail workflow={ver.workflowPreview} />
                  </div>
                  <div className="desktop-version-body">
                    <div className="desktop-version-title-row">
                      <strong className="tabular-nums">v{ver.version}</strong>
                      <span className={badge.cls}>{badge.label}</span>
                      {isCurrent && <span className="desktop-badge desktop-badge-success">{t("当前版本")}</span>}
                      <span className="desktop-version-meta">{t("{count} 个节点", { count: ver.nodeCount })}</span>
                    </div>
                    <div className="desktop-version-sub">
                      <span>{ver.name}</span>
                      {ver.note && <span className="desktop-version-note">· {ver.note}</span>}
                    </div>
                    <time className="desktop-version-time">{formatDateTime(ver.createdAt)}</time>
                  </div>
                  <div className="desktop-version-actions">
                    <StudioButton
                      className="studio-icon-button"
                      data-tooltip={t("导出此版本 JSON")}
                      aria-label={t("导出 v{version} JSON", { version: ver.version })}
                      disabled={busyId === ver.id}
                      onClick={() => void handleExport(ver)}
                    >
                      <Download size={14} />
                    </StudioButton>
                    {!isCurrent && (
                      <StudioButton
                        className="studio-button"
                        disabled={busyId !== null}
                        onClick={() => setConfirmTarget(ver)}
                      >
                        <RotateCcw size={13} />
                        <span>{t("回滚")}</span>
                      </StudioButton>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Modal>
      {confirmTarget && (
        <Modal
          visible
          alignCenter
          focusLock
          className="workbench-modal"
          title={t("确认回滚到 v{version}？", { version: confirmTarget.version })}
          onCancel={() => { if (!busyId) setConfirmTarget(null); }}
          footer={(
            <div className="workflow-delete-actions">
              <StudioButton className="studio-button" disabled={Boolean(busyId)} onClick={() => setConfirmTarget(null)}>
                {t("取消")}
              </StudioButton>
              <StudioButton
                className="studio-button primary-button"
                disabled={Boolean(busyId)}
                onClick={() => void handleRollback(confirmTarget)}
              >
                {busyId ? t("回滚中…") : t("确认回滚")}
              </StudioButton>
            </div>
          )}
        >
          <p className="text-[13px] text-[var(--muted)] m-0">
            {t("将把「{name}」恢复为 v{version} 的流程结构，并作为新的版本记录保存，当前版本仍可在历史中找回。", {
              name: rule.name,
              version: confirmTarget.version,
            })}
          </p>
        </Modal>
      )}
    </>
  );
}

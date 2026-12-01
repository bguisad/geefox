import { useState } from "react";
import { Modal } from "@arco-design/web-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Download,
  ExternalLink,
  FolderOpen,
  LoaderCircle,
  RefreshCw,
  Sparkles,
  X,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import {
  formatBytes,
  type DesktopUpdaterState,
  type DesktopUpdateRuntimeInfo,
  type UpdateNetworkMode,
} from "./updatePreferences";

interface UpdateModalProps {
  visible: boolean;
  state: DesktopUpdaterState;
  runtime: DesktopUpdateRuntimeInfo;
  installing: boolean;
  onClose: () => void;
  onCheck: (overrideNetwork?: UpdateNetworkMode) => void;
  onDownload: () => void;
  onCancelDownload: () => void;
  onInstall: () => void;
  onSkipVersion: (version: string) => void;
  onSwitchNetworkAndRetry: () => void;
  onOpenExternal: (url: string) => void;
  onRevealInstaller: (filePath: string) => void;
}

export function UpdateModal({
  visible,
  state,
  runtime,
  installing,
  onClose,
  onCheck,
  onDownload,
  onCancelDownload,
  onInstall,
  onSkipVersion,
  onSwitchNetworkAndRetry,
  onOpenExternal,
  onRevealInstaller,
}: UpdateModalProps) {
  const [showErrorDetail, setShowErrorDetail] = useState(false);

  const isChecking = state.status === "checking";
  const isDownloading = state.status === "downloading";
  const isVerifying = state.status === "verifying";
  const isReady = state.status === "ready";
  const isAvailable = state.status === "available";
  const isUpToDate = state.status === "up_to_date";
  const isError = state.status === "error";
  const latest = state.latest;
  const currentVersion = runtime.version || state.currentVersion;
  const otherModeLabel = state.networkMode === "system" ? "直连" : "跟随系统代理";

  const title = isError
    ? "检查更新失败"
    : isDownloading || isVerifying
      ? "正在下载新版本"
      : isReady
        ? "新版本已准备就绪"
        : isUpToDate
          ? "当前已是最新版本"
          : "发现 GeeFox Desktop 新版本";

  const notesBody = latest?.notesZh || latest?.notesEn || "";
  const formattedDate = latest?.publishedAt
    ? new Date(latest.publishedAt).toLocaleDateString()
    : "";

  const footer = (() => {
    if (isDownloading || isVerifying) {
      return (
        <div className="desktop-update-footer">
          <StudioButton className="studio-button" disabled={isVerifying} onClick={onCancelDownload}>
            <span>取消下载</span>
          </StudioButton>
          <StudioButton className="studio-button primary-button" onClick={onClose}>
            <span>后台下载</span>
          </StudioButton>
        </div>
      );
    }
    if (isReady && state.installerPath) {
      return (
        <div className="desktop-update-footer">
          <StudioButton className="studio-button" onClick={() => onRevealInstaller(state.installerPath!)}>
            <FolderOpen size={14} aria-hidden="true" />
            <span>打开所在目录</span>
          </StudioButton>
          <div className="flex items-center gap-2">
            <StudioButton className="studio-button" disabled={installing} onClick={onClose}>
              <span>稍后</span>
            </StudioButton>
            <StudioButton className="studio-button primary-button" disabled={installing} onClick={onInstall}>
              {installing && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
              <span>{installing ? "正在准备…" : "立即更新"}</span>
            </StudioButton>
          </div>
        </div>
      );
    }
    if (isError) {
      return (
        <div className="desktop-update-footer">
          <StudioButton
            className="studio-button"
            onClick={() => onOpenExternal(latest?.releaseUrl || "https://github.com/gee-fox/geefox/releases")}
          >
            <ExternalLink size={14} aria-hidden="true" />
            <span>前往 GitHub Releases</span>
          </StudioButton>
          <div className="flex items-center gap-2">
            <StudioButton className="studio-button" onClick={onSwitchNetworkAndRetry}>
              <span>改用{otherModeLabel}重试</span>
            </StudioButton>
            <StudioButton
              className="studio-button primary-button"
              onClick={() => (latest && !state.error?.includes("检查更新") ? onDownload() : onCheck())}
            >
              <RefreshCw size={14} aria-hidden="true" />
              <span>重试</span>
            </StudioButton>
          </div>
        </div>
      );
    }
    if (isAvailable && latest) {
      return (
        <div className="desktop-update-footer">
          <StudioButton className="studio-button" onClick={() => onSkipVersion(latest.version)}>
            <span>跳过此版本</span>
          </StudioButton>
          <div className="flex items-center gap-2">
            <StudioButton className="studio-button" onClick={onClose}>
              <span>稍后提醒</span>
            </StudioButton>
            <StudioButton className="studio-button primary-button" onClick={onDownload}>
              <Download size={14} aria-hidden="true" />
              <span>立即下载</span>
            </StudioButton>
          </div>
        </div>
      );
    }
    return (
      <div className="desktop-update-footer">
        <StudioButton
          className="studio-button"
          onClick={() => onOpenExternal("https://github.com/gee-fox/geefox/releases")}
        >
          <ExternalLink size={14} aria-hidden="true" />
          <span>查看全部版本</span>
        </StudioButton>
        <div className="flex items-center gap-2">
          <StudioButton className="studio-button" disabled={isChecking} onClick={() => onCheck()}>
            {isChecking && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
            <span>{isChecking ? "检查中…" : "重新检查"}</span>
          </StudioButton>
          <StudioButton className="studio-button primary-button" onClick={onClose}>
            <span>关闭</span>
          </StudioButton>
        </div>
      </div>
    );
  })();

  return (
    <Modal
      visible={visible}
      alignCenter
      className="workbench-modal desktop-update-modal"
      title={title}
      onCancel={onClose}
      focusLock
      autoFocus
      footer={footer}
    >
      <div className="desktop-update-body">
        {latest ? (
          <div className="desktop-update-hero">
            <div className="desktop-update-versions">
              <span className="desktop-badge desktop-badge-neutral tabular-nums">v{currentVersion}</span>
              <ArrowRight size={14} className="text-[var(--muted)]" aria-hidden="true" />
              <span className="desktop-badge desktop-badge-accent tabular-nums">
                <Sparkles size={12} aria-hidden="true" />
                <span>v{latest.version}</span>
              </span>
              {formattedDate && <span className="text-xs text-[var(--muted)]">{formattedDate}</span>}
            </div>
            <div className="desktop-update-meta-line">
              <span className="truncate" title={latest.asset.file}>{latest.asset.file}</span>
              {latest.asset.size > 0 && (
                <span className="shrink-0 tabular-nums">{formatBytes(latest.asset.size)}</span>
              )}
            </div>
          </div>
        ) : (
          <div className="desktop-update-hero">
            <div className="desktop-update-versions">
              <span className="desktop-badge desktop-badge-neutral tabular-nums">当前版本 v{currentVersion}</span>
              <span className="text-xs text-[var(--muted)]">目标平台：{runtime.targetKey}</span>
            </div>
          </div>
        )}

        {isChecking && (
          <div className="desktop-update-status-card">
            <LoaderCircle size={16} className="motion-safe:animate-spin text-[var(--accent)]" aria-hidden="true" />
            <span>正在连接 GitHub Releases 检查最新版本（{state.networkMode === "direct" ? "直连" : "跟随系统代理"}）…</span>
          </div>
        )}

        {isUpToDate && (
          <div className="desktop-update-status-card" data-tone="success">
            <CheckCircle2 size={16} className="text-[var(--ok)] shrink-0" aria-hidden="true" />
            <span>当前运行的 v{currentVersion} 已是最新正式版本。</span>
          </div>
        )}

        {isError && state.error && (
          <div className="desktop-update-error-card" role="alert">
            <div className="flex items-start gap-2">
              <AlertTriangle size={16} className="text-[var(--danger)] shrink-0 mt-0.5" aria-hidden="true" />
              <div className="min-w-0 flex-1 space-y-1">
                <div className="font-semibold text-[var(--fg)]">{state.error}</div>
                <div className="text-xs text-[var(--muted)]">
                  当前网络策略：{state.networkMode === "system" ? "跟随系统代理" : "直连"}；可尝试切换为「{otherModeLabel}」或前往 GitHub Releases 手动下载。
                </div>
                {state.errorDetail && (
                  <div>
                    <button
                      type="button"
                      className="text-xs text-[var(--accent)] underline cursor-pointer bg-transparent border-0 p-0"
                      onClick={() => setShowErrorDetail((v) => !v)}
                    >
                      {showErrorDetail ? "收起错误详情" : "查看错误详情"}
                    </button>
                    {showErrorDetail && (
                      <pre className="desktop-update-error-detail">{state.errorDetail}</pre>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {(isDownloading || isVerifying) && (
          <div className="desktop-update-progress-card">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-[var(--fg)]">
                {isVerifying
                  ? "正在校验安装包 SHA-256 完整性…"
                  : state.retryAttempt > 0
                    ? `网络波动，正在进行第 ${state.retryAttempt}/${state.retryTotal} 次断点续传…`
                    : "正在从 GitHub 下载安装包…"}
              </span>
              <span className="tabular-nums font-semibold text-[var(--accent)]">{state.percent}%</span>
            </div>
            <div
              className="desktop-update-progress-track"
              role="progressbar"
              aria-label="更新下载进度"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={state.percent}
            >
              <div className="desktop-update-progress-fill" style={{ width: `${state.percent}%` }} />
            </div>
            <div className="flex items-center justify-between text-xs text-[var(--muted)] tabular-nums">
              <span>
                {formatBytes(state.downloadedBytes)} / {formatBytes(state.totalBytes || latest?.asset.size || 0)}
              </span>
              <span>{state.speedBytesPerSec > 0 ? `${formatBytes(state.speedBytesPerSec)}/s` : "准备中…"}</span>
            </div>
          </div>
        )}

        {isReady && (
          <div className="desktop-update-status-card" data-tone="success">
            <CheckCircle2 size={16} className="text-[var(--ok)] shrink-0 mt-0.5" aria-hidden="true" />
            <div className="space-y-1 text-xs">
              <div className="font-semibold text-[var(--fg)]">
                安装包已下载并校验通过，点击「立即更新」将优雅退出当前应用并直接启动安装程序。
              </div>
              {runtime.macosTranslocated && (
                <div className="text-[var(--warning)]">
                  检测到当前正从临时只读目录运行（AppTranslocation），打开磁盘映像后请拖动覆盖「应用程序」目录后再启动。
                </div>
              )}
              {runtime.platform === "linux" && runtime.installKind === "deb" && (
                <div className="text-[var(--muted)]">
                  Linux `.deb` 安装包需要系统提权安装，点击后将打开安装包所在目录，可执行 `sudo apt install ./{latest?.asset.file}` 完成升级。
                </div>
              )}
            </div>
          </div>
        )}

        {notesBody && (
          <div className="desktop-update-notes">
            <div className="desktop-update-notes-label">更新说明</div>
            <div className="desktop-update-notes-content">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{notesBody}</ReactMarkdown>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}

interface UpdateActiveTasksModalProps {
  visible: boolean;
  activeTaskCount: number;
  stoppingTasks: boolean;
  onCancel: () => void;
  onConfirmStopAndUpdate: () => void;
}

export function UpdateActiveTasksModal({
  visible,
  activeTaskCount,
  stoppingTasks,
  onCancel,
  onConfirmStopAndUpdate,
}: UpdateActiveTasksModalProps) {
  return (
    <Modal
      visible={visible}
      alignCenter
      className="workbench-modal desktop-update-confirm-modal"
      title="确认继续更新"
      closable={!stoppingTasks}
      maskClosable={!stoppingTasks}
      escToExit={!stoppingTasks}
      focusLock
      autoFocus
      onCancel={() => {
        if (!stoppingTasks) onCancel();
      }}
      footer={
        <div className="workflow-delete-actions">
          <StudioButton className="studio-button" disabled={stoppingTasks} onClick={onCancel}>
            <span>取消</span>
          </StudioButton>
          <StudioButton className="studio-button primary-button" disabled={stoppingTasks} onClick={onConfirmStopAndUpdate}>
            {stoppingTasks && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
            <span>{stoppingTasks ? "正在结束任务…" : "更新"}</span>
          </StudioButton>
        </div>
      }
    >
      <div className="space-y-2">
        <p className="m-0 font-semibold text-[var(--fg)]">
          当前有进行中的任务，是否结束任务继续更新？
        </p>
        <p className="m-0 text-xs text-[var(--muted)]">
          当前仍有 {activeTaskCount} 个运行中、排队中或已暂停的任务。点击「更新」将先中止这些任务并安全关闭后台浏览器进程，随后启动新版本安装包；点击「取消」将继续保留任务运行。
        </p>
      </div>
    </Modal>
  );
}

interface UpdateReadyToastProps {
  version: string;
  onLater: () => void;
  onInstallNow: () => void;
}

export function UpdateReadyToast({ version, onLater, onInstallNow }: UpdateReadyToastProps) {
  return (
    <div className="desktop-update-toast" role="status" aria-live="polite">
      <div className="desktop-update-toast-icon">
        <Sparkles size={15} aria-hidden="true" />
      </div>
      <div className="desktop-update-toast-copy">
        <strong>v{version} 新版本已就绪</strong>
        <span>点击即可退出并启动更新安装包</span>
      </div>
      <div className="desktop-update-toast-actions">
        <StudioButton className="studio-button" onClick={onLater}>
          <span>稍后</span>
        </StudioButton>
        <StudioButton className="studio-button primary-button" onClick={onInstallNow}>
          <span>立即更新</span>
        </StudioButton>
      </div>
      <StudioButton className="studio-icon-button" aria-label="暂不提醒" onClick={onLater}>
        <X size={14} />
      </StudioButton>
    </div>
  );
}

interface VersionJumpModalProps {
  visible: boolean;
  previousVersion: string;
  currentVersion: string;
  onClose: () => void;
  onOpenReleases: () => void;
}

export function VersionJumpModal({
  visible,
  previousVersion,
  currentVersion,
  onClose,
  onOpenReleases,
}: VersionJumpModalProps) {
  return (
    <Modal
      visible={visible}
      alignCenter
      className="workbench-modal"
      title={`已成功更新至 v${currentVersion}`}
      onCancel={onClose}
      footer={
        <div className="workflow-delete-actions">
          <StudioButton className="studio-button" onClick={onOpenReleases}>
            <ExternalLink size={14} aria-hidden="true" />
            <span>查看发布说明</span>
          </StudioButton>
          <StudioButton className="studio-button primary-button" onClick={onClose}>
            <span>开始使用</span>
          </StudioButton>
        </div>
      }
    >
      <p className="m-0 text-sm text-[var(--fg)]">
        GeeFox Desktop 已从 <strong>v{previousVersion}</strong> 升级到 <strong>v{currentVersion}</strong>，所有工作流、任务历史与代理配置均已保留。
      </p>
    </Modal>
  );
}

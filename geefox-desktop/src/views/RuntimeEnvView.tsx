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

export function RuntimeEnvView({
  runtimes,
  bootstrapLive,
  onSetDefault,
  onUpdateRuntime,
  onProbeRuntime,
  onRefreshBootstrap,
  onNotice,
}: {
  runtimes: DesktopRuntimeProfile[];
  bootstrapLive: boolean;
  onSetDefault: (runtimeId: string) => Promise<void>;
  onUpdateRuntime: (runtimeId: string, patch: Partial<DesktopRuntimeProfile>) => Promise<void>;
  onProbeRuntime: (runtimeId: string) => Promise<DesktopRuntimeProfile>;
  onRefreshBootstrap: () => Promise<boolean>;
  onNotice: (notice: OperationNotice) => void;
}) {
  const { t, locale, translateRuntimeMessage } = useI18n();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [probing, setProbing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, Partial<DesktopRuntimeProfile>>>({});
  const [manualConfigIds, setManualConfigIds] = useState<Record<string, boolean>>({});
  const [cloakInstall, setCloakInstall] = useState<CloakInstallStatus | null>(null);
  const [pickingField, setPickingField] = useState<"executable" | "profile" | null>(null);
  const [resettingSeed, setResettingSeed] = useState(false);
  const [extStatus, setExtStatus] = useState<ExtensionBridgeStatus | null>(null);
  const [pairingExt, setPairingExt] = useState(false);
  const [disconnectingExt, setDisconnectingExt] = useState(false);
  const [copiedExtPath, setCopiedExtPath] = useState(false);
  const prevInstallState = useRef<CloakInstallStatus["state"] | null>(null);
  const defaultRuntime = runtimes.find((r) => r.isDefault) || runtimes[0];
  const current = (selectedId ? runtimes.find((r) => r.id === selectedId) : undefined) || defaultRuntime;

  const refreshExtensionStatus = async () => {
    try {
      const resp = await fetch("/api/actuator/desktop/extension/status", { cache: "no-store" });
      if (resp.ok) {
        const data: ExtensionBridgeStatus = await resp.json();
        setExtStatus(data);
      }
    } catch {
      /* ignore polling error */
    }
  };

  const applyInstallSnapshot = (next: CloakInstallStatus, notifyOnFinish: boolean) => {
    const prev = prevInstallState.current;
    prevInstallState.current = next.state;
    setCloakInstall(next);
    if (next.state === "completed" && (prev === "running" || notifyOnFinish)) {
      setManualConfigIds((previous) => {
        if (!previous.rt_cloakbrowser) return previous;
        const copy = { ...previous };
        delete copy.rt_cloakbrowser;
        return copy;
      });
      void onRefreshBootstrap();
      if (notifyOnFinish) {
        onNotice({
          state: "success",
          title: t("CloakBrowser 安装完成"),
          detail: next.executablePath ? t("已就绪：{path}", { path: next.executablePath }) : undefined,
        });
      }
    } else if (next.state === "error" && prev === "running" && notifyOnFinish) {
      onNotice({ state: "error", title: t("CloakBrowser 安装失败"), detail: next.error ? translateRuntimeMessage(next.error) : undefined });
    }
  };

  useEffect(() => {
    let active = true;
    void onRefreshBootstrap();
    void fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { cache: "no-store" })
      .then((resp) => (resp.ok ? resp.json() : null))
      .then((data: CloakInstallStatus | null) => {
        if (!active || !data) return;
        prevInstallState.current = data.state;
        setCloakInstall(data);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [onRefreshBootstrap]);

  useEffect(() => {
    let active = true;
    const pollExt = () => {
      void fetch("/api/actuator/desktop/extension/status", { cache: "no-store" })
        .then((resp) => (resp.ok ? resp.json() : null))
        .then((data: ExtensionBridgeStatus | null) => {
          if (active && data) setExtStatus(data);
        })
        .catch(() => {});
    };
    pollExt();
    const timer = window.setInterval(pollExt, 3000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (cloakInstall?.state !== "running") return;
    let active = true;
    const poll = () => {
      void fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { cache: "no-store" })
        .then((resp) => (resp.ok ? resp.json() : null))
        .then((data: CloakInstallStatus | null) => {
          if (active && data) applyInstallSnapshot(data, true);
        })
        .catch(() => {});
    };
    const timer = window.setInterval(poll, 450);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [cloakInstall?.state]);

  if (!current) return <section className="desktop-page-view" aria-label={t("运行环境配置")}>
    <DesktopPageHeading title={t(runtimeHeading.title)} description={t(runtimeHeading.description)} />
    <p role="status">{t("正在等待后台服务读取浏览器运行环境。")}</p>
  </section>;

  const draft = drafts[current.id] ?? {};
  const isLocalBrowser = current.kind === "local-chrome" || current.kind === "local-edge";
  const isCloakBrowser = current.kind === "cloakbrowser";
  const isExtensionBridge = current.kind === "extension-bridge";
  const savedMode = current.connectionMode ?? "launch";
  const effectiveMode = isExtensionBridge ? "connect" : isCloakBrowser ? "launch" : isLocalBrowser && savedMode === "connect" ? "local-cdp" : savedMode;
  const config = { ...current, connectionMode: effectiveMode, ...draft };
  const extConfig: ExtensionRuntimeConfig = {
    ...DEFAULT_EXTENSION_CONFIG,
    ...(current.extensionConfig ?? {}),
    ...(draft.extensionConfig ?? {}),
  };
  const fpConfig: CloakFingerprintConfig = {
    ...DEFAULT_CLOAK_FINGERPRINT_CONFIG,
    ...(current.fingerprintConfig ?? {}),
    ...(draft.fingerprintConfig ?? {}),
  };
  const installation = bootstrapLive ? current.installation : undefined;
  const updateDraft = (patch: Partial<DesktopRuntimeProfile>) => {
    setDrafts((previous) => ({ ...previous, [current.id]: { ...previous[current.id], ...patch } }));
  };
  const updateExtConfig = (patch: Partial<ExtensionRuntimeConfig>) => {
    updateDraft({ extensionConfig: { ...extConfig, ...patch } });
  };
  const updateFp = (patch: Partial<CloakFingerprintConfig>) => {
    updateDraft({ fingerprintConfig: { ...fpConfig, ...patch } });
  };
  const report = current.probe?.checkedAt && current.probe.mode === effectiveMode ? current.probe : undefined;
  const probeFp = report?.fingerprint;
  const geoSourceText = probeFp?.geoipSource === "offline_mmdb"
    ? t("本地离线 GeoLite2 库")
    : probeFp?.geoipSource === "online"
      ? t("轻量在线 IPGEO")
      : probeFp?.geoipSource === "proxy_cache"
        ? t("代理测速缓存")
        : t("未触发（直连或已关闭）");
  const seedModeLabel = probeFp?.seedMode === "profile_persistent"
    ? t("固定资料目录")
    : probeFp?.seedMode === "fixed"
      ? t("指定种子")
      : t("每次任务随机");
  const reportRows: Array<[string, string | undefined]> = report?.status === "online" ? [
    [t("实际模式"), report.mode === "local-cdp" ? t("本地CDP连接")
      : report.mode === "connect" ? (isExtensionBridge ? t("GeeFox 扩展桥接") : t("连接已打开的浏览器")) : isLocalBrowser ? t("本地启动") : t("启动本机浏览器")],
    [t("连接耗时"), report.latencyMs == null ? undefined : formatDuration(report.latencyMs)],
    [t("浏览器版本"), report.kernelVersion],
    ["navigator.webdriver", report.webdriver == null ? t("未暴露") : String(report.webdriver)],
    [t("运行形态"), report.headless == null ? t("未确认") : report.headless ? t("无头") : t("有窗口")],
    ...(probeFp ? [
      [t("指纹种子"), probeFp.seed != null ? `${probeFp.seed} (${seedModeLabel})` : undefined] as [string, string | undefined],
      [t("系统画像"), probeFp.detectedPlatform ? `${probeFp.platform || "—"} (${probeFp.detectedPlatform})` : probeFp.platform] as [string, string | undefined],
      [t("WebGL 渲染器"), probeFp.webglRenderer || probeFp.webglVendor || undefined] as [string, string | undefined],
      [
        t("生效时区 / 语言"),
        `${probeFp.detectedTimezone || probeFp.timezone || "—"} · ${
          probeFp.languages && probeFp.languages.length > 0
            ? probeFp.languages.join(", ")
            : (probeFp.locale || "—")
        }`,
      ] as [string, string | undefined],
      [t("WebRTC 出口伪装"), probeFp.webrtcIp || t("未触发（无代理或已关闭）")] as [string, string | undefined],
      [t("IPGEO 解析来源"), geoSourceText] as [string, string | undefined],
    ] : []),
  ] : [];

  const handleSave = async () => {
    setSaving(true);
    try {
      await onUpdateRuntime(current.id, draft);
      setDrafts((previous) => {
        if (previous[current.id] !== draft) return previous;
        const next = { ...previous };
        delete next[current.id];
        return next;
      });
      onNotice({ state: "success", title: t(SETTINGS_SAVED_TITLE) });
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? translateRuntimeMessage(error.message) : t("保存配置失败。") });
    } finally {
      setSaving(false);
    }
  };

  const handleProbe = async (id: string) => {
    setProbing(true);
    try {
      const updated = await onProbeRuntime(id);
      if (!updated.installation?.installed) {
        setManualConfigIds((previous) => {
          if (!previous[id]) return previous;
          const next = { ...previous };
          delete next[id];
          return next;
        });
      }
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? translateRuntimeMessage(error.message) : t("环境检测失败。") });
    } finally {
      setProbing(false);
    }
  };

  const setDefault = async (id: string) => {
    try {
      await onSetDefault(id);
      onNotice({ state: "success", title: t(SETTINGS_SAVED_TITLE) });
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? translateRuntimeMessage(error.message) : t("切换默认环境失败。") });
    }
  };

  const desktopBridge = window.geefoxDesktop;
  const isMac = desktopBridge?.platform === "darwin";
  const isManualConfig = Boolean(manualConfigIds[current.id]);
  const showCloakProgress = current.kind === "cloakbrowser" && cloakInstall !== null && (
    cloakInstall.state === "running"
    || (cloakInstall.state === "error" && !installation?.installed && !isManualConfig)
  );
  const showUninstalledCard = bootstrapLive && current.kind !== "cdp" && current.kind !== "extension-bridge"
    && !installation?.installed && !isManualConfig;

  const handlePairExtension = async () => {
    if (pairingExt) return;
    setPairingExt(true);
    try {
      const resp = await fetch("/api/actuator/desktop/extension/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          targetBrowser: extConfig.targetBrowser,
          profileDirectory: extConfig.profileDirectory,
          runtimeId: current.id,
          lang: locale,
        }),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail ? translateRuntimeMessage(body.detail) : t("唤醒用户浏览器配对失败。"));
      }
      onNotice({
        state: "success",
        title: t("已打开浏览器自动配对页"),
        detail: t("若已加载「GeeFox」扩展，1 秒内将自动完成连接；否则请按页面指引首次加载扩展。"),
      });
      await refreshExtensionStatus();
      window.setTimeout(() => { void refreshExtensionStatus(); }, 1200);
    } catch (error) {
      onNotice({
        state: "error",
        title: t("一键连接浏览器失败"),
        detail: error instanceof Error ? translateRuntimeMessage(error.message) : undefined,
      });
    } finally {
      setPairingExt(false);
    }
  };

  const handleOpenExtensionFolder = async () => {
    try {
      if (desktopBridge?.openExtensionFolder) {
        const res = await desktopBridge.openExtensionFolder();
        if ("error" in res) throw new Error(res.error);
        return;
      }
      const resp = await fetch("/api/actuator/desktop/extension/open-folder", { method: "POST" });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail ? translateRuntimeMessage(body.detail) : t("打开扩展目录失败。"));
      }
    } catch (error) {
      onNotice({
        state: "error",
        title: t("打开扩展目录失败"),
        detail: error instanceof Error ? translateRuntimeMessage(error.message) : undefined,
      });
    }
  };

  const handleDisconnectExtension = async () => {
    if (disconnectingExt) return;
    setDisconnectingExt(true);
    try {
      const resp = await fetch("/api/actuator/desktop/extension/disconnect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ closeOwned: false }),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail ? translateRuntimeMessage(body.detail) : t("断开扩展控制失败。"));
      }
      await refreshExtensionStatus();
      onNotice({ state: "success", title: t("已释放扩展受控标签页调试会话") });
    } catch (error) {
      onNotice({
        state: "error",
        title: t("断开扩展控制失败"),
        detail: error instanceof Error ? translateRuntimeMessage(error.message) : undefined,
      });
    } finally {
      setDisconnectingExt(false);
    }
  };

  const handleCopyExtPath = () => {
    if (!extStatus?.extensionDir) return;
    void navigator.clipboard?.writeText(extStatus.extensionDir).then(() => {
      setCopiedExtPath(true);
      window.setTimeout(() => setCopiedExtPath(false), 1800);
    }).catch(() => {});
  };

  const handleInstallBrowser = async () => {
    const url = officialDownloadUrl(current.kind);
    if (url) {
      const opened = desktopBridge?.openExternalUrl
        ? await desktopBridge.openExternalUrl(url)
        : (window.open(url, "_blank", "noopener,noreferrer"), { ok: true as const });
      if ("error" in opened) {
        onNotice({ state: "error", title: t("无法打开 {browser} 官方下载页", { browser: runtimeShortName(current.kind, t) }), detail: translateRuntimeMessage(opened.error) });
        return;
      }
      onNotice({
        state: "success",
        title: t("已打开 {browser} 官方下载页面", { browser: runtimeShortName(current.kind, t) }),
        detail: t("安装完成后可点击「重新检测」刷新环境状态。"),
      });
      return;
    }
    if (current.kind !== "cloakbrowser") return;
    try {
      const resp = await fetch(`/api/actuator/desktop/runtimes/${encodeURIComponent(current.id)}/install`, {
        method: "POST",
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail ? translateRuntimeMessage(body.detail) : t("启动 CloakBrowser 安装失败。"));
      }
      const data: CloakInstallStatus = await resp.json();
      setManualConfigIds((previous) => {
        if (!previous[current.id]) return previous;
        const copy = { ...previous };
        delete copy[current.id];
        return copy;
      });
      applyInstallSnapshot(data, true);
    } catch (error) {
      onNotice({ state: "error", title: error instanceof Error ? translateRuntimeMessage(error.message) : t("启动 CloakBrowser 安装失败。") });
    }
  };

  const handleCancelCloakInstall = async () => {
    try {
      const resp = await fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/install", { method: "DELETE" });
      if (!resp.ok) return;
      const data: CloakInstallStatus = await resp.json();
      applyInstallSnapshot(data, false);
      onNotice({ state: "stopped", title: t("已取消 CloakBrowser 安装") });
    } catch {
      onNotice({ state: "error", title: t("取消安装失败") });
    }
  };

  const handleResetCloakSeed = async () => {
    if (resettingSeed) return;
    setResettingSeed(true);
    try {
      const resp = await fetch("/api/actuator/desktop/runtimes/rt_cloakbrowser/reset-seed", { method: "POST" });
      if (!resp.ok) {
        const body = await resp.json().catch(() => null);
        throw new Error(body?.detail ? translateRuntimeMessage(body.detail) : t("重置指纹种子失败。"));
      }
      const data: { seed: number } = await resp.json();
      await onRefreshBootstrap();
      onNotice({
        state: "success",
        title: t("已重新随机持久设备种子"),
        detail: t("新种子：{seed}（将于下次启动持久会话时生效）", { seed: String(data.seed) }),
      });
    } catch (error) {
      onNotice({
        state: "error",
        title: error instanceof Error ? translateRuntimeMessage(error.message) : t("重置指纹种子失败。"),
      });
    } finally {
      setResettingSeed(false);
    }
  };

  const pickBrowserPath = async (field: "executable" | "profile") => {
    const pick = field === "executable"
      ? desktopBridge?.chooseBrowserExecutable
      : desktopBridge?.chooseBrowserProfileDirectory;
    if (!pick || pickingField !== null) return;
    setPickingField(field);
    try {
      const currentValue = field === "executable"
        ? (config.executablePath || installation?.executablePath || undefined)
        : (config.userDataDir || undefined);
      const choice = await pick(currentValue);
      if (!choice) return;
      if ("error" in choice) throw new Error(choice.error);
      updateDraft(field === "executable" ? { executablePath: choice.path } : { userDataDir: choice.path });
    } catch (error) {
      onNotice({
        state: "error",
        title: field === "executable" ? t("选择浏览器可执行文件失败") : t("选择浏览器数据目录失败"),
        detail: error instanceof Error ? translateRuntimeMessage(error.message) : undefined,
      });
    } finally {
      setPickingField(null);
    }
  };

  return (
    <section className="desktop-page-view" aria-label={t("运行环境配置")}>
      <DesktopPageHeading title={t(runtimeHeading.title)} description={t(runtimeHeading.description)} />

      <div className="desktop-runtime-cards-grid">
        {runtimes.map((rt) => {
          const active = rt.id === current.id;
          const local = bootstrapLive ? rt.installation : undefined;
          return (
            <article
              key={rt.id}
              className="desktop-runtime-vertical-card"
              data-active={active}
              onClick={() => setSelectedId(rt.id)}
            >
              <div className="absolute top-3.5 right-3.5">
                <span className={`desktop-badge ${rt.isDefault ? "desktop-badge-success" : "desktop-badge-neutral"}`}>
                  <span>{rt.isDefault ? t("默认环境") : translateRuntimeMessage(rt.tag)}</span>
                </span>
              </div>
              <div className="desktop-browser-logo-wrap">
                <BrowserLogo kind={rt.logoKey} size={42} />
              </div>
              <h3 className="text-base font-bold tracking-tight text-[var(--fg)]">{translateRuntimeMessage(rt.name)}</h3>
              <span className={`desktop-badge mt-2 ${
                rt.kind === "extension-bridge"
                  ? (extStatus?.connected ? "desktop-badge-success" : "desktop-badge-neutral")
                  : local?.installed
                    ? "desktop-badge-success"
                    : "desktop-badge-neutral"
              }`}>
                {rt.kind === "cdp"
                  ? t("外部连接")
                  : rt.kind === "extension-bridge"
                    ? (extStatus?.connected ? t("插件已连接") : t("待配对"))
                    : !local
                      ? t("等待检测")
                      : local.installed
                        ? t("已安装")
                        : t("未安装")}
              </span>
              <p className="text-xs mt-2 leading-relaxed flex-1 text-[var(--muted)]">{translateRuntimeMessage(rt.summary)}</p>
              <div className="flex flex-wrap items-center justify-center gap-1.5 mt-3.5">
                {rt.features.map((f) => (
                  <span key={f} className="desktop-badge desktop-badge-neutral text-[10px]">
                    {translateRuntimeMessage(f)}
                  </span>
                ))}
              </div>
              <div
                className="w-full pt-3.5 mt-4 border-t border-[var(--line)] flex items-center justify-between gap-2"
                onClick={(e) => e.stopPropagation()}
              >
                {rt.isDefault ? (
                  <span className="text-xs font-semibold inline-flex items-center gap-1 text-[var(--success)]">
                    <Check size={13} />
                    <span>{t("当前默认环境")}</span>
                  </span>
                ) : (() => {
                  const canSetDefault = rt.kind === "cdp" || rt.kind === "extension-bridge" || Boolean(local?.installed);
                  return (
                    <StudioButton
                      className="studio-button !min-h-7 !px-2.5"
                      disabled={!canSetDefault}
                      title={!canSetDefault ? t("请先安装或配置有效的浏览器路径") : undefined}
                      onClick={() => void setDefault(rt.id)}
                    >
                      <span>{t("设为默认")}</span>
                    </StudioButton>
                  );
                })()}
                <StudioButton
                  className="studio-button !border-transparent !bg-transparent !px-1 text-[var(--accent-ink)]"
                  onClick={() => setSelectedId(rt.id)}
                >
                  <span>{active ? t("当前选中") : t("查看配置")}</span>
                </StudioButton>
              </div>
            </article>
          );
        })}
      </div>

      <div className="desktop-runtime-detail-grid">
        <div className="desktop-surface-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[var(--line)]">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-xl grid place-items-center bg-[var(--surface-raised)] border border-[var(--line)]">
                <BrowserLogo kind={current.logoKey} size={24} />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-bold text-[var(--fg)]">{t("{name} · 参数配置", { name: translateRuntimeMessage(current.name) })}</h3>
                  <span className={`desktop-badge ${current.isDefault ? "desktop-badge-success" : "desktop-badge-accent"}`}>
                    <span>{current.isDefault ? t("全局默认") : translateRuntimeMessage(current.tag)}</span>
                  </span>
                </div>
                <p className="text-xs mt-0.5 text-[var(--muted)]">{t("配置适用于新会话")}</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {!current.isDefault && (() => {
                const canSetCurrentDefault = current.kind === "cdp" || current.kind === "extension-bridge" || Boolean(installation?.installed);
                return (
                  <StudioButton
                    className="studio-button"
                    disabled={!canSetCurrentDefault}
                    title={!canSetCurrentDefault ? t("请先安装或配置有效的浏览器路径") : undefined}
                    onClick={() => void setDefault(current.id)}
                  >
                    <span>{t("设为默认运行环境")}</span>
                  </StudioButton>
                );
              })()}
              {!(showCloakProgress || showUninstalledCard) && (
                <StudioButton className="studio-button primary-button" disabled={saving} onClick={() => void handleSave()}>
                  <span>{saving ? t("保存中...") : t("保存配置")}</span>
                </StudioButton>
              )}
            </div>
          </div>

          {showCloakProgress && cloakInstall ? (
            <div className="desktop-runtime-missing-box desktop-install-panel">
              <div className="desktop-runtime-missing-icon">
                <BrowserLogo kind={current.logoKey} size={28} />
              </div>
              <div className="flex items-center justify-center gap-2">
                <h4>
                  {cloakInstall.state === "error" ? t("CloakBrowser 安装失败") : t("正在安装 CloakBrowser 浏览器环境")}
                </h4>
                {cloakInstall.version && (
                  <span className="desktop-badge desktop-badge-accent tabular-nums">v{cloakInstall.version}</span>
                )}
              </div>
              <p>
                {cloakInstall.state === "error"
                  ? (cloakInstall.error
                      ? translateRuntimeMessage(cloakInstall.error)
                      : cloakInstall.message
                        ? translateRuntimeMessage(cloakInstall.message)
                        : t("安装过程出现异常，请重试或改为手动配置。"))
                  : (cloakInstall.message
                      ? translateRuntimeMessage(cloakInstall.message)
                      : t("正在准备下载 CloakBrowser..."))}
              </p>
              {cloakInstall.state !== "error" && (
                <div className="desktop-install-progress-wrap">
                  <div
                    className="desktop-install-progress-track"
                    role="progressbar"
                    aria-label={t("CloakBrowser 安装进度")}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={cloakInstall.progress}
                  >
                    <div
                      className="desktop-install-progress-fill"
                      style={{ width: `${Math.max(2, Math.min(100, cloakInstall.progress))}%` }}
                    />
                  </div>
                  <div className="desktop-install-progress-meta tabular-nums">
                    <span>
                      {cloakInstall.totalBytes > 0
                        ? `${formatBytes(cloakInstall.downloadedBytes)} / ${formatBytes(cloakInstall.totalBytes)}`
                        : cloakInstall.downloadedBytes > 0
                          ? t("已下载 {size}", { size: formatBytes(cloakInstall.downloadedBytes) })
                          : t("准备就绪")}
                      {cloakInstall.speedBytesPerSec > 0 ? ` · ${formatSpeed(cloakInstall.speedBytesPerSec)}` : ""}
                    </span>
                    <strong>{cloakInstall.progress}%</strong>
                  </div>
                </div>
              )}
              <div className="desktop-runtime-missing-actions">
                <StudioButton
                  className="studio-button"
                  onClick={() => setManualConfigIds((previous) => ({ ...previous, [current.id]: true }))}
                >
                  <Wrench size={14} aria-hidden="true" />
                  <span>{t("手动配置")}</span>
                </StudioButton>
                {cloakInstall.state === "error" ? (
                  <StudioButton className="studio-button primary-button" onClick={() => void handleInstallBrowser()}>
                    <Download size={14} aria-hidden="true" />
                    <span>{t("重试安装")}</span>
                  </StudioButton>
                ) : (
                  <StudioButton className="studio-button" onClick={() => void handleCancelCloakInstall()}>
                    <X size={14} aria-hidden="true" />
                    <span>{t("取消安装")}</span>
                  </StudioButton>
                )}
              </div>
            </div>
          ) : showUninstalledCard ? (
            <div className="desktop-runtime-missing-box">
              <div className="desktop-runtime-missing-icon">
                <BrowserLogo kind={current.logoKey} size={28} />
              </div>
              <h4>{t("未能在您的电脑上找到 {browser} 浏览器环境", { browser: runtimeShortName(current.kind, t) })}</h4>
              <p>
                {installation?.configuredPathMissing && current.executablePath.trim()
                  ? t("原配置的路径已失效（{path}），可前往安装或点击手动配置重新指定路径。", { path: current.executablePath })
                  : current.kind === "cloakbrowser"
                    ? t("可自动从 CloakBrowser 官方发布源下载并配置隐身 Chromium 环境，或手动指定本机可执行文件与数据目录。")
                    : t("请前往 {browser} 官方页面下载安装，或手动配置本机可执行文件路径与数据目录。", { browser: runtimeShortName(current.kind, t) })}
              </p>
              <div className="desktop-runtime-missing-actions">
                <StudioButton
                  className="studio-button"
                  onClick={() => setManualConfigIds((previous) => ({ ...previous, [current.id]: true }))}
                >
                  <Wrench size={14} aria-hidden="true" />
                  <span>{t("手动配置")}</span>
                </StudioButton>
                <StudioButton
                  className="studio-button primary-button"
                  disabled={probing}
                  onClick={() => void handleInstallBrowser()}
                >
                  {current.kind === "cloakbrowser"
                    ? <Download size={14} aria-hidden="true" />
                    : <ExternalLink size={14} aria-hidden="true" />}
                  <span>{t("安装")}</span>
                </StudioButton>
              </div>
            </div>
          ) : isExtensionBridge ? (
            <div className="space-y-4 text-xs">
              {(() => {
                const extClients = extStatus?.clients ?? [];
                const activeClient = extClients[0];
                const rawProfiles = extConfig.targetBrowser === "chrome"
                  ? (extStatus?.userProfiles.chrome ?? []).map((p) => ({ ...p, browser: "Chrome" }))
                  : extConfig.targetBrowser === "edge"
                    ? (extStatus?.userProfiles.edge ?? []).map((p) => ({ ...p, browser: "Edge" }))
                    : [
                        ...(extStatus?.userProfiles.chrome ?? []).map((p) => ({ ...p, browser: "Chrome" })),
                        ...(extStatus?.userProfiles.edge ?? []).map((p) => ({ ...p, browser: "Edge" })),
                      ];
                const profileOptions: Array<{ value: string; label: string }> = [];
                const seenDirs = new Set<string>();
                for (const item of rawProfiles) {
                  if (seenDirs.has(item.directory)) continue;
                  seenDirs.add(item.directory);
                  const prefix = extConfig.targetBrowser === "auto" ? `${item.browser} · ` : "";
                  profileOptions.push({
                    value: item.directory,
                    label: `${prefix}${item.name} (${item.directory})`,
                  });
                }
                if (extConfig.profileDirectory && !seenDirs.has(extConfig.profileDirectory)) {
                  profileOptions.push({ value: extConfig.profileDirectory, label: extConfig.profileDirectory });
                }

                return (
                  <>
                    <div className="p-3.5 rounded-xl bg-[var(--surface-inset)] border border-[var(--line)] flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-2.5 min-w-0">
                        <span
                          className={`w-2.5 h-2.5 rounded-full shrink-0 ${
                            extStatus?.connected ? "bg-[var(--success)]" : "bg-[var(--warning)]"
                          }`}
                        />
                        <div className="min-w-0">
                          <div className="font-semibold text-[var(--fg)]">
                            {extStatus?.connected && activeClient
                              ? t("已连接：{product}（受控 {count} 个标签页）", {
                                  product: `${activeClient.browserName.toUpperCase()} · ${activeClient.product}`,
                                  count: String(activeClient.managedTabCount),
                                })
                              : t("等待「GeeFox」扩展接入")}
                          </div>
                          <p className="text-[var(--muted)] mt-0.5">
                            {extStatus?.connected
                              ? t("运行流程与 Agent 探索时将自动复用您的日常登录态与 Cookie。")
                              : t("点击下方「一键连接浏览器」即可自动唤醒并零输入完成配对。")}
                          </p>
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <StudioButton
                          className="studio-button primary-button"
                          disabled={pairingExt}
                          onClick={() => void handlePairExtension()}
                        >
                          {pairingExt ? <Loader2 size={13} className="animate-spin" /> : <Link2 size={13} />}
                          <span>{pairingExt ? t("正在唤醒...") : t("一键连接浏览器")}</span>
                        </StudioButton>
                        <StudioButton className="studio-button" onClick={() => void handleOpenExtensionFolder()}>
                          <FolderOpen size={13} />
                          <span>{isMac ? t("在访达中打开扩展目录") : t("打开扩展目录")}</span>
                        </StudioButton>
                        {extStatus?.connected && (
                          <StudioButton
                            className="studio-button"
                            disabled={disconnectingExt}
                            onClick={() => void handleDisconnectExtension()}
                          >
                            {disconnectingExt ? <Loader2 size={13} className="animate-spin" /> : <Unplug size={13} />}
                            <span>{t("断开控制")}</span>
                          </StudioButton>
                        )}
                      </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                      <div className="space-y-1.5">
                        <label className="block font-semibold text-[var(--fg)]" htmlFor="ext-target-browser">
                          {t("目标浏览器")}
                        </label>
                        <StudioSelect
                          id="ext-target-browser"
                          aria-label={t("目标浏览器")}
                          style={{ width: "100%" }}
                          value={extConfig.targetBrowser}
                          onChange={(val) => updateExtConfig({ targetBrowser: val as ExtensionRuntimeConfig["targetBrowser"] })}
                        >
                          <StudioSelect.Option value="auto">{t("智能识别（优先复用已连接的浏览器）")}</StudioSelect.Option>
                          <StudioSelect.Option value="chrome">Google Chrome</StudioSelect.Option>
                          <StudioSelect.Option value="edge">Microsoft Edge</StudioSelect.Option>
                        </StudioSelect>
                      </div>

                      <div className="space-y-1.5">
                        <label className="block font-semibold text-[var(--fg)]" htmlFor="ext-profile-dir">
                          {t("用户配置档 (Profile)")}
                        </label>
                        <StudioSelect
                          id="ext-profile-dir"
                          aria-label={t("用户配置档 (Profile)")}
                          style={{ width: "100%" }}
                          value={extConfig.profileDirectory}
                          onChange={(val) => updateExtConfig({ profileDirectory: String(val) })}
                        >
                          <StudioSelect.Option value="">{t("自动使用当前默认配置")}</StudioSelect.Option>
                          {profileOptions.map((opt) => (
                            <StudioSelect.Option key={opt.value} value={opt.value}>
                              {opt.label}
                            </StudioSelect.Option>
                          ))}
                        </StudioSelect>
                      </div>

                      <div className="space-y-1.5 md:col-span-2">
                        <label className="block font-semibold text-[var(--fg)]" htmlFor="ext-tab-open-mode">
                          {t("受控标签页打开方式")}
                        </label>
                        <StudioSelect
                          id="ext-tab-open-mode"
                          aria-label={t("受控标签页打开方式")}
                          style={{ width: "100%" }}
                          value={extConfig.tabOpenMode}
                          onChange={(val) => updateExtConfig({ tabOpenMode: val as ExtensionRuntimeConfig["tabOpenMode"] })}
                        >
                          <StudioSelect.Option value="background">{t("后台静默新开标签页（推荐，不打断当前浏览）")}</StudioSelect.Option>
                          <StudioSelect.Option value="foreground">{t("前台打开并切换激活标签页")}</StudioSelect.Option>
                          <StudioSelect.Option value="authorized_first">{t("优先接管已在扩展弹窗授权的标签页")}</StudioSelect.Option>
                        </StudioSelect>
                      </div>
                    </div>

                    <div className="p-3.5 rounded-xl bg-[var(--surface-raised)] border border-[var(--line)] space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <strong className="text-[var(--fg)]">{t("首次安装指南（仅需 3 步）")}</strong>
                        {extStatus?.extensionDir && (
                          <StudioButton className="studio-button !min-h-6 !px-2" onClick={handleCopyExtPath}>
                            {copiedExtPath ? <Check size={12} /> : <Copy size={12} />}
                            <span>{copiedExtPath ? t("已复制目录") : t("复制目录")}</span>
                          </StudioButton>
                        )}
                      </div>
                      <ol className="list-decimal pl-5 space-y-1 text-[var(--muted)] leading-relaxed">
                        <li>{t("在 Chrome 打开 chrome://extensions 或 Edge 打开 edge://extensions，开启右上角「开发者模式」。")}</li>
                        <li>{isMac
                          ? t("先点「复制目录」，再在浏览器中点「加载已解压的扩展程序」。在「选择扩展程序目录」窗口中按 ⌘ + Shift + G 打开「前往文件夹」，粘贴路径并按回车。跳到扩展目录后，点右下角「选择」。")
                          : desktopBridge?.platform === "linux"
                            ? t("先点「复制目录」，再在浏览器中点「加载已解压的扩展程序」。在文件夹选择窗口按 {shortcut}，粘贴路径，按回车并确认选择。", { shortcut: "Ctrl+L" })
                            : t("点击「加载已解压的扩展程序」，选择上方「打开扩展目录」指向的文件夹。")}</li>
                        <li>{t("回到 GeeFox 点击「一键连接浏览器」，扩展将自动完成配对并建立长连接，全程无需输入任何地址或 Token。")}</li>
                      </ol>
                      {extStatus?.extensionDir && (
                        <code className="block px-2.5 py-1.5 rounded-lg bg-[var(--surface)] border border-[var(--line)] text-[11px] break-all text-[var(--fg)]">
                          {extStatus.extensionDir}
                        </code>
                      )}
                    </div>
                  </>
                );
              })()}
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5 text-xs">
              {!isCloakBrowser && (
                <div className="space-y-1.5 md:col-span-2">
                  <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-mode">{t("连接方式")}</label>
                  <StudioSelect id="desktop-runtime-mode" aria-label={t("连接方式")} style={{ width: "100%" }}
                    value={config.connectionMode} onChange={(connectionMode) => updateDraft({ connectionMode })}>
                    <StudioSelect.Option value="launch">{isLocalBrowser ? t("本地启动") : t("启动本机浏览器")}</StudioSelect.Option>
                    {isLocalBrowser
                      ? <StudioSelect.Option value="local-cdp">{t("本地CDP连接")}</StudioSelect.Option>
                      : <StudioSelect.Option value="connect">{t("连接已打开的浏览器")}</StudioSelect.Option>}
                  </StudioSelect>
                  {isLocalBrowser && <p className="text-[var(--muted)]">
                    {config.connectionMode === "local-cdp"
                      ? t("Desktop 先启动浏览器，再自动连接它的本地调试端口。")
                      : t("Playwright 直接启动浏览器。")}
                  </p>}
                </div>
              )}
              {config.connectionMode === "connect" ? (
                <label className="space-y-1.5 block md:col-span-2">
                  <span className="font-semibold text-[var(--fg)]">{t("CDP 连接地址")}</span>
                  <input type="text" value={config.cdpEndpoint} className="desktop-field-input tabular-nums"
                    onChange={(e) => updateDraft({ cdpEndpoint: e.target.value })} />
                  <span className="block text-[var(--muted)]">{t("沿用目标浏览器的资料和登录状态。连接失败会显示具体原因。")}</span>
                </label>
              ) : (
                <>
                  <div className="space-y-1.5 md:col-span-2">
                    <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-exe">{t("浏览器可执行文件路径")}</label>
                    <div className="desktop-path-field">
                      <input id="desktop-runtime-exe" type="text" value={config.executablePath} className="desktop-field-input tabular-nums"
                        placeholder={installation?.executablePath || t("输入浏览器可执行文件路径")}
                        onChange={(e) => updateDraft({ executablePath: e.target.value })} />
                      {desktopBridge?.chooseBrowserExecutable && (
                        <StudioButton
                          className="studio-button desktop-path-picker-btn"
                          type="button"
                          disabled={saving || pickingField !== null}
                          onClick={() => void pickBrowserPath("executable")}
                        >
                          {pickingField === "executable"
                            ? <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                            : <FolderOpen size={14} aria-hidden="true" />}
                          <span>{t("选择文件")}</span>
                        </StudioButton>
                      )}
                    </div>
                    {installation?.configuredPathMissing && draft.executablePath === undefined && (
                      <span className="block text-[var(--warning)]">{t("已保存的路径失效，请修改或清空后使用自动检测。")}</span>
                    )}
                    {!installation?.installed && installation?.packageInstalled && (
                      <span className="block text-[var(--muted)]">{t("检测到 CloakBrowser 的 Python 包，请配置浏览器可执行文件。")}</span>
                    )}
                  </div>
                  <div className="space-y-1.5 md:col-span-2">
                    <label className="block font-semibold text-[var(--fg)]" htmlFor="desktop-runtime-profile-dir">{t("浏览器数据目录")}</label>
                    <div className="desktop-path-field">
                      <input id="desktop-runtime-profile-dir" type="text" value={config.userDataDir} className="desktop-field-input tabular-nums"
                        onChange={(e) => updateDraft({ userDataDir: e.target.value })} />
                      {desktopBridge?.chooseBrowserProfileDirectory && (
                        <StudioButton
                          className="studio-button desktop-path-picker-btn"
                          type="button"
                          disabled={saving || pickingField !== null}
                          onClick={() => void pickBrowserPath("profile")}
                        >
                          {pickingField === "profile"
                            ? <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                            : <FolderOpen size={14} aria-hidden="true" />}
                          <span>{t("选择文件夹")}</span>
                        </StudioButton>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 md:col-span-2">
                    <Switch aria-label={t("无头运行")} checked={config.headless} onChange={(headless) => updateDraft({ headless })} />
                    <span>{t("无头运行")}</span>
                    <span className="desktop-runtime-help" role="img" tabIndex={0} aria-label={t("无头运行说明")}
                      data-tooltip={t("开启后，浏览器在后台运行，不显示窗口。Chrome 和 Edge 在无头模式下通常会返回 navigator.webdriver = true。保存配置后可重新检测。")}>
                      <CircleAlert size={14} aria-hidden="true" />
                    </span>
                  </div>

                  {isCloakBrowser && (
                    <div className="md:col-span-2 pt-3 mt-1 border-t border-[var(--line)] space-y-3.5">
                      <div>
                        <h4 className="text-xs font-bold text-[var(--fg)]">{t("CloakBrowser 指纹与 IPGEO 默认策略")}</h4>
                        <p className="text-[var(--muted)] mt-0.5">
                          {t("纯开源免 Key 底层防检测参数；对所有选用 CloakBrowser 运行的流程生效（需点击「保存配置」）。")}
                        </p>
                      </div>

                      <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                        <div className="space-y-1.5">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-seed-mode">{t("指纹种子策略")}</label>
                          <StudioSelect
                            id="cloak-fp-seed-mode"
                            aria-label={t("指纹种子策略")}
                            style={{ width: "100%" }}
                            value={fpConfig.seedMode}
                            onChange={(seedMode) => updateFp({ seedMode: seedMode as CloakFingerprintConfig["seedMode"] })}
                          >
                            <StudioSelect.Option value="random_per_run">{t("每次任务随机指纹（推荐采集）")}</StudioSelect.Option>
                            <StudioSelect.Option value="profile_persistent">{t("固定资料目录指纹（保持登录态）")}</StudioSelect.Option>
                            <StudioSelect.Option value="fixed">{t("指定固定种子 (10000–99999)")}</StudioSelect.Option>
                          </StudioSelect>
                        </div>

                        {fpConfig.seedMode === "fixed" ? (
                          <label className="space-y-1.5 block">
                            <span className="font-semibold text-[var(--fg)]">{t("固定指纹种子")}</span>
                            <input
                              type="number"
                              min={10000}
                              max={99999}
                              placeholder="42069"
                              value={fpConfig.seed ?? ""}
                              className="desktop-field-input tabular-nums"
                              onChange={(e) => {
                                const v = e.target.value.trim();
                                updateFp({ seed: v ? Number(v) : null });
                              }}
                            />
                          </label>
                        ) : fpConfig.seedMode === "profile_persistent" ? (
                          <div className="space-y-1.5">
                            <span className="block font-semibold text-[var(--fg)]">{t("当前持久设备种子 (.cloakbrowser-seed)")}</span>
                            <div className="desktop-path-field">
                              <input
                                type="text"
                                readOnly
                                value={current.persistentSeed != null ? String(current.persistentSeed) : t("首次启动时自动生成")}
                                className="desktop-field-input tabular-nums"
                              />
                              <StudioButton
                                className="studio-button desktop-path-picker-btn"
                                type="button"
                                disabled={resettingSeed || saving}
                                onClick={() => void handleResetCloakSeed()}
                              >
                                {resettingSeed ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : <RefreshCw size={13} aria-hidden="true" />}
                                <span>{t("重新随机种子")}</span>
                              </StudioButton>
                            </div>
                          </div>
                        ) : (
                          <div className="space-y-1.5">
                            <span className="block font-semibold text-[var(--fg)]">{t("并发与隔离说明")}</span>
                            <p className="text-[var(--muted)] pt-1.5">
                              {t("每次任务自动分配独立临时资料目录与新随机种子，多任务并发互不干扰。")}
                            </p>
                          </div>
                        )}

                        <div className="space-y-1.5">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-geoip-mode">{t("IPGEO 自动对齐")}</label>
                          <StudioSelect
                            id="cloak-fp-geoip-mode"
                            aria-label={t("IPGEO 自动对齐")}
                            style={{ width: "100%" }}
                            value={fpConfig.geoipMode}
                            onChange={(geoipMode) => updateFp({ geoipMode: geoipMode as CloakFingerprintConfig["geoipMode"] })}
                          >
                            <StudioSelect.Option value="proxy_only">{t("仅在使用代理时自动对齐（推荐）")}</StudioSelect.Option>
                            <StudioSelect.Option value="auto">{t("代理与直连均自动对齐时区/语言")}</StudioSelect.Option>
                            <StudioSelect.Option value="off">{t("关闭自动 IPGEO 对齐")}</StudioSelect.Option>
                          </StudioSelect>
                        </div>

                        <div className="space-y-1.5">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-webrtc-mode">{t("WebRTC IP 防泄露")}</label>
                          <StudioSelect
                            id="cloak-fp-webrtc-mode"
                            aria-label={t("WebRTC IP 防泄露")}
                            style={{ width: "100%" }}
                            value={fpConfig.webrtcMode}
                            onChange={(webrtcMode) => updateFp({ webrtcMode: webrtcMode as CloakFingerprintConfig["webrtcMode"] })}
                          >
                            <StudioSelect.Option value="auto">{t("自动伪装为出口 IP（推荐）")}</StudioSelect.Option>
                            <StudioSelect.Option value="custom">{t("手动指定 WebRTC 伪装 IP")}</StudioSelect.Option>
                            <StudioSelect.Option value="off">{t("不干预 WebRTC")}</StudioSelect.Option>
                          </StudioSelect>
                        </div>

                        {fpConfig.webrtcMode === "custom" && (
                          <label className="space-y-1.5 block md:col-span-2">
                            <span className="font-semibold text-[var(--fg)]">{t("自定义 WebRTC IP")}</span>
                            <input
                              type="text"
                              placeholder="198.51.100.24"
                              value={fpConfig.webrtcIp}
                              className="desktop-field-input tabular-nums"
                              onChange={(e) => updateFp({ webrtcIp: e.target.value })}
                            />
                          </label>
                        )}

                        <div className="space-y-1.5">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-platform">{t("操作系统画像")}</label>
                          <StudioSelect
                            id="cloak-fp-platform"
                            aria-label={t("操作系统画像")}
                            style={{ width: "100%" }}
                            value={fpConfig.platform}
                            onChange={(platformVal) => updateFp({ platform: platformVal as CloakFingerprintConfig["platform"] })}
                          >
                            <StudioSelect.Option value="auto">{t("跟随推荐策略（Win/Linux→Windows，Mac→macOS）")}</StudioSelect.Option>
                            <StudioSelect.Option value="windows">Windows</StudioSelect.Option>
                            <StudioSelect.Option value="macos">macOS</StudioSelect.Option>
                            <StudioSelect.Option value="linux">Linux</StudioSelect.Option>
                          </StudioSelect>
                          {fpConfig.platform === "macos" && (
                            <span className="block text-[var(--warning)]">
                              {t("提示：跨平台伪装 macOS 时请确保本机具备相关字体，否则推荐保持默认策略。")}
                            </span>
                          )}
                        </div>

                        <div className="space-y-1.5">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-viewport">{t("视口反检测策略")}</label>
                          <StudioSelect
                            id="cloak-fp-viewport"
                            aria-label={t("视口反检测策略")}
                            style={{ width: "100%" }}
                            value={fpConfig.viewportMode}
                            onChange={(viewportMode) => updateFp({ viewportMode: viewportMode as CloakFingerprintConfig["viewportMode"] })}
                          >
                            <StudioSelect.Option value="native">{t("原生无 CDP 视口覆盖（推荐防检测）")}</StudioSelect.Option>
                            <StudioSelect.Option value="custom">{t("遵循流程自定义宽高视口")}</StudioSelect.Option>
                          </StudioSelect>
                        </div>

                        <div className="space-y-1.5 md:col-span-2">
                          <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-humanize">{t("拟人行为默认档位")}</label>
                          <StudioSelect
                            id="cloak-fp-humanize"
                            aria-label={t("拟人行为默认档位")}
                            style={{ width: "100%" }}
                            value={fpConfig.humanizePreset}
                            onChange={(humanizePreset) => updateFp({ humanizePreset: humanizePreset as CloakFingerprintConfig["humanizePreset"] })}
                          >
                            <StudioSelect.Option value="off">{t("关闭（最快采集速度）")}</StudioSelect.Option>
                            <StudioSelect.Option value="default">{t("标准拟人（Fitts 鼠标曲线与敲键分布）")}</StudioSelect.Option>
                            <StudioSelect.Option value="careful">{t("谨慎拟人（更慢速停顿与微漂移）")}</StudioSelect.Option>
                          </StudioSelect>
                        </div>
                      </div>

                      <details className="p-3 rounded-lg bg-[var(--surface-inset)] border border-[var(--line)] space-y-2.5">
                        <summary className="cursor-pointer font-semibold text-[var(--fg)] select-none">
                          {t("高阶硬件指纹微调（留空则由种子自动派生）")}
                        </summary>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2">
                          <div className="space-y-1.5">
                            <label className="block font-semibold text-[var(--fg)]" htmlFor="cloak-fp-gpu">{t("GPU 厂商画像")}</label>
                            <StudioSelect
                              id="cloak-fp-gpu"
                              aria-label={t("GPU 厂商画像")}
                              style={{ width: "100%" }}
                              value={fpConfig.gpuVendor}
                              onChange={(gpuVendor) => updateFp({ gpuVendor: gpuVendor as CloakFingerprintConfig["gpuVendor"] })}
                            >
                              <StudioSelect.Option value="auto">{t("由指纹种子自动派生（推荐）")}</StudioSelect.Option>
                              <StudioSelect.Option value="NVIDIA">NVIDIA</StudioSelect.Option>
                              <StudioSelect.Option value="Intel">Intel</StudioSelect.Option>
                            </StudioSelect>
                          </div>

                          <label className="space-y-1.5 block">
                            <span className="font-semibold text-[var(--fg)]">{t("CPU 并发核数 (hardwareConcurrency)")}</span>
                            <input
                              type="number"
                              min={1}
                              max={128}
                              placeholder={t("自动派生")}
                              value={fpConfig.hardwareConcurrency ?? ""}
                              className="desktop-field-input tabular-nums"
                              onChange={(e) => updateFp({ hardwareConcurrency: e.target.value ? Number(e.target.value) : null })}
                            />
                          </label>

                          <label className="space-y-1.5 block">
                            <span className="font-semibold text-[var(--fg)]">{t("设备内存 GB (deviceMemory)")}</span>
                            <input
                              type="number"
                              min={1}
                              max={128}
                              placeholder={t("自动派生")}
                              value={fpConfig.deviceMemory ?? ""}
                              className="desktop-field-input tabular-nums"
                              onChange={(e) => updateFp({ deviceMemory: e.target.value ? Number(e.target.value) : null })}
                            />
                          </label>

                          <div className="grid grid-cols-2 gap-2">
                            <label className="space-y-1.5 block">
                              <span className="font-semibold text-[var(--fg)]">{t("屏幕宽度")}</span>
                              <input
                                type="number"
                                min={320}
                                max={7680}
                                placeholder={t("自动")}
                                value={fpConfig.screenWidth ?? ""}
                                className="desktop-field-input tabular-nums"
                                onChange={(e) => updateFp({ screenWidth: e.target.value ? Number(e.target.value) : null })}
                              />
                            </label>
                            <label className="space-y-1.5 block">
                              <span className="font-semibold text-[var(--fg)]">{t("屏幕高度")}</span>
                              <input
                                type="number"
                                min={240}
                                max={4320}
                                placeholder={t("自动")}
                                value={fpConfig.screenHeight ?? ""}
                                className="desktop-field-input tabular-nums"
                                onChange={(e) => updateFp({ screenHeight: e.target.value ? Number(e.target.value) : null })}
                              />
                            </label>
                          </div>

                          <div className="flex items-center gap-2 md:col-span-2 pt-1">
                            <Switch
                              aria-label={t("启用 Canvas / WebGL / Audio 硬件噪声注入")}
                              checked={fpConfig.noise}
                              onChange={(noise) => updateFp({ noise })}
                            />
                            <span>{t("启用 Canvas / WebGL / Audio 硬件噪声注入")}</span>
                          </div>
                        </div>
                      </details>

                      <GeoIpAcceleratorCard compact onNotice={onNotice} />
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          <div className="p-3 rounded-lg flex items-center justify-between gap-3 text-xs bg-[var(--surface-inset)] border border-[var(--line)]">
            <div>
              <strong className="text-[var(--fg)]">{t("标签页隔离")}</strong>{" "}
              <span className="text-[var(--muted)]">{translateRuntimeMessage(current.tabIsolation)}</span>
            </div>
          </div>
        </div>

        <div className="desktop-surface-card p-5 space-y-3 bg-[var(--surface-raised)]">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span
                className={`w-2.5 h-2.5 rounded-full ${
                  report?.status === "error"
                    ? "bg-[var(--danger)]"
                    : report?.status === "online"
                      ? "bg-[var(--success)]"
                      : "bg-[var(--warning)]"
                }`}
              />
              <strong className="text-xs">{t("环境体检")}</strong>
            </div>
            <StudioButton className="studio-button !min-h-7 !px-2.5" disabled={probing} onClick={() => void handleProbe(current.id)}>
              {probing ? <Loader2 size={12} className="animate-spin" /> : null}
              <span>{probing ? t("检测中...") : t("重新检测")}</span>
            </StudioButton>
          </div>
          <p className="text-xs text-[var(--muted)]">{t("检测使用已保存的配置。")}</p>
          {report?.status === "error" && <p className="text-xs text-[var(--danger)] break-words">{t("检测结果：{error}", { error: report.error ? translateRuntimeMessage(report.error) : t("检测失败") })}</p>}
          {reportRows.length > 0 && <dl className="space-y-2.5 text-xs">
            {reportRows.map(([label, value]) => (
              <div key={label} className="p-2.5 rounded-lg bg-[var(--surface)] border border-[var(--line)]">
                <dt className="flex items-center gap-1.5 text-[var(--muted-quiet)]">
                  {label}
                  {label === "navigator.webdriver" && (
                    <span className="desktop-runtime-help" role="img" tabIndex={0} aria-label={t("navigator.webdriver 说明")}
                      data-tooltip={t("这是浏览器实际返回的值，受无头模式和启动方式影响。有窗口时也可能返回 true，请以当前配置的检测结果为准。")}>
                      <CircleAlert size={14} aria-hidden="true" />
                    </span>
                  )}
                </dt>
                <dd className="font-semibold tabular-nums mt-0.5 break-words">{value || "—"}</dd>
              </div>
            ))}
          </dl>}
          {(!report || report.status === "not-tested") && <p className="text-xs text-[var(--muted)]">{t("尚未实测")}</p>}
        </div>
      </div>
    </section>
  );
}

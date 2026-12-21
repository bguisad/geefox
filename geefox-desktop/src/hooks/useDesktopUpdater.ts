import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import type { OperationNotice } from "../DesktopNotice";
import {
  compareVersions,
  getFallbackUpdateRuntime,
  readDesktopUpdatePreferences,
  saveDesktopUpdatePreferences,
  shouldAutoCheckUpdates,
  type DesktopUpdatePreferences,
  type DesktopUpdaterState,
  type DesktopUpdateRuntimeInfo,
  type UpdateNetworkMode,
} from "../updatePreferences";
import { requireSuccess } from "./useDesktopEvents";

export function useDesktopUpdater({
  actuatorOnline,
  onNotice,
  onReloadTasks,
}: {
  actuatorOnline: boolean;
  onNotice: (notice: OperationNotice) => void;
  onReloadTasks: () => void;
}) {
  const { t, translateRuntimeMessage } = useI18n();
  const [updateRuntime, setUpdateRuntime] = useState<DesktopUpdateRuntimeInfo>(() => getFallbackUpdateRuntime());
  const [updateRuntimeReady, setUpdateRuntimeReady] = useState(false);
  const [updatePrefs, setUpdatePrefs] = useState<DesktopUpdatePreferences>(() => readDesktopUpdatePreferences());
  const [updateState, setUpdateState] = useState<DesktopUpdaterState | null>(null);
  const [updateModalOpen, setUpdateModalOpen] = useState(false);
  const [updateToastDismissed, setUpdateToastDismissed] = useState(false);
  const [activeTasksConfirm, setActiveTasksConfirm] = useState<{
    visible: boolean;
    activeTaskCount: number;
    stopping: boolean;
  }>({
    visible: false,
    activeTaskCount: 0,
    stopping: false,
  });
  const [installingUpdate, setInstallingUpdate] = useState(false);
  const [versionJumpInfo, setVersionJumpInfo] = useState<{
    previousVersion: string;
    currentVersion: string;
  } | null>(null);
  const promptedUpdateVersionsRef = useRef<Set<string>>(new Set());
  const updateCheckedThisSession = useRef(false);
  const prevUpdateStatusRef = useRef<string | null>(null);

  const handleSaveUpdatePrefs = useCallback((next: DesktopUpdatePreferences) => {
    saveDesktopUpdatePreferences(next);
    setUpdatePrefs(next);
  }, []);

  const openExternalSafe = useCallback(async (url: string) => {
    if (window.geefoxDesktop?.openExternalUrl) {
      await window.geefoxDesktop.openExternalUrl(url);
      return;
    }
    window.open(url, "_blank", "noopener,noreferrer");
  }, []);

  useEffect(() => {
    let active = true;
    const initRuntime = async () => {
      try {
        const rt = (await window.geefoxDesktop?.getUpdateRuntime?.().catch(() => null)) ?? getFallbackUpdateRuntime();
        if (!active || !rt) return;
        setUpdateRuntime(rt);
        const currentPrefs = readDesktopUpdatePreferences();
        if (currentPrefs.lastRunVersion && compareVersions(rt.version, currentPrefs.lastRunVersion) > 0) {
          setVersionJumpInfo({ previousVersion: currentPrefs.lastRunVersion, currentVersion: rt.version });
          void fetch("/api/actuator/desktop/updater/cleanup", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ currentVersion: rt.version }),
          }).catch(() => {});
        }
        if (currentPrefs.lastRunVersion !== rt.version) {
          const updatedPrefs = { ...currentPrefs, lastRunVersion: rt.version };
          saveDesktopUpdatePreferences(updatedPrefs);
          setUpdatePrefs(updatedPrefs);
        }
      } finally {
        if (active) setUpdateRuntimeReady(true);
      }
    };
    void initRuntime();
    return () => {
      active = false;
    };
  }, []);

  const handleCheckForUpdates = useCallback(
    async (source: "auto" | "manual", overrideNetwork?: UpdateNetworkMode) => {
      if (source === "auto" && updateCheckedThisSession.current) return;
      updateCheckedThisSession.current = true;
      const mode = overrideNetwork ?? updatePrefs.networkMode;
      setUpdateState((prev) => ({
        status: "checking",
        source,
        currentVersion: updateRuntime.version,
        targetKey: updateRuntime.targetKey,
        networkMode: mode,
        latest: prev?.latest ?? null,
        percent: 0,
        downloadedBytes: 0,
        totalBytes: 0,
        speedBytesPerSec: 0,
        retryAttempt: 0,
        retryTotal: 0,
        installerPath: prev?.installerPath ?? null,
        error: null,
        errorDetail: null,
        checkedAt: prev?.checkedAt ?? null,
      }));
      try {
        const resp = await fetch("/api/actuator/desktop/updater/check?includeActiveTasks=false", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            currentVersion: updateRuntime.version,
            targetKey: updateRuntime.targetKey,
            networkMode: mode,
            source,
          }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = (await resp.json()) as DesktopUpdaterState;
        setUpdateState(data);
        const nextPrefs = {
          ...readDesktopUpdatePreferences(),
          networkMode: mode,
          lastCheckAt: data.checkedAt || new Date().toISOString(),
        };
        saveDesktopUpdatePreferences(nextPrefs);
        setUpdatePrefs(nextPrefs);

        if (data.status === "error") {
          if (source === "manual") setUpdateModalOpen(true);
          return;
        }
        if (data.status === "up_to_date") {
          if (source === "manual") {
            onNotice({ state: "success", title: t("当前已是最新版本"), detail: `v${updateRuntime.version}` });
          }
          return;
        }
        if ((data.status === "available" || data.status === "ready") && data.latest) {
          if (source === "manual") {
            setUpdateModalOpen(true);
          } else if (
            data.latest.version !== nextPrefs.skippedVersion &&
            !promptedUpdateVersionsRef.current.has(data.latest.version)
          ) {
            promptedUpdateVersionsRef.current.add(data.latest.version);
            setUpdateModalOpen(true);
          }
        }
      } catch {
        const errState: DesktopUpdaterState = {
          status: "error",
          source,
          currentVersion: updateRuntime.version,
          targetKey: updateRuntime.targetKey,
          networkMode: mode,
          latest: null,
          percent: 0,
          downloadedBytes: 0,
          totalBytes: 0,
          speedBytesPerSec: 0,
          retryAttempt: 0,
          retryTotal: 0,
          installerPath: null,
          error: t("检查更新失败，您的网络环境似乎无法连接到Github"),
          errorDetail: "Unable to reach desktop update endpoint.",
          checkedAt: new Date().toISOString(),
        };
        setUpdateState(errState);
        if (source === "manual") setUpdateModalOpen(true);
      }
    },
    [onNotice, t, updatePrefs.networkMode, updateRuntime.targetKey, updateRuntime.version],
  );

  const handleCheckForUpdatesRef = useRef(handleCheckForUpdates);
  handleCheckForUpdatesRef.current = handleCheckForUpdates;

  useEffect(() => {
    if (!actuatorOnline || !updateRuntimeReady || updateCheckedThisSession.current) return;
    if (!shouldAutoCheckUpdates(readDesktopUpdatePreferences())) return;
    const timer = window.setTimeout(() => {
      if (!shouldAutoCheckUpdates(readDesktopUpdatePreferences())) return;
      void handleCheckForUpdatesRef.current("auto");
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [actuatorOnline, updateRuntimeReady]);

  useEffect(() => {
    const status = updateState?.status ?? null;
    if (
      (prevUpdateStatusRef.current === "downloading" || prevUpdateStatusRef.current === "verifying") &&
      status === "ready"
    ) {
      setUpdateToastDismissed(false);
    }
    prevUpdateStatusRef.current = status;
  }, [updateState?.status]);

  useEffect(() => {
    const status = updateState?.status;
    if (status !== "downloading" && status !== "verifying") return;
    const controller = new AbortController();
    let timer: number;
    const poll = async () => {
      try {
        const resp = await fetch("/api/actuator/desktop/updater/state?includeActiveTasks=false", {
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
        });
        if (resp.ok && !controller.signal.aborted) {
          const progress = (await resp.json()) as DesktopUpdaterState;
          if (!controller.signal.aborted) {
            setUpdateState((current) => (current?.status === status ? progress : current));
          }
        }
      } catch {
        // Keep the last progress until the next successful poll.
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(poll, 500);
      }
    };
    timer = window.setTimeout(poll, 500);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [updateState?.status]);

  const handleStartUpdateDownload = useCallback(async () => {
    setUpdateToastDismissed(false);
    const resp = await fetch("/api/actuator/desktop/updater/download?includeActiveTasks=false", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ networkMode: updatePrefs.networkMode }),
    });
    const data = await resp.json().catch(() => null);
    if (!resp.ok) {
      onNotice({
        state: "error",
        title: t("启动更新下载失败"),
        detail: data?.detail ? translateRuntimeMessage(String(data.detail)) : undefined,
      });
      return;
    }
    setUpdateState(data as DesktopUpdaterState);
  }, [onNotice, t, translateRuntimeMessage, updatePrefs.networkMode]);

  const handleCancelUpdateDownload = useCallback(async () => {
    const resp = await fetch("/api/actuator/desktop/updater/cancel?includeActiveTasks=false", { method: "POST" });
    const data = await resp.json().catch(() => null);
    if (resp.ok && data) setUpdateState(data as DesktopUpdaterState);
  }, []);

  const performInstallUpdate = useCallback(
    async (installerPath: string | null) => {
      if (!installerPath) return;
      setInstallingUpdate(true);
      try {
        const bridge = window.geefoxDesktop;
        if (!bridge?.installUpdate) {
          onNotice({
            state: "warning",
            title: t("当前运行在浏览器开发模式"),
            detail: t("安装包已就绪：{path}", { path: installerPath }),
          });
          setInstallingUpdate(false);
          return;
        }
        const res = await bridge.installUpdate({ installerPath, installKind: updateRuntime.installKind });
        if (res?.error) {
          onNotice({
            state: "error",
            title: t("启动更新安装失败"),
            detail: translateRuntimeMessage(res.error),
          });
          setInstallingUpdate(false);
          return;
        }
        if (res?.revealed) {
          setUpdateModalOpen(false);
          onNotice({
            state: "success",
            title: t("已打开安装包所在目录"),
            detail: t("请使用包管理器（例如 sudo apt install）完成覆盖安装。"),
          });
          setInstallingUpdate(false);
        }
      } catch (err) {
        onNotice({
          state: "error",
          title: t("启动更新安装失败"),
          detail: err instanceof Error ? translateRuntimeMessage(err.message) : String(err),
        });
        setInstallingUpdate(false);
      }
    },
    [onNotice, t, translateRuntimeMessage, updateRuntime.installKind],
  );

  const handleRequestInstallUpdate = useCallback(async () => {
    try {
      const resp = await fetch("/api/actuator/desktop/updater/state", { cache: "no-store" });
      await requireSuccess(resp, t("任务列表读取失败"));
      const latestState = (await resp.json()) as DesktopUpdaterState;
      setUpdateState(latestState);
      if (latestState.status !== "ready" || !latestState.installerPath) return;
      if (typeof latestState.activeTaskCount !== "number") throw new Error(t("任务列表读取失败"));
      if (latestState.activeTaskCount > 0) {
        setActiveTasksConfirm({ visible: true, activeTaskCount: latestState.activeTaskCount, stopping: false });
        return;
      }
      await performInstallUpdate(latestState.installerPath);
    } catch (err) {
      onNotice({
        state: "error",
        title: t("启动更新安装失败"),
        detail: err instanceof Error ? translateRuntimeMessage(err.message) : String(err),
      });
    }
  }, [onNotice, performInstallUpdate, t, translateRuntimeMessage]);

  const handleConfirmStopTasksAndUpdate = useCallback(async () => {
    setActiveTasksConfirm((prev) => ({ ...prev, stopping: true }));
    try {
      const resp = await fetch("/api/actuator/desktop/tasks/stop-all", { method: "POST" });
      await requireSuccess(resp, t("停止任务失败"));
      onReloadTasks();
      setActiveTasksConfirm({ visible: false, activeTaskCount: 0, stopping: false });
      await handleRequestInstallUpdate();
    } catch (err) {
      setActiveTasksConfirm((prev) => ({ ...prev, stopping: false }));
      onNotice({
        state: "error",
        title: t("停止任务失败"),
        detail: err instanceof Error ? translateRuntimeMessage(err.message) : String(err),
      });
    }
  }, [handleRequestInstallUpdate, onNotice, onReloadTasks, t, translateRuntimeMessage]);

  return {
    updateRuntime,
    updatePrefs,
    updateState,
    updateModalOpen,
    setUpdateModalOpen,
    updateToastDismissed,
    setUpdateToastDismissed,
    activeTasksConfirm,
    setActiveTasksConfirm,
    installingUpdate,
    versionJumpInfo,
    setVersionJumpInfo,
    handleSaveUpdatePrefs,
    openExternalSafe,
    handleCheckForUpdates,
    handleStartUpdateDownload,
    handleCancelUpdateDownload,
    performInstallUpdate,
    handleRequestInstallUpdate,
    handleConfirmStopTasksAndUpdate,
  };
}

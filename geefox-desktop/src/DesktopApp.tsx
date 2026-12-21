import { Fragment, Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Modal } from "@arco-design/web-react";
import {
  ArrowLeft, ArrowUpRight, CalendarClock, ChevronsRight, Database, Download, Github, Globe,
  LayoutTemplate, ListChecks, LoaderCircle, MonitorCog, Moon, Play, Settings, ShieldAlert, Sparkles, Sun, Waypoints,
} from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { StudioTooltipLayer } from "@/components/ui/StudioTooltipLayer";
import { WindowControls } from "./WindowControls";
import { DesktopNotice, SETTINGS_SAVED_TITLE, type OperationNotice } from "./DesktopNotice";
import { DesktopSystemStatus } from "./DesktopSystemStatus";
import { watchServiceHealth, type DesktopService } from "./serviceHealth";
import { DesktopWorkflowList } from "./DesktopWorkflowList";
import { ShareTemplateModal } from "./ShareTemplateModal";
import { MyTemplateSharesModal } from "./MyTemplateSharesModal";
import { TemplateCommunitySourcesModal } from "./components/TemplateCommunitySourcesModal";
import { invalidateTemplateCatalogCache, OFFICIAL_COMMUNITY_SOURCE, OFFICIAL_SOURCE_ID } from "./templateCommunity";
import type { TemplateCommunitySourceState } from "./templateSharingTypes";
import {
  clearDataMigrationNotice, readDataMigrationNotice, readDesktopGeneralSettings,
  readLastDesktopPage, saveDesktopGeneralSettings,
  type DesktopGeneralSettings, type DesktopPage, type DesktopTheme,
} from "./desktopPreferences";
import { setActiveLanguagePreference, syncLocaleFromEnvironment, useI18n, type LanguagePreference } from "@/i18n";
import { UpdateActiveTasksModal, UpdateModal, UpdateReadyToast, VersionJumpModal } from "./UpdateDialog";
import type { UpdateNetworkMode } from "./updatePreferences";
import type { RunFeedback } from "@/components/WorkflowRunControls";
import { RulesManagerView } from "./views/RulesManagerView";
import {
  DataCenterSkeleton,
  ProxyManagerSkeleton,
  RuntimeEnvSkeleton,
  ScheduleManagerSkeleton,
  SettingsSkeleton,
  TaskCenterSkeleton,
  TemplateCommunitySkeleton,
} from "./components/DesktopLoading";
import type {
  DesktopRuleRecord,
  DesktopRuntimeProfile,
  PendingTaskCheckpoint,
} from "./desktopTypes";
import { refreshNodeCatalog } from "@/engine/nodePackages";
import { NodeManagerModal } from "@/components/nodes/NodeManagerModal";
import { openNodeManager, useNodeManagerStore } from "@/store/useNodeManagerStore";
import { readPreference, savePreference } from "@/engine/appearance";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import type { GFlowWorkflow } from "@/protocol/types";
import type { InitialBootstrapPayload } from "./boot";
import { ScheduleEditorModal } from "./ScheduleEditorModal";
import { OutputTargetsModal } from "./OutputTargetsModal";
import {
  PROXY_DISPATCH_MODE_OPTIONS,
  type DesktopProxyProfile,
  type ProxyDispatchMode,
} from "./proxyTypes";
import {
  EMPTY_DATA_STATS,
  type DataCenterStats,
  type OutputTargetKind,
  type OutputTargetProfile,
  type StorageStatus,
} from "./dataCenterTypes";
import { requireSuccess, useDesktopEvents } from "./hooks/useDesktopEvents";
import { useDesktopUpdater } from "./hooks/useDesktopUpdater";
import { useDesktopRules } from "./hooks/useDesktopRules";
import { useDesktopTasks } from "./hooks/useDesktopTasks";
import { useDesktopSchedules } from "./hooks/useDesktopSchedules";

// Load secondary workbench pages only when opened.
const CoreStudioHost = lazy(() => import("./CoreStudioHost"));
const DesktopSettingsView = lazy(() => import("./DesktopSettingsView"));
const TemplateCommunityView = lazy(() => import("./TemplateCommunityView"));
const TaskCenterView = lazy(() => import("./views/TaskCenterView").then((m) => ({ default: m.TaskCenterView })));
const RuntimeEnvView = lazy(() => import("./views/RuntimeEnvView").then((m) => ({ default: m.RuntimeEnvView })));
const DataCenterView = lazy(() => import("./DataCenterView").then((m) => ({ default: m.DataCenterView })));
const ScheduleManagerView = lazy(() => import("./ScheduleManagerView").then((m) => ({ default: m.ScheduleManagerView })));
const ProxyManagerView = lazy(() => import("./ProxyManagerView").then((m) => ({ default: m.ProxyManagerView })));

type DesktopNavTab = DesktopPage | "studio-edit" | "studio-readonly";
const DESKTOP_NAV_ITEMS = [
  { id: "rules", label: "流程管理", Icon: Waypoints },
  { id: "tasks", label: "任务中心", Icon: ListChecks },
  { id: "schedules", label: "计划任务", Icon: CalendarClock },
  { id: "data", label: "数据中心", Icon: Database },
  { id: "runtime", label: "运行环境", Icon: MonitorCog },
  { id: "proxies", label: "代理网络", Icon: Globe },
  { id: "settings", label: "设置", Icon: Settings },
  { id: "community", label: "模板社区", Icon: LayoutTemplate },
] as const;

export function DesktopApp({ initialBootstrap }: { initialBootstrap?: InitialBootstrapPayload | null }) {
  const { t, translateRuntimeMessage } = useI18n();
  const actuatorOnline = useWorkflowStore((s) => s.actuatorOnline);
  const agentOnline = useWorkflowStore((s) => s.agentOnline);
  const [checkedServices, setCheckedServices] = useState({ actuator: false, agent: false });
  const activeWorkflowId = useWorkflowStore((s) => s.workflow.id);
  const currentWorkflow = useWorkflowStore((s) => s.workflow);
  const activeAgentWorkflowIds = useWorkflowStore((s) => s.activeAgentWorkflowIds);

  const [migrationNotice] = useState(readDataMigrationNotice);
  const [generalSettings, setGeneralSettings] = useState(readDesktopGeneralSettings);
  const [navTab, setNavTab] = useState<DesktopNavTab>(() => {
    if (migrationNotice) return "settings";
    return generalSettings.startupPage === "last" ? readLastDesktopPage() : generalSettings.startupPage;
  });
  const [editorOpening, setEditorOpening] = useState<{ workflow: GFlowWorkflow; reload: boolean } | null>(null);
  const navTabRef = useRef<string>(navTab);
  navTabRef.current = navTab;
  const [menuExpanded, setMenuExpanded] = useState(
    () => generalSettings.rememberMenu && readPreference("desktop.menu-expanded") === "true",
  );
  const menuToggle = useRef<HTMLButtonElement>(null);

  const [operationNotice, setOperationNotice] = useState<OperationNotice | null>(() => {
    if (!migrationNotice) return null;
    return migrationNotice.warning
      ? {
          state: "error",
          title: t("数据已迁移，旧目录未完全清理"),
          detail: translateRuntimeMessage(migrationNotice.warning),
        }
      : { state: "success", title: SETTINGS_SAVED_TITLE };
  });
  const [lastRunFeedback, setRunFeedback] = useState<RunFeedback | null>(null);
  const [shareDialog, setShareDialog] = useState<{ workflow?: GFlowWorkflow; templateId?: string; sourceId?: string } | null>(null);
  const [mySharesOpen, setMySharesOpen] = useState(false);
  const [mySharesSourceId, setMySharesSourceId] = useState<string | undefined>(undefined);
  const [sourcesModalOpen, setSourcesModalOpen] = useState(false);
  const [communityRefreshTick, setCommunityRefreshTick] = useState(0);
  const [communitySourcesState, setCommunitySourcesState] = useState<TemplateCommunitySourceState>({
    activeSourceId: OFFICIAL_SOURCE_ID,
    sources: [OFFICIAL_COMMUNITY_SOURCE],
  });
  const activeCommunitySource =
    communitySourcesState.sources.find((item) => item.id === communitySourcesState.activeSourceId)
    ?? OFFICIAL_COMMUNITY_SOURCE;

  useEffect(() => {
    const bridge = window.geefoxDesktop?.templateSources;
    if (!bridge) return;
    let alive = true;
    void bridge.list().then((result) => {
      if (alive && !("error" in result) && Array.isArray(result.sources) && result.sources.length) {
        setCommunitySourcesState(result);
      }
    }).catch(() => {});
    return () => { alive = false; };
  }, []);
  const [settingsTabRequest, setSettingsTabRequest] = useState<{
    tab: "general" | "editor" | "task" | "storage" | "agent" | "about";
    seq: number;
  } | null>(null);

  const [storageStatus, setStorageStatus] = useState<StorageStatus | null>(
    () => initialBootstrap?.storageStatus ?? null,
  );
  const [outputTargets, setOutputTargets] = useState<OutputTargetProfile[]>(
    () => initialBootstrap?.outputTargets ?? [],
  );
  const [proxies, setProxies] = useState<DesktopProxyProfile[]>(
    () => initialBootstrap?.proxies ?? [],
  );
  const [dataStats, setDataStats] = useState<DataCenterStats>(
    () => initialBootstrap?.dataStats ?? EMPTY_DATA_STATS,
  );
  const [outputTargetsModal, setOutputTargetsModal] = useState<{ open: boolean; kind?: OutputTargetKind }>({
    open: false,
  });
  const [runtimes, setRuntimes] = useState<DesktopRuntimeProfile[]>(
    () => (initialBootstrap?.runtimes as DesktopRuntimeProfile[] | undefined) ?? [],
  );
  const [activeRuntime, setActiveRuntime] = useState<DesktopRuntimeProfile | null>(() => {
    const active = initialBootstrap?.activeRuntime as DesktopRuntimeProfile | undefined;
    if (active) return active;
    const list = initialBootstrap?.runtimes as DesktopRuntimeProfile[] | undefined;
    return list?.[0] ?? null;
  });
  const [bootstrapLive, setBootstrapLive] = useState(() => Boolean(initialBootstrap?.fromLive));
  const [dataDir, setDataDir] = useState(migrationNotice?.dataDir ?? initialBootstrap?.dataDir);
  const [themePreview, setThemePreview] = useState<DesktopTheme | null>(null);
  const [systemTheme, setSystemTheme] = useState<"light" | "dark">(() =>
    matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
  );

  // Forward refs to break hook dependency cycles cleanly.
  const fetchBootstrapRef = useRef<() => Promise<boolean>>(async () => false);
  const fetchSchedulesRef = useRef<() => Promise<void>>(async () => {});
  const reloadTasksRef = useRef<() => void>(() => {});
  const setSchedulerSettingsRef = useRef<(s: any) => void>(() => {});
  const applyBootstrapSchedulesRef = useRef<(data: any, sameLimitEpoch: boolean) => void>(() => {});
  const sseConnectedRef = useRef(false);

  const openEditor = useCallback((workflow: GFlowWorkflow) => {
    setEditorOpening({ workflow, reload: navTabRef.current === "studio-readonly" });
    setNavTab("studio-edit");
  }, []);

  const rulesHook = useDesktopRules({
    initialBootstrap,
    navTabRef,
    openEditor,
    setNavTab,
    onSchedulesRefresh: useCallback(() => {
      void fetchSchedulesRef.current();
    }, []),
    onReloadTasks: useCallback(() => {
      reloadTasksRef.current();
    }, []),
    onNotice: setOperationNotice,
  });

  const tasksHook = useDesktopTasks({
    initialBootstrap,
    sseConnected: sseConnectedRef.current,
    navTab,
    setNavTab,
    onBootstrapRefresh: useCallback(() => fetchBootstrapRef.current(), []),
    onSchedulerSettingsUpdated: useCallback((settings) => {
      setSchedulerSettingsRef.current(settings);
    }, []),
    onNotice: setOperationNotice,
  });
  reloadTasksRef.current = tasksHook.reloadTasks;

  const fetchBootstrap = useCallback(async () => {
    const epoch = rulesHook.ruleWriteEpoch.current;
    const limitEpoch = tasksHook.taskLimitEpoch.current;
    try {
      const resp = await fetch("/api/actuator/desktop/bootstrap?summary=1", {
        cache: "no-store",
        signal: AbortSignal.timeout(3000),
      });
      if (!resp.ok) return false;
      const fromCache = resp.headers.get("X-Geefox-Source") === "cache";
      if (fromCache) return false;
      const data = await resp.json();
      if (epoch === rulesHook.ruleWriteEpoch.current) rulesHook.setRules(data.rules ?? []);
      if (data.taskStats) {
        tasksHook.setTaskResult((current) => ({
          ...current,
          stats: data.taskStats,
          ...(Array.isArray(data.pendingCheckpoints) ? { pendingCheckpoints: data.pendingCheckpoints } : {}),
          maxParallel: limitEpoch === tasksHook.taskLimitEpoch.current ? data.taskMaxParallel ?? current.maxParallel : current.maxParallel,
          captureStepScreenshots:
            limitEpoch === tasksHook.taskLimitEpoch.current
              ? (data.taskCaptureStepScreenshots ?? current.captureStepScreenshots ?? true)
              : current.captureStepScreenshots,
          skipAgentRunData:
            limitEpoch === tasksHook.taskLimitEpoch.current
              ? (data.skipAgentRunData ?? current.skipAgentRunData)
              : current.skipAgentRunData,
        }));
      }
      if (typeof data.dataDir === "string") setDataDir(data.dataDir);
      if (data.storageStatus) setStorageStatus(data.storageStatus);
      if (Array.isArray(data.outputTargets)) setOutputTargets(data.outputTargets);
      if (Array.isArray(data.proxies)) setProxies(data.proxies);
      if (data.dataStats) setDataStats(data.dataStats);
      applyBootstrapSchedulesRef.current(data, limitEpoch === tasksHook.taskLimitEpoch.current);
      setRuntimes(data.runtimes ?? []);
      setActiveRuntime(data.activeRuntime ?? data.runtimes?.[0] ?? null);
      setBootstrapLive(true);
      const currentAgent = useWorkflowStore.getState().agentOnline;
      useWorkflowStore.getState().setServiceHealth(true, currentAgent);
      return true;
    } catch {
      return false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rulesHook.ruleWriteEpoch, rulesHook.setRules, tasksHook.taskLimitEpoch, tasksHook.setTaskResult]);
  fetchBootstrapRef.current = fetchBootstrap;

  const schedulesHook = useDesktopSchedules({
    initialBootstrap,
    bootstrapLive,
    sseConnected: sseConnectedRef.current,
    navTab,
    setNavTab,
    writeRule: rulesHook.writeRule,
    fetchBootstrap,
    onReloadTasks: tasksHook.reloadTasks,
    onNotice: setOperationNotice,
  });
  fetchSchedulesRef.current = schedulesHook.fetchSchedules;
  setSchedulerSettingsRef.current = schedulesHook.setSchedulerSettings;
  applyBootstrapSchedulesRef.current = (data, sameLimitEpoch) => {
    if (Array.isArray(data.schedules)) schedulesHook.setSchedules(data.schedules);
    if (data.scheduleStats) schedulesHook.setScheduleStats(data.scheduleStats);
    if (sameLimitEpoch && data.schedulerSettings) {
      schedulesHook.setSchedulerSettings(data.schedulerSettings);
    }
    if (Array.isArray(data.missedSchedules)) schedulesHook.setMissedSchedules(data.missedSchedules);
  };

  const { connected: sseConnected } = useDesktopEvents(bootstrapLive && actuatorOnline, {
    onTasksChanged: () => {
      tasksHook.reloadTasks();
    },
    onRulesChanged: () => {
      void rulesHook.refreshRules();
    },
    onSchedulesChanged: () => {
      void schedulesHook.fetchSchedules();
    },
    onDataChanged: () => {
      void fetchBootstrap();
    },
    onRuntimesChanged: () => {
      void fetchBootstrap();
    },
    onProxiesChanged: () => {
      void fetchBootstrap();
    },
    onReconnect: () => {
      void fetchBootstrap();
      tasksHook.reloadTasks();
    },
    onVisible: () => {
      void fetchBootstrap();
      tasksHook.reloadTasks();
    },
  });
  sseConnectedRef.current = sseConnected;

  const updater = useDesktopUpdater({
    actuatorOnline,
    onNotice: setOperationNotice,
    onReloadTasks: tasksHook.reloadTasks,
  });

  const openShareTemplate = useCallback(
    async (workflowOrRule: GFlowWorkflow | DesktopRuleRecord) => {
      if ("nodes" in workflowOrRule && Array.isArray(workflowOrRule.nodes)) {
        setShareDialog({ workflow: structuredClone(workflowOrRule as GFlowWorkflow) });
        return;
      }
      try {
        const wf = await rulesHook.resolveRuleWorkflow(workflowOrRule as DesktopRuleRecord);
        setShareDialog({ workflow: structuredClone(wf) });
      } catch (err) {
        setOperationNotice({
          state: "error",
          title: err instanceof Error ? translateRuntimeMessage(err.message) : t("读取流程详情失败"),
        });
      }
    },
    [rulesHook, t, translateRuntimeMessage],
  );

  const openRuleInEditor = useCallback(
    (rule: DesktopRuleRecord) => {
      void rulesHook
        .resolveRuleWorkflow(rule)
        .then((wf) => openEditor(wf))
        .catch((err) => {
          setOperationNotice({
            state: "error",
            title: err instanceof Error ? translateRuntimeMessage(err.message) : t("读取流程详情失败"),
          });
        });
    },
    [openEditor, rulesHook, t, translateRuntimeMessage],
  );

  // Misc side effects & global listeners.
  useEffect(() => {
    if (migrationNotice) clearDataMigrationNotice();
  }, [migrationNotice]);

  useEffect(() => {
    const saved = () => setOperationNotice({ state: "success", title: SETTINGS_SAVED_TITLE });
    window.addEventListener("geefox:settings-saved", saved);
    return () => window.removeEventListener("geefox:settings-saved", saved);
  }, []);

  useEffect(() => {
    if (navTab !== "studio-edit") setRunFeedback(null);
  }, [navTab]);

  useEffect(() => {
    if (!operationNotice || operationNotice.state === "error") return;
    const timer = window.setTimeout(() => setOperationNotice(null), 3200);
    return () => window.clearTimeout(timer);
  }, [operationNotice]);

  useEffect(() => {
    const onOpenTargets = (evt: Event) => {
      const detail = (evt as CustomEvent<{ kind?: OutputTargetKind }>).detail;
      setOutputTargetsModal({ open: true, kind: detail?.kind });
    };
    const onOpenProxies = () => setNavTab("proxies");
    const onOpenRuntime = () => {
      useNodeManagerStore.getState().closeNodeManager();
      setNavTab("runtime");
    };
    window.addEventListener("geefox:open-output-targets", onOpenTargets);
    window.addEventListener("geefox:open-proxies", onOpenProxies);
    window.addEventListener("geefox:open-runtime", onOpenRuntime);
    return () => {
      window.removeEventListener("geefox:open-output-targets", onOpenTargets);
      window.removeEventListener("geefox:open-proxies", onOpenProxies);
      window.removeEventListener("geefox:open-runtime", onOpenRuntime);
    };
  }, []);

  const themeChoice = (navTab === "settings" ? themePreview : null) ?? generalSettings.theme;
  const theme = themeChoice === "system" ? systemTheme : themeChoice;

  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: dark)");
    const update = () => setSystemTheme(media.matches ? "dark" : "light");
    media.addEventListener("change", update);
    update();
    return () => media.removeEventListener("change", update);
  }, []);

  useLayoutEffect(() => {
    document.body.dataset.theme = theme;
    if (theme === "dark") document.body.setAttribute("arco-theme", "dark");
    else document.body.removeAttribute("arco-theme");
  }, [theme]);

  useEffect(() => {
    if (window.location.protocol === "geefox:") {
      void fetch(`/__win__/theme?value=${generalSettings.theme}`, { method: "POST" }).catch(() => {});
    }
  }, [generalSettings.theme]);

  useEffect(() => {
    window.geefoxDesktop?.setCloseBehavior?.(generalSettings.closeBehavior);
  }, [generalSettings.closeBehavior]);

  useEffect(() => {
    window.geefoxDesktop?.setGpuAcceleration?.(generalSettings.gpuAcceleration);
  }, [generalSettings.gpuAcceleration]);

  useEffect(() => {
    syncLocaleFromEnvironment();
    window.geefoxDesktop?.setLanguage?.(generalSettings.language);
    if (window.location.protocol === "geefox:") {
      void fetch(`/__win__/language?value=${encodeURIComponent(generalSettings.language)}`, { method: "POST" }).catch(() => {});
    }
  }, [generalSettings.language]);

  useEffect(() => {
    if (navTab !== "studio-edit" && navTab !== "studio-readonly") savePreference("desktop.last-page", navTab);
  }, [navTab]);

  useEffect(() => {
    if (generalSettings.rememberMenu) savePreference("desktop.menu-expanded", String(menuExpanded));
  }, [generalSettings.rememberMenu, menuExpanded]);

  useEffect(() => {
    if (initialBootstrap?.fromLive || initialBootstrap?.actuatorOnline || initialBootstrap?.agentOnline) {
      const state = useWorkflowStore.getState();
      state.setServiceHealth(
        initialBootstrap.actuatorOnline ?? (Boolean(initialBootstrap.fromLive) || state.actuatorOnline),
        initialBootstrap.agentOnline ?? state.agentOnline,
      );
    }
  }, [initialBootstrap]);

  // Poll until live Python sidecar responds.
  useEffect(() => {
    if (bootstrapLive) return;
    let cancelled = false;
    let timer: number;
    const poll = async () => {
      const isLive = await fetchBootstrap();
      if (!isLive && !cancelled) timer = window.setTimeout(poll, 450);
    };
    void poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [bootstrapLive, fetchBootstrap]);

  useEffect(() => {
    if (actuatorOnline) void fetchBootstrap();
  }, [fetchBootstrap, actuatorOnline]);

  useEffect(() => {
    const report = (service: DesktopService, online: boolean) => {
      const state = useWorkflowStore.getState();
      if (service === "actuator" && state.actuatorOnline !== online) state.setServiceHealth(online, state.agentOnline);
      if (service === "agent" && state.agentOnline !== online) state.setServiceHealth(state.actuatorOnline, online);
      setCheckedServices((previous) => (previous[service] ? previous : { ...previous, [service]: true }));
    };
    const stopActuator = watchServiceHealth("actuator", (online) => report("actuator", online));
    const stopAgent = watchServiceHealth("agent", (online) => report("agent", online));
    return () => {
      stopActuator();
      stopAgent();
    };
  }, []);

  useEffect(() => {
    if (!actuatorOnline) return;
    const controller = new AbortController();
    const refresh = () => void refreshNodeCatalog(controller.signal).catch(() => {});
    refresh();
    const timer = window.setInterval(refresh, 12000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [actuatorOnline]);

  useEffect(() => {
    if (!editorOpening || navTab !== "studio-edit") return;
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        const state = useWorkflowStore.getState();
        const { workflow, reload } = editorOpening;
        if (state.workflow.id !== workflow.id || reload || state.sessionId.startsWith("task_")) {
          state.loadWorkflow(workflow, false);
        }
        setEditorOpening(null);
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [editorOpening, navTab]);

  const toggleTheme = useCallback(() => {
    const next: DesktopGeneralSettings = { ...generalSettings, theme: theme === "dark" ? "light" : "dark" };
    saveDesktopGeneralSettings(next);
    setThemePreview(null);
    setGeneralSettings(next);
  }, [generalSettings, theme]);

  const handleSaveGeneral = (settings: DesktopGeneralSettings) => {
    if (!saveDesktopGeneralSettings(settings)) throw new Error(t("无法写入通用设置，请重试。"));
    setGeneralSettings(settings);
    setActiveLanguagePreference(settings.language);
  };

  const handleChangeLanguage = useCallback(
    (language: LanguagePreference) => {
      const next: DesktopGeneralSettings = { ...generalSettings, language };
      saveDesktopGeneralSettings(next);
      setGeneralSettings(next);
      setActiveLanguagePreference(language);
      window.geefoxDesktop?.setLanguage?.(language);
      if (window.location.protocol === "geefox:") {
        void fetch(`/__win__/language?value=${encodeURIComponent(language)}`, { method: "POST" }).catch(() => {});
      }
    },
    [generalSettings],
  );

  const openSettingsPage = (tab: "general" | "editor" | "task" | "storage" | "agent" | "about" = "general") => {
    setSettingsTabRequest((prev) => ({ tab, seq: (prev?.seq ?? 0) + 1 }));
    setNavTab("settings");
  };

  const handleSetDefaultRuntime = async (runtimeId: string) => {
    const resp = await fetch(`/api/actuator/desktop/runtimes/${encodeURIComponent(runtimeId)}/default`, {
      method: "POST",
    });
    await requireSuccess(resp, t("设置默认环境失败"));
    const data = await resp.json();
    setRuntimes(data.runtimes ?? []);
    setActiveRuntime(data.activeRuntime ?? null);
    await fetchBootstrap();
  };

  const handleUpdateRuntime = async (runtimeId: string, patch: Partial<DesktopRuntimeProfile>) => {
    const resp = await fetch(`/api/actuator/desktop/runtimes/${encodeURIComponent(runtimeId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    await requireSuccess(resp, t("保存浏览器配置失败"));
    const updated: DesktopRuntimeProfile = await resp.json();
    setRuntimes((current) => current.map((runtime) => (runtime.id === updated.id ? updated : runtime)));
    setActiveRuntime((current) => (current?.id === updated.id ? updated : current));
  };

  const handleProbeRuntime = async (runtimeId: string): Promise<DesktopRuntimeProfile> => {
    const resp = await fetch(`/api/actuator/desktop/runtimes/${encodeURIComponent(runtimeId)}/probe`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ liveLaunch: true }),
    });
    await requireSuccess(resp, t("检测浏览器失败"));
    const updated: DesktopRuntimeProfile = await resp.json();
    setRuntimes((current) => current.map((runtime) => (runtime.id === updated.id ? updated : runtime)));
    setActiveRuntime((current) => (current?.id === updated.id ? updated : current));
    setOperationNotice(
      updated.probe.status === "error"
        ? {
            state: "error",
            title: t("{name}检测失败", { name: translateRuntimeMessage(updated.name) }),
            detail: updated.probe.error ? translateRuntimeMessage(updated.probe.error) : undefined,
          }
        : { state: "success", title: t("{name}检测完成。", { name: translateRuntimeMessage(updated.name) }) },
    );
    return updated;
  };

  const inStudio = navTab === "studio-edit" || navTab === "studio-readonly";
  const runFeedback = navTab === "studio-edit" && lastRunFeedback?.workflowId === activeWorkflowId ? lastRunFeedback : null;
  const retryMessage =
    navTab === "tasks" && tasksHook.taskListUnavailable
      ? t("任务列表读取失败，正在重试。")
      : navTab === "studio-readonly" && tasksHook.taskDetailUnavailable
        ? t("任务详情暂时无法刷新，正在重试。")
        : "";
  const { taskResult } = tasksHook;
  const waitingHumanCount = Math.max(taskResult.stats.waitingHuman ?? 0, taskResult.pendingCheckpoints?.length ?? 0);
  const activeTaskCount = taskResult.stats.running + (taskResult.stats.queued ?? 0) + (taskResult.stats.paused ?? 0);
  const queuedCount = taskResult.stats.queued ?? 0;
  const pausedCount = taskResult.stats.paused ?? 0;
  const taskCountHint =
    waitingHumanCount > 0
      ? t("{running} 个运行中（{waiting} 待人工介入），{queued} 个排队，{paused} 个已暂停", {
          running: taskResult.stats.running,
          waiting: waitingHumanCount,
          queued: queuedCount,
          paused: pausedCount,
        })
      : t("{running} 个运行中，{queued} 个排队，{paused} 个已暂停", {
          running: taskResult.stats.running,
          queued: queuedCount,
          paused: pausedCount,
        });
  const visibleHumanAlerts = (taskResult.pendingCheckpoints ?? []).filter((item: PendingTaskCheckpoint) => {
    if (navTab === "tasks") return false;
    if (navTab === "studio-readonly" && tasksHook.activeTaskDetail?.runId === item.runId) return false;
    return true;
  });
  const menuToggleLabel = menuExpanded ? t("收起菜单") : t("展开菜单");
  const runtimeStatus =
    !actuatorOnline || !bootstrapLive || !activeRuntime
      ? "pending"
      : activeRuntime.probe?.status === "error" && activeRuntime.probe.mode === activeRuntime.connectionMode
        ? "probe_error"
        : activeRuntime.connectionMode === "connect"
          ? activeRuntime.probe?.status === "online"
            ? "connected"
            : "connecting"
          : activeRuntime.installation?.configuredPathMissing
            ? "path_missing"
            : activeRuntime.installation?.installed
              ? "installed"
              : "not_installed";
  const runtimeReady =
    runtimeStatus === "pending" || runtimeStatus === "connecting"
      ? null
      : runtimeStatus === "connected" || runtimeStatus === "installed";
  const runtimeAvailability = {
    pending: t("等待检测"),
    probe_error: t("环境检测未通过"),
    connected: t("已连接"),
    connecting: t("等待连接"),
    path_missing: t("浏览器路径失效"),
    installed: t("浏览器已安装"),
    not_installed: t("未检测到浏览器"),
  }[runtimeStatus];

  const pageSubtitle = {
    rules: t("流程管理"),
    tasks: t("任务中心"),
    schedules: t("计划任务"),
    data: t("数据中心"),
    runtime: t("运行环境"),
    proxies: t("代理网络"),
    settings: t("设置"),
    community: t("模板社区"),
    "studio-edit": t("流程编排"),
    "studio-readonly": t("任务执行详情"),
  }[navTab];

  const leaveStudio = () => {
    setEditorOpening(null);
    setNavTab(navTab === "studio-readonly" ? "tasks" : "rules");
  };

  const studioLoading = inStudio ? (
    <div className="workbench desktop-studio-loading">
      <header className="workbench-header">
        <div className="workbench-identity">
          <div className="workbench-brand cursor-pointer" onClick={leaveStudio}>
            <span className="brand-mark">
              <img src={`${import.meta.env.BASE_URL}logo.svg`} alt="" />
            </span>
            <h1>
              GeeFox <span className="desktop-brand-edition">Desktop</span>
            </h1>
          </div>
          <span className="h-4 w-px bg-[var(--line)] mx-1" aria-hidden="true" />
          <span className="text-xs font-semibold text-[var(--muted)]">{pageSubtitle}</span>
        </div>
        <div />
        <div className="header-actions">
          <StudioButton
            className="studio-button"
            onClick={leaveStudio}
            title={navTab === "studio-readonly" ? t("返回任务中心") : t("返回流程管理")}
          >
            <ArrowLeft size={14} />
            <span>{navTab === "studio-readonly" ? t("返回任务中心") : t("返回流程管理")}</span>
          </StudioButton>
          <StudioButton
            className="studio-icon-button theme-switch"
            aria-label={theme === "dark" ? t("切换到亮色模式") : t("切换到深色模式")}
            title={theme === "dark" ? t("切换到亮色模式") : t("切换到深色模式")}
            onClick={toggleTheme}
          >
            {theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}
          </StudioButton>
          <WindowControls />
        </div>
      </header>
      <main className="studio-workspace desktop-studio-loading-stage" role="status" aria-live="polite" aria-busy="true">
        <div className="desktop-studio-loading-card">
          <div className="desktop-studio-loading-spinner" aria-hidden="true">
            <LoaderCircle size={24} className="desktop-studio-spin" />
          </div>
          <strong className="desktop-studio-loading-title">
            {navTab === "studio-readonly" ? t("正在加载任务执行详情") : t("正在加载流程编排画布")}
          </strong>
          <p className="desktop-studio-loading-desc">{t("正在初始化画布引擎与节点组件…")}</p>
          <div className="desktop-studio-loading-track" aria-hidden="true">
            <div className="desktop-studio-loading-bar" />
          </div>
        </div>
      </main>
    </div>
  ) : null;

  const { updateState, updateRuntime } = updater;
  const { taskRule, taskPickerOpen, submittingTask } = tasksHook;
  const taskRuleFields = taskRule ? (taskRule.inputs ?? taskRule.workflow?.inputs ?? []) : [];
  const taskRuleNodes = taskRule ? (taskRule.workflow?.nodes ?? taskRule.workflowPreview?.nodes ?? []) : [];

  return (
    <>
      {inStudio ? (
        editorOpening && navTab === "studio-edit" ? (
          studioLoading
        ) : (
          <Suspense fallback={studioLoading}>
            <CoreStudioHost
              mode={navTab === "studio-readonly" ? "readonly" : "edit"}
              theme={theme}
              onToggleTheme={toggleTheme}
              onBack={leaveStudio}
              onSaveRule={rulesHook.writeRule}
              onRuleUpdated={rulesHook.handleRuleUpdated}
              outputTargets={bootstrapLive ? outputTargets : undefined}
              proxies={bootstrapLive ? proxies : undefined}
              onShareWorkflow={(wf) => void openShareTemplate(wf)}
              onWorkflowOperation={rulesHook.runDesktopWorkflowOperation}
              onNotice={setOperationNotice}
              onRunFeedback={setRunFeedback}
              onTaskAction={navTab === "studio-readonly" ? (task, action) => void tasksHook.handleTaskAction(task, action) : undefined}
              pendingTaskAction={tasksHook.pendingTaskAction}
              taskMeta={navTab === "studio-readonly" ? tasksHook.activeTaskDetail : null}
              stepScreenshotsEnabled={taskResult.captureStepScreenshots ?? true}
              autoSaveWorkflow={generalSettings.autoSaveWorkflow}
              onOpenScreenshotSettings={() => openSettingsPage("task")}
              onOpenScheduleForWorkflow={navTab === "studio-edit" ? schedulesHook.handleOpenScheduleForStudioWorkflow : undefined}
              activeRuntime={
                activeRuntime ? { id: activeRuntime.id, kind: activeRuntime.kind, name: translateRuntimeMessage(activeRuntime.name) } : null
              }
              onOpenRuntime={() => setNavTab("runtime")}
              onOpenRuleEdit={
                navTab === "studio-readonly" && tasksHook.activeTaskDetail
                  ? () => {
                      const detail = tasksHook.activeTaskDetail!;
                      const rule = rulesHook.rules.find((r) => r.id === detail.ruleId);
                      if (rule) openRuleInEditor(rule);
                      else openEditor(detail.workflowSnapshot);
                    }
                  : undefined
              }
              onTriggerTaskRun={
                navTab === "studio-readonly" &&
                tasksHook.activeTaskDetail &&
                rulesHook.rules.some(({ id }) => id === tasksHook.activeTaskDetail?.ruleId)
                  ? async () => {
                      const rule = rulesHook.rules.find((r) => r.id === tasksHook.activeTaskDetail?.ruleId);
                      if (rule) tasksHook.chooseTaskRuntime(rule);
                    }
                  : undefined
              }
            />
          </Suspense>
        )
      ) : (
        <div
          className="workbench desktop-workbench"
          data-menu-expanded={menuExpanded}
          data-menu-position={generalSettings.menuPosition}
        >
          <header className="workbench-header">
            <div className="workbench-identity">
              <div className="workbench-brand cursor-pointer" onClick={() => setNavTab("rules")}>
                <span className="brand-mark">
                  <img src={`${import.meta.env.BASE_URL}logo.svg`} alt="" />
                </span>
                <h1>
                  GeeFox <span className="desktop-brand-edition">Desktop</span>
                </h1>
              </div>
              <span className="h-4 w-px bg-[var(--line)] mx-1" aria-hidden="true" />
              <span className="text-xs font-semibold text-[var(--muted)]">{pageSubtitle}</span>
            </div>

            <div />

            <div className="header-actions">
              {(updateState?.status === "available" ||
                updateState?.status === "downloading" ||
                updateState?.status === "verifying" ||
                updateState?.status === "ready") &&
                updateState.latest && (
                  <StudioButton
                    className="studio-button desktop-update-pill"
                    data-status={updateState.status}
                    aria-label={t("软件更新状态")}
                    onClick={() => updater.setUpdateModalOpen(true)}
                  >
                    {updateState.status === "downloading" || updateState.status === "verifying" ? (
                      <>
                        <Download size={14} aria-hidden="true" />
                        <span className="tabular-nums">{t("更新 {percent}%", { percent: updateState.percent })}</span>
                      </>
                    ) : updateState.status === "ready" ? (
                      <>
                        <Download size={14} aria-hidden="true" />
                        <span>{t("更新就绪 · v{version}", { version: updateState.latest.version })}</span>
                      </>
                    ) : (
                      <>
                        <Sparkles size={14} aria-hidden="true" />
                        <span>{t("新版本 v{version}", { version: updateState.latest.version })}</span>
                      </>
                    )}
                  </StudioButton>
                )}
              <a
                className="studio-button desktop-github-link"
                href="https://github.com/gee-fox/geefox"
                target="_blank"
                rel="noopener noreferrer"
                aria-label={t("在浏览器中打开 GeeFox 的 GitHub 仓库")}
                data-tooltip={t("打开 GitHub 仓库")}
              >
                <Github size={16} aria-hidden="true" />
                <span>GitHub</span>
                <ArrowUpRight className="desktop-github-arrow" size={13} aria-hidden="true" />
              </a>
              <DesktopSystemStatus
                actuatorOnline={actuatorOnline || (checkedServices.actuator ? false : null)}
                agentOnline={agentOnline || (checkedServices.agent ? false : null)}
                runtimeReady={runtimeReady}
                runtimeName={activeRuntime?.name || t("未选择")}
                runtimeAvailability={runtimeAvailability}
                onSwitchRuntime={() => setNavTab("runtime")}
              />
              <StudioButton
                className="studio-icon-button theme-switch"
                aria-label={theme === "dark" ? t("切换到亮色模式") : t("切换到深色模式")}
                title={theme === "dark" ? t("切换到亮色模式") : t("切换到深色模式")}
                onClick={toggleTheme}
              >
                {theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}
              </StudioButton>
              <WindowControls />
            </div>
          </header>

          <nav
            className="desktop-floating-island"
            aria-label={t("桌面导航")}
            onKeyDown={(event) => {
              if (event.key !== "Escape" || !menuExpanded) return;
              event.preventDefault();
              setMenuExpanded(false);
              menuToggle.current?.focus();
            }}
          >
            <div id="desktop-nav-destinations" className="desktop-island-items">
              {DESKTOP_NAV_ITEMS.map(({ id, label: rawLabel, Icon }) => {
                const label = t(rawLabel);
                const hasTasks = id === "tasks" && activeTaskCount > 0;
                const hasMissedSchedules = id === "schedules" && schedulesHook.missedSchedules.length > 0;
                const hasSchedules = id === "schedules" && (schedulesHook.scheduleStats.active > 0 || hasMissedSchedules);
                return (
                  <Fragment key={id}>
                    {id === "community" && <div className="desktop-island-divider" aria-hidden="true" />}
                    <StudioButton
                      className="desktop-island-btn"
                      aria-label={label}
                      aria-current={navTab === id ? "page" : undefined}
                      data-tooltip={
                        hasTasks
                          ? `${label} · ${taskCountHint}`
                          : hasMissedSchedules
                            ? t("{label} · {count} 个待确认补跑", { label, count: schedulesHook.missedSchedules.length })
                            : hasSchedules
                              ? t("{label} · {count} 个生效中", { label, count: schedulesHook.scheduleStats.active })
                              : menuExpanded
                                ? undefined
                                : label
                      }
                      onClick={() => {
                        if (id === "settings") setSettingsTabRequest(null);
                        setNavTab(id);
                      }}
                    >
                      <span className="desktop-island-icon" aria-hidden="true">
                        <Icon size={18} strokeWidth={1.75} />
                        {hasTasks && <span className="desktop-island-task-dot" data-attention={waitingHumanCount > 0 ? "human" : undefined} />}
                        {hasSchedules && (
                          <span className="desktop-island-task-dot" data-attention={hasMissedSchedules ? "human" : "schedule"} />
                        )}
                      </span>
                      <span className="desktop-island-label" aria-hidden="true">
                        {label}
                      </span>
                    </StudioButton>
                  </Fragment>
                );
              })}
            </div>
            <div className="desktop-island-divider" aria-hidden="true" />
            <StudioButton
              ref={menuToggle}
              className="desktop-island-btn desktop-island-toggle"
              aria-label={menuToggleLabel}
              title={menuExpanded ? undefined : menuToggleLabel}
              aria-expanded={menuExpanded}
              aria-controls="desktop-nav-destinations"
              onClick={() => setMenuExpanded((expanded) => !expanded)}
            >
              <span className="desktop-island-icon" aria-hidden="true">
                <ChevronsRight size={17} />
              </span>
              <span className="desktop-island-label" aria-hidden="true">
                {menuToggleLabel}
              </span>
            </StudioButton>
          </nav>

          <main className="studio-workspace desktop-shell">
            {navTab === "rules" && (
              <RulesManagerView
                rules={rulesHook.displayRules}
                refreshing={rulesHook.rulesRefreshing}
                activeAgentWorkflowIds={activeAgentWorkflowIds}
                onEditRule={openRuleInEditor}
                onRunRule={tasksHook.chooseTaskRuntime}
                onScheduleRule={schedulesHook.handleOpenScheduleForRule}
                onCreateRule={() => void rulesHook.handleCreateRule()}
                onImportRule={(f) => void rulesHook.handleImportRule(f)}
                onOpenNodeManager={() => openNodeManager({ workflowContext: null })}
                onDuplicateRule={(r) => void rulesHook.handleDuplicateRule(r)}
                onShareRule={(rule) => void openShareTemplate(rule)}
                onDeleteRule={rulesHook.setPendingRuleDelete}
                onExportRule={rulesHook.handleExportRule}
                onBatchRun={rulesHook.handleBatchRun}
                onBatchExport={rulesHook.handleBatchExport}
                onBatchMeta={rulesHook.handleBatchMeta}
                onBatchDelete={rulesHook.handleBatchDelete}
                onRuleUpdated={rulesHook.handleRuleUpdated}
                onNotice={setOperationNotice}
              />
            )}

            {navTab === "community" && (
              <Suspense fallback={<TemplateCommunitySkeleton />}>
                <TemplateCommunityView
                  currentVersion={updateRuntime.version}
                  activeSource={activeCommunitySource}
                  refreshTick={communityRefreshTick}
                  onOpenManageSources={() => setSourcesModalOpen(true)}
                  onUse={rulesHook.handleUseTemplate}
                  onOpenMyShares={() => {
                    setMySharesSourceId(activeCommunitySource.id);
                    setMySharesOpen(true);
                  }}
                  onOpenExternal={(url) => void updater.openExternalSafe(url)}
                />
              </Suspense>
            )}

            {navTab === "schedules" && (
              <Suspense fallback={<ScheduleManagerSkeleton />}>
                <ScheduleManagerView
                  schedules={schedulesHook.schedules}
                  stats={schedulesHook.scheduleStats}
                  missedSchedules={schedulesHook.missedSchedules}
                  loading={schedulesHook.scheduleLoading}
                  closeBehavior={generalSettings.closeBehavior}
                  pendingActionId={schedulesHook.pendingScheduleActionId}
                  missedActionBusy={schedulesHook.missedActionBusy}
                  onCreateSchedule={() => {
                    if (!rulesHook.rules.length) {
                      setOperationNotice({ state: "error", title: t("请先在流程管理中创建至少一个流程，再设置计划任务。") });
                      return;
                    }
                    schedulesHook.setScheduleModal({ editing: null, ruleId: rulesHook.rules[0]?.id ?? null });
                  }}
                  onEditSchedule={(sch) => schedulesHook.setScheduleModal({ editing: sch, ruleId: sch.ruleId })}
                  onToggleEnabled={(sch, enabled) => void schedulesHook.handleToggleSchedule(sch, enabled)}
                  onRunNow={(sch) => void schedulesHook.handleRunScheduleNow(sch)}
                  onDeleteSchedule={schedulesHook.setPendingScheduleDelete}
                  onRunMissedSchedules={(ids) => void schedulesHook.handleRunMissedSchedules(ids)}
                  onDismissMissedSchedules={(ids) => void schedulesHook.handleDismissMissedSchedules(ids)}
                  onOpenTaskDetail={(runId) => void tasksHook.openTaskReplayDetail(runId)}
                  onOpenGeneralSettings={() => openSettingsPage("general")}
                  onOpenScheduleSettings={() => openSettingsPage("task")}
                />
              </Suspense>
            )}

            {navTab === "tasks" && (
              <Suspense fallback={<TaskCenterSkeleton />}>
                <TaskCenterView
                  result={taskResult}
                  query={tasksHook.taskQuery}
                  status={tasksHook.taskStatus}
                  onSearch={(query) => {
                    tasksHook.setTaskQuery(query);
                    tasksHook.setTaskPage(1);
                  }}
                  onStatusChange={(status) => {
                    tasksHook.setTaskStatus(status);
                    tasksHook.setTaskPage(1);
                  }}
                  onPage={tasksHook.setTaskPage}
                  onPageSizeChange={(size) => {
                    tasksHook.setTaskPageSize(size);
                    tasksHook.setTaskPage(1);
                  }}
                  loading={tasksHook.taskLoading}
                  onOpenTaskDetail={(runId, options) => void tasksHook.openTaskReplayDetail(runId, options)}
                  onTaskAction={(task, action) => void tasksHook.handleTaskAction(task, action)}
                  onDeleteTask={tasksHook.setPendingTaskDelete}
                  pendingAction={tasksHook.pendingTaskAction}
                  onCreateTask={() => tasksHook.setTaskPickerOpen(true)}
                />
              </Suspense>
            )}

            {navTab === "data" && (
              <Suspense fallback={<DataCenterSkeleton />}>
                <DataCenterView
                  initialStats={dataStats}
                  outputTargets={outputTargets}
                  onOpenTaskDetail={(runId) => void tasksHook.openTaskReplayDetail(runId)}
                  onOpenOutputTargets={(kind) => setOutputTargetsModal({ open: true, kind })}
                  onStatsChange={setDataStats}
                  onNotice={setOperationNotice}
                />
              </Suspense>
            )}

            {navTab === "runtime" && (
              <Suspense fallback={<RuntimeEnvSkeleton />}>
                <RuntimeEnvView
                  runtimes={runtimes}
                  bootstrapLive={bootstrapLive}
                  onSetDefault={handleSetDefaultRuntime}
                  onUpdateRuntime={handleUpdateRuntime}
                  onProbeRuntime={handleProbeRuntime}
                  onRefreshBootstrap={fetchBootstrap}
                  onNotice={setOperationNotice}
                />
              </Suspense>
            )}

            {navTab === "proxies" && (
              <Suspense fallback={<ProxyManagerSkeleton />}>
                <ProxyManagerView
                  proxies={proxies}
                  onProxiesChange={setProxies}
                  onRefreshBootstrap={fetchBootstrap}
                  onNotice={setOperationNotice}
                />
              </Suspense>
            )}

            {navTab === "settings" && (
              <Suspense fallback={<SettingsSkeleton />}>
                <DesktopSettingsView
                  general={generalSettings}
                  startupMenus={DESKTOP_NAV_ITEMS.map((item) => ({ ...item, label: t(item.label) }))}
                  dataDir={dataDir}
                  maxParallel={taskResult.maxParallel}
                  captureStepScreenshots={taskResult.captureStepScreenshots ?? true}
                  skipAgentRunData={taskResult.skipAgentRunData ?? true}
                  schedulerSettings={schedulesHook.schedulerSettings}
                  storageStatus={storageStatus}
                  outputTargets={outputTargets}
                  initialTab={settingsTabRequest}
                  updatePrefs={updater.updatePrefs}
                  updateState={updateState}
                  updateRuntime={updateRuntime}
                  onSaveUpdatePrefs={updater.handleSaveUpdatePrefs}
                  onCheckUpdateManual={() => void updater.handleCheckForUpdates("manual")}
                  onOpenUpdateModal={() => updater.setUpdateModalOpen(true)}
                  onOpenExternalUrl={(url) => void updater.openExternalSafe(url)}
                  onChangeLanguage={handleChangeLanguage}
                  onSaveGeneral={handleSaveGeneral}
                  onSaveTaskSettings={tasksHook.handleSaveTaskSettings}
                  onPreviewTheme={setThemePreview}
                  onStorageUpdated={(nextStatus) => {
                    setStorageStatus(nextStatus);
                    void fetchBootstrap();
                  }}
                  onOpenOutputTargets={(kind) => setOutputTargetsModal({ open: true, kind })}
                  onNotice={setOperationNotice}
                />
              </Suspense>
            )}
          </main>
        </div>
      )}

      {(taskPickerOpen || taskRule) && (
        <Modal
          visible
          alignCenter
          className={`workbench-modal ${taskRule ? "desktop-task-run-modal" : "desktop-task-picker-modal"}`}
          title={taskRule ? t("运行流程") : t("创建新任务")}
          getChildrenPopupContainer={() => document.body}
          onCancel={() => {
            if (!submittingTask) {
              tasksHook.setTaskRule(null);
              tasksHook.setTaskPickerOpen(false);
            }
          }}
          focusLock
          autoFocus
          footer={
            taskRule ? (
              <div className="workflow-delete-actions">
                <StudioButton className="studio-button" disabled={submittingTask} onClick={() => tasksHook.setTaskRule(null)}>
                  {t("取消")}
                </StudioButton>
                <StudioButton className="studio-button primary-button" disabled={submittingTask} onClick={() => void tasksHook.submitTask()}>
                  {submittingTask ? t("正在发起…") : t("运行")}
                </StudioButton>
              </div>
            ) : null
          }
        >
          {!taskRule ? (
            <DesktopWorkflowList
              rules={rulesHook.rules}
              theme={theme}
              onSelect={tasksHook.chooseTaskRuntime}
              renderAction={(rule) => (
                <StudioButton
                  className="studio-button"
                  aria-label={t("运行 {name}", { name: rule.name })}
                  onClick={() => tasksHook.chooseTaskRuntime(rule)}
                >
                  <Play size={13} aria-hidden="true" />
                  <span>{t("运行")}</span>
                </StudioButton>
              )}
            />
          ) : (
            <>
              <dl className="desktop-task-selected-workflow">
                <dt>{t("所选流程")}</dt>
                <dd>{taskRule.name}</dd>
              </dl>
              <div className="space-y-1.5">
                <label className="block" htmlFor="desktop-task-runtime">
                  {t("本次浏览器运行环境")}
                </label>
                <StudioSelect
                  id="desktop-task-runtime"
                  aria-label={t("本次浏览器运行环境")}
                  value={tasksHook.taskRuntimeId}
                  onChange={tasksHook.setTaskRuntimeId}
                  disabled={submittingTask}
                  style={{ width: "100%" }}
                >
                  <StudioSelect.Option value="">
                    {activeRuntime ? t("跟随默认 · {name}", { name: translateRuntimeMessage(activeRuntime.name) }) : t("跟随默认")}
                  </StudioSelect.Option>
                  {runtimes.map((runtime) => (
                    <StudioSelect.Option value={runtime.id} key={runtime.id}>
                      {translateRuntimeMessage(runtime.name)}
                    </StudioSelect.Option>
                  ))}
                </StudioSelect>
                {(() => {
                  const hasCloakNodes = taskRuleNodes.some((node: any) => node.type.startsWith("cloak.") && !node.disabled);
                  const selectedRuntime =
                    (tasksHook.taskRuntimeId ? runtimes.find((rt) => rt.id === tasksHook.taskRuntimeId) : null) ?? activeRuntime;
                  if (!hasCloakNodes || !selectedRuntime || selectedRuntime.kind === "cloakbrowser") return null;
                  const cloakReady = runtimes.some((rt) => rt.kind === "cloakbrowser" && (rt.installation?.installed ?? true));
                  return (
                    <div className="desktop-cloak-task-hint" role="alert">
                      <ShieldAlert size={14} className="shrink-0 mt-0.5 text-[var(--warning)]" />
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <p className="m-0">
                          {cloakReady
                            ? t("此流程使用了 CloakBrowser 专属节点，当前目标运行环境为「{name}」，启动将被拦截。请在上方选择 CloakBrowser 环境。", {
                                name: translateRuntimeMessage(selectedRuntime.name),
                              })
                            : t("此流程使用了 CloakBrowser 专属节点，需使用开源版 CloakBrowser 引擎。请前往运行环境安装并启用后再运行。")}
                        </p>
                        {!cloakReady && (
                          <StudioButton
                            type="button"
                            className="studio-button"
                            onClick={() => {
                              tasksHook.setTaskRule(null);
                              setNavTab("runtime");
                            }}
                          >
                            {t("前往运行环境")}
                          </StudioButton>
                        )}
                      </div>
                    </div>
                  );
                })()}
              </div>
              <div className="space-y-1.5 mt-3">
                <label className="block" htmlFor="desktop-task-proxy-mode">
                  {t("本次代理网络策略")}
                </label>
                <StudioSelect
                  id="desktop-task-proxy-mode"
                  aria-label={t("本次代理网络策略")}
                  value={tasksHook.taskProxyMode}
                  onChange={(val: ProxyDispatchMode) => {
                    tasksHook.setTaskProxyMode(val);
                    if (val !== "profile") tasksHook.setTaskProxyId("");
                  }}
                  disabled={submittingTask}
                  style={{ width: "100%" }}
                >
                  {PROXY_DISPATCH_MODE_OPTIONS.map((opt) => (
                    <StudioSelect.Option key={opt.value} value={opt.value}>
                      {t(opt.label)}
                    </StudioSelect.Option>
                  ))}
                </StudioSelect>
              </div>
              {tasksHook.taskProxyMode === "profile" && (
                <div className="space-y-1.5 mt-2">
                  <label className="block" htmlFor="desktop-task-proxy-profile">
                    {t("选择代理配置 *")}
                  </label>
                  <StudioSelect
                    id="desktop-task-proxy-profile"
                    aria-label={t("选择代理配置")}
                    value={tasksHook.taskProxyId || undefined}
                    placeholder={t("请选择已启用的代理网络")}
                    onChange={tasksHook.setTaskProxyId}
                    disabled={submittingTask}
                    showSearch
                    style={{ width: "100%" }}
                  >
                    {proxies
                      .filter((p) => p.enabled)
                      .map((p) => (
                        <StudioSelect.Option key={p.id} value={p.id}>
                          {p.name} ({p.protocol.toUpperCase()} {p.host}:{p.port})
                          {p.isDefault ? t(" · 默认") : ""}
                        </StudioSelect.Option>
                      ))}
                  </StudioSelect>
                </div>
              )}
              {taskRuleFields.length > 0 && (
                <div className="desktop-task-inputs">
                  <h3>{t("流程输入")}</h3>
                  {taskRuleFields.map((field, index) => {
                    const id = `desktop-task-input-${index}`;
                    const value = tasksHook.taskInputs[field.name] ?? "";
                    const update = (input: string) => tasksHook.setTaskInputs((current) => ({ ...current, [field.name]: input }));
                    return (
                      <div key={id} className="desktop-task-field">
                        <label htmlFor={id}>
                          {field.name}
                          {field.required && <span aria-hidden="true"> *</span>}
                        </label>
                        {field.description && <p id={`${id}-description`}>{field.description}</p>}
                        {field.type === "boolean" ? (
                          <StudioSelect id={id} aria-label={field.name} value={value} onChange={update} disabled={submittingTask} style={{ width: "100%" }}>
                            <StudioSelect.Option value="">{field.required ? t("请选择") : t("使用流程默认值")}</StudioSelect.Option>
                            <StudioSelect.Option value="true">{t("是")}</StudioSelect.Option>
                            <StudioSelect.Option value="false">{t("否")}</StudioSelect.Option>
                          </StudioSelect>
                        ) : ["object", "array", "any"].includes(field.type) ? (
                          <textarea
                            id={id}
                            value={value}
                            rows={2}
                            aria-required={field.required}
                            onChange={(event) => update(event.target.value)}
                            aria-describedby={field.description ? `${id}-description` : undefined}
                            disabled={submittingTask}
                            className="desktop-field-input desktop-task-json"
                          />
                        ) : (
                          <input
                            id={id}
                            value={value}
                            aria-required={field.required}
                            type={field.type === "number" ? "number" : "text"}
                            step="any"
                            aria-describedby={field.description ? `${id}-description` : undefined}
                            disabled={submittingTask}
                            onChange={(event) => update(event.target.value)}
                            className="desktop-field-input"
                          />
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </Modal>
      )}

      {tasksHook.pendingTaskDelete && (
        <Modal
          visible
          title={t("删除任务记录")}
          className="workbench-modal workflow-delete-dialog"
          onCancel={() => {
            if (!tasksHook.pendingTaskAction) tasksHook.setPendingTaskDelete(null);
          }}
          focusLock
          autoFocus
          footer={
            <div className="workflow-delete-actions">
              <StudioButton className="studio-button" disabled={tasksHook.pendingTaskAction !== null} onClick={() => tasksHook.setPendingTaskDelete(null)}>
                {t("取消")}
              </StudioButton>
              <StudioButton
                className="studio-button workflow-delete-confirm"
                disabled={tasksHook.pendingTaskAction !== null}
                onClick={() => void tasksHook.handleTaskAction(tasksHook.pendingTaskDelete!, "delete")}
              >
                {tasksHook.pendingTaskAction ? t("删除中…") : t("删除")}
              </StudioButton>
            </div>
          }
        >
          <p className="break-words">{t("删除「{name}」的本次执行记录？对应的执行轨迹和采集数据集也会移除。", { name: tasksHook.pendingTaskDelete.ruleName })}</p>
        </Modal>
      )}

      {rulesHook.pendingRuleDelete && (
        <Modal
          visible
          title={t("删除流程")}
          className="workbench-modal workflow-delete-dialog"
          onCancel={() => {
            if (!rulesHook.deletingRule) rulesHook.setPendingRuleDelete(null);
          }}
          focusLock
          autoFocus
          footer={
            <div className="workflow-delete-actions">
              <StudioButton className="studio-button" disabled={rulesHook.deletingRule} onClick={() => rulesHook.setPendingRuleDelete(null)}>
                {t("取消")}
              </StudioButton>
              <StudioButton
                className="studio-button workflow-delete-confirm"
                disabled={rulesHook.deletingRule || Boolean(activeAgentWorkflowIds[rulesHook.pendingRuleDelete.id])}
                onClick={async () => {
                  const target = rulesHook.pendingRuleDelete;
                  if (!target || activeAgentWorkflowIds[target.id]) return;
                  rulesHook.setDeletingRule(true);
                  await rulesHook.handleDeleteRule(target);
                  rulesHook.setDeletingRule(false);
                  rulesHook.setPendingRuleDelete(null);
                }}
              >
                {rulesHook.deletingRule ? t("删除中…") : t("删除流程")}
              </StudioButton>
            </div>
          }
        >
          <p className="break-words">
            {(rulesHook.pendingRuleDelete.totalScheduleCount ?? 0) > 0
              ? t("确认删除「{name}」？关联的 {count} 个计划任务也将一并删除；已提交的任务和历史记录会保留。", {
                  name: rulesHook.pendingRuleDelete.name,
                  count: rulesHook.pendingRuleDelete.totalScheduleCount ?? 0,
                })
              : t("确认删除「{name}」？已提交的任务和历史记录会保留。", {
                  name: rulesHook.pendingRuleDelete.name,
                })}
          </p>
        </Modal>
      )}

      {schedulesHook.pendingScheduleDelete && (
        <Modal
          visible
          title={t("删除计划任务")}
          className="workbench-modal workflow-delete-dialog"
          onCancel={() => {
            if (!schedulesHook.deletingSchedule) schedulesHook.setPendingScheduleDelete(null);
          }}
          focusLock
          autoFocus
          footer={
            <div className="workflow-delete-actions">
              <StudioButton
                className="studio-button"
                disabled={schedulesHook.deletingSchedule}
                onClick={() => schedulesHook.setPendingScheduleDelete(null)}
              >
                {t("取消")}
              </StudioButton>
              <StudioButton
                className="studio-button workflow-delete-confirm"
                disabled={schedulesHook.deletingSchedule}
                onClick={() => void schedulesHook.handleDeleteSchedule(schedulesHook.pendingScheduleDelete!)}
              >
                {schedulesHook.deletingSchedule ? t("删除中…") : t("删除计划")}
              </StudioButton>
            </div>
          }
        >
          <p className="break-words">
            {t("确认删除计划任务「{name}」？后续将不再按此计划自动下发，已产生的历史执行记录会保留。", {
              name: schedulesHook.pendingScheduleDelete.name,
            })}
          </p>
        </Modal>
      )}

      <ScheduleEditorModal
        visible={Boolean(schedulesHook.scheduleModal)}
        rules={rulesHook.rules}
        runtimes={runtimes}
        activeRuntime={activeRuntime}
        proxies={proxies}
        editingSchedule={schedulesHook.scheduleModal?.editing ?? null}
        initialRuleId={schedulesHook.scheduleModal?.ruleId ?? null}
        initialDraft={schedulesHook.scheduleModal?.initialDraft ?? null}
        misfireGraceMinutes={schedulesHook.schedulerSettings.misfireGraceMinutes}
        onCancel={() => schedulesHook.setScheduleModal(null)}
        onSaved={(record, created) => {
          schedulesHook.setScheduleModal(null);
          void schedulesHook.fetchSchedules();
          void fetchBootstrap();
          setOperationNotice({
            state: "success",
            title: created ? t("已创建计划「{name}」。", { name: record.name }) : t("已更新计划「{name}」。", { name: record.name }),
          });
        }}
      />

      {(operationNotice || runFeedback || retryMessage) && (
        <div className="desktop-notice-stack" data-menu-position={inStudio ? undefined : generalSettings.menuPosition}>
          {operationNotice && <DesktopNotice feedback={operationNotice} onDismiss={() => setOperationNotice(null)} />}
          {runFeedback && <DesktopNotice feedback={runFeedback} onDismiss={() => setRunFeedback(null)} />}
          {retryMessage && <DesktopNotice feedback={{ state: "error", title: retryMessage }} />}
        </div>
      )}

      {(visibleHumanAlerts.length > 0 || (schedulesHook.missedSchedules.length > 0 && navTab !== "schedules")) && (
        <div className="desktop-human-alert-stack" data-in-studio={inStudio ? "true" : undefined} role="region" aria-label={t("桌面运行提醒")}>
          {visibleHumanAlerts.map((item) => (
            <div key={`${item.runId}:${item.checkpoint.checkpointId}`} className="desktop-human-alert-card" role="alert">
              <div className="desktop-human-alert-copy">
                <ShieldAlert size={16} className="shrink-0 text-[var(--warning)] mt-0.5" />
                <div className="min-w-0">
                  <strong title={item.ruleName}>{t("{name} · 等待人工介入", { name: item.ruleName })}</strong>
                  <span title={item.checkpoint.instructions || item.checkpoint.title}>
                    {item.checkpoint.title || item.checkpoint.nodeLabel || t("请在实时浏览器中操作后继续")}
                  </span>
                </div>
              </div>
              <StudioButton
                className="studio-button primary-button"
                onClick={() => void tasksHook.openTaskReplayDetail(item.runId, { focusCheckpoint: true })}
              >
                <span>{t("立即处理")}</span>
              </StudioButton>
            </div>
          ))}
          {schedulesHook.missedSchedules.length > 0 && navTab !== "schedules" && (
            <div className="desktop-human-alert-card" role="status">
              <div className="desktop-human-alert-copy">
                <CalendarClock size={16} className="shrink-0 text-[var(--warning)] mt-0.5" />
                <div className="min-w-0">
                  <strong>
                    {schedulesHook.missedSchedules.length === 1
                      ? t("离线期间有 1 个计划错过触发")
                      : t("离线期间有 {count} 个计划错过触发", { count: schedulesHook.missedSchedules.length })}
                  </strong>
                  <span title={schedulesHook.missedSchedules[0]?.scheduleName}>
                    {schedulesHook.missedSchedules.length > 1
                      ? t("{name} 等 {count} 项", {
                          name: schedulesHook.missedSchedules[0]?.scheduleName ?? "",
                          count: schedulesHook.missedSchedules.length,
                        })
                      : schedulesHook.missedSchedules[0]?.scheduleName}
                  </span>
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <StudioButton
                  className="studio-button"
                  disabled={schedulesHook.missedActionBusy}
                  onClick={() => setNavTab("schedules")}
                >
                  <span>{t("查看")}</span>
                </StudioButton>
                <StudioButton
                  className="studio-button primary-button"
                  disabled={schedulesHook.missedActionBusy}
                  onClick={() => void schedulesHook.handleRunMissedSchedules()}
                >
                  <span>{schedulesHook.missedActionBusy ? t("处理中") : t("补跑")}</span>
                </StudioButton>
              </div>
            </div>
          )}
        </div>
      )}

      <OutputTargetsModal
        visible={outputTargetsModal.open}
        initialKind={outputTargetsModal.kind}
        targets={outputTargets}
        onClose={() => setOutputTargetsModal({ open: false })}
        onTargetsChange={setOutputTargets}
        onNotice={setOperationNotice}
      />
      <NodeManagerModal
        workflowContext={navTab === "studio-edit" || navTab === "studio-readonly" ? currentWorkflow : null}
        actuatorOnline={actuatorOnline}
      />
      {updateState && (
        <UpdateModal
          visible={updater.updateModalOpen}
          state={updateState}
          runtime={updateRuntime}
          installing={updater.installingUpdate}
          onClose={() => updater.setUpdateModalOpen(false)}
          onCheck={(overrideNetwork) => void updater.handleCheckForUpdates("manual", overrideNetwork)}
          onDownload={() => void updater.handleStartUpdateDownload()}
          onCancelDownload={() => void updater.handleCancelUpdateDownload()}
          onInstall={() => void updater.handleRequestInstallUpdate()}
          onSkipVersion={(ver) => {
            updater.handleSaveUpdatePrefs({ ...updater.updatePrefs, skippedVersion: ver });
            updater.setUpdateModalOpen(false);
          }}
          onSwitchNetworkAndRetry={() => {
            const nextMode: UpdateNetworkMode = updater.updatePrefs.networkMode === "system" ? "direct" : "system";
            updater.handleSaveUpdatePrefs({ ...updater.updatePrefs, networkMode: nextMode });
            void updater.handleCheckForUpdates("manual", nextMode);
          }}
          onOpenExternal={(url) => void updater.openExternalSafe(url)}
          onRevealInstaller={(filePath) => {
            void window.geefoxDesktop?.revealFile?.(filePath);
          }}
        />
      )}
      <UpdateActiveTasksModal
        visible={updater.activeTasksConfirm.visible}
        activeTaskCount={updater.activeTasksConfirm.activeTaskCount}
        stoppingTasks={updater.activeTasksConfirm.stopping}
        onCancel={() => updater.setActiveTasksConfirm({ visible: false, activeTaskCount: 0, stopping: false })}
        onConfirmStopAndUpdate={() => void updater.handleConfirmStopTasksAndUpdate()}
      />
      {updateState?.status === "ready" &&
        updateState.latest &&
        !updater.updateModalOpen &&
        !updater.updateToastDismissed && (
          <UpdateReadyToast
            version={updateState.latest.version}
            onLater={() => updater.setUpdateToastDismissed(true)}
            onInstallNow={() => void updater.handleRequestInstallUpdate()}
          />
        )}
      {updater.versionJumpInfo && (
        <VersionJumpModal
          visible
          previousVersion={updater.versionJumpInfo.previousVersion}
          currentVersion={updater.versionJumpInfo.currentVersion}
          onClose={() => updater.setVersionJumpInfo(null)}
          onOpenReleases={() => {
            void updater.openExternalSafe("https://github.com/gee-fox/geefox/releases");
            updater.setVersionJumpInfo(null);
          }}
        />
      )}
      {shareDialog && (
        <ShareTemplateModal
          workflow={shareDialog.workflow}
          initialTemplateId={shareDialog.templateId}
          localRules={rulesHook.displayRules}
          sources={communitySourcesState.sources}
          activeSource={
            communitySourcesState.sources.find((item) => item.id === shareDialog.sourceId)
            ?? activeCommunitySource
          }
          onPublished={(source) => {
            invalidateTemplateCatalogCache(source);
            setCommunityRefreshTick((value) => value + 1);
          }}
          onClose={() => setShareDialog(null)}
          onOpenHistory={(sourceId) => {
            setMySharesSourceId(sourceId ?? activeCommunitySource.id);
            setMySharesOpen(true);
          }}
        />
      )}
      {mySharesOpen && (
        <MyTemplateSharesModal
          sources={communitySourcesState.sources}
          activeSource={
            communitySourcesState.sources.find((item) => item.id === mySharesSourceId)
            ?? activeCommunitySource
          }
          onSelectSource={setMySharesSourceId}
          onClose={() => setMySharesOpen(false)}
          onUpdate={(templateId, sourceId) => {
            setMySharesOpen(false);
            setShareDialog({ templateId, sourceId });
          }}
          onOpenExternal={(url) => void updater.openExternalSafe(url)}
        />
      )}
      {sourcesModalOpen && (
        <TemplateCommunitySourcesModal
          sources={communitySourcesState.sources}
          activeSourceId={communitySourcesState.activeSourceId}
          onStateChange={(next) => setCommunitySourcesState(next)}
          onOpenExternal={(url) => void updater.openExternalSafe(url)}
          onClose={() => setSourcesModalOpen(false)}
        />
      )}
      <StudioTooltipLayer />
    </>
  );
}

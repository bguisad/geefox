import { useEffect, useState } from "react";
import { InputNumber, Modal, Switch, Tabs } from "@arco-design/web-react";
import { AlertTriangle, CheckCircle2, Database, Download, ExternalLink, FolderOpen, Globe, LoaderCircle, Monitor, Moon, PanelLeft, PanelTop, RefreshCw, Save, Settings2, Sparkles, Sun, Wifi, XCircle } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import { AgentApiKeyField, agentEndpointOrigin, getAgentKeyPlaceholder } from "./AgentApiKeyField";
import { SETTINGS_SAVED_TITLE, type OperationNotice } from "./DesktopNotice";
import { DesktopPageHeading } from "./DesktopPageHeading";
import { formatDuration } from "./formatDuration";
import { rememberDataMigration, type DesktopGeneralSettings, type DesktopPage, type DesktopTheme } from "./desktopPreferences";
import {
  DEFAULT_UPDATE_PREFERENCES,
  formatBytes,
  getFallbackUpdateRuntime,
  type DesktopUpdatePreferences,
  type DesktopUpdaterState,
  type DesktopUpdateRuntimeInfo,
  type UpdateNetworkMode,
} from "./updatePreferences";
import type { DesktopSchedulerSettings, RecurringMisfirePolicy } from "./scheduleTypes";
import {
  OUTPUT_TARGET_KIND_LABELS,
  type OutputTargetKind,
  type OutputTargetProfile,
  type StorageConfigDraft,
  type StorageEngine,
  type StorageStatus,
} from "./dataCenterTypes";

const THEME_OPTIONS = [
  { value: "system", label: "跟随系统", Icon: Monitor },
  { value: "light", label: "浅色", Icon: Sun },
  { value: "dark", label: "深色", Icon: Moon },
] as const;

const MENU_POSITION_OPTIONS = [
  { value: "left", label: "左侧", Icon: PanelLeft },
  { value: "top", label: "顶部", Icon: PanelTop },
] as const;

interface AgentModelSettings {
  baseUrl: string;
  model: string;
  temperature: number;
  hasApiKey: boolean;
  apiKeyMasked: string;
  autoQualityTest?: boolean;
  autoSchedulePrompt?: boolean;
}

interface AgentModelDraft {
  baseUrl?: string;
  model?: string;
  temperature?: number | null;
  apiKey?: string;
  autoQualityTest?: boolean;
  autoSchedulePrompt?: boolean;
}

function storageDraftFromStatus(status: StorageStatus | null | undefined): StorageConfigDraft {
  const cfg = status?.config;
  return {
    engine: cfg?.engine ?? "sqlite",
    host: cfg?.host ?? "127.0.0.1",
    port: cfg?.port ?? (cfg?.engine === "postgresql" ? 5432 : 3306),
    database: cfg?.database ?? "geefox",
    username: cfg?.username ?? "",
    password: "",
    clearPassword: false,
    ssl: Boolean(cfg?.ssl),
    tablePrefix: cfg?.tablePrefix ?? "",
  };
}

export default function DesktopSettingsView({
  general, startupMenus, dataDir, maxParallel, captureStepScreenshots, schedulerSettings,
  storageStatus, outputTargets, initialTab,
  updatePrefs, updateState, updateRuntime,
  onSaveUpdatePrefs, onCheckUpdateManual, onOpenUpdateModal, onOpenExternalUrl,
  onSaveGeneral, onSaveTaskSettings, onPreviewTheme, onNotice, onStorageUpdated, onOpenOutputTargets,
}: {
  general: DesktopGeneralSettings;
  startupMenus: ReadonlyArray<{ id: DesktopPage; label: string }>;
  dataDir?: string;
  maxParallel: number;
  captureStepScreenshots: boolean;
  schedulerSettings: DesktopSchedulerSettings;
  storageStatus?: StorageStatus | null;
  outputTargets?: OutputTargetProfile[];
  initialTab?: { tab: "general" | "editor" | "task" | "storage" | "agent" | "about"; seq: number } | null;
  updatePrefs?: DesktopUpdatePreferences;
  updateState?: DesktopUpdaterState | null;
  updateRuntime?: DesktopUpdateRuntimeInfo | null;
  onSaveUpdatePrefs?: (next: DesktopUpdatePreferences) => void;
  onCheckUpdateManual?: () => void;
  onOpenUpdateModal?: () => void;
  onOpenExternalUrl?: (url: string) => void;
  onSaveGeneral: (settings: DesktopGeneralSettings) => void;
  onSaveTaskSettings: (settings: {
    maxParallel?: number;
    captureStepScreenshots?: boolean;
    schedulerSettings?: Partial<DesktopSchedulerSettings>;
  }) => Promise<void>;
  onPreviewTheme: (theme: DesktopTheme | null) => void;
  onNotice: (notice: OperationNotice) => void;
  onStorageUpdated?: (status: StorageStatus) => void;
  onOpenOutputTargets?: (kind?: OutputTargetKind) => void;
}) {
  const [tab, setTab] = useState<"general" | "editor" | "task" | "storage" | "agent" | "about">(() => initialTab?.tab ?? "general");
  const [storageDraft, setStorageDraft] = useState<StorageConfigDraft>(() => storageDraftFromStatus(storageStatus));
  const [storageMigrate, setStorageMigrate] = useState(true);
  const [storageBusy, setStorageBusy] = useState<"test" | "apply" | null>(null);
  const [storageConfirmOpen, setStorageConfirmOpen] = useState(false);
  const [storageTestResult, setStorageTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [draft, setDraft] = useState<Partial<DesktopGeneralSettings>>({});
  const [draftLimit, setDraftLimit] = useState<number | null>();
  const [draftStepScreenshots, setDraftStepScreenshots] = useState<boolean | undefined>();
  const [draftScheduler, setDraftScheduler] = useState<Partial<DesktopSchedulerSettings>>({});
  const [agentSettings, setAgentSettings] = useState<AgentModelSettings | null>(null);
  const [agentDraft, setAgentDraft] = useState<AgentModelDraft>({});
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [modelAction, setModelAction] = useState<"models" | "test" | null>(null);
  const [agentLoadError, setAgentLoadError] = useState(false);
  const [agentLoadAttempt, retryAgentLoad] = useState(0);
  const agentOnline = useWorkflowStore((state) => state.agentOnline);
  const [saving, setSaving] = useState(false);
  const [selection, setSelection] = useState<{ id: string; source: string; target: string } | null>(null);
  const [directoryPhase, setDirectoryPhase] = useState<"choosing" | "checking" | null>(null);
  const [migrating, setMigrating] = useState(false);
  const settings = { ...general, ...draft };
  const limit = draftLimit === undefined ? maxParallel : draftLimit;
  const stepScreenshots = draftStepScreenshots === undefined ? captureStepScreenshots : draftStepScreenshots;
  const effectiveScheduler: DesktopSchedulerSettings = { ...schedulerSettings, ...draftScheduler };
  const directoryBridge = window.geefoxDesktop;
  const checkingDirectory = directoryPhase === "checking";
  const gpuChanged = settings.gpuAcceleration !== general.gpuAcceleration;
  const launchChanged = settings.launchOnStartup !== general.launchOnStartup;
  const generalChanged = settings.theme !== general.theme || settings.menuPosition !== general.menuPosition || gpuChanged
    || settings.startupPage !== general.startupPage
    || settings.rememberMenu !== general.rememberMenu || settings.closeBehavior !== general.closeBehavior
    || launchChanged || settings.autoSaveWorkflow !== general.autoSaveWorkflow;
  const limitChanged = limit !== maxParallel;
  const screenshotsChanged = stepScreenshots !== captureStepScreenshots;
  const schedulerChanged = effectiveScheduler.recurringMisfirePolicy !== schedulerSettings.recurringMisfirePolicy
    || effectiveScheduler.misfireGraceMinutes !== schedulerSettings.misfireGraceMinutes
    || effectiveScheduler.detectSleepWakeMisfire !== schedulerSettings.detectSleepWakeMisfire
    || effectiveScheduler.startupCatchupDelaySec !== schedulerSettings.startupCatchupDelaySec;
  const taskSettingsChanged = limitChanged || screenshotsChanged || schedulerChanged;
  const validLimit = limit !== null && Number.isInteger(limit) && limit >= 1 && limit <= 8;
  const modelBaseUrl = agentDraft.baseUrl ?? agentSettings?.baseUrl ?? "";
  const modelName = agentDraft.model ?? agentSettings?.model ?? "";
  const modelTemperature = agentDraft.temperature === undefined ? agentSettings?.temperature : agentDraft.temperature;
  const apiKey = agentDraft.apiKey?.trim() ?? "";
  const autoQualityTest = agentDraft.autoQualityTest ?? agentSettings?.autoQualityTest ?? true;
  const autoSchedulePrompt = agentDraft.autoSchedulePrompt ?? agentSettings?.autoSchedulePrompt ?? true;
  const providerOrigin = agentEndpointOrigin(modelBaseUrl.trim());
  const savedOrigin = agentEndpointOrigin(agentSettings?.baseUrl ?? "");
  const canReuseKey = Boolean(agentSettings?.hasApiKey && providerOrigin && providerOrigin === savedOrigin);
  const providerChangedWithoutKey = Boolean(agentSettings?.hasApiKey && providerOrigin !== savedOrigin && !apiKey);
  const agentModelChanged = agentSettings !== null && (modelBaseUrl.trim() !== agentSettings.baseUrl
    || modelName.trim() !== agentSettings.model || modelTemperature !== agentSettings.temperature || Boolean(apiKey));
  const agentPrefsChanged = agentSettings !== null && (
    autoQualityTest !== (agentSettings.autoQualityTest ?? true)
    || autoSchedulePrompt !== (agentSettings.autoSchedulePrompt ?? true)
  );
  const agentChanged = agentModelChanged || agentPrefsChanged;
  const validAgent = providerOrigin !== null && Boolean(modelName.trim())
    && typeof modelTemperature === "number" && modelTemperature >= 0 && modelTemperature <= 2;
  const invalid = limitChanged && !validLimit ? "请在任务执行中输入 1–8 的整数。"
    : agentModelChanged && !validAgent ? "请检查 Agent 的 API Base URL、模型名称和温度。"
    : (agentModelChanged && providerChangedWithoutKey) ? "切换模型服务时，请填写该服务的 API Key。" : undefined;
  const hasChanges = generalChanged || taskSettingsChanged || agentChanged;
  const canSave = hasChanges && !invalid && !saving && !migrating && !modelAction;
  const agentInputDisabled = saving || modelAction !== null;
  const modelOptions = [...new Set([modelName, ...availableModels].filter(Boolean))];

  useEffect(() => () => onPreviewTheme(null), [onPreviewTheme]);

  useEffect(() => {
    if (initialTab?.tab) setTab(initialTab.tab);
  }, [initialTab?.seq, initialTab?.tab]);

  useEffect(() => {
    if (tab !== "storage") return;
    let cancelled = false;
    void fetch("/api/actuator/desktop/storage", { cache: "no-store" })
      .then((resp) => (resp.ok ? resp.json() : null))
      .then((body) => {
        if (!cancelled && body?.activeEngine) {
          onStorageUpdated?.(body);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // Refresh storage metrics when opening the storage tab.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  useEffect(() => {
    if (tab !== "agent" || agentSettings) return;
    const controller = new AbortController();
    setAgentLoadError(false);
    void fetch("/api/agent/config", {
      cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
    }).then(async (response) => {
      if (!response.ok) throw new Error("无法读取模型配置");
      const config: AgentModelSettings = await response.json();
      if (!controller.signal.aborted) setAgentSettings(config);
    }).catch(() => {
      if (!controller.signal.aborted) setAgentLoadError(true);
    });
    return () => controller.abort();
  }, [tab, agentSettings, agentLoadAttempt, agentOnline]);

  const save = async () => {
    if (!canSave) return;
    setSaving(true);
    let savedAny = false;
    const didChangeGpu = gpuChanged;
    try {
      if (agentChanged) {
        const bodyPayload: Record<string, unknown> = {
          autoQualityTest,
          autoSchedulePrompt,
        };
        if (agentModelChanged) {
          bodyPayload.baseUrl = modelBaseUrl.trim();
          bodyPayload.model = modelName.trim();
          bodyPayload.temperature = modelTemperature;
          if (apiKey) bodyPayload.apiKey = apiKey;
        }
        const response = await fetch("/api/agent/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          signal: AbortSignal.timeout(8000),
          body: JSON.stringify(bodyPayload),
        });
        if (!response.ok) throw new Error("Agent 设置未保存，请检查服务和配置后重试。");
        setAgentSettings(await response.json());
        setAgentDraft({});
        if (agentModelChanged) {
          try { localStorage.removeItem("geefox_llm_config_v1"); } catch { /* Legacy browser storage may be disabled. */ }
        }
        savedAny = true;
      }
      if (taskSettingsChanged) {
        const schedulerPatch: Partial<DesktopSchedulerSettings> = {};
        if (effectiveScheduler.recurringMisfirePolicy !== schedulerSettings.recurringMisfirePolicy) {
          schedulerPatch.recurringMisfirePolicy = effectiveScheduler.recurringMisfirePolicy;
        }
        if (effectiveScheduler.misfireGraceMinutes !== schedulerSettings.misfireGraceMinutes) {
          schedulerPatch.misfireGraceMinutes = effectiveScheduler.misfireGraceMinutes;
        }
        if (effectiveScheduler.detectSleepWakeMisfire !== schedulerSettings.detectSleepWakeMisfire) {
          schedulerPatch.detectSleepWakeMisfire = effectiveScheduler.detectSleepWakeMisfire;
        }
        if (effectiveScheduler.startupCatchupDelaySec !== schedulerSettings.startupCatchupDelaySec) {
          schedulerPatch.startupCatchupDelaySec = effectiveScheduler.startupCatchupDelaySec;
        }
        await onSaveTaskSettings({
          ...(limitChanged && limit !== null ? { maxParallel: limit } : {}),
          ...(screenshotsChanged ? { captureStepScreenshots: stepScreenshots } : {}),
          ...(Object.keys(schedulerPatch).length ? { schedulerSettings: schedulerPatch } : {}),
        });
        setDraftLimit(undefined);
        setDraftStepScreenshots(undefined);
        setDraftScheduler({});
        savedAny = true;
      }
      if (generalChanged) {
        if (launchChanged && directoryBridge?.setLaunchOnStartup) {
          const res = await directoryBridge.setLaunchOnStartup(settings.launchOnStartup);
          if ("error" in res) throw new Error(res.error);
        }
        onSaveGeneral(settings);
        setDraft({});
        onPreviewTheme(null);
      }
      onNotice(didChangeGpu
        ? { state: "success", title: SETTINGS_SAVED_TITLE, detail: "GPU 加速设置将在重启应用后生效。" }
        : { state: "success", title: SETTINGS_SAVED_TITLE });
    } catch (error) {
      onNotice({ state: "error", title: savedAny ? "部分设置未保存" : "保存设置失败",
        detail: error instanceof Error ? error.message : undefined });
    } finally {
      setSaving(false);
    }
  };

  const updateAgentDraft = (patch: AgentModelDraft) => {
    setAgentDraft((current) => ({ ...current, ...patch }));
    if ("baseUrl" in patch || "apiKey" in patch) setAvailableModels([]);
  };

  const runModelAction = async (action: "models" | "test") => {
    if (modelAction || saving) return;
    const missing = [!modelBaseUrl.trim() ? "API Base URL" : null, !apiKey && !canReuseKey ? "API Key" : null].filter(Boolean);
    if (missing.length) {
      onNotice({ state: "error", title: `请先填写 ${missing.join(" 和 ")}。` });
      return;
    }
    if (!providerOrigin || (action === "test" && !validAgent)) {
      onNotice({ state: "error", title: action === "models" ? "请填写有效的 API Base URL。" : "请检查 API Base URL、模型名称和温度。" });
      return;
    }
    setModelAction(action);
    const failureTitle = action === "models" ? "获取模型列表失败" : "模型测试失败";
    try {
      const response = await fetch(`/api/agent/config/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(action === "models" ? 23000 : 33000),
        body: JSON.stringify({ baseUrl: modelBaseUrl.trim(), ...(apiKey ? { apiKey } : {}),
          ...(action === "test" ? { model: modelName.trim(), temperature: modelTemperature } : {}) }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : failureTitle);
      if (action === "models") {
        setAvailableModels(result.models);
        onNotice({ state: "success", title: result.models.length ? `已获取 ${result.models.length} 个模型` : "模型列表为空，可手动输入模型名称。" });
      } else {
        onNotice({ state: "success", title: `测试通过 · 首字延迟 ${formatDuration(result.firstTokenMs)}` });
      }
    } catch (error) {
      onNotice({ state: "error", title: failureTitle, detail: error instanceof Error ? error.message : undefined });
    } finally {
      setModelAction(null);
    }
  };

  const chooseDirectory = async () => {
    if (!directoryBridge?.chooseDataDirectory || !directoryBridge.checkDataDirectory || directoryPhase) return;
    setDirectoryPhase("choosing");
    try {
      const choice = await directoryBridge.chooseDataDirectory();
      if (!choice) return;
      if ("error" in choice) throw new Error(choice.error);
      setDirectoryPhase("checking");
      const result = await directoryBridge.checkDataDirectory(choice.id);
      if ("error" in result) throw new Error(result.error);
      setSelection(result);
    } catch (error) {
      onNotice({ state: "error", title: "无法使用所选目录", detail: error instanceof Error ? error.message : undefined });
    } finally {
      setDirectoryPhase(null);
    }
  };

  const migrateDirectory = async () => {
    const migrate = window.geefoxDesktop?.migrateDataDirectory;
    if (!selection || !migrate || migrating) return;
    setMigrating(true);
    try {
      const result = await migrate(selection.id);
      if ("error" in result) throw new Error(result.error);
      rememberDataMigration(result);
      window.location.reload();
    } catch (error) {
      onNotice({ state: "error", title: "数据迁移失败", detail: error instanceof Error ? error.message : undefined });
      setMigrating(false);
    }
  };

  useEffect(() => {
    if (storageStatus) {
      setStorageDraft(storageDraftFromStatus(storageStatus));
    }
  }, [storageStatus]);

  const handleEnginePick = (nextEngine: StorageEngine) => {
    setStorageTestResult(null);
    setStorageDraft((prev) => ({
      ...prev,
      engine: nextEngine,
      port: nextEngine === "postgresql" && (prev.port === 3306 || !prev.port)
        ? 5432
        : nextEngine === "mysql" && (prev.port === 5432 || !prev.port)
          ? 3306
          : prev.port || 3306,
    }));
  };

  const runStorageTest = async () => {
    setStorageBusy("test");
    setStorageTestResult(null);
    try {
      const resp = await fetch("/api/actuator/desktop/storage/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...storageDraft, migrateData: storageMigrate }),
      });
      const body = await resp.json().catch(() => null);
      if (!resp.ok) {
        throw new Error(body?.detail || "数据库连接测试失败");
      }
      setStorageTestResult({ ok: true, text: `${body.version || body.summary} · ${body.latencyMs} ms` });
    } catch (err) {
      setStorageTestResult({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setStorageBusy(null);
    }
  };

  const applyStorageEngine = async () => {
    setStorageBusy("apply");
    try {
      const resp = await fetch("/api/actuator/desktop/storage", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...storageDraft, migrateData: storageMigrate }),
      });
      const body = await resp.json().catch(() => null);
      if (!resp.ok) {
        throw new Error(body?.detail || "切换存储引擎失败");
      }
      setStorageConfirmOpen(false);
      setStorageTestResult({ ok: true, text: `已启用 ${body.activeSummary}` });
      onStorageUpdated?.(body);
      onNotice({ state: "success", title: `全局存储引擎已切换为 ${body.activeSummary}` });
    } catch (err) {
      onNotice({ state: "error", title: "切换存储引擎失败", detail: err instanceof Error ? err.message : String(err) });
    } finally {
      setStorageBusy(null);
    }
  };

  return (
    <section className="desktop-page-view desktop-settings-view" aria-label="设置">
      <DesktopPageHeading title="设置" description="调整应用外观、启动行为、数据存储引擎、任务并发和 Agent 模型。">
        <StudioButton className="studio-button primary-button" disabled={!canSave}
          aria-busy={saving} title={invalid} onClick={() => void save()}>
          {saving
            ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />
            : <Save size={14} aria-hidden="true" />}
          <span>保存设置</span>
        </StudioButton>
      </DesktopPageHeading>
      <Tabs className="desktop-settings-tabs" activeTab={tab} onChange={(next) => setTab(next as "general" | "editor" | "task" | "storage" | "agent" | "about")}>
        <Tabs.TabPane key="general" title="通用">
          <div className="desktop-settings-groups">
            <section aria-labelledby="desktop-settings-appearance">
              <h3 id="desktop-settings-appearance">外观</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <strong id="desktop-settings-theme-label">界面主题</strong>
                  <div className="canvas-view-tabs desktop-settings-theme" role="group" aria-labelledby="desktop-settings-theme-label">
                    {THEME_OPTIONS.map(({ value, label, Icon }) => (
                      <StudioButton className="canvas-view-tab" key={value} aria-pressed={settings.theme === value}
                        disabled={saving}
                        onClick={() => {
                          setDraft((current) => ({ ...current, theme: value }));
                          onPreviewTheme(value);
                        }}>
                        <Icon size={13} aria-hidden="true" /><span>{label}</span>
                      </StudioButton>
                    ))}
                  </div>
                </div>
                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-menu-pos-label">菜单位置</strong>
                    <p id="desktop-settings-menu-pos-help">选择左侧或顶部悬浮导航菜单，顶部模式展开时横向显示名称。</p>
                  </div>
                  <div className="canvas-view-tabs desktop-settings-theme" role="group"
                    aria-labelledby="desktop-settings-menu-pos-label" aria-describedby="desktop-settings-menu-pos-help">
                    {MENU_POSITION_OPTIONS.map(({ value, label, Icon }) => (
                      <StudioButton className="canvas-view-tab" key={value} aria-pressed={settings.menuPosition === value}
                        disabled={saving}
                        onClick={() => setDraft((current) => ({ ...current, menuPosition: value }))}>
                        <Icon size={13} aria-hidden="true" /><span>{label}</span>
                      </StudioButton>
                    ))}
                  </div>
                </div>
                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-gpu-label">启用GPU加速</strong>
                    <p id="desktop-settings-gpu-help">启用GPU加速渲染，若渲染异常可尝试关闭</p>
                  </div>
                  <Switch aria-labelledby="desktop-settings-gpu-label" aria-describedby="desktop-settings-gpu-help"
                    checked={settings.gpuAcceleration} disabled={saving}
                    onChange={(gpuAcceleration) => setDraft((current) => ({ ...current, gpuAcceleration }))} />
                </div>
              </div>
            </section>

            <section aria-labelledby="desktop-settings-startup">
              <h3 id="desktop-settings-startup">启动</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-start-page"><strong>启动后打开</strong></label>
                    <p id="desktop-settings-start-help">程序启动后默认打开的菜单。</p>
                  </div>
                  <StudioSelect id="desktop-settings-start-page" aria-label="启动后打开" aria-describedby="desktop-settings-start-help"
                    value={settings.startupPage} disabled={saving} style={{ width: 152 }} onChange={(startupPage: DesktopGeneralSettings["startupPage"]) =>
                      setDraft((current) => ({ ...current, startupPage }))}>
                    {startupMenus.map(({ id, label }) => <StudioSelect.Option key={id} value={id}>{label}</StudioSelect.Option>)}
                    <StudioSelect.Option value="last">上次打开的页面</StudioSelect.Option>
                  </StudioSelect>
                </div>
                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-remember-label">记住菜单展开状态</strong>
                    <p id="desktop-settings-remember-help">下次启动时恢复菜单上次的状态。</p>
                  </div>
                  <Switch aria-labelledby="desktop-settings-remember-label" aria-describedby="desktop-settings-remember-help"
                    checked={settings.rememberMenu} disabled={saving} onChange={(rememberMenu) => setDraft((current) => ({ ...current, rememberMenu }))} />
                </div>
              </div>
            </section>

            <section aria-labelledby="desktop-settings-exit">
              <h3 id="desktop-settings-exit">退出</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-close-behavior"><strong>退出默认行为</strong></label>
                    <p id="desktop-settings-close-help">关闭主窗口时的操作。最小化程序后可通过系统托盘恢复。</p>
                  </div>
                  <StudioSelect id="desktop-settings-close-behavior" aria-label="退出默认行为" aria-describedby="desktop-settings-close-help"
                    value={settings.closeBehavior} disabled={saving} style={{ width: 152 }}
                    onChange={(closeBehavior: DesktopGeneralSettings["closeBehavior"]) => setDraft((current) => ({ ...current, closeBehavior }))}>
                    <StudioSelect.Option value="minimize">最小化程序</StudioSelect.Option>
                    <StudioSelect.Option value="quit">退出程序</StudioSelect.Option>
                  </StudioSelect>
                </div>
              </div>
            </section>

            <section aria-labelledby="desktop-settings-storage">
              <h3 id="desktop-settings-storage">本地数据</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div className="desktop-settings-data-location">
                    <strong>数据目录</strong>
                    {dataDir ? <code className="desktop-settings-path">{dataDir}</code> : <span>等待桌面服务</span>}
                  </div>
                  <StudioButton className="studio-button desktop-migration-action"
                    disabled={saving || modelAction !== null || !dataDir || directoryPhase !== null
                      || !directoryBridge?.chooseDataDirectory || !directoryBridge.checkDataDirectory}
                    aria-busy={checkingDirectory} onClick={() => void chooseDirectory()}>
                    {checkingDirectory ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />
                      : <FolderOpen size={14} aria-hidden="true" />}
                    <span role={checkingDirectory ? "status" : undefined}>{checkingDirectory ? "正在检查" : "迁移目录"}</span>
                  </StudioButton>
                </div>
              </div>
            </section>
          </div>
        </Tabs.TabPane>
        <Tabs.TabPane key="editor" title="流程编排">
          <div className="desktop-settings-groups">
            <section aria-labelledby="desktop-settings-workflow-editor">
              <h3 id="desktop-settings-workflow-editor">画布与保存</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-auto-save-label">自动保存</strong>
                    <p id="desktop-settings-auto-save-help">在编排流程时，流程发生变更立即自动保存</p>
                  </div>
                  <Switch
                    aria-labelledby="desktop-settings-auto-save-label"
                    aria-describedby="desktop-settings-auto-save-help"
                    checked={settings.autoSaveWorkflow}
                    disabled={saving}
                    onChange={(enabled) => setDraft((current) => ({ ...current, autoSaveWorkflow: enabled }))}
                  />
                </div>
              </div>
            </section>
          </div>
        </Tabs.TabPane>
        <Tabs.TabPane key="task" title="任务执行">
          <div className="desktop-settings-groups">
            <section aria-labelledby="desktop-settings-task-basic">
              <h3 id="desktop-settings-task-basic">基础执行</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-parallelism"><strong>并发上限</strong></label>
                    <p id="desktop-settings-parallelism-help">可输入 1–8 的整数。已暂停的任务保留并发名额，超过上限的任务会排队。</p>
                  </div>
                  <InputNumber id="desktop-settings-parallelism" aria-label="并发上限" aria-describedby="desktop-settings-parallelism-help"
                    className="desktop-settings-parallelism" value={limit ?? undefined} min={1} max={8} precision={0} step={1}
                    disabled={saving} onChange={(value) => setDraftLimit(value ?? null)} />
                </div>
                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-screenshots-label">执行时截图</strong>
                    <p id="desktop-settings-screenshots-help">执行时，对每个步骤进行截图</p>
                  </div>
                  <Switch
                    aria-labelledby="desktop-settings-screenshots-label"
                    aria-describedby="desktop-settings-screenshots-help"
                    checked={stepScreenshots}
                    disabled={saving}
                    onChange={(enabled) => setDraftStepScreenshots(enabled)}
                  />
                </div>
              </div>
            </section>

            <section aria-labelledby="desktop-settings-schedule-dispatch">
              <h3 id="desktop-settings-schedule-dispatch">计划任务调度</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-recurring-misfire"><strong>周期计划离线错过策略</strong></label>
                    <p id="desktop-settings-recurring-misfire-help">关闭软件或关机导致周期任务（间隔/时段窗口/Cron）错过触发时，重新开启后的处理方式；补跑最多合并为 1 次。</p>
                  </div>
                  <StudioSelect
                    id="desktop-settings-recurring-misfire"
                    aria-label="周期计划离线错过策略"
                    aria-describedby="desktop-settings-recurring-misfire-help"
                    value={effectiveScheduler.recurringMisfirePolicy}
                    disabled={saving}
                    style={{ width: 232 }}
                    onChange={(recurringMisfirePolicy: RecurringMisfirePolicy) =>
                      setDraftScheduler((current) => ({ ...current, recurringMisfirePolicy }))}
                  >
                    <StudioSelect.Option value="skip">跳过错过，等待下次（默认）</StudioSelect.Option>
                    <StudioSelect.Option value="run_once_if_within">宽限期内自动合并补跑 1 次</StudioSelect.Option>
                    <StudioSelect.Option value="ask">启动后提醒，由我确认是否补跑</StudioSelect.Option>
                  </StudioSelect>
                </div>

                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-misfire-grace"><strong>自动补跑宽限时长</strong></label>
                    <p id="desktop-settings-misfire-grace-help">当策略设为「宽限期内自动补跑 1 次」时，仅在距最近一次应触发不超过该时长时自动补跑（单次与周期计划共用）。</p>
                  </div>
                  <StudioSelect
                    id="desktop-settings-misfire-grace"
                    aria-label="自动补跑宽限时长"
                    aria-describedby="desktop-settings-misfire-grace-help"
                    value={String(effectiveScheduler.misfireGraceMinutes)}
                    disabled={saving}
                    style={{ width: 172 }}
                    onChange={(value: string) =>
                      setDraftScheduler((current) => ({ ...current, misfireGraceMinutes: Number(value) }))}
                  >
                    <StudioSelect.Option value="15">15 分钟</StudioSelect.Option>
                    <StudioSelect.Option value="30">30 分钟（默认）</StudioSelect.Option>
                    <StudioSelect.Option value="120">2 小时</StudioSelect.Option>
                    <StudioSelect.Option value="1440">24 小时</StudioSelect.Option>
                    <StudioSelect.Option value="0">不限制时长</StudioSelect.Option>
                  </StudioSelect>
                </div>

                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-sleep-wake-label">电脑休眠唤醒迟到检测</strong>
                    <p id="desktop-settings-sleep-wake-help">开启后，当软件未关闭但系统睡眠/休眠导致触发延迟超过 1 分钟时，按离线错过策略处理，避免唤醒瞬间集中误跑。</p>
                  </div>
                  <Switch
                    id="desktop-settings-sleep-wake"
                    aria-labelledby="desktop-settings-sleep-wake-label"
                    aria-describedby="desktop-settings-sleep-wake-help"
                    checked={effectiveScheduler.detectSleepWakeMisfire}
                    disabled={saving}
                    onChange={(detectSleepWakeMisfire) =>
                      setDraftScheduler((current) => ({ ...current, detectSleepWakeMisfire }))}
                  />
                </div>

                <div className="desktop-settings-row">
                  <div>
                    <label htmlFor="desktop-settings-catchup-delay"><strong>启动 / 唤醒补跑缓冲延迟</strong></label>
                    <p id="desktop-settings-catchup-delay-help">开启补跑后，等待网络与系统就绪再延迟启动首个补跑任务，多个补跑任务每隔 5 秒错峰入队。</p>
                  </div>
                  <StudioSelect
                    id="desktop-settings-catchup-delay"
                    aria-label="启动与唤醒补跑缓冲延迟"
                    aria-describedby="desktop-settings-catchup-delay-help"
                    value={String(effectiveScheduler.startupCatchupDelaySec)}
                    disabled={saving}
                    style={{ width: 172 }}
                    onChange={(value: string) =>
                      setDraftScheduler((current) => ({ ...current, startupCatchupDelaySec: Number(value) }))}
                  >
                    <StudioSelect.Option value="0">不延迟（默认）</StudioSelect.Option>
                    <StudioSelect.Option value="10">延迟 10 秒</StudioSelect.Option>
                    <StudioSelect.Option value="15">延迟 15 秒</StudioSelect.Option>
                    <StudioSelect.Option value="30">延迟 30 秒</StudioSelect.Option>
                    <StudioSelect.Option value="60">延迟 60 秒</StudioSelect.Option>
                  </StudioSelect>
                </div>

                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-settings-launch-startup-label">开机自动启动并最小化到托盘</strong>
                    <p id="desktop-settings-launch-startup-help">
                      {directoryBridge?.setLaunchOnStartup
                        ? "登录系统时在后台静默启动并驻留系统托盘，避免忘记打开软件导致错过定时。"
                        : "仅独立安装/打包后的桌面端生效；登录系统后自动驻留托盘按点下发计划任务。"}
                    </p>
                  </div>
                  <Switch
                    id="desktop-settings-launch-startup"
                    aria-labelledby="desktop-settings-launch-startup-label"
                    aria-describedby="desktop-settings-launch-startup-help"
                    checked={settings.launchOnStartup}
                    disabled={saving || !directoryBridge?.setLaunchOnStartup}
                    onChange={(launchOnStartup) =>
                      setDraft((current) => ({ ...current, launchOnStartup }))}
                  />
                </div>
              </div>
            </section>
          </div>
        </Tabs.TabPane>
        <Tabs.TabPane key="storage" title="数据存储">
          <div className="desktop-settings-groups">
            {storageStatus?.warning && (
              <div className="desktop-storage-warning" role="alert">
                <AlertTriangle size={15} />
                <span>{storageStatus.warning}</span>
              </div>
            )}

            <section aria-labelledby="desktop-settings-storage-engine">
              <h3 id="desktop-settings-storage-engine">全局工作台存储引擎</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <strong>当前生效引擎</strong>
                    <p>存储流程定义、任务执行历史、计划任务以及标准结果输出「数据中心入库」全部记录。</p>
                  </div>
                  <div className="flex items-center gap-2 flex-wrap justify-end">
                    <span className="desktop-badge desktop-badge-accent">
                      <Database size={12} />
                      <span>{storageStatus?.activeSummary || "本地 SQLite"}</span>
                    </span>
                    {storageStatus?.tableCounts && (
                      <span className="desktop-badge desktop-badge-neutral tabular-nums">
                        数据中心 {storageStatus.tableCounts.emitted_records ?? 0} 条 · 流程 {storageStatus.tableCounts.rules ?? 0} 个
                      </span>
                    )}
                  </div>
                </div>

                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-storage-engine-label">选择存储引擎</strong>
                    <p>默认为本地 SQLite；可切换至 MySQL 或 PostgreSQL，切换后节点默认入库同步写入目标数据库。</p>
                  </div>
                  <div className="canvas-view-tabs desktop-settings-theme" role="group" aria-labelledby="desktop-storage-engine-label">
                    {([
                      { value: "sqlite", label: "本地 SQLite" },
                      { value: "mysql", label: "MySQL" },
                      { value: "postgresql", label: "PostgreSQL" },
                    ] as const).map((item) => (
                      <StudioButton
                        key={item.value}
                        className="canvas-view-tab"
                        aria-pressed={storageDraft.engine === item.value}
                        disabled={storageBusy !== null}
                        onClick={() => handleEnginePick(item.value)}
                      >
                        <span>{item.label}</span>
                      </StudioButton>
                    ))}
                  </div>
                </div>

                {storageDraft.engine === "sqlite" ? (
                  <div className="desktop-settings-row">
                    <div>
                      <strong>SQLite 数据库文件</strong>
                      <p>轻量零配置，所有工作台与采集结果本地单文件持久化。</p>
                    </div>
                    <code className="desktop-settings-path">{storageStatus?.dbPath || (dataDir ? `${dataDir}\\desktop.db` : "desktop.db")}</code>
                  </div>
                ) : (
                  <div className="desktop-storage-remote-form">
                    <div className="desktop-storage-grid">
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-host-input">主机地址 Host</label>
                        <input
                          id="storage-host-input"
                          className="desktop-field-input"
                          value={storageDraft.host}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, host: e.target.value }))}
                        />
                      </div>
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-port-input">端口 Port</label>
                        <input
                          id="storage-port-input"
                          type="number"
                          className="desktop-field-input"
                          value={storageDraft.port}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, port: Number(e.target.value || (d.engine === "postgresql" ? 5432 : 3306)) }))}
                        />
                      </div>
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-db-input">数据库名 Database</label>
                        <input
                          id="storage-db-input"
                          className="desktop-field-input"
                          value={storageDraft.database}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, database: e.target.value }))}
                        />
                      </div>
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-user-input">用户名 Username</label>
                        <input
                          id="storage-user-input"
                          className="desktop-field-input"
                          value={storageDraft.username}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, username: e.target.value }))}
                        />
                      </div>
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-pw-input">密码 Password</label>
                        <input
                          id="storage-pw-input"
                          type="password"
                          className="desktop-field-input"
                          placeholder={storageStatus?.config?.hasPassword ? "已保存密码，留空保持不变" : "请输入数据库密码"}
                          value={storageDraft.password}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, password: e.target.value }))}
                        />
                      </div>
                      <div className="desktop-connector-field">
                        <label htmlFor="storage-prefix-input">表名前缀 (可选)</label>
                        <input
                          id="storage-prefix-input"
                          className="desktop-field-input"
                          placeholder="例如 gf_"
                          value={storageDraft.tablePrefix}
                          disabled={storageBusy !== null}
                          onChange={(e) => setStorageDraft((d) => ({ ...d, tablePrefix: e.target.value }))}
                        />
                      </div>
                    </div>
                    <div className="desktop-schedule-toggle-row">
                      <span>启用 TLS/SSL 加密连接</span>
                      <Switch
                        size="small"
                        checked={storageDraft.ssl}
                        disabled={storageBusy !== null}
                        onChange={(ssl) => setStorageDraft((d) => ({ ...d, ssl }))}
                      />
                    </div>
                  </div>
                )}

                <div className="desktop-settings-row">
                  <div>
                    <strong id="desktop-storage-migrate-label">切换时迁移现有数据</strong>
                    <p>将当前存储中的流程、任务、计划任务、连接器与数据中心采集记录自动复制到目标数据库。</p>
                  </div>
                  <Switch
                    aria-labelledby="desktop-storage-migrate-label"
                    checked={storageMigrate}
                    disabled={storageBusy !== null}
                    onChange={setStorageMigrate}
                  />
                </div>

                {storageTestResult && (
                  <div className={`desktop-connector-test-banner mx-4 my-2 ${storageTestResult.ok ? "is-ok" : "is-error"}`} role="status">
                    {storageTestResult.ok ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                    <span>{storageTestResult.text}</span>
                  </div>
                )}

                <div className="desktop-settings-row">
                  <div>
                    <strong>测试并切换引擎</strong>
                    <p>先测试数据库连通性，确认无误后再切换工作台与「标准结果输出」默认入库引擎。</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <StudioButton className="studio-button" disabled={storageBusy !== null} onClick={() => void runStorageTest()}>
                      {storageBusy === "test" ? <LoaderCircle size={13} className="animate-spin" /> : null}
                      <span>{storageBusy === "test" ? "测试中…" : "测试连接"}</span>
                    </StudioButton>
                    <StudioButton className="studio-button primary-button" disabled={storageBusy !== null} onClick={() => setStorageConfirmOpen(true)}>
                      <span>{storageBusy === "apply" ? "切换中…" : "应用存储引擎"}</span>
                    </StudioButton>
                  </div>
                </div>
              </div>
            </section>

            <section aria-labelledby="desktop-settings-connectors">
              <h3 id="desktop-settings-connectors">外部输出连接器 (标准结果输出可选目标)</h3>
              <div className="desktop-settings-group">
                <div className="desktop-settings-row">
                  <div>
                    <strong>已配置消息队列与 Webhook ({outputTargets?.length ?? 0})</strong>
                    <p>未配置某类外部连接器时，流程编排中「标准结果输出」的对应外部目标选项将处于禁用提示状态，默认仅启用数据中心入库。</p>
                  </div>
                  <StudioButton className="studio-button primary-button" onClick={() => onOpenOutputTargets?.()}>
                    <Settings2 size={14} /><span>管理连接器</span>
                  </StudioButton>
                </div>
                {outputTargets && outputTargets.length > 0 && (
                  <div className="desktop-settings-connector-summary">
                    {outputTargets.map((item) => (
                      <div key={item.id} className="desktop-settings-connector-pill" onClick={() => onOpenOutputTargets?.(item.kind)}>
                        <span className="desktop-badge desktop-badge-neutral">{OUTPUT_TARGET_KIND_LABELS[item.kind]}</span>
                        <strong className="text-xs">{item.name}</strong>
                        <span className="text-xs text-[var(--muted)] truncate">{item.summary}</span>
                        {item.isDefault && <span className="desktop-badge desktop-badge-accent">默认</span>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </section>
          </div>
        </Tabs.TabPane>

        <Tabs.TabPane key="agent" title="Agent">
          <section className="desktop-settings-groups" aria-labelledby="desktop-settings-agent">
            <div>
              <h3 id="desktop-settings-agent">OpenAI-Compatible 模型配置</h3>
              <div className="desktop-settings-group">
                {!agentSettings ? <div className="desktop-settings-row">
                  {agentLoadError
                    ? <><p>暂时无法读取 Agent 模型配置。</p><StudioButton className="studio-button"
                      onClick={() => retryAgentLoad((attempt) => attempt + 1)}>重新读取</StudioButton></>
                    : <span className="inline-flex items-center gap-2" role="status">
                      <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />正在读取模型配置…
                    </span>}
                </div> : <>
                  <div className="desktop-settings-row">
                    <label htmlFor="desktop-agent-base-url"><strong>API Base URL</strong></label>
                    <input id="desktop-agent-base-url" className="desktop-field-input desktop-agent-setting-input" type="url"
                      placeholder="https://api.openai.com/v1" value={modelBaseUrl} disabled={agentInputDisabled}
                      onChange={(event) => updateAgentDraft({ baseUrl: event.target.value })} />
                  </div>
                  <div className="desktop-settings-row">
                    <AgentApiKeyField id="desktop-agent-key" value={agentDraft.apiKey ?? ""}
                      placeholder={getAgentKeyPlaceholder(modelBaseUrl.trim(), agentSettings)}
                      disabled={agentInputDisabled} onChange={(apiKey) => updateAgentDraft({ apiKey })} />
                  </div>
                  <div className="desktop-settings-row">
                    <div><label htmlFor="desktop-agent-model"><strong>模型名称</strong></label>
                      <p id="desktop-agent-model-help">可以从列表选择，也可以手动输入。</p>
                    </div>
                    <div className="desktop-agent-model-picker">
                      <StudioSelect id="desktop-agent-model" aria-label="模型名称" aria-describedby="desktop-agent-model-help"
                        value={modelName || undefined} disabled={agentInputDisabled} showSearch allowCreate
                        placeholder="选择或输入模型" onChange={(model: string) => updateAgentDraft({ model })}>
                        {modelOptions.map((model) => <StudioSelect.Option key={model} value={model}>{model}</StudioSelect.Option>)}
                      </StudioSelect>
                      <StudioButton className="studio-button" disabled={agentInputDisabled} aria-busy={modelAction === "models"}
                        onClick={() => void runModelAction("models")}>
                        {modelAction === "models" && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
                        <span>{modelAction === "models" ? "正在获取…" : "获取模型列表"}</span>
                      </StudioButton>
                    </div>
                  </div>
                  <div className="desktop-settings-row">
                    <label htmlFor="desktop-agent-temperature"><strong>温度</strong></label>
                    <InputNumber id="desktop-agent-temperature" className="desktop-settings-parallelism" min={0} max={2}
                      step={0.1} precision={2} value={modelTemperature ?? undefined} disabled={agentInputDisabled}
                      onChange={(value) => updateAgentDraft({ temperature: value ?? null })} />
                  </div>
                  <div className="desktop-settings-row">
                    <div><strong>模型连通性</strong>
                      <p>测试您的LLM配置是否正常</p>
                    </div>
                    <StudioButton className="studio-button" disabled={agentInputDisabled} aria-busy={modelAction === "test"}
                      onClick={() => void runModelAction("test")}>
                      {modelAction === "test" && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
                      <span>{modelAction === "test" ? "正在测试…" : "测试模型"}</span>
                    </StudioButton>
                  </div>
                </>}
              </div>
            </div>

            {agentSettings && (
              <div>
                <h3 id="desktop-settings-agent-prefs">Agent 偏好</h3>
                <div className="desktop-settings-group">
                  <div className="desktop-settings-row">
                    <div>
                      <strong>质量测试</strong>
                      <p>Agent会在流程编排完成后自动进行测试并验证数据质量</p>
                    </div>
                    <Switch
                      checked={autoQualityTest}
                      disabled={saving}
                      aria-label="质量测试"
                      onChange={(checked) => updateAgentDraft({ autoQualityTest: checked })}
                    />
                  </div>
                  <div className="desktop-settings-row">
                    <div>
                      <strong>任务下发</strong>
                      <p>Agent会在完成流程编排后询问是否将此流程添加到计划任务</p>
                    </div>
                    <Switch
                      checked={autoSchedulePrompt}
                      disabled={saving}
                      aria-label="任务下发"
                      onChange={(checked) => updateAgentDraft({ autoSchedulePrompt: checked })}
                    />
                  </div>
                </div>
              </div>
            )}
          </section>
        </Tabs.TabPane>
        <Tabs.TabPane key="about" title="关于与更新">
          {(() => {
            const prefs = updatePrefs ?? DEFAULT_UPDATE_PREFERENCES;
            const rt = updateRuntime ?? getFallbackUpdateRuntime();
            const isChecking = updateState?.status === "checking";
            const isDownloading = updateState?.status === "downloading" || updateState?.status === "verifying";
            const hasUpdate = (updateState?.status === "available" || updateState?.status === "ready") && updateState.latest;
            const networkOptions: ReadonlyArray<{ value: UpdateNetworkMode; label: string; Icon: typeof Globe }> = [
              { value: "system", label: "跟随系统代理", Icon: Globe },
              { value: "direct", label: "直连", Icon: Wifi },
            ];
            return (
              <div className="desktop-settings-groups">
                <section aria-labelledby="desktop-settings-version">
                  <div className="flex items-center justify-between gap-3 mb-2">
                    <h3 id="desktop-settings-version" className="m-0">软件版本</h3>
                    <div className="flex items-center gap-2">
                      <StudioButton
                        className="studio-button"
                        onClick={() => onOpenExternalUrl?.("https://github.com/gee-fox/geefox/releases")}
                      >
                        <ExternalLink size={14} aria-hidden="true" />
                        <span>查看 GitHub Releases</span>
                      </StudioButton>
                      <StudioButton
                        className="studio-button primary-button"
                        disabled={isChecking || isDownloading}
                        onClick={() => onCheckUpdateManual?.()}
                      >
                        {isChecking
                          ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />
                          : <RefreshCw size={14} aria-hidden="true" />}
                        <span>{isChecking ? "正在检查…" : "检查更新"}</span>
                      </StudioButton>
                    </div>
                  </div>
                  <div className="desktop-settings-group">
                    <div className="desktop-settings-row">
                      <div>
                        <strong>GeeFox Desktop</strong>
                        <p>
                          当前版本 <code className="tabular-nums">v{rt.version}</code> · 架构 <code>{rt.targetKey}</code>
                          {prefs.lastCheckAt ? ` · 上次检查：${new Date(prefs.lastCheckAt).toLocaleString()}` : ""}
                        </p>
                      </div>
                      {hasUpdate ? (
                        <StudioButton className="studio-button primary-button" onClick={() => onOpenUpdateModal?.()}>
                          <Sparkles size={14} aria-hidden="true" />
                          <span>
                            {updateState?.status === "ready"
                              ? `安装 v${updateState.latest?.version}`
                              : `下载 v${updateState?.latest?.version}`}
                          </span>
                        </StudioButton>
                      ) : isDownloading ? (
                        <StudioButton className="studio-button" onClick={() => onOpenUpdateModal?.()}>
                          <Download size={14} aria-hidden="true" />
                          <span>下载中 {updateState?.percent ?? 0}%</span>
                        </StudioButton>
                      ) : updateState?.status === "up_to_date" ? (
                        <span className="desktop-badge desktop-badge-success">已是最新版本</span>
                      ) : null}
                    </div>
                    {updateState?.status === "error" && updateState.error && (
                      <div className="desktop-settings-row">
                        <div className="text-xs text-[var(--danger)] flex items-center gap-1.5" role="alert">
                          <AlertTriangle size={14} aria-hidden="true" />
                          <span>{updateState.error}</span>
                        </div>
                        <StudioButton className="studio-button" onClick={() => onOpenUpdateModal?.()}>
                          <span>查看详情</span>
                        </StudioButton>
                      </div>
                    )}
                    {isDownloading && updateState && (
                      <div className="desktop-settings-row">
                        <div>
                          <strong>正在下载 v{updateState.latest?.version}</strong>
                          <p className="tabular-nums">
                            {formatBytes(updateState.downloadedBytes)} / {formatBytes(updateState.totalBytes)} ({updateState.percent}%)
                          </p>
                        </div>
                        <StudioButton className="studio-button" onClick={() => onOpenUpdateModal?.()}>
                          <span>查看进度</span>
                        </StudioButton>
                      </div>
                    )}
                  </div>
                </section>
                <section aria-labelledby="desktop-settings-update-policy">
                  <h3 id="desktop-settings-update-policy">更新策略与网络</h3>
                  <div className="desktop-settings-group">
                    <div className="desktop-settings-row">
                      <div>
                        <strong>自动检查更新</strong>
                        <p>每次启动应用时静默检测 GitHub Releases 新版本。</p>
                      </div>
                      <Switch
                        checked={prefs.autoCheck}
                        aria-label="自动检查更新"
                        onChange={(checked) => onSaveUpdatePrefs?.({ ...prefs, autoCheck: checked })}
                      />
                    </div>
                    <div className="desktop-settings-row">
                      <div>
                        <strong>更新网络策略</strong>
                        <p>选择检查更新和下载安装包时跟随操作系统代理或直接连接 GitHub。</p>
                      </div>
                      <div className="canvas-view-tabs desktop-settings-theme" role="group" aria-label="更新网络策略">
                        {networkOptions.map(({ value, label, Icon }) => (
                          <StudioButton
                            key={value}
                            className="canvas-view-tab"
                            aria-pressed={prefs.networkMode === value}
                            onClick={() => onSaveUpdatePrefs?.({ ...prefs, networkMode: value })}
                          >
                            <Icon size={14} aria-hidden="true" />
                            <span>{label}</span>
                          </StudioButton>
                        ))}
                      </div>
                    </div>
                    {prefs.skippedVersion && (
                      <div className="desktop-settings-row">
                        <div>
                          <strong>已跳过的版本</strong>
                          <p>已暂不自动弹窗提示 <code>v{prefs.skippedVersion}</code></p>
                        </div>
                        <StudioButton
                          className="studio-button"
                          onClick={() => onSaveUpdatePrefs?.({ ...prefs, skippedVersion: null })}
                        >
                          <span>取消跳过</span>
                        </StudioButton>
                      </div>
                    )}
                  </div>
                </section>
              </div>
            );
          })()}
        </Tabs.TabPane>
      </Tabs>
      {storageConfirmOpen && <Modal visible alignCenter className="workbench-modal" title="应用工作台存储引擎"
        closable={storageBusy !== "apply"} maskClosable={storageBusy !== "apply"}
        onCancel={() => { if (storageBusy !== "apply") setStorageConfirmOpen(false); }}
        footer={<div className="workflow-delete-actions">
          <StudioButton className="studio-button" disabled={storageBusy === "apply"} onClick={() => setStorageConfirmOpen(false)}>取消</StudioButton>
          <StudioButton className="studio-button primary-button" disabled={storageBusy === "apply"} onClick={() => void applyStorageEngine()}>
            {storageBusy === "apply" && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
            {storageBusy === "apply" ? "正在切换…" : "确认应用"}
          </StudioButton>
        </div>}>
        <p className="m-0">
          确认将全局存储引擎切换至 <strong>{storageDraft.engine === "sqlite" ? "本地 SQLite" : `${storageDraft.engine === "mysql" ? "MySQL" : "PostgreSQL"} (${storageDraft.host}:${storageDraft.port}/${storageDraft.database})`}</strong>？
        </p>
        <p className="mt-2 text-xs text-[var(--muted)]">
          {storageMigrate
            ? "将在目标数据库自动初始化所需表结构，并把当前工作台流程、任务、计划、连接器与数据中心采集记录迁移过去。"
            : "将在目标数据库初始化空表结构（不迁移当前数据）；之后标准结果输出的默认入库将直接写入新数据库。"}
        </p>
      </Modal>}

      {selection && <Modal visible className="workbench-modal" title="迁移数据目录"
        closable={!migrating} maskClosable={!migrating} escToExit={!migrating} focusLock
        onCancel={() => { if (!migrating) setSelection(null); }}
        footer={<div className="workflow-delete-actions">
          <StudioButton className="studio-button" disabled={migrating} onClick={() => setSelection(null)}>取消</StudioButton>
          <StudioButton className="studio-button primary-button" disabled={migrating} onClick={() => void migrateDirectory()}>
            {migrating && <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />}
            {migrating ? "正在迁移…" : "确认迁移"}
          </StudioButton>
        </div>}>
        <dl className="desktop-migration-paths">
          <dt>当前目录</dt><dd><code className="desktop-settings-path">{selection.source}</code></dd>
          <dt>新目录</dt><dd><code className="desktop-settings-path">{selection.target}</code></dd>
        </dl>
        <p>数据校验通过并切换到新目录后，将删除旧目录。</p>
        <p className="mt-2 text-[var(--muted)]">迁移期间会关闭浏览器预览并中断正在运行的任务。排队任务将在恢复后继续。</p>
        {hasChanges && <p className="mt-2 text-[var(--muted)]">迁移后会重新加载工作台。如需保留其他修改，请先保存设置。</p>}
      </Modal>}
    </section>
  );
}

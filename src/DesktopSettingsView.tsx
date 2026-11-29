import { useEffect, useState } from "react";
import { InputNumber, Modal, Switch, Tabs } from "@arco-design/web-react";
import { FolderOpen, LoaderCircle, Monitor, Moon, PanelLeft, PanelTop, Save, Sun } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect } from "@/components/ui/StudioSelect";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import { AgentApiKeyField, agentEndpointOrigin, getAgentKeyPlaceholder } from "./AgentApiKeyField";
import { SETTINGS_SAVED_TITLE, type OperationNotice } from "./DesktopNotice";
import { DesktopPageHeading } from "./DesktopPageHeading";
import { formatDuration } from "./formatDuration";
import { rememberDataMigration, type DesktopGeneralSettings, type DesktopPage, type DesktopTheme } from "./desktopPreferences";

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
}

interface AgentModelDraft {
  baseUrl?: string;
  model?: string;
  temperature?: number | null;
  apiKey?: string;
}

export default function DesktopSettingsView({
  general, startupMenus, dataDir, maxParallel, captureStepScreenshots, initialTab,
  onSaveGeneral, onSaveTaskSettings, onPreviewTheme, onNotice,
}: {
  general: DesktopGeneralSettings;
  startupMenus: ReadonlyArray<{ id: DesktopPage; label: string }>;
  dataDir?: string;
  maxParallel: number;
  captureStepScreenshots: boolean;
  initialTab?: { tab: "general" | "task" | "agent"; seq: number } | null;
  onSaveGeneral: (settings: DesktopGeneralSettings) => void;
  onSaveTaskSettings: (settings: { maxParallel?: number; captureStepScreenshots?: boolean }) => Promise<void>;
  onPreviewTheme: (theme: DesktopTheme | null) => void;
  onNotice: (notice: OperationNotice) => void;
}) {
  const [tab, setTab] = useState<"general" | "task" | "agent">(() => initialTab?.tab ?? "general");
  const [draft, setDraft] = useState<Partial<DesktopGeneralSettings>>({});
  const [draftLimit, setDraftLimit] = useState<number | null>();
  const [draftStepScreenshots, setDraftStepScreenshots] = useState<boolean | undefined>();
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
  const directoryBridge = window.geefoxDesktop;
  const checkingDirectory = directoryPhase === "checking";
  const gpuChanged = settings.gpuAcceleration !== general.gpuAcceleration;
  const generalChanged = settings.theme !== general.theme || settings.menuPosition !== general.menuPosition || gpuChanged
    || settings.startupPage !== general.startupPage
    || settings.rememberMenu !== general.rememberMenu || settings.closeBehavior !== general.closeBehavior;
  const limitChanged = limit !== maxParallel;
  const screenshotsChanged = stepScreenshots !== captureStepScreenshots;
  const taskSettingsChanged = limitChanged || screenshotsChanged;
  const validLimit = limit !== null && Number.isInteger(limit) && limit >= 1 && limit <= 8;
  const modelBaseUrl = agentDraft.baseUrl ?? agentSettings?.baseUrl ?? "";
  const modelName = agentDraft.model ?? agentSettings?.model ?? "";
  const modelTemperature = agentDraft.temperature === undefined ? agentSettings?.temperature : agentDraft.temperature;
  const apiKey = agentDraft.apiKey?.trim() ?? "";
  const providerOrigin = agentEndpointOrigin(modelBaseUrl.trim());
  const savedOrigin = agentEndpointOrigin(agentSettings?.baseUrl ?? "");
  const canReuseKey = Boolean(agentSettings?.hasApiKey && providerOrigin && providerOrigin === savedOrigin);
  const providerChangedWithoutKey = Boolean(agentSettings?.hasApiKey && providerOrigin !== savedOrigin && !apiKey);
  const agentChanged = agentSettings !== null && (modelBaseUrl.trim() !== agentSettings.baseUrl
    || modelName.trim() !== agentSettings.model || modelTemperature !== agentSettings.temperature || Boolean(apiKey));
  const validAgent = providerOrigin !== null && Boolean(modelName.trim())
    && typeof modelTemperature === "number" && modelTemperature >= 0 && modelTemperature <= 2;
  const invalid = limitChanged && !validLimit ? "请在任务执行中输入 1–8 的整数。"
    : agentChanged && !validAgent ? "请检查 Agent 的 API Base URL、模型名称和温度。"
    : providerChangedWithoutKey ? "切换模型服务时，请填写该服务的 API Key。" : undefined;
  const hasChanges = generalChanged || taskSettingsChanged || agentChanged;
  const canSave = hasChanges && !invalid && !saving && !migrating && !modelAction;
  const agentInputDisabled = saving || modelAction !== null;
  const modelOptions = [...new Set([modelName, ...availableModels].filter(Boolean))];

  useEffect(() => () => onPreviewTheme(null), [onPreviewTheme]);

  useEffect(() => {
    if (initialTab?.tab) setTab(initialTab.tab);
  }, [initialTab?.seq, initialTab?.tab]);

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
        const response = await fetch("/api/agent/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          signal: AbortSignal.timeout(8000),
          body: JSON.stringify({ baseUrl: modelBaseUrl.trim(), model: modelName.trim(), temperature: modelTemperature,
            ...(apiKey ? { apiKey } : {}) }),
        });
        if (!response.ok) throw new Error("Agent 模型配置未保存，请检查服务和配置后重试。");
        setAgentSettings(await response.json());
        setAgentDraft({});
        try { localStorage.removeItem("geefox_llm_config_v1"); } catch { /* Legacy browser storage may be disabled. */ }
        savedAny = true;
      }
      if (taskSettingsChanged) {
        await onSaveTaskSettings({
          ...(limitChanged && limit !== null ? { maxParallel: limit } : {}),
          ...(screenshotsChanged ? { captureStepScreenshots: stepScreenshots } : {}),
        });
        setDraftLimit(undefined);
        setDraftStepScreenshots(undefined);
        savedAny = true;
      }
      if (generalChanged) {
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

  return (
    <section className="desktop-page-view desktop-settings-view" aria-label="设置">
      <DesktopPageHeading title="设置" description="调整应用外观、启动行为、本地数据、任务并发和 Agent 模型。">
        <StudioButton className="studio-button primary-button" disabled={!canSave}
          aria-busy={saving} title={invalid} onClick={() => void save()}>
          {saving
            ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden="true" />
            : <Save size={14} aria-hidden="true" />}
          <span>保存设置</span>
        </StudioButton>
      </DesktopPageHeading>
      <Tabs className="desktop-settings-tabs" activeTab={tab} onChange={(next) => setTab(next as "general" | "task" | "agent")}>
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
        <Tabs.TabPane key="task" title="任务执行">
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
          </section>
        </Tabs.TabPane>
      </Tabs>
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

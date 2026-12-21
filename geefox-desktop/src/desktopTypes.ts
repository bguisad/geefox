import type { FieldSchema, GFlowWorkflow, HumanCheckpointPrompt, StepTrace } from "@/protocol/types";
import type { ScheduleFailureNotification } from "./scheduleTypes";
import type { NodeExecStatus } from "@/store/useWorkflowStore";
import { t as translateGlobal } from "@/i18n";

export interface CloakFingerprintConfig {
  seedMode: "random_per_run" | "profile_persistent" | "fixed";
  seed: number | null;
  platform: "auto" | "windows" | "macos" | "linux";
  gpuVendor: "auto" | "NVIDIA" | "Intel";
  hardwareConcurrency: number | null;
  deviceMemory: number | null;
  screenWidth: number | null;
  screenHeight: number | null;
  noise: boolean;
  geoipMode: "proxy_only" | "auto" | "off";
  webrtcMode: "auto" | "custom" | "off";
  webrtcIp: string;
  viewportMode: "native" | "custom";
  humanizePreset: "off" | "default" | "careful";
}

export interface CloakProbeFingerprint {
  seed?: number;
  seedMode?: string;
  platform?: string;
  gpuVendor?: string;
  timezone?: string | null;
  locale?: string | null;
  webrtcIp?: string | null;
  exitIp?: string | null;
  countryCode?: string | null;
  geoipMode?: string;
  geoipSource?: string;
  viewportMode?: string;
  detectedPlatform?: string | null;
  hardwareConcurrency?: number | null;
  deviceMemory?: number | null;
  languages?: string[];
  detectedTimezone?: string | null;
  webglVendor?: string | null;
  webglRenderer?: string | null;
}

export const DEFAULT_CLOAK_FINGERPRINT_CONFIG: CloakFingerprintConfig = {
  seedMode: "random_per_run",
  seed: null,
  platform: "auto",
  gpuVendor: "auto",
  hardwareConcurrency: null,
  deviceMemory: null,
  screenWidth: null,
  screenHeight: null,
  noise: true,
  geoipMode: "proxy_only",
  webrtcMode: "auto",
  webrtcIp: "",
  viewportMode: "native",
  humanizePreset: "off",
};

export interface ExtensionRuntimeConfig {
  targetBrowser: "auto" | "chrome" | "edge";
  profileDirectory: string;
  tabOpenMode: "background" | "foreground" | "authorized_first";
}

export const DEFAULT_EXTENSION_CONFIG: ExtensionRuntimeConfig = {
  targetBrowser: "auto",
  profileDirectory: "",
  tabOpenMode: "background",
};

export interface ExtensionClientStatus {
  clientId: string;
  browserName: string;
  product: string;
  extensionVersion: string;
  authorizedTabId: number | null;
  managedTabCount: number;
  connectedAt: number;
}

export interface ExtensionUserProfileOption {
  directory: string;
  name: string;
}

export interface ExtensionBridgeStatus {
  connected: boolean;
  clients: ExtensionClientStatus[];
  listenPort: number | null;
  extensionDir: string;
  extensionDirExists: boolean;
  userProfiles: {
    chrome: ExtensionUserProfileOption[];
    edge: ExtensionUserProfileOption[];
  };
}

export interface DesktopRuntimeProfile {
  id: string;
  name: string;
  kind: string;
  logoKey: string;
  tag: string;
  isDefault: boolean;
  summary: string;
  features: string[];
  executablePath: string;
  connectionMode: "launch" | "local-cdp" | "connect";
  cdpEndpoint: string;
  userDataDir: string;
  tabIsolation: string;
  headless: boolean;
  proxyUrl: string;
  fingerprintConfig?: CloakFingerprintConfig | null;
  extensionConfig?: ExtensionRuntimeConfig | null;
  persistentSeed?: number | null;
  installation?: {
    installed: boolean;
    executablePath: string | null;
    configuredPathMissing: boolean;
    packageInstalled: boolean;
  } | null;
  probe: {
    status?: "online" | "error" | "not-tested";
    checkedAt?: string;
    mode?: DesktopRuntimeProfile["connectionMode"];
    latencyMs?: number | string;
    kernelVersion?: string;
    webdriver?: boolean | null;
    headless?: boolean | null;
    extensionConnected?: boolean;
    fingerprint?: CloakProbeFingerprint;
    error?: string;
  };
  updatedAt: string;
}

export interface DesktopRulePreview {
  id: string;
  name: string;
  description?: string;
  version?: string;
  inputs?: FieldSchema[];
  nodes: Array<{
    id: string;
    type: string;
    label: string;
    parentId?: string | null;
    position: { x: number; y: number };
    width?: number;
    height?: number;
    size?: { width: number; height: number };
  }>;
  edges: Array<{
    id: string;
    source: string;
    target: string;
  }>;
}

export interface DesktopRuleRecord {
  id: string;
  name: string;
  description: string;
  targetDomain: string;
  nodeCount: number;
  groupName?: string;
  tags?: string[];
  currentVersion?: number;
  lastRunId: string | null;
  lastRunStatus: string;
  lastRunRows: number;
  lastRunAt: string | null;
  activeScheduleCount?: number;
  totalScheduleCount?: number;
  nextScheduledRunAt?: string | null;
  nextScheduleSummary?: string | null;
  inputs?: FieldSchema[];
  workflowPreview?: DesktopRulePreview | null;
  workflow?: GFlowWorkflow;
  createdAt: string;
  updatedAt: string;
}

export interface DesktopRuleVersion {
  id: string;
  ruleId: string;
  version: number;
  name: string;
  description: string;
  nodeCount: number;
  source: string;
  note: string;
  createdAt: string;
  workflowPreview?: DesktopRulePreview | null;
  workflow?: GFlowWorkflow;
}

export type DesktopTaskStatus = "queued" | "running" | "pausing" | "paused" | "completed" | "failed" | "stopped";
export type DesktopTaskAction = "stop" | "pause" | "resume" | "delete";
export type DesktopTaskStatusFilter = "all" | DesktopTaskStatus;

export const TASK_STATUS_OPTIONS: ReadonlyArray<{ value: DesktopTaskStatusFilter; label: string }> = [
  { value: "all", label: "全部状态" },
  { value: "queued", label: "排队中" },
  { value: "running", label: "运行中" },
  { value: "pausing", label: "正在暂停" },
  { value: "paused", label: "已暂停" },
  { value: "completed", label: "已完成" },
  { value: "failed", label: "执行失败" },
  { value: "stopped", label: "已停止 / 已取消" },
];

export function isActiveTaskStatus(status: DesktopTaskStatus) {
  return status === "queued" || status === "running" || status === "pausing" || status === "paused";
}

export interface PendingTaskCheckpoint {
  runId: string;
  ruleId: string;
  ruleName: string;
  runtimeName: string;
  sessionId?: string | null;
  checkpoint: HumanCheckpointPrompt;
}

export interface DesktopTaskLiveState {
  nodeStatuses: Record<string, NodeExecStatus>;
  nodeDurations: Record<string, number>;
  nodeErrors: Record<string, string>;
  loopIterations: Record<string, number>;
  activeNodeIds: string[];
}

export interface DesktopTaskSummary {
  runId: string;
  ruleId: string;
  ruleName: string;
  runtimeId: string;
  runtimeName: string;
  status: DesktopTaskStatus;
  progressText: string;
  totalSteps: number;
  completedSteps: number;
  totalRows: number;
  durationMs: number;
  errorMessage?: string | null;
  triggerSource?: "manual" | "schedule";
  scheduleId?: string | null;
  scheduleName?: string | null;
  proxyMode?: string | null;
  proxyId?: string | null;
  proxyName?: string | null;
  queuedAt: string;
  startedAt: string | null;
  queuePosition: number | null;
  finishedAt?: string | null;
  sessionId?: string | null;
  activeCheckpoint?: HumanCheckpointPrompt | null;
}

export interface DesktopTaskDetail extends DesktopTaskSummary {
  failureNotifications?: ScheduleFailureNotification[];
  workflowSnapshot: GFlowWorkflow;
  traces: StepTrace[];
  datasets: Record<string, any[]>;
  liveState?: DesktopTaskLiveState | null;
}

export function taskProgressText(
  task: DesktopTaskSummary,
  translate: (key: string, vars?: Record<string, string | number>) => string = translateGlobal,
) {
  if (task.activeCheckpoint) {
    return translate("等待人工介入 · {target}", {
      target: task.activeCheckpoint.title || task.activeCheckpoint.nodeLabel || translate("请在实时浏览器中处理"),
    });
  }
  if (task.status === "queued" && task.queuePosition) return translate("排队第 {position} 位", { position: task.queuePosition });
  if (task.status === "pausing") return translate("当前节点结束后暂停");
  if (task.status === "paused") {
    return translate("{completed} / {total} 步 · 等待继续", { completed: task.completedSteps, total: task.totalSteps });
  }
  return task.progressText;
}

export interface DesktopTaskStats {
  total: number;
  running: number;
  paused?: number;
  waitingHuman?: number;
  queued: number;
  completed: number;
  failed: number;
  totalRows: number;
}

export interface DesktopTaskPage {
  tasks: DesktopTaskSummary[];
  stats: DesktopTaskStats;
  total: number;
  page: number;
  pageSize: number;
  maxParallel: number;
  captureStepScreenshots?: boolean;
  skipAgentRunData?: boolean;
  pendingCheckpoints?: PendingTaskCheckpoint[];
}

export const EMPTY_TASK_STATS: DesktopTaskStats = {
  total: 0,
  running: 0,
  paused: 0,
  waitingHuman: 0,
  queued: 0,
  completed: 0,
  failed: 0,
  totalRows: 0,
};

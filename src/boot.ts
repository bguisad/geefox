/**
 * Mirror the workbench startup phase to the native launcher while it is visible.
 * Keep the renderer splash available if Electron shows its window early.
 */

import type { DesktopRuntimeProfile, DesktopTaskStats, DesktopTaskSummary } from "./DesktopViews";

export interface InitialBootstrapPayload {
  dataDir?: string;
  rules?: unknown[];
  tasks?: DesktopTaskSummary[];
  taskStats?: DesktopTaskStats;
  taskTotal?: number;
  taskMaxParallel?: number;
  runtimes?: DesktopRuntimeProfile[];
  activeRuntime?: unknown;
  fromLive: boolean;
}

const isHandoffMode = new URLSearchParams(window.location.search).get("handoff") === "1";
const isDesktopProtocol = window.location.protocol === "geefox:";
const backendLabels: Readonly<Record<string, string>> = {
  starting: "正在启动桌面服务",
  database: "正在连接数据库",
  browsers: "正在检查浏览器环境",
  actuator: "正在初始化 Actuator",
  listening: "正在等待 Actuator 就绪",
  ready: "正在读取工作台数据",
  failed: "桌面服务启动失败",
  waiting: "正在连接桌面服务",
};
let lastProgress = 14;
let lastText = "";

function setBootProgress(progress: number, text: string) {
  if (progress < lastProgress || (progress === lastProgress && text === lastText)) return;
  lastProgress = progress;
  lastText = text;

  if (isHandoffMode && isDesktopProtocol) {
    const params = new URLSearchParams({ pct: String(progress), text });
    void fetch("/__boot__/progress?" + params, { method: "POST" }).catch(() => {});
  }
  const fill = document.getElementById("preboot-fill");
  const track = document.getElementById("preboot-track");
  const label = document.getElementById("preboot-status-text");
  if (fill) fill.style.width = progress + "%";
  if (track) track.setAttribute("aria-valuenow", String(progress));
  if (label) label.textContent = text;
}

function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  });
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForLiveBootstrap(
  maxWaitMs: number,
  onBackendStage: (text: string) => void,
): Promise<InitialBootstrapPayload | null> {
  const deadline = performance.now() + maxWaitMs;
  let lastCached: InitialBootstrapPayload | null = null;
  while (performance.now() < deadline) {
    if (isDesktopProtocol) {
      try {
        const response = await fetch("/__boot__/backend-status", { cache: "no-store", signal: AbortSignal.timeout(450) });
        if (response.ok) {
          const { stage } = (await response.json()) as { stage?: string };
          onBackendStage(backendLabels[stage ?? "waiting"] ?? backendLabels.waiting);
        }
      } catch {
        onBackendStage(backendLabels.waiting);
      }
    }
    try {
      const response = await fetch("/api/actuator/desktop/bootstrap", {
        cache: "no-store",
        signal: AbortSignal.timeout(2200),
      });
      if (response.ok) {
        const fromCache = response.headers.get("X-Geefox-Source") === "cache";
        const json = await response.json();
        if (!fromCache) return { ...json, fromLive: true };
        lastCached = { ...json, fromLive: false };
      }
    } catch {
      /* Backend may still be starting. */
    }
    await sleep(200);
  }
  return lastCached;
}

async function runBootSequence() {
  const isElectron = isDesktopProtocol ||
    window.location.protocol === "file:" ||
    navigator.userAgent.includes("Electron");
  if (!isElectron) {
    const winbar = document.getElementById("preboot-winbar");
    if (winbar) winbar.style.display = "none";
  }

  setBootProgress(68, "正在加载工作台");
  if (isDesktopProtocol) {
    void fetch("/__boot__/start-backend", { method: "POST" }).catch(() => {});
  }

  let waitingForBackend = false;
  let bootstrapSettled = false;
  let backendText = backendLabels.waiting;
  const bootstrapPromise = waitForLiveBootstrap(isHandoffMode ? 6000 : 9500, (text) => {
    backendText = text;
    if (waitingForBackend) setBootProgress(82, text);
  }).finally(() => {
    bootstrapSettled = true;
  });
  // The first page is the workflow list. The editor loads when the user opens a workflow or a replay.
  const appModule = await import("./main");

  if (!bootstrapSettled) {
    waitingForBackend = true;
    setBootProgress(82, backendText);
  }
  const bootstrapData = await bootstrapPromise;
  waitingForBackend = false;
  if (bootstrapData?.fromLive) {
    setBootProgress(90, "正在检查浏览器环境");
    await sleep(140);
  }
  setBootProgress(95, "正在渲染工作台");

  const rootEl = document.getElementById("root");
  if (rootEl) appModule.mountDesktopApp(rootEl, bootstrapData);

  await nextFrame();
  setBootProgress(100, "加载完成 即将启动");

  const splash = document.getElementById("preboot-splash");
  if (isHandoffMode && isDesktopProtocol) {
    await sleep(180);
    splash?.remove();
    await nextFrame();
    void fetch("/__boot__/handoff-ready", { method: "POST" }).catch(() => {});
    return;
  }

  await sleep(140);
  if (splash) {
    splash.dataset.fade = "true";
    window.setTimeout(() => splash.remove(), 280);
  }
}

void runBootSequence().catch((error: unknown) => {
  console.error("Workbench startup failed", error);
  setBootProgress(100, "工作台加载失败");
});

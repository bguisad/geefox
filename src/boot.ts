/**
 * Drive the Electron startup splash screen with real backend stages and smooth fade-out.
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
  actuatorOnline?: boolean;
  agentOnline?: boolean;
}

const isDesktopProtocol = window.location.protocol === "geefox:";

const BACKEND_STAGES: Readonly<Record<string, { pct: number; label: string }>> = {
  waiting: { pct: 22, label: "正在连接桌面服务" },
  starting: { pct: 28, label: "正在启动桌面服务" },
  database: { pct: 40, label: "正在连接数据库" },
  browsers: { pct: 50, label: "正在检查浏览器环境" },
  actuator: { pct: 60, label: "正在初始化 Actuator" },
  listening: { pct: 68, label: "正在等待 Actuator 就绪" },
  ready: { pct: 74, label: "正在读取工作台数据" },
  failed: { pct: 68, label: "桌面服务启动失败" },
};

let lastProgress = 14;
let lastText = "";

function setBootProgress(progress: number, text: string) {
  if (progress < lastProgress || (progress === lastProgress && text === lastText)) return;
  lastProgress = progress;
  lastText = text;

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

async function probeServiceHealth(service: "actuator" | "agent", timeoutMs: number): Promise<boolean> {
  try {
    const response = await fetch(`/api/${service}/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    return response.ok && (await response.json()).service === `geefox-${service}`;
  } catch {
    return false;
  }
}

interface LiveBootstrapResult {
  payload: InitialBootstrapPayload | null;
  actuatorOnline: boolean;
}

async function waitForLiveBootstrap(
  maxWaitMs: number,
  onBackendStage: (pct: number, text: string) => void,
): Promise<LiveBootstrapResult> {
  const deadline = performance.now() + maxWaitMs;
  let lastPayload: InitialBootstrapPayload | null = null;
  while (performance.now() < deadline) {
    if (isDesktopProtocol) {
      try {
        const response = await fetch("/__boot__/backend-status", {
          cache: "no-store",
          signal: AbortSignal.timeout(450),
        });
        if (response.ok) {
          const { stage } = (await response.json()) as { stage?: string };
          const mapped = BACKEND_STAGES[stage ?? "waiting"] ?? BACKEND_STAGES.waiting;
          onBackendStage(mapped.pct, mapped.label);
        }
      } catch {
        onBackendStage(BACKEND_STAGES.waiting.pct, BACKEND_STAGES.waiting.label);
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
        lastPayload = { ...json, fromLive: !fromCache };
        if (!fromCache && (await probeServiceHealth("actuator", 1500))) {
          return { payload: lastPayload, actuatorOnline: true };
        }
      }
    } catch {
      /* Backend may still be starting. */
    }
    await sleep(120);
  }
  return { payload: lastPayload, actuatorOnline: false };
}

async function waitForAgentReady(
  maxWaitMs: number,
  onStage: (pct: number, text: string) => void,
): Promise<boolean> {
  if (!isDesktopProtocol) {
    return await probeServiceHealth("agent", 800);
  }
  const deadline = performance.now() + maxWaitMs;
  while (performance.now() < deadline) {
    try {
      const response = await fetch("/__boot__/backend-status", {
        cache: "no-store",
        signal: AbortSignal.timeout(450),
      });
      if (response.ok) {
        const { agentStage } = (await response.json()) as { agentStage?: string };
        if (agentStage === "failed") return false;
        if (agentStage === "listening") {
          onStage(90, "正在等待 Agent 就绪");
          if (await probeServiceHealth("agent", 2000)) return true;
        } else {
          onStage(82, "正在启动 Agent 服务");
        }
      }
    } catch {
      onStage(82, "正在启动 Agent 服务");
    }
    await sleep(150);
  }
  return false;
}

async function runBootSequence() {
  const isElectron = isDesktopProtocol ||
    window.location.protocol === "file:" ||
    navigator.userAgent.includes("Electron");
  if (!isElectron) {
    const winbar = document.getElementById("preboot-winbar");
    if (winbar) winbar.style.display = "none";
  }

  // Wait for Frame #1 of #preboot-splash to paint, then wait until mainWindow.show() completes
  // before importing heavy workbench chunks or spawning sidecars.
  await nextFrame();
  window.geefoxDesktop?.notifySplashPainted?.();

  if (isDesktopProtocol) {
    await fetch("/__boot__/wait-shown", {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    }).catch(() => {});
    void fetch("/__boot__/start-backend", { method: "POST" }).catch(() => {});
  } else {
    setBootProgress(28, BACKEND_STAGES.waiting.label);
  }

  // Load the workbench bundle and wait for all desktop services concurrently.
  const mainPromise = import("./main");
  const bootstrapResult = await waitForLiveBootstrap(isDesktopProtocol ? 18000 : 12000, (pct, text) => {
    setBootProgress(pct, text);
  });

  const agentOnline = bootstrapResult.actuatorOnline
    ? await waitForAgentReady(isDesktopProtocol ? 25000 : 800, (pct, text) => {
        setBootProgress(pct, text);
      })
    : false;

  const appModule = await mainPromise;
  if (bootstrapResult.actuatorOnline) {
    await Promise.race([appModule.warmNodeCatalog(), sleep(1500)]);
  }

  setBootProgress(95, "正在渲染工作台");

  const finalBootstrap: InitialBootstrapPayload | null = bootstrapResult.payload
    ? {
        ...bootstrapResult.payload,
        actuatorOnline: bootstrapResult.actuatorOnline,
        agentOnline,
      }
    : null;

  const rootEl = document.getElementById("root");
  if (rootEl) appModule.mountDesktopApp(rootEl, finalBootstrap);
  if (isDesktopProtocol) {
    void fetch("/__boot__/ui-ready", { method: "POST" }).catch(() => {});
  }

  await nextFrame();
  setBootProgress(100, "加载完成 即将启动");

  await sleep(160);
  const splash = document.getElementById("preboot-splash");
  if (splash) {
    splash.dataset.fade = "true";
    window.setTimeout(() => splash.remove(), 280);
  }
}

void runBootSequence().catch((error: unknown) => {
  console.error("Workbench startup failed", error);
  setBootProgress(100, "工作台加载失败");
});

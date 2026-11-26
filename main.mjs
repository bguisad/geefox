import { app, BrowserWindow, dialog, ipcMain, Menu, protocol, screen, shell, Tray } from "electron";
import { execFile, spawn } from "node:child_process";
import { createHmac, randomUUID } from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const executableDir = path.dirname(process.execPath);
const resourcesRoot = !app.isPackaged ? repoRoot
  : process.platform === "win32" && fs.existsSync(path.join(executableDir, "backend", "server.py"))
    ? executableDir : process.resourcesPath;
function preferredPort(value, fallback) {
  const port = value?.trim() ? Number(value) : NaN;
  return Number.isInteger(port) && port >= 0 && port <= 65535 ? port : fallback;
}
const backendPreferredPort = preferredPort(process.env.GEEFOX_DESKTOP_PORT, 8785);
const agentPreferredPort = preferredPort(process.env.GEEFOX_DESKTOP_AGENT_PORT, 8786);
const localOrigin = (port) => `http://127.0.0.1:${port}`;
const desktopShutdownToken = process.env.GEEFOX_DESKTOP_SHUTDOWN_TOKEN || randomUUID().replaceAll("-", "");
const agentShutdownToken = desktopShutdownToken;
const HOST_PORT = Number(process.env.GEEFOX_HOST_PORT || 0);
const HOST_PID = Number(process.env.GEEFOX_HOST_PID || 0);
const hasInstantHost = HOST_PORT > 0;
const bootStartedAt = Date.now();
const requestedUserData = app.commandLine.getSwitchValue("user-data-dir");
if (requestedUserData && path.isAbsolute(requestedUserData)) {
  fs.mkdirSync(requestedUserData, { recursive: true });
  app.setPath("userData", path.resolve(requestedUserData));
}
const nativeBootStatusPath = process.env.GEEFOX_BACKEND_BOOT_STATUS;
const nativeBackendPid = Number(nativeBootStatusPath && process.env.GEEFOX_NATIVE_BACKEND_PID) || 0;
const nativeBackendStarted = process.env.GEEFOX_NATIVE_BACKEND_STARTED || "0";
const bootStatusPath = nativeBootStatusPath || path.join(app.getPath("userData"), `boot-stage-${process.pid}.txt`);
const agentStatusPath = bootStatusPath + ".agent";
const ownerStatusPath = bootStatusPath + ".owner";
const closeBehaviorPath = path.join(app.getPath("userData"), "window-close-behavior.txt");
const isDev = !app.isPackaged && (process.argv.includes("--dev") || process.env.GEEFOX_DESKTOP_DEV === "1");
const UI_DEV_URL = process.env.GEEFOX_UI_URL || "http://127.0.0.1:5174";
const windowIconPath = app.isPackaged
  ? path.join(resourcesRoot, "icon.png")
  : path.join(__dirname, "build", "icon.png");

app.setAppUserModelId("com.geefox.desktop");

// The workbench only reaches the bundled sidecars. Skip OS proxy discovery for it.
app.commandLine.appendSwitch("no-proxy-server");

protocol.registerSchemesAsPrivileged([
  {
    scheme: "geefox",
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true,
      stream: true,
    },
  },
]);

let mainWindow = null;
let tray = null;
let closeBehavior = "minimize";
let quitRequested = false;
let quitInProgress = false;
let quitReady = false;
let windowReadyToShow = false;
let handoffPainted = false;
let handoffCompleted = false;
let backendStarting = false;
let backendSource = null;
let backendReady = false;
let backendPort = 0;
let backendProcess = null;
let backendRetryAfter = 0;
let backendFailures = 0;
let sidecarsClosing = false;
let agentProcess = null;
let agentActuatorPort = 0;
let readinessTimer = null;
let lastPythonEnv = null;
const sidecars = [];
let selectedDataDirectory = null;
let dataMigrationRunning = false;

try {
  if (fs.readFileSync(closeBehaviorPath, "utf8").trim() === "quit") closeBehavior = "quit";
} catch { /* An unset preference uses the default. */ }

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed() || quitInProgress) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function setupSystemTray() {
  if (process.platform !== "win32") return;
  try {
    tray = new Tray(windowIconPath);
    tray.setToolTip("GeeFox Desktop");
    const menu = Menu.buildFromTemplate([
      { label: "显示主界面", click: showMainWindow },
      { label: "退出", click: () => void requestQuit() },
    ]);
    tray.on("right-click", () => {
      const cursor = screen.getCursorScreenPoint();
      const { workArea } = screen.getDisplayNearestPoint(cursor);
      // Leave room above the click for the two native menu rows.
      const menuHeight = 72;
      const gap = 4;
      const x = Math.min(cursor.x + gap, workArea.x + workArea.width - 1);
      const y = Math.max(workArea.y, Math.min(cursor.y, workArea.y + workArea.height) - menuHeight);
      // Electron 35 uses the registered menu for explicit Windows coordinates.
      tray.setContextMenu(menu);
      try {
        tray.popUpContextMenu(menu, { x, y });
      } finally {
        tray.setContextMenu(null);
      }
    });
    tray.on("double-click", showMainWindow);
  } catch (error) {
    console.error("Could not create the Windows tray icon:", error.message);
  }
}

function sendHostCommand(commandLine, timeoutMs = 450) {
  if (!hasInstantHost) return Promise.resolve(null);
  return new Promise((resolve) => {
    const sock = net.createConnection({ host: "127.0.0.1", port: HOST_PORT });
    let buf = "";
    let done = false;
    const finish = (val) => {
      if (done) return;
      done = true;
      sock.destroy();
      resolve(val);
    };
    sock.setTimeout(timeoutMs);
    sock.once("connect", () => {
      try {
        sock.write(`${desktopShutdownToken}|${commandLine}\n`);
      } catch {
        finish(null);
      }
    });
    sock.on("data", (chunk) => {
      buf += chunk.toString("utf8");
      const nl = buf.indexOf("\n");
      if (nl !== -1) {
        finish(buf.slice(0, nl).trim());
      }
    });
    sock.once("timeout", () => finish(null));
    sock.once("error", () => finish(null));
    sock.once("close", () => finish(buf.trim() || null));
  });
}

async function performSeamlessHostHandoff() {
  if (handoffCompleted) return;
  handoffCompleted = true;

  if (!mainWindow || mainWindow.isDestroyed()) {
    void sendHostCommand("CLOSE", 300);
    return;
  }

  if (hasInstantHost) {
    const boundsLine = await sendHostCommand("GET_BOUNDS", 400);
    if (boundsLine && boundsLine.startsWith("BOUNDS:")) {
      const parts = boundsLine.slice("BOUNDS:".length).split(",").map(Number);
      if (parts.length >= 5 && parts.slice(0, 4).every((n) => Number.isFinite(n))) {
        const [px, py, pw, ph, isMax] = parts;
        if (pw >= 400 && ph >= 300) {
          try {
            const dip = screen.screenToDipRect(mainWindow, { x: px, y: py, width: pw, height: ph });
            mainWindow.setBounds(dip);
          } catch {
            mainWindow.setBounds({ x: px, y: py, width: pw, height: ph });
          }
        }
        if (isMax === 1) {
          mainWindow.maximize();
        }
      }
    }
  }

  if (!mainWindow.isVisible()) {
    mainWindow.show();
  }
  mainWindow.focus();

  if (hasInstantHost) {
    // Allow DWM ~5 frames to composite the newly shown BrowserWindow seamlessly over the exact same rect
    setTimeout(() => {
      void sendHostCommand("CLOSE", 350);
    }, 90);
  }
}

function tryTriggerSeamlessHandoff() {
  if (handoffCompleted) return;
  if (!hasInstantHost) {
    if (windowReadyToShow) void performSeamlessHostHandoff();
    return;
  }
  if (windowReadyToShow && handoffPainted) {
    void performSeamlessHostHandoff();
  }
}

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".jpg": "image/jpeg",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
  ".json": "application/json; charset=utf-8",
};

function getBootstrapCachePath() {
  return path.join(app.getPath("userData"), "bootstrap-cache.json");
}

function readCachedBootstrapJson() {
  try {
    const cached = fs.readFileSync(getBootstrapCachePath(), "utf8");
    if (Array.isArray(JSON.parse(cached)?.rules)) return cached;
  } catch {
    /* ignore */
  }
  return JSON.stringify({ rules: [], tasks: [], runtimes: [], activeRuntime: null });
}

function writeCachedBootstrapJson(rawText) {
  const target = getBootstrapCachePath();
  const temporary = `${target}.${process.pid}.tmp`;
  try {
    fs.writeFileSync(temporary, rawText, "utf8");
    fs.renameSync(temporary, target);
  } catch {
    /* ignore */
  }
}

function resolvePythonBin() {
  if (app.isPackaged && process.platform === "win32") {
    return path.join(resourcesRoot, "python", "python.exe");
  }
  if (process.env.GEEFOX_PYTHON_PATH && fs.existsSync(process.env.GEEFOX_PYTHON_PATH)) {
    return process.env.GEEFOX_PYTHON_PATH;
  }
  const candidates = [
    path.join(resourcesRoot, "python", "python.exe"),
    path.join(resourcesRoot, ".venv", "Scripts", "python.exe"),
    path.join(repoRoot, ".venv", "Scripts", "python.exe"),
    path.join(repoRoot, ".venv", "bin", "python"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return process.platform === "win32" ? "python" : "python3";
}

function resolveUnpackedBackendDir() {
  const unpacked = path.join(resourcesRoot, "app.asar.unpacked", "backend");
  if (fs.existsSync(unpacked)) return unpacked;
  const extraBackend = path.join(resourcesRoot, "backend");
  if (fs.existsSync(extraBackend)) return extraBackend;
  return path.join(__dirname, "backend");
}

function resolveDesktopDataDirectory() {
  const userData = app.getPath("userData");
  let location;
  try {
    location = fs.readFileSync(path.join(userData, "data-directory.txt"), "utf8").trim();
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
    return path.join(userData, "data");
  }
  if (!path.isAbsolute(location) || !fs.existsSync(path.join(location, "desktop.db"))) {
    throw new Error("已配置的数据目录不可用。");
  }
  return location;
}

async function dataMigrationCommand(operation, target, source) {
  const python = resolvePythonBin();
  const backendDir = resolveUnpackedBackendDir();
  const { stdout } = await execFileAsync(python, [
    "-X", "utf8", "-B", "-m", "backend.data_migration", operation, app.getPath("userData"), target,
    ...(source ? ["--source", source] : []),
  ], {
    cwd: path.dirname(backendDir),
    env: { ...process.env, PYTHONUTF8: "1" },
    windowsHide: true,
  });
  const result = JSON.parse(stdout);
  if (result.error) throw new Error(result.error);
  return result;
}

async function stopSidecarsForDataMigration(expectedSource) {
  if (!(await isDesktopBackendAlive())) throw new Error("桌面服务暂不可用，请稍后重试。");
  const port = backendPort;
  const agentPort = readAgentPort();
  const bootstrap = await fetch(`${localOrigin(port)}/desktop/bootstrap`, { signal: AbortSignal.timeout(4000) });
  if (!bootstrap.ok) throw new Error("桌面服务暂不可用，请稍后重试。");
  const { dataDir } = await bootstrap.json();
  if (typeof dataDir !== "string" || fs.realpathSync(dataDir) !== fs.realpathSync(expectedSource)) {
    throw new Error("运行中的桌面服务使用了其他数据目录。");
  }
  const backendPid = readBackendBootStage()?.pid;
  const response = await fetch(`${localOrigin(port)}/desktop/shutdown`, {
    method: "POST", headers: { "X-Geefox-Desktop-Shutdown": desktopShutdownToken }, signal: AbortSignal.timeout(3000),
  });
  if (!response.ok) throw new Error("无法安全关闭当前桌面服务。");

  const agent = await shutdownOwnedAgent(800).catch(() => null);
  if (agent && !agent.ok) throw new Error("无法安全关闭 GeeFox Agent。");
  // An Agent still starting has not exposed a shutdown route yet.
  if (!agent && agentProcess) agentProcess.kill();
  const deadline = Date.now() + 18000;
  while (Date.now() < deadline) {
    const [backendOpen, agentOpen] = await Promise.all([isTcpPortOpen(port), isTcpPortOpen(agentPort)]);
    if (!backendOpen && !agentOpen && sidecars.length === 0 && !backendStarting && !agentProcess && !isProcessRunning(backendPid)) {
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 180));
  }
  throw new Error("后台服务未能及时关闭，数据目录保持原样。");
}

function isTcpPortOpen(port, host = "127.0.0.1", timeoutMs = 180) {
  if (!port) return Promise.resolve(false);
  return new Promise((resolve) => {
    const socket = net.createConnection({ host, port });
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(ok);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => finish(true));
    socket.once("timeout", () => finish(false));
    socket.once("error", () => finish(false));
  });
}

async function isDesktopBackendAlive() {
  const status = readBackendBootStage();
  if (status?.stage !== "listening" || !status.port || !status.pid) {
    backendReady = false;
    return false;
  }
  try {
    const challenge = randomUUID().replaceAll("-", "");
    const proof = createHmac("sha256", desktopShutdownToken).update(`geefox-desktop:${challenge}`).digest("hex");
    const resp = await fetch(`${localOrigin(status.port)}/desktop/health`, {
      headers: { "X-Geefox-Desktop-Challenge": challenge }, redirect: "error", signal: AbortSignal.timeout(900),
    });
    const info = resp.ok ? await resp.json() : null;
    backendReady = info?.service === "geefox-desktop" && info.proof === proof;
    if (backendReady) backendPort = status.port;
    return backendReady;
  } catch {
    backendReady = false;
    return false;
  }
}

const BACKEND_BOOT_STAGES = new Set(["starting", "database", "browsers", "actuator", "listening", "failed"]);

function isProcessRunning(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code === "EPERM";
  }
}

const sleep = (delayMs) => new Promise((resolve) => setTimeout(resolve, delayMs));

function workerIsRunning(proc) {
  return Boolean(proc.pid && proc.exitCode === null && proc.signalCode === null);
}

async function stopRemainingWorkers() {
  if (process.platform === "win32") {
    try {
      const python = lastPythonEnv?.pythonBin || resolvePythonBin();
      const script = path.join(resolveUnpackedBackendDir(), "windows_sidecars.py");
      await execFileAsync(python, ["-X", "utf8", "-B", script, String(nativeBackendPid), nativeBackendStarted], {
        env: { ...process.env, GEEFOX_DESKTOP_SHUTDOWN_TOKEN: desktopShutdownToken },
        windowsHide: true, timeout: 8000,
      });
    } catch (error) {
      console.error("Windows sidecar cleanup:", error.message);
    }
  }
  const remaining = sidecars.filter(workerIsRunning);
  await Promise.allSettled(remaining.map(async (proc) => {
    if (process.platform === "win32") {
      const taskkill = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "taskkill.exe");
      await execFileAsync(taskkill, ["/PID", String(proc.pid), "/T", "/F"], { windowsHide: true, timeout: 4500 }).catch(() => {});
    }
    if (workerIsRunning(proc)) proc.kill();
  }));
  const deadline = Date.now() + 1500;
  while (remaining.some(workerIsRunning) && Date.now() < deadline) await sleep(80);
}

async function requestQuit() {
  if (quitInProgress) return;
  quitRequested = true;
  if (dataMigrationRunning) return;
  quitInProgress = true;
  sidecarsClosing = true;
  if (readinessTimer) clearTimeout(readinessTimer);
  readinessTimer = null;
  mainWindow?.hide();
  try {
    await Promise.allSettled([
      isDesktopBackendAlive().then((alive) => alive
        ? fetch(`${localOrigin(backendPort)}/desktop/shutdown`, {
            method: "POST", headers: { "X-Geefox-Desktop-Shutdown": desktopShutdownToken },
            redirect: "error", signal: AbortSignal.timeout(1000),
          }) : null),
      shutdownOwnedAgent(800),
    ]);
    const deadline = Date.now() + 4500;
    while ((sidecars.some(workerIsRunning) || isProcessRunning(nativeBackendPid)) && Date.now() < deadline) await sleep(120);
    if (sidecars.length || nativeBootStatusPath || lastPythonEnv) await stopRemainingWorkers();
  } finally {
    await sendHostCommand("CLOSE", 250);
    tray?.destroy();
    tray = null;
    quitReady = true;
    app.quit();
  }
}

function readBootStatus(filename) {
  try {
    const [stage, pidText, portText] = fs.readFileSync(filename, "utf8").trim().split("|");
    const pid = Number(pidText);
    if (!BACKEND_BOOT_STAGES.has(stage)) return null;
    return { stage, pid, port: preferredPort(portText, 0) };
  } catch {
    return null;
  }
}

function readBackendBootStage() {
  const state = readBootStatus(bootStatusPath);
  return state?.pid && !isProcessRunning(state.pid) ? { ...state, stage: "failed" } : state;
}

function readAgentPort() {
  const state = readBootStatus(agentStatusPath);
  return state?.stage === "listening" && state.pid && state.pid === agentProcess?.pid ? state.port : 0;
}

async function shutdownOwnedAgent(timeoutMs) {
  const port = readAgentPort();
  if (!port) return null;
  const challenge = randomUUID().replaceAll("-", "");
  const proof = createHmac("sha256", agentShutdownToken).update(`geefox-desktop-agent:${challenge}`).digest("hex");
  const health = await fetch(`${localOrigin(port)}/__desktop__/health`, {
    headers: { "X-Geefox-Agent-Challenge": challenge }, redirect: "error", signal: AbortSignal.timeout(timeoutMs),
  });
  if (!health.ok || (await health.json()).proof !== proof) return null;
  return fetch(`${localOrigin(port)}/__desktop__/shutdown`, {
    method: "POST", headers: { "X-Geefox-Agent-Shutdown": agentShutdownToken },
    redirect: "error", signal: AbortSignal.timeout(timeoutMs),
  });
}

function writeBackendBootStage(stage, pid = 0) {
  try {
    fs.writeFileSync(bootStatusPath, `${stage}|${pid}`, "utf8");
  } catch {
    // Startup can still proceed and use the backend health check.
  }
}

async function isNativeBackendPending() {
  if (!nativeBootStatusPath || backendSource === "electron") return false;
  const status = readBackendBootStage();
  if (status?.stage === "failed") return false;
  if (status?.pid) return true;
  // The native worker can still be inside Process.Start before Python reports its PID.
  return isProcessRunning(HOST_PID) || Date.now() - bootStartedAt < 20000;
}

function startAgentSidecarOnce() {
  if (agentProcess || !backendReady || !lastPythonEnv || sidecarsClosing) return;
  const { pythonBin, userDataDir, baseEnv } = lastPythonEnv;
  try {
    fs.rmSync(agentStatusPath, { force: true });
    const agentLogFd = openSidecarLogFd("agent.log");
    const agentProc = spawn(
      pythonBin,
      ["-X", "utf8", "-B", "-m", "backend.agent_server", "--port", String(agentPreferredPort), "--actuator-url", localOrigin(backendPort)],
      {
        cwd: userDataDir,
        env: { ...baseEnv, GEEFOX_DESKTOP_AGENT_SHUTDOWN_TOKEN: agentShutdownToken, GEEFOX_AGENT_BOOT_STATUS: agentStatusPath,
          GEEFOX_DESKTOP_OWNER_PID: String(process.pid) },
        stdio: agentLogFd !== null ? ["ignore", agentLogFd, agentLogFd] : "ignore",
        windowsHide: true,
      },
    );
    if (agentLogFd !== null) {
      try {
        fs.closeSync(agentLogFd);
      } catch {
        /* ignore */
      }
    }
    agentProcess = agentProc;
    agentActuatorPort = backendPort;
    const onAgentExit = () => {
      if (agentProcess !== agentProc) return;
      agentProcess = null;
      agentActuatorPort = 0;
      const index = sidecars.indexOf(agentProc);
      if (index >= 0) sidecars.splice(index, 1);
    };
    agentProc.once("error", onAgentExit);
    agentProc.once("exit", onAgentExit);
    sidecars.push(agentProc);
  } catch { /* The readiness poll will retry Agent startup. */ }
}

function scheduleReadinessPoll(delayMs = 200) {
  if (sidecarsClosing) return;
  if (readinessTimer) clearTimeout(readinessTimer);
  readinessTimer = setTimeout(async () => {
    const alive = await isDesktopBackendAlive();
    if (sidecarsClosing) return;
    if (!alive && !backendProcess && !backendStarting && Date.now() >= backendRetryAfter) {
      await startBackendSidecars();
    }
    if (alive) {
      backendFailures = 0;
      if (agentProcess && agentActuatorPort !== backendPort) agentProcess.kill();
      if (!hasInstantHost || handoffCompleted) startAgentSidecarOnce();
    }
    scheduleReadinessPoll(alive ? 5000 : 600);
  }, delayMs);
}

function openSidecarLogFd(filename) {
  try {
    const dir = app.getPath("userData");
    fs.mkdirSync(dir, { recursive: true });
    const logPath = path.join(dir, filename);
    const fd = fs.openSync(logPath, "a");
    fs.writeSync(fd, `\n--- [${new Date().toISOString()}] starting ${filename} ---\n`);
    return fd;
  } catch {
    return null;
  }
}

async function startBackendSidecars() {
  if (backendStarting || backendProcess || sidecarsClosing || Date.now() < backendRetryAfter) return;
  backendStarting = true;
  try {
    await startBackendSidecar();
  } catch {
    markBackendFailed();
  } finally {
    backendStarting = false;
    scheduleReadinessPoll(200);
  }
}

function markBackendFailed() {
  backendReady = false;
  backendRetryAfter = Date.now() + 800 * 2 ** Math.min(backendFailures++, 4);
  writeBackendBootStage("failed");
}

async function startBackendSidecar() {
  const pythonBin = resolvePythonBin();
  const backendDir = resolveUnpackedBackendDir();
  const backendParent = path.dirname(backendDir);
  const pyPath = [
    backendParent,
    path.join(resourcesRoot, "python_src"),
    path.join(repoRoot, "geefox-actuator", "src"),
    path.join(repoRoot, "geefox-agent", "src"),
    process.env.PYTHONPATH || "",
  ]
    .filter((p) => p && fs.existsSync(p))
    .join(path.delimiter);

  const userDataDir = resolveDesktopDataDirectory();
  fs.mkdirSync(userDataDir, { recursive: true });
  const serverScript = path.join(backendDir, "server.py");
  const baseEnv = {
    ...process.env,
    PYTHONPATH: pyPath,
    PYTHONIOENCODING: "utf-8",
    PYTHONUTF8: "1",
  };
  lastPythonEnv = { pythonBin, userDataDir, baseEnv };

  if (await isDesktopBackendAlive() || sidecarsClosing) return;

  if (await isNativeBackendPending()) {
    backendSource = "native";
    return;
  }
  if (sidecarsClosing) return;
  backendSource = "electron";
  writeBackendBootStage("starting");
  const backendLogFd = openSidecarLogFd("backend.log");
  const backendProc = spawn(
    pythonBin,
    ["-X", "utf8", "-B", serverScript, "--port", String(backendPreferredPort), "--data-dir", userDataDir],
    {
      cwd: backendParent,
      env: { ...baseEnv, GEEFOX_BACKEND_BOOT_STATUS: bootStatusPath, GEEFOX_DESKTOP_SHUTDOWN_TOKEN: desktopShutdownToken,
        GEEFOX_DESKTOP_OWNER_PID: String(process.pid) },
      stdio: backendLogFd !== null ? ["ignore", backendLogFd, backendLogFd] : "ignore",
      windowsHide: true,
    },
  );
  if (backendLogFd !== null) {
    try {
      fs.closeSync(backendLogFd);
    } catch {
      /* ignore */
    }
  }
  backendProcess = backendProc;
  const onBackendExit = () => {
    if (backendProcess !== backendProc) return;
    backendProcess = null;
    const index = sidecars.indexOf(backendProc);
    if (index >= 0) sidecars.splice(index, 1);
    if (!sidecarsClosing) {
      markBackendFailed();
      scheduleReadinessPoll(backendRetryAfter - Date.now());
    }
  };
  backendProc.once("error", onBackendExit);
  backendProc.once("exit", onBackendExit);
  sidecars.push(backendProc);
}

const SAFE_REQUEST_HEADERS = new Set([
  "accept",
  "accept-language",
  "authorization",
  "cache-control",
  "content-type",
  "last-event-id",
  "pragma",
]);

const STRIPPED_RESPONSE_HEADERS = new Set([
  "connection",
  "content-encoding",
  "content-length",
  "keep-alive",
  "transfer-encoding",
]);

function buildForwardHeaders(reqHeaders) {
  const out = {};
  reqHeaders.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (SAFE_REQUEST_HEADERS.has(lower) || lower.startsWith("x-")) {
      out[key] = value;
    }
  });
  return out;
}

function buildCleanResponseHeaders(respHeaders) {
  const out = new Headers();
  respHeaders.forEach((value, key) => {
    if (!STRIPPED_RESPONSE_HEADERS.has(key.toLowerCase())) {
      out.append(key, value);
    }
  });
  return out;
}

function registerGeefoxProtocol() {
  const distDir = path.join(__dirname, "dist-web");

  // Pre-load built web assets into RAM (~2.4 MB) so first-frame and chunk loads have zero disk I/O latency
  const ramAssets = new Map();
  const preloadDir = (relPrefix) => {
    const absDir = relPrefix ? path.join(distDir, relPrefix) : distDir;
    try {
      if (!fs.existsSync(absDir)) return;
      for (const entry of fs.readdirSync(absDir, { withFileTypes: true })) {
        if (!entry.isFile()) continue;
        const key = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;
        const buf = fs.readFileSync(path.join(absDir, entry.name));
        const ext = path.extname(entry.name).toLowerCase();
        ramAssets.set(key, {
          bytes: new Uint8Array(buf),
          contentType: MIME_TYPES[ext] || "application/octet-stream",
        });
      }
    } catch {
      /* ignore */
    }
  };
  preloadDir("");
  preloadDir("assets");

  protocol.handle("geefox", async (request) => {
    const u = new URL(request.url);
    if (u.hostname !== "app") return new Response("Not found", { status: 404 });
    const reqPath = u.pathname || "/";
    if (reqPath === "/__win__/theme" && request.method === "POST") {
      const theme = u.searchParams.get("value");
      if (theme !== "dark" && theme !== "light" && theme !== "system") return new Response(null, { status: 400 });
      try {
        fs.writeFileSync(path.join(app.getPath("userData"), "window-theme.txt"), theme, "utf8");
        return new Response(null, { status: 204 });
      } catch {
        return new Response(null, { status: 503 });
      }
    }

    if (reqPath === "/__boot__/start-backend") {
      void startBackendSidecars();
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    }

    if (reqPath === "/__boot__/backend-status") {
      const stage = backendReady ? "ready" : (readBackendBootStage()?.stage ?? "waiting");
      return Response.json({ stage }, { headers: { "Cache-Control": "no-store" } });
    }

    if (reqPath === "/__boot__/progress") {
      const pct = Number(u.searchParams.get("pct") || 80);
      const text = (u.searchParams.get("text") || "正在启动 Core").replace(/[\r\n]/g, " ").slice(0, 200);
      void sendHostCommand(`PROGRESS:${Math.round(pct)}|${text}`, 250);
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    }

    if (reqPath === "/__boot__/handoff-ready") {
      handoffPainted = true;
      tryTriggerSeamlessHandoff();
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    }

    if (reqPath.startsWith("/api/") || reqPath.startsWith("/desktop/") || reqPath.startsWith("/artifacts/")) {
      if (dataMigrationRunning) {
        return Response.json({ detail: "正在迁移数据，请稍候。" }, { status: 503 });
      }
      const isBootstrapGet = reqPath.endsWith("/desktop/bootstrap") && request.method === "GET";
      const isHealthGet = (reqPath === "/api/actuator/health" || reqPath === "/api/agent/health") && request.method === "GET";

      // Fast <1ms short-circuit while Python sidecar is still cold-starting (avoids Windows loopback ECONNREFUSED stalls)
      if (!backendReady) {
        if (isBootstrapGet) {
          return new Response(readCachedBootstrapJson(), {
            status: 200,
            headers: {
              "Content-Type": "application/json; charset=utf-8",
              "X-Geefox-Source": "cache",
            },
          });
        }
        if (isHealthGet) {
          return new Response(JSON.stringify({ status: "booting" }), {
            status: 503,
            headers: { "Content-Type": "application/json; charset=utf-8" },
          });
        }
        // For interactive user actions, double-check once in case backend just finished starting
        const aliveNow = await isDesktopBackendAlive();
        if (!aliveNow) {
          return new Response(JSON.stringify({ status: "booting", detail: "GeeFox 后台服务正在启动中，请稍候重试。" }), {
            status: 503,
            headers: { "Content-Type": "application/json; charset=utf-8" },
          });
        }
      }

      try {
        const target = `${localOrigin(backendPort)}${reqPath}${u.search || ""}`;
        const init = {
          method: request.method,
          headers: buildForwardHeaders(request.headers),
        };
        if (isHealthGet) {
          init.signal = AbortSignal.timeout(2500);
        } else if (isBootstrapGet) {
          init.signal = AbortSignal.timeout(3000);
        }
        if (request.method !== "GET" && request.method !== "HEAD") {
          const buf = await request.arrayBuffer();
          if (buf.byteLength > 0) {
            init.body = Buffer.from(buf);
          }
        }
        const resp = await fetch(target, init);
        if (resp.ok) backendReady = true;
        if (resp.ok && isBootstrapGet) {
          const text = await resp.text();
          writeCachedBootstrapJson(text);
          return new Response(text, {
            status: 200,
            headers: {
              "Content-Type": "application/json; charset=utf-8",
              "X-Geefox-Source": "live",
            },
          });
        }
        return new Response(resp.body, {
          status: resp.status,
          statusText: resp.statusText,
          headers: buildCleanResponseHeaders(resp.headers),
        });
      } catch (err) {
        const stillUp = await isTcpPortOpen(backendPort, "127.0.0.1", 120);
        if (!stillUp) backendReady = false;
        if (isBootstrapGet) {
          return new Response(readCachedBootstrapJson(), {
            status: 200,
            headers: {
              "Content-Type": "application/json; charset=utf-8",
              "X-Geefox-Source": "cache",
            },
          });
        }
        return new Response(
          JSON.stringify({ status: "unavailable", detail: err instanceof Error ? err.message : "Backend request failed" }),
          {
            status: 503,
            headers: { "Content-Type": "application/json; charset=utf-8" },
          },
        );
      }
    }

    const relPath = reqPath === "/" ? "index.html" : reqPath.replace(/^\/+/, "");
    const cachedRam = ramAssets.get(relPath);
    if (cachedRam) {
      return new Response(cachedRam.bytes, {
        status: 200,
        headers: {
          "Content-Type": cachedRam.contentType,
          "Content-Length": String(cachedRam.bytes.byteLength),
          "Cache-Control": "no-cache",
        },
      });
    }

    const filePath = path.resolve(distDir, relPath);
    const relative = path.relative(distDir, filePath);
    if (!relative || relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
      return new Response("Not found", { status: 404 });
    }
    try {
      if (!fs.statSync(filePath).isFile()) return new Response("Not found", { status: 404 });
      const ext = path.extname(filePath).toLowerCase();
      const data = fs.readFileSync(filePath);
      return new Response(new Uint8Array(data), {
        status: 200,
        headers: {
          "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
          "Content-Length": String(data.length),
          "Cache-Control": "no-cache",
        },
      });
    } catch {
      return new Response("Not found", { status: 404 });
    }
  });
}

function setupWindowIpc() {
  ipcMain.on("geefox:window-minimize", (event) => {
    BrowserWindow.fromWebContents(event.sender)?.minimize();
  });
  ipcMain.on("geefox:window-toggle-maximize", (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (!win) return;
    if (win.isMaximized()) win.unmaximize();
    else win.maximize();
  });
  ipcMain.on("geefox:window-close", (event) => {
    BrowserWindow.fromWebContents(event.sender)?.close();
  });
  const isDesktopMainFrame = (event) => {
    if (event.sender !== mainWindow?.webContents || event.senderFrame !== event.sender.mainFrame) return false;
    const url = new URL(event.senderFrame.url);
    return isDev ? url.origin === new URL(UI_DEV_URL).origin : url.protocol === "geefox:" && url.hostname === "app";
  };
  ipcMain.on("geefox:backend-port", (event) => {
    event.returnValue = isDesktopMainFrame(event) && backendReady ? backendPort : 0;
  });
  ipcMain.on("geefox:close-behavior", (event, behavior) => {
    if (!isDesktopMainFrame(event) || (behavior !== "minimize" && behavior !== "quit")) return;
    if (closeBehavior === behavior) return;
    closeBehavior = behavior;
    try {
      fs.writeFileSync(closeBehaviorPath, behavior, "utf8");
    } catch (error) {
      console.error("Could not persist the window close behavior:", error.message);
    }
  });
  ipcMain.handle("geefox:choose-data-directory", async (event) => {
    if (!isDesktopMainFrame(event) || dataMigrationRunning) return { error: "当前无法选择数据目录。" };
    selectedDataDirectory = null;
    try {
      const choice = await dialog.showOpenDialog(mainWindow, {
        title: "选择新的数据目录", properties: ["openDirectory", "createDirectory"],
      });
      if (choice.canceled || !choice.filePaths[0]) return null;
      selectedDataDirectory = { target: choice.filePaths[0], id: randomUUID() };
      return { id: selectedDataDirectory.id };
    } catch (error) {
      return { error: error.message };
    }
  });
  ipcMain.handle("geefox:check-data-directory", async (event, id) => {
    const selection = selectedDataDirectory;
    if (!isDesktopMainFrame(event) || dataMigrationRunning || !selection || selection.id !== id) {
      return { error: "请重新选择迁移目录。" };
    }
    try {
      const checked = await dataMigrationCommand("check", selection.target);
      if (selection !== selectedDataDirectory) return { error: "迁移目录已变化，请重新选择。" };
      selectedDataDirectory = { id, ...checked };
      return selectedDataDirectory;
    } catch (error) {
      return { error: error.message };
    }
  });
  ipcMain.handle("geefox:migrate-data-directory", async (event, id) => {
    if (!isDesktopMainFrame(event) || dataMigrationRunning || !selectedDataDirectory?.source || selectedDataDirectory.id !== id) {
      return { error: "请重新选择并确认迁移目录。" };
    }
    const selection = selectedDataDirectory;
    dataMigrationRunning = true;
    sidecarsClosing = true;
    if (readinessTimer) {
      clearTimeout(readinessTimer);
      readinessTimer = null;
    }
    try {
      await dataMigrationCommand("check", selection.target);
      await stopSidecarsForDataMigration(selection.source);
      const result = await dataMigrationCommand("move", selection.target, selection.source);
      selectedDataDirectory = null;
      await fs.promises.rm(getBootstrapCachePath(), { force: true }).catch(() => {});
      return result;
    } catch (error) {
      return { error: error.message };
    } finally {
      backendSource = "electron";
      backendReady = false;
      backendRetryAfter = 0;
      sidecarsClosing = false;
      dataMigrationRunning = false;
      if (quitRequested) void requestQuit();
      else if (backendStarting || backendProcess) scheduleReadinessPoll(0);
      else await startBackendSidecars();
    }
  });
}

function createInstantMainWindow() {
  windowReadyToShow = false;
  handoffPainted = false;
  handoffCompleted = false;

  mainWindow = new BrowserWindow({
    title: "GeeFox Desktop",
    icon: windowIconPath,
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    frame: false,
    show: false,
    backgroundColor: "#f3f5fa",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
      contextIsolation: true,
      spellcheck: false,
      v8CacheOptions: "code",
      backgroundThrottling: false,
      paintWhenInitiallyHidden: true,
    },
  });

  mainWindow.once("ready-to-show", () => {
    windowReadyToShow = true;
    tryTriggerSeamlessHandoff();
    if (hasInstantHost) {
      setTimeout(() => {
        if (!handoffCompleted) void performSeamlessHostHandoff();
      }, 2500);
    }
  });

  setTimeout(() => {
    if (!handoffCompleted) void performSeamlessHostHandoff();
  }, 18000);

  mainWindow.on("close", (event) => {
    if (quitReady) return;
    event.preventDefault();
    if (dataMigrationRunning || quitInProgress) return;
    if (closeBehavior === "quit") void requestQuit();
    else if (tray) mainWindow.hide();
    else mainWindow.minimize();
  });
  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  const devOrigin = isDev ? new URL(UI_DEV_URL).origin : null;
  const openWebLink = (url) => {
    if (url.protocol === "https:" || url.protocol === "http:") void shell.openExternal(url.href).catch(() => {});
  };
  mainWindow.webContents.on("will-navigate", (event, rawUrl) => {
    const url = new URL(event.url ?? rawUrl);
    if ((url.protocol === "geefox:" && url.hostname === "app" && ["/", "/index.html"].includes(url.pathname))
      || (devOrigin !== null && url.origin === devOrigin)) return;
    event.preventDefault();
    openWebLink(url);
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    const target = new URL(url);
    const command = target.protocol === "geefox:" && target.hostname === "app" ? target.pathname : "";
    if (command === "/__win__/minimize") {
      mainWindow?.minimize();
      return { action: "deny" };
    }
    if (command === "/__win__/toggle-maximize") {
      if (mainWindow?.isMaximized()) mainWindow.unmaximize();
      else mainWindow?.maximize();
      return { action: "deny" };
    }
    if (command === "/__win__/close") {
      mainWindow?.close();
      return { action: "deny" };
    }
    openWebLink(target);
    return { action: "deny" };
  });

  const params = new URLSearchParams();
  if (hasInstantHost) params.set("handoff", "1");
  const query = `?${params}`;
  const targetUrl = isDev ? `${UI_DEV_URL}${query}` : `geefox://app/index.html${query}`;
  void mainWindow.loadURL(targetUrl);
}

const gotSingleLock = app.requestSingleInstanceLock();
if (nativeBootStatusPath) {
  try {
    fs.writeFileSync(ownerStatusPath + ".tmp", String(process.pid), "ascii");
    fs.renameSync(ownerStatusPath + ".tmp", ownerStatusPath);
  } catch (error) {
    console.error("Could not transfer sidecar ownership:", error.message);
  }
}
if (!gotSingleLock) {
  if (hasInstantHost) void requestQuit();
  else app.quit();
} else {
  if (hasInstantHost) {
    void sendHostCommand("PROGRESS:55|正在初始化 Core", 300);
  }

  app.on("second-instance", showMainWindow);

  app.whenReady().then(() => {
    void sendHostCommand("PROGRESS:64|正在加载工作台", 300);
    setupWindowIpc();
    registerGeefoxProtocol();
    setupSystemTray();
    createInstantMainWindow();

    // Check / adopt pre-warmed backend (or start if running standalone)
    setTimeout(() => {
      void startBackendSidecars();
    }, isDev ? 100 : hasInstantHost ? 500 : 14000);

    app.on("activate", () => {
      if (quitInProgress) return;
      if (mainWindow) showMainWindow();
      else {
        sidecarsClosing = false;
        createInstantMainWindow();
        void startBackendSidecars();
      }
    });
  });
}

app.on("before-quit", (event) => {
  if (!gotSingleLock || quitReady) return;
  event.preventDefault();
  void requestQuit();
});

app.on("window-all-closed", () => {
  if (!quitReady && process.platform !== "darwin") void requestQuit();
});

app.on("will-quit", () => {
  if (!gotSingleLock || !/^boot-stage-(?:[0-9a-f]{32}|\d+)\.txt$/i.test(path.basename(bootStatusPath))) return;
  if (path.resolve(path.dirname(bootStatusPath)).toLowerCase() !== path.resolve(app.getPath("userData")).toLowerCase()) return;
  try {
    fs.rmSync(bootStatusPath, { force: true });
    fs.rmSync(agentStatusPath, { force: true });
    fs.rmSync(ownerStatusPath, { force: true });
    fs.rmSync(ownerStatusPath + ".tmp", { force: true });
  } catch {
    /* A shutdown-stage update can briefly hold the file open on Windows. */
  }
});

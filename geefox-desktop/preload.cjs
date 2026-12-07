const { contextBridge, ipcRenderer } = require("electron");

let latestShutdownProgress = null;
const shutdownListeners = new Set();

ipcRenderer.on("geefox:shutdown-progress", (_event, payload) => {
  latestShutdownProgress = payload;
  for (const listener of shutdownListeners) {
    listener(payload);
  }
});

contextBridge.exposeInMainWorld("geefoxDesktop", {
  isElectron: true,
  platform: process.platform,
  getBackendPort: () => ipcRenderer.sendSync("geefox:backend-port"),
  getSystemLocale: () => ipcRenderer.sendSync("geefox:system-locale"),
  setCloseBehavior: (behavior) => ipcRenderer.send("geefox:close-behavior", behavior),
  setGpuAcceleration: (enabled) => ipcRenderer.send("geefox:gpu-acceleration", enabled),
  setLanguage: (lang) => ipcRenderer.send("geefox:language", lang),
  setLaunchOnStartup: (enabled) => ipcRenderer.invoke("geefox:set-launch-on-startup", enabled),
  notifySplashPainted: () => ipcRenderer.send("geefox:splash-painted"),
  notifyShutdownPainted: () => ipcRenderer.send("geefox:shutdown-painted"),
  onShutdownProgress: (listener) => {
    if (typeof listener !== "function") return () => {};
    shutdownListeners.add(listener);
    if (latestShutdownProgress) listener(latestShutdownProgress);
    return () => {
      shutdownListeners.delete(listener);
    };
  },
  minimize: () => ipcRenderer.send("geefox:window-minimize"),
  toggleMaximize: () => ipcRenderer.send("geefox:window-toggle-maximize"),
  close: () => ipcRenderer.send("geefox:window-close"),
  chooseDataDirectory: () => ipcRenderer.invoke("geefox:choose-data-directory"),
  checkDataDirectory: (id) => ipcRenderer.invoke("geefox:check-data-directory", id),
  migrateDataDirectory: (id) => ipcRenderer.invoke("geefox:migrate-data-directory", id),
  chooseBrowserExecutable: (defaultPath) => ipcRenderer.invoke("geefox:choose-browser-executable", defaultPath),
  chooseBrowserProfileDirectory: (defaultPath) => ipcRenderer.invoke("geefox:choose-browser-profile-dir", defaultPath),
  openExternalUrl: (url) => ipcRenderer.invoke("geefox:open-external-url", url),
  getUpdateRuntime: () => ipcRenderer.invoke("geefox:get-update-runtime"),
  installUpdate: (payload) => ipcRenderer.invoke("geefox:install-update", payload),
  revealFile: (filePath) => ipcRenderer.invoke("geefox:reveal-file", filePath),
  openExtensionFolder: () => ipcRenderer.invoke("geefox:open-extension-folder"),
});

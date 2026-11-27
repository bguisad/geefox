const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("geefoxDesktop", {
  isElectron: true,
  platform: process.platform,
  getBackendPort: () => ipcRenderer.sendSync("geefox:backend-port"),
  setCloseBehavior: (behavior) => ipcRenderer.send("geefox:close-behavior", behavior),
  setGpuAcceleration: (enabled) => ipcRenderer.send("geefox:gpu-acceleration", enabled),
  notifySplashPainted: () => ipcRenderer.send("geefox:splash-painted"),
  minimize: () => ipcRenderer.send("geefox:window-minimize"),
  toggleMaximize: () => ipcRenderer.send("geefox:window-toggle-maximize"),
  close: () => ipcRenderer.send("geefox:window-close"),
  chooseDataDirectory: () => ipcRenderer.invoke("geefox:choose-data-directory"),
  checkDataDirectory: (id) => ipcRenderer.invoke("geefox:check-data-directory", id),
  migrateDataDirectory: (id) => ipcRenderer.invoke("geefox:migrate-data-directory", id),
  chooseBrowserExecutable: (defaultPath) => ipcRenderer.invoke("geefox:choose-browser-executable", defaultPath),
  chooseBrowserProfileDirectory: (defaultPath) => ipcRenderer.invoke("geefox:choose-browser-profile-dir", defaultPath),
  openExternalUrl: (url) => ipcRenderer.invoke("geefox:open-external-url", url),
});

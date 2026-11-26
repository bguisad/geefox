const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("geefoxDesktop", {
  isElectron: true,
  platform: process.platform,
  getBackendPort: () => ipcRenderer.sendSync("geefox:backend-port"),
  setCloseBehavior: (behavior) => ipcRenderer.send("geefox:close-behavior", behavior),
  minimize: () => ipcRenderer.send("geefox:window-minimize"),
  toggleMaximize: () => ipcRenderer.send("geefox:window-toggle-maximize"),
  close: () => ipcRenderer.send("geefox:window-close"),
  chooseDataDirectory: () => ipcRenderer.invoke("geefox:choose-data-directory"),
  checkDataDirectory: (id) => ipcRenderer.invoke("geefox:check-data-directory", id),
  migrateDataDirectory: (id) => ipcRenderer.invoke("geefox:migrate-data-directory", id),
});

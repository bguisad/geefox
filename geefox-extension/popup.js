const pillEl = document.getElementById("gf-pill");
const subtitleEl = document.getElementById("gf-subtitle");
const channelEl = document.getElementById("gf-channel");
const tabsEl = document.getElementById("gf-tabs");
const authRowEl = document.getElementById("gf-auth-row");
const authTitleEl = document.getElementById("gf-auth-title");
const btnAuth = document.getElementById("btn-auth");
const btnAction = document.getElementById("btn-action");

let currentState = null;

function render(state) {
  currentState = state;
  if (!state) return;

  const browserLabel = state.browserName === "edge" ? "Edge 真实环境" : "Chrome 真实环境";
  subtitleEl.textContent = browserLabel;

  if (state.managedTabCount > 0) {
    pillEl.textContent = "运行中";
    pillEl.setAttribute("data-state", "running");
  } else if (state.connected) {
    pillEl.textContent = "已连接";
    pillEl.setAttribute("data-state", "connected");
  } else {
    pillEl.textContent = state.paired ? "未连接" : "未配对";
    pillEl.setAttribute("data-state", "offline");
  }

  if (state.connected) {
    channelEl.textContent = `127.0.0.1:${state.port}`;
  } else if (state.paired && state.port) {
    channelEl.textContent = `等待桌面端 (${state.port})`;
  } else {
    channelEl.textContent = "等待 GeeFox 一键配对";
  }

  tabsEl.textContent = `${state.managedTabCount || 0} 个`;

  if (state.authorizedTabId !== null) {
    authRowEl.hidden = false;
    authTitleEl.textContent = state.authorizedTabTitle || `#${state.authorizedTabId}`;
  } else {
    authRowEl.hidden = true;
  }

  const isCurrentAuth = state.authorizedTabId !== null && state.authorizedTabId === state.currentTabId;
  const canAuthCurrent = Boolean(state.currentTabId) && /^https?:|^about:blank/i.test(state.currentTabUrl || "");
  btnAuth.disabled = !canAuthCurrent && !isCurrentAuth;
  btnAuth.textContent = isCurrentAuth ? "取消授权当前标签页" : "授权接管当前标签页";

  if (state.managedTabCount > 0) {
    btnAction.className = "gf-btn gf-btn-danger";
    btnAction.textContent = "停止 GeeFox 控制";
    btnAction.disabled = false;
  } else {
    btnAction.className = "gf-btn gf-btn-primary";
    btnAction.textContent = state.connected ? "刷新连接状态" : "尝试重连桌面端";
    btnAction.disabled = !state.paired;
  }
}

function refresh() {
  chrome.runtime.sendMessage({ type: "popup.get_state" }, (state) => {
    if (!chrome.runtime.lastError && state) {
      render(state);
    }
  });
}

btnAuth.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "popup.toggle_authorize_current_tab" }, () => {
    refresh();
  });
});

btnAction.addEventListener("click", () => {
  if (currentState?.managedTabCount > 0) {
    chrome.runtime.sendMessage({ type: "popup.stop_control" }, () => {
      refresh();
    });
  } else {
    chrome.runtime.sendMessage({ type: "popup.reconnect" }, () => {
      refresh();
    });
  }
});

refresh();
window.setInterval(refresh, 1500);

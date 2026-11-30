"""Desktop browser connection modes and persistent profile ownership."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4
import httpx
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

import geefox_actuator.browser.provider as core_provider_mod
import geefox_actuator.browser.session as core_session_mod
from geefox_actuator.browser.provider import BrowserProvider


LOCAL_BROWSER_KINDS = ("local-chrome", "local-edge")
logger = logging.getLogger(__name__)


def runtime_connection_mode(kind: str, mode: str) -> str:
    if kind == "cloakbrowser":
        return "launch"
    if mode == "connect" and kind in LOCAL_BROWSER_KINDS:
        return "local-cdp"
    return mode


def _candidate_paths(kind: str) -> list[Path]:
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
    prog = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    prog86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))

    if kind == "local-chrome":
        if sys.platform == "win32":
            return [
                prog / "Google" / "Chrome" / "Application" / "chrome.exe",
                prog86 / "Google" / "Chrome" / "Application" / "chrome.exe",
                local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
        if sys.platform == "darwin":
            return [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
        return [
            Path(p)
            for p in (
                shutil.which("google-chrome"),
                shutil.which("google-chrome-stable"),
            )
            if p
        ]

    if kind == "local-edge":
        if sys.platform == "win32":
            return [
                prog86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                prog / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                local_app / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        if sys.platform == "darwin":
            return [Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
        return [Path(p) for p in (shutil.which("microsoft-edge"), shutil.which("microsoft-edge-stable")) if p]

    if kind == "cloakbrowser":
        env_bin = os.environ.get("GEEFOX_CLOAKBROWSER_PATH") or os.environ.get("CLOAKBROWSER_BINARY_PATH")
        paths: list[Path] = []
        if env_bin:
            paths.append(Path(env_bin))
        cloak_dirs = [
            home / ".cloakbrowser",
            home / ".cache" / "cloakbrowser",
            local_app / "cloakbrowser",
            home / ".geefox-desktop" / "browsers" / "cloakbrowser",
        ]
        cache_dir = os.environ.get("CLOAKBROWSER_CACHE_DIR")
        if cache_dir:
            cloak_dirs.insert(0, Path(cache_dir))
        exe_names = ("chrome.exe", "chromium.exe", "cloakbrowser.exe") if sys.platform == "win32" else ("chrome", "chromium", "cloakbrowser")
        if sys.platform == "darwin":
            exe_names += ("Chromium.app/Contents/MacOS/Chromium",)
        for base in cloak_dirs:
            for name in exe_names:
                paths.append(base / name)
            try:
                children = sorted(
                    (
                        child
                        for child in base.iterdir()
                        if child.is_dir()
                        and not child.name.startswith(".")
                        and ".partial-" not in child.name
                        and ".stale-" not in child.name
                    ),
                    key=lambda child: (tuple(int(part) for part in re.findall(r"\d+", child.name)), child.name),
                    reverse=True,
                )
                for child in children:
                    for name in exe_names:
                        paths.extend((child / name, child / "bin" / name))
            except OSError:
                continue
        return paths

    return []


def detect_executable_path(kind: str) -> str | None:
    for candidate in _candidate_paths(kind):
        if path := browser_executable_file(candidate):
            return path
    return None


def browser_executable_file(path: str | Path) -> str | None:
    try:
        candidate = Path(path).expanduser()
        if candidate.is_file():
            return str(candidate)
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def discover_local_browsers() -> dict[str, dict[str, Any]]:
    chrome_path = detect_executable_path("local-chrome")
    edge_path = detect_executable_path("local-edge")
    cloak_path = detect_executable_path("cloakbrowser")
    cloak_pkg = False
    try:
        import importlib.util

        cloak_pkg = importlib.util.find_spec("cloakbrowser") is not None
    except Exception:
        cloak_pkg = False

    return {
        "local-chrome": {
            "installed": chrome_path is not None,
            "executablePath": chrome_path,
            "channel": "chrome",
        },
        "local-edge": {
            "installed": edge_path is not None,
            "executablePath": edge_path,
            "channel": "msedge",
        },
        "cloakbrowser": {
            "installed": cloak_path is not None,
            "packageInstalled": cloak_pkg,
            "executablePath": cloak_path,
            "channel": None,
        },
    }


def _read_devtools_port_file(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return ""


class LocalBrowserExited(RuntimeError):
    def __init__(self) -> None:
        super().__init__("本地浏览器已退出。请检查浏览器路径，或确认资料目录未被其他浏览器占用。")


async def _wait_for_local_debug_endpoint(
    port_file: Path, previous: str, process: asyncio.subprocess.Process,
) -> str:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.returncode is not None:
            raise LocalBrowserExited()
        contents = _read_devtools_port_file(port_file)
        lines = contents.splitlines()
        if contents != previous and len(lines) >= 2:
            port, endpoint = lines[0].strip(), lines[1].strip()
            if (re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535
                    and re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", endpoint)):
                return f"ws://127.0.0.1:{port}{endpoint}"
        await asyncio.sleep(0.1)
    raise RuntimeError("本地浏览器未开放调试接口。请检查资料目录和浏览器调试设置。")


def _available_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def _wait_for_explicit_debug_endpoint(port: int, process: asyncio.subprocess.Process) -> str:
    deadline = time.monotonic() + 20
    async with httpx.AsyncClient(trust_env=False, timeout=1.0) as client:
        while time.monotonic() < deadline:
            if process.returncode is not None:
                raise LocalBrowserExited()
            try:
                resp = await client.get(f"http://127.0.0.1:{port}/json/version")
                if resp.is_success:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
                        return str(data["webSocketDebuggerUrl"])
            except (httpx.HTTPError, ValueError):
                pass
            await asyncio.sleep(0.1)
    raise RuntimeError("本地浏览器未开放调试接口。请检查资料目录和浏览器调试设置。")


async def _stop_managed_browser(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def _open_local_cdp(
    playwright: Playwright, directory: Path, options: dict[str, Any], *, explicit_port: bool,
) -> tuple[Browser, asyncio.subprocess.Process]:
    port = _available_local_port() if explicit_port else 0
    port_file = directory / "DevToolsActivePort"
    previous = "" if port else _read_devtools_port_file(port_file)
    arguments = [
        f"--user-data-dir={directory}",
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if sys.platform == "win32":
        # Electron-spawned Windows Chrome needs --no-sandbox (matching Playwright launch) so renderers initialize.
        arguments.append("--no-sandbox")
    if options["headless"]:
        arguments.append("--headless=new")
    if options.get("proxy"):
        arguments.append(f"--proxy-server={options['proxy']['server']}")
    process = await asyncio.create_subprocess_exec(
        options["executable_path"], *arguments, "about:blank",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        if port:
            endpoint = await _wait_for_explicit_debug_endpoint(port, process)
        else:
            endpoint = await _wait_for_local_debug_endpoint(port_file, previous, process)
        browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=15000)
        if not browser.contexts or process.returncode is not None:
            raise RuntimeError("刚启动的本地浏览器没有可用会话。")
        # Match the debug server to the process we own before allowing shutdown via CDP.
        session = await browser.new_browser_cdp_session()
        try:
            details = await asyncio.wait_for(session.send("SystemInfo.getProcessInfo"), 8)
        finally:
            await session.detach()
        if not any(item["type"] == "browser" and item["id"] == process.pid for item in details["processInfo"]):
            raise RuntimeError("调试接口与本次启动的浏览器进程不匹配。")
        return browser, process
    except BaseException:
        await _stop_managed_browser(process)
        raise


def _merge_storage_entries(current, before, after, key):
    current = {key(item): item for item in current}
    before = {key(item): item for item in before}
    after = {key(item): item for item in after}
    for item_key in before.keys() - after.keys():
        if current.get(item_key) == before[item_key]:
            current.pop(item_key, None)
    for item_key, item in after.items():
        if before.get(item_key) != item:
            current[item_key] = item
    return list(current.values())


def _merge_browser_storage(current: dict, before: dict, after: dict) -> dict:
    def cookie_key(cookie):
        return tuple(cookie.get(field) for field in ("name", "domain", "path", "partitionKey"))

    def by_origin(state):
        return {value["origin"]: value for value in state["origins"]}

    current_origins, before_origins, after_origins = map(by_origin, (current, before, after))
    for origin in before_origins.keys() | after_origins.keys():
        saved = current_origins.get(origin, {})
        old, new = before_origins.get(origin, {}), after_origins.get(origin, {})
        entry = {"origin": origin}
        for field in ("localStorage", "indexedDB"):
            entries = _merge_storage_entries(saved.get(field, []), old.get(field, []), new.get(field, []),
                                             lambda item: item["name"])
            if entries or field == "localStorage":
                entry[field] = entries
        if entry["localStorage"] or entry.get("indexedDB"):
            current_origins[origin] = entry
        else:
            current_origins.pop(origin, None)
    return {
        "cookies": _merge_storage_entries(current["cookies"], before["cookies"], after["cookies"], cookie_key),
        "origins": list(current_origins.values()),
    }


def _protect_browser_storage(contents: bytes, *, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        return contents  # The state file is created with owner-only permissions on POSIX.
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    process = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    process.argtypes = (ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob))
    process.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(contents)
    source = DataBlob(len(contents), ctypes.addressof(buffer))
    target = DataBlob()
    if not process(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


@dataclass
class _ProfileContext:
    playwright: Playwright
    context: BrowserContext
    options: dict[str, Any]
    cdp_browser: Browser | None = None
    cdp_process: asyncio.subprocess.Process | None = None
    references: int = 1
    closed: bool = False
    storage: dict | None = None

    def is_connected(self) -> bool:
        browser = self.cdp_browser or self.context.browser
        return (not self.closed and (self.cdp_process is None or self.cdp_process.returncode is None)
                and browser is not None and browser.is_connected())

    async def close(self) -> None:
        try:
            if self.cdp_process is None:
                if not self.closed:
                    await self.context.close()
                return

            if self.cdp_browser is not None and self.cdp_browser.is_connected():
                with suppress(Exception):
                    session = await self.cdp_browser.new_browser_cdp_session()
                    await asyncio.wait_for(session.send("Browser.close"), 2)
            try:
                await asyncio.wait_for(self.cdp_process.wait(), 2)
            except TimeoutError:
                await _stop_managed_browser(self.cdp_process)
        finally:
            await self.playwright.stop()


class DesktopBrowserPool:
    """Reuse browser processes while keeping one browser context per session."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._profiles: dict[str, _ProfileContext] = {}

    async def acquire(
        self, directory: Path, mode: str, launch_options: dict[str, Any], *, explicit_cdp_port: bool = False,
    ) -> _ProfileContext:
        key = os.path.normcase(str(directory))
        profile_options = {"mode": mode, "explicit_cdp_port": explicit_cdp_port, **launch_options}
        async with self._lock:
            existing = self._profiles.get(key)
            if existing and not existing.is_connected():
                self._profiles.pop(key)
                await existing.close()
                existing = None
            if existing:
                if existing.options != profile_options:
                    raise RuntimeError("此浏览器配置目录仍有会话在使用。关闭旧会话后再使用新的启动参数。")
                existing.references += 1
                return existing

            directory.mkdir(parents=True, exist_ok=True)
            playwright = await async_playwright().start()
            profile = None
            try:
                if mode == "local-cdp":
                    try:
                        browser, process = await _open_local_cdp(
                            playwright, directory, launch_options, explicit_port=explicit_cdp_port,
                        )
                    except LocalBrowserExited:
                        # Chromium can release a profile lock shortly after its previous process exits.
                        await asyncio.sleep(0.35)
                        browser, process = await _open_local_cdp(
                            playwright, directory, launch_options, explicit_port=explicit_cdp_port,
                        )
                    profile = _ProfileContext(playwright, browser.contexts[0], profile_options, browser, process)
                else:
                    context = await playwright.chromium.launch_persistent_context(
                        str(directory), **launch_options, timeout=20000,
                    )
                    profile = _ProfileContext(playwright, context, profile_options)
                storage_file = directory / "geefox-storage.dat"
                try:
                    profile.storage = json.loads(_protect_browser_storage(storage_file.read_bytes(), encrypt=False))
                    if not all(isinstance(profile.storage.get(key), list) for key in ("cookies", "origins")):
                        profile.storage = None
                except (OSError, ValueError, AttributeError):
                    profile.storage = None
                if profile.storage is None:
                    profile.storage = await profile.context.storage_state(indexed_db=True)
            except BaseException:
                if profile is not None:
                    await profile.close()
                else:
                    await playwright.stop()
                raise
            profile.context.on("close", lambda _: setattr(profile, "closed", True))
            self._profiles[key] = profile
            return profile

    async def persist_storage(self, directory: Path, profile: _ProfileContext, before: dict, after: dict) -> None:
        if before == after:
            return
        async with self._lock:
            if self._profiles.get(os.path.normcase(str(directory))) is not profile or profile.storage is None:
                return
            profile.storage = _merge_browser_storage(profile.storage, before, after)
            target = directory / "geefox-storage.dat"
            temporary = directory / f"geefox-storage-{uuid4().hex}.tmp"
            try:
                contents = json.dumps(profile.storage, ensure_ascii=False).encode("utf-8")
                protected = _protect_browser_storage(contents, encrypt=True)
                with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600), "wb") as file:
                    file.write(protected)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)

    async def release(self, directory: Path, profile: _ProfileContext) -> None:
        key = os.path.normcase(str(directory))
        async with self._lock:
            if self._profiles.get(key) is not profile:
                return
            profile.references -= 1
            if profile.references:
                return
            self._profiles.pop(key)
            await profile.close()


class DesktopChromiumProvider(BrowserProvider):
    """Connect to a CDP browser or launch exactly the configured local profile."""

    def __init__(
        self, *, mode: str, headless: bool, channel: str | None, executable_path: str | None,
        cdp_endpoint: str, user_data_dir: str, proxy_url: str, pool: DesktopBrowserPool,
    ) -> None:
        self.mode = mode
        self.headless = headless
        self.channel = channel
        self.executable_path = executable_path
        self.cdp_endpoint = cdp_endpoint
        self.user_data_dir = user_data_dir
        self.proxy_url = proxy_url
        self._pool = pool
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._profile: _ProfileContext | None = None
        self._directory: Path | None = None
        self._context: BrowserContext | None = None
        self._initial_storage: dict | None = None
        self._context_closed = False
        self._proxy_bridge: Any = None

    async def _resolve_runtime_playwright_proxy(self) -> dict[str, str] | None:
        raw = str(self.proxy_url or "").strip()
        if not raw:
            return None
        from geefox_actuator.browser.proxy import LocalProxyBridge, needs_local_socks_bridge, parse_proxy_url, proxy_spec_to_playwright_dict

        spec = parse_proxy_url(raw, name="运行环境代理")
        if needs_local_socks_bridge(spec):
            if self._proxy_bridge is None:
                self._proxy_bridge = LocalProxyBridge(spec)
                await self._proxy_bridge.start()
            return {"server": self._proxy_bridge.local_http_url}
        return proxy_spec_to_playwright_dict(spec)

    def can_reuse_for(self, provider: DesktopChromiumProvider) -> bool:
        fields = ("mode", "headless", "channel", "executable_path", "cdp_endpoint", "user_data_dir", "proxy_url")
        if any(getattr(self, field) != getattr(provider, field) for field in fields):
            return False
        if self._context_closed or (self._profile is not None and not self._profile.is_connected()):
            return False
        return self._browser is None or self._browser.is_connected()

    def _track_context(self, context: BrowserContext) -> BrowserContext:
        self._context = context
        self._context_closed = False
        context.on("close", lambda _: setattr(self, "_context_closed", True))
        return context

    def validate(self) -> None:
        if self.mode == "connect":
            parsed = urlsplit(self.cdp_endpoint)
            if parsed.scheme not in ("http", "https", "ws", "wss") or not parsed.hostname:
                raise ValueError("请输入有效的 HTTP 或 WebSocket CDP 地址。")
        elif self.mode in ("launch", "local-cdp"):
            if not self.user_data_dir:
                raise ValueError("请为启动模式配置独立的浏览器数据目录。")
            if self.executable_path and not browser_executable_file(self.executable_path):
                raise ValueError("浏览器可执行文件不存在，请检查路径。")
            if not self.executable_path and (self.mode == "local-cdp" or not self.channel):
                raise ValueError("找不到配置的浏览器，请选择已安装的可执行文件。")
        else:
            raise ValueError("浏览器连接方式无效。")

    async def start(self) -> Browser:
        if self.mode != "connect":
            raise RuntimeError("本地启动模式通过持久化浏览器上下文创建标签页。")
        if self._browser and self._browser.is_connected():
            return self._browser
        self.validate()
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None
        playwright = await async_playwright().start()
        try:
            self._browser = await playwright.chromium.connect_over_cdp(self.cdp_endpoint, timeout=10000)
            if not self._browser.contexts:
                raise RuntimeError("目标浏览器没有可用的默认上下文。")
        except Exception as exc:
            await playwright.stop()
            self._browser = None
            raise RuntimeError(f"CDP 连接失败：{str(exc).splitlines()[0]}") from exc
        except BaseException:
            await playwright.stop()
            self._browser = None
            raise
        self._playwright = playwright
        return self._browser

    async def new_context(self, **context_kwargs: Any) -> BrowserContext:
        if self._context is not None:
            return self._context
        has_proxy_kwarg = "proxy" in context_kwargs
        explicit_proxy = context_kwargs.pop("proxy", None)
        if explicit_proxy is not None:
            context_kwargs["proxy"] = explicit_proxy
        elif not has_proxy_kwarg and self.proxy_url:
            rt_proxy = await self._resolve_runtime_playwright_proxy()
            if rt_proxy:
                context_kwargs["proxy"] = rt_proxy

        if self.mode == "connect":
            browser = await self.start()
            try:
                initial = await browser.contexts[0].storage_state(indexed_db=True)
                return self._track_context(await browser.new_context(**context_kwargs, storage_state=initial))
            except BaseException:
                await self.close()
                raise

        self.validate()
        directory = Path(self.user_data_dir).expanduser().resolve()
        options: dict[str, Any] = {"headless": self.headless}
        if self.executable_path:
            options["executable_path"] = self.executable_path
        elif self.channel:
            options["channel"] = self.channel
        self._profile = await self._pool.acquire(
            directory, self.mode, options,
            explicit_cdp_port=self.mode == "local-cdp" and self.channel in ("chrome", "msedge") and not self.headless,
        )
        self._directory = directory
        browser = self._profile.cdp_browser or self._profile.context.browser
        self._initial_storage = self._profile.storage
        try:
            if browser is None:
                raise RuntimeError("此 Chromium 浏览器无法创建独立的会话上下文。")
            return self._track_context(await browser.new_context(**context_kwargs, storage_state=self._initial_storage))
        except BaseException:
            await self.close()
            raise

    async def recreate_context(self, old_context: BrowserContext | None, **context_kwargs: Any) -> BrowserContext:
        has_proxy_kwarg = "proxy" in context_kwargs
        explicit_proxy = context_kwargs.pop("proxy", None)
        if explicit_proxy is not None:
            context_kwargs["proxy"] = explicit_proxy
        elif not has_proxy_kwarg and self.proxy_url:
            rt_proxy = await self._resolve_runtime_playwright_proxy()
            if rt_proxy:
                context_kwargs["proxy"] = rt_proxy

        if old_context is not None:
            with suppress(Exception):
                await old_context.close()
        self._context = None

        if self.mode == "connect":
            browser = await self.start()
            if "storage_state" not in context_kwargs:
                with suppress(Exception):
                    context_kwargs["storage_state"] = await browser.contexts[0].storage_state(indexed_db=True)
            return self._track_context(await browser.new_context(**context_kwargs))

        if self._profile is None:
            return await self.new_context(**context_kwargs)
        browser = self._profile.cdp_browser or self._profile.context.browser
        if browser is None:
            raise RuntimeError("此 Chromium 浏览器无法重建独立的会话上下文。")
        if "storage_state" not in context_kwargs and self._initial_storage is not None:
            context_kwargs["storage_state"] = self._initial_storage
        return self._track_context(await browser.new_context(**context_kwargs))

    def owns_context(self, context: BrowserContext) -> bool:
        # The provider snapshots storage before closing the isolated context.
        return False

    async def close(self) -> None:
        profile, directory = self._profile, self._directory
        playwright, context, initial = self._playwright, self._context, self._initial_storage
        bridge = self._proxy_bridge
        self._profile = self._directory = self._playwright = self._browser = None
        self._context = self._initial_storage = None
        self._proxy_bridge = None
        try:
            if context is not None:
                try:
                    if profile is not None and directory is not None and initial is not None and not profile.closed:
                        after = await context.storage_state(indexed_db=True)
                        await self._pool.persist_storage(directory, profile, initial, after)
                except Exception as error:
                    logger.warning("Could not preserve browser storage: %s", type(error).__name__)
                finally:
                    with suppress(Exception):
                        await context.close()
        finally:
            if bridge is not None:
                with suppress(Exception):
                    await bridge.close()
            if profile and directory:
                await self._pool.release(directory, profile)
            if playwright:
                await playwright.stop()


def create_provider_from_profile(
    profile: dict[str, Any], *, pool: DesktopBrowserPool | None = None,
) -> DesktopChromiumProvider:
    kind = str(profile.get("kind") or "local-chrome")
    configured = str(profile.get("executablePath") or "").strip()
    executable_path = (browser_executable_file(configured) or configured) if configured else detect_executable_path(kind)
    mode = runtime_connection_mode(kind, str(profile.get("connectionMode") or ("connect" if kind == "cdp" else "launch")))
    if mode == "local-cdp" and kind not in LOCAL_BROWSER_KINDS:
        raise ValueError("本地 CDP 启动适用于本机 Chrome 和 Edge。")
    return DesktopChromiumProvider(
        mode=mode,
        headless=bool(profile.get("headless", True)),
        channel={"local-chrome": "chrome", "local-edge": "msedge"}.get(kind),
        executable_path=executable_path,
        cdp_endpoint=str(profile.get("cdpEndpoint") or "").strip(),
        user_data_dir=str(profile.get("userDataDir") or "").strip(),
        proxy_url=str(profile.get("proxyUrl") or "").strip(),
        pool=pool if pool is not None else DesktopBrowserPool(),
    )


async def probe_browser_profile(
    profile: dict[str, Any], *, live_launch: bool = False, pool: DesktopBrowserPool | None = None,
) -> dict[str, Any]:
    provider = create_provider_from_profile(profile, pool=pool)
    report: dict[str, Any] = {"mode": provider.mode, "checkedAt": datetime.now(timezone.utc).isoformat()}
    page = None
    try:
        provider.validate()
        if not live_launch:
            return {**report, "status": "not-tested"}

        started = time.perf_counter()
        context = await provider.new_context()
        page = await context.new_page()
        session = await context.new_cdp_session(page)
        try:
            version = await session.send("Browser.getVersion")
        finally:
            await session.detach()
        details = await page.evaluate("() => ({ua: navigator.userAgent, webdriver: navigator.webdriver ?? null})")
        user_agent = str(details.get("ua") or "")
        match = re.search(r"Edg/([0-9.]+)", user_agent)
        browser_version = f"Edge {match[1]}" if match else str(version.get("product") or "Chromium")
        return {
            **report,
            "status": "online",
            "latencyMs": round((time.perf_counter() - started) * 1000, 1),
            "kernelVersion": browser_version,
            "webdriver": details["webdriver"],
            "headless": provider.headless if provider.mode != "connect" else (True if "HeadlessChrome" in user_agent else None),
        }
    except Exception as exc:
        return {**report, "status": "error", "error": str(exc).splitlines()[0]}
    finally:
        if page is not None:
            with suppress(Exception):
                await page.close()
        with suppress(Exception):
            await provider.close()


_core_create_browser_provider = core_provider_mod.create_browser_provider


def bind_desktop_runtime_hook(
    get_active_profile: Callable[[], dict[str, Any]], pool: DesktopBrowserPool,
) -> None:
    def create_browser_provider(provider_name: str = "playwright", **kwargs: Any) -> BrowserProvider:
        if provider_name == "playwright":
            return create_provider_from_profile(get_active_profile(), pool=pool)
        return _core_create_browser_provider(provider_name, **kwargs)

    core_provider_mod.create_browser_provider = create_browser_provider
    core_session_mod.create_browser_provider = create_browser_provider

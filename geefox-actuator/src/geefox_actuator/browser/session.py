"""Interactive BrowserSession, NetworkTap ring buffer, and local ArtifactStore."""

from __future__ import annotations

import asyncio
import base64
import csv
import fnmatch
import hashlib
import io
import json
import mimetypes
import re
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from playwright.async_api import BrowserContext, Page, Response, TimeoutError as PlaywrightTimeout

from geefox_actuator.browser.dom_distiller import distill_live_dom, pick_element_at_point
from geefox_actuator.browser.locator import test_and_highlight_locator
from geefox_actuator.browser.provider import BrowserProvider, create_browser_provider
from geefox_actuator.models.events import LocatorTestResult, utc_now_iso


def matches_url_pattern(url: str, pattern: str) -> bool:
    if not pattern:
        return True
    if pattern.startswith("re:"):
        return bool(re.search(pattern[3:], url))
    if "*" in pattern or "?" in pattern:
        return fnmatch.fnmatch(url, pattern) or fnmatch.fnmatch(url, f"*{pattern}*")
    return pattern in url


class ArtifactStore:
    """Pure local filesystem artifact repository (zero S3/cloud lock-in)."""

    def __init__(self, root_dir: str | Path = "artifacts") -> None:
        self.root_dir = Path(root_dir).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._records: list[dict[str, Any]] = []

    def save_bytes(self, data: bytes, filename: str, mime_type: str | None = None) -> dict[str, Any]:
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename) or "artifact.bin"
        artifact_id = f"{uuid.uuid4().hex[:10]}_{safe_name}"
        dest = self.root_dir / artifact_id
        dest.write_bytes(data)
        sha256 = hashlib.sha256(data).hexdigest()
        guessed_mime = mime_type or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        meta = {
            "artifactId": artifact_id,
            "filename": safe_name,
            "path": str(dest),
            "url": f"/artifacts/{artifact_id}",
            "mimeType": guessed_mime,
            "sizeBytes": len(data),
            "sha256": sha256,
            "createdAt": utc_now_iso(),
        }
        self._records.append(meta)
        return meta

    def export_dataset(
        self,
        items: list[Any],
        dataset_name: str,
        fmt: str,
        custom_path: str = "",
    ) -> dict[str, Any]:
        ext = fmt.lower()
        filename = custom_path or f"{dataset_name}.{ext}"
        if ext == "jsonl":
            payload = "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in items).encode("utf-8")
            mime = "application/x-ndjson"
        elif ext == "csv":
            buf = io.StringIO()
            dict_rows = [r if isinstance(r, dict) else {"value": r} for r in items]
            headers = list(dict.fromkeys(k for r in dict_rows for k in r.keys()))
            writer = csv.DictWriter(buf, fieldnames=headers or ["value"])
            writer.writeheader()
            for r in dict_rows:
                writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in r.items()})
            payload = buf.getvalue().encode("utf-8-sig")
            mime = "text/csv"
        else:
            payload = json.dumps(items, ensure_ascii=False, indent=2, default=str).encode("utf-8")
            mime = "application/json"
        return self.save_bytes(payload, Path(filename).name, mime_type=mime)

    @property
    def records(self) -> list[dict[str, Any]]:
        return list(self._records)


class NetworkTapBuffer:
    """Race-free ring buffer capturing XHR/Fetch responses matching a URL pattern."""

    def __init__(self, tap_name: str, url_pattern: str, max_items: int = 100) -> None:
        self.tap_name = tap_name
        self.url_pattern = url_pattern
        self.entries: deque[dict[str, Any]] = deque(maxlen=max_items)
        self._new_item_event = asyncio.Event()

    def push(self, item: dict[str, Any]) -> None:
        self.entries.append(item)
        self._new_item_event.set()

    async def read(self, mode: str = "latest", wait_timeout_ms: int = 5000) -> Any:
        if not self.entries and wait_timeout_ms > 0:
            self._new_item_event.clear()
            try:
                await asyncio.wait_for(self._new_item_event.wait(), timeout=wait_timeout_ms / 1000.0)
            except TimeoutError:
                pass

        if not self.entries:
            return [] if mode in ("all", "popAll") else None

        if mode == "latest":
            return self.entries[-1]["body"]
        if mode == "popAll":
            items = [e["body"] for e in self.entries]
            self.entries.clear()
            return items
        return [e["body"] for e in self.entries]


class BrowserSession:
    """Stateful Playwright BrowserContext + Page stack + Recon/NetworkTap manager.

    Used both for batch workflow execution and long-lived interactive debugging
    shared between geefox-orchestrator and geefox-agent!
    """

    def __init__(
        self,
        session_id: str | None = None,
        provider: BrowserProvider | None = None,
        headless: bool = True,
        artifact_dir: str | Path = "artifacts",
    ) -> None:
        self.session_id = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        self.generation = uuid.uuid4().hex
        self.headless = headless
        self.provider = provider or create_browser_provider("playwright", headless=headless)
        self.artifacts = ArtifactStore(artifact_dir)
        self.context: BrowserContext | None = None
        self._page_stack: list[Page] = []
        self._owned_pages: set[Page] = set()
        self._retained_pages: set[Page] = set()
        self._preview_sources: dict[str, BrowserSession] = {}
        self.network_taps: dict[str, NetworkTapBuffer] = {}
        self.recent_api_log: deque[dict[str, Any]] = deque(maxlen=60)
        self._started = False
        self.execution_lock = asyncio.Lock()
        self.browser_revision = 0

    async def ensure_started(self, **context_opts: Any) -> Page:
        if self._started and self.context:
            # Prune closed pages except if stack becomes empty
            self._page_stack = [p for p in self._page_stack if not p.is_closed()]
            if not self._page_stack:
                page = await self.context.new_page()
                self.push_page(page)
            return self._page_stack[-1]

        context_opts.setdefault("viewport", {"width": 1440, "height": 900})
        self.context = await self.provider.new_context(**context_opts)
        page = await self.context.new_page()
        self.push_page(page)
        self._started = True
        return page

    @property
    def current_page(self) -> Page:
        for p in reversed(self._page_stack):
            if not p.is_closed():
                return p
        raise RuntimeError("No active Page available in BrowserSession.")

    def push_page(self, page: Page) -> None:
        self.track_page(page)
        self._attach_page_listeners(page)
        self._page_stack.append(page)

    def track_page(self, page: Page) -> None:
        if page.is_closed() or page in self._owned_pages:
            return
        self._owned_pages.add(page)
        def forget(_: Page) -> None:
            self._owned_pages.discard(page)
            self._retained_pages.discard(page)

        page.once("close", forget)
        page.on("popup", self.track_page)

    @property
    def page_version(self) -> str:
        return f"{self.generation}:{getattr(self.current_page, '_geefox_document_version', '')}"

    async def close_pages(self, pages: set[Page] | None = None) -> None:
        targets = self._owned_pages.copy() if pages is None else pages
        await asyncio.gather(*(page.close() for page in targets if not page.is_closed()), return_exceptions=True)

    @asynccontextmanager
    async def temporary_pages(self):
        existing = self._owned_pages.union(self._page_stack)
        try:
            yield
        finally:
            await self.close_pages(self._owned_pages - existing - self._retained_pages - set(self._page_stack))

    def transfer_retained_pages_to(self, session: BrowserSession) -> None:
        for page in self._retained_pages.copy():
            page.remove_listener("popup", self.track_page)
            session.track_page(page)
            session._retained_pages.add(page)
            self._owned_pages.discard(page)
            self._retained_pages.discard(page)

    async def pop_page(self, close_tab: bool = True) -> None:
        if len(self._page_stack) <= 1:
            return
        top = self._page_stack.pop()
        if not close_tab and not top.is_closed():
            self._retained_pages.add(top)
        if close_tab and not top.is_closed():
            try:
                await top.close()
            except Exception:
                pass

    def register_network_tap(self, tap_name: str, url_pattern: str) -> NetworkTapBuffer:
        buf = NetworkTapBuffer(tap_name=tap_name, url_pattern=url_pattern)
        self.network_taps[tap_name] = buf
        return buf

    def _attach_page_listeners(self, page: Page) -> None:
        if getattr(page, "_geefox_listeners_attached", False):
            return
        setattr(page, "_geefox_listeners_attached", True)
        setattr(page, "_geefox_document_version", uuid.uuid4().hex)
        def _on_navigation(frame: Any) -> None:
            if frame == page.main_frame:
                self.browser_revision += 1
                setattr(page, "_geefox_document_version", uuid.uuid4().hex)

        page.on("framenavigated", _on_navigation)

        async def _on_response(resp: Response) -> None:
            try:
                req = resp.request
                rtype = req.resource_type
                url = resp.url
                content_type = (resp.headers.get("content-type") or "").lower()

                is_api_candidate = rtype in ("xhr", "fetch") or "application/json" in content_type
                matching_taps = [
                    tap for tap in self.network_taps.values() if matches_url_pattern(url, tap.url_pattern)
                ]
                if not is_api_candidate and not matching_taps:
                    return

                parsed_body: Any = None
                if "json" in content_type:
                    try:
                        parsed_body = await resp.json()
                    except Exception:
                        parsed_body = await resp.text()
                elif matching_taps:
                    try:
                        text_val = await resp.text()
                        try:
                            parsed_body = json.loads(text_val)
                        except Exception:
                            parsed_body = text_val
                    except Exception:
                        parsed_body = None

                entry = {
                    "url": url,
                    "method": req.method,
                    "status": resp.status,
                    "contentType": content_type,
                    "body": parsed_body,
                    "timestamp": utc_now_iso(),
                }
                if is_api_candidate and parsed_body is not None:
                    self.recent_api_log.append(entry)
                for tap in matching_taps:
                    tap.push(entry)
            except Exception:
                pass

        page.on("response", lambda r: asyncio.create_task(_on_response(r)))

    async def capture_viewport_base64(self, quality: int = 72) -> str | None:
        try:
            return await self._capture_page(self.current_page, quality, live=False)
        except RuntimeError:
            return None

    @staticmethod
    async def _capture_page(page: Page, quality: int, *, live: bool) -> str | None:
        try:
            raw = await page.screenshot(
                type="jpeg", quality=quality, animations="allow" if live else "disabled",
                scale="css", timeout=2600 if live else 5000,
            )
            return base64.b64encode(raw).decode("ascii")
        except Exception:
            return None

    def share_preview_with(self, worker: BrowserSession) -> None:
        worker._preview_sources = self._preview_sources

    def start_preview(self, run_id: str) -> None:
        self._preview_sources[run_id] = self

    def mark_preview_source(self, run_id: str) -> None:
        if run_id in self._preview_sources:
            self._preview_sources[run_id] = self

    def clear_preview_source(self, run_id: str) -> None:
        self._preview_sources.pop(run_id, None)

    async def live_preview(self) -> dict[str, Any]:
        active = list(reversed(self._preview_sources.values()))
        for source in [*active, self]:
            try:
                page = source.current_page
            except RuntimeError:
                continue
            frame = await self._capture_page(page, 50, live=True)
            return {"sessionId": self.session_id, "url": page.url, "screenshotBase64": frame}
        return {"sessionId": self.session_id, "url": "", "screenshotBase64": None}

    async def recon_page(
        self,
        url: str | None = None,
        wait_until: str = "domcontentloaded",
        settle_ms: int = 1200,
    ) -> dict[str, Any]:
        """Navigate (if url provided) using real Chromium, wait for hydration, and distill live DOM + APIs."""
        page = await self.ensure_started()
        if url:
            self.recent_api_log.clear()
            target_url = url if url.startswith(("http://", "https://", "file://")) else f"https://{url}"
            await page.goto(target_url, wait_until=wait_until, timeout=35000)  # type: ignore[arg-type]
            if settle_ms > 0:
                await asyncio.sleep(settle_ms / 1000.0)

        dom_summary = await distill_live_dom(page)
        page_version = self.page_version
        screenshot_b64 = await self.capture_viewport_base64(quality=75)

        # Summarize captured JSON APIs discovered during real page rendering
        api_endpoints: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for entry in reversed(self.recent_api_log):
            u = entry["url"]
            base_u = u.split("?")[0]
            if base_u in seen_urls:
                continue
            seen_urls.add(base_u)
            body = entry.get("body")
            shape = type(body).__name__
            top_keys = list(body.keys())[:10] if isinstance(body, dict) else []
            item_count = len(body) if isinstance(body, list) else None
            api_endpoints.append({
                "url": u,
                "method": entry["method"],
                "status": entry["status"],
                "bodyShape": shape,
                "topKeys": top_keys,
                "listLength": item_count,
            })
            if len(api_endpoints) >= 10:
                break

        return {
            "sessionId": self.session_id,
            "dom": dom_summary,
            "capturedJsonApis": api_endpoints,
            "screenshotBase64": screenshot_b64,
            "pageVersion": page_version,
        }

    async def test_locator(
        self,
        locator_spec: dict[str, Any],
        capture_screenshot: bool = True,
    ) -> LocatorTestResult:
        page = await self.ensure_started()
        return await test_and_highlight_locator(page, locator_spec, capture_screenshot=capture_screenshot)

    async def pick_element(
        self, x: float, y: float, *, include_attributes: bool = False,
        collection: bool = False, relative_to: str | None = None, relative_frame_chain: list[str] | None = None,
        relative_strategy: str = "css",
        navigation: list[int | str] | None = None,
    ) -> dict[str, Any] | None:
        page = await self.ensure_started()
        return await pick_element_at_point(
            page, x, y, include_attributes=include_attributes, collection=collection,
            relative_to=relative_to, relative_frame_chain=relative_frame_chain, relative_strategy=relative_strategy,
            navigation=navigation,
        )

    async def perform_preview_action(
        self, action: str, x: float, y: float, dx: float, dy: float, *,
        inputs: list[tuple[Literal["key", "text"], str]] | None = None,
    ) -> None:
        page = await self.ensure_started()
        if action == "back":
            if len(self._page_stack) > 1:
                await self.pop_page()
            else:
                await page.go_back(wait_until="domcontentloaded", timeout=8000)
            return
        if action == "scroll":
            await page.mouse.move(x, y)
            await page.mouse.wheel(dx, dy)
            await asyncio.sleep(0.12)
            return

        popups: list[Page] = []
        def listener(popup: Page) -> None:
            popups.append(popup)

        parent = page
        parent.on("popup", listener)
        try:
            if action == "keyboard":
                for kind, value in inputs or []:
                    if kind == "key":
                        await page.keyboard.press(value)
                    else:
                        await page.keyboard.insert_text(value)
                if any(kind == "key" and value.endswith("Enter") for kind, value in inputs or []):
                    await asyncio.sleep(0.18)
            else:
                await page.mouse.click(x, y)
                await asyncio.sleep(0.18)
            popup = next((child for child in popups if not child.is_closed()), None)
            if popup:
                page = popup
                self.push_page(page)
            await self.close_pages({child for child in popups if child is not popup})
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=2000)
            except PlaywrightTimeout:
                pass
        finally:
            parent.remove_listener("popup", listener)

    async def close(self) -> None:
        if self.context and self.provider.owns_context(self.context):
            try:
                await self.context.close()
            except Exception:
                pass
        else:
            await self.close_pages()
        self.context = None
        await self.provider.close()
        self._page_stack.clear()
        self._started = False

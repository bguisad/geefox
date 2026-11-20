import { StudioButton } from "@/components/ui/StudioButton";
import { Disclosure } from "@/components/ui/Disclosure";
import { useCallback, useEffect, useRef, useState, type ClipboardEvent, type FormEvent, type KeyboardEvent, type MouseEvent, type WheelEvent } from "react";
import { ArrowLeft, ArrowRight, Check, Copy, Crosshair, Globe, Loader2, Monitor, MousePointer2, RotateCw, X } from "lucide-react";
import type { BrowserElement, PickerSelectorStrategy } from "@/protocol/types";
import { isAgentEditing, useWorkflowStore, type ElementPickerOptions } from "@/store/useWorkflowStore";

interface Size { width: number; height: number }
interface Point { x: number; y: number }
type ElementStep = "parent" | number;
type PickChoice = "element" | "collection";
type PickConfirmation = { choice: PickChoice; phase: "success" | "return"; message: string };
type PreviewInput = { kind: "key" | "text"; value: string };
type PreviewAction =
  | ({ action: "click" } & Point)
  | ({ action: "scroll"; deltaX: number; deltaY: number } & Point)
  | { action: "back" }
  | { action: "keyboard"; inputs: PreviewInput[] };
type VersionedPreviewAction = PreviewAction & { pageVersion: string };

const SELECTION_LABEL_HEIGHT = 20;
const SELECTION_LABEL_GAP = 4;
const PICK_CONFIRMATION_MS = 650;
const PREVIEW_INPUT_BATCH_SIZE = 32;
const PREVIEW_KEYS = new Set(["Enter", "Tab", "Escape", "Backspace", "Delete", "Home", "End",
  "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown"]);
const EDITING_SHORTCUTS = new Set(["a", "c", "x", "y", "z"]);

function previewKey(event: KeyboardEvent<HTMLTextAreaElement>): string | null {
  if (event.altKey) return null;
  const shortcut = event.ctrlKey || event.metaKey;
  const key = event.key === " " ? "Space" : event.key;
  if (!PREVIEW_KEYS.has(key) && (shortcut ? !EDITING_SHORTCUTS.has(key.toLowerCase()) : !/^[a-z0-9]$/i.test(key) && key !== "Space")) {
    return null;
  }
  const modifiers = [shortcut ? "ControlOrMeta" : "", event.shiftKey ? "Shift" : ""].filter(Boolean);
  return [...modifiers, shortcut && key.length === 1 ? key.toLowerCase() : key].join("+");
}

function getSelectionLabelPosition(box: BrowserElement["boundingBox"], scale: number, source: Size) {
  const frameWidth = source.width * scale;
  const frameHeight = source.height * scale;
  if (!frameWidth || !frameHeight) return null;

  const above = box.y * scale - SELECTION_LABEL_HEIGHT - SELECTION_LABEL_GAP;
  const below = (box.y + box.height) * scale + SELECTION_LABEL_GAP;
  const top = above >= 0 ? above : below;
  if (top < 0 || top + SELECTION_LABEL_HEIGHT > frameHeight) return null;

  const left = Math.max(0, Math.min(box.x * scale, frameWidth - 80));
  return { left, top, height: SELECTION_LABEL_HEIGHT, maxWidth: Math.min(280, frameWidth - left) };
}

function getImagePoint(event: MouseEvent<HTMLElement>, source: Size): Point | null {
  const rect = event.currentTarget.getBoundingClientRect();
  if (!rect.width || !rect.height || !source.width || !source.height) return null;
  return {
    x: Math.min(source.width - 1, Math.max(0, (event.clientX - rect.left) * source.width / rect.width)),
    y: Math.min(source.height - 1, Math.max(0, (event.clientY - rect.top) * source.height / rect.height)),
  };
}

async function inspectPoint(
  sessionId: string, point: Point, signal: AbortSignal, includeAttributes = false, picker?: ElementPickerOptions | null,
  navigation: ElementStep[] = [], pageVersion?: string | null,
): Promise<BrowserElement | null> {
  const response = await fetch(`/api/actuator/sessions/${sessionId}/pick-element`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...point, pageVersion, includeAttributes, navigation, collection: picker?.collection,
      relativeTo: picker?.relativeTo, relativeStrategy: picker?.relativeStrategy, frameChain: picker?.frameChain }),
    signal,
  });
  if (!response.ok) {
    const result = await response.json();
    if (response.status === 409) await refreshPreviewFrame(sessionId);
    throw new Error(typeof result.detail === "string" ? result.detail : "元素检查失败");
  }
  return (await response.json()).element;
}

async function refreshPreviewFrame(sessionId: string, signal?: AbortSignal) {
  const before = useWorkflowStore.getState();
  const response = await fetch("/api/actuator/sessions/" + sessionId + "/screenshot", { cache: "no-store", signal });
  if (!response.ok) return;
  const data = await response.json();
  const state = useWorkflowStore.getState();
  if (!signal?.aborted && state.sessionId === sessionId && state.liveFrameBase64 === before.liveFrameBase64
    && state.livePageVersion === before.livePageVersion) {
    state.setLiveViewport(data.screenshotBase64, data.url || undefined, data.pageVersion);
  }
}

export function BrowserPreview() {
  const sessionId = useWorkflowStore((s) => s.sessionId);
  const serverOnline = useWorkflowStore((s) => s.actuatorOnline);
  const busy = useWorkflowStore((s) => s.isRunning || isAgentEditing(s));
  const pickerActive = useWorkflowStore((s) => s.elementPickerActive);
  const pickerOptions = useWorkflowStore((s) => s.elementPickerOptions);
  const cancelElementPicker = useWorkflowStore((s) => s.cancelElementPicker);
  const frame = useWorkflowStore((s) => s.liveFrameBase64);
  const pageUrl = useWorkflowStore((s) => s.livePageUrl);
  const pageVersion = useWorkflowStore((s) => s.livePageVersion);

  const [url, setUrl] = useState("");
  const [opening, setOpening] = useState(false);
  const [preparingPicker, setPreparingPicker] = useState(false);
  const [appliedSelection, setAppliedSelection] = useState<PickConfirmation | null>(null);
  const [strategy, setStrategy] = useState<PickerSelectorStrategy>(pickerOptions?.strategy ?? "css");
  const [error, setError] = useState("");
  const [hoverEnabled, setHoverEnabled] = useState(true);
  const [keyboardFocused, setKeyboardFocused] = useState(false);
  const [hovered, setHovered] = useState<BrowserElement | null>(null);
  const [pinned, setPinned] = useState<BrowserElement | null>(null);
  const [selection, setSelection] = useState<{ point: Point; path: ElementStep[] } | null>(null);
  const [navigating, setNavigating] = useState(false);
  const [copied, setCopied] = useState("");
  const [stageSize, setStageSize] = useState<Size>({ width: 0, height: 0 });
  const [sourceSize, setSourceSize] = useState<Size>({ width: 0, height: 0 });
  const stageRef = useRef<HTMLDivElement>(null);
  const keyboardInput = useRef<HTMLTextAreaElement>(null);
  const operateButton = useRef<HTMLButtonElement>(null);
  const composing = useRef(false);
  const queuedActions = useRef<VersionedPreviewAction[]>([]);
  const sendingActions = useRef(false);
  const hoverTimer = useRef<number | null>(null);
  const hoverRequest = useRef<AbortController | null>(null);
  const clickRequest = useRef<AbortController | null>(null);
  const queuedPoint = useRef<Point | null>(null);
  const lastPoint = useRef<Point | null>(null);
  const scrollTimer = useRef<number | undefined>(undefined);
  const scrollDelta = useRef({ x: 0, y: 0 });

  const hasPicture = Boolean(frame && pageUrl && pageUrl !== "about:blank");
  const inspectEnabled = hoverEnabled || pickerActive;
  const canInspect = hasPicture && Boolean(pageVersion) && inspectEnabled && serverOnline && !busy && !preparingPicker;
  const element = canInspect ? pinned ?? hovered : null;
  const elementSelector = strategy === "xpath" ? element?.xpathSelector : element?.cssSelector;
  const matchCount = strategy === "xpath" ? element?.xpathMatchCount : element?.matchCount;
  const selector = element && elementSelector ? [...(element.frameChain ?? []), elementSelector].join(" › ") : "";
  const strategyLabel = strategy === "xpath" ? "XPath" : "CSS";
  const scale = sourceSize.width && sourceSize.height
    ? Math.min(stageSize.width / sourceSize.width, stageSize.height / sourceSize.height) : 0;

  useEffect(() => {
    if (!serverOnline) return;
    const controller = new AbortController();
    void refreshPreviewFrame(sessionId, controller.signal).catch(() => undefined);
    return () => controller.abort();
  }, [sessionId, serverOnline, busy]);

  useEffect(() => {
    if (!serverOnline) return;
    let release: (() => void) | undefined;
    const update = () => {
      if (document.visibilityState !== "visible") {
        release?.();
        release = undefined;
        return;
      }
      if (release) return;
      const prefix = "/api/actuator/sessions/" + sessionId + "/leases/preview-" + crypto.randomUUID();
      let stopped = false;
      let pending: Promise<unknown> | undefined;
      const renew = () => {
        if (stopped || pending) return;
        pending = fetch(prefix, { method: "PUT" }).catch(() => undefined).finally(() => { pending = undefined; });
      };
      renew();
      const timer = window.setInterval(renew, 12000);
      release = () => {
        stopped = true;
        window.clearInterval(timer);
        void (pending ?? Promise.resolve()).then(() =>
          fetch(prefix, { method: "DELETE", keepalive: true })).catch(() => undefined);
      };
    };
    update();
    document.addEventListener("visibilitychange", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
      release?.();
    };
  }, [sessionId, serverOnline]);

  useEffect(() => {
    setUrl(pageUrl && pageUrl !== "about:blank" ? pageUrl : "");
  }, [pageUrl]);

  useEffect(() => {
    if (pickerActive) {
      setStrategy(pickerOptions?.strategy ?? "css");
      setAppliedSelection(null);
    }
  }, [pickerActive, pickerOptions]);

  useEffect(() => {
    if (appliedSelection?.phase !== "success") return;
    const timer = window.setTimeout(() => setAppliedSelection({ ...appliedSelection, phase: "return" }), PICK_CONFIRMATION_MS);
    return () => window.clearTimeout(timer);
  }, [appliedSelection]);

  useEffect(() => {
    if (!pickerActive || hasPicture || !serverOnline || busy || !pickerOptions?.nodeId) return;
    const controller = new AbortController();
    setPreparingPicker(true);
    setError("");
    void (async () => {
      try {
        const state = useWorkflowStore.getState();
        const response = await fetch(`/api/actuator/sessions/${sessionId}/picker-preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ workflow: state.workflow, nodeId: pickerOptions.nodeId }),
          signal: controller.signal,
        });
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "无法打开上游页面，请手动输入网址。");
        if (!data.screenshotBase64 || !data.url || data.url === "about:blank") throw new Error("上游节点未打开可点选的页面。");
        if (!controller.signal.aborted) state.setLiveViewport(data.screenshotBase64, data.url, data.pageVersion);
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "无法打开上游页面。");
      } finally {
        if (!controller.signal.aborted) setPreparingPicker(false);
      }
    })();
    return () => {
      controller.abort();
      setPreparingPicker(false);
    };
  }, [pickerActive, pickerOptions, hasPicture, serverOnline, sessionId, busy]);

  useEffect(() => {
    if (!stageRef.current) return;
    const resize = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setStageSize({ width, height });
    });
    resize.observe(stageRef.current);
    return () => resize.disconnect();
  }, []);

  const cancelHover = useCallback(() => {
    if (hoverTimer.current !== null) window.clearTimeout(hoverTimer.current);
    hoverTimer.current = null;
    hoverRequest.current?.abort();
    hoverRequest.current = null;
    queuedPoint.current = null;
    lastPoint.current = null;
  }, []);

  useEffect(() => {
    setHovered(null);
    setPinned(null);
    setSelection(null);
    setNavigating(false);
    setCopied("");
    setAppliedSelection(null);
    return () => {
      cancelHover();
      clickRequest.current?.abort();
      clickRequest.current = null;
    };
  }, [frame, pageUrl, canInspect, cancelHover]);

  useEffect(() => () => {
    window.clearTimeout(scrollTimer.current);
    queuedActions.current = [];
  }, []);

  const queueInspection = () => {
    if (hoverTimer.current !== null || hoverRequest.current) return;
    hoverTimer.current = window.setTimeout(async () => {
      hoverTimer.current = null;
      const point = queuedPoint.current;
      queuedPoint.current = null;
      if (!point) return;
      const request = new AbortController();
      hoverRequest.current = request;
      try {
        const hit = await inspectPoint(sessionId, point, request.signal, false, null, [], pageVersion);
        if (hoverRequest.current === request) setHovered(hit);
      } catch {
        if (hoverRequest.current === request) setHovered(null);
      } finally {
        if (hoverRequest.current === request) {
          hoverRequest.current = null;
          if (queuedPoint.current) queueInspection();
        }
      }
    }, 65);
  };

  const onPointerMove = (event: MouseEvent<HTMLDivElement>) => {
    if (!canInspect || pinned || clickRequest.current) return;
    const point = getImagePoint(event, sourceSize);
    if (!point || (lastPoint.current && Math.hypot(point.x - lastPoint.current.x, point.y - lastPoint.current.y) < 2)) return;
    lastPoint.current = point;
    queuedPoint.current = point;
    queueInspection();
  };

  const selectPoint = async (event: MouseEvent<HTMLDivElement>) => {
    if ((busy && !sendingActions.current) || !serverOnline || clickRequest.current) return;
    const point = getImagePoint(event, sourceSize);
    if (!point) return;
    if (!inspectEnabled) {
      keyboardInput.current?.focus({ preventScroll: true });
      await performAction({ action: "click", ...point });
      return;
    }
    if (!canInspect) return;
    cancelHover();
    setAppliedSelection(null);
    const request = new AbortController();
    clickRequest.current = request;
    setError("");
    try {
      const hit = await inspectPoint(sessionId, point, request.signal, true, pickerOptions, [], pageVersion);
      if (clickRequest.current !== request) return;
      if (!hit?.cssSelector) {
        setHovered(null);
        setPinned(null);
        setSelection(null);
        return;
      }
      setHovered(null);
      const same = !pickerActive && pinned?.cssSelector === hit.cssSelector
        && (pinned?.frameChain ?? []).join("|") === (hit.frameChain ?? []).join("|");
      setPinned(same ? null : hit);
      setSelection(same ? null : { point, path: [] });
    } catch (err) {
      if (!request.signal.aborted) setError(err instanceof Error ? err.message : "元素检查失败");
    } finally {
      if (clickRequest.current === request) clickRequest.current = null;
    }
  };

  const moveSelection = async (step: ElementStep | "reset") => {
    if (!selection || clickRequest.current) return;
    const path = step === "reset" ? [] : [...selection.path, step];
    if (path.length > 64) return;
    const request = new AbortController();
    clickRequest.current = request;
    setNavigating(true);
    setError("");
    try {
      const hit = await inspectPoint(sessionId, selection.point, request.signal, true, pickerOptions, path, pageVersion);
      if (clickRequest.current !== request) return;
      if (!hit) { setError("这个元素已变化，请重新点选。"); return; }
      setPinned(hit);
      setSelection({ point: selection.point, path });
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof Error ? cause.message : "无法切换元素");
    } finally {
      if (clickRequest.current === request) {
        clickRequest.current = null;
        setNavigating(false);
      }
    }
  };

  const useSelection = (choice: PickChoice) => {
    if (!pinned || navigating || appliedSelection) return;
    const picker = useWorkflowStore.getState().onElementPicked;
    if (!picker) return;
    const message = picker(pinned, choice, strategy);
    if (message) setError(message);
    else {
      setError("");
      setAppliedSelection({
        choice,
        phase: "success",
        message: choice === "collection" && pinned.collection
          ? `已将 ${pinned.collection.count} 个列表项填入节点` : "已将元素选择器填入节点",
      });
      setHoverEnabled(true);
      cancelElementPicker();
    }
  };

  const performAction = async (action: PreviewAction) => {
    const state = useWorkflowStore.getState();
    if (state.sessionId !== sessionId || !state.livePageVersion || (state.isRunning && !sendingActions.current) || isAgentEditing(state) || !state.actuatorOnline) return;
    const last = queuedActions.current.at(-1);
    if (action.action === "keyboard" && last?.action === "keyboard" && last.pageVersion === state.livePageVersion
      && last.inputs.length + action.inputs.length <= PREVIEW_INPUT_BATCH_SIZE) {
      last.inputs.push(...action.inputs);
    } else {
      queuedActions.current.push({ ...action, pageVersion: state.livePageVersion });
    }
    if (sendingActions.current) return;
    sendingActions.current = true;
    state.setIsRunning(true);
    setError("");
    try {
      while (queuedActions.current.length) {
        const next = queuedActions.current.shift();
        const response = await fetch(`/api/actuator/sessions/${sessionId}/preview-action`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(next),
        });
        const result = await response.json();
        if (!response.ok) {
          if (response.status === 409) await refreshPreviewFrame(sessionId);
          throw new Error(typeof result.detail === "string" ? result.detail : "网页操作失败。");
        }
        if (useWorkflowStore.getState().sessionId !== sessionId) break;
        state.setLiveViewport(result.screenshotBase64, result.url, result.pageVersion);
      }
    } catch (err) {
      queuedActions.current = [];
      setError(err instanceof Error ? err.message : "网页操作失败。");
    } finally {
      sendingActions.current = false;
      state.setIsRunning(false);
    }
  };

  const sendInput = (kind: PreviewInput["kind"], value: string) => {
    if (value) void performAction({ action: "keyboard", inputs: [{ kind, value }] });
  };

  const onKeyboardDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (composing.current || event.nativeEvent.isComposing || event.key === "Process") return;
    const key = previewKey(event);
    if (!key) return;
    event.preventDefault();
    sendInput("key", key);
    if (key === "Escape") operateButton.current?.focus();
  };

  const flushInput = (input: HTMLTextAreaElement) => {
    if (composing.current || !input.isConnected || !input.value) return;
    const text = input.value;
    input.value = "";
    sendInput("text", text);
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    event.preventDefault();
    sendInput("text", event.clipboardData.getData("text/plain"));
  };

  const onScrollPreview = (event: WheelEvent<HTMLDivElement>) => {
    const point = getImagePoint(event, sourceSize);
    if (!point || (busy && !sendingActions.current) || !serverOnline) return;
    const multiplier = event.deltaMode === 1 ? 32 : event.deltaMode === 2 ? sourceSize.height : 1;
    scrollDelta.current.x += event.deltaX * multiplier;
    scrollDelta.current.y += event.deltaY * multiplier;
    window.clearTimeout(scrollTimer.current);
    scrollTimer.current = window.setTimeout(() => {
      const { x: deltaX, y: deltaY } = scrollDelta.current;
      scrollDelta.current = { x: 0, y: 0 };
      void performAction({ action: "scroll", ...point, deltaX, deltaY });
    }, 85);
  };

  const loadPreview = async (navigate: boolean) => {
    const state = useWorkflowStore.getState();
    const address = url.trim();
    if (preparingPicker || state.isRunning || isAgentEditing(state) || !state.actuatorOnline || (navigate && !address)) return;
    const target = /^[a-z][a-z0-9+.-]*:/i.test(address) ? address : `https://${address}`;
    state.setIsRunning(true);
    setOpening(true);
    setError("");
    try {
      const prefix = `/api/actuator/sessions/${sessionId}`;
      const response = navigate ? await fetch(`${prefix}/recon`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: target, settleMs: 450 }),
      }) : await fetch(`${prefix}/screenshot`, { cache: "no-store" });
      if (!response.ok) throw new Error(`浏览器预览更新失败（HTTP ${response.status}）`);
      const data = await response.json();
      if (!data.screenshotBase64) {
        if (!navigate) state.setLiveViewport(null);
        throw new Error(navigate ? "浏览器暂未返回画面" : "浏览器现场已回收，可以通过地址栏重新打开页面。");
      }
      state.setLiveViewport(data.screenshotBase64, data.dom?.url ?? data.url ?? target, data.pageVersion);
    } catch (err) {
      setError(err instanceof Error ? err.message : "浏览器预览更新失败");
    } finally {
      setOpening(false);
      state.setIsRunning(false);
    }
  };

  const copySelector = async () => {
    if (!element || !elementSelector) return;
    const value = element.frameChain?.length
      ? JSON.stringify({ strategy, selector: elementSelector, frameChain: element.frameChain }, null, 2)
      : elementSelector;
    try {
      await navigator.clipboard.writeText(value);
      setCopied(selector);
    } catch {
      setError("复制失败，可选中选择器手动复制。");
    }
  };

  const openUrl = (event: FormEvent) => {
    event.preventDefault();
    void loadPreview(true);
  };

  const box = element?.boundingBox;
  const elementSize = box ? `${Math.round(box.width)} × ${Math.round(box.height)} px` : "";
  const labelPosition = box ? getSelectionLabelPosition(box, scale, sourceSize) : null;
  const attributes = pinned?.attributes ?? [];
  const collection = (pickerActive || appliedSelection) && element === pinned ? pinned?.collection : null;
  const collectionSelector = strategy === "xpath" ? collection?.xpathSelector : collection?.selector;
  const group = collectionSelector ? collection : null;

  const selectorModes = <div className="preview-selector-modes" role="group" aria-label="选择器类型">
    <StudioButton type="button" className="studio-button" aria-pressed={strategy === "css"}
      onClick={() => { setStrategy("css"); setError(""); }}>CSS</StudioButton>
    <StudioButton type="button" className="studio-button" aria-pressed={strategy === "xpath"}
      onClick={() => { setStrategy("xpath"); setError(""); }}>XPath</StudioButton>
  </div>;
  const returnToFlow = () => useWorkflowStore.getState().setCenterView("flow");
  const clearSelection = () => {
    clickRequest.current?.abort();
    clickRequest.current = null;
    setNavigating(false);
    setSelection(null);
    setPinned(null);
    setHovered(null);
    setAppliedSelection(null);
  };
  const selectionButton = (choice: PickChoice, label: string) => {
    if (appliedSelection && appliedSelection.choice !== choice) return null;
    const phase = appliedSelection?.phase;
    const primary = phase === "return" || (!phase && (!group || choice === "collection"));
    return <StudioButton className={`studio-button preview-pick-button${primary ? " primary-button" : ""}`}
      data-phase={phase} disabled={navigating || (!phase && !elementSelector)} aria-disabled={phase === "success" || undefined}
      onClick={() => {
        if (phase === "return") returnToFlow();
        else if (!phase) useSelection(choice);
      }}>
      <span key={phase ?? "pick"}>
        {phase === "success" ? <><Check size={15} aria-hidden="true" /> 选取成功</>
          : phase === "return" ? <><ArrowLeft size={15} aria-hidden="true" /> 回到流程画布</>
            : label}
      </span>
    </StudioButton>;
  };

  return (
    <section className="browser-preview" aria-label="浏览器预览区域">
      <form className="preview-toolbar" onSubmit={openUrl}>
        <StudioButton type="button" className="studio-icon-button" aria-label="网页后退" title="网页后退"
          disabled={busy || !serverOnline || !hasPicture || pickerActive} onClick={() => void performAction({ action: "back" })}><ArrowLeft size={15} /></StudioButton>
        <StudioButton type="button" className="studio-icon-button" aria-label="刷新画面" title="刷新当前页面的截图"
          disabled={busy || !serverOnline || !hasPicture} onClick={() => void loadPreview(false)}><RotateCw size={15} /></StudioButton>
        <label className="preview-address">
          <Globe size={15} aria-hidden="true" />
          <input aria-label="预览网址" placeholder="输入要调试的网址" value={url}
            onChange={(event) => setUrl(event.target.value)} inputMode="url" autoCapitalize="none" spellCheck={false} />
        </label>
        <StudioButton type="submit" className="studio-button preview-go" aria-label="打开网页"
          disabled={busy || preparingPicker || !serverOnline || !url.trim()}>
          {opening ? <Loader2 size={15} className="animate-spin" /> : <ArrowRight size={15} />}
          <span>打开</span>
        </StudioButton>
        <StudioButton type="button" className="studio-button preview-inspect" aria-label="检查元素"
          title="悬停显示元素选择器" aria-pressed={inspectEnabled} disabled={pickerActive}
          onClick={() => { setHoverEnabled(true); setKeyboardFocused(false); }}>
          <Crosshair size={15} /><span>检查元素</span>
        </StudioButton>
        <StudioButton ref={operateButton} type="button" className="studio-button preview-inspect" aria-label="操作网页"
          title="点击、滚动或在网页中输入" aria-pressed={!inspectEnabled} disabled={pickerActive}
          onClick={() => setHoverEnabled(false)}><MousePointer2 size={15} /><span>操作网页</span></StudioButton>
      </form>
      {error && <div role="alert" className="preview-alert text-rose-300">{error}</div>}
      {pickerActive && <div className="preview-picker-note">
        {preparingPicker ? <Loader2 size={14} className="animate-spin" /> : <Crosshair size={14} />}
        <span role="status">{preparingPicker ? "正在打开上游页面"
          : pickerOptions?.label || "点选网页元素，确认后填回节点"}</span>
        {selectorModes}
        <StudioButton type="button" className="studio-button" onClick={returnToFlow}>
          取消点选
        </StudioButton>
      </div>}
      <span className="sr-only" role="status">{appliedSelection?.message}</span>
      <div className="preview-content">
      <div className="preview-stage" ref={stageRef}>
        {hasPicture ? (
          <div className="preview-frame" data-inspecting={canInspect}
            style={{ width: sourceSize.width * scale, height: sourceSize.height * scale }}
            onPointerMove={onPointerMove}
            onWheel={onScrollPreview}
            onPointerLeave={() => { cancelHover(); setHovered(null); }}
            onClick={(event) => void selectPoint(event)}>
            <img src={`data:image/jpeg;base64,${frame}`} alt="Playwright Live Viewport" draggable={false}
              onLoad={(event) => setSourceSize({
                width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight,
              })} />
            {!inspectEnabled && serverOnline && <textarea ref={keyboardInput} className="preview-keyboard-input"
              aria-label="网页键盘输入" aria-describedby="preview-keyboard-help" autoComplete="off" spellCheck={false}
              onFocus={() => setKeyboardFocused(true)}
              onBlur={() => { setKeyboardFocused(false); composing.current = false; }}
              onKeyDown={onKeyboardDown} onPaste={onPaste}
              onInput={(event) => {
                if (!(event.nativeEvent as InputEvent).isComposing) flushInput(event.currentTarget);
              }}
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={(event) => {
                composing.current = false;
                flushInput(event.currentTarget);
              }} />}
            {group?.boxes?.map((bounds, index) => (
              <div key={index} className="preview-collection-highlight" aria-hidden="true"
                style={{ left: bounds.x * scale, top: bounds.y * scale, width: bounds.width * scale, height: bounds.height * scale }} />
            ))}
            {element && box && sourceSize.width > 0 && (
              <>
                <div className="preview-highlight" aria-hidden="true"
                  style={{ left: box.x * scale, top: box.y * scale, width: box.width * scale, height: box.height * scale }} />
                {!pinned && labelPosition && <span className="preview-selection-label" aria-hidden="true"
                  style={labelPosition}>{elementSelector}</span>}
              </>
            )}
          </div>
        ) : (
          <div className="preview-empty">
            <span className="node-symbol"><Monitor size={26} /></span>
            <strong>{preparingPicker ? "正在载入点选页面" : serverOnline ? "打开网页开始预览" : "Actuator 未连接"}</strong>
            {serverOnline && !preparingPicker && <p>{pageUrl && pageUrl !== "about:blank"
              ? "可在地址栏重新打开上次的网页。" : "输入网址，或运行当前工作流。"}</p>}
          </div>
        )}
      </div>
        {element && pinned && (
          <aside className="preview-attributes" aria-label="元素属性">
            <div className="preview-attributes-heading">
              <div className="flex min-w-0 items-center gap-2">
                <strong>元素属性</strong>
                <code>&lt;{pinned.tag}&gt;</code>
                <span>{attributes.length} 项</span>
              </div>
              <StudioButton type="button" className="studio-icon-button" title="关闭元素属性" aria-label="关闭元素属性"
                onClick={clearSelection}><X size={14} /></StudioButton>
            </div>
            <div className="preview-attributes-body">
              {group && <section className="preview-collection" aria-label="同类列表项">
                <h3>发现 {group.count} 个同类列表项</h3>
                <code data-tooltip={collectionSelector ?? undefined}>{collectionSelector}</code>
                {!!group.samples?.length && <ul>{group.samples.map((sample, index) => <li key={index}>{sample}</li>)}</ul>}
              </section>}
              <section className="preview-element-summary" aria-label="选中元素概览">
                <div className="preview-summary-heading">
                  <h3>{strategyLabel} 选择器</h3>
                  {!pickerActive && !appliedSelection && selectorModes}
                  <StudioButton className="studio-icon-button" title={copied === selector ? "已复制" : "复制选择器"}
                    aria-label="复制详情中的选择器" disabled={!elementSelector} onClick={() => void copySelector()}>
                    {copied === selector ? <Check size={14} /> : <Copy size={14} />}
                  </StudioButton>
                </div>
                <code className="preview-summary-selector">{selector || `未返回 ${strategyLabel} 选择器`}</code>
                <dl className="preview-summary-metrics">
                  <div><dt>匹配数量</dt><dd>{matchCount ?? "—"}</dd></div>
                  <div><dt>元素尺寸</dt><dd>{elementSize}</dd></div>
                  {element.role && <div><dt>角色</dt><dd><code>{element.role}</code></dd></div>}
                </dl>
                {element.text && <div className="preview-summary-text">
                  <h3>元素文本</h3><p>{element.text}</p>
                </div>}
              </section>
              <section className="preview-hierarchy" aria-label="元素层级" aria-busy={navigating}>
                <div className="preview-hierarchy-actions">
                  {pinned.parent && <StudioButton className="studio-button" disabled={navigating || (selection?.path.length ?? 0) >= 64}
                    onClick={() => void moveSelection("parent")}>
                    上一级 <code>&lt;{pinned.parent.tag}&gt;</code>
                  </StudioButton>}
                  {!!selection?.path.length && <StudioButton className="studio-button" disabled={navigating}
                    onClick={() => void moveSelection("reset")}>回到点击元素</StudioButton>}
                </div>
                <Disclosure defaultOpen label={`子元素 · ${pinned.children?.length ?? 0}`}>
                  {pinned.children?.map((child, index) => <StudioButton key={index} className="preview-child"
                    disabled={navigating || (selection?.path.length ?? 0) >= 64} onClick={() => void moveSelection(index)}>
                    <code>&lt;{child.tag}&gt;{child.id ? "#" + child.id : ""}</code>
                    <span>{index + 1}</span>
                  </StudioButton>)}
                </Disclosure>
              </section>
              {attributes.length ? (
                <dl className="preview-attribute-list">
                  {attributes.map(({ name, value }) => (
                    <div key={name}>
                      <dt><code>{name}</code></dt>
                      <dd><code>{value === "" ? '""' : value}</code></dd>
                    </div>
                  ))}
                </dl>
              ) : <p className="preview-no-attributes">此元素没有 HTML 属性。</p>}
              {pinned.href && (
                <div className="preview-resolved-link">
                  <span>{pinned.tag === "a" ? "完整链接" : "所在链接"}</span>
                  <code>{pinned.href}</code>
                </div>
              )}
            </div>
            {(pickerActive || appliedSelection) && <div className="preview-selection-actions">
              {group && selectionButton("collection", `选取 ${group.count} 个同类项`)}
              {selectionButton("element", group ? "只使用当前元素" : "使用此元素")}
            </div>}
          </aside>
        )}
      </div>
      <div className="preview-readout">
        {element ? (
          <>
            <div className="preview-element">
              <div className="preview-element-selector">
                <span className="preview-tag">&lt;{element.tag}&gt;</span>
                <code data-tooltip={selector}>{selector || `未返回 ${strategyLabel} 选择器`}</code>
              </div>
              <div className="preview-element-detail">
                {matchCount != null && <span>{matchCount} 匹配</span>}
                <span>{elementSize}</span>
                {element.role && <span>{element.role}</span>}
                {element.text && <span className="truncate" data-tooltip={element.text}>{element.text}</span>}
              </div>
            </div>
            <StudioButton type="button" className="studio-icon-button" title="复制选择器" aria-label="复制选择器"
              disabled={!elementSelector} onClick={() => void copySelector()}>{copied === selector ? <Check size={16} /> : <Copy size={15} />}</StudioButton>
            {pinned && <StudioButton type="button" className="studio-icon-button" title="取消固定" aria-label="取消固定"
              onClick={clearSelection}><X size={15} /></StudioButton>}
          </>
        ) : (
          <>
            <span id="preview-keyboard-help">{!hasPicture ? "浏览器画面"
              : !inspectEnabled && keyboardFocused ? "可打字、粘贴和按键 · Esc 返回工具栏"
                : busy ? "正在更新画面" : inspectEnabled ? "悬停查看选择器，点击固定" : "可点击或滚动网页，点输入框后直接输入"}</span>
            {hasPicture && sourceSize.width > 0 && <code>{sourceSize.width} × {sourceSize.height}</code>}
          </>
        )}
      </div>
    </section>
  );
}

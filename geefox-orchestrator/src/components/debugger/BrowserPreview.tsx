import { StudioButton } from "@/components/ui/StudioButton";
import { Disclosure } from "@/components/ui/Disclosure";
import { useCallback, useEffect, useRef, useState, type FormEvent, type MouseEvent, type WheelEvent } from "react";
import { ArrowLeft, ArrowRight, Check, Copy, Crosshair, Globe, Loader2, Monitor, MousePointer2, RotateCw, X } from "lucide-react";
import type { BrowserElement } from "@/protocol/types";
import { useWorkflowStore, type ElementPickerOptions } from "@/store/useWorkflowStore";

interface Size { width: number; height: number }
interface Point { x: number; y: number }
type ElementStep = "parent" | number;

const SELECTION_LABEL_HEIGHT = 20;
const SELECTION_LABEL_GAP = 4;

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
  navigation: ElementStep[] = [],
): Promise<BrowserElement | null> {
  const response = await fetch(`/api/actuator/sessions/${sessionId}/pick-element`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...point, includeAttributes, navigation, collection: picker?.collection, relativeTo: picker?.relativeTo, frameChain: picker?.frameChain }),
    signal,
  });
  if (!response.ok) throw new Error(`元素检查失败（HTTP ${response.status}）`);
  return (await response.json()).element;
}

export function BrowserPreview() {
  const sessionId = useWorkflowStore((s) => s.sessionId);
  const serverOnline = useWorkflowStore((s) => s.actuatorOnline);
  const busy = useWorkflowStore((s) => s.isRunning || s.agentStreaming);
  const pickerActive = useWorkflowStore((s) => s.elementPickerActive);
  const pickerOptions = useWorkflowStore((s) => s.elementPickerOptions);
  const cancelElementPicker = useWorkflowStore((s) => s.cancelElementPicker);
  const frame = useWorkflowStore((s) => s.liveFrameBase64);
  const pageUrl = useWorkflowStore((s) => s.livePageUrl);

  const [url, setUrl] = useState("");
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState("");
  const [hoverEnabled, setHoverEnabled] = useState(true);
  const [hovered, setHovered] = useState<BrowserElement | null>(null);
  const [pinned, setPinned] = useState<BrowserElement | null>(null);
  const [selection, setSelection] = useState<{ point: Point; path: ElementStep[] } | null>(null);
  const [navigating, setNavigating] = useState(false);
  const [copied, setCopied] = useState("");
  const [stageSize, setStageSize] = useState<Size>({ width: 0, height: 0 });
  const [sourceSize, setSourceSize] = useState<Size>({ width: 0, height: 0 });
  const stageRef = useRef<HTMLDivElement>(null);
  const hoverTimer = useRef<number | null>(null);
  const hoverRequest = useRef<AbortController | null>(null);
  const clickRequest = useRef<AbortController | null>(null);
  const queuedPoint = useRef<Point | null>(null);
  const lastPoint = useRef<Point | null>(null);
  const scrollTimer = useRef<number | undefined>(undefined);
  const scrollDelta = useRef({ x: 0, y: 0 });

  const hasPicture = Boolean(frame && pageUrl && pageUrl !== "about:blank");
  const inspectEnabled = hoverEnabled || pickerActive;
  const canInspect = hasPicture && inspectEnabled && serverOnline && !busy;
  const element = canInspect ? pinned ?? hovered : null;
  const selector = element ? [...(element.frameChain ?? []), element.cssSelector].join(" › ") : "";
  const scale = sourceSize.width && sourceSize.height
    ? Math.min(stageSize.width / sourceSize.width, stageSize.height / sourceSize.height) : 0;

  useEffect(() => {
    setUrl(pageUrl && pageUrl !== "about:blank" ? pageUrl : "");
  }, [pageUrl]);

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
    return () => {
      cancelHover();
      clickRequest.current?.abort();
      clickRequest.current = null;
    };
  }, [frame, pageUrl, canInspect, cancelHover]);

  useEffect(() => () => window.clearTimeout(scrollTimer.current), []);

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
        const hit = await inspectPoint(sessionId, point, request.signal);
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
    if (busy || !serverOnline || clickRequest.current) return;
    const point = getImagePoint(event, sourceSize);
    if (!point) return;
    if (!inspectEnabled) { await performAction({ action: "click", ...point }); return; }
    if (!canInspect) return;
    cancelHover();
    const request = new AbortController();
    clickRequest.current = request;
    setError("");
    try {
      const hit = await inspectPoint(sessionId, point, request.signal, true, pickerOptions);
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
      const hit = await inspectPoint(sessionId, selection.point, request.signal, true, pickerOptions, path);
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

  const useSelection = () => {
    if (!pinned || navigating) return;
    const picker = useWorkflowStore.getState().onElementPicked;
    if (!picker) return;
    const message = picker(pinned);
    if (message) setError(message);
    else { setHoverEnabled(true); cancelElementPicker(); }
  };

  const performAction = async (action: { action: "click" | "scroll" | "back"; x?: number; y?: number; deltaX?: number; deltaY?: number }) => {
    const state = useWorkflowStore.getState();
    if (state.isRunning || state.agentStreaming || !state.actuatorOnline) return;
    state.setIsRunning(true);
    setError("");
    try {
      const response = await fetch(`/api/actuator/sessions/${sessionId}/preview-action`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(action),
      });
      if (!response.ok) throw new Error(`网页操作失败（HTTP ${response.status}）`);
      const result = await response.json();
      if (result.screenshotBase64) state.setLiveViewport(result.screenshotBase64, result.url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "网页操作失败。");
    } finally {
      state.setIsRunning(false);
    }
  };

  const onScrollPreview = (event: WheelEvent<HTMLDivElement>) => {
    const point = getImagePoint(event, sourceSize);
    if (!point || busy || !serverOnline) return;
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
    if (state.isRunning || state.agentStreaming || !state.actuatorOnline || (navigate && !address)) return;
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
      if (!data.screenshotBase64) throw new Error("浏览器暂未返回画面");
      state.setLiveViewport(data.screenshotBase64, data.dom?.url ?? data.url ?? target);
    } catch (err) {
      setError(err instanceof Error ? err.message : "浏览器预览更新失败");
    } finally {
      setOpening(false);
      state.setIsRunning(false);
    }
  };

  const copySelector = async () => {
    if (!element) return;
    const value = element.frameChain?.length
      ? JSON.stringify({ strategy: "css", selector: element.cssSelector, frameChain: element.frameChain }, null, 2)
      : element.cssSelector;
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
  const clearSelection = () => {
    clickRequest.current?.abort();
    clickRequest.current = null;
    setNavigating(false);
    setSelection(null);
    setPinned(null);
    setHovered(null);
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
          disabled={busy || !serverOnline || !url.trim()}>
          {opening ? <Loader2 size={15} className="animate-spin" /> : <ArrowRight size={15} />}
          <span>打开</span>
        </StudioButton>
        <StudioButton type="button" className="studio-button preview-inspect" aria-label="检查元素"
          title="悬停显示元素选择器" aria-pressed={inspectEnabled} disabled={pickerActive}
          onClick={() => setHoverEnabled(true)}>
          <Crosshair size={15} /><span>检查元素</span>
        </StudioButton>
        <StudioButton type="button" className="studio-button preview-inspect" aria-label="操作网页"
          title="点击链接、展开内容或滚动页面" aria-pressed={!inspectEnabled} disabled={pickerActive}
          onClick={() => setHoverEnabled(false)}><MousePointer2 size={15} /><span>操作网页</span></StudioButton>
      </form>
      {error && <div role="alert" className="preview-alert text-rose-300">{error}</div>}
      {pickerActive && <div className="preview-picker-note">
        <Crosshair size={14} /><span>{pickerOptions?.label || "点选网页元素，确认后填回节点"}</span>
        <StudioButton type="button" onClick={cancelElementPicker}>取消</StudioButton>
      </div>}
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
            {element && box && sourceSize.width > 0 && (
              <>
                <div className="preview-highlight" aria-hidden="true"
                  style={{ left: box.x * scale, top: box.y * scale, width: box.width * scale, height: box.height * scale }} />
                {!pinned && labelPosition && <span className="preview-selection-label" aria-hidden="true"
                  style={labelPosition}>{element.cssSelector}</span>}
              </>
            )}
          </div>
        ) : (
          <div className="preview-empty">
            <span className="node-symbol"><Monitor size={26} /></span>
            <strong>{serverOnline ? "打开网页开始预览" : "Actuator 未连接"}</strong>
            {serverOnline && <p>输入网址，或运行当前工作流。</p>}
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
              <section className="preview-element-summary" aria-label="选中元素概览">
                <div className="preview-summary-heading">
                  <h3>CSS 选择器</h3>
                  <StudioButton className="studio-icon-button" title={copied === selector ? "已复制" : "复制选择器"}
                    aria-label="复制详情中的选择器" onClick={() => void copySelector()}>
                    {copied === selector ? <Check size={14} /> : <Copy size={14} />}
                  </StudioButton>
                </div>
                <code className="preview-summary-selector">{selector}</code>
                <dl className="preview-summary-metrics">
                  <div><dt>匹配数量</dt><dd>{element.matchCount}</dd></div>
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
            {pickerActive && <div className="preview-selection-actions">
              <StudioButton className="studio-button primary-button" disabled={navigating}
                onClick={useSelection}>使用此元素</StudioButton>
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
                <code data-tooltip={selector}>{selector}</code>
              </div>
              <div className="preview-element-detail">
                <span>{element.matchCount} 匹配</span>
                <span>{elementSize}</span>
                {element.role && <span>{element.role}</span>}
                {element.text && <span className="truncate" data-tooltip={element.text}>{element.text}</span>}
              </div>
            </div>
            <StudioButton type="button" className="studio-icon-button" title="复制选择器" aria-label="复制选择器"
              onClick={() => void copySelector()}>{copied === selector ? <Check size={16} /> : <Copy size={15} />}</StudioButton>
            {pinned && <StudioButton type="button" className="studio-icon-button" title="取消固定" aria-label="取消固定"
              onClick={clearSelection}><X size={15} /></StudioButton>}
          </>
        ) : (
          <>
            <span>{!hasPicture ? "浏览器画面" : busy ? "正在更新画面" : inspectEnabled ? "悬停查看选择器，点击固定" : "可点击或滚动网页"}</span>
            {hasPicture && sourceSize.width > 0 && <code>{sourceSize.width} × {sourceSize.height}</code>}
          </>
        )}
      </div>
    </section>
  );
}

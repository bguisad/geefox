import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Image, ResizeBox } from "@arco-design/web-react";
import { AlertCircle, CheckCircle2, ListTree, Loader2, Table2, X, XCircle, ZoomIn } from "lucide-react";
import { Disclosure, DisclosureIndicator } from "@/components/ui/Disclosure";
import { JsonViewer } from "@/components/ui/JsonViewer";
import { DatasetInspector } from "@/components/debugger/DatasetInspector";
import { isAgentEditing, useWorkflowStore } from "@/store/useWorkflowStore";
import type { StepTrace } from "@/protocol/types";
import { readPreference, savePreference } from "@/engine/appearance";
import { StudioButton } from "@/components/ui/StudioButton";

function TraceScreenshot({ url }: { url: string }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  return <Disclosure defaultOpen label="执行时截图">
    <StudioButton ref={trigger} className="trace-screenshot" aria-label="查看执行截图大图"
      title="查看大图" onClick={() => setOpen(true)}>
      <img src={url} alt="" loading="lazy" />
      <span className="trace-screenshot-zoom" aria-hidden="true"><ZoomIn size={15} /></span>
    </StudioButton>
    <Image.Preview src={url} visible={open} closable={false} onVisibleChange={(visible) => { if (!visible) close(); }}
      imgAttributes={{ alt: "节点执行截图大图" }} actionsLayout={["zoomOut", "zoomIn", "originalSize", "fullScreen"]}
      extra={<StudioButton autoFocus className="studio-icon-button trace-screenshot-close" title="关闭截图查看器"
        aria-label="关闭截图查看器" onClick={(event) => { event.stopPropagation(); close(); }}><X size={18} /></StudioButton>} />
  </Disclosure>;
}

function TraceValues({
  trace,
  stepScreenshotsEnabled = true,
  onOpenScreenshotSettings,
  showDisabledScreenshotHint = false,
}: {
  trace: StepTrace;
  stepScreenshotsEnabled?: boolean;
  onOpenScreenshotSettings?: () => void;
  showDisabledScreenshotHint?: boolean;
}) {
  const preview = trace.inputPreview;
  return <div className="trace-values">
    {trace.error && <p className="text-rose-300 whitespace-pre-wrap break-words">{trace.error}</p>}
    {trace.pageUrl && <p className="break-all">{trace.pageUrl}</p>}
    {preview && <Disclosure defaultOpen label={`实际输入${trace.iteration != null ? ` · 第 ${trace.iteration + 1} 轮` : ""}`}>
      <JsonViewer data={preview} compact defaultExpandDepth={2} maxHeight={240} />
    </Disclosure>}
    {trace.output != null && <Disclosure defaultOpen label="输出"><JsonViewer data={trace.output} compact defaultExpandDepth={2} maxHeight={240} /></Disclosure>}
    {!!trace.children?.length && <Disclosure defaultOpen label={`内部步骤 · ${trace.children.length}`}>
      <div className="composite-trace">
        {trace.children.map((child, index) => <Disclosure key={index} defaultOpen={child.status === "error"}
          label={`${child.label}${child.iteration != null ? ` · 第 ${child.iteration + 1} 轮` : ""}${child.status === "error" ? " · 失败" : ""}`}>
          <TraceValues trace={child} />
        </Disclosure>)}
      </div>
    </Disclosure>}
    {trace.screenshotArtifact?.url ? (
      <TraceScreenshot url={trace.screenshotArtifact.url} />
    ) : (showDisabledScreenshotHint && !stepScreenshotsEnabled && trace.status !== "running") ? (
      <Disclosure defaultOpen label="执行时截图">
        <div className="trace-screenshot-disabled">
          <span>当前未开启执行时截图，可前往设置。</span>
          {onOpenScreenshotSettings && (
            <StudioButton type="button" className="studio-button" onClick={onOpenScreenshotSettings}>
              去设置
            </StudioButton>
          )}
        </div>
      </Disclosure>
    ) : null}
  </div>;
}

function TraceInspector({
  trace,
  onInspect,
  stepScreenshotsEnabled = true,
  onOpenScreenshotSettings,
}: {
  trace: StepTrace;
  onInspect: () => void;
  stepScreenshotsEnabled?: boolean;
  onOpenScreenshotSettings?: () => void;
}) {
  const busy = useWorkflowStore((s) => s.isRunning || isAgentEditing(s));
  const nodeExists = useWorkflowStore((s) => s.workflow.nodes.some((node) => node.id === trace.nodeId));
  const [running, setRunning] = useState(false);
  const [replayed, setReplayed] = useState<{ trace: StepTrace; pageRecovery: string } | null>(null);
  const [error, setError] = useState("");
  const checkpoint = (step: StepTrace): string | undefined =>
    step.checkpointId ?? step.children?.filter(child => child.status === "error").map(checkpoint).find(Boolean) ?? undefined;
  const checkpointId = checkpoint(trace);

  const replay = async () => {
    const state = useWorkflowStore.getState();
    if (!checkpointId || state.isRunning || isAgentEditing(state)) return;
    state.setIsRunning(true);
    setRunning(true);
    setError("");
    setReplayed(null);
    try {
      const response = await fetch("/api/actuator/sessions/" + state.sessionId + "/replay-step", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nodeId: trace.nodeId, checkpointId, workflow: state.workflow }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "复验请求失败。");
      setReplayed(result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "复验失败。");
    } finally {
      state.setIsRunning(false);
      setRunning(false);
    }
  };

  return <section aria-label="步骤详情" className="trace-inspector">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">{trace.label}{trace.iteration != null && " · 第 " + (trace.iteration + 1) + " 轮"}</h3>
      {nodeExists && <StudioButton type="button" className="studio-button" onClick={onInspect}>查看节点参数</StudioButton>}
    </header>
    <TraceValues
      trace={trace}
      stepScreenshotsEnabled={stepScreenshotsEnabled}
      onOpenScreenshotSettings={onOpenScreenshotSettings}
      showDisabledScreenshotHint
    />
    {checkpointId && nodeExists && <StudioButton type="button" className="studio-button" disabled={busy} onClick={() => void replay()}>
      {running && <Loader2 size={13} className="animate-spin" />}从失败处单步复验
    </StudioButton>}
    {error && <p role="alert" className="text-rose-300">{error}</p>}
    {replayed && <div className="trace-replay">
      <strong>单步复验 · {replayed.trace.status === "success" ? "通过" : "失败"}</strong>
      <p>{replayed.pageRecovery === "live" ? "使用原页面" : "从原地址重新打开页面"}</p>
      <TraceValues
        trace={replayed.trace}
        stepScreenshotsEnabled={stepScreenshotsEnabled}
        onOpenScreenshotSettings={onOpenScreenshotSettings}
        showDisabledScreenshotHint
      />
    </div>}
  </section>;
}

export function LiveDebugDock({
  visible,
  readOnly = false,
  stepScreenshotsEnabled = true,
  onOpenScreenshotSettings,
}: {
  visible: boolean;
  readOnly?: boolean;
  stepScreenshotsEnabled?: boolean;
  onOpenScreenshotSettings?: () => void;
}) {
  const open = useWorkflowStore((s) => s.bottomDockOpen);
  const tab = useWorkflowStore((s) => s.bottomDockTab);
  const setOpen = useWorkflowStore((s) => s.setBottomDockOpen);
  const setTab = useWorkflowStore((s) => s.setBottomDockTab);
  const sessionId = useWorkflowStore((s) => s.sessionId);
  const actuatorOnline = useWorkflowStore((s) => s.actuatorOnline);
  const traces = useWorkflowStore((s) => s.traces);
  const datasets = useWorkflowStore((s) => s.datasets);
  const runFromAgent = useWorkflowStore((s) => s.runFromAgent);
  const handleActuatorEvent = useWorkflowStore((s) => s.handleActuatorEvent);
  const selectedTrace = useWorkflowStore((s) => s.selectedTrace);
  const selectTrace = useWorkflowStore((s) => s.selectTrace);
  const traceAutoFollow = useWorkflowStore((s) => s.traceAutoFollow);
  const setTraceAutoFollow = useWorkflowStore((s) => s.setTraceAutoFollow);
  const isRunning = useWorkflowStore((s) => s.isRunning);
  const agentEditing = useWorkflowStore(isAgentEditing);
  const stale = useWorkflowStore((s) => s.runSource !== null && s.runSource !== s.workflow);
  const trace = selectedTrace === null ? null : traces[selectedTrace];
  const failures = traces.filter((step) => step.status === "error");
  const dock = useRef<HTMLDivElement>(null);
  const traceListRef = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(() => Number(readPreference("debug-height")) || 300);
  const [maxHeight, setMaxHeight] = useState(480);
  const minHeight = Math.min(150, maxHeight);
  const clampHeight = (value: number) => Math.max(minHeight, Math.min(maxHeight, Math.round(value)));
  const adjustHeight = (value: number) => {
    const next = clampHeight(value);
    setHeight(next);
    savePreference("debug-height", String(next));
  };

  useLayoutEffect(() => {
    const element = dock.current;
    const workspace = element?.closest<HTMLElement>(".studio-workspace");
    if (!element || !workspace) return;
    const measure = () => {
      const bounds = workspace.getBoundingClientRect();
      const reservedHeight = bounds.width <= 460 ? 405 : 200;
      setMaxHeight(Math.max(100, Math.floor(Math.min(bounds.height - reservedHeight, bounds.height * 0.62))));
      const handle = element.querySelector(".debug-launcher")?.getBoundingClientRect();
      const clearance = open && visible && handle ? element.getBoundingClientRect().bottom - handle.bottom : 0;
      workspace.style.setProperty("--debug-clearance", clearance + "px");
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(workspace);
    observer.observe(element);
    return () => {
      observer.disconnect();
      workspace.style.removeProperty("--debug-clearance");
    };
  }, [open, visible]);

  useEffect(() => {
    if (!open || tab !== "traces" || !traceAutoFollow || !traceListRef.current) return;
    traceListRef.current.scrollTop = traceListRef.current.scrollHeight;
  }, [open, tab, traceAutoFollow, traces.length, selectedTrace]);

  useEffect(() => {
    if (!actuatorOnline) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    let socket: WebSocket;
    let retry: number;
    const connect = () => {
      socket = new WebSocket(proto + "//" + window.location.host + "/ws/actuator/sessions/" + sessionId);
      socket.onmessage = (msg) => {
        try { handleActuatorEvent(JSON.parse(msg.data)); }
        catch { /* Ignore malformed events. */ }
      };
      socket.onclose = () => { retry = window.setTimeout(connect, 2000); };
    };
    connect();
    const keepAlive = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) socket.send("ping");
    }, 15000);
    return () => {
      clearInterval(keepAlive);
      clearTimeout(retry);
      socket.onclose = null;
      socket.onmessage = null;
      socket.close(useWorkflowStore.getState().sessionId === sessionId ? 1000 : 4001);
    };
  }, [actuatorOnline, sessionId, handleActuatorEvent]);

  const datasetEntries = Object.entries(datasets);
  const totalRows = datasetEntries.reduce((sum, [, rows]) => sum + rows.length, 0);
  const tabs = [
    { id: "traces", label: "执行轨迹 (" + traces.length + ")", compact: "轨迹 " + traces.length, icon: ListTree },
    { id: "datasets", label: "采集数据集 (" + totalRows + ")", compact: "数据 " + totalRows, icon: Table2 },
  ] as const;

  const toggleDock = () => {
    const failed = traces.findIndex((step) => step.status === "error");
    if (!open && failed >= 0) selectTrace(failed);
    else setOpen(!open);
  };

  return <div ref={dock} className="floating-debug" hidden={!visible}>
    {open && <div id="workflow-debug-panel" className="debug-panel-frame" data-canvas-obstacle>
    <ResizeBox className="debug-dock floating-panel"
    height={clampHeight(height)} directions={["top"]}
    onMoving={(_event, size) => setHeight(clampHeight(size.height))}
    onMovingEnd={() => savePreference("debug-height", String(clampHeight(height)))}
    resizeTriggers={{ top: <div className="debug-resize-grip" role="separator" aria-label="调整调试台高度"
      aria-orientation="horizontal" aria-valuemin={minHeight} aria-valuemax={maxHeight} aria-valuenow={clampHeight(height)} tabIndex={0}
      onKeyDown={(event) => {
        if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
        event.preventDefault();
        adjustHeight(clampHeight(height) + (event.key === "ArrowUp" ? 24 : -24));
      }}><span /></div> }}>
    <div className="debug-heading flex h-10 shrink-0 items-center gap-2 border-b border-slate-800 px-2.5">
      <div className="debug-tabs flex items-center gap-1">
        {tabs.map(({ id, label, compact, icon: Icon }) => (
          <StudioButton key={id} type="button" onClick={() => setTab(id)} aria-label={label} aria-pressed={tab === id}
            className="debug-tab studio-button">
            <Icon size={14} /><span className="debug-tab-full">{label}</span><span className="debug-tab-compact">{compact}</span>
          </StudioButton>
        ))}
      </div>
      {(isRunning || agentEditing) && tab === "traces" && traces.length > 0 && (
        <StudioButton
          type="button"
          className="studio-button debug-follow-toggle"
          aria-pressed={traceAutoFollow}
          title={traceAutoFollow ? "当前自动选中最新执行轨迹（点击历史步骤可暂停跟随）" : "恢复自动选中最新执行轨迹"}
          onClick={() => setTraceAutoFollow(!traceAutoFollow)}
        >
          <span>{traceAutoFollow ? "跟随最新" : "恢复跟随最新"}</span>
        </StudioButton>
      )}
      {runFromAgent && <span className="debug-agent-source">GeeFox Agent 试跑</span>}
    </div>
      {readOnly
        ? <p className="debug-snapshot-notice">当前为任务执行时快照</p>
        : stale && <p className="debug-stale">流程已编辑，以下是改动前的运行结果。</p>}
      {tab === "traces" ? (
        traces.length ? (
          <div className={"trace-layout " + (trace ? "trace-layout-selected" : "")}>
            <div ref={traceListRef} className="trace-list" aria-label="步骤列表">
              {traces.map((step, index) => {
                const Icon = step.status === "running" ? Loader2
                  : step.status === "success" ? CheckCircle2 : step.status === "skipped" ? AlertCircle : XCircle;
                const statusClass = { running: "animate-spin text-blue-300", success: "text-emerald-300",
                  skipped: "text-amber-300", error: "text-rose-300" }[step.status];
                return <StudioButton key={index} type="button" className="trace-row" aria-pressed={selectedTrace === index}
                  onClick={() => selectTrace(index)} title={step.error || step.label}>
                  <Icon size={14} className={statusClass} aria-hidden="true" />
                  <span>{step.label}</span>
                  {step.iteration != null && <small>第 {step.iteration + 1} 轮</small>}
                  <small>{step.status === "running" ? "运行中" : Math.round(step.durationMs) + " ms"}</small>
                </StudioButton>;
              })}
            </div>
            {trace && <TraceInspector
              key={selectedTrace}
              trace={trace}
              stepScreenshotsEnabled={stepScreenshotsEnabled}
              onOpenScreenshotSettings={onOpenScreenshotSettings}
              onInspect={() => {
                useWorkflowStore.getState().focusNode(trace.nodeId, true);
              }}
            />}
          </div>
        ) : <p className="p-4 text-xs text-slate-400">运行流程后可查看每个步骤的耗时、输入和输出。</p>
      ) : datasetEntries.length ? (
        <div className="dataset-body">
          {datasetEntries.map(([name, rows]) => (
            <DatasetInspector key={name} name={name} rows={rows} traces={traces} onTrace={selectTrace} />
          ))}
        </div>
      ) : <p className="p-4 text-xs text-slate-400">暂无数据。连接「标准结果输出」节点后可在这里检查记录。</p>}
    </ResizeBox></div>}
    <StudioButton className="debug-launcher floating-panel" data-canvas-obstacle onClick={toggleDock}
      aria-label={open ? "收起调试台" : "展开调试台"} aria-expanded={open}
      aria-controls={open ? "workflow-debug-panel" : undefined}
      title={failures.length ? failures.length + " 个步骤失败" : undefined}>
      <DisclosureIndicator />
      调试台
      {!!failures.length && <span className="debug-failure" aria-label={failures.length + " 个步骤失败"} />}
    </StudioButton>
  </div>;
}

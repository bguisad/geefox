import { StudioButton } from "@/components/ui/StudioButton";
import { useEffect, useState, type FormEvent } from "react";
import { Input, Modal } from "@arco-design/web-react";
import { FlaskConical, Loader2, Play, Square } from "lucide-react";
import { readSse } from "@/engine/sse";
import { isAgentEditing, useWorkflowStore } from "@/store/useWorkflowStore";
import type { FieldSchema, StepTrace } from "@/protocol/types";

type RunMode = "sample" | "full";
export type RunFeedback = {
  workflowId: string;
  state: "running" | "success" | "stopped" | "error";
  title: string;
  detail?: string;
  rows?: number;
  durationMs?: number;
};

function readInputs(data: FormData, fields: FieldSchema[]) {
  const result: Record<string, unknown> = {};
  for (const field of fields) {
    const raw = String(data.get(`input-${field.name}`) ?? "");
    if (!raw && !field.required) continue;
    if (field.type === "boolean") result[field.name] = raw === "true";
    else if (field.type === "number") result[field.name] = Number(raw);
    else if (["object", "array", "any"].includes(field.type)) {
      try {
        const parsed = JSON.parse(raw);
        if (field.type === "array" && !Array.isArray(parsed)) throw new Error();
        if (field.type === "object" && (!parsed || typeof parsed !== "object" || Array.isArray(parsed))) throw new Error();
        result[field.name] = parsed;
      } catch {
        throw new Error(`「${field.name}」需要有效的 ${field.type === "array" ? "JSON 数组" : field.type === "object" ? "JSON 对象" : "JSON 值"}。`);
      }
    } else result[field.name] = raw;
  }
  return result;
}

type FeedbackListener = (feedback: RunFeedback | null) => void;
let activeFeedbackListener: FeedbackListener | null = null;

function notifyRunFeedback(feedback: RunFeedback | null) {
  activeFeedbackListener?.(feedback);
}

async function runWorkflowInStore(runMode: RunMode, inputs: Record<string, unknown> = {}, sampleLimit = 5) {
  const initialState = useWorkflowStore.getState();
  if (initialState.isRunning || initialState.manualRunWorkflowId || initialState.manualRun || isAgentEditing(initialState) || !initialState.actuatorOnline) return;
  const id = crypto.randomUUID();
  const launchWorkflow = initialState.workflow;
  const workflowId = launchWorkflow.id;
  const isActiveWorkflow = () => useWorkflowStore.getState().workflow.id === workflowId;
  const notify = (feedback: Omit<RunFeedback, "workflowId">) => notifyRunFeedback({ ...feedback, workflowId });

  initialState.resetRunState();
  initialState.setManualRun(workflowId);
  initialState.setManualRunState({ id, workflowId, mode: runMode, ready: false });
  useWorkflowStore.setState({
    bottomDockTab: "traces",
    traceAutoFollow: true,
    ...(initialState.centerView === "flow" ? { bottomDockOpen: true } : {}),
  });

  const title = runMode === "sample" ? "样本试跑" : "正式运行";
  notify({ state: "running", title: `${title}中`, detail: runMode === "sample" ? `每个数据集最多 ${sampleLimit} 条` : undefined });
  try {
    const response = await fetch("/api/actuator/runs/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        workflow: launchWorkflow, sessionId: initialState.sessionId, inputs, requestId: id,
        captureStepInputs: true, ...(runMode === "sample" ? { sampleLimit } : {}),
      }),
    });
    if (!response.ok || !response.body) throw new Error(`运行启动失败（HTTP ${response.status}）`);
    for await (const frame of readSse(response.body)) {
      const store = useWorkflowStore.getState();
      if (frame.event === "trace") {
        store.handleActuatorEvent(frame.data);
        if (frame.data.event === "run.started") {
          store.setManualRunState({ id, workflowId, mode: runMode, ready: true, stopping: store.manualRun?.stopping });
        }
        if (frame.data.event === "node.started" && frame.data.label) {
          notify({ state: "running", title: `${title}中`, detail: frame.data.label });
        }
      } else if (frame.event === "error") throw new Error(frame.data.error || "执行连接失败。");
      else if (frame.event === "result") {
        const result = frame.data;
        store.applyRunResult(result, launchWorkflow);
        const traces: StepTrace[] = result.traces ?? [];
        const firstFailure = traces.findIndex((trace) => trace.status === "error");
        if (result.status === "failed") {
          if (isActiveWorkflow()) {
            if (firstFailure >= 0) store.selectTrace(firstFailure, { manual: false });
            else store.setBottomDockTab("traces");
          }
          notify({ state: "error", title: runMode === "sample" ? "试跑失败" : "运行失败", detail: result.error || "请查看执行轨迹。" });
        } else {
          const rows = Object.values((result.datasets ?? {}) as Record<string, unknown[]>).reduce((sum, records) => sum + records.length, 0);
          if (isActiveWorkflow()) store.setBottomDockTab(rows ? "datasets" : "traces");
          notify(result.status === "stopped"
            ? { state: "stopped", title: "运行已停止", detail: `已保留 ${rows} 条数据` }
            : { state: "success", title: runMode === "sample" ? "试跑完成" : "执行完成",
                rows, durationMs: Math.round(result.durationMs) });
        }
        return;
      }
    }
    throw new Error("连接在收到执行结果前结束。");
  } catch (error) {
    notify({ state: "error", title: "运行失败", detail: error instanceof Error ? error.message : "无法连接 Actuator" });
  } finally {
    const store = useWorkflowStore.getState();
    store.setManualRun(null);
    store.setManualRunState(null);
  }
}

async function stopActiveWorkflowRun() {
  const store = useWorkflowStore.getState();
  const run = store.manualRun;
  if (!run?.ready || run.stopping) return;
  const { id, workflowId } = run;
  store.setManualRunState({ ...run, stopping: true });
  try {
    const response = await fetch(`/api/actuator/runs/${id}/stop`, { method: "POST" });
    if (!response.ok) throw new Error(`停止请求失败（HTTP ${response.status}）`);
  } catch (error) {
    notifyRunFeedback({ state: "error", workflowId, title: "停止请求失败", detail: error instanceof Error ? error.message : undefined });
    const latest = useWorkflowStore.getState();
    if (latest.manualRun?.id === id) latest.setManualRunState({ ...latest.manualRun, stopping: false });
  }
}

export function WorkflowRunControls({ onFeedback }: { onFeedback: (feedback: RunFeedback | null) => void }) {
  const inputFields = useWorkflowStore((s) => s.workflow.inputs);
  const run = useWorkflowStore((s) => s.manualRun);
  const enabled = useWorkflowStore((s) => !s.isRunning && !isAgentEditing(s) && s.actuatorOnline && s.workflow.nodes.length > 0);
  const [configOpen, setConfigOpen] = useState(false);
  const [mode, setMode] = useState<RunMode>("sample");
  const [launchError, setLaunchError] = useState("");

  useEffect(() => {
    activeFeedbackListener = onFeedback;
    return () => {
      if (activeFeedbackListener === onFeedback) activeFeedbackListener = null;
    };
  }, [onFeedback]);

  const openConfig = (kind: RunMode) => {
    if (kind === "full" && !inputFields.length) { void runWorkflowInStore(kind); return; }
    setLaunchError("");
    setMode(kind);
    setConfigOpen(true);
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    try {
      const inputs = readInputs(data, inputFields);
      setConfigOpen(false);
      void runWorkflowInStore(mode, inputs, Number(data.get("sampleLimit") || 5));
    } catch (error) {
      setLaunchError(error instanceof Error ? error.message : "请输入有效参数。");
    }
  };

  return <>
    <StudioButton type="button" className="studio-button sample-run" aria-label="样本试跑" title="样本试跑"
      disabled={!enabled || Boolean(run)} onClick={() => openConfig("sample")}>
      <FlaskConical size={15} /><span>样本试跑</span>
    </StudioButton>
    {run ? (
      <StudioButton type="button" className="studio-button run-stop" disabled={!run.ready || run.stopping} onClick={() => void stopActiveWorkflowRun()}>
        {run.stopping ? <Loader2 size={14} className="animate-spin" /> : <Square size={14} />}
        <span>{run.stopping ? "正在停止" : "停止运行"}</span>
      </StudioButton>
    ) : (
      <StudioButton type="button" className="studio-button primary-button" aria-label="运行完整流程"
        disabled={!enabled} onClick={() => openConfig("full")}><Play size={15} fill="currentColor" /><span>运行</span></StudioButton>
    )}
    <Modal visible={configOpen} title={mode === "sample" ? "样本试跑" : "正式运行"}
      className="workbench-modal" footer={null} unmountOnExit onCancel={() => setConfigOpen(false)}>
      <form key={mode} onSubmit={submit} className="space-y-4">
        {mode === "sample" && <>
          <label className="run-input">每个数据集的记录上限<Input name="sampleLimit" type="number" min={1} max={50} defaultValue="5" required /></label>
          <p className="text-xs text-slate-400">循环按相同上限试跑。结果仅在工作台预览，输出节点的文件导出和 Webhook 已关闭。</p>
        </>}
        {inputFields.map((field) => (
          <label key={field.name} className="run-input">
            <span>{field.name}{field.required && " *"}{field.description && <small>{field.description}</small>}</span>
            {field.type === "boolean" ? (
              <select name={`input-${field.name}`} defaultValue={field.default == null ? "" : String(field.default)} required={field.required}>
                <option value="">使用流程默认值</option><option value="true">是</option><option value="false">否</option>
              </select>
            ) : ["object", "array", "any"].includes(field.type) ? (
              <Input.TextArea name={`input-${field.name}`} rows={2} defaultValue={JSON.stringify(field.default) ?? ""} required={field.required} />
            ) : (
              <Input name={`input-${field.name}`} type={field.type === "number" ? "number" : "text"} step={field.type === "number" ? "any" : undefined}
                defaultValue={field.default == null ? "" : String(field.default)} required={field.required} />
            )}
          </label>
        ))}
        {launchError && <p className="text-xs text-rose-300" role="alert">{launchError}</p>}
        <div className="flex justify-end gap-2">
          <StudioButton type="button" className="studio-button" onClick={() => setConfigOpen(false)}>取消</StudioButton>
          <StudioButton type="submit" className="studio-button primary-button">{mode === "sample" ? "开始试跑" : "确认运行"}</StudioButton>
        </div>
      </form>
    </Modal>
  </>;
}

import { create } from "zustand";
import {
  BrowserElement,
  GFlowEdge,
  GFlowNode,
  GFlowWorkflow,
  GraphPatchOp,
  NODE_LIBRARY_MAP,
  NODE_SPEC_MAP,
  RunReceipt,
  StepTrace,
} from "@/protocol/types";
import { layoutGFlowNodes } from "@/engine/autoLayout";
import { restoreDraft } from "@/engine/workflowDrafts";

export type NodeExecStatus = "idle" | "running" | "success" | "error" | "skipped";
export type ElementPickerOptions = { label?: string; collection?: boolean; relativeTo?: string; frameChain?: string[] };
export type NodeConnection = { sourceId: string; handle?: string } | { targetId: string; handle?: string };

interface WorkflowState {
  workflow: GFlowWorkflow;
  past: GFlowWorkflow[];
  future: GFlowWorkflow[];
  selectedNodeId: string | null;
  nodeFocus: { id: string; automatic?: boolean; creation?: boolean } | null;
  agentNodeCreatedAt: Readonly<Record<string, number>>;
  autoFollow: boolean;
  inspectorOpen: boolean;
  collapsedContainers: ReadonlySet<string>;
  centerView: "flow" | "browser";
  layoutRevision: number;
  bottomDockOpen: boolean;
  bottomDockTab: "traces" | "datasets";

  // Live Actuator session & execution state
  sessionId: string;
  actuatorOnline: boolean;
  agentOnline: boolean;
  agentStreaming: boolean;
  isRunning: boolean;
  nodeStatuses: Record<string, NodeExecStatus>;
  loopIterations: Record<string, number>;
  nodeDurations: Record<string, number>;
  nodeErrors: Record<string, string>;
  pinnedSamples: Record<string, any>;
  traces: StepTrace[];
  datasets: Record<string, any[]>;
  runSource: GFlowWorkflow | null;
  runFromAgent: boolean;
  activeAgentRunId: string | null;
  selectedTrace: number | null;
  liveFrameBase64: string | null;
  livePageUrl: string;
  elementPickerActive: boolean;
  elementPickerOptions: ElementPickerOptions | null;
  onElementPicked: ((element: BrowserElement) => string | void) | null;

  // Actions
  setSelectedNodeId: (id: string | null, inspect?: boolean) => void;
  focusNode: (id: string, inspect?: boolean) => void;
  followBrowser: () => void;
  setAutoFollow: (follow: boolean) => void;
  selectTrace: (index: number) => void;
  setInspectorOpen: (open: boolean) => void;
  toggleContainer: (id: string) => void;
  setCenterView: (view: "flow" | "browser") => void;
  setBottomDockOpen: (open: boolean) => void;
  setBottomDockTab: (tab: "traces" | "datasets") => void;
  setServiceHealth: (actuator: boolean, agent: boolean) => void;
  setAgentStreaming: (streaming: boolean) => void;

  loadWorkflow: (wf: GFlowWorkflow) => void;
  clearCanvas: () => void;
  checkpointWorkflow: () => void;
  undo: () => void;
  redo: () => void;
  autoLayout: () => void;
  applyCanvasEdit: (edit: { positions: Map<string, GFlowNode["position"]>; edges: GFlowEdge[] }) => void;

  addNode: (
    type: string,
    position: { x: number; y: number },
    parentId?: string | null,
    connection?: NodeConnection,
    spliceEdgeId?: string,
  ) => string;
  updateNodeDimensions: (id: string, width: number, height: number) => void;
  updateNodeLabel: (id: string, label: string) => void;
  renameNodeSlug: (id: string, newSlug: string) => void;
  updateNodeConfig: (id: string, patch: Record<string, any>) => void;
  updateNodePolicy: (id: string, patch: Record<string, any>) => void;
  removeNode: (id: string) => void;

  addEdge: (source: string, target: string, sourceHandle?: string, targetHandle?: string) => void;
  removeEdge: (edgeId: string) => void;
  updateWorkflowMeta: (patch: Partial<Pick<GFlowWorkflow, "name" | "description" | "inputs" | "stateSchema">>) => void;

  applyGraphPatches: (patches: GraphPatchOp[], options?: { checkpoint?: boolean; fresh?: boolean; focusId?: string }) => void;

  // Execution & Viewport mutations
  resetRunState: () => void;
  setIsRunning: (running: boolean) => void;
  handleActuatorEvent: (evt: any) => void;
  applyRunResult: (res: RunReceipt, runSource?: GFlowWorkflow, fromAgent?: boolean) => void;
  recordStepTraces: (traces: StepTrace[]) => void;
  setLiveViewport: (frameBase64: string | null, url?: string) => void;
  startElementPicker: (cb: (element: BrowserElement) => string | void, options?: ElementPickerOptions) => void;
  cancelElementPicker: () => void;
}

function cloneWf(wf: GFlowWorkflow): GFlowWorkflow {
  return JSON.parse(JSON.stringify(wf));
}

function makeUniqueSlug(base: string, identifiers: string[]): string {
  const clean = base.replace(/[^a-zA-Z0-9_]/g, "_") || "step";
  const used = new Set(identifiers);
  if (!used.has(clean)) return clean;
  let idx = 2;
  while (used.has(`${clean}_${idx}`)) idx++;
  return `${clean}_${idx}`;
}

function refactorSlugInValue(val: any, oldSlug: string, newSlug: string): any {
  if (typeof val === "string") {
    const tokenRe = new RegExp(`(\\{\\{\\s*)${oldSlug}(?=\\.|\\s|\\}\\})`, "g");
    return val.replace(tokenRe, `$1${newSlug}`);
  }
  if (Array.isArray(val)) {
    return val.map((item) => refactorSlugInValue(item, oldSlug, newSlug));
  }
  if (val && typeof val === "object") {
    const next: Record<string, any> = {};
    for (const [k, v] of Object.entries(val)) {
      if (val.$kind === "ref" && k === "path" && typeof v === "string") {
        if (v === oldSlug) next[k] = newSlug;
        else if (v.startsWith(`${oldSlug}.`)) next[k] = `${newSlug}.${v.slice(oldSlug.length + 1)}`;
        else next[k] = v;
      } else if (val.$kind === "expr" && k === "expr" && typeof v === "string") {
        const wordRe = new RegExp(`\\b${oldSlug}\\b`, "g");
        next[k] = v.replace(wordRe, newSlug);
      } else {
        next[k] = refactorSlugInValue(v, oldSlug, newSlug);
      }
    }
    return next;
  }
  return val;
}

function newWorkflow(): GFlowWorkflow {
  return {
    version: "1.0",
    id: `wf_${crypto.randomUUID()}`,
    name: "新建爬虫编排规则",
    description: "",
    inputs: [],
    stateSchema: [{ name: "items", type: "array", initialValue: [] }],
    nodes: [],
    edges: [],
  };
}

const initialWorkflow = restoreDraft() ?? newWorkflow();

function subtreeIds(nodes: GFlowNode[], rootId: string) {
  const children = new Map<string, string[]>();
  for (const node of nodes) {
    if (!node.parentId) continue;
    const siblings = children.get(node.parentId) ?? [];
    siblings.push(node.id);
    children.set(node.parentId, siblings);
  }
  const ids = new Set<string>();
  const pending = [rootId];
  while (pending.length) {
    const id = pending.pop()!;
    if (ids.has(id)) continue;
    ids.add(id);
    pending.push(...(children.get(id) ?? []));
  }
  return ids;
}

function workflowRunState() {
  return {
    nodeFocus: null,
    agentNodeCreatedAt: {},
    nodeStatuses: {},
    loopIterations: {},
    nodeDurations: {},
    nodeErrors: {},
    pinnedSamples: {},
    traces: [],
    datasets: {},
    runSource: null,
    runFromAgent: false,
    activeAgentRunId: null,
    selectedTrace: null,
  };
}

let lastFormEdit: { key: string; at: number; workflow: GFlowWorkflow } | null = null;

function editForm(state: WorkflowState, key: string, workflow: GFlowWorkflow): Partial<WorkflowState> {
  const now = Date.now();
  const sameEdit = lastFormEdit?.key === key && lastFormEdit.workflow === state.workflow
    && now - lastFormEdit.at < 800;
  lastFormEdit = { key, at: now, workflow };
  return { workflow, future: [], ...(sameEdit ? {} : { past: [...state.past.slice(-30), state.workflow] }) };
}

export const useWorkflowStore = create<WorkflowState>((set, get) => ({
  workflow: initialWorkflow,
  past: [],
  future: [],
  selectedNodeId: initialWorkflow.nodes.find((node) => !NODE_SPEC_MAP[node.type]?.isEntry)?.id ?? initialWorkflow.nodes[0]?.id ?? null,
  nodeFocus: null,
  agentNodeCreatedAt: {},
  autoFollow: true,
  inspectorOpen: false,
  collapsedContainers: new Set(),
  centerView: "flow",
  layoutRevision: 0,
  bottomDockOpen: false,
  bottomDockTab: "traces",

  sessionId: `live_${Math.random().toString(36).slice(2, 9)}`,
  actuatorOnline: false,
  agentOnline: false,
  agentStreaming: false,
  isRunning: false,
  nodeStatuses: {},
  loopIterations: {},
  nodeDurations: {},
  nodeErrors: {},
  pinnedSamples: {},
  traces: [],
  datasets: {},
  runSource: null,
  runFromAgent: false,
  activeAgentRunId: null,
  selectedTrace: null,
  liveFrameBase64: null,
  livePageUrl: "",
  elementPickerActive: false,
  elementPickerOptions: null,
  onElementPicked: null,

  setSelectedNodeId: (id, inspect = true) =>
    set((s) => ({
      selectedNodeId: id,
      inspectorOpen: Boolean(id && inspect),
      nodeFocus: null,
      ...(id !== s.selectedNodeId ? { elementPickerActive: false, elementPickerOptions: null, onElementPicked: null } : {}),
    })),
  focusNode: (id, inspect = false) => {
    const state = get();
    const nodes = new Map(state.workflow.nodes.map((node) => [node.id, node]));
    const node = nodes.get(id);
    if (!node) return;
    const collapsed = new Set(state.collapsedContainers);
    for (let parent = node.parentId; parent; parent = nodes.get(parent)?.parentId) collapsed.delete(parent);
    if (collapsed.size !== state.collapsedContainers.size) set({ collapsedContainers: collapsed });
    get().setCenterView("flow");
    get().setSelectedNodeId(id, inspect);
    set({ nodeFocus: { id } });
  },
  followBrowser: () => set((s) => s.autoFollow ? {
    centerView: "browser", bottomDockOpen: false, nodeFocus: null,
  } : s),
  setAutoFollow: (autoFollow) => set((s) => ({
    autoFollow, ...(autoFollow || !s.nodeFocus?.automatic ? {} : { nodeFocus: null }),
  })),
  selectTrace: (index) => {
    const trace = get().traces[index];
    if (!trace) return;
    set({ selectedTrace: index, bottomDockTab: "traces", bottomDockOpen: true });
    get().focusNode(trace.nodeId);
  },
  setInspectorOpen: (inspectorOpen) => set({ inspectorOpen }),
  toggleContainer: (id) => set((s) => {
    const collapsedContainers = new Set(s.collapsedContainers);
    if (!collapsedContainers.delete(id)) collapsedContainers.add(id);
    return { collapsedContainers };
  }),
  setCenterView: (view) => set((state) => ({
    centerView: view,
    ...(view === "browser" && view !== state.centerView ? { bottomDockOpen: false, nodeFocus: null } : {}),
    ...(view === "flow" ? { elementPickerActive: false, elementPickerOptions: null, onElementPicked: null } : {}),
  })),
  setBottomDockOpen: (open) => set({ bottomDockOpen: open }),
  setBottomDockTab: (tab) => set({ bottomDockTab: tab, bottomDockOpen: true }),
  setServiceHealth: (actuator, agent) => set({ actuatorOnline: actuator, agentOnline: agent }),
  setAgentStreaming: (streaming) => set({ agentStreaming: streaming, ...(!streaming && { activeAgentRunId: null }) }),

  loadWorkflow: (wf) =>
    set((s) => ({
      past: [...s.past.slice(-30), cloneWf(s.workflow)],
      future: [],
      workflow: cloneWf(wf),
      selectedNodeId: wf.nodes[0]?.id || null,
      inspectorOpen: false,
      collapsedContainers: new Set(),
      elementPickerActive: false,
      elementPickerOptions: null,
      onElementPicked: null,
      ...workflowRunState(),
    })),

  clearCanvas: () =>
    set((s) => {
      const startSpec = NODE_SPEC_MAP["flow.start"];
      const fresh: GFlowWorkflow = {
        ...newWorkflow(),
        nodes: [
          {
            id: "start",
            slug: "start",
            type: "flow.start",
            label: startSpec.label,
            position: { x: 80, y: 180 },
            config: JSON.parse(JSON.stringify(startSpec.defaultConfig)),
          },
        ],
      };
      return {
        past: [...s.past.slice(-30), cloneWf(s.workflow)],
        future: [],
        workflow: fresh,
        selectedNodeId: "start",
        inspectorOpen: false,
        collapsedContainers: new Set(),
        ...workflowRunState(),
      };
    }),

  checkpointWorkflow: () =>
    set((s) => ({ past: [...s.past.slice(-30), s.workflow], future: [] })),

  undo: () =>
    set((s) => {
      if (s.past.length === 0) return s;
      const prev = s.past[s.past.length - 1];
      return {
        workflow: prev,
        ...(prev.id !== s.workflow.id ? workflowRunState() : {}),
        selectedNodeId: prev.nodes.some((n) => n.id === s.selectedNodeId) ? s.selectedNodeId : null,
        past: s.past.slice(0, -1),
        future: [cloneWf(s.workflow), ...s.future.slice(0, 30)],
      };
    }),

  redo: () =>
    set((s) => {
      if (s.future.length === 0) return s;
      const nxt = s.future[0];
      return {
        workflow: nxt,
        ...(nxt.id !== s.workflow.id ? workflowRunState() : {}),
        selectedNodeId: nxt.nodes.some((n) => n.id === s.selectedNodeId) ? s.selectedNodeId : null,
        past: [...s.past.slice(-30), cloneWf(s.workflow)],
        future: s.future.slice(1),
      };
    }),

  autoLayout: () =>
    set((s) => ({
      layoutRevision: s.layoutRevision + 1,
      past: [...s.past.slice(-30), cloneWf(s.workflow)],
      future: [],
      workflow: {
        ...s.workflow,
        nodes: layoutGFlowNodes(s.workflow.nodes, s.workflow.edges),
      },
    })),

  applyCanvasEdit: ({ positions, edges }) => set((s) => {
    const nodes = s.workflow.nodes.flatMap((node) => {
      const position = positions.get(node.id);
      if (!position) return [];
      const next = node.parentId ? { x: Math.max(0, position.x), y: Math.max(45, position.y) } : position;
      return [next.x === node.position.x && next.y === node.position.y ? node : { ...node, position: next }];
    });
    const ids = new Set(nodes.map(({ id }) => id));
    const connected = edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target));
    if (nodes.length === s.workflow.nodes.length && nodes.every((node, index) => node === s.workflow.nodes[index])
      && connected.length === s.workflow.edges.length && connected.every((edge, index) => edge === s.workflow.edges[index])) return s;
    return {
      workflow: { ...s.workflow, nodes, edges: connected },
      selectedNodeId: s.selectedNodeId && ids.has(s.selectedNodeId) ? s.selectedNodeId : null,
      past: [...s.past.slice(-30), s.workflow], future: [],
    };
  }),

  addNode: (libraryId, position, parentId = null, connection, spliceEdgeId) => {
    const entry = NODE_LIBRARY_MAP[libraryId];
    const type = entry?.type ?? libraryId;
    const spec = NODE_SPEC_MAP[type];
    if (!spec) return "";
    const state = get();
    const replacement = spliceEdgeId ? state.workflow.edges.find(({ id }) => id === spliceEdgeId) : undefined;
    if (spliceEdgeId && (!replacement || !spec.hasInput || !spec.outputHandles.some(({ id }) => id === "out"))) return "";
    const slug = makeUniqueSlug(spec.defaultSlug, state.workflow.nodes.map((n) => n.slug));
    const id = makeUniqueSlug(slug, state.workflow.nodes.map((n) => n.id));
    const isContainer = Boolean(spec.isContainer);

    const newNode: GFlowNode = {
      id,
      slug,
      type,
      label: spec.label,
      parentId,
      position,
      width: isContainer ? 480 : undefined,
      height: isContainer ? 240 : undefined,
      config: { ...JSON.parse(JSON.stringify(spec.defaultConfig)), ...entry?.preset },
      policy: {
        timeoutMs: 30000,
        retryCount: 0,
        retryBackoffMs: 1000,
        onError: "fail",
      },
    };

    const nextEdges = [...state.workflow.edges];
    if (replacement) {
      nextEdges.splice(nextEdges.indexOf(replacement), 1,
        { ...replacement, target: id, targetHandle: "in" },
        { id: `e_${id}_${replacement.target}_out`, source: id, sourceHandle: "out",
          target: replacement.target, targetHandle: replacement.targetHandle });
    } else if (connection && "sourceId" in connection) {
      const handle = connection.handle || "out";
      nextEdges.push({
        id: `e_${connection.sourceId}_${id}_${handle}`,
        source: connection.sourceId,
        target: id,
        sourceHandle: handle,
        targetHandle: "in",
      });
    } else if (connection) {
      const output = spec.outputHandles.find(({ id }) => id === "out") ?? spec.outputHandles[0];
      if (!output) return "";
      nextEdges.push({
        id: `e_${id}_${connection.targetId}_${output.id}`, source: id, target: connection.targetId,
        sourceHandle: output.id, targetHandle: connection.handle || "in",
      });
    }

    let nextNodes = [...state.workflow.nodes, newNode];
    if (parentId) {
      // Expand parent container if needed
      nextNodes = nextNodes.map((n) => {
        if (n.id !== parentId) return n;
        const children = nextNodes.filter((c) => c.parentId === parentId);
        const maxX = Math.max(...children.map((c) => c.position.x + (c.width ?? 264)), 440);
        const maxY = Math.max(...children.map((c) => c.position.y + (c.height ?? 136)), 220);
        return { ...n, width: Math.max(n.width || 480, maxX + 36), height: Math.max(n.height || 240, maxY + 32) };
      });
    }

    set({
      past: [...state.past.slice(-30), cloneWf(state.workflow)],
      future: [],
      workflow: { ...state.workflow, nodes: nextNodes, edges: nextEdges },
      selectedNodeId: id,
      inspectorOpen: false,
    });
    return id;
  },

  updateNodeDimensions: (id, width, height) =>
    set((s) => ({
      workflow: {
        ...s.workflow,
        nodes: s.workflow.nodes.map((n) => (n.id === id ? { ...n, width, height } : n)),
      },
    })),

  updateNodeLabel: (id, label) =>
    set((s) => editForm(s, `label:${id}`, {
        ...s.workflow,
        nodes: s.workflow.nodes.map((n) => (n.id === id ? { ...n, label } : n)),
    })),

  renameNodeSlug: (id, rawSlug) =>
    set((s) => {
      const cleaned = rawSlug.trim().replace(/[^a-zA-Z0-9_]/g, "_");
      if (!cleaned || /^[0-9]/.test(cleaned)) return s;
      const target = s.workflow.nodes.find((n) => n.id === id);
      if (!target || target.slug === cleaned) return s;
      if (s.workflow.nodes.some((n) => n.id !== id && n.slug === cleaned)) return s;

      const oldSlug = target.slug;
      const updatedNodes = s.workflow.nodes.map((n) => {
        if (n.id === id) return { ...n, slug: cleaned };
        return {
          ...n,
          config: refactorSlugInValue(n.config, oldSlug, cleaned),
        };
      });

      return {
        past: [...s.past.slice(-30), cloneWf(s.workflow)],
        future: [],
        workflow: { ...s.workflow, nodes: updatedNodes },
      };
    }),

  updateNodeConfig: (id, patch) =>
    set((s) => editForm(s, `config:${id}:${Object.keys(patch).join(",")}`, {
        ...s.workflow,
        nodes: s.workflow.nodes.map((n) =>
          n.id === id ? { ...n, config: { ...n.config, ...patch } } : n
        ),
    })),

  updateNodePolicy: (id, patch) =>
    set((s) => editForm(s, `policy:${id}:${Object.keys(patch).join(",")}`, {
        ...s.workflow,
        nodes: s.workflow.nodes.map((n) =>
          n.id === id
            ? {
                ...n,
                policy: {
                  timeoutMs: 30000,
                  retryCount: 0,
                  retryBackoffMs: 1000,
                  onError: "fail",
                  ...(n.policy || {}),
                  ...patch,
                },
              }
            : n
        ),
    })),

  removeNode: (id) =>
    set((s) => {
      const toRemove = subtreeIds(s.workflow.nodes, id);
      return {
        past: [...s.past.slice(-30), cloneWf(s.workflow)],
        future: [],
        selectedNodeId: s.selectedNodeId && toRemove.has(s.selectedNodeId) ? null : s.selectedNodeId,
        workflow: {
          ...s.workflow,
          nodes: s.workflow.nodes.filter((n) => !toRemove.has(n.id)),
          edges: s.workflow.edges.filter((e) => !toRemove.has(e.source) && !toRemove.has(e.target)),
        },
      };
    }),

  addEdge: (source, target, sourceHandle = "out", targetHandle = "in") =>
    set((s) => {
      if (source === target) return s;
      const exists = s.workflow.edges.some(
        (e) => e.source === source && e.target === target && (e.sourceHandle || "out") === sourceHandle
      );
      if (exists) return s;
      const edge: GFlowEdge = {
        id: `e_${source}_${target}_${sourceHandle}`,
        source,
        target,
        sourceHandle,
        targetHandle,
      };
      return {
        past: [...s.past.slice(-30), cloneWf(s.workflow)],
        future: [],
        workflow: { ...s.workflow, edges: [...s.workflow.edges, edge] },
      };
    }),

  removeEdge: (edgeId) =>
    set((s) => ({
      past: [...s.past.slice(-30), cloneWf(s.workflow)],
      future: [],
      workflow: {
        ...s.workflow,
        edges: s.workflow.edges.filter((e) => e.id !== edgeId),
      },
    })),

  updateWorkflowMeta: (patch) =>
    set((s) => editForm(s, `meta:${Object.keys(patch).join(",")}`, { ...s.workflow, ...patch })),

  applyGraphPatches: (patches, { checkpoint = false, fresh = false, focusId } = {}) =>
    set((s) => {
      const hasEdits = patches.some((patch) => patch.op !== "pin_sample_output");
      const wf = fresh ? newWorkflow() : hasEdits ? cloneWf(s.workflow) : s.workflow;
      const nextSamples = fresh ? {} : { ...s.pinnedSamples };
      const nextStatuses: Record<string, NodeExecStatus> = fresh ? {} : { ...s.nodeStatuses };
      const introduced = new Set<string>();
      const createdAt = Date.now();
      const agentNodeCreatedAt = fresh ? {} : Object.fromEntries(
        Object.entries(s.agentNodeCreatedAt).filter(([, time]) => createdAt - time < 500));
      let shouldLayout = false;

      for (const p of patches) {
        if (p.op === "reset_workflow") {
          wf.nodes = [];
          wf.edges = [];
          introduced.clear();
        } else if (p.op === "set_workflow_meta" && p.meta) {
          if (p.meta.name) wf.name = p.meta.name;
          if (p.meta.description !== undefined) wf.description = p.meta.description;
        } else if (p.op === "add_node" && p.node) {
          const idx = wf.nodes.findIndex((n) => n.id === p.node!.id);
          if (idx >= 0) wf.nodes[idx] = p.node;
          else {
            wf.nodes.push(p.node);
            introduced.add(p.node.id);
          }
        } else if (p.op === "update_node" && p.node) {
          wf.nodes = wf.nodes.map((n) => (n.id === p.node!.id ? p.node! : n));
        } else if (p.op === "remove_node" && p.nodeId) {
          const removed = subtreeIds(wf.nodes, p.nodeId);
          wf.nodes = wf.nodes.filter((n) => !removed.has(n.id));
          wf.edges = wf.edges.filter((e) => !removed.has(e.source) && !removed.has(e.target));
        } else if (p.op === "add_edge" && p.edge) {
          if (!wf.edges.some((e) => e.id === p.edge!.id)) {
            wf.edges.push(p.edge);
          }
        } else if (p.op === "remove_edge" && p.edgeId) {
          wf.edges = wf.edges.filter((e) => e.id !== p.edgeId);
        } else if (p.op === "auto_layout") {
          shouldLayout = true;
        } else if (p.op === "pin_sample_output" && p.nodeId) {
          nextSamples[p.nodeId] = p.sampleOutput;
          nextStatuses[p.nodeId] = "success";
        }
      }

      if (shouldLayout) {
        wf.nodes = layoutGFlowNodes(wf.nodes, wf.edges);
      }

      const nodeIds = new Set(wf.nodes.map((node) => node.id));
      for (const id of introduced) {
        if (nodeIds.has(id)) agentNodeCreatedAt[id] = createdAt;
      }
      const collapsedContainers = fresh ? new Set<string>() : new Set(s.collapsedContainers);
      if (s.autoFollow && focusId && introduced.has(focusId) && collapsedContainers.size) {
        const byId = new Map(wf.nodes.map((node) => [node.id, node]));
        const seen = new Set<string>();
        let parentId = byId.get(focusId)?.parentId;
        while (parentId && !seen.has(parentId)) {
          seen.add(parentId);
          collapsedContainers.delete(parentId);
          parentId = byId.get(parentId)?.parentId;
        }
      }
      for (const id of Object.keys(nextSamples)) {
        if (!nodeIds.has(id)) delete nextSamples[id];
      }
      for (const id of Object.keys(nextStatuses)) {
        if (!nodeIds.has(id)) delete nextStatuses[id];
      }
      return {
        ...(fresh ? workflowRunState() : {}),
        ...(s.autoFollow && focusId && nodeIds.has(focusId) ? {
          centerView: "flow" as const, nodeFocus: { id: focusId, automatic: true, creation: introduced.has(focusId) },
        } : s.nodeFocus && !nodeIds.has(s.nodeFocus.id) ? { nodeFocus: null } : {}),
        ...(checkpoint ? { past: [...s.past.slice(-30), cloneWf(s.workflow)], future: [] } : {}),
        workflow: wf,
        agentNodeCreatedAt,
        collapsedContainers: fresh || collapsedContainers.size !== s.collapsedContainers.size
          ? collapsedContainers : s.collapsedContainers,
        selectedNodeId: !fresh && s.selectedNodeId && nodeIds.has(s.selectedNodeId) ? s.selectedNodeId : null,
        pinnedSamples: nextSamples,
        nodeStatuses: nextStatuses,
      };
    }),

  resetRunState: () =>
    set(workflowRunState()),

  setIsRunning: (running) => set({ isRunning: running }),

  handleActuatorEvent: (evt) =>
    set((s) => {
      if (s.agentStreaming && !s.isRunning && evt.event === "run.started" && evt.runId) {
        return {
          activeAgentRunId: evt.runId, runFromAgent: true, runSource: s.workflow,
          traces: [], datasets: {}, selectedTrace: null, bottomDockOpen: true, bottomDockTab: "traces",
          nodeStatuses: {}, nodeDurations: {}, nodeErrors: {}, loopIterations: {},
        };
      }
      if (evt.event === "loop.iteration" && evt.nodeId && Number.isInteger(evt.output?.index)) {
        const iteration = evt.output.index + 1;
        return { loopIterations: { ...s.loopIterations, [evt.nodeId]: Math.max(s.loopIterations[evt.nodeId] ?? 0, iteration) } };
      }
      const followingNode = evt.event === "node.started" && s.autoFollow && (s.isRunning || s.agentStreaming)
        && (s.centerView !== "flow" || s.nodeFocus?.id !== evt.nodeId)
        && s.workflow.nodes.some((node) => node.id === evt.nodeId);
      const nextStatuses = { ...s.nodeStatuses };
      const nextDurations = { ...s.nodeDurations };
      const nextErrors = { ...s.nodeErrors };
      const nextSamples = { ...s.pinnedSamples };
      let frame = s.liveFrameBase64;
      let url = s.livePageUrl;

      if (evt.screenshotBase64) frame = evt.screenshotBase64;
      if (evt.pageUrl) url = evt.pageUrl;

      if (evt.event === "node.started" && evt.nodeId) {
        nextStatuses[evt.nodeId] = "running";
        delete nextErrors[evt.nodeId];
      } else if (evt.event === "node.completed" && evt.nodeId) {
        nextStatuses[evt.nodeId] = "success";
        if (typeof evt.durationMs === "number") nextDurations[evt.nodeId] = evt.durationMs;
        if (evt.output !== undefined) nextSamples[evt.nodeId] = evt.output;
      } else if (evt.event === "node.failed" && evt.nodeId) {
        nextStatuses[evt.nodeId] = "error";
        nextErrors[evt.nodeId] = evt.error || "Execution failed";
      } else if (evt.event === "node.skipped" && evt.nodeId) {
        nextStatuses[evt.nodeId] = "skipped";
        if (evt.error) nextErrors[evt.nodeId] = evt.error;
      } else if (evt.event === "node.paused" && evt.nodeId) {
        nextStatuses[evt.nodeId] = "idle";
      }

      let traces = s.traces;
      const status = evt.nodeId ? nextStatuses[evt.nodeId] : "idle";
      if (s.activeAgentRunId && s.activeAgentRunId === evt.runId && evt.event.startsWith("node.") && status !== "idle") {
        const node = s.workflow.nodes.find(({ id }) => id === evt.nodeId);
        if (node && status) {
          traces = [...traces];
          // Several loop iterations can have the same node ID. The final receipt carries the precise iteration context.
          const index = status === "running" ? -1
            : traces.findIndex((trace) => trace.nodeId === node.id && trace.status === "running");
          const record: StepTrace = {
            nodeId: node.id, slug: evt.slug ?? node.slug, nodeType: evt.nodeType ?? node.type,
            label: evt.label ?? node.label, status, durationMs: evt.durationMs ?? 0,
            startedAt: traces[index]?.startedAt ?? evt.timestamp, output: evt.output, error: evt.error, pageUrl: evt.pageUrl,
          };
          if (index < 0) traces.push(record);
          else traces[index] = record;
        }
      }
      return {
        ...(followingNode ? { centerView: "flow" as const, nodeFocus: { id: evt.nodeId, automatic: true } } : {}),
        ...(evt.event === "node.started" && evt.nodeId && s.loopIterations[evt.nodeId] !== undefined
          ? { loopIterations: { ...s.loopIterations, [evt.nodeId]: 0 } } : {}),
        nodeStatuses: nextStatuses,
        nodeDurations: nextDurations,
        nodeErrors: nextErrors,
        pinnedSamples: nextSamples,
        traces,
        liveFrameBase64: frame,
        livePageUrl: url,
      };
    }),

  applyRunResult: (res, runSource, fromAgent = false) =>
    set((s) => {
      const nextSamples = { ...s.pinnedSamples };
      const nextStatuses = { ...s.nodeStatuses };
      const nextDurations = { ...s.nodeDurations };
      const nextErrors = { ...s.nodeErrors };

      const traces = res.traces ?? [];
      const datasets = res.datasets ?? {};
      for (const t of traces) {
        nextStatuses[t.nodeId] = t.status;
        nextDurations[t.nodeId] = t.durationMs;
        if (t.output !== undefined && t.output !== null) {
          nextSamples[t.nodeId] = t.output;
        }
        if (t.error) nextErrors[t.nodeId] = t.error;
        else delete nextErrors[t.nodeId];
      }

      return {
        isRunning: false,
        traces, datasets,
        runSource: runSource ?? s.workflow,
        runFromAgent: fromAgent,
        activeAgentRunId: null,
        ...(fromAgent ? {
          bottomDockOpen: true,
          bottomDockTab: res.status === "completed" && Object.values(datasets).some((rows) => rows.length)
            ? "datasets" as const : "traces" as const,
        } : {}),
        selectedTrace: null,
        pinnedSamples: nextSamples,
        nodeStatuses: nextStatuses,
        nodeDurations: nextDurations,
        nodeErrors: nextErrors,
      };
    }),

  recordStepTraces: (traces) => set((state) => {
    const all = [...state.traces, ...traces];
    const dropped = Math.max(0, all.length - 300);
    return {
      traces: all.slice(dropped),
      selectedTrace: state.selectedTrace !== null && state.selectedTrace >= dropped ? state.selectedTrace - dropped : null,
    };
  }),

  setLiveViewport: (frameBase64, url) =>
    set((s) => ({
      liveFrameBase64: frameBase64,
      livePageUrl: url !== undefined ? url : s.livePageUrl,
    })),

  startElementPicker: (cb, options = {}) =>
    set({
      elementPickerActive: true,
      elementPickerOptions: options,
      centerView: "browser",
      bottomDockOpen: false,
      onElementPicked: cb,
    }),

  cancelElementPicker: () =>
    set({
      elementPickerActive: false,
      elementPickerOptions: null,
      onElementPicked: null,
    }),
}));

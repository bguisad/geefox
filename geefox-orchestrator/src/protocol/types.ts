import rawNodeSpecs from "@protocol/node-specs.json";

export type PrimitiveType = "string" | "number" | "boolean" | "object" | "array" | "url" | "any";

export interface FieldSchema {
  name: string;
  type: PrimitiveType;
  description?: string;
  required?: boolean;
  default?: unknown;
  items?: TypeDescriptor;
  properties?: FieldSchema[];
}

export interface TypeDescriptor {
  type: PrimitiveType;
  items?: TypeDescriptor;
  properties?: FieldSchema[];
}

export interface StateSlotDef {
  name: string;
  type: "array" | "object" | "string" | "number" | "boolean";
  initialValue?: unknown;
}

export type ValueBinding =
  | { $kind: "ref"; path: string }
  | { $kind: "expr"; expr: string }
  | { $kind: "template"; template: string }
  | string
  | number
  | boolean
  | unknown[]
  | Record<string, unknown>
  | null;

export interface FallbackLocator {
  strategy: "css" | "xpath" | "role" | "text" | "label" | "placeholder" | "testId";
  selector: string;
  roleName?: string;
  exact?: boolean;
}

export interface SmartLocator {
  strategy: "css" | "xpath" | "role" | "text" | "label" | "placeholder" | "testId";
  selector: string;
  roleName?: string;
  exact?: boolean;
  frameChain?: string[];
  withinScope?: "page" | "loopElement";
  hasText?: string;
  hasSelector?: string;
  visibleOnly?: boolean;
  nth?: "first" | "last" | "index" | "all";
  index?: number;
  fallbacks?: FallbackLocator[];
}

type ElementBounds = { x: number; y: number; width: number; height: number };
export type PickerSelectorStrategy = "css" | "xpath";

interface BrowserMatchGroup {
  selector: string;
  xpathSelector?: string | null;
  count: number;
  samples: string[];
  boxes: ElementBounds[];
}

export interface BrowserDiscovery extends BrowserMatchGroup {
  kind: "element" | "list";
}

export interface BrowserElement {
  cssSelector: string;
  xpathSelector?: string;
  xpathMatchCount?: number;
  relativeSelector?: string | null;
  relativeXPath?: string | null;
  linkSelector?: string;
  linkXPath?: string;
  linkRelativeSelector?: string | null;
  linkRelativeXPath?: string | null;
  collection?: BrowserMatchGroup & {
    fields: { titleSelector: string; linkSelector: string; titleXPath?: string | null; linkXPath?: string | null } | null;
  } | null;
  discovery?: BrowserDiscovery[];
  frameChain?: string[];
  tag: string;
  text: string;
  href: string;
  role: string;
  attributes?: Array<{ name: string; value: string }>;
  parent?: { tag: string; id: string } | null;
  children?: Array<{ tag: string; id: string }>;
  matchCount: number;
  boundingBox: ElementBounds;
}

export interface StructuredFieldSpec {
  name: string;
  type?: PrimitiveType;
  selector: string;
  strategy?: "css" | "xpath" | "text";
  scope?: "page";
  frameChain?: string[];
  source: "innerText" | "textContent" | "innerHTML" | "outerHTML" | "attribute" | "resolvedUrl" | "inputValue";
  attribute?: string;
  multiple?: boolean;
  defaultValue?: unknown;
  transforms?: Array<string | { regex: string; group?: number }>;
}

export interface RuntimePolicy {
  timeoutMs: number;
  retryCount: number;
  retryBackoffMs: number;
  onError: "fail" | "continue_with_null" | "fallback_value";
  fallbackValue?: unknown;
  jitterDelayMs?: [number, number] | null;
}

export interface GFlowNode {
  id: string;
  slug: string;
  type: string;
  packageDigest?: string | null;
  label: string;
  parentId?: string | null;
  position: { x: number; y: number };
  width?: number;
  height?: number;
  disabled?: boolean;
  config: Record<string, any>;
  policy?: RuntimePolicy;
  outputSchemaOverride?: TypeDescriptor;
}

export interface GFlowEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string;
  targetHandle?: string;
  label?: string;
}

export interface GFlowWorkflow {
  version: string;
  id: string;
  name: string;
  description?: string;
  inputs: FieldSchema[];
  stateSchema: StateSlotDef[];
  nodes: GFlowNode[];
  edges: GFlowEdge[];
}

export interface NodeParamSpec {
  key: string;
  label: string;
  kind:
    | "string"
    | "number"
    | "boolean"
    | "select"
    | "multiselect"
    | "locator"
    | "kv"
    | "json"
    | "code"
    | "any"
    | "fieldExtractorList"
    | "stringList";
  required?: boolean;
  default?: any;
  placeholder?: string;
  options?: Array<{ label: string; value: string }>;
  showWhen?: Record<string, string[]>;
}

export interface NodeSpec {
  type: string;
  category: string;
  label: string;
  defaultSlug: string;
  description: string;
  keywords?: string[];
  isEntry?: boolean;
  isContainer?: boolean;
  hasInput: boolean;
  outputHandles: Array<{ id: string; label: string; color?: string }>;
  defaultConfig: Record<string, any>;
  params: NodeParamSpec[];
  outputSchema?: TypeDescriptor;
  outputSchemaRule?: string;
  packageId?: string;
  packageVersion?: string;
  digest?: string;
  available?: boolean;
  preferred?: boolean;
  requiresPage?: boolean;
  dependencies?: string[];
}

export interface CategorySpec {
  key: string;
  label: string;
  description: string;
  color: string;
  icon: string;
}

export interface NodeCatalog {
  version: string;
  categories: CategorySpec[];
  nodes: NodeSpec[];
}

export const NODE_CATALOG = rawNodeSpecs as unknown as NodeCatalog;

export const NODE_SPEC_MAP: Record<string, NodeSpec> = Object.fromEntries(
  NODE_CATALOG.nodes.map((n) => [n.type, n])
);

export const CATEGORY_MAP: Record<string, CategorySpec> = Object.fromEntries(
  NODE_CATALOG.categories.map((c) => [c.key, c])
);

const scalarLabels: Record<string, string> = {
  text: "提取元素文本", resolvedUrl: "提取绝对链接", attribute: "读取元素属性",
  inputValue: "读取表单值", count: "统计匹配元素", isVisible: "判断元素可见",
  pageTitle: "获取页面标题", pageUrl: "获取页面地址", html: "读取 HTML",
  localStorage: "读取 localStorage", sessionStorage: "读取 sessionStorage", cookies: "读取会话 Cookie",
};

export interface NodeLibraryEntry extends NodeSpec {
  libraryId: string;
  preset?: { target: string };
}

export const NODE_LIBRARY: NodeLibraryEntry[] = NODE_CATALOG.nodes.flatMap((spec) => {
  if (spec.type !== "extract.scalar") return [{ ...spec, libraryId: spec.type }];
  const options = spec.params.find((param) => param.key === "target")?.options;
  return Object.entries(scalarLabels).map(([target, label]) => ({
    ...spec, label, libraryId: `${spec.type}.${target}`, preset: { target },
    description: options?.find((option) => option.value === target)?.label ?? label,
    params: spec.params.filter((param) => param.key !== "target" && (!param.showWhen?.target || param.showWhen.target.includes(target))),
  }));
});

export const NODE_LIBRARY_MAP = Object.fromEntries(NODE_LIBRARY.map((node) => [node.libraryId, node]));

export function loadExtensionSpecs(catalog: NodeCatalog) {
  for (const spec of Object.values(NODE_SPEC_MAP)) {
    if (spec.packageId) delete NODE_SPEC_MAP[spec.type];
  }
  for (const key of Object.keys(NODE_LIBRARY_MAP)) {
    if (NODE_LIBRARY_MAP[key].packageId) delete NODE_LIBRARY_MAP[key];
  }
  const firstExtension = NODE_LIBRARY.findIndex(entry => entry.packageId);
  if (firstExtension !== -1) NODE_LIBRARY.splice(firstExtension);
  const preferred = new Set(catalog.nodes.filter((spec) => spec.preferred).map((spec) => spec.packageId));
  const firstUnavailable = new Set<string>();
  for (const spec of catalog.nodes) {
    if (!spec.packageId) continue;
    NODE_SPEC_MAP[spec.type] = spec;
    const entry = { ...spec, libraryId: spec.type };
    NODE_LIBRARY_MAP[spec.type] = entry;
    if (spec.preferred || (!preferred.has(spec.packageId) && !firstUnavailable.has(spec.packageId))) {
      firstUnavailable.add(spec.packageId);
      NODE_LIBRARY.push(entry);
    }
  }
}

export function nodeDisplayName(node: GFlowNode): string {
  if (node.type !== "extract.scalar" || node.label !== NODE_SPEC_MAP[node.type]?.label) return node.label;
  const target = node.config.target ?? "text";
  return typeof target === "string" && Object.hasOwn(scalarLabels, target) ? scalarLabels[target] : node.label;
}

export interface StepTrace {
  nodeId: string;
  slug: string;
  nodeType: string;
  label: string;
  status: "running" | "success" | "error" | "skipped";
  startedAt?: string;
  durationMs: number;
  output?: any;
  children?: StepTrace[] | null;
  error?: string | null;
  pageUrl?: string | null;
  iteration?: number | null;
  checkpointId?: string | null;
  inputPreview?: Record<string, unknown> | null;
  diagnostics?: Record<string, unknown> | null;
  screenshotArtifact?: { url: string } | null;
}

export interface RunReceipt {
  workflowId?: string;
  runId: string;
  status: "completed" | "failed" | "stopped";
  traces: StepTrace[];
  datasets: Record<string, unknown[]>;
}

export type WorkflowOperation =
  | { action: "list" }
  | { action: "create"; name?: string }
  | { action: "open" | "delete"; workflowId: string }
  | { action: "rename"; workflowId: string; name: string };

export type WorkflowSummary = { id: string; name: string; nodeCount: number };

export type WorkflowOperationResult =
  | { ok: false; error: string }
  | { ok: true; activeWorkflowId: string; target?: WorkflowSummary; workflows?: WorkflowSummary[]; workflow?: GFlowWorkflow };

export interface GraphPatchOp {
  op:
    | "reset_workflow"
    | "set_workflow_meta"
    | "add_node"
    | "update_node"
    | "remove_node"
    | "add_edge"
    | "remove_edge"
    | "auto_layout"
    | "pin_sample_output";
  node?: GFlowNode;
  nodeId?: string;
  edge?: GFlowEdge;
  edgeId?: string;
  sampleOutput?: any;
  meta?: { name?: string; description?: string };
}

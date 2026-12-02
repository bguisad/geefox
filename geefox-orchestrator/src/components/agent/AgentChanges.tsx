import { StudioButton } from "@/components/ui/StudioButton";
import { Disclosure } from "@/components/ui/Disclosure";
import { GitCompareArrows, Target, Undo2 } from "lucide-react";
import { getNodeIcon } from "@/components/nodeVisuals";
import { getLocale, t, tc, useI18n } from "@/i18n";
import { localizeNodeSpec } from "@/i18n/nodeSpecsI18n";
import { NODE_SPEC_MAP, type GFlowNode, type GFlowWorkflow } from "@/protocol/types";
import { isAgentEditing, useWorkflowStore } from "@/store/useWorkflowStore";

type FieldChange = {
  label: string;
  labelKey?: string;
  paramNodeType?: string;
  paramKey?: string;
  before?: string;
  after?: string;
  beforeNodeType?: string;
  afterNodeType?: string;
};
type DiffLine = { kind: "insert" | "delete" | "context"; text: string };
type NodeChangeKind = "added" | "updated" | "removed";
type NodeChange = { id: string; label: string; type: string; kind: NodeChangeKind; fields: FieldChange[]; reason?: string };
export type AgentChangesReport = { nodes: NodeChange[]; metadata: FieldChange[]; edges: DiffLine[]; workflow: GFlowWorkflow };

const SECRET_FIELD = /password|cookie|token|secret|authorization|header|api.?key/i;

function getLocalizedSpec(nodeType: string) {
  const raw = NODE_SPEC_MAP[nodeType];
  return raw ? localizeNodeSpec(raw, getLocale()) : undefined;
}

function getLocalizedNodeLabel(node: { type: string; label: string }): string {
  const raw = NODE_SPEC_MAP[node.type];
  const localized = raw ? localizeNodeSpec(raw, getLocale()) : undefined;
  if (!node.label) return localized?.label ?? node.type;
  if (raw && node.label === raw.label && localized?.label) return localized.label;
  return node.label;
}

function format(value: unknown, key: string) {
  if (value === undefined) return undefined;
  if (SECRET_FIELD.test(key)) return "••••••";
  const text = typeof value === "string" ? value || '""'
    : JSON.stringify(value, (field, entry) => SECRET_FIELD.test(field) ? "••••••" : entry, 2);
  const lines = text.slice(0, 800).split(/\r?\n/);
  if (lines.length > 24) return [...lines.slice(0, 24), "…"].join("\n");
  return text.length > 800 ? text.slice(0, 800) + "…" : text;
}

function change(
  key: string,
  label: string,
  before: unknown,
  after: unknown,
  meta?: Omit<FieldChange, "label" | "before" | "after">,
): FieldChange[] {
  return JSON.stringify(before) === JSON.stringify(after)
    ? []
    : [{ label, ...meta, before: format(before, key), after: format(after, key) }];
}

function nodeFields(before: GFlowNode | undefined, after: GFlowNode): FieldChange[] {
  const beforeSpec = before ? getLocalizedSpec(before.type) : undefined;
  const spec = getLocalizedSpec(after.type);
  const params = spec?.params ?? [];
  const previous = before?.config ?? {};
  const keys = [...new Set([...Object.keys(previous), ...Object.keys(after.config)])];
  return [
    ...(before ? [
      ...change("type", t("节点类型"), beforeSpec?.label ?? before.type, spec?.label ?? after.type, {
        labelKey: "节点类型",
        beforeNodeType: before.type,
        afterNodeType: after.type,
      }),
      ...change("label", t("节点名称"), before.label, after.label, {
        labelKey: "节点名称",
      }),
      ...change("parentId", t("所属容器"), before.parentId, after.parentId, {
        labelKey: "所属容器",
      }),
      ...change("policy", t("执行策略"), before.policy, after.policy, {
        labelKey: "执行策略",
      }),
    ] : []),
    ...keys.flatMap((key) => change(key, params.find((param) => param.key === key)?.label ?? key,
      before ? previous[key] : spec?.defaultConfig[key], after.config[key], {
        paramNodeType: after.type,
        paramKey: key,
      })),
  ];
}

export function summarizeAgentChanges(before: GFlowWorkflow, after: GFlowWorkflow, reasons: Map<string, string>): AgentChangesReport {
  const oldNodes = new Map(before.nodes.map((node) => [node.id, node]));
  const newNodes = new Map(after.nodes.map((node) => [node.id, node]));
  const nodes: NodeChange[] = [];
  for (const node of after.nodes) {
    const old = oldNodes.get(node.id);
    const fields = nodeFields(old, node);
    if (!old || fields.length) nodes.push({ id: node.id, label: node.label, type: node.type, kind: old ? "updated" : "added", fields, reason: reasons.get(node.id) });
  }
  for (const node of before.nodes) {
    if (!newNodes.has(node.id)) {
      const fields = nodeFields(undefined, node).map(({ label, after, ...rest }) => ({ ...rest, label, before: after }));
      nodes.push({ id: node.id, label: node.label, type: node.type, kind: "removed", fields, reason: reasons.get(node.id) });
    }
  }
  const describeNode = (id: string) => {
    const node = newNodes.get(id) ?? oldNodes.get(id);
    return node ? getLocalizedNodeLabel(node) : id;
  };
  const describeEdge = (edge: GFlowWorkflow["edges"][number]) =>
    `${describeNode(edge.source)} → ${describeNode(edge.target)}`;
  const signature = (edge: GFlowWorkflow["edges"][number]) => JSON.stringify([edge.source, edge.sourceHandle ?? "out", edge.target, edge.targetHandle ?? "in"]);
  const previous = new Set(before.edges.map(signature));
  const current = new Set(after.edges.map(signature));
  return {
    nodes,
    metadata: [
      ...change("name", t("流程名称"), before.name, after.name, { labelKey: "流程名称" }),
      ...change("description", t("流程说明"), before.description, after.description, { labelKey: "流程说明" }),
    ],
    edges: [...before.edges.filter((edge) => !current.has(signature(edge))).map((edge) => ({ kind: "delete" as const, text: describeEdge(edge) })),
      ...after.edges.filter((edge) => !previous.has(signature(edge))).map((edge) => ({ kind: "insert" as const, text: describeEdge(edge) }))],
    workflow: after,
  };
}

function diffLines(before?: string, after?: string): DiffLine[] {
  const old = before?.split("\n") ?? [];
  const next = after?.split("\n") ?? [];
  // A masked credential change still needs a visible removal and insertion.
  if (before === after && before !== undefined) return [{ kind: "delete", text: before }, { kind: "insert", text: before }];
  const common = Array.from({ length: old.length + 1 }, () => new Uint8Array(next.length + 1));
  for (let i = old.length - 1; i >= 0; i--) {
    for (let j = next.length - 1; j >= 0; j--) {
      common[i][j] = old[i] === next[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
    }
  }
  const result: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < old.length || j < next.length) {
    if (old[i] === next[j]) {
      result.push({ kind: "context", text: old[i++] });
      j++;
    } else if (i < old.length && (j === next.length || common[i + 1][j] >= common[i][j + 1])) {
      result.push({ kind: "delete", text: old[i++] });
    } else {
      result.push({ kind: "insert", text: next[j++] });
    }
  }
  return result;
}

function DiffBlock({ lines }: { lines: DiffLine[] }) {
  useI18n();
  return <div className="agent-diff" role="list">
    {lines.map(({ kind, text }, index) => <div key={index} className="agent-diff-line" data-kind={kind} role="listitem">
      <span className="agent-diff-gutter" aria-hidden="true">{kind === "insert" ? "+" : kind === "delete" ? "−" : ""}</span>
      {kind !== "context" && <span className="sr-only">{kind === "insert" ? tc("agentChanges", "新增") : t("移除")}</span>}
      <code>{text}</code>
    </div>)}
  </div>;
}

function ChangesList({ fields, added = false }: { fields: FieldChange[]; added?: boolean }) {
  useI18n();
  return fields.length > 0 && <dl className="agent-fields">{fields.map((field, index) => {
    const label = field.labelKey
      ? t(field.labelKey)
      : field.paramNodeType && field.paramKey
        ? (getLocalizedSpec(field.paramNodeType)?.params.find((param) => param.key === field.paramKey)?.label ?? field.label)
        : field.label;
    const before = field.beforeNodeType
      ? (getLocalizedSpec(field.beforeNodeType)?.label ?? field.before)
      : field.before;
    const after = field.afterNodeType
      ? (getLocalizedSpec(field.afterNodeType)?.label ?? field.after)
      : field.after;
    return (
      <div className="agent-field-change" key={index}>
        <dt>{label}</dt>
        <dd><DiffBlock lines={diffLines(added ? undefined : before, after)} /></dd>
      </div>
    );
  })}</dl>;
}

export function AgentChanges({ report }: { report: AgentChangesReport }) {
  useI18n();
  const workflow = useWorkflowStore((s) => s.workflow);
  const canUndo = useWorkflowStore((s) => s.workflow === report.workflow && s.past.length > 0 && !s.isRunning && !isAgentEditing(s));
  if (!report.nodes.length && !report.edges.length && !report.metadata.length) return null;
  const summary = [
    report.nodes.length && t("{count} 个节点", { count: report.nodes.length }),
    report.edges.length && t("{count} 条连线", { count: report.edges.length }),
    report.metadata.length && t("{count} 项流程信息", { count: report.metadata.length }),
  ].filter(Boolean).join(" · ");
  return <section className="agent-changes" aria-label={t("本轮画布改动")}>
    <header className="agent-changes-header">
      <span className="agent-change-icon"><GitCompareArrows size={16} aria-hidden="true" /></span>
      <div className="agent-changes-heading"><h3>{t("本轮改动")}</h3><p>{summary}</p></div>
      <StudioButton className="agent-change-undo" disabled={!canUndo}
        title={canUndo ? t("恢复到本轮 Agent 操作前") : t("画布已有后续编辑或本轮已撤销")}
        onClick={() => useWorkflowStore.getState().undo()}><Undo2 size={13} /> {t("撤销本轮")}</StudioButton>
    </header>
    <Disclosure label={t("查看改动明细")} className="agent-changes-disclosure">
      <ChangesList fields={report.metadata} />
      {!!report.nodes.length && <ul className="agent-node-changes">
        {report.nodes.map((node) => {
          const Icon = getNodeIcon(node.type, NODE_SPEC_MAP[node.type]?.category);
          const isAdded = node.kind === "added";
          const isRemoved = node.kind === "removed";
          const kindLabel = isAdded
            ? tc("agentChanges", "新增")
            : isRemoved
              ? t("移除")
              : t("修改");
          const nodeLabel = getLocalizedNodeLabel(node);
          const canLocate = workflow.id === report.workflow.id && !isRemoved && workflow.nodes.some(({ id }) => id === node.id);
          const label = <>
            <Icon size={14} aria-hidden="true" /><span className="agent-node-change-name">{nodeLabel}</span>
            <span className="agent-change-kind">{kindLabel}</span>
          </>;
          return <li key={node.id} className="agent-node-change">
            {node.reason || node.fields.length ? <Disclosure label={label}>
              {node.reason && <p className="agent-change-reason">{node.reason}</p>}
              <ChangesList fields={node.fields} added={isAdded} />
            </Disclosure> : <div className="agent-node-change-static">{label}</div>}
            {canLocate && <StudioButton className="studio-icon-button agent-change-locate" aria-label={t("定位节点：{label}", { label: nodeLabel })}
              title={t("定位节点")} onClick={() => useWorkflowStore.getState().focusNode(node.id)}><Target size={14} /></StudioButton>}
          </li>;
        })}
      </ul>}
      {!!report.edges.length && <Disclosure label={t("连线改动 · {count}", { count: report.edges.length })} className="agent-edge-changes">
        <DiffBlock lines={report.edges} />
      </Disclosure>}
    </Disclosure>
  </section>;
}

import React, { memo, useRef, useState, type CSSProperties } from "react";
import {
  AlertTriangle,
  Braces,
  CheckCircle2,
  Loader2,
  Plus,
  XCircle,
} from "lucide-react";
import { CATEGORY_MAP, GFlowNode, NODE_SPEC_MAP, nodeDisplayName } from "@/protocol/types";
import { useNodeCatalog } from "@/engine/nodePackages";
import { isAgentEditing, useWorkflowStore } from "@/store/useWorkflowStore";
import { getNodeIcon } from "@/components/nodeVisuals";
import { StudioButton } from "@/components/ui/StudioButton";
import { DisclosureIndicator } from "@/components/ui/Disclosure";

const NODE_CARD_HEIGHT = 76;
export const NODE_CARD_WIDTH = 240;
const BRANCH_ROW_HEIGHT = 22;
const nodeColors: Record<string, string> = {
  context: "#3263e8", interact: "#245dce", wait: "#a96120",
  extract: "#128077", control: "#6554c8", data: "#7851d3",
  network: "#0284c7", ai_doc: "#7c3aed", storage: "#d97706",
};
export const nodeCardHeight = (branches: number) => branches > 1 ? NODE_CARD_HEIGHT + 8 + BRANCH_ROW_HEIGHT * branches : NODE_CARD_HEIGHT;
export const branchPortY = (index: number) => NODE_CARD_HEIGHT + 4 + BRANCH_ROW_HEIGHT * (index + 0.5);

function variableTag(path: string) {
  return <span className="flow-binding-tag" data-tooltip={path}>
    <Braces size={11} aria-hidden="true" /><code>{path}</code>
  </span>;
}

function templateSummary(text: string): React.ReactNode {
  const tokens = [...text.matchAll(/\{\{\s*(.+?)\s*\}\}|\$\{\s*([^{}]+?)\s*\}/g)];
  if (!tokens.length) return text;
  let end = 0;
  const parts = tokens.map((token) => {
    const preceding = text.slice(end, token.index);
    end = token.index + token[0].length;
    return <React.Fragment key={token.index}>{preceding}{variableTag((token[1] ?? token[2]).trim())}</React.Fragment>;
  });
  return <>{parts}{text.slice(end)}</>;
}

function displayBinding(value: unknown): React.ReactNode {
  if (value == null || value === "") return null;
  if (typeof value !== "object") return templateSummary(String(value));
  const binding = value as { $kind?: unknown; path?: unknown; expr?: unknown; template?: unknown };
  if (binding.$kind === "ref" && typeof binding.path === "string" && binding.path) return variableTag(binding.path);
  if (binding.$kind === "expr" && typeof binding.expr === "string" && binding.expr) return variableTag(binding.expr);
  if (binding.$kind === "template" && typeof binding.template === "string" && binding.template) return templateSummary(binding.template);
  return null;
}

function summarizeNodeConfig(node: GFlowNode): React.ReactNode {
  const cfg = node.config || {};
  if (node.type === "flow.start") {
    if (cfg.browserMode === "none") return "无浏览器轻量模式";
    const blocked = Array.isArray(cfg.blockResources) && cfg.blockResources.length > 0
      ? ` · 屏蔽 ${cfg.blockResources.length} 类资源`
      : "";
    return `${cfg.viewportWidth || 1440}×${cfg.viewportHeight || 900}${blocked}`;
  }
  if (node.type === "page.navigate") {
    if (cfg.action && cfg.action !== "goto") return `动作: ${cfg.action}`;
    return displayBinding(cfg.url) || "未填写 URL";
  }
  if (node.type === "extract.structured") {
    const sel = cfg.mode === "list" ? cfg.containerLocator?.selector || "未设定容器" : "当前页面单对象";
    const count = Array.isArray(cfg.fields) ? cfg.fields.length : 0;
    return count ? `${sel} · ${count} 个字段` : sel;
  }
  if (node.type === "data.transform") {
    if (cfg.operation === "composeObject") {
      const cnt = Array.isArray(cfg.fields) ? cfg.fields.length : 0;
      return `组装新对象 (${cnt} 个字段)`;
    }
    if (cfg.operation === "jmespath") return <>JMESPath: {displayBinding(cfg.expression) ?? "*"}</>;
    const target = typeof cfg.stateKey === "string" && !/\{\{|\$\{/.test(cfg.stateKey)
      ? variableTag(`$state.${cfg.stateKey || "items"}`) : displayBinding(cfg.stateKey);
    return <>{displayBinding(cfg.operation) ?? "未选择操作"} → {target ?? variableTag("$state.items")}</>;
  }
  if (node.type === "output.emit") {
    const src = displayBinding(cfg.source);
    return <>数据集 · {displayBinding(cfg.datasetName) ?? "default"}{src && <> · {src}</>}</>;
  }
  if (node.type === "code.script") {
    if (cfg.runtime === "purePython") return "Python 纯脚本 (不启浏览器)";
    return cfg.runtime === "playwrightPython" ? "Python Playwright (async def run)" : "Browser JS (page.evaluate)";
  }
  if (node.type === "page.emulate") {
    return cfg.operation === "media" ? `${cfg.media === "null" ? "默认媒体" : cfg.media} · ${cfg.colorScheme === "null" ? "默认配色" : cfg.colorScheme}`
      : <>{displayBinding(cfg.width)} × {displayBinding(cfg.height)} px</>;
  }
  if (node.type === "page.storage") return <>{displayBinding(cfg.storage) ?? "localStorage"} · {displayBinding(cfg.key) ?? "待填键名"}</>;
  if (node.type === "interact.keyboard") return cfg.operation === "insertText" ? "插入文本" : displayBinding(cfg.key);
  if (node.type === "interact.pointer") {
    return cfg.operation === "wheel" ? <>滚轮 {displayBinding(cfg.deltaX)} / {displayBinding(cfg.deltaY)}</>
      : <>{cfg.operation === "move" ? "移动" : "点击"} · ({displayBinding(cfg.x)}, {displayBinding(cfg.y)})</>;
  }
  if (node.type === "control.human_checkpoint") {
    return <>人工介入 · {displayBinding(cfg.title) ?? "等待操作完成"}</>;
  }
  if (node.type === "data.text_parse") {
    return <>文本解析 ({cfg.operation || "regexExtract"})</>;
  }
  if (node.type === "data.batch") {
    return <>批量聚合 · {displayBinding(cfg.items) ?? "未绑定列表"}</>;
  }
  if (node.type === "net.http_request") {
    return <>{cfg.method || "GET"} {displayBinding(cfg.url) ?? "未填 URL"}</>;
  }
  if (node.type === "net.proxy") {
    if (cfg.action === "direct") return "切回本机直连";
    if (cfg.action === "rotate") return `轮换代理${cfg.groupName ? ` · ${cfg.groupName}` : ""}`;
    if (cfg.action === "custom") return <>自定义 · {displayBinding(cfg.proxyUrl) ?? "未填地址"}</>;
    return cfg.proxyProfileId === "__default__" ? "切换默认代理" : `切换代理${cfg.proxyProfileId ? ` · ${cfg.proxyProfileId}` : ""}`;
  }
  if (node.type === "net.notify") {
    return <>消息推送 · {displayBinding(cfg.title) ?? "消息通知"}</>;
  }
  if (node.type === "io.cache") {
    return <>{cfg.operation || "filterNew"} · {displayBinding(cfg.key || cfg.keys) ?? (cfg.namespace || "default")}</>;
  }
  if (node.type === "doc.parse") {
    return <>文档解析 ({cfg.format || "auto"})</>;
  }
  if (node.type === "ai.llm") {
    return <>大模型 ({cfg.outputMode || "text"}) · {displayBinding(cfg.prompt) ?? "未填提示词"}</>;
  }
  if (node.type === "doc.ocr") {
    return <>图像识别 · {displayBinding(cfg.artifactId || cfg.filePath || cfg.base64Data) ?? "未绑定图像"}</>;
  }
  if (node.type === "io.file") {
    return <>文件 ({cfg.operation || "readJson"}) · {displayBinding(cfg.path) ?? "未填路径"}</>;
  }
  if (node.type === "io.database") {
    return <>数据库 ({cfg.operation || "query"}) · {displayBinding(cfg.table || cfg.sql) ?? "未配置"}</>;
  }
  if (node.type === "system.shell") {
    return <>系统命令 · {displayBinding(cfg.command) ?? "未填写命令"}</>;
  }
  if (cfg.locator?.selector) {
    return `${cfg.locator.strategy || "css"}: ${cfg.locator.selector}`;
  }
  if (cfg.urlPattern) {
    return `URL: ${cfg.urlPattern}`;
  }
  return NODE_SPEC_MAP[node.type]?.description || node.type;
}

function formatSampleBadge(sample: any): string {
  if (sample === undefined || sample === null) return "完成";
  if (Array.isArray(sample)) return `${sample.length} 条`;
  if (typeof sample === "object") {
    if (Array.isArray(sample.items)) return `${sample.items.length} 条`;
    if (typeof sample.emittedCount === "number") return `已输出 ${sample.emittedCount} 条`;
    if (typeof sample.totalInState === "number") return `累计 ${sample.totalInState} 条`;
    if (typeof sample.iterations === "number") return `${sample.iterations} 轮`;
  }
  return "完成";
}

interface CardProps { node: GFlowNode; selected: boolean }

export const ActionNodeCard = memo(({ node: gNode, selected }: CardProps) => {
  useNodeCatalog();
  const spec = NODE_SPEC_MAP[gNode.type];
  const cat = spec ? CATEGORY_MAP[spec.category] : undefined;
  const color = nodeColors[spec?.category] || cat?.color || "var(--accent)";
  const Icon = getNodeIcon(gNode.type, spec?.category);

  const status = useWorkflowStore((s) => s.nodeStatuses[gNode.id] || "idle");
  const duration = useWorkflowStore((s) => s.nodeDurations[gNode.id]);
  const errorMsg = useWorkflowStore((s) => s.nodeErrors[gNode.id]);
  const sample = useWorkflowStore((s) => s.pinnedSamples[gNode.id]);

  const unavailable = !gNode.disabled && spec?.availability?.usable === false;
  const unavailLabel = spec?.availability?.status === "needs_config"
    ? "待配置"
    : spec?.availability?.status === "config_invalid"
      ? "配置异常"
      : "已停用";
  const handles = spec?.outputHandles || [{ id: "out", label: "输出" }];
  const summary = status === "error" ? errorMsg || "执行失败" : summarizeNodeConfig(gNode);

  return (
    <div className="flow-card" data-selected={selected} data-status={status} data-unavailable={unavailable ? "true" : undefined}
      style={{ "--node-accent": color, "--node-body-height": `${NODE_CARD_HEIGHT}px`,
        "--branch-row-height": `${BRANCH_ROW_HEIGHT}px` } as CSSProperties}>
      <div className="flow-card-body">
        <div className="flow-card-head">
          <span className="node-symbol"><Icon size={19} strokeWidth={1.8} /></span>
          <div className="flow-card-title">
            <strong data-tooltip={nodeDisplayName(gNode)}>{nodeDisplayName(gNode)}</strong>
            <span className="flow-card-summary" data-tooltip={typeof summary === "string" ? summary : undefined}>
              {typeof summary === "string" && status !== "error" ? templateSummary(summary) : summary}
            </span>
          </div>
          {status === "running" && <Loader2 size={16} className="shrink-0 animate-spin text-blue-300" aria-label="运行中" />}
          {status === "success" && <CheckCircle2 size={16} className="shrink-0 text-emerald-300" aria-label="完成" />}
          {status === "error" && <XCircle size={16} className="shrink-0 text-rose-300" aria-label="执行错误" />}
        </div>

        {status === "success" && <span className="node-execution-readout" data-tooltip={formatSampleBadge(sample)}>
          {duration === undefined ? formatSampleBadge(sample) : `${Math.round(duration)} ms`}
        </span>}
        {status === "skipped" && <span className="node-execution-readout text-amber-300">已跳过</span>}
        {unavailable && (
          <span className="flow-card-unavailable-badge" data-tooltip={spec?.availability?.reason || unavailLabel}>
            <AlertTriangle size={12} /> {unavailLabel}
          </span>
        )}
      </div>

      {handles.length > 1 && (
        <div className="flow-card-branches">
          {handles.map((handle) => (
            <span key={handle.id}>{handle.label}</span>
          ))}
        </div>
      )}
    </div>
  );
});

export const ContainerNodeCard = memo(({ node: gNode, selected }: CardProps) => {
  const spec = NODE_SPEC_MAP[gNode.type];
  const cat = spec ? CATEGORY_MAP[spec.category] : undefined;
  const color = nodeColors[spec?.category] || cat?.color || "var(--accent)";
  const Icon = getNodeIcon(gNode.type, spec?.category);
  const editingLocked = useWorkflowStore((s) => s.isRunning || isAgentEditing(s));
  const status = useWorkflowStore((s) => s.nodeStatuses[gNode.id] || "idle");
  const sample = useWorkflowStore((s) => s.pinnedSamples[gNode.id]);
  const handles = spec?.outputHandles ?? [];
  const hasBranches = handles.length > 1;
  const collapsed = useWorkflowStore((s) => s.collapsedContainers.has(gNode.id));
  const count = useWorkflowStore((s) => s.workflow.nodes.filter((node) => node.parentId === gNode.id).length);
  const iteration = useWorkflowStore((s) => s.loopIterations[gNode.id]);

  const resize = useRef<{ x: number; y: number; scale: number; width: number; height: number;
    minWidth: number; minHeight: number; draggable: HTMLElement | null } | null>(null);
  const [previewSize, setPreviewSize] = useState<{ width: number; height: number } | null>(null);

  let subtitle: React.ReactNode = "";
  if (gNode.type === "control.loop") {
    const mode = gNode.config?.loopMode || "forEachData";
    if (mode === "pagination") {
      subtitle = `自动翻页 · 下一页: ${gNode.config?.nextPageLocator?.selector || "未配"} · 上限 ${gNode.config?.maxIterations || 10} 页`;
    } else if (mode === "forEachData") {
      subtitle = <>遍历 {displayBinding(gNode.config?.items) ?? (Array.isArray(gNode.config?.items) ? `${gNode.config.items.length} 项` : "未绑定")}
        {" · "}{variableTag(`${gNode.slug}.item`)}</>;
    } else {
      subtitle = <>循环模式 · {displayBinding(mode) ?? "未选择模式"} · {variableTag(`${gNode.slug}.index`)}</>;
    }
  } else if (gNode.type === "page.tab_scope") {
    subtitle =
      gNode.config?.mode === "capturePopup"
        ? `捕获点击弹窗 (expect_popup) · 结束自动关页`
        : <>新标签页 · {displayBinding(gNode.config?.url) || "空白页"}</>;
  } else if (gNode.type === "control.try_catch") {
    subtitle = "异常保护作用域：内部任意节点报错自动转入右侧 Catch 分支";
  }

  const handleQuickAddChild = (e: React.MouseEvent) => {
    e.stopPropagation();
    const { addNode, workflow } = useWorkflowStore.getState();
    const defaultChildType =
      gNode.type === "control.loop" ? "extract.structured" : "page.navigate";
    const rightmost = workflow.nodes.filter((n) => n.parentId === gNode.id)
      .reduce((right, child) => Math.max(right, child.position.x + (child.width ?? 264) + 32), 40);
    addNode(defaultChildType, { x: rightmost, y: 74 }, gNode.id);
  };

  const getLimits = () => {
    const state = useWorkflowStore.getState();
    const children = state.workflow.nodes.filter((node) => node.parentId === gNode.id);
    return {
      minWidth: children.reduce((max, node) => Math.max(max, node.position.x + (node.width ??
        (NODE_SPEC_MAP[node.type]?.isContainer ? 480 : NODE_CARD_WIDTH)) + 16), 440),
      minHeight: children.reduce((max, node) => Math.max(max, node.position.y + (node.height ??
        (NODE_SPEC_MAP[node.type]?.isContainer ? 240 : nodeCardHeight(NODE_SPEC_MAP[node.type]?.outputHandles.length ?? 0))) + 12), 210),
    };
  };

  const changeSize = ({ width, height }: { width: number; height: number }) => {
    const state = useWorkflowStore.getState();
    const current = state.workflow.nodes.find((node) => node.id === gNode.id);
    if (!current || (width === (current.width ?? 480) && height === (current.height ?? 240))) return;
    state.checkpointWorkflow();
    state.updateNodeDimensions(gNode.id, width, height);
  };

  const measureResize = (event: React.PointerEvent) => {
    const start = resize.current;
    if (!start) return null;
    return {
      width: Math.max(start.minWidth, Math.round(start.width + (event.clientX - start.x) / start.scale)),
      height: Math.max(start.minHeight, Math.round(start.height + (event.clientY - start.y) / start.scale)),
    };
  };

  const endResize = () => {
    const host = resize.current?.draggable;
    if (host) host.draggable = true;
    resize.current = null;
    setPreviewSize(null);
  };

  return (
    <div className="flow-container" data-selected={selected} data-status={status} data-branches={hasBranches} data-collapsed={collapsed}
      style={{ "--node-accent": color, ...previewSize } as CSSProperties}>
      <div className="flow-container-head">
        <span className="node-symbol"><Icon size={19} strokeWidth={1.8} /></span>
        <div className="min-w-0 flex-1">
          <div className="flow-container-title">
            <strong className="truncate">{gNode.label}</strong>
            {status === "success" && (
              <span className="text-emerald-400">
                ✓ {formatSampleBadge(sample)}
              </span>
            )}
            {status === "running" && <span className="text-blue-300">{iteration ? `第 ${iteration} 轮` : "运行中"}</span>}
            {status === "error" && <span className="text-rose-300">执行失败</span>}
          </div>
          <div className="flow-container-summary truncate" data-tooltip={!collapsed && typeof subtitle === "string" ? subtitle : undefined}>
            {collapsed ? `${count} 个步骤` : typeof subtitle === "string" ? templateSummary(subtitle) : subtitle}
          </div>
        </div>
        {!collapsed && <StudioButton
          type="button"
          onClick={handleQuickAddChild}
          disabled={editingLocked}
          className="nodrag studio-button container-add"
          title="在此作用域容器内新增子节点"
        >
          <Plus size={14} /> 子节点
        </StudioButton>}
        <StudioButton className="nodrag studio-icon-button container-toggle" aria-expanded={!collapsed}
          aria-label={collapsed ? "展开容器" : "收起容器"} title={collapsed ? "展开容器" : "收起容器"}
          onMouseDown={(event) => event.stopPropagation()} onClick={(event) => {
            event.stopPropagation();
            useWorkflowStore.getState().toggleContainer(gNode.id);
          }}><DisclosureIndicator /></StudioButton>
      </div>
      {hasBranches && <div className="flow-container-branches">
        {handles.map((handle) => <span key={handle.id}>{handle.label}</span>)}
      </div>}
      {!editingLocked && !collapsed && <button type="button" className="container-resize nodrag" aria-label="调整容器大小"
        onDragStart={(event) => event.preventDefault()}
        onMouseDown={(event) => event.stopPropagation()}
        onClick={(event) => event.stopPropagation()}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.preventDefault();
          event.stopPropagation();
          event.currentTarget.setPointerCapture(event.pointerId);
          const container = event.currentTarget.parentElement!;
          const host = container.closest<HTMLElement>(".geefox-flow-node[draggable=true]");
          if (host) host.draggable = false;
          resize.current = { x: event.clientX, y: event.clientY, width: container.offsetWidth, height: container.offsetHeight,
            scale: container.getBoundingClientRect().width / container.offsetWidth || 1, draggable: host, ...getLimits() };
        }}
        onPointerMove={(event) => {
          if (resize.current) setPreviewSize(measureResize(event));
        }}
        onPointerUp={(event) => {
          event.stopPropagation();
          const size = measureResize(event);
          if (size && resize.current && (event.clientX !== resize.current.x || event.clientY !== resize.current.y)) changeSize(size);
          endResize();
        }}
        onLostPointerCapture={endResize}
        onKeyDown={(event) => {
          const delta: Record<string, [number, number]> = { ArrowRight: [20, 0], ArrowLeft: [-20, 0], ArrowUp: [0, -20], ArrowDown: [0, 20] };
          if (!delta[event.key]) return;
          event.preventDefault();
          event.stopPropagation();
          const [dx, dy] = delta[event.key];
          const { minWidth, minHeight } = getLimits();
          changeSize({ width: Math.max(minWidth, (gNode.width ?? 480) + dx),
            height: Math.max(minHeight, (gNode.height ?? 240) + dy) });
        }} />}
    </div>
  );
});

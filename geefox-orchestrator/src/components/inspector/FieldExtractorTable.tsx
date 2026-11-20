import { StudioSelect as Select } from "@/components/ui/StudioSelect";
import { StudioButton } from "@/components/ui/StudioButton";
import { useState } from "react";
import { Crosshair, Plus, Trash2 } from "lucide-react";
import type { SmartLocator, StructuredFieldSpec } from "@/protocol/types";
import { isAgentEditing, useWorkflowStore } from "@/store/useWorkflowStore";

interface Props {
  fields: StructuredFieldSpec[];
  onChange: (fields: StructuredFieldSpec[]) => void;
  collection?: SmartLocator | null;
  onPickCollection?: () => void;
  onAddPicked: (field: StructuredFieldSpec) => void;
}

export function FieldExtractorTable({ fields, onChange, collection, onPickCollection, onAddPicked }: Props) {
  const rows = Array.isArray(fields) ? fields : [];
  const [source, setSource] = useState<"innerText" | "resolvedUrl" | "attribute">("innerText");
  const [attribute, setAttribute] = useState("href");
  const ready = useWorkflowStore((state) => state.actuatorOnline && !state.isRunning && !isAgentEditing(state));
  const startPick = useWorkflowStore((state) => state.startElementPicker);
  const relativeStrategy = collection?.strategy === "xpath" ? "xpath" : "css";
  const relativeTo = (collection?.strategy === "css" || collection?.strategy === "xpath")
    && typeof collection.selector === "string" && !collection.selector.includes("{{") ? collection.selector.trim() : undefined;

  const pickField = () => startPick((element, _choice, strategy) => {
    const selectors = strategy === "xpath"
      ? { element: element.xpathSelector, relative: element.relativeXPath, link: element.linkXPath, relativeLink: element.linkRelativeXPath }
      : { element: element.cssSelector, relative: element.relativeSelector, link: element.linkSelector, relativeLink: element.linkRelativeSelector };
    const selector = source === "resolvedUrl"
      ? (onPickCollection ? selectors.relativeLink : selectors.link)
      : (onPickCollection ? selectors.relative : selectors.element);
    if (!selector) return onPickCollection ? "请选择列表项内部对应的元素。" : "请选择网页中的链接。";
    const key = attribute.trim();
    if (source === "attribute" && !element.attributes?.some(({ name }) => name === key)) {
      return `此元素没有 ${key} 属性，请点选包含该属性的元素。`;
    }
    onAddPicked({
      name: source === "resolvedUrl" ? "url" : source === "attribute" ? key : /^h[1-6]$/.test(element.tag) ? "title" : "text",
      selector, strategy, source,
      type: source === "resolvedUrl" ? "url" : "string",
      attribute: source === "resolvedUrl" ? "href" : source === "attribute" ? key : undefined,
      ...(onPickCollection ? {} : { scope: "page", frameChain: element.frameChain }),
      transforms: ["trim"],
    });
  }, {
    relativeTo, relativeStrategy, frameChain: collection?.frameChain,
    strategy: onPickCollection ? relativeStrategy : rows.at(-1)?.strategy === "xpath" ? "xpath" : "css",
    label: onPickCollection ? "点选列表项内的字段元素" : "点选要读取的网页元素",
  });

  const updateRow = (idx: number, patch: Partial<StructuredFieldSpec>) => {
    const next = rows.map((r, i) => (i === idx ? { ...r, ...patch } : r));
    onChange(next);
  };

  const addRow = () => {
    onChange([
      ...rows,
      {
        name: `field_${rows.length + 1}`,
        type: "string",
        selector: "",
        strategy: "css",
        source: "innerText",
        attribute: "",
        multiple: false,
        defaultValue: "",
        transforms: ["trim"],
      },
    ]);
  };

  return (
    <div className="inspector-subform">
      <div className="inspector-subform-heading">
        <div>
          <span className="field-label">提取字段</span>
          <p className="inspector-hint">
            {onPickCollection ? <>用 <code>:scope</code>（CSS）或 <code>.</code>（XPath）读取列表项自身。</>
              : "每个字段可单独设置选择器和取值方式。"}
          </p>
        </div>
        <StudioButton
          type="button"
          onClick={addRow}
          className="studio-button inspector-field-action"
        >
          <Plus className="h-3 w-3" /> 添加字段
        </StudioButton>
      </div>

      <div className="field-pick-controls">
        {onPickCollection && <StudioButton type="button" className="studio-button" disabled={!ready} onClick={onPickCollection}>
          <Crosshair size={14} /> 点选列表项
        </StudioButton>}
        <div className="field-pick-source">
          <span>字段取值</span>
          <Select aria-label="点选字段取值" value={source} onChange={(nextValue) => setSource(nextValue as typeof source)}>
            <Select.Option value="innerText">文本</Select.Option><Select.Option value="resolvedUrl">绝对链接</Select.Option><Select.Option value="attribute">元素属性</Select.Option>
          </Select>
        </div>
        {source === "attribute" && <input aria-label="点选字段属性名" placeholder="属性名，如 href" value={attribute} onChange={(event) => setAttribute(event.target.value)} />}
        <StudioButton type="button" className="studio-button" disabled={!ready || (!!onPickCollection && !relativeTo) || (source === "attribute" && !attribute.trim())}
          onClick={pickField}><Crosshair size={14} /> 点选添加字段</StudioButton>
        {onPickCollection && !relativeTo && <small>先点选列表项，或填写 CSS / XPath 列表定位器。</small>}
      </div>

      <div className="space-y-2">
        {rows.map((row, idx) => {
          const primaryTransform =
            Array.isArray(row.transforms) && typeof row.transforms[0] === "string"
              ? row.transforms[0]
              : "trim";

          return (
            <div
              key={idx}
              className="extract-field-row"
            >
              <div className="extract-field-main">
                <input
                  value={row.name}
                  onChange={(e) => updateRow(idx, { name: e.target.value })}
                  placeholder="字段名 (如 title)"
                  className="extract-field-name font-mono"
                  aria-label={`字段 ${idx + 1} 名称`}
                />
                <input
                  value={row.selector}
                  onChange={(e) => updateRow(idx, { selector: e.target.value })}
                  placeholder={row.strategy === "xpath" ? (onPickCollection ? "相对 XPath，如 .//h2/a" : "XPath，如 //h1")
                    : (onPickCollection ? "CSS，如 h2 a / :scope" : "CSS，如 h1 或 .title")}
                  className="extract-field-selector font-mono"
                  aria-label={`字段 ${idx + 1} 选择器`}
                />
                <StudioButton
                  type="button"
                  onClick={() => onChange(rows.filter((_, i) => i !== idx))}
                  className="studio-icon-button inspector-delete"
                  title="删除字段" aria-label={`删除字段 ${idx + 1}`}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </StudioButton>
              </div>

              <div className="extract-field-options">
                <Select value={row.strategy ?? "css"} aria-label={`字段 ${idx + 1} 选择器类型`}
                  onChange={(value) => updateRow(idx, { strategy: value as StructuredFieldSpec["strategy"] })}>
                  <Select.Option value="css">CSS</Select.Option>
                  <Select.Option value="xpath">XPath</Select.Option>
                  <Select.Option value="text">Text</Select.Option>
                </Select>
                <Select
                  value={row.source}
                  onChange={(nextValue) =>
                    updateRow(idx, {
                      source: nextValue as any,
                      type: nextValue === "resolvedUrl" ? "url" : row.type || "string",
                    })
                  }
                  aria-label={`字段 ${idx + 1} 取值方式`}
                >
                  <Select.Option value="innerText">文本 (innerText)</Select.Option>
                  <Select.Option value="resolvedUrl">绝对链接 (resolvedUrl)</Select.Option>
                  <Select.Option value="attribute">属性 (attribute)</Select.Option>
                  <Select.Option value="innerHTML">HTML (innerHTML)</Select.Option>
                  <Select.Option value="outerHTML">外层 HTML</Select.Option>
                  <Select.Option value="textContent">原始 textContent</Select.Option>
                </Select>

                {(row.source === "attribute" || row.source === "resolvedUrl") ? (
                  <input
                    value={row.attribute || (row.source === "resolvedUrl" ? "href" : "")}
                    onChange={(e) => updateRow(idx, { attribute: e.target.value })}
                    placeholder="属性名 (如 href / src)"
                    className="font-mono" aria-label={`字段 ${idx + 1} 属性名`}
                  />
                ) : (
                  <Select
                    value={primaryTransform}
                    onChange={(nextValue) =>
                      updateRow(idx, {
                        transforms: nextValue === "none" ? [] : [nextValue],
                      })
                    }
                    aria-label={`字段 ${idx + 1} 清洗方式`}
                  >
                    <Select.Option value="trim">清洗: 去除首尾空白</Select.Option>
                    <Select.Option value="collapseWhitespace">清洗: 压缩连续空白</Select.Option>
                    <Select.Option value="toInt">转换: 提取整数 (toInt)</Select.Option>
                    <Select.Option value="toNumber">转换: 提取浮点 (toNumber)</Select.Option>
                    <Select.Option value="parseJson">转换: 解析 JSON</Select.Option>
                    <Select.Option value="none">不作清洗</Select.Option>
                  </Select>
                )}

                <label className="extract-field-multiple">
                  <input
                    type="checkbox"
                    checked={Boolean(row.multiple)}
                    onChange={(e) => updateRow(idx, { multiple: e.target.checked })}
                  />
                  <span>多值数组</span>
                </label>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

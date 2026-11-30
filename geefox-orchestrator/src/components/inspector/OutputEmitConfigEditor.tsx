import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect as Select } from "@/components/ui/StudioSelect";
import { Switch } from "@arco-design/web-react";
import React, { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  Database,
  FileSpreadsheet,
  Globe,
  Info,
  Lock,
  Radio,
  Send,
  Settings2,
  Share2,
} from "lucide-react";
import type { GFlowNode } from "@/protocol/types";

export type OutputTargetKind = "kafka" | "rabbitmq" | "redis_stream" | "webhook";
export type OutputTargetChoice = "local_db" | OutputTargetKind | "local_file";

interface OutputTargetProfileSummary {
  id: string;
  name: string;
  kind: OutputTargetKind;
  summary?: string;
  isDefault?: boolean;
  config?: Record<string, unknown>;
}

const EXTERNAL_KINDS: Array<{
  kind: OutputTargetKind;
  label: string;
  desc: string;
  targetIdKey: "kafkaTargetId" | "rabbitmqTargetId" | "redisTargetId" | "webhookTargetId";
  Icon: React.ComponentType<{ size?: number; className?: string }>;
}> = [
  {
    kind: "kafka",
    label: "Kafka 消息队列",
    desc: "推送至 Kafka Topic（支持节点级 Topic / 分区 Key 覆盖）",
    targetIdKey: "kafkaTargetId",
    Icon: Radio,
  },
  {
    kind: "rabbitmq",
    label: "RabbitMQ 消息队列",
    desc: "发布到 Exchange / Routing Key 或持久化 Queue",
    targetIdKey: "rabbitmqTargetId",
    Icon: Share2,
  },
  {
    kind: "redis_stream",
    label: "Redis Stream",
    desc: "通过 XADD 写入 Redis Stream（支持长度裁剪）",
    targetIdKey: "redisTargetId",
    Icon: Send,
  },
  {
    kind: "webhook",
    label: "HTTP Webhook",
    desc: "通过 POST / PUT 实时回调下游接口",
    targetIdKey: "webhookTargetId",
    Icon: Globe,
  },
];

function resolveActiveTargets(cfg: Record<string, any> | undefined): OutputTargetChoice[] {
  const c = cfg || {};
  const raw = c.outputTargets;
  const out: OutputTargetChoice[] = [];
  const valid: OutputTargetChoice[] = ["local_db", "kafka", "rabbitmq", "redis_stream", "webhook", "local_file"];
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (typeof entry === "string" && valid.includes(entry as OutputTargetChoice) && !out.includes(entry as OutputTargetChoice)) {
        out.push(entry as OutputTargetChoice);
      }
    }
  }
  if (!out.length) out.push("local_db");
  if (!Array.isArray(raw)) {
    const fmt = String(c.exportFormat || "none");
    if (["jsonl", "json", "csv", "xlsx"].includes(fmt) && !out.includes("local_file")) {
      out.push("local_file");
    }
    if (typeof c.webhookUrl === "string" && c.webhookUrl.trim() && !out.includes("webhook")) {
      out.push("webhook");
    }
  }
  return out;
}

export function OutputEmitConfigEditor({
  node,
  onChangeConfig,
  renderSourceEditor,
  renderDatasetEditor,
}: {
  node: GFlowNode;
  onChangeConfig: (patch: Record<string, any>) => void;
  renderSourceEditor: () => ReactNode;
  renderDatasetEditor: () => ReactNode;
}) {
  const cfg = node.config || {};
  const [targets, setTargets] = useState<OutputTargetProfileSummary[]>([]);
  const [storageSummary, setStorageSummary] = useState<string>("本地 SQLite");
  const [loadingTargets, setLoadingTargets] = useState(true);

  const loadDesktopConnectors = useCallback(async (signal?: AbortSignal) => {
    try {
      const [tgtResp, stResp] = await Promise.all([
        fetch("/api/actuator/desktop/output-targets", { cache: "no-store", signal }),
        fetch("/api/actuator/desktop/storage", { cache: "no-store", signal }),
      ]);
      if (tgtResp.ok) {
        const data = await tgtResp.json();
        setTargets(Array.isArray(data?.targets) ? data.targets : []);
      }
      if (stResp.ok) {
        const st = await stResp.json();
        if (typeof st?.activeSummary === "string" && st.activeSummary.trim()) {
          setStorageSummary(st.activeSummary);
        }
      }
    } catch {
      // Standalone orchestrator without Desktop backend keeps empty profile list gracefully.
    } finally {
      setLoadingTargets(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadDesktopConnectors(ctrl.signal);
    const onUpdated = () => void loadDesktopConnectors();
    window.addEventListener("geefox:output-targets-updated", onUpdated);
    return () => {
      ctrl.abort();
      window.removeEventListener("geefox:output-targets-updated", onUpdated);
    };
  }, [loadDesktopConnectors]);

  const activeTargets = resolveActiveTargets(cfg);
  const legacyWebhookUrl = typeof cfg.webhookUrl === "string" ? cfg.webhookUrl.trim() : "";
  const exportFormat = String(cfg.exportFormat || "none");
  const hasAnyExternalChecked = activeTargets.some((t) =>
    t === "kafka" || t === "rabbitmq" || t === "redis_stream" || t === "webhook"
  );

  const toggleTarget = (kind: OutputTargetChoice, checked: boolean) => {
    let next = checked
      ? (activeTargets.includes(kind) ? activeTargets : [...activeTargets, kind])
      : activeTargets.filter((t) => t !== kind);
    if (!next.length) {
      next = ["local_db"];
    }
    const patch: Record<string, any> = { outputTargets: next };
    if (kind === "local_file") {
      if (checked && (!exportFormat || exportFormat === "none")) {
        patch.exportFormat = "jsonl";
      } else if (!checked) {
        patch.exportFormat = "none";
      }
    }
    if (checked && (kind === "kafka" || kind === "rabbitmq" || kind === "redis_stream" || kind === "webhook")) {
      const meta = EXTERNAL_KINDS.find((item) => item.kind === kind);
      const ofKind = targets.filter((t) => t.kind === kind);
      if (meta && !cfg[meta.targetIdKey] && ofKind.length > 0) {
        const preferred = ofKind.find((t) => t.isDefault) ?? ofKind[0];
        if (preferred) patch[meta.targetIdKey] = preferred.id;
      }
    }
    onChangeConfig(patch);
  };

  const openConnectorSetup = (kind: OutputTargetKind) => {
    window.dispatchEvent(new CustomEvent("geefox:open-output-targets", { detail: { kind } }));
  };

  const onTargetError = String(cfg.onTargetError || "fail_task");
  const deliveryMode = String(cfg.deliveryMode || "per_record");
  const wrapEnvelope = cfg.wrapEnvelope !== false;

  return (
    <div className="emit-config-stack">
      {renderSourceEditor()}
      {renderDatasetEditor()}

      <div className="emit-section-head">
        <span>输出目标</span>
        <StudioButton
          type="button"
          className="studio-button emit-manage-btn"
          onClick={() => openConnectorSetup("kafka")}
          title="在工作台管理 Kafka / RabbitMQ / Redis / Webhook 连接器"
        >
          <Settings2 size={13} />
          <span>连接器管理</span>
        </StudioButton>
      </div>

      {/* 1. Data Center (Always available, checked by default) */}
      <div className={`emit-target-card ${activeTargets.includes("local_db") ? "is-checked" : ""}`} data-target-kind="local_db">
        <label className="emit-target-toggle">
          <input
            type="checkbox"
            checked={activeTargets.includes("local_db")}
            disabled={activeTargets.includes("local_db") && activeTargets.length === 1}
            onChange={(e) => toggleTarget("local_db", e.target.checked)}
          />
          <Database size={15} className="emit-target-icon" />
          <div className="emit-target-meta">
            <div className="emit-target-title-row">
              <strong>数据中心入库</strong>
              <span className="emit-badge is-default">默认启用</span>
              <span className="emit-badge">{storageSummary}</span>
            </div>
            <p className="emit-target-desc">将采集结果持久化到数据中心，支持搜索、结构化预览、多格式导出与补推。</p>
          </div>
        </label>
      </div>

      {/* 2. External Connectors: Kafka, RabbitMQ, Redis Stream, Webhook */}
      {EXTERNAL_KINDS.map(({ kind, label, desc, targetIdKey, Icon }) => {
        const profiles = targets.filter((t) => t.kind === kind);
        const hasConfiguredProfile = profiles.length > 0;
        const allowLegacyWebhook = kind === "webhook" && Boolean(legacyWebhookUrl);
        const canSelect = hasConfiguredProfile || allowLegacyWebhook;
        const checked = canSelect && activeTargets.includes(kind);
        const selectedId = typeof cfg[targetIdKey] === "string" ? cfg[targetIdKey] : "";
        const selectedProfile = profiles.find((p) => p.id === selectedId) ?? profiles.find((p) => p.isDefault) ?? profiles[0] ?? null;

        return (
          <div
            key={kind}
            className={`emit-target-card ${checked ? "is-checked" : ""} ${!canSelect ? "is-unconfigured" : ""}`}
            data-target-kind={kind}
            data-disabled={!canSelect ? "true" : "false"}
          >
            <div className="emit-target-top">
              <label className="emit-target-toggle">
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={!canSelect}
                  aria-label={label}
                  onChange={(e) => toggleTarget(kind, e.target.checked)}
                />
                <Icon size={15} className="emit-target-icon" />
                <div className="emit-target-meta">
                  <div className="emit-target-title-row">
                    <strong>{label}</strong>
                    {!canSelect && !loadingTargets && (
                      <span className="emit-badge is-warn">
                        <Lock size={11} />
                        未配置连接器，暂不可选
                      </span>
                    )}
                    {canSelect && profiles.length > 0 && (
                      <span className="emit-badge is-ready">{profiles.length} 个可用</span>
                    )}
                  </div>
                  <p className="emit-target-desc">{desc}</p>
                </div>
              </label>
              {!canSelect && (
                <StudioButton
                  type="button"
                  className="studio-button emit-go-config-btn"
                  onClick={() => openConnectorSetup(kind)}
                >
                  去配置
                </StudioButton>
              )}
            </div>

            {checked && (
              <div className="emit-target-body">
                {profiles.length > 0 && (
                  <div className="emit-field">
                    <label>选用连接器</label>
                    <Select
                      size="small"
                      value={selectedId || ""}
                      onChange={(val) => onChangeConfig({ [targetIdKey]: String(val || "") })}
                    >
                      <Select.Option value="">
                        {profiles.find((p) => p.isDefault)
                          ? `跟随默认 (${profiles.find((p) => p.isDefault)?.name})`
                          : "跟随默认连接器"}
                      </Select.Option>
                      {profiles.map((p) => (
                        <Select.Option key={p.id} value={p.id}>
                          {p.name}{p.summary ? ` · ${p.summary}` : ""}
                        </Select.Option>
                      ))}
                    </Select>
                  </div>
                )}

                {selectedProfile?.summary && (
                  <div className="emit-profile-hint">当前连接：{selectedProfile.summary}</div>
                )}

                {kind === "kafka" && (
                  <div className="emit-override-grid">
                    <div className="emit-field">
                      <label>覆盖 Topic (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="留空则使用连接器默认 Topic"
                        value={typeof cfg.kafkaTopic === "string" ? cfg.kafkaTopic : ""}
                        onChange={(e) => onChangeConfig({ kafkaTopic: e.target.value })}
                      />
                    </div>
                    <div className="emit-field">
                      <label>分区 Key 字段 (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="如 url / id"
                        value={typeof cfg.kafkaKeyField === "string" ? cfg.kafkaKeyField : ""}
                        onChange={(e) => onChangeConfig({ kafkaKeyField: e.target.value })}
                      />
                    </div>
                  </div>
                )}

                {kind === "rabbitmq" && (
                  <div className="emit-override-grid">
                    <div className="emit-field">
                      <label>覆盖 Exchange (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="留空使用连接器默认"
                        value={typeof cfg.rabbitmqExchange === "string" ? cfg.rabbitmqExchange : ""}
                        onChange={(e) => onChangeConfig({ rabbitmqExchange: e.target.value })}
                      />
                    </div>
                    <div className="emit-field">
                      <label>覆盖 Routing Key (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="留空使用连接器默认"
                        value={typeof cfg.rabbitmqRoutingKey === "string" ? cfg.rabbitmqRoutingKey : ""}
                        onChange={(e) => onChangeConfig({ rabbitmqRoutingKey: e.target.value })}
                      />
                    </div>
                    <div className="emit-field">
                      <label>覆盖 Queue (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="留空使用连接器默认 Queue"
                        value={typeof cfg.rabbitmqQueue === "string" ? cfg.rabbitmqQueue : ""}
                        onChange={(e) => onChangeConfig({ rabbitmqQueue: e.target.value })}
                      />
                    </div>
                  </div>
                )}

                {kind === "redis_stream" && (
                  <div className="emit-override-grid">
                    <div className="emit-field">
                      <label>覆盖 Stream Key (可选)</label>
                      <input
                        className="studio-input"
                        placeholder="留空使用连接器或数据集名称"
                        value={typeof cfg.redisStreamKey === "string" ? cfg.redisStreamKey : ""}
                        onChange={(e) => onChangeConfig({ redisStreamKey: e.target.value })}
                      />
                    </div>
                    <div className="emit-field">
                      <label>MaxLen 裁剪上限 (可选)</label>
                      <input
                        type="number"
                        min={1}
                        className="studio-input"
                        placeholder="例如 10000"
                        value={cfg.redisMaxLen ?? ""}
                        onChange={(e) => onChangeConfig({ redisMaxLen: e.target.value ? Number(e.target.value) : null })}
                      />
                    </div>
                  </div>
                )}

                {kind === "webhook" && (
                  <div className="emit-field">
                    <label>覆盖 Webhook URL (可选)</label>
                    <input
                      className="studio-input"
                      placeholder="留空则使用连接器预设 URL"
                      value={typeof cfg.webhookUrl === "string" ? cfg.webhookUrl : ""}
                      onChange={(e) => onChangeConfig({ webhookUrl: e.target.value })}
                    />
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}

      {/* 3. Local File Export */}
      <div className={`emit-target-card ${activeTargets.includes("local_file") ? "is-checked" : ""}`} data-target-kind="local_file">
        <label className="emit-target-toggle">
          <input
            type="checkbox"
            checked={activeTargets.includes("local_file")}
            onChange={(e) => toggleTarget("local_file", e.target.checked)}
          />
          <FileSpreadsheet size={15} className="emit-target-icon" />
          <div className="emit-target-meta">
            <div className="emit-target-title-row">
              <strong>本地文件导出</strong>
              <span className="emit-badge">无需连接器</span>
            </div>
            <p className="emit-target-desc">额外落盘生成 JSONL / JSON / CSV / Excel 文件到运行产物目录。</p>
          </div>
        </label>

        {activeTargets.includes("local_file") && (
          <div className="emit-target-body">
            <div className="emit-override-grid">
              <div className="emit-field">
                <label>文件格式</label>
                <Select
                  size="small"
                  value={exportFormat === "none" ? "jsonl" : exportFormat}
                  onChange={(val) => onChangeConfig({ exportFormat: String(val || "jsonl") })}
                >
                  <Select.Option value="jsonl">JSON Lines (.jsonl)</Select.Option>
                  <Select.Option value="json">格式化 JSON (.json)</Select.Option>
                  <Select.Option value="csv">表格 CSV (.csv)</Select.Option>
                  <Select.Option value="xlsx">Excel (.xlsx)</Select.Option>
                </Select>
              </div>
              <div className="emit-field">
                <label>导出相对路径 (可选)</label>
                <input
                  className="studio-input"
                  placeholder="留空自动存入 artifacts/"
                  value={typeof cfg.exportPath === "string" ? cfg.exportPath : ""}
                  onChange={(e) => onChangeConfig({ exportPath: e.target.value })}
                />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Shared MQ/Webhook delivery options & error handling */}
      {hasAnyExternalChecked && (
        <div className="emit-policy-box">
          <div className="emit-override-grid">
            <div className="emit-field">
              <label>投递粒度</label>
              <Select
                size="small"
                value={deliveryMode}
                onChange={(val) => onChangeConfig({ deliveryMode: String(val || "per_record") })}
              >
                <Select.Option value="per_record">逐条发送 (每条数据一条消息)</Select.Option>
                <Select.Option value="batch">按批发送 (整批打包一条消息)</Select.Option>
              </Select>
            </div>
            <div className="emit-field">
              <label>推送失败策略</label>
              <Select
                size="small"
                value={onTargetError}
                onChange={(val) => onChangeConfig({ onTargetError: String(val || "fail_task") })}
              >
                <Select.Option value="fail_task">使当前任务失败</Select.Option>
                <Select.Option value="continue_and_log">记录异常并继续</Select.Option>
              </Select>
            </div>
          </div>
          <label className="emit-envelope-row">
            <span>附加任务元数据信封 (runId / ruleId / datasetName)</span>
            <Switch
              size="small"
              checked={wrapEnvelope}
              onChange={(checked) => onChangeConfig({ wrapEnvelope: checked })}
            />
          </label>
        </div>
      )}

      <div className="emit-runtime-note" role="note">
        <Info size={14} />
        <span>编排器「运行完整流程」、任务中心及计划任务会执行入库与外部投递；「样本试跑」与「单步试跑」仅用于调试，不会入库或推送外部目标。</span>
      </div>
    </div>
  );
}

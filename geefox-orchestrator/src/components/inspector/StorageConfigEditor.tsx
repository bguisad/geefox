import React, { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Cloud, FolderOpen, HardDrive, Settings2 } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { StudioSelect as Select } from "@/components/ui/StudioSelect";
import { useI18n } from "@/i18n";
import { useNodeCatalog } from "@/engine/nodePackages";
import { openNodeManager } from "@/store/useNodeManagerStore";
import { useWorkflowStore } from "@/store/useWorkflowStore";
import type { GFlowNode } from "@/protocol/types";

interface StorageProfileSummary {
  id: string;
  name: string;
  driver: string;
  isDefault: boolean;
  valid: boolean;
  lastTestStatus?: "ok" | "error" | null;
}

const DRIVER_BADGE_LABELS: Record<string, string> = {
  s3: "S3",
  webdav: "WebDAV",
  google_drive: "Google Drive",
  clouddrive2_grpc: "CloudDrive2",
};

function keyFor(base: string, prefix: "" | "export"): string {
  if (!prefix) return base;
  return `${prefix}${base[0].toUpperCase()}${base.slice(1)}`;
}

export function StorageConfigEditor({
  node,
  onChangeConfig,
  renderParamByKey,
  keyPrefix = "",
  compact = false,
}: {
  node: GFlowNode;
  onChangeConfig: (patch: Record<string, any>) => void;
  renderParamByKey?: (key: string) => ReactNode;
  keyPrefix?: "" | "export";
  compact?: boolean;
}) {
  const { t } = useI18n();
  const catalog = useNodeCatalog();
  const workflow = useWorkflowStore((s) => s.workflow);
  const [fetchedProfiles, setFetchedProfiles] = useState<StorageProfileSummary[] | null>(null);

  const kMode = keyFor("storageMode", keyPrefix);
  const kLocalDir = keyFor("localDir", keyPrefix);
  const kProfileId = keyFor("storageProfileId", keyPrefix);
  const kRemoteDir = keyFor("remoteDir", keyPrefix);
  const kConflict = keyFor("conflictPolicy", keyPrefix);
  const kRetention = keyFor("localRetention", keyPrefix);

  const cfg = node.config || {};
  const mode = String(cfg[kMode] || "local") as "local" | "local_dir" | "remote";
  const localDir = String(cfg[kLocalDir] || "");
  const profileId = String(cfg[kProfileId] || "");
  const remoteDir = String(cfg[kRemoteDir] || "");
  const conflictPolicy = String(cfg[kConflict] || "unique_suffix");
  const localRetention = String(cfg[kRetention] || "keep");

  const catalogProfiles = useMemo<StorageProfileSummary[]>(() => {
    const pkgs = catalog?.packages ?? [];
    for (const pkg of pkgs) {
      const nc = pkg.nodeConfigs?.["extract.media"];
      if (nc?.configTargetId === "storage.backend" && Array.isArray(nc.profiles)) {
        return nc.profiles.map((p) => ({
          id: p.id,
          name: p.name,
          driver: String(p.values?.driver || "s3"),
          isDefault: Boolean(p.isDefault),
          valid: Boolean(p.valid),
          lastTestStatus: p.lastTestStatus,
        }));
      }
    }
    return [];
  }, [catalog]);

  const loadProfiles = useCallback(async () => {
    try {
      const resp = await fetch("/api/actuator/node-manager/storage/profiles", {
        cache: "no-store",
        signal: AbortSignal.timeout(2500),
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (Array.isArray(data?.profiles)) {
        setFetchedProfiles(data.profiles);
      }
    } catch {
      // Fallback gracefully to catalog profiles
    }
  }, []);

  useEffect(() => {
    if (mode === "remote") {
      void loadProfiles();
    }
  }, [mode, loadProfiles]);

  const profiles = catalogProfiles.length > 0 ? catalogProfiles : (fetchedProfiles ?? []);
  const defaultProfile = profiles.find((p) => p.isDefault) ?? profiles[0];
  const selectedProfile = profileId ? profiles.find((p) => p.id === profileId) : defaultProfile;

  const openStorageManager = () => {
    openNodeManager({
      packageId: "builtin.core",
      nodeType: "extract.media",
      targetId: "storage.backend",
      openConfig: true,
      workflowContext: workflow,
    });
  };

  const badgeText =
    mode === "local"
      ? t("本机产物仓")
      : mode === "local_dir"
        ? t("本机指定目录")
        : selectedProfile
          ? (DRIVER_BADGE_LABELS[selectedProfile.driver] || selectedProfile.driver)
          : t("远端存储");

  const HeaderIcon = mode === "local" ? HardDrive : mode === "local_dir" ? FolderOpen : Cloud;

  const renderField = (key: string, fallback: ReactNode) => {
    if (!keyPrefix && renderParamByKey) {
      const rendered = renderParamByKey(key);
      if (rendered) return rendered;
    }
    return fallback;
  };

  return (
    <div
      className={`rounded-xl border border-slate-800 bg-slate-950/50 ${compact ? "p-2.5 space-y-2.5" : "p-3 space-y-3"}`}
      data-storage-config-editor={keyPrefix || "default"}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-medium text-slate-200">
          <HeaderIcon size={14} className={mode === "remote" ? "text-sky-400" : mode === "local_dir" ? "text-amber-400" : "text-slate-400"} />
          <span>{t("文件存储位置")}</span>
        </div>
        <span className="rounded px-1.5 py-0.5 text-[10px] font-medium bg-slate-800 text-slate-300 border border-slate-700">
          {badgeText}
        </span>
      </div>

      <div className="emit-field">
        <label>{t("存储方式")}</label>
        <Select
          size="small"
          className="w-full"
          value={mode}
          onChange={(val) => onChangeConfig({ [kMode]: String(val || "local") })}
          options={[
            { value: "local", label: t("本机产物仓 (默认)") },
            { value: "local_dir", label: t("本机指定目录 / 挂载盘 (兼容 CloudDrive2 挂载)") },
            { value: "remote", label: t("对象存储 / 云盘 (S3 / WebDAV / Google Drive / CloudDrive2)") },
          ]}
          aria-label={t("存储方式")}
        />
      </div>

      {mode === "local_dir" && (
        <div className="space-y-2.5">
          {renderField(
            kLocalDir,
            <div className="emit-field">
              <label>{t("本机保存目录绝对路径")}</label>
              <input
                type="text"
                className="studio-input"
                placeholder={t("D:/GeeFoxMedia 或 Z:/115/geefox")}
                value={localDir}
                onChange={(e) => onChangeConfig({ [kLocalDir]: e.target.value })}
              />
            </div>,
          )}
        </div>
      )}

      {mode === "remote" && (
        <div className="space-y-2.5">
          <div className="emit-field">
            <div className="flex items-center justify-between gap-2">
              <label>{t("远端存储配置")}</label>
              <StudioButton
                type="button"
                className="studio-button emit-go-config-btn"
                onClick={openStorageManager}
              >
                <Settings2 size={12} />
                <span>{t("管理存储配置")}</span>
              </StudioButton>
            </div>
            <Select
              size="small"
              className="w-full"
              value={profileId}
              onChange={(val) => onChangeConfig({ [kProfileId]: String(val || "") })}
              options={[
                {
                  value: "",
                  label: defaultProfile
                    ? t("跟随默认 ({name})", { name: `${defaultProfile.name} · ${DRIVER_BADGE_LABELS[defaultProfile.driver] || defaultProfile.driver}` })
                    : t("尚未配置远端存储，请点击右上角管理配置"),
                },
                ...profiles.map((p) => ({
                  value: p.id,
                  label: `${p.name} · ${DRIVER_BADGE_LABELS[p.driver] || p.driver}${p.isDefault ? t(" (默认)") : ""}${p.valid ? "" : t(" · 未完整")}`,
                })),
              ]}
              aria-label={t("远端存储配置")}
            />
          </div>
          {profiles.length === 0 && (
            <p className="text-[11px] text-amber-300/90 leading-relaxed">
              {t("暂无远端存储配置。点击「管理存储配置」可添加 S3 / R2 / MinIO、WebDAV、Google Drive 或 CloudDrive2 gRPC。")}
            </p>
          )}
        </div>
      )}

      {(mode === "local_dir" || mode === "remote") && (
        <div className="space-y-2.5 pt-1 border-t border-slate-800/80">
          {renderField(
            kRemoteDir,
            <div className="emit-field">
              <label>{t("子目录 / 路径模板 (可选)")}</label>
              <input
                type="text"
                className="studio-input"
                placeholder={t("screenshots/{{ date }}")}
                value={remoteDir}
                onChange={(e) => onChangeConfig({ [kRemoteDir]: e.target.value })}
              />
            </div>,
          )}

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div className="emit-field">
              <label>{t("同名文件策略")}</label>
              <Select
                size="small"
                className="w-full"
                value={conflictPolicy}
                onChange={(val) => onChangeConfig({ [kConflict]: String(val || "unique_suffix") })}
                options={[
                  { value: "unique_suffix", label: t("追加后缀防覆盖") },
                  { value: "overwrite", label: t("覆盖旧文件") },
                  { value: "skip", label: t("已存在则跳过") },
                ]}
                aria-label={t("同名文件策略")}
              />
            </div>
            <div className="emit-field">
              <label>{t("本机临时副本")}</label>
              <Select
                size="small"
                className="w-full"
                value={localRetention}
                onChange={(val) => onChangeConfig({ [kRetention]: String(val || "keep") })}
                options={[
                  { value: "keep", label: t("保留本机副本") },
                  { value: "cleanup_after_run", label: t("流程结束后清理") },
                ]}
                aria-label={t("本机临时副本")}
              />
            </div>
          </div>
          {localRetention === "cleanup_after_run" && (
            <p className="text-[11px] text-slate-400 leading-relaxed">
              {t("整次流程运行期间本机副本仍保留，供 OCR / LLM 等下游节点读取；流程结束时自动清理。")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

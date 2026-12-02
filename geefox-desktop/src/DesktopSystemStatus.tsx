import { useEffect, useId, useRef, useState } from "react";
import { ArrowRightLeft, ChevronDown } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import { useI18n } from "@/i18n";

function StatusDot({ status }: { status: "healthy" | "partial" | "unavailable" }) {
  return <span className="desktop-status-dot" data-status={status} aria-hidden="true" />;
}

export function DesktopSystemStatus({ actuatorOnline, agentOnline, runtimeReady, runtimeName, runtimeAvailability, onSwitchRuntime }: {
  actuatorOnline: boolean;
  agentOnline: boolean;
  runtimeReady: boolean;
  runtimeName: string;
  runtimeAvailability: string;
  onSwitchRuntime: () => void;
}) {
  const { t, translateRuntimeMessage } = useI18n();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const ready = Number(actuatorOnline) + Number(agentOnline) + Number(runtimeReady);
  const overall = ready === 3 ? "healthy" : ready === 0 ? "unavailable" : "partial";
  const label = { healthy: t("正常"), partial: t("部分异常"), unavailable: t("全部异常") }[overall];

  useEffect(() => {
    if (!open) return;
    const dismissOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false);
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    };
    document.addEventListener("pointerdown", dismissOutside, true);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside, true);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [open]);

  return (
    <div className="desktop-system-status" ref={root}>
      <StudioButton ref={trigger} className="studio-button desktop-system-status-button"
        aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(!open)}>
        <StatusDot status={overall} />
        <span>{t("系统状态：{status}", { status: label })}</span>
        <ChevronDown size={13} aria-hidden="true" />
      </StudioButton>
      {open && <section id={panelId} className="floating-panel desktop-system-status-panel" aria-label={t("系统状态详情")}>
        <dl>
          {([["Actuator", actuatorOnline], ["Agent", agentOnline]] as const).map(([name, online]) => (
            <div className="desktop-system-status-row" key={name}>
              <dt>{t("{name}：", { name })}</dt>
              <dd><StatusDot status={online ? "healthy" : "unavailable"} />{online ? t("在线") : t("离线")}</dd>
            </div>
          ))}
          <div className="desktop-system-status-row desktop-system-runtime-row">
            <dt>{t("执行环境：")}</dt>
            <dd>
              <StatusDot status={runtimeReady ? "healthy" : "unavailable"} />
              <span className="desktop-system-runtime-name" title={translateRuntimeMessage(runtimeAvailability)}>{translateRuntimeMessage(runtimeName)}</span>
              <StudioButton className="studio-icon-button" aria-label={t("切换执行环境")} title={t("切换执行环境")}
                onClick={() => { setOpen(false); onSwitchRuntime(); }}><ArrowRightLeft size={14} aria-hidden="true" /></StudioButton>
            </dd>
          </div>
        </dl>
      </section>}
    </div>
  );
}

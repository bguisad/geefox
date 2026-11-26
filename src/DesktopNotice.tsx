import { Check, CircleAlert, LoaderCircle, Square, X } from "lucide-react";
import { StudioButton } from "@/components/ui/StudioButton";
import type { RunFeedback } from "@/components/WorkflowRunControls";
import { formatDuration } from "./formatDuration";

export type OperationNotice = Pick<RunFeedback, "title" | "detail"> & {
  state: "success" | "error" | "stopped";
};
export const SETTINGS_SAVED_TITLE = "保存成功";

export function DesktopNotice({ feedback, onDismiss }: {
  feedback: Omit<RunFeedback, "workflowId">;
  onDismiss?: () => void;
}) {
  const Icon = { running: LoaderCircle, success: Check, stopped: Square, error: CircleAlert }[feedback.state];
  const metadata = [feedback.rows == null ? null : `${feedback.rows} 条数据`,
    feedback.durationMs == null ? null : formatDuration(feedback.durationMs)].filter(Boolean).join(" · ");
  return <div className="floating-panel run-feedback" data-state={feedback.state}>
    <span className="run-feedback-icon"><Icon size={15} aria-hidden="true" /></span>
    <div className="run-feedback-copy" role={feedback.state === "error" ? "alert" : "status"}>
      <strong>{feedback.title}</strong>
      {(feedback.detail || metadata) && <span>{feedback.detail || metadata}</span>}
    </div>
    {onDismiss && <StudioButton className="studio-icon-button" aria-label="关闭提示" onClick={onDismiss}><X size={14} /></StudioButton>}
  </div>;
}

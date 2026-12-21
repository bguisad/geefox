import { useEffect, useRef, useState } from "react";
import { t, translateRuntimeMessage } from "@/i18n";

export async function requireSuccess(response: Response, fallback: string) {
  if (response.ok) return;
  const payload = await response.json().catch(() => null);
  const detail = typeof payload?.detail === "string" ? payload.detail : "";
  throw new Error(
    detail
      ? translateRuntimeMessage(detail)
      : t("{message}（HTTP {status}）", { message: t(fallback), status: response.status }),
  );
}

export interface DesktopEventHandlers {
  onTasksChanged?: () => void;
  onRulesChanged?: () => void;
  onSchedulesChanged?: () => void;
  onDataChanged?: () => void;
  onRuntimesChanged?: () => void;
  onProxiesChanged?: () => void;
  onReconnect?: () => void;
  onVisible?: () => void;
}

const DEBOUNCE_MS = 150;

export function useDesktopEvents(enabled: boolean, handlers: DesktopEventHandlers) {
  const [connected, setConnected] = useState(false);
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      setConnected(false);
      return;
    }

    let closed = false;
    let hadOpen = false;
    const timers = new Map<string, number>();

    const trigger = (key: string, fn: (() => void) | undefined) => {
      if (!fn || closed) return;
      const prev = timers.get(key);
      if (prev !== undefined) window.clearTimeout(prev);
      timers.set(
        key,
        window.setTimeout(() => {
          timers.delete(key);
          if (!closed) fn();
        }, DEBOUNCE_MS),
      );
    };

    const source = new EventSource("/api/actuator/desktop/events");

    const onOpen = () => {
      if (closed) return;
      setConnected(true);
      if (hadOpen) {
        trigger("reconnect", handlersRef.current.onReconnect);
      }
      hadOpen = true;
    };

    const onError = () => {
      if (closed) return;
      setConnected(false);
    };

    const bind = (eventName: string, key: string, getter: () => (() => void) | undefined) => {
      const listener = () => trigger(key, getter());
      source.addEventListener(eventName, listener);
      return () => source.removeEventListener(eventName, listener);
    };

    source.addEventListener("open", onOpen);
    source.addEventListener("error", onError);

    const unbinders = [
      bind("tasks.changed", "tasks", () => handlersRef.current.onTasksChanged),
      bind("rules.changed", "rules", () => handlersRef.current.onRulesChanged),
      bind("schedules.changed", "schedules", () => handlersRef.current.onSchedulesChanged),
      bind("data.changed", "data", () => handlersRef.current.onDataChanged),
      bind("runtimes.changed", "runtimes", () => handlersRef.current.onRuntimesChanged),
      bind("proxies.changed", "proxies", () => handlersRef.current.onProxiesChanged),
    ];

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible" && !closed) {
        trigger("visible", handlersRef.current.onVisible);
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      closed = true;
      setConnected(false);
      for (const timer of timers.values()) window.clearTimeout(timer);
      timers.clear();
      source.removeEventListener("open", onOpen);
      source.removeEventListener("error", onError);
      for (const unbind of unbinders) unbind();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      source.close();
    };
  }, [enabled]);

  return { connected };
}

import { useSyncExternalStore } from "react";
import { loadExtensionSpecs, type NodeCatalog, type NodeSpec } from "@/protocol/types";

let catalog: NodeCatalog | null = null;
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function useNodeCatalog() {
  return useSyncExternalStore(subscribe, () => catalog);
}

function updateCatalog(next: NodeCatalog) {
  if (JSON.stringify(catalog) === JSON.stringify(next)) return;
  loadExtensionSpecs(next);
  catalog = next;
  listeners.forEach(listener => listener());
}

const API = "/api/actuator";

export async function checkedResponse(response: Response) {
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const detail = data?.detail;
    throw new Error(typeof detail === "string" ? detail
      : Array.isArray(detail) ? detail.map(item => [item.loc?.slice(1).join("."), item.msg].filter(Boolean).join(" · ")).join("\n")
      : "Actuator 暂未提供节点包服务。");
  }
  return response;
}

export async function refreshNodeCatalog(signal?: AbortSignal) {
  const current = catalog;
  const response = await checkedResponse(await fetch(`${API}/protocol/node-specs`, { signal, cache: "no-store" }));
  const next: NodeCatalog = await response.json();
  if (!signal?.aborted && current === catalog) updateCatalog(next);
}

export async function installNodePackage(blob: Blob) {
  const response = await checkedResponse(await fetch(`${API}/node-packages`, {
    method: "POST", body: blob, headers: { "Content-Type": "application/zip" },
  }));
  const result: { type: string; catalog: NodeCatalog } = await response.json();
  updateCatalog(result.catalog);
  return result.type;
}

export async function inspectNodePackage(blob: Blob): Promise<NodeSpec> {
  const response = await checkedResponse(await fetch(`${API}/node-packages/inspect`, { method: "POST", body: blob }));
  return response.json();
}

export async function removeNodePackage(type: string) {
  const response = await checkedResponse(await fetch(`${API}/node-packages/${encodeURIComponent(type)}`, { method: "DELETE" }));
  updateCatalog(await response.json());
}

export async function postNodeDraft(action: "export" | "test", payload: unknown) {
  return checkedResponse(await fetch(`${API}/node-packages/${action}`, {
    method: "POST", body: JSON.stringify(payload), headers: { "Content-Type": "application/json" },
  }));
}

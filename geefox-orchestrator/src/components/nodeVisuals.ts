import {
  AppWindow, Braces, Code2, Crosshair, Database, FileDown, FormInput,
  GitBranch, Globe, Keyboard, Layers, ListFilter, Mouse, MousePointerClick, Radar,
  ScanLine, ShieldCheck, Table2, Timer, Waypoints, type LucideIcon,
} from "lucide-react";

const categoryIcons: Record<string, LucideIcon> = {
  context: Globe,
  interact: MousePointerClick,
  wait: Timer,
  extract: Database,
  control: GitBranch,
  data: Braces,
};

const nodeIcons: Record<string, LucideIcon> = {
  "flow.start": Waypoints,
  "page.tab_scope": Layers,
  "page.network_tap": Radar,
  "page.emulate": AppWindow,
  "page.storage": Database,
  "interact.form": FormInput,
  "interact.focus": Crosshair,
  "interact.keyboard": Keyboard,
  "interact.pointer": Mouse,
  "wait.assert": ShieldCheck,
  "extract.table": Table2,
  "extract.element_info": ScanLine,
  "control.try_catch": ShieldCheck,
  "data.transform": ListFilter,
  "code.script": Code2,
  "output.emit": FileDown,
};

export function getNodeIcon(type: string, category?: string) {
  return nodeIcons[type] ?? categoryIcons[category ?? ""] ?? Code2;
}

import { StrictMode, type ComponentType } from "react";
import { createRoot } from "react-dom/client";
import type { Bridge } from "./bridge";
import { connectMcpBridge } from "./mcpBridge";
import "./style.css";

export type ViewProps = { bridge: Bridge };

export function mount(name: string, View: ComponentType<ViewProps>): void {
  const root = createRoot(document.getElementById("root")!);
  connectMcpBridge(name).then(
    (bridge) => root.render(<StrictMode><View bridge={bridge} /></StrictMode>),
    (err: unknown) => root.render(<p className="error">Bağlantı kurulamadı: {String(err)}</p>),
  );
}

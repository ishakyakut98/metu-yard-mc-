import { App, applyDocumentTheme, applyHostFonts, applyHostStyleVariables } from "@modelcontextprotocol/ext-apps";
import type { McpUiHostContext } from "@modelcontextprotocol/ext-apps";
import { type Bridge, type ToolResult, toToolResult } from "./bridge";

function applyContext(ctx: Partial<McpUiHostContext> | undefined): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
}

/** MCP Apps köprüsü: Claude (ya da başka bir MCP Apps host'u) içinde çalışır. */
export async function connectMcpBridge(name: string): Promise<Bridge> {
  const app = new App({ name: `odtu-asistan-${name}`, version: "0.1.0" }, {}, { autoResize: true });
  const listeners: Array<(r: ToolResult) => void> = [];
  let last: ToolResult | null = null;
  // connect'ten önce: ilk sonuç kaçmasın.
  app.ontoolresult = (params) => {
    last = toToolResult(params);
    for (const cb of listeners) cb(last);
  };
  app.onhostcontextchanged = (ctx) => applyContext(ctx);
  await app.connect();
  applyContext(app.getHostContext());
  return {
    hostProvidesResult: true,
    async callTool<T>(toolName: string, args: Record<string, unknown> = {}) {
      return toToolResult<T>(await app.callServerTool({ name: toolName, arguments: args }));
    },
    onToolResult(cb) {
      listeners.push(cb);
      if (last) cb(last);
      return () => {
        const i = listeners.indexOf(cb);
        if (i >= 0) listeners.splice(i, 1);
      };
    },
    async openLink(url) {
      await app.openLink({ url });
    },
  };
}

/**
 * Görünümlerin dış dünyayla tek bağı. MCP Apps'te `connectMcpBridge` (App.callServerTool), Tauri'de
 * `httpBridge` (odtu api) aynı arayüzü uygular; görünümler hangisinde çalıştığını bilmez.
 */
export interface ToolResult<T = unknown> {
  /** structuredContent; yoksa metin içeriğin JSON'u; o da değilse null. */
  data: T | null;
  /** Metin içerik (hata mesajı göstermek için). */
  text: string;
  isError: boolean;
}

export interface Bridge {
  callTool<T = unknown>(name: string, args?: Record<string, unknown>): Promise<ToolResult<T>>;
  /**
   * Host'un görünümü açtıran tool sonucunu ilettiği yer (MCP Apps: ui/notifications/tool-result).
   * Host böyle bir sonuç göndermiyorsa (Tauri) `hostProvidesResult` false olur, görünüm tool'u kendisi çağırır.
   */
  onToolResult(cb: (r: ToolResult) => void): () => void;
  readonly hostProvidesResult: boolean;
  /** Bağlantıyı host'un kendi tarayıcısında açar (görünüm kendisi dışarıya bağlanmaz). */
  openLink(url: string): Promise<void>;
}

interface RawResult {
  content?: Array<{ type: string; text?: string }>;
  structuredContent?: unknown;
  isError?: boolean;
}

export function toToolResult<T>(raw: RawResult): ToolResult<T> {
  const text = (raw.content ?? []).filter((c) => c.type === "text").map((c) => c.text ?? "").join("\n");
  let data = (raw.structuredContent ?? null) as T | null;
  if (data === null && text) {
    try {
      data = JSON.parse(text) as T;
    } catch {
      data = null;
    }
  }
  return { data, text, isError: raw.isError === true };
}

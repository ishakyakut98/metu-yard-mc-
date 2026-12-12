import { type Bridge, type ToolResult, toToolResult } from "./bridge";

/** Tauri'nin `withGlobalTauri` ile verdiği küçük yüzey (ek npm paketi gerekmez). */
interface TauriGlobal {
  core: { invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> };
}
declare global {
  interface Window {
    __TAURI__?: TauriGlobal;
  }
}

export interface ApiInfo {
  port: number;
  token: string;
}

export interface Confirmation {
  summary: string;
  preview: unknown;
  state: string;
}

/** Yazan tool'un onayını kullanıcıya soran fonksiyon (uygulama kabuğu kendi diyaloğunu verir). */
export type Confirm = (c: Confirmation) => Promise<boolean>;

export function tauri(): TauriGlobal {
  if (!window.__TAURI__) throw new Error("Tauri dışında çalışıyor");
  return window.__TAURI__;
}

/** Sidecar'ın (odtu api) portu ve tek seferlik token'ı; Rust tarafı sidecar'ı başlatıp bekler.
 *  Yalnızca geliştirme sunucusunda (vite dev) Tauri yoksa adres çubuğundaki #port=..&token=.. kullanılır. */
export async function apiInfo(): Promise<ApiInfo> {
  if (!window.__TAURI__ && import.meta.env.DEV) {
    const h = new URLSearchParams(location.hash.slice(1));
    const port = Number(h.get("port"));
    const token = h.get("token");
    if (port && token) return { port, token };
    throw new Error("Geliştirme: `odtu api` çıktısındaki port ve token'ı adrese #port=…&token=… olarak ekle");
  }
  return tauri().core.invoke<ApiInfo>("api_info");
}

export class HttpError extends Error {
  constructor(readonly status: number, path: string) {
    super(status === 401 ? "Çekirdekle oturum geçersiz; uygulamayı yeniden aç." : `${path}: HTTP ${status}`);
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
/** fetch'in ağ hatası (bağlantı reddedildi vb.) — HTTP hatası değil. */
const isNetworkError = (e: unknown) => e instanceof TypeError;

export interface SyncEvent {
  phase: "start" | "done" | "error" | "end";
  step?: number;
  steps?: number;
  label?: string;
  ok?: boolean;
  message?: string;
  runs?: Array<{ command: string; ok: boolean; output: string }>;
}

export class Api {
  constructor(private readonly info: ApiInfo) {}

  private url(path: string) {
    return `http://127.0.0.1:${this.info.port}${path}`;
  }

  private headers() {
    return { Authorization: `Bearer ${this.info.token}`, "Content-Type": "application/json" };
  }

  /** Çekirdek portu basıp dinlemeye başlamadan önce bağlantı reddedilebilir: ağ hatalarında kısa
   *  aralıklarla yeniden dener (HTTP hataları tekrarlanmaz). */
  async request<T>(method: "GET" | "POST", path: string, body?: unknown, retries = 3): Promise<T> {
    for (let attempt = 0; ; attempt++) {
      try {
        const r = await fetch(this.url(path), {
          method,
          headers: this.headers(),
          body: body === undefined ? undefined : JSON.stringify(body),
        });
        if (!r.ok) throw new HttpError(r.status, path);
        return (await r.json()) as T;
      } catch (e) {
        if (!isNetworkError(e) || attempt >= retries) {
          throw isNetworkError(e) ? new Error("Çekirdeğe bağlanılamadı (odtu api yanıt vermiyor).") : e;
        }
        await sleep(300 * (attempt + 1));
      }
    }
  }

  /** Çekirdek istek kabul edene kadar bekler (en çok ~20 sn). */
  async ready(timeoutMs = 20_000): Promise<void> {
    const until = Date.now() + timeoutMs;
    for (;;) {
      try {
        await this.request("GET", "/tools", undefined, 0);
        return;
      } catch (e) {
        if (e instanceof HttpError || Date.now() > until) throw e;
        await sleep(400);
      }
    }
  }

  /** Canlı sync: her adım bir JSON satırı olarak gelir. */
  async syncStream(source: string, onEvent: (e: SyncEvent) => void): Promise<SyncEvent | null> {
    const r = await fetch(this.url("/sync/stream"), { method: "POST", headers: this.headers(), body: JSON.stringify({ source }) });
    if (!r.ok || !r.body) throw new HttpError(r.status, "/sync/stream");
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let end: SyncEvent | null = null;
    for (;;) {
      const { value, done } = await reader.read();
      if (value) buf += dec.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        const ev = JSON.parse(line) as SyncEvent;
        if (ev.phase === "end") end = ev;
        onEvent(ev);
      }
      if (done) return end;
    }
  }
}

type RawToolResponse = Parameters<typeof toToolResult>[0] & { confirmation?: Confirmation };

const cancelled = <T,>(): ToolResult<T> => {
  const body = { outcome: "cancelled", message: "Vazgeçildi; hiçbir şey yazılmadı." };
  return { data: body as T, text: JSON.stringify(body), isError: false };
};

/** Masaüstü köprüsü: aynı görünümler, veri `odtu api` üzerinden. Yazmalar önce kullanıcıya sorulur. */
export function httpBridge(api: Api, confirm: Confirm, defaults: Record<string, Record<string, unknown>> = {}): Bridge {
  const callTool = async <T,>(name: string, args: Record<string, unknown> = {}): Promise<ToolResult<T>> => {
    const merged = { ...(defaults[name] ?? {}), ...args };
    const post = (confirmState?: string) =>
      api.request<RawToolResponse>("POST", `/tools/${name}`, { arguments: merged, confirm: confirmState });
    let res = await post();
    // Onaylanan özet bu arada değişirse yeni haliyle bir kez daha sorulur; ikinci kez değişirse durur.
    for (let round = 0; res.confirmation; round++) {
      if (round >= 2) throw new Error("Kaydedilecek değer sürekli değişti; tekrar dene.");
      if (!(await confirm(res.confirmation))) return cancelled<T>();
      res = await post(res.confirmation.state);
    }
    return toToolResult<T>(res);
  };
  return {
    hostProvidesResult: false,
    callTool,
    onToolResult() {
      /* masaüstünde host sonucu yok: görünüm tool'u kendisi çağırır */
      return () => {};
    },
    async openLink(url: string) {
      if (window.__TAURI__) await tauri().core.invoke("open_link", { url });
      else window.open(url, "_blank", "noopener");
    },
  };
}

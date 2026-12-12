import { useCallback, useRef, useState } from "react";
import type { Api, SyncEvent } from "../httpBridge";

export type SyncLine = { label: string; state: "running" | "ok" | "error"; message: string };
export interface SyncState {
  running: boolean;
  /** 0–1: biten adımlar + çalışan adımın yarısı. */
  progress: number;
  log: SyncLine[];
  /** Son sync'in sonucu (bu oturumda); hiç çalışmadıysa null. */
  lastOk: boolean | null;
  /** Her başarılı ya da yarım sync'te artar: görünümler yeniden yüklensin. */
  generation: number;
  start: () => Promise<void>;
}

export function useSync(api: Api, onDone?: () => void): SyncState {
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState(0);
  const [log, setLog] = useState<SyncLine[]>([]);
  const [lastOk, setLastOk] = useState<boolean | null>(null);
  const [generation, setGeneration] = useState(0);
  const busy = useRef(false);

  const start = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    setRunning(true);
    setProgress(0.03);
    setLog([]);
    const onEvent = (e: SyncEvent) => {
      const steps = e.steps ?? 1;
      if (e.phase === "start") {
        setProgress(((e.step ?? 0) + 0.4) / steps);
        setLog((l) => [...l, { label: e.label ?? "", state: "running", message: "" }]);
      } else if (e.phase === "done" || e.phase === "error") {
        setProgress(((e.step ?? 0) + 1) / steps);
        setLog((l) => l.map((x, i) => (i === l.length - 1 ? { ...x, state: e.ok ? "ok" : "error", message: e.ok ? "tamam" : e.message || "başarısız" } : x)));
      }
    };
    try {
      const end = await api.syncStream("all", onEvent);
      setLastOk(end?.ok ?? false);
    } catch (e) {
      setLastOk(false);
      setLog((l) => [...l, { label: "Sync", state: "error", message: e instanceof Error ? e.message : String(e) }]);
    } finally {
      busy.current = false;
      setRunning(false);
      setProgress(1);
      setGeneration((g) => g + 1);
      onDone?.();
    }
  }, [api, onDone]);

  return { running, progress, log, lastOk, generation, start };
}

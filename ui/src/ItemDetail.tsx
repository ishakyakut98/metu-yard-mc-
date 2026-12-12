import { useEffect, useState } from "react";
import type { Bridge } from "./bridge";
import { Badge, Skeleton, shortDate } from "./ui";

type FileMeta = {
  untrusted_name?: string; type?: string | null; size?: string | null; untrusted_folder_path?: string | null;
  untrusted_description?: string | null; text_index?: string | null;
};
type Item = {
  id: number; course?: string; kind?: string; module?: string; untrusted_title?: string;
  untrusted_folder?: string; untrusted_location?: string; untrusted_body?: string | null;
  body_truncated?: boolean; due_local?: string; ends_local?: string; remaining?: string; url?: string;
  overdue?: boolean; submitted?: boolean; removed_local?: string;
  file?: FileMeta; files?: Array<{ id: number; untrusted_title: string; added_local?: string | null }>; files_total?: number;
};

const INDEX: Record<string, [string, "ok" | "warn" | undefined]> = {
  ok: ["metni okundu", "ok"], image_only: ["yalnızca görsel", "warn"], no_text: ["metin yok", "warn"],
  unsupported: ["okunamayan tür", "warn"], too_large: ["çok büyük", "warn"], error: ["okunamadı", "warn"],
  pending: ["sırada", undefined],
};

/** get_item ayrıntısı. untrusted_* alanlar düz metin olarak basılır (HTML yorumlanmaz). */
export function ItemDetail({ bridge, id, onClose }: { bridge: Bridge; id: number; onClose: () => void }) {
  const [current, setCurrent] = useState(id);
  const [item, setItem] = useState<Item | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setCurrent(id), [id]);
  useEffect(() => {
    let live = true;
    setItem(null);
    setError(null);
    bridge.callTool<{ item?: Item; error?: { message: string } }>("get_item", { id: current }).then(
      (r) => {
        if (!live) return;
        if (r.data?.item) setItem(r.data.item);
        else setError(r.data?.error?.message ?? (r.text || "Kayıt okunamadı."));
      },
      (e: unknown) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => { live = false; };
  }, [bridge, current]);

  const index = item?.file?.text_index ? INDEX[item.file.text_index] : undefined;
  return (
    <aside className="detail" aria-live="polite" aria-label="Ayrıntı">
      <div className="detail-head">
        <strong>{item?.untrusted_title ?? (error ? "Kayıt" : "")}</strong>
        <button className="ghost" onClick={onClose} aria-label="Ayrıntıyı kapat">✕</button>
      </div>
      {error && <p className="error">{error}</p>}
      {!item && !error && <Skeleton rows={2} />}
      {item && (
        <>
          <div className="badges">
            {item.course && <Badge tone="accent">{item.course}</Badge>}
            {(item.module ?? item.kind) && <Badge>{item.module ?? item.kind}</Badge>}
            {item.submitted && <Badge tone="ok">teslim edildi</Badge>}
            {item.overdue && !item.submitted && <Badge tone="danger">süresi geçti</Badge>}
            {item.removed_local && <Badge tone="warn">kaldırıldı {shortDate(item.removed_local)}</Badge>}
          </div>
          {(item.untrusted_folder || item.untrusted_location || item.file?.untrusted_folder_path) && (
            <p className="meta">{[item.file?.untrusted_folder_path ?? item.untrusted_folder, item.untrusted_location].filter(Boolean).join(" · ")}</p>
          )}
          {item.due_local && (
            <p>
              <strong>{shortDate(item.due_local)}</strong>
              {item.ends_local && `–${item.ends_local.slice(11, 16)}`}
              {item.remaining && <span className="muted"> · {item.remaining}</span>}
            </p>
          )}
          {item.file && (
            <div className="notice">
              <span className="grow">
                {item.file.untrusted_name}
                {[item.file.type?.toUpperCase(), item.file.size].filter(Boolean).length > 0 &&
                  <span className="faint"> · {[item.file.type?.toUpperCase(), item.file.size].filter(Boolean).join(" · ")}</span>}
              </span>
              {index && <Badge tone={index[1]}>{index[0]}</Badge>}
            </div>
          )}
          {item.untrusted_body && <p className="body small">{item.untrusted_body}</p>}
          {item.body_truncated && <p className="faint small">Metin kısaltıldı.</p>}
          {item.file?.untrusted_description && !item.untrusted_body && <p className="body small">{item.file.untrusted_description}</p>}
          {item.files && item.files.length > 0 && (
            <div className="files">
              <h2>Klasördeki dosyalar ({item.files_total ?? item.files.length})</h2>
              {item.files.map((f) => (
                <button key={f.id} className="row" onClick={() => setCurrent(f.id)}>
                  <span className="grow title">{f.untrusted_title}</span>
                  {f.added_local && <span className="trail">{shortDate(f.added_local)}</span>}
                </button>
              ))}
              {item.files_total !== undefined && item.files_total > item.files.length &&
                <p className="faint small">+{item.files_total - item.files.length} dosya daha</p>}
            </div>
          )}
          <div className="page-actions">
            {current !== id && <button className="btn sm" onClick={() => setCurrent(id)}>← Geri</button>}
            {item.url && <button className="btn sm" onClick={() => void bridge.openLink(item.url!)}>Kaynağında aç ↗</button>}
          </div>
        </>
      )}
    </aside>
  );
}

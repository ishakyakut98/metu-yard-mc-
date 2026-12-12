import { type FormEvent, useEffect, useState } from "react";
import type { Bridge } from "../bridge";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { Badge, Card, Empty, Notice, Page, Segmented, shortDate, Skeleton, Status, type Tone } from "../ui";

type Triage = { category?: string; importance?: string; needs_reply?: boolean; action_needed?: boolean; untrusted_reason?: string };
type MailSummary = {
  id: number; date_local: string; course?: string; untrusted_from: string; untrusted_subject: string;
  untrusted_preview?: string; repeat_count?: number; attachment_count?: number; triage?: Triage;
};
type MailList = { count: number; total: number; truncated: boolean; next_offset: number | null; offset: number; mails: MailSummary[] };
type MailDetail = MailSummary & {
  untrusted_to?: string; untrusted_cc?: string; untrusted_body?: string; untrusted_attachments?: string[] | null; truncated?: boolean;
  error?: { message: string };
};

const IMPORTANCE: Record<string, Tone | undefined> = { "yüksek": "danger", normal: undefined, "düşük": undefined };
const fromName = (s: string) => s.replace(/<[^>]*>/, "").replaceAll('"', "").trim() || s;

export function MailView({ bridge }: ViewProps) {
  const [query, setQuery] = useState("");
  const [important, setImportant] = useState(false);
  const [days, setDays] = useState(30);
  const [hideAds, setHideAds] = useState(true);
  const list = useTool<MailList>(bridge, "search_mail", { days: 30 }, { keep: true });
  const [extra, setExtra] = useState<MailSummary[]>([]);
  const [more, setMore] = useState<{ next: number | null; busy: boolean }>({ next: null, busy: false });
  const [open, setOpen] = useState<number | null>(null);

  const args = (over: Record<string, unknown> = {}) => ({ query, important_only: important, days, ...over });
  const search = (over: Record<string, unknown> = {}) => { setExtra([]); void list.run(args(over)); };
  useEffect(() => setMore({ next: list.data?.next_offset ?? null, busy: false }), [list.data]);

  async function loadMore() {
    if (more.next === null) return;
    setMore({ ...more, busy: true });
    const r = await bridge.callTool<MailList>("search_mail", args({ offset: more.next })).catch(() => null);
    setExtra((x) => [...x, ...(r?.data?.mails ?? [])]);
    setMore({ next: r?.data?.next_offset ?? null, busy: false });
  }

  const mails = [...(list.data?.mails ?? []), ...extra].filter((m) => !hideAds || m.triage?.category !== "reklam");
  const submit = (e: FormEvent) => { e.preventDefault(); search(); };

  return (
    <Page
      title="Mail"
      sub={list.data && `${list.data.total} mail · son ${days} gün · salt okunur kopya`}
      detail={open !== null && <MailReader bridge={bridge} id={open} onClose={() => setOpen(null)} />}
    >
      <form className="page-actions" onSubmit={submit} role="search">
        <input type="search" placeholder="Konu, gönderen ya da metinde ara…" aria-label="Mailde ara" value={query}
               onChange={(e) => setQuery(e.target.value)} style={{ flex: 1, minWidth: 220 }} />
        <button className="btn primary" type="submit">Ara</button>
        <Segmented label="Gün" value={days} options={[[7, "7g"], [30, "30g"], [90, "90g"]]}
                   onChange={(n) => { setDays(n); search({ days: n }); }} />
        <label className="check"><input type="checkbox" checked={important} onChange={(e) => { setImportant(e.target.checked); search({ important_only: e.target.checked }); }} />Önemliler</label>
        <label className="check"><input type="checkbox" checked={hideAds} onChange={(e) => setHideAds(e.target.checked)} />Reklamları gizle</label>
      </form>
      <Status loading={list.loading && !list.data} error={list.error} retry={list.reload} rows={5} />
      {list.data && (
        <Card flush>
          {mails.length === 0 && <Empty icon="✉" title="Eşleşen mail yok" />}
          <div className="list">
            {mails.map((m) => {
              const tone = IMPORTANCE[m.triage?.importance ?? ""];
              return (
                <button key={m.id} className={`row ${open === m.id ? "selected" : ""}`} onClick={() => setOpen(m.id)} style={{ alignItems: "flex-start" }}>
                  <span className="grow">
                    <span className="title" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                      <strong>{fromName(m.untrusted_from)}</strong>
                      {m.course && <Badge tone="accent">{m.course}</Badge>}
                      {tone && <Badge tone={tone}>önemli</Badge>}
                      {m.triage?.action_needed && <Badge tone="warn">iş gerekiyor</Badge>}
                      {m.triage?.needs_reply && <Badge tone="warn">yanıt bekliyor</Badge>}
                      {(m.repeat_count ?? 1) > 1 && <Badge>×{m.repeat_count}</Badge>}
                    </span>
                    <span className="title" style={{ display: "block" }}>{m.untrusted_subject}</span>
                    {m.untrusted_preview && <span className="meta" style={{ display: "-webkit-box", WebkitLineClamp: 1, WebkitBoxOrient: "vertical", overflow: "hidden" }}>{m.untrusted_preview}</span>}
                  </span>
                  <span className="trail">{shortDate(m.date_local)}</span>
                </button>
              );
            })}
          </div>
          {more.next !== null && (
            <div style={{ padding: "8px 16px" }}>
              <button className="btn sm" disabled={more.busy} onClick={() => void loadMore()}>{more.busy ? "Yükleniyor…" : "Daha fazla"}</button>
            </div>
          )}
        </Card>
      )}
    </Page>
  );
}

/** Mail metni düz metin basılır (HTML yorumlanmaz, bağlantılar tıklanmaz). */
function MailReader({ bridge, id, onClose }: { bridge: Bridge; id: number; onClose: () => void }) {
  const [mail, setMail] = useState<MailDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [drafting, setDrafting] = useState(false);

  useEffect(() => {
    let live = true;
    setMail(null);
    setError(null);
    setDrafting(false);
    bridge.callTool<MailDetail>("read_mail", { id }).then(
      (r) => { if (!live) return; if (r.data?.error) setError(r.data.error.message); else setMail(r.data); },
      (e: unknown) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => { live = false; };
  }, [bridge, id]);

  return (
    <aside className="detail" aria-label="Mail">
      <div className="detail-head">
        <strong>{mail?.untrusted_subject ?? ""}</strong>
        <button className="ghost" onClick={onClose} aria-label="Maili kapat">✕</button>
      </div>
      {error && <p className="error">{error}</p>}
      {!mail && !error && <Skeleton rows={3} />}
      {mail && (
        <>
          <div className="meta" style={{ display: "grid", gap: 2 }}>
            <span><span className="faint">Kimden</span> {mail.untrusted_from}</span>
            {mail.untrusted_to && <span><span className="faint">Kime</span> {mail.untrusted_to}</span>}
            <span><span className="faint">Tarih</span> {shortDate(mail.date_local)}</span>
          </div>
          {mail.triage?.untrusted_reason && <p className="faint small">Sınıflandırma: {mail.triage.category} · {mail.triage.untrusted_reason}</p>}
          {(mail.untrusted_attachments ?? []).length > 0 && (
            <div className="badges">{mail.untrusted_attachments!.map((a) => <Badge key={a}>📎 {a}</Badge>)}</div>
          )}
          <p className="body small">{mail.untrusted_body}</p>
          {mail.truncated && <p className="faint small">Metin kısaltıldı.</p>}
          {drafting ? <DraftForm bridge={bridge} replyTo={mail.id} onDone={() => setDrafting(false)} />
            : <button className="btn sm" onClick={() => setDrafting(true)}>Yanıt taslağı oluştur</button>}
        </>
      )}
    </aside>
  );
}

function DraftForm({ bridge, replyTo, onDone }: { bridge: Bridge; replyTo: number; onDone: () => void }) {
  const [intent, setIntent] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone?: "ok" | "danger"; text: string } | null>(null);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      const r = await bridge.callTool<{ draft?: { id: number }; error?: { message: string } }>("create_draft", {
        reply_to: replyTo, intent: intent || body.slice(0, 120), body,
      });
      if (r.data?.error) throw new Error(r.data.error.message);
      setMsg({ tone: "ok", text: "Taslak kaydedildi; hiçbir şey gönderilmedi." });
    } catch (err) {
      setMsg({ tone: "danger", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit} style={{ display: "grid", gap: 8 }}>
      <label className="field">Ne demek istiyorsun? (kısa)
        <input value={intent} onChange={(e) => setIntent(e.target.value)} placeholder="ör. cuma gelemem, telafi sor" maxLength={500} />
      </label>
      <label className="field">Metin
        <textarea value={body} onChange={(e) => setBody(e.target.value)} required maxLength={6000} placeholder="Merhaba Hocam, …" />
      </label>
      <div className="page-actions">
        <button className="btn" type="button" onClick={onDone}>Vazgeç</button>
        <button className="btn primary" disabled={busy || !body.trim()}>{busy ? "Kaydediliyor…" : "Taslağı kaydet"}</button>
      </div>
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
    </form>
  );
}

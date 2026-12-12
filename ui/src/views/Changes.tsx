import { useState } from "react";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { ItemDetail } from "../ItemDetail";
import { Badge, Card, Empty, type Freshness, Notice, Page, Segmented, shortDate, Stale, Status, type Tone } from "../ui";

type Change = {
  id: number; at_local: string; source: string; course: string; change: string; entity: string;
  entity_id?: number; important: boolean; untrusted_title?: string; item_kind?: string; module?: string;
  due_local?: string; due_old_local?: string | null; due_new_local?: string | null; fields?: string[];
  seen?: boolean; grade?: unknown; grade_old?: unknown; letter?: string; letter_old?: string | null;
  semester?: string; gpa?: string; cumgpa?: string; date?: string;
  untrusted_line?: string; untrusted_header?: string; untrusted_file?: string;
};
type Changes = {
  now_local?: string;
  window: { days: number }; unseen_only: boolean; total: number; important: number;
  groups: Array<{ course: string | null; count: number; important: number; items: Change[]; more: number }>;
  freshness?: Freshness;
};
type Marked = { marked?: number; unseen_left?: number; error?: { message: string } };

const LABEL: Record<string, [string, Tone?]> = {
  new: ["Yeni", "accent"], updated: ["Güncellendi"], removed: ["Kaldırıldı", "warn"], restored: ["Geri geldi"],
  due_changed: ["Tarih değişti", "warn"], grade_posted: ["Not girildi", "ok"], grade_changed: ["Not değişti", "warn"],
  absence_added: ["Devamsızlık", "danger"], letter_posted: ["Harf notu", "ok"], gpa_posted: ["GPA açıklandı", "ok"],
  mentions_me: ["Senin satırın", "accent"], syllabus_changed: ["Syllabus değişti", "warn"],
};
const text = (v: unknown) => (v === null || v === undefined ? "—" : String(v));

function detail(c: Change): string {
  switch (c.change) {
    case "due_changed": return `${shortDate(c.due_old_local)} → ${shortDate(c.due_new_local)}`;
    case "grade_posted": return text(c.grade);
    case "grade_changed": return `${text(c.grade_old)} → ${text(c.grade)}`;
    case "letter_posted": return [c.semester, c.letter_old ? `${c.letter_old} → ${c.letter}` : c.letter].filter(Boolean).join(" · ");
    case "gpa_posted": return `${c.semester ?? ""} GPA ${text(c.gpa)}, CGPA ${text(c.cumgpa)}`;
    case "absence_added": return text(c.date);
    case "mentions_me": return [c.untrusted_header, c.untrusted_line].filter(Boolean).join(" → ").replaceAll("\t", " | ");
    case "syllabus_changed": return text(c.untrusted_file);
    case "updated": return c.fields?.join(", ") ?? "";
    default: return c.due_local ? `son tarih ${shortDate(c.due_local)}` : "";
  }
}

export function ChangesView({ bridge, onUnseen }: ViewProps & { onUnseen?: (n: number) => void }) {
  const ch = useTool<Changes>(bridge, "list_changes", { days: 7, unseen_only: false }, { keep: true });
  const [open, setOpen] = useState<number | null>(null);
  const [seen, setSeen] = useState<Set<number>>(new Set());
  const [msg, setMsg] = useState<{ tone: "ok" | "danger"; text: string } | null>(null);
  const d = ch.data;
  const args = (over: Record<string, unknown>) => ({ days: d?.window.days ?? 7, unseen_only: d?.unseen_only ?? false, ...over });

  const isSeen = (c: Change) => c.seen || seen.has(c.id);
  const unseenIds = d ? d.groups.flatMap((g) => g.items).filter((c) => !isSeen(c)).map((c) => c.id) : [];

  async function mark(body: Record<string, unknown>, ids: number[]) {
    setMsg(null);
    try {
      const r = await bridge.callTool<Marked>("mark_changes_seen", body);
      if (r.data?.error) throw new Error(r.data.error.message);
      setSeen((s) => new Set([...s, ...ids]));
      if (r.data?.unseen_left !== undefined) onUnseen?.(r.data.unseen_left);
      return r.data;
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
      return null;
    }
  }

  async function markAll() {
    const r = await mark(d?.now_local ? { until: d.now_local } : { ids: unseenIds }, unseenIds);
    if (r) {
      setMsg({ tone: "ok", text: `${r.marked ?? unseenIds.length} değişiklik görüldü olarak işaretlendi.` });
      if (d?.unseen_only) void ch.run(args({}));
    }
  }

  function openChange(c: Change) {
    if (!isSeen(c)) void mark({ ids: [c.id] }, [c.id]);
    if (c.entity === "item" && c.entity_id) setOpen(c.entity_id);
  }

  return (
    <Page
      title="Değişiklikler"
      sub={d && `${d.total} değişiklik · ${d.important} önemli · ${unseenIds.length} görülmedi`}
      actions={
        <>
          <Segmented label="Gösterilen" value={d?.unseen_only ? "unseen" : "all"}
                     options={[["all", "Hepsi"], ["unseen", "Görülmeyenler"]]}
                     onChange={(v) => void ch.run(args({ unseen_only: v === "unseen" }))} />
          <Segmented label="Gün" value={d?.window.days ?? 7}
                     options={[[1, "1g"], [3, "3g"], [7, "7g"], [14, "14g"], [30, "30g"]]}
                     onChange={(n) => void ch.run(args({ days: n }))} />
          <button className="btn" disabled={!unseenIds.length} onClick={() => void markAll()}>Tümünü görüldü say</button>
        </>
      }
      detail={open !== null && <ItemDetail bridge={bridge} id={open} onClose={() => setOpen(null)} />}
    >
      <Status loading={ch.loading && !d} error={ch.error} retry={ch.reload} rows={4} />
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
      {d && (
        <>
          <Stale freshness={d.freshness} />
          {d.groups.length === 0 && (
            <Card><Empty icon="✓" title={d.unseen_only ? "Görülmemiş değişiklik yok" : "Bu pencerede değişiklik yok"} /></Card>
          )}
          {d.groups.map((g) => (
            <Card key={g.course ?? "-"} title={g.course ?? "Genel"} count={g.count} flush>
              <div className="list">
                {g.items.map((c) => {
                  const [label, tone] = LABEL[c.change] ?? [c.change];
                  const unseen = !isSeen(c);
                  return (
                    <button key={c.id} className={`row ${unseen ? "unseen" : ""} ${open && open === c.entity_id ? "selected" : ""}`}
                            onClick={() => openChange(c)} title={unseen ? "Açınca görüldü sayılır" : undefined}>
                      <Badge tone={c.important ? "solid-danger" : tone}>{label}</Badge>
                      <span className="grow">
                        <span className="title">{c.untrusted_title ?? `${c.entity} #${c.entity_id ?? ""}`}</span>
                        {detail(c) && <span className="meta"> · {detail(c)}</span>}
                      </span>
                      <span className="trail">{shortDate(c.at_local)}</span>
                    </button>
                  );
                })}
              </div>
              {g.more > 0 && <p className="faint small" style={{ padding: "4px 16px 8px" }}>+{g.more} daha</p>}
            </Card>
          ))}
        </>
      )}
    </Page>
  );
}

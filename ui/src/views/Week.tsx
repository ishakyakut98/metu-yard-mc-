import { useEffect, useMemo, useState } from "react";
import type { Bridge } from "../bridge";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { ItemDetail } from "../ItemDetail";
import { addDays, Badge, dayLabel, Card, dayOf, Empty, type Freshness, Notice, Page, relDay, Segmented, shortDate, Stale, Status, timeOf, weekdayOf } from "../ui";

export type Due = {
  id: number; course: string; kind: string; module?: string; untrusted_title: string;
  due_local: string; ends_local?: string; remaining?: string; overdue?: boolean;
  untrusted_location?: string; submitted?: boolean; mail_confirms?: number[];
  mail_conflicts?: Array<{ mail_id: number; date?: string }>; source?: string;
};
type Added = { course: string; count: number; more: number; items: Array<{ id: number; untrusted_title: string; added_local?: string; untrusted_folder?: string }> };
type NewGrade = { id?: number; course?: string; untrusted_title?: string; untrusted_name?: string; grade?: string | number; score?: string | number; graded_local?: string };
export type Week = {
  now_local: string;
  window: { days: number; since_local: string; until_local: string };
  upcoming: Due[]; overdue_unsubmitted: Due[];
  new_grades: NewGrade[];
  announcements: Array<{ id: number; course?: string; untrusted_title: string; added_local?: string }>;
  added: Added[]; notes?: string[]; freshness?: Freshness;
  from_mail?: MailItem[]; hidden_mail_items?: number;
  course_sources?: Array<{ course: string; reason?: string }>;
};
/** Hoca maillerinden kuralla çıkarılan görev/iptal/sınav bilgisi (source: mail). untrusted_text dış içerik. */
export type MailItem = {
  kind: "task" | "cancellation" | "deadline_change" | "exam_info" | string; course: string; scope: "lecture" | "lab" | "all";
  date_from: string; date_to: string; mail_id: number; untrusted_text: string; conflict?: boolean; due_time?: string; superseded_by?: unknown;
};
export type Slot = { start: string; end: string; spare: boolean };
export type Block = {
  weekday: number; start: string; end: string; course: string; untrusted_room?: string | null; kind?: string;
  slots?: Slot[]; spare_hours?: number; cancelled?: boolean; cancelled_date?: string; cancel_mail_id?: number;
};

const KIND: Record<string, string> = { exam: "Sınav", assign: "Teslim", assignment: "Teslim", quiz: "Quiz" };
export const kindLabel = (d: Due) => (d.module === "quiz" ? "Quiz" : KIND[d.kind] ?? d.kind);
export const MAIL_KIND: Record<string, string> = {
  task: "Görev", cancellation: "İptal", deadline_change: "Tarih değişti", exam_info: "Sınav bilgisi",
};
export const isLab = (b: Block) => (b.kind ?? "").toLowerCase().includes("lab");
const onDay = (m: MailItem, day: string) => m.date_from <= day && day <= m.date_to;

/** Blok o gün iptal mi: önce çekirdeğin işareti (cancelled_date), yoksa mail kaydı. */
export function cancelOf(b: Block, day: string, mail: MailItem[]): MailItem | true | undefined {
  if (b.cancelled && b.cancelled_date === day) return true;
  return mail.find((m) => m.kind === "cancellation" && m.course === b.course && onDay(m, day)
    && (m.scope === "all" || (m.scope === "lab") === isLab(b)));
}

export function useSchedule(bridge: Bridge) {
  const [blocks, setBlocks] = useState<Block[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    bridge.callTool<{ blocks?: Block[]; error?: { message: string } }>("get_schedule", {}).then(
      (r) => { setBlocks(r.data?.blocks ?? []); setError(r.data?.error?.message ?? null); },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    );
  }, [bridge]);
  return { blocks, error };
}

export function WeekView({ bridge }: ViewProps) {
  const week = useTool<Week>(bridge, "get_week", {}, { keep: true });
  const schedule = useSchedule(bridge);
  const [open, setOpen] = useState<number | null>(null);
  const w = week.data;

  const days = useMemo(() => {
    if (!w) return [];
    const today = dayOf(w.now_local);
    const last = dayOf(w.window.until_local);
    const out: string[] = [];
    for (let d = today; d <= last && out.length < 62; d = addDays(d, 1)) out.push(d);
    return out;
  }, [w]);

  const mail = w?.from_mail ?? [];
  const today = w ? dayOf(w.now_local) : "";
  const dayCards = days.map((day) => {
    const dues = w!.upcoming.filter((d) => dayOf(d.due_local) === day);
    const lectures = schedule.blocks.filter((b) => b.weekday === weekdayOf(day));
    const notes = mail.filter((m) => m.kind !== "cancellation" && onDay(m, day));
    return { day, dues, lectures, notes };
  }).filter((c) => c.dues.length || c.lectures.length || c.notes.length);

  return (
    <Page
      title="Hafta"
      sub={w ? `${dayLabel(today)}, ${timeOf(w.now_local)}` : undefined}
      actions={
        <Segmented label="Pencere" value={w?.window.days ?? 7}
                   options={[[3, "3 gün"], [7, "7 gün"], [14, "14 gün"], [30, "30 gün"]]}
                   onChange={(n) => void week.run({ days_each_side: n })} />
      }
      detail={open !== null && <ItemDetail bridge={bridge} id={open} onClose={() => setOpen(null)} />}
    >
      <Status loading={week.loading && !w} error={week.error} retry={week.reload} rows={4} />
      {schedule.error && <Notice tone="warn">Ders programı okunamadı: {schedule.error}</Notice>}
      {w && (
        <>
          <Stale freshness={w.freshness} />
          {w.overdue_unsubmitted.length > 0 && (
            <Card title="Süresi geçti, teslim edilmedi" count={w.overdue_unsubmitted.length} tone="danger" flush>
              <div className="list">{w.overdue_unsubmitted.map((d) => <DueRow key={d.id} d={d} onOpen={setOpen} selected={open === d.id} />)}</div>
            </Card>
          )}
          {w.new_grades.length > 0 && (
            <Card title="Yeni notlar" count={w.new_grades.length} flush>
              <div className="list">
                {w.new_grades.map((g, i) => (
                  <button key={g.id ?? i} className="row" disabled={!g.id} onClick={() => g.id && setOpen(g.id)}>
                    {g.course && <Badge tone="accent">{g.course}</Badge>}
                    <span className="grow title">{g.untrusted_title ?? g.untrusted_name}</span>
                    <strong className="num">{g.grade ?? g.score ?? "—"}</strong>
                  </button>
                ))}
              </div>
            </Card>
          )}
          {dayCards.length === 0 && <Card><Empty icon="☀" title="Bu pencerede teslim, sınav ya da ders yok" /></Card>}
          {dayCards.map(({ day, dues, lectures, notes }) => (
            <Card key={day} title={dayTitle(today, day)} flush>
              <div className="list">
                {[
                  ...dues.map((d) => ({ at: timeOf(d.due_local), el: <DueRow key={`d${d.id}`} d={d} onOpen={setOpen} selected={open === d.id} /> })),
                  ...lectures.map((b, i) => ({ at: b.start, el: <LectureRow key={`l${i}`} b={b} cancel={cancelOf(b, day, mail)} /> })),
                  ...notes.map((m, i) => ({ at: "00:00", el: <MailRow key={`m${i}`} m={m} /> })),
                ].sort((x, y) => x.at.localeCompare(y.at)).map((x) => x.el)}
              </div>
            </Card>
          ))}
          {(w.hidden_mail_items ?? 0) > 0 && (
            <p className="faint small">ODTÜClass kaydıyla çakışan ya da yenisiyle geçersiz kalan {w.hidden_mail_items} mail kaydı gizlendi.</p>
          )}
          {w.announcements.length > 0 && (
            <Card title="Yeni duyurular" count={w.announcements.length} flush>
              <div className="list">
                {w.announcements.map((a) => (
                  <button key={a.id} className={`row ${open === a.id ? "selected" : ""}`} onClick={() => setOpen(a.id)}>
                    {a.course && <Badge tone="accent">{a.course}</Badge>}
                    <span className="grow title">{a.untrusted_title}</span>
                    {a.added_local && <span className="trail">{shortDate(a.added_local)}</span>}
                  </button>
                ))}
              </div>
            </Card>
          )}
          {w.added.length > 0 && (
            <Card title="Derslere eklenenler">
              <div>
                {w.added.map((g) => (
                  <details key={g.course}>
                    <summary><span className="course">{g.course}</span><span className="faint">{g.count}</span></summary>
                    <div className="list">
                      {g.items.map((it) => (
                        <button key={it.id} className={`row ${open === it.id ? "selected" : ""}`} onClick={() => setOpen(it.id)}>
                          <span className="grow">
                            <span className="title">{it.untrusted_title}</span>
                            {it.untrusted_folder && <span className="meta"> · {it.untrusted_folder}</span>}
                          </span>
                          {it.added_local && <span className="trail">{shortDate(it.added_local)}</span>}
                        </button>
                      ))}
                    </div>
                    {g.more > 0 && <p className="faint small">+{g.more} daha</p>}
                  </details>
                ))}
              </div>
            </Card>
          )}
          {(w.course_sources ?? []).length > 0 && (
            <p className="faint small">
              Bazı dersler yalnızca bir kaynakta: {w.course_sources!.map((c) => c.course).join(", ")} (ödev ve notları burada görünmez).
            </p>
          )}
        </>
      )}
    </Page>
  );
}

/** "Bugün · 29 Kasım Pazar" ya da "2 Aralık Çarşamba". */
export function dayTitle(today: string, day: string) {
  const rel = relDay(today, day);
  return rel === dayLabel(day) ? rel : `${rel} · ${dayLabel(day)}`;
}

export function DueRow({ d, onOpen, selected }: { d: Due; onOpen: (id: number) => void; selected?: boolean }) {
  const exam = d.kind === "exam";
  return (
    <button className={`row ${selected ? "selected" : ""}`} onClick={() => onOpen(d.id)}>
      <span className="time">{timeOf(d.due_local)}</span>
      <Badge tone={exam ? "danger" : "accent"}>{kindLabel(d)}</Badge>
      <span className="grow">
        <span className="title"><span className="course">{d.course}</span>{d.untrusted_title}</span>
        {d.untrusted_location && <span className="meta"> · {d.untrusted_location}</span>}
      </span>
      <span className="badges">
        {d.submitted && <Badge tone="ok">teslim edildi</Badge>}
        {(d.mail_confirms?.length ?? 0) > 0 && <Badge title="Hocanın maili aynı tarihi söylüyor">mail ✓</Badge>}
        {(d.mail_conflicts?.length ?? 0) > 0 && <Badge tone="warn" title="Hocanın maili farklı tarih söylüyor">mailde farklı tarih</Badge>}
      </span>
      {d.remaining && <span className={`trail ${d.overdue ? "error" : ""}`}>{d.remaining}</span>}
    </button>
  );
}

export function LectureRow({ b, cancel }: { b: Block; cancel?: MailItem | true }) {
  const spare = (b.slots ?? []).filter((s) => s.spare);
  return (
    <div className={`row muted-row ${cancel ? "struck" : ""}`} title={cancel && cancel !== true ? cancel.untrusted_text : undefined}>
      <span className="time range">{b.start}–{b.end}</span>
      <Badge>{isLab(b) ? "Lab" : "Ders"}</Badge>
      <span className="grow">
        <span className="title">{b.course}</span>
        {spare.length > 0 && (
          <span className="meta"> · yedek saat {spare.map((s) => s.start).join(", ")}</span>
        )}
      </span>
      {cancel && <Badge tone="danger">iptal (mail)</Badge>}
      {b.untrusted_room && <span className="trail">{b.untrusted_room}</span>}
    </div>
  );
}

function MailRow({ m }: { m: MailItem }) {
  return (
    <div className="row">
      <span className="time">{m.due_time ?? "—"}</span>
      <Badge tone={m.conflict ? "warn" : undefined}>{MAIL_KIND[m.kind] ?? m.kind}</Badge>
      <span className="grow">
        <span className="title"><span className="course">{m.course}</span></span>
        <span className="meta">{m.untrusted_text}</span>
      </span>
      {m.conflict && <Badge tone="warn" title="ODTÜClass'daki tarihle aynı değil">ODTÜClass'la çelişiyor</Badge>}
    </div>
  );
}

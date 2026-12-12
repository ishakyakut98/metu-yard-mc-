import { useState } from "react";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { Badge, Card, dayDiff, dayOf, Empty, Notice, Page, Segmented, Status, timeOf } from "../ui";
import { dayTitle } from "./Week";

export type Exam = {
  id: number; course: string; untrusted_title: string; due_local: string; ends_local?: string;
  remaining?: string; overdue?: boolean; untrusted_location?: string; exam_type?: string; untrusted_details?: string;
  mail_confirms?: number[]; mail_conflicts?: unknown[];
};
export type Exams = { now_local: string; count: number; exams: Exam[]; conflicts?: Array<Record<string, unknown>> };

const TYPE_TONE: Record<string, "danger" | "warn" | "accent"> = { Final: "danger", Midterm: "warn", Quiz: "accent" };

export function ExamsView({ bridge }: ViewProps) {
  const ex = useTool<Exams>(bridge, "get_exams", { days: 60 }, { keep: true });
  const [past, setPast] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const d = ex.data;
  const today = d ? dayOf(d.now_local) : "";

  const byDay = new Map<string, Exam[]>();
  for (const e of d?.exams ?? []) {
    const k = dayOf(e.due_local);
    byDay.set(k, [...(byDay.get(k) ?? []), e]);
  }
  const next = d?.exams.find((e) => !e.overdue);

  return (
    <Page
      title="Sınavlar"
      sub={d && (d.count ? `${d.count} sınav${next ? ` · sıradaki ${next.course}, ${next.remaining}` : ""}` : "SAIS sınav takvimi")}
      actions={<Segmented label="Kapsam" value={past ? "past" : "next"} options={[["next", "Önümüzdeki 60 gün"], ["past", "Geçmiş dahil"]]}
                          onChange={(v) => { setPast(v === "past"); void ex.run(v === "past" ? { include_past: true } : { days: 60 }); }} />}
    >
      <Status loading={ex.loading && !d} error={ex.error} retry={ex.reload} rows={3} />
      {d && (
        <>
          {(d.conflicts ?? []).length > 0 && (
            <Notice tone="warn">SAIS ile hocanın maili arasında {d.conflicts!.length} sınav tarihi çelişkisi var.</Notice>
          )}
          {d.exams.length === 0 && <Card><Empty icon="✓" title="Takvimde sınav yok">SAIS'te görünen sınavlar burada listelenir.</Empty></Card>}
          {[...byDay.entries()].map(([day, list]) => {
            const n = dayDiff(today, day);
            return (
              <Card key={day} title={dayTitle(today, day)}
                    actions={n >= 0 ? <Badge tone={n <= 3 ? "danger" : n <= 7 ? "warn" : undefined}>{n === 0 ? "bugün" : `${n} gün kaldı`}</Badge> : <Badge>geçti</Badge>}
                    flush>
                <div className="list">
                  {list.map((e) => (
                    <div key={e.id}>
                      <button className={`row ${e.overdue ? "muted-row" : ""}`} onClick={() => setOpen(open === e.id ? null : e.id)} aria-expanded={open === e.id}>
                        <span className="time range">{timeOf(e.due_local)}{e.ends_local && `–${timeOf(e.ends_local)}`}</span>
                        <Badge tone={TYPE_TONE[e.exam_type ?? ""]}>{e.exam_type ?? "Sınav"}</Badge>
                        <span className="grow">
                          <span className="title"><span className="course">{e.course}</span>{e.untrusted_title}</span>
                          {e.untrusted_location && <span className="meta"> · {e.untrusted_location}</span>}
                        </span>
                        {(e.mail_confirms?.length ?? 0) > 0 && <Badge title="Hocanın maili aynı tarihi söylüyor">mail ✓</Badge>}
                        {(e.mail_conflicts?.length ?? 0) > 0 && <Badge tone="warn">mailde farklı tarih</Badge>}
                        {e.remaining && <span className="trail">{e.remaining}</span>}
                      </button>
                      {open === e.id && e.untrusted_details && (
                        <p className="body small muted" style={{ padding: "0 16px 12px 128px" }}>{e.untrusted_details}</p>
                      )}
                    </div>
                  ))}
                </div>
              </Card>
            );
          })}
        </>
      )}
    </Page>
  );
}

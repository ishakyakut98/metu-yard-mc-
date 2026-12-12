import { useState } from "react";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { ItemDetail } from "../ItemDetail";
import { Badge, Card, dayDiff, dayLabel, dayOf, Empty, Page, Stale, Stat, Status, timeOf, weekdayOf } from "../ui";
import { ATT_STATUS } from "./Attendance";
import type { Exams } from "./Exams";
import { cancelOf, DueRow, LectureRow, MAIL_KIND, useSchedule, type Week } from "./Week";

type Unseen = { total: number; important: number };
type Att = { courses: Array<{ course: string; status: string; limits: Array<{ can_still_miss?: number; binding?: boolean }> }> };

const greeting = (time: string) => {
  const h = Number(time.slice(0, 2));
  return h < 6 ? "İyi geceler" : h < 12 ? "Günaydın" : h < 18 ? "İyi günler" : "İyi akşamlar";
};

/** Sabah özeti kartları: bugün ve yarın ne var, sıradaki sınav, riskli devamsızlık, görülmemiş değişiklikler. */
export function TodayView({ bridge, go }: ViewProps & { go?: (tab: string) => void }) {
  const week = useTool<Week>(bridge, "get_week", { days_each_side: 2 }, { keep: true });
  const exams = useTool<Exams>(bridge, "get_exams", { days: 30 }, { keep: true });
  const unseen = useTool<Unseen>(bridge, "list_changes", { days: 14, unseen_only: true }, { keep: true });
  const att = useTool<Att>(bridge, "get_attendance", {}, { keep: true });
  const schedule = useSchedule(bridge);
  const [open, setOpen] = useState<number | null>(null);

  const w = week.data;
  const today = w ? dayOf(w.now_local) : "";
  const soon = (w?.upcoming ?? []).filter((d) => d.kind !== "exam" && dayDiff(today, dayOf(d.due_local)) <= 2 && !d.submitted);
  const lectures = today ? schedule.blocks.filter((b) => b.weekday === weekdayOf(today)) : [];
  const nextExam = exams.data?.exams.find((e) => !e.overdue);
  const risky = (att.data?.courses ?? []).filter((c) => ["warning", "critical", "exceeded"].includes(c.status));
  const mail = (w?.from_mail ?? []).filter((m) => m.kind !== "cancellation");

  return (
    <Page
      title={w ? greeting(timeOf(w.now_local)) : "Bugün"}
      sub={w ? `${dayLabel(today)} · ${timeOf(w.now_local)}` : undefined}
      detail={open !== null && <ItemDetail bridge={bridge} id={open} onClose={() => setOpen(null)} />}
    >
      <Status loading={week.loading && !w} error={week.error} retry={week.reload} rows={4} />
      {w && (
        <>
          <Stale freshness={w.freshness} />
          <div className="stats">
            <Stat value={soon.length} label="48 saatte teslim" tone={soon.length ? "warn" : undefined} />
            <Stat value={w.overdue_unsubmitted.length} label="süresi geçmiş" tone={w.overdue_unsubmitted.length ? "danger" : "ok"} />
            <Stat value={nextExam ? `${Math.max(0, dayDiff(today, dayOf(nextExam.due_local)))} gün` : "—"}
                  label={nextExam ? `${nextExam.course} ${nextExam.exam_type ?? "sınav"}` : "yaklaşan sınav yok"}
                  tone={nextExam && dayDiff(today, dayOf(nextExam.due_local)) <= 3 ? "danger" : undefined} />
            <Stat value={unseen.data?.total ?? "—"} label="görülmemiş değişiklik" tone={unseen.data?.important ? "warn" : undefined} />
          </div>

          {(w.overdue_unsubmitted.length > 0 || soon.length > 0) && (
            <Card title="Yapılacaklar" count={w.overdue_unsubmitted.length + soon.length}
                  tone={w.overdue_unsubmitted.length ? "danger" : undefined} flush
                  actions={<button className="link small" onClick={() => go?.("week")}>Haftaya git →</button>}>
              <div className="list">
                {[...w.overdue_unsubmitted, ...soon].map((d) => <DueRow key={d.id} d={d} onOpen={setOpen} selected={open === d.id} />)}
              </div>
            </Card>
          )}

          <div className="grid wide">
            <Card title="Bugünkü dersler" count={lectures.length} flush>
              {lectures.length === 0
                ? <Empty icon="☕" title="Bugün ders yok" />
                : <div className="list">{lectures.map((b, i) => <LectureRow key={i} b={b} cancel={cancelOf(b, today, w.from_mail ?? [])} />)}</div>}
            </Card>
            <Card title="Sıradaki sınav" flush actions={<button className="link small" onClick={() => go?.("exams")}>Tümü →</button>}>
              {nextExam ? (
                <div className="list">
                  <div className="row">
                    <span className="grow">
                      <span className="title"><span className="course">{nextExam.course}</span>{nextExam.untrusted_title}</span>
                      <span className="meta" style={{ display: "block" }}>
                        {dayLabel(dayOf(nextExam.due_local))} · {timeOf(nextExam.due_local)}{nextExam.ends_local && `–${timeOf(nextExam.ends_local)}`}
                        {nextExam.untrusted_location && ` · ${nextExam.untrusted_location}`}
                      </span>
                    </span>
                    <Badge tone="danger">{nextExam.remaining}</Badge>
                  </div>
                </div>
              ) : <Empty icon="✓" title="30 gün içinde sınav yok" />}
            </Card>
          </div>

          {risky.length > 0 && (
            <Card title="Devamsızlık uyarısı" tone="warn" actions={<button className="link small" onClick={() => go?.("attendance")}>Ayrıntı →</button>}>
              {risky.map((c) => {
                const miss = c.limits.filter((l) => l.binding !== false && l.can_still_miss != null).map((l) => l.can_still_miss!);
                return (
                  <div key={c.course} className="row">
                    <span className="grow"><span className="course">{c.course}</span>
                      {miss.length > 0 && <span className="meta">{Math.max(0, Math.min(...miss)).toFixed(1)} saat daha kaçırabilirsin</span>}</span>
                    <Badge tone={ATT_STATUS[c.status]?.[1]}>{ATT_STATUS[c.status]?.[0]}</Badge>
                  </div>
                );
              })}
            </Card>
          )}

          {mail.length > 0 && (
            <Card title="Hoca maillerinden" count={mail.length} flush actions={<button className="link small" onClick={() => go?.("mail")}>Mail →</button>}>
              <div className="list">
                {mail.map((m, i) => (
                  <div key={i} className="row">
                    <Badge tone={m.conflict ? "warn" : undefined}>{MAIL_KIND[m.kind] ?? m.kind}</Badge>
                    <span className="grow"><span className="course">{m.course}</span><span className="meta">{m.untrusted_text}</span></span>
                  </div>
                ))}
              </div>
            </Card>
          )}

          {w.new_grades.length > 0 && (
            <Card title="Yeni notlar" count={w.new_grades.length} flush actions={<button className="link small" onClick={() => go?.("grade")}>Notlar →</button>}>
              <div className="list">
                {w.new_grades.map((g, i) => (
                  <div key={i} className="row">
                    {g.course && <Badge tone="accent">{g.course}</Badge>}
                    <span className="grow title">{g.untrusted_title ?? g.untrusted_name}</span>
                    <strong className="num">{g.grade ?? g.score ?? "—"}</strong>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </>
      )}
    </Page>
  );
}

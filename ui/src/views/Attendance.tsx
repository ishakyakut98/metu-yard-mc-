import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { Badge, Card, Empty, fmt1 as fmt, Meter, Notice, Page, shortDate, Status, type Tone } from "../ui";

type Limit = {
  scope: string; rule_kind: string; value: number; consequence: string; affected_components?: string[];
  rule_source: string; allowed_hours?: number; missed_hours?: number; can_still_miss?: number;
  status: string; note?: string; binding?: boolean; below_now?: boolean; over_budget?: boolean;
};
type CourseAtt = {
  course: string; ratio?: string; sessions: number; record_count: number; hours: number; missed_hours: number;
  limits: Limit[]; status: string; has_unknown_scopes?: boolean; reason?: string; note?: string;
  last_record_date?: string; stale_records?: boolean;
};
type Attendance = { courses: CourseAtt[] };

export const ATT_STATUS: Record<string, [string, Tone | undefined]> = {
  ok: ["iyi", "ok"], warning: ["dikkat", "warn"], critical: ["kritik", "danger"], exceeded: ["sınır aşıldı", "solid-danger"], unknown: ["bilinmiyor", undefined],
};
const SCOPE: Record<string, string> = { lecture: "Ders", lab: "Lab", all: "Ders + lab" };
const CONSEQ: Record<string, string> = { FZ: "FZ", component_zero: "bileşen sıfır", no_final: "finale giremez", points_loss: "puan kaybı" };
const ORDER = ["exceeded", "critical", "warning", "ok", "unknown"];

export function AttendanceView({ bridge }: ViewProps) {
  const att = useTool<Attendance>(bridge, "get_attendance", {}, { keep: true });
  const courses = [...(att.data?.courses ?? [])].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));
  const risky = courses.filter((c) => ["warning", "critical", "exceeded"].includes(c.status));
  return (
    <Page title="Devamsızlık" sub="SAIS yoklaması ve syllabus'taki sınırlar">
      <Status loading={att.loading && !att.data} error={att.error} retry={att.reload} rows={3} />
      {risky.length > 0 && (
        <Notice tone={risky.some((c) => c.status !== "warning") ? "danger" : "warn"}>
          {risky.map((c) => c.course).join(", ")}: devamsızlık sınırına yakınsın.
        </Notice>
      )}
      {att.data && courses.length === 0 && <Card><Empty title="Yoklama kaydı yok" /></Card>}
      <div className="grid wide">
        {courses.map((c) => {
          const [label, tone] = ATT_STATUS[c.status] ?? [c.status];
          return (
            <Card key={c.course} title={<span style={{ color: "var(--fg)", fontSize: 15 }}>{c.course}</span>}
                  actions={<Badge tone={tone}>{label}</Badge>}
                  tone={c.status === "exceeded" || c.status === "critical" ? "danger" : c.status === "warning" ? "warn" : undefined}>
              {c.record_count > 0 ? (
                <p className="small muted">
                  {c.ratio && <><strong style={{ color: "var(--fg)" }}>{c.ratio}</strong> devam · </>}
                  {fmt(c.missed_hours)} / {fmt(c.hours)} saat kaçırıldı
                  {c.last_record_date && <> · son kayıt {shortDate(c.last_record_date)}</>}
                </p>
              ) : <p className="small muted">{c.reason ?? c.note ?? "SAIS'te yoklama yok."}</p>}
              {c.limits.filter((l) => l.binding !== false).map((l, i) => {
                const known = l.status !== "unknown" && l.allowed_hours != null && l.missed_hours != null;
                const used = known ? l.missed_hours! / Math.max(l.allowed_hours!, 0.01) : 0;
                return (
                  <div key={i} style={{ display: "grid", gap: 6 }}>
                    <div className="row" style={{ padding: 0, minHeight: 0, borderTop: 0 }}>
                      <span className="grow small">
                        <strong>{SCOPE[l.scope] ?? l.scope}</strong>
                        <span className="muted"> · {l.rule_kind === "min_percent" ? `en az %${l.value} devam` : `en çok ${l.value} saat`} · aşılırsa {CONSEQ[l.consequence] ?? l.consequence}</span>
                      </span>
                      {known && <span className="trail">{fmt(l.missed_hours)} / {fmt(l.allowed_hours)} sa</span>}
                    </div>
                    <Meter value={known ? used : 0} label={`${c.course} ${SCOPE[l.scope] ?? l.scope} devamsızlık payı`}
                           tone={!known ? "unknown" : l.status === "ok" ? undefined : l.status === "warning" ? "warn" : "danger"} />
                    <p className="faint small">
                      {known && l.can_still_miss != null ? `${fmt(Math.max(0, l.can_still_miss))} saat daha kaçırabilirsin.` : l.note ?? ""}
                      {l.below_now && " SAIS oranı şu an sınırın altında."}
                      {(l.affected_components ?? []).length > 0 && ` Etkilenen: ${l.affected_components!.join(", ")}.`}
                    </p>
                  </div>
                );
              })}
              {c.stale_records && c.note && <Notice tone="warn">{c.note}</Notice>}
            </Card>
          );
        })}
      </div>
    </Page>
  );
}

import { useEffect, useRef, useState } from "react";
import type { Bridge } from "../bridge";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { Badge, Card, Empty, fmt1 as fmt, type Freshness, Notice, Page, Stale, Stat, Status, type Tone } from "../ui";
import { WeightsEditor } from "./Weights";

type Matched = { grade_id: number | null; source: string; untrusted_title: string; graded: boolean; fraction: number;
  match_confidence?: string; match_reason?: string };
export type Component = {
  index: number; untrusted_name: string; category?: string; count: number; weight: number;
  score: number | null; done_fraction: number; points: number; untrusted_source?: string | null;
  match_confidence?: string | null; match_reason?: string | null; matched_items?: Matched[];
};
type Plan = {
  target: number; letter?: string; needed_avg_rest: number | null; needed_final_if_rest_at_avg: number | null;
  already_secured?: boolean; unreachable?: boolean; final_above_100?: boolean;
};
type PointsRule = {
  kind: "points" | "min_average"; threshold: number; out_of: number; components: string[];
  before: "final" | "final_assignment"; rule_source: string; status: string; basis_label?: string;
  current_points?: number; remaining_before_deadline?: number; current_average?: number | null;
};
type Unmatched = { grade_id: number | null; source: string; untrusted_title: string; score?: number };
type Grade = {
  grade: {
    course: string; weights_source?: string; components: Component[]; weights_total: number;
    earned: number; graded_weight: number; remaining_weight: number; average_so_far: number | null;
    final_weight?: number | null; plans: Plan[]; unmatched_items?: Unmatched[];
    letter_scale?: Array<{ letter: string; min: number; max?: number }> | null; boundary_rule?: string;
    course_total_check?: { matches: boolean; detail?: string; weighting_differs?: boolean } | null;
    course_total_check_reason?: string;
    fz?: {
      untrusted_rule?: string; prefinal_points: number; points_rules?: PointsRule[]; status?: string;
      attendance?: { status?: string; can_still_miss?: number; scope?: string };
    };
    warnings?: string[];
    note?: string;
  };
  freshness?: Freshness;
};
type WriteResult = { outcome?: "saved" | "cancelled"; message?: string; error?: { message: string } };

const CONF: Record<string, [string, Tone | undefined]> = {
  manual: ["elle", "accent"], high: ["kesin", "ok"], medium: ["olası", "warn"], low: ["zayıf", "danger"],
};
const FZ_STATUS: Record<string, [string, Tone | undefined]> = {
  ok: ["FZ riski yok", "ok"], met: ["sağlandı", "ok"], pending: ["devam ediyor", undefined],
  at_risk: ["risk var", "warn"], failed: ["FZ", "danger"], unknown: ["bilinmiyor", undefined],
};

function verdict(p: Plan, final = false): string {
  if (p.already_secured) return "garantide";
  if (final ? p.final_above_100 : p.unreachable) return "ulaşılamaz";
  return "";
}

function ruleText(r: PointsRule): string {
  const when = r.before === "final_assignment" ? "Final ödevinden önce" : "Finalden önce";
  if (r.kind === "min_average") return `${when} ortalama en az %${r.threshold}: şu an ${fmt(r.current_average)}`;
  const comps = r.components.length ? ` (${r.components.join(", ")})` : "";
  return `${when} ${r.threshold}/${r.out_of}${comps}: şu an ${fmt(r.current_points)}, kalan en çok ${fmt(r.remaining_before_deadline)}`;
}

export function GradeView({ bridge, picker }: ViewProps & { picker?: React.ReactNode }) {
  const calc = useTool<Grade>(bridge, "calc_needed_grade", {}, { keep: true });
  const g = calc.data?.grade;
  const [target, setTarget] = useState<number | string>(70);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [edits, setEdits] = useState<Record<number, string>>({});
  const [saving, setSaving] = useState<number | null>(null);
  const [msg, setMsg] = useState<{ tone?: "ok" | "danger"; text: string } | null>(null);
  const [editWeights, setEditWeights] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const reloadCourse = () => g && calc.run({ course: g.course });

  // İlk yüklemede hedef: harf tablosu varsa ilk geçer harf, yoksa 70.
  const course = g?.course;
  useEffect(() => {
    if (!g) return;
    setTarget((t) => (g.letter_scale?.length && typeof t === "number" && t === 70 ? g.letter_scale[Math.min(2, g.letter_scale.length - 1)].letter : t));
  }, [course]); // eslint-disable-line react-hooks/exhaustive-deps

  // Hedef: hesabı tool yapar (targets=[hedef]); kısa gecikmeyle çağrılır.
  useEffect(() => {
    if (!g) return;
    const fromTable = g.plans.find((p) => (typeof target === "string" ? p.letter === target : p.target === target && !p.letter));
    if (fromTable) { setPlan(fromTable); setPlanError(null); return; }
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      bridge.callTool<Grade & { error?: { message: string } }>("calc_needed_grade", { course: g.course, targets: [target] }).then(
        (r) => {
          const p = r.data?.grade?.plans?.[0] ?? null;
          setPlan(p);
          setPlanError(p ? null : r.data?.error?.message ?? "Hedef hesaplanamadı.");
        },
        (e: unknown) => { setPlan(null); setPlanError(e instanceof Error ? e.message : String(e)); },
      );
    }, 250);
    return () => window.clearTimeout(timer.current);
  }, [bridge, g, target]);

  async function save(c: Component) {
    if (!g) return;
    const score = Number((edits[c.index] ?? "").replace(",", "."));
    if (!Number.isFinite(score) || score < 0 || score > 100) { setMsg({ tone: "danger", text: "Puan 0 ile 100 arasında olmalı." }); return; }
    setSaving(c.index);
    setMsg(null);
    try {
      const r = await bridge.callTool<WriteResult>("set_grade_score", { course: g.course, component_index: c.index, score });
      if (r.data?.outcome === "saved") {
        setEdits(({ [c.index]: _, ...rest }) => rest);
        setMsg({ tone: "ok", text: `${c.untrusted_name}: ${score} kaydedildi.` });
        await reloadCourse();
      } else {
        setMsg({ text: r.data?.error?.message ?? r.data?.message ?? (r.text || "Kaydedilmedi.") });
      }
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(null);
    }
  }

  const scale = g?.letter_scale ?? [];
  const numericTarget = typeof target === "number" ? target : scale.find((l) => l.letter === target)?.min ?? 70;
  const fzStatus = g?.fz?.status ? FZ_STATUS[g.fz.status] : undefined;

  return (
    <Page
      title={g ? `${g.course} not hesabı` : "Not hesabı"}
      sub={g?.weights_source && `Ağırlıklar: ${g.weights_source}`}
      actions={<>{picker}{g && <button className="btn" onClick={() => setEditWeights((v) => !v)}>{editWeights ? "Düzenlemeyi kapat" : "Ağırlıkları düzenle"}</button>}</>}
    >
      <Status loading={calc.loading && !g} error={calc.error} retry={calc.reload} rows={3} />
      {g && (
        <>
          <Stale freshness={calc.data?.freshness} />
          {(editWeights || g.components.length === 0) && (
            <WeightsEditor bridge={bridge} course={g.course} components={g.components}
                           onSaved={() => { setEditWeights(false); void reloadCourse(); }}
                           onCancel={g.components.length ? () => setEditWeights(false) : undefined} />
          )}
          {g.components.length > 0 && (
            <>
              <div className="stats">
                <Stat value={fmt(g.earned)} label={`kazanılan puan (${fmt(g.graded_weight)} üzerinden)`} />
                <Stat value={fmt(g.average_so_far)} label="şimdiye kadar ortalama" />
                <Stat value={fmt(g.remaining_weight)} label="kalan ağırlık" />
                {fzStatus && <Stat value={fzStatus[0]} label="FZ durumu" tone={fzStatus[1] === "danger" ? "danger" : fzStatus[1] === "warn" ? "warn" : fzStatus[1] === "ok" ? "ok" : undefined} />}
              </div>

              <TargetCard g={g} target={target} setTarget={setTarget} plan={plan} planError={planError} numericTarget={numericTarget} />

              <Card title="Bileşenler" count={g.components.length}>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr><th>Kalem</th><th className="num">Ağırlık</th><th className="num">Puan</th><th className="num">Katkı</th><th /></tr>
                    </thead>
                    <tbody>
                      {g.components.map((c) => {
                        const conf = c.match_confidence ? CONF[c.match_confidence] : undefined;
                        return (
                          <tr key={c.index}>
                            <td>
                              <span className="faint">{c.index}. </span><strong>{c.untrusted_name}</strong>
                              {c.count > 1 && <span className="faint"> ×{c.count}</span>}
                              {conf && <> <Badge tone={conf[1]} title={c.match_reason ?? undefined}>{conf[0]}</Badge></>}
                              {c.untrusted_source && <div className="meta">{c.untrusted_source}</div>}
                            </td>
                            <td className="num">%{fmt(c.weight)}</td>
                            <td className="num">
                              <input className="score" inputMode="decimal" aria-label={`${c.untrusted_name} puanı`}
                                     placeholder={c.score === null ? "—" : fmt(c.score)} value={edits[c.index] ?? ""}
                                     onKeyDown={(e) => e.key === "Enter" && void save(c)}
                                     onChange={(e) => setEdits({ ...edits, [c.index]: e.target.value })} />
                            </td>
                            <td className="num">{fmt(c.points)}</td>
                            <td className="num">
                              {edits[c.index] ? (
                                <button className="btn primary sm" disabled={saving !== null} onClick={() => void save(c)}>
                                  {saving === c.index ? "…" : "Kaydet"}
                                </button>
                              ) : null}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                {g.weights_total !== 100 && <Notice tone="warn">Ağırlıkların toplamı %{fmt(g.weights_total)}; 100 olmalı.</Notice>}
                {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
                <TotalCheck g={g} />
              </Card>

              <Matching bridge={bridge} g={g} onChanged={() => void reloadCourse()} />

              {g.warnings?.map((w) => <Notice key={w} tone="warn">{w}</Notice>)}
              {g.fz && (g.fz.points_rules?.length || g.fz.untrusted_rule) ? (
                <Card title="FZ sınırı" tone={g.fz.status === "failed" ? "danger" : g.fz.status === "at_risk" ? "warn" : undefined}
                      actions={fzStatus && <Badge tone={fzStatus[1]}>{fzStatus[0]}</Badge>}>
                  {g.fz.points_rules?.map((r, i) => (
                    <div key={i} className="row">
                      <span className="grow">{ruleText(r)}{r.basis_label && <div className="meta">{r.basis_label}</div>}</span>
                      <Badge tone={FZ_STATUS[r.status]?.[1]}>{FZ_STATUS[r.status]?.[0] ?? r.status}</Badge>
                    </div>
                  ))}
                  {g.fz.attendance?.status && (
                    <div className="row">
                      <span className="grow">Devam ({g.fz.attendance.scope ?? "ders"}){g.fz.attendance.can_still_miss !== undefined && `: ${fmt(g.fz.attendance.can_still_miss)} saat daha kaçırabilirsin`}</span>
                      <Badge tone={FZ_STATUS[g.fz.attendance.status]?.[1]}>{FZ_STATUS[g.fz.attendance.status]?.[0] ?? g.fz.attendance.status}</Badge>
                    </div>
                  )}
                  {g.fz.untrusted_rule && <p className="faint small body">Syllabus: “{g.fz.untrusted_rule}”</p>}
                </Card>
              ) : null}
              {g.note && <p className="faint small">{g.note}</p>}
            </>
          )}
        </>
      )}
    </Page>
  );
}

function TargetCard({ g, target, setTarget, plan, planError, numericTarget }: {
  g: Grade["grade"]; target: number | string; setTarget: (t: number | string) => void; plan: Plan | null;
  planError: string | null; numericTarget: number;
}) {
  const scale = g.letter_scale ?? [];
  return (
    <Card title="Hedef">
      {scale.length > 0 && (
        <div className="segmented" role="group" aria-label="Harf hedefi" style={{ flexWrap: "wrap" }}>
          {scale.map((l) => (
            <button key={l.letter} type="button" aria-pressed={target === l.letter} onClick={() => setTarget(l.letter)}
                    title={`${l.min}${l.max !== undefined ? `–${l.max}` : "+"}`}>{l.letter}</button>
          ))}
        </div>
      )}
      <label className="slider">
        <input type="range" min={40} max={100} step={0.5} value={numericTarget}
               onChange={(e) => setTarget(Number(e.target.value))} aria-label="Hedef toplam (100 üzerinden)" />
        <span className="value">{typeof target === "string" ? target : target}</span>
      </label>
      {planError && <Notice tone="danger">{planError}</Notice>}
      {plan && (
        <p>
          Kalan kalemlerden ortalama <strong>{fmt(plan.needed_avg_rest)}</strong> gerekiyor
          {verdict(plan) && <> <Badge tone={plan.already_secured ? "ok" : "danger"}>{verdict(plan)}</Badge></>}.
          {plan.needed_final_if_rest_at_avg !== null && g.final_weight ? (
            <> Diğerleri şimdiki ortalamada kalırsa finalden <strong>{fmt(plan.needed_final_if_rest_at_avg)}</strong>
              {verdict(plan, true) && <> <Badge tone={plan.already_secured ? "ok" : "danger"}>{verdict(plan, true)}</Badge></>}.</>
          ) : null}
        </p>
      )}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Hedef</th><th className="num">Kalanlardan ort.</th><th className="num">Finalden</th></tr></thead>
          <tbody>
            {g.plans.map((p) => {
              const key = p.letter ?? p.target;
              return (
                <tr key={String(key)} className={`selectable ${key === target ? "sel" : ""}`} onClick={() => setTarget(key)}>
                  <td>{p.letter ? <><strong>{p.letter}</strong> <span className="faint">({p.target})</span></> : p.target}</td>
                  <td className="num">{fmt(p.needed_avg_rest)}{verdict(p) && <span className="faint small"> · {verdict(p)}</span>}</td>
                  <td className="num">{fmt(p.needed_final_if_rest_at_avg)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function TotalCheck({ g }: { g: Grade["grade"] }) {
  const t = g.course_total_check;
  if (!t) return g.course_total_check_reason ? <p className="faint small">ODTÜClass ders toplamıyla karşılaştırılamadı: {g.course_total_check_reason}.</p> : null;
  if (t.matches) return <Notice tone="ok">Hesap ODTÜClass'daki ders toplamıyla tutuyor.</Notice>;
  return (
    <Notice tone="warn">
      ODTÜClass ders toplamıyla tutmuyor{t.detail ? `: ${t.detail}` : ""}.
      {t.weighting_differs && " ODTÜClass not defterinin ağırlıkları syllabus'tan farklı; bu bir hata değil."}
    </Notice>
  );
}

/** Not kalemi ↔ bileşen eşleştirmesi (set_grade_mapping). Eşleşmeyenler ve tahmini eşleşmeler düzeltilebilir. */
function Matching({ bridge, g, onChanged }: { bridge: Bridge; g: Grade["grade"]; onChanged: () => void }) {
  const [busy, setBusy] = useState<number | null>(null);
  const [msg, setMsg] = useState<{ tone?: "ok" | "danger"; text: string } | null>(null);
  const unmatched = (g.unmatched_items ?? []).filter((u) => u.grade_id);
  const guessed = g.components.flatMap((c) => (c.matched_items ?? []).filter((m) => m.grade_id).map((m) => ({ ...m, comp: c })));
  if (!unmatched.length && !guessed.length) return null;

  async function map(gradeId: number, componentIndex: number | "clear", currentComp?: Component) {
    setBusy(gradeId);
    setMsg(null);
    try {
      const comp = componentIndex === "clear" ? currentComp! : g.components.find((c) => c.index === componentIndex)!;
      const args: Record<string, unknown> = { course: g.course, component_index: comp.index, grade_id: gradeId };
      if (componentIndex === "clear") args.clear = true;
      const r = await bridge.callTool<WriteResult>("set_grade_mapping", args);
      if (r.data?.outcome === "saved") { setMsg({ tone: "ok", text: "Eşleştirme kaydedildi." }); onChanged(); }
      else setMsg({ text: r.data?.error?.message ?? r.data?.message ?? "Kaydedilmedi." });
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(null);
    }
  }

  const select = (value: number | "", onPick: (v: number) => void) => (
    <select aria-label="Bileşen" value={value} disabled={busy !== null} onChange={(e) => e.target.value && onPick(Number(e.target.value))}>
      <option value="">Bileşen seç…</option>
      {g.components.map((c) => <option key={c.index} value={c.index}>{c.index}. {c.untrusted_name}</option>)}
    </select>
  );

  return (
    <Card title="Not eşleştirme" actions={<span className="faint small">Tahmin yanlışsa doğru bileşeni seç</span>}>
      {unmatched.length > 0 && (
        <>
          <h3 className="small warn-text">Hiçbir bileşene bağlanmayan notlar</h3>
          {unmatched.map((u) => (
            <div key={u.grade_id!} className="row">
              <Badge>{u.source}</Badge>
              <span className="grow title">{u.untrusted_title}</span>
              {u.score !== undefined && <span className="trail">{fmt(u.score)}</span>}
              {select("", (v) => void map(u.grade_id!, v))}
            </div>
          ))}
        </>
      )}
      {guessed.length > 0 && (
        <details>
          <summary>Bağlanmış kalemler <span className="faint">{guessed.length}</span></summary>
          {guessed.map((m) => {
            const conf = m.match_confidence ? CONF[m.match_confidence] : undefined;
            return (
              <div key={`${m.comp.index}-${m.grade_id}`} className="row">
                <span className="grow">
                  <span className="title">{m.untrusted_title}</span>
                  <span className="meta"> · {m.graded ? "notlu" : "notsuz"} · pay {Math.round(m.fraction * 100)}%</span>
                </span>
                {conf && <Badge tone={conf[1]} title={m.match_reason}>{conf[0]}</Badge>}
                {select(m.comp.index, (v) => v !== m.comp.index && void map(m.grade_id!, v))}
                {m.match_confidence === "manual" && (
                  <button className="btn ghost sm" disabled={busy !== null} onClick={() => void map(m.grade_id!, "clear", m.comp)}>Elle bağı kaldır</button>
                )}
              </div>
            );
          })}
        </details>
      )}
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
    </Card>
  );
}

export const NoCourse = () => <Card><Empty icon="✎" title="Ders yok">Önce Kurulum'dan ODTÜClass'ı bağla ve sync et.</Empty></Card>;

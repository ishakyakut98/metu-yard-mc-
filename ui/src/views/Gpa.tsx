import { useRef, useState } from "react";
import type { ViewProps } from "../mount";
import { useTool } from "../useTool";
import { Card, type Freshness, Notice, Page, Stale, Stat, Status } from "../ui";

const LETTERS = ["AA", "BA", "BB", "CB", "CC", "DC", "DD", "FD", "FF"];

type Course = { course: string; credits: number; letter: string; points: number; replaces?: unknown };
type Projection = {
  projection: {
    semester: string;
    base: { after_semester?: string; credits: number; cgpa: number | null; stars_cgpa?: number | null };
    courses: Course[]; remaining?: Array<{ course?: string; credits?: number; letter?: string }>;
    semester_gpa: number | null; cgpa: number | null; total_credits: number;
    credits_assumed?: unknown; excluded_no_gpa?: unknown; note?: string;
  };
  freshness?: Freshness;
};

const fmt = (n: number | null | undefined) => (n === null || n === undefined ? "—" : n.toFixed(2));

export function GpaView({ bridge }: ViewProps) {
  const gpa = useTool<Projection>(bridge, "project_gpa");
  const [letters, setLetters] = useState<Record<string, string>>({});
  const [remaining, setRemaining] = useState(false);
  const [remainingLetter, setRemainingLetter] = useState("BB");
  // Ders listesi son başarılı sonuçtan ya da harf eksik hatasından (letters_needed → courses).
  const known = useRef<string[]>([]);
  const p = gpa.data?.projection;

  const fromError = Array.isArray(gpa.errorInfo?.courses) ? (gpa.errorInfo!.courses as string[]) : [];
  const fromData = p?.courses.map((c) => c.course) ?? [];
  if (fromData.length) known.current = fromData;
  const courses = fromData.length ? fromData : fromError.length ? fromError : known.current;
  const current = (code: string) => letters[code] ?? p?.courses.find((c) => c.course === code)?.letter ?? "";

  function recalc(next: Record<string, string>, withRemaining = remaining, remLetter = remainingLetter) {
    const all = Object.fromEntries(courses.map((c) => [c, next[c] ?? current(c)]).filter(([, l]) => l));
    setLetters(all);
    if (courses.some((c) => !all[c])) return; // hepsi seçilince hesaplanır
    // Kalan müfredat için varsayılan harf gerekir (yoksa çekirdek letters_needed döner).
    void gpa.run({ letters: all, include_remaining: withRemaining, ...(withRemaining ? { remaining_letter: remLetter } : {}) });
  }

  const missingLetters = !p && gpa.errorInfo?.code === "letters_needed";
  const delta = p && p.cgpa !== null && p.base.cgpa !== null ? p.cgpa - p.base.cgpa : null;
  return (
    <Page
      title="GPA senaryosu"
      sub={p ? `${p.semester} · önceki ${p.base.credits} kredi` : "Her derse bir harf seç, dönem ve genel ortalama anında hesaplansın."}
      actions={
        <>
          <label className="check">
            <input type="checkbox" checked={remaining} disabled={!courses.length}
                   onChange={(e) => { setRemaining(e.target.checked); recalc(letters, e.target.checked); }} />
            Kalan müfredat da
          </label>
          {remaining && (
            <select aria-label="Kalan dersler için harf" value={remainingLetter}
                    onChange={(e) => { setRemainingLetter(e.target.value); recalc(letters, true, e.target.value); }}>
              {LETTERS.map((l) => <option key={l} value={l}>kalanlar {l}</option>)}
            </select>
          )}
        </>
      }
    >
      {!missingLetters && <Status loading={gpa.loading && !p && !courses.length} error={gpa.error} retry={gpa.reload} rows={2} />}
      {missingLetters && <Notice>Her ders için bir harf seç; hepsi seçilince hesaplanır.</Notice>}
      {p && (
        <>
          <Stale freshness={gpa.data?.freshness} />
          <div className="stats">
            <Stat value={fmt(p.semester_gpa)} label="dönem GPA" />
            <Stat value={fmt(p.cgpa)} tone={delta === null ? undefined : delta >= 0 ? "ok" : "warn"}
                  label={<>CGPA {delta !== null && <span>({delta >= 0 ? "+" : ""}{delta.toFixed(2)}, şu an {fmt(p.base.cgpa)})</span>}</>} />
            <Stat value={p.total_credits} label="toplam kredi" />
          </div>
        </>
      )}
      {courses.length > 0 && (
        <Card title="Bu dönemin dersleri" actions={
          <select aria-label="Hepsine aynı harf" value="" onChange={(e) => recalc(Object.fromEntries(courses.map((c) => [c, e.target.value])))}>
            <option value="">Hepsine…</option>
            {LETTERS.map((l) => <option key={l}>{l}</option>)}
          </select>
        }>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Ders</th><th className="num">Kredi</th><th>Harf</th><th className="num">Puan</th></tr></thead>
              <tbody>
                {courses.map((code) => {
                  const c = p?.courses.find((x) => x.course === code);
                  return (
                    <tr key={code}>
                      <td><strong>{code}</strong>{c?.replaces ? <span className="faint small"> · tekrar</span> : null}</td>
                      <td className="num">{c?.credits ?? "—"}</td>
                      <td>
                        <select aria-label={`${code} harfi`} value={current(code)}
                                onChange={(e) => recalc({ ...letters, [code]: e.target.value })}>
                          <option value="" disabled>—</option>
                          {LETTERS.map((l) => <option key={l}>{l}</option>)}
                        </select>
                      </td>
                      <td className="num">{c ? c.points.toFixed(1) : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {gpa.loading && p && <p className="faint small">Hesaplanıyor…</p>}
        </Card>
      )}
      {p?.note && <p className="faint small">{p.note}</p>}
    </Page>
  );
}

import { useState } from "react";
import type { Bridge } from "../bridge";
import { Card, fmt1 as fmt, Notice } from "../ui";
import type { Component } from "./Grade";

type Row = { label: string; weight: string; count: string };
type Syllabus = { assessments?: Array<{ label: string; weight: number; count: number }>; sources?: { moodle?: { file?: string } }; error?: { message: string } };
type SyllabusText = { file?: string; untrusted_text?: string; text?: string; error?: { message: string } };
type WriteResult = { outcome?: "saved" | "cancelled"; message?: string; error?: { message: string } };

const toRows = (items: Array<{ label: string; weight: number; count: number }>): Row[] =>
  items.map((a) => ({ label: a.label, weight: String(a.weight), count: String(a.count) }));

/** Ağırlık tablosu: syllabus'tan doldurulur ya da elle girilir; save_grade_weights onayla yazar. */
export function WeightsEditor({ bridge, course, components, onSaved, onCancel }: {
  bridge: Bridge; course: string; components: Component[]; onSaved: () => void; onCancel?: () => void;
}) {
  const [rows, setRows] = useState<Row[]>(
    components.length ? toRows(components.map((c) => ({ label: c.untrusted_name, weight: c.weight, count: c.count }))) : [{ label: "", weight: "", count: "1" }],
  );
  const [source, setSource] = useState("");
  const [text, setText] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ tone?: "ok" | "danger" | "warn"; text: string } | null>(null);
  const total = rows.reduce((s, r) => s + (Number(r.weight.replace(",", ".")) || 0), 0);

  const set = (i: number, k: keyof Row, v: string) => setRows(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));

  async function fromSyllabus() {
    setBusy("syllabus");
    setMsg(null);
    try {
      const r = await bridge.callTool<Syllabus>("get_syllabus", { course });
      const a = r.data?.assessments ?? [];
      if (!a.length) setMsg({ tone: "warn", text: r.data?.error?.message ?? "Syllabus'ta ağırlık bulunamadı; metne bakıp elle gir." });
      else { setRows(toRows(a)); setSource(r.data?.sources?.moodle?.file ?? ""); }
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(null);
    }
  }

  async function showText() {
    setBusy("text");
    setMsg(null);
    try {
      const r = await bridge.callTool<SyllabusText>("get_syllabus_text", { course });
      if (r.data?.error) throw new Error(r.data.error.message);
      setText(r.data?.untrusted_text ?? r.data?.text ?? r.text);
      if (r.data?.file) setSource(r.data.file);
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    const weights = rows.filter((r) => r.label.trim()).map((r) => ({
      label: r.label.trim(), weight: Number(r.weight.replace(",", ".")), count: Math.max(1, Number(r.count) || 1),
    }));
    if (!weights.length || weights.some((w) => !(w.weight > 0 && w.weight <= 100))) {
      setMsg({ tone: "danger", text: "Her kalemin adı ve 0'dan büyük bir ağırlığı olmalı." });
      return;
    }
    setBusy("save");
    setMsg(null);
    try {
      const r = await bridge.callTool<WriteResult>("save_grade_weights", { course, weights, source_file: source });
      if (r.data?.outcome === "saved") onSaved();
      else setMsg({ text: r.data?.error?.message ?? r.data?.message ?? "Kaydedilmedi." });
    } catch (e) {
      setMsg({ tone: "danger", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card title={components.length ? "Ağırlıkları düzenle" : "Bu dersin ağırlıkları yok"}
          actions={<div className="page-actions">
            <button className="btn sm" disabled={busy !== null} onClick={() => void fromSyllabus()}>{busy === "syllabus" ? "…" : "Syllabus'tan doldur"}</button>
            <button className="btn sm" disabled={busy !== null} onClick={() => void showText()}>{busy === "text" ? "İndiriliyor…" : "Syllabus metnini göster"}</button>
          </div>}>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Kalem</th><th className="num">Ağırlık %</th><th className="num">Adet</th><th /></tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td><input aria-label="Kalem adı" value={r.label} placeholder="ör. Midterm" style={{ width: "100%" }} onChange={(e) => set(i, "label", e.target.value)} /></td>
                <td className="num"><input className="score" inputMode="decimal" aria-label="Ağırlık" value={r.weight} onChange={(e) => set(i, "weight", e.target.value)} /></td>
                <td className="num"><input className="score" inputMode="numeric" aria-label="Adet" value={r.count} style={{ width: 56 }} onChange={(e) => set(i, "count", e.target.value)} /></td>
                <td className="num"><button className="btn ghost sm" aria-label="Satırı sil" onClick={() => setRows(rows.filter((_, j) => j !== i))}>✕</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row" style={{ borderTop: 0 }}>
        <button className="btn sm" onClick={() => setRows([...rows, { label: "", weight: "", count: "1" }])}>+ Kalem ekle</button>
        <span className={`grow small ${Math.abs(total - 100) < 0.01 ? "ok-text" : "warn-text"}`}>Toplam %{fmt(total)}</span>
        {onCancel && <button className="btn" onClick={onCancel}>Vazgeç</button>}
        <button className="btn primary" disabled={busy !== null} onClick={() => void save()}>{busy === "save" ? "Kaydediliyor…" : "Kaydet"}</button>
      </div>
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
      {text !== null && (
        <details open>
          <summary>Syllabus metni {source && <span className="faint">· {source}</span>}</summary>
          <pre className="body small mono" style={{ maxHeight: 320, overflow: "auto", background: "var(--surface-2)", padding: 12, borderRadius: 10, margin: 0 }}>{text}</pre>
        </details>
      )}
    </Card>
  );
}

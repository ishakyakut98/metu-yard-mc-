import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Bridge } from "../bridge";
import { Api, type Confirmation, httpBridge } from "../httpBridge";
import { shortDate } from "../ui";
import { AttendanceView } from "../views/Attendance";
import { ChangesView } from "../views/Changes";
import { ExamsView } from "../views/Exams";
import { GpaView } from "../views/Gpa";
import { GradeView, NoCourse } from "../views/Grade";
import { MailView } from "../views/Mail";
import { SetupView, type SetupStatus, SyncProgress } from "../views/Setup";
import { TodayView } from "../views/Today";
import { WeekView } from "../views/Week";
import { useSync } from "./useSync";

type Tab = "today" | "week" | "exams" | "grade" | "gpa" | "attendance" | "mail" | "changes" | "setup";
const NAV: Array<{ group: string; items: Array<[Tab, string, string]> }> = [
  { group: "", items: [["today", "Bugün", "◎"], ["week", "Hafta", "▦"], ["exams", "Sınavlar", "✎"]] },
  { group: "Akademik", items: [["grade", "Notlar", "％"], ["gpa", "GPA", "∑"], ["attendance", "Devamsızlık", "◷"]] },
  { group: "Gelenler", items: [["mail", "Mail", "✉"], ["changes", "Değişiklikler", "↻"]] },
];

interface Course { id: number; label: string; name: string }
type SyncStatus = { last_runs?: Record<string, { finished_local?: string; ok?: boolean }>; freshness?: Record<string, { last_sync_local: string | null; stale: boolean }> };

/** Yazma onayı: sıralı kuyruk (aynı anda iki onay gelirse ikisi de sorulur), önizleme gösterilir. */
function useConfirmDialog() {
  const [queue, setQueue] = useState<Array<{ c: Confirmation; resolve: (ok: boolean) => void }>>([]);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const ask = useCallback((c: Confirmation) => new Promise<boolean>((resolve) => setQueue((q) => [...q, { c, resolve }])), []);
  const head = queue[0];
  const answer = (ok: boolean) => {
    head?.resolve(ok);
    setQueue((q) => q.slice(1));
  };
  useEffect(() => { if (head) cancelRef.current?.focus(); }, [head]);
  const preview = head?.c.preview;
  const dialog = head && (
    <div className="modal-backdrop" role="presentation" onKeyDown={(e) => e.key === "Escape" && answer(false)}>
      <div className="modal" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title">
        <h3 id="confirm-title">Kaydedilsin mi?</h3>
        <p className="body">{head.c.summary}</p>
        {preview !== null && preview !== undefined && (
          <details>
            <summary className="small muted">Ne yazılacak</summary>
            <pre>{typeof preview === "string" ? preview : JSON.stringify(preview, null, 2)}</pre>
          </details>
        )}
        <p className="faint small">Yalnızca bu bilgisayardaki kayda yazılır; ODTÜClass ve SAIS'e dokunulmaz.</p>
        <div className="actions">
          <button className="btn" ref={cancelRef} onClick={() => answer(false)}>Vazgeç</button>
          <button className="btn primary" onClick={() => answer(true)}>Kaydet</button>
        </div>
      </div>
    </div>
  );
  return { ask, dialog };
}

function GradeTab({ api, bridgeWith }: { api: Api; bridgeWith: (d: Record<string, Record<string, unknown>>) => Bridge }) {
  const [courses, setCourses] = useState<Course[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [course, setCourse] = useState(() => localStorage.getItem("grade.course") ?? "");
  useEffect(() => {
    api.request<{ courses: Course[] }>("GET", "/courses").then((r) => {
      setCourses(r.courses);
      setCourse((c) => (r.courses.some((x) => x.label === c) ? c : r.courses[0]?.label ?? ""));
    }, (e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [api]);
  useEffect(() => { if (course) localStorage.setItem("grade.course", course); }, [course]);
  const b = useMemo(() => bridgeWith({ calc_needed_grade: { course } }), [bridgeWith, course]);
  if (error) return <main className="page"><div className="notice danger">{error}</div></main>;
  if (courses && !courses.length) return <main className="page"><NoCourse /></main>;
  const picker = courses && (
    <select value={course} onChange={(e) => setCourse(e.target.value)} aria-label="Ders">
      {courses.map((c) => <option key={c.id} value={c.label}>{c.label} · {c.name}</option>)}
    </select>
  );
  return course ? <GradeView key={course} bridge={b} picker={picker} /> : null;
}

function relAge(local?: string | null) {
  if (!local) return "hiç sync edilmedi";
  return `son sync ${shortDate(local)}`;
}

export function App({ api }: { api: Api }) {
  const [tab, setTabState] = useState<Tab>(() => (localStorage.getItem("tab") as Tab) || "today");
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [syncInfo, setSyncInfo] = useState<SyncStatus | null>(null);
  const [unseen, setUnseen] = useState<number | null>(null);
  const { ask, dialog } = useConfirmDialog();

  const bridgeWith = useCallback((defaults: Record<string, Record<string, unknown>>) => httpBridge(api, ask, defaults), [api, ask]);
  const bridge = useMemo(() => bridgeWith({}), [bridgeWith]);

  const setTab = (t: Tab) => { setTabState(t); localStorage.setItem("tab", t); document.querySelector(".content")?.scrollTo(0, 0); };

  const refresh = useCallback(() => {
    api.request<SetupStatus>("GET", "/setup/status").then((s) => {
      setStatus(s);
      setStatusError(null);
      if (!s.moodle) setTabState("setup");
    }, (e: unknown) => setStatusError(e instanceof Error ? e.message : String(e)));
  }, [api]);

  const refreshMeta = useCallback(() => {
    bridge.callTool<SyncStatus>("sync_status", {}).then((r) => setSyncInfo(r.data), () => {});
    bridge.callTool<{ total?: number }>("list_changes", { days: 30, unseen_only: true }).then((r) => setUnseen(r.data?.total ?? null), () => {});
  }, [bridge]);

  const sync = useSync(api, useCallback(() => { refresh(); refreshMeta(); }, [refresh, refreshMeta]));
  useEffect(() => { refresh(); refreshMeta(); }, [refresh, refreshMeta]);

  const last = syncInfo?.freshness ? Object.values(syncInfo.freshness).map((f) => f.last_sync_local).filter(Boolean).sort().pop() : null;
  const stale = Object.values(syncInfo?.freshness ?? {}).some((f) => f.stale);
  const syncedBefore = Boolean(syncInfo?.last_runs?.moodle?.ok);
  const needsSetup = status ? !status.moodle : false;

  const view = (() => {
    switch (tab) {
      case "today": return <TodayView bridge={bridge} go={(t) => setTab(t as Tab)} />;
      case "week": return <WeekView bridge={bridge} />;
      case "exams": return <ExamsView bridge={bridge} />;
      case "grade": return <GradeTab api={api} bridgeWith={bridgeWith} />;
      case "gpa": return <GpaView bridge={bridge} />;
      case "attendance": return <AttendanceView bridge={bridge} />;
      case "mail": return <MailView bridge={bridge} />;
      case "changes": return <ChangesView bridge={bridge} onUnseen={setUnseen} />;
      case "setup": return <SetupView api={api} status={status} statusError={statusError} refresh={refresh} sync={sync} syncedBefore={syncedBefore} />;
    }
  })();

  return (
    <div className="app-shell">
      <nav className="sidebar" aria-label="Bölümler">
        <div className="brand"><span className="brand-mark" aria-hidden>B</span><span>ODTÜ Asistan</span></div>
        <div className="nav">
          {NAV.map((g) => (
            <div key={g.group || "main"} className="nav-group">
              {g.group && <div className="nav-label">{g.group}</div>}
              {g.items.map(([id, label, icon]) => (
                <button key={id} className="nav-item" aria-current={tab === id ? "page" : undefined}
                        disabled={needsSetup} onClick={() => setTab(id)}>
                  <span className="nav-icon" aria-hidden>{icon}</span>
                  <span className="grow">{label}</span>
                  {id === "changes" && unseen ? <span className="nav-count" aria-label={`${unseen} görülmemiş`}>{unseen > 99 ? "99+" : unseen}</span> : null}
                </button>
              ))}
            </div>
          ))}
        </div>
        <div className="sidebar-foot">
          <button className="nav-item" aria-current={tab === "setup" ? "page" : undefined} onClick={() => setTab("setup")}>
            <span className="nav-icon" aria-hidden>⚙</span><span className="grow">Kurulum</span>
            {needsSetup && <span className="nav-dot" aria-label="kurulum gerekli" />}
          </button>
          <div className="sync-box">
            {sync.running ? <SyncProgress sync={sync} /> : (
              <>
                <div className={`small ${stale ? "warn-text" : "faint"}`}>{relAge(last)}{stale ? " · veri eski" : ""}</div>
                {sync.lastOk === false && sync.log.length > 0 && (
                  <div className="small error" title={sync.log.map((l) => `${l.label}: ${l.message}`).join("\n")}>
                    Sync tam olmadı: {sync.log.filter((l) => l.state === "error").map((l) => l.label).join(", ")}
                  </div>
                )}
              </>
            )}
            <button className="btn primary sync-btn" disabled={sync.running || !status?.moodle} onClick={() => void sync.start()}>
              {sync.running ? "Sync sürüyor…" : "Şimdi sync et"}
            </button>
          </div>
        </div>
      </nav>
      <div className="content" key={`${tab}-${sync.generation}`}>{view}</div>
      {dialog}
    </div>
  );
}

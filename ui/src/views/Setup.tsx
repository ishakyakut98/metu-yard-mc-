import { type FormEvent, type ReactNode, useState } from "react";
import type { Api } from "../httpBridge";
import { Badge, Notice, Page } from "../ui";
import type { SyncState } from "../app/useSync";

export interface SetupStatus {
  moodle: boolean;
  mail: boolean;
  stars_session: boolean;
  mcp_installed?: boolean;
  claude_desktop_installed?: boolean;
  antigravity_installed?: boolean;
  schedule_installed?: boolean | null;
  claude_code_available?: boolean;
}
type Msg = { ok: boolean; message: string };

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

function Step({ n, title, done, optional, current, children }: {
  n: number; title: string; done: boolean; optional?: boolean; current?: boolean; children: ReactNode;
}) {
  return (
    <section className={`card setup-step ${current ? "current" : ""} ${done ? "done" : ""}`} aria-current={current ? "step" : undefined}>
      <div className="card-head">
        <h3 style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <span className="step-dot" aria-hidden>{done ? "✓" : n}</span>
          {title}
          {optional && <span className="faint small" style={{ fontWeight: 500 }}>isteğe bağlı</span>}
        </h3>
        {done && <Badge tone="ok">tamam</Badge>}
      </div>
      {children}
    </section>
  );
}

function CredentialForm({ userLabel, userType, onSubmit, note }: {
  userLabel: string; userType?: string; note?: string; onSubmit: (user: string, password: string) => Promise<Msg>;
}) {
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      const r = await onSubmit(user, password);
      setMsg(r);
      if (r.ok) setPassword("");
    } catch (err) {
      setMsg({ ok: false, message: errText(err) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} style={{ display: "grid", gap: 10 }}>
      {note && <p className="muted small">{note}</p>}
      <div className="grid">
        <label className="field">{userLabel}<input type={userType ?? "text"} value={user} onChange={(e) => setUser(e.target.value)} autoComplete="username" required /></label>
        <label className="field">Şifre<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required /></label>
      </div>
      <div className="page-actions">
        <button className="btn primary" disabled={busy}>{busy ? "Deneniyor…" : "Bağlan"}</button>
        {msg && <span className={`small ${msg.ok ? "ok-text" : "error"}`} role="status">{msg.message}</span>}
      </div>
    </form>
  );
}

function ActionButton({ label, busyLabel, run, primary }: { label: string; busyLabel: string; primary?: boolean; run: () => Promise<Msg> }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg | null>(null);
  const click = async () => {
    setBusy(true);
    setMsg(null);
    try { setMsg(await run()); } catch (e) { setMsg({ ok: false, message: errText(e) }); } finally { setBusy(false); }
  };
  return (
    <div className="page-actions">
      <button className={`btn ${primary ? "primary" : ""}`} disabled={busy} onClick={() => void click()}>{busy ? busyLabel : label}</button>
      {msg && <span className={`small ${msg.ok ? "ok-text" : "error"}`} role="status">{msg.message}</span>}
    </div>
  );
}

/** Tamamlanan adımın formu kapalı durur; "Değiştir" ile açılır. */
function Redo({ done, label, children }: { done: boolean; label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  if (!done || open) return <>{children}</>;
  return (
    <div className="page-actions">
      <span className="muted small">{label}</span>
      <button className="btn sm" onClick={() => setOpen(true)}>Değiştir</button>
    </div>
  );
}

/** İlk kurulum: CLI'daki `odtu init` ile aynı adımlar, aynı servisler. */
export function SetupView({ api, status, statusError, refresh, sync, syncedBefore }: {
  api: Api; status: SetupStatus | null; statusError: string | null; refresh: () => void; sync: SyncState; syncedBefore: boolean;
}) {
  const post = (path: string, body?: unknown) => async () => {
    const r = await api.request<Msg>("POST", path, body, 0);
    refresh();
    return r;
  };
  const cred = (path: string) => (username: string, password: string) => post(path, { username, password })();
  const s = status;
  const synced = sync.lastOk ?? syncedBefore;
  const claudeDone = s?.claude_desktop_installed ?? s?.mcp_installed;
  const agyDone = !!s?.antigravity_installed;
  const firstOpen = [!s?.moodle, false, false, !synced, !s?.mcp_installed, !s?.schedule_installed].indexOf(true) + 1;

  return (
    <Page title="Kurulum" sub="Veriler yalnızca bu bilgisayarda tutulur; şifreler işletim sisteminin anahtar zincirine gider.">
      {statusError && <Notice tone="danger" action={<button className="btn sm" onClick={refresh}>Tekrar dene</button>}>Kurulum durumu okunamadı: {statusError}</Notice>}
      <div className="setup-steps">
        <Step n={1} title="ODTÜClass" done={!!s?.moodle} current={firstOpen === 1}>
          <Redo done={!!s?.moodle} label="ODTÜClass bağlı.">
            <CredentialForm userLabel="ODTÜ kullanıcı kodu (e123456)" onSubmit={cred("/setup/moodle")}
                            note="Şifren saklanmaz; yalnızca ODTÜClass'ın verdiği oturum anahtarı kaydedilir." />
          </Redo>
        </Step>
        <Step n={2} title="Okul maili" optional done={!!s?.mail}>
          <Redo done={!!s?.mail} label="Mail bağlı; salt okunur.">
            <CredentialForm userLabel="ODTÜ mail adresi (e123456@metu.edu.tr)" userType="email" onSubmit={cred("/setup/mail")}
                            note="Salt okunur: okundu işareti bile değişmez, mail gönderilmez. Hoca maillerindeki iptal ve tarih değişiklikleri haftana eklenir." />
          </Redo>
        </Step>
        <Step n={3} title="SAIS" optional done={!!s?.stars_session}>
          <p className="muted small">Sınav takvimi, notlar ve devamsızlık için. Görünür bir tarayıcı penceresi açılır; şifreni ve doğrulama kodunu oraya sen girersin (en çok 5 dakika).</p>
          <ActionButton label={s?.stars_session ? "SAIS'i yeniden oku" : "SAIS'e giriş yap"} busyLabel="Tarayıcıda giriş bekleniyor…" run={post("/setup/stars")} />
        </Step>
        <Step n={4} title="İlk sync" done={synced} current={firstOpen === 4}>
          <p className="muted small">ODTÜClass, mail ve SAIS verisi bu bilgisayara indirilir. İlk sync birkaç dakika sürebilir.</p>
          <div className="page-actions">
            <button className="btn primary" disabled={sync.running || !s?.moodle} onClick={() => void sync.start()}>
              {sync.running ? "Sync sürüyor…" : synced ? "Yeniden sync et" : "Sync'i başlat"}
            </button>
            {!s?.moodle && <span className="faint small">Önce ODTÜClass'ı bağla.</span>}
          </div>
          <SyncProgress sync={sync} />
        </Step>
        <Step n={5} title="Claude / Antigravity'ye bağla" optional done={!!s?.mcp_installed} current={firstOpen === 5}>
          <p className="muted small">Asistanına "Bu hafta ne var?" diye sorabilmen için. İstemcinin gördüğü veri (notlar, mailler, syllabus) seçili modele gider.</p>
          <ActionButton label={claudeDone ? "Claude Desktop'ta kayıtlı · yeniden yaz" : "Claude Desktop'a ekle"} busyLabel="Ekleniyor…"
                        run={post("/setup/mcp-install", { client: "claude-desktop" })} primary={!s?.mcp_installed} />
          <ActionButton label={agyDone ? "Antigravity'de kayıtlı · yeniden yaz" : "Antigravity'ye ekle"} busyLabel="Ekleniyor…"
                        run={post("/setup/mcp-install", { client: "antigravity" })} />
          {s?.claude_code_available && (
            <ActionButton label="Claude Code'a da ekle" busyLabel="Ekleniyor…" run={post("/setup/mcp-install", { client: "claude-code" })} />
          )}
        </Step>
        <Step n={6} title="Arka plan sync'i ve sabah özeti" optional done={!!s?.schedule_installed} current={firstOpen === 6}>
          <p className="muted small">Uygulama kapalıyken de düzenli sync yapılır, her sabah kısa bir özet bildirimi gelir.</p>
          {s?.schedule_installed === null
            ? <Notice tone="warn">Bu işletim sisteminde arka plan işi desteklenmiyor.</Notice>
            : <ActionButton label={s?.schedule_installed ? "Kurulu · yeniden kur" : "Kur"} busyLabel="Kuruluyor…" run={post("/setup/schedule-install")} primary={!s?.schedule_installed} />}
        </Step>
      </div>
    </Page>
  );
}

export function SyncProgress({ sync }: { sync: SyncState }) {
  if (!sync.running && !sync.log.length) return null;
  return (
    <div className="sync-log" aria-live="polite">
      {sync.running && <div className="progress" role="progressbar" aria-valuenow={Math.round(sync.progress * 100)} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${Math.max(6, sync.progress * 100)}%` }} />
      </div>}
      {sync.log.map((l, i) => (
        <div key={i} className="row small" style={{ minHeight: 0, padding: "4px 0" }}>
          <span aria-hidden>{l.state === "running" ? "◌" : l.state === "ok" ? "✓" : "✕"}</span>
          <strong>{l.label}</strong>
          <span className={`grow ${l.state === "error" ? "error" : "muted"}`}>{l.state === "running" ? "çalışıyor…" : l.message}</span>
        </div>
      ))}
    </div>
  );
}

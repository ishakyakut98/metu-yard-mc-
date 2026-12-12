import type { ReactNode } from "react";

export type Freshness = Record<string, { last_sync_local: string | null; stale: boolean; note?: string; age_hours?: number }>;

const cx = (...c: Array<string | false | null | undefined>) => c.filter(Boolean).join(" ");

export function Page({ title, sub, actions, detail, children }: {
  title: string; sub?: ReactNode; actions?: ReactNode; detail?: ReactNode; children: ReactNode;
}) {
  return (
    <main className={cx("page", detail ? "with-detail" : "")}>
      <div className="page-main">
        <header className="page-head">
          <div>
            <h1>{title}</h1>
            {sub && <p className="sub">{sub}</p>}
          </div>
          {actions && <div className="page-actions">{actions}</div>}
        </header>
        {children}
      </div>
      {detail}
    </main>
  );
}

/** Eski ad: MCP Apps görünümleri de Page'e geçti; Header yalnızca uyumluluk için. */
export const Header = ({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) => (
  <header className="page-head">
    <div><h1>{title}</h1>{sub && <p className="sub">{sub}</p>}</div>
    {children && <div className="page-actions">{children}</div>}
  </header>
);

export function Card({ title, count, actions, tone, flush, children, className }: {
  title?: ReactNode; count?: number; actions?: ReactNode; tone?: "danger" | "warn"; flush?: boolean;
  children: ReactNode; className?: string;
}) {
  return (
    <section className={cx("card", flush && "flush", tone && `tone-${tone}`, className)}>
      {(title || actions) && (
        <div className="card-head">
          {title && <h2>{title}{count !== undefined && <span className="count">{count}</span>}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export type Tone = "accent" | "danger" | "warn" | "ok" | "solid-danger";
export const Badge = ({ tone, children, title }: { tone?: Tone; children: ReactNode; title?: string }) => (
  <span className={cx("badge", tone)} title={title}>{children}</span>
);

export function Stat({ value, label, tone }: { value: ReactNode; label: ReactNode; tone?: "danger" | "warn" | "ok" }) {
  return (
    <div className={cx("stat", tone && `tone-${tone}`)}>
      <span className="value">{value}</span>
      <span className="label">{label}</span>
    </div>
  );
}

export function Empty({ icon = "○", title, children }: { icon?: string; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <span className="icon" aria-hidden>{icon}</span>
      <strong>{title}</strong>
      {children && <span className="small">{children}</span>}
    </div>
  );
}

export function Skeleton({ rows = 3 }: { rows?: number }) {
  return <div className="skeleton" aria-busy="true" aria-label="Yükleniyor">{Array.from({ length: rows }, (_, i) => <div key={i} />)}</div>;
}

export function Notice({ tone, children, action }: { tone?: "warn" | "danger" | "ok"; children: ReactNode; action?: ReactNode }) {
  return (
    <div className={cx("notice", tone)} role={tone === "danger" ? "alert" : undefined}>
      <span className="grow">{children}</span>
      {action}
    </div>
  );
}

/** Yükleme ve hata durumu: ilk yüklemede iskelet, hatada tekrar dene düğmesi. */
export function Status({ loading, error, retry, rows }: { loading: boolean; error: string | null; retry?: () => void; rows?: number }) {
  if (error) {
    return (
      <Notice tone="danger" action={retry && <button className="btn sm" onClick={retry}>Tekrar dene</button>}>
        {error}
      </Notice>
    );
  }
  if (loading) return <Skeleton rows={rows} />;
  return null;
}

export function Stale({ freshness }: { freshness?: Freshness }) {
  const stale = Object.entries(freshness ?? {}).filter(([, f]) => f.stale);
  if (!stale.length) return null;
  const names: Record<string, string> = { moodle: "ODTÜClass", stars: "SAIS", mail: "Mail" };
  return (
    <Notice tone="warn">
      {stale.map(([src, f]) => f.note ?? `${names[src] ?? src} verisi eski${f.last_sync_local ? ` (son sync ${shortDate(f.last_sync_local)})` : ""}`).join(" · ")}
    </Notice>
  );
}

export function Segmented<T extends string | number>({ value, options, onChange, label }: {
  value: T; options: Array<[T, string]>; onChange: (v: T) => void; label: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map(([v, text]) => (
        <button key={String(v)} type="button" aria-pressed={v === value} onClick={() => onChange(v)}>{text}</button>
      ))}
    </div>
  );
}

export function Meter({ value, tone, label }: { value: number; tone?: "warn" | "danger" | "unknown"; label?: string }) {
  const pct = Math.max(0, Math.min(100, value * 100));
  return (
    <div className={cx("meter", tone)} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} aria-label={label}>
      <span style={{ width: `${pct}%` }} />
    </div>
  );
}

/** "2026-11-13T17:30+03:00" → "17:30" ve gün anahtarı "2026-11-13" (yerel saat metninden, çevirmeden). */
export const timeOf = (local?: string | null) => (local ? local.slice(11, 16) : "");
export const dayOf = (local?: string | null) => (local ? local.slice(0, 10) : "");

const DAYS = ["Pazar", "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi"];
const MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];
const MONTHS_SHORT = MONTHS.map((m) => m.slice(0, 3));

export function dayLabel(day: string): string {
  const [y, m, d] = day.split("-").map(Number);
  const wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${d} ${MONTHS[m - 1]} ${DAYS[wd]}`;
}

/** "29 Kas 14:05" (yerel saat metninden). */
export function shortDate(local?: string | null): string {
  if (!local) return "—";
  const [, m, d] = local.slice(0, 10).split("-").map(Number);
  const t = timeOf(local);
  return `${d} ${MONTHS_SHORT[m - 1]}${t ? ` ${t}` : ""}`;
}

/** Pazartesi=0 (SAIS ders programındaki weekday). */
export function weekdayOf(day: string): number {
  const [y, m, d] = day.split("-").map(Number);
  return (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
}

export function addDays(day: string, n: number): string {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}

/** İki yerel gün arası gün farkı (b - a). */
export function dayDiff(a: string, b: string): number {
  const ms = (s: string) => { const [y, m, d] = s.split("-").map(Number); return Date.UTC(y, m - 1, d); };
  return Math.round((ms(b) - ms(a)) / 86_400_000);
}

export function relDay(today: string, day: string): string {
  const n = dayDiff(today, day);
  if (n === 0) return "Bugün";
  if (n === 1) return "Yarın";
  if (n === -1) return "Dün";
  return dayLabel(day);
}

export const fmt1 = (n: number | null | undefined) => (n === null || n === undefined ? "—" : String(Math.round(n * 10) / 10));
export { cx };

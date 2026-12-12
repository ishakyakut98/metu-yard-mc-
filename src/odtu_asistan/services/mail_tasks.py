"""Hoca maillerinden görev ve iptal çıkarma (madde 15–16). Kural tabanlı; model ve ağ yok.

Kaynak: dersle eşleşmiş AIRS/CLSMAIL ya da hoca/asistan mailleri (Moodle bildirimleri hariç).
- cancellation: "no lab(s) this/next week", "no class today", "cancel today's class", "Class Cancelled",
  "there will be no CTIS 359 classes on Thursday, November 12", "ders yapılmayacak / iptal".
- task: "bring your laptop", "in-class assignment", "attendance is mandatory", "due/deadline … <tarih>",
  "upload/submit … by <tarih>" (edilgen "should be submitted to moodle by" dahil), "teslim … kadar".
- deadline_change: "I will extend the deadline to 28th of November", "deadline has been postponed", "ertelendi".
- exam_info: sınav günü/saati/dersliği duyurusu (görev ya da son tarih değişikliği değilse).
Eski tarih ayıklanır: "which was initially the 9th of December", "originally due", "instead of" sonrası tarih
yeni son tarih sayılmaz. Saat: "by noon" → 12:00, "midnight" → 23:59, "23:59", "5 pm" (`due_time`).
Tarih: cümlede açık tarih varsa o ("18 November", "13.11.2026", "(15.11-20.11)"); yoksa göreli ifade
mailin yerel tarihine ve ders programına göre çözülür: today, tomorrow, this week, next week,
next class/lecture (programdaki bir sonraki ders bloğu), next lab. Tarih bulunamayan cümle atlanır.
Sınavların esas kaynağı SAIS'tir (get_exams); mailden gelen sınav bilgisi exam_info olarak ayrı durur.

Okuma tarafında (`resolve_mail_items`) mail kaydı aynı dersteki Moodle kaydıyla eşleştirilir (başlık anahtar
kelimeleri + tarih yakınlığı, `linked_item_id`): tarih aynıysa Moodle kaydına `mail_confirms` eklenir ve mail
kaydı ayrıca gösterilmez; farklıysa ve mail Moodle'daki son değişiklikten sonra geldiyse `conflict: true`; aynı
konudaki daha yeni mail eskisini geçersiz kılar (`superseded_by`). Moodle tarihi esastır, sessizce seçilmez.

Metin dış içeriktir: `untrusted_text` olarak döner.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import from_iso, to_iso

SCAN_DAYS = 90
TEXT_MAX = 240
MONTHS = {m: i + 1 for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"))}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS.update({m: i + 1 for i, m in enumerate(
    ("ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "eylül", "ekim", "kasım",
     "aralık"))})
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))

_CANCEL = re.compile(
    r"(?i)\b(?:no\s+(?:ctis\s*\d{3}\s+|[a-z]{2,5}\s*\d{3}\s+)?(?P<what>labs?|lab\s+sessions?|class(?:es)?|"
    r"lectures?|lessons?)\b(?!\s+(?:hours?|participation))"
    r"|cancel(?:l?ed|l?ing)?\s+(?:today'?s|tomorrow'?s|the|our|this\s+week'?s)?\s*(?P<what2>class|lecture|lab)"
    r"|(?P<what3>class|lecture|lab)(?:es|s)?\s+(?:is|are|will\s+be|has\s+been|have\s+been)?\s*cancel"
    r"|(?P<what4>ders|lab)\w*\s+(?:yapılmayacak|iptal))")
_TASK = re.compile(
    r"(?i)\b(bring\s+(?:your\s+)?(?:own\s+)?(?:laptops?|ipads?|computers?|calculators?)"
    r"|in-?class\s+(?:individual\s+)?(?:assignment|activity|exercise|work)"
    r"|attendance\s+(?:is\s+|will\s+be\s+)?(?:mandatory|compulsory|required|obligatory)"
    r"|(?:due|deadline)\b"
    r"|(?:submit(?:ted|ting)?|upload(?:ed|ing)?|hand(?:ed)?\s+in|turn(?:ed)?\s+in)\b[^.!?\n]{0,120}?"
    r"\b(?:by|before|until|till|no\s+later\s+than)\b"
    r"|(?:teslim|yükle)\w*[^.!?\n]{0,80}?(?:kadar|son\s+gün)"
    r"|bilgisayar(?:ınızı)?\s+getir|yoklama\s+(?:alınacak|zorunlu))")
_DEADLINE_CHANGE = re.compile(
    r"(?i)\b(?:extend(?:s|ed|ing)?\s+(?:the\s+)?(?:deadline|due\s+date|submission)"
    r"|(?:deadline|due\s+date)\s+(?:is|has\s+been|was|will\s+be)\s+(?:extended|postponed|moved|changed|shifted)"
    r"|postpon(?:e|ed|ing)\b|new\s+deadline|(?:moved?|shift(?:ed)?)\s+the\s+(?:deadline|due\s+date)"
    r"|(?:son\s+tarih|teslim)\w*\s+(?:uzatıl|ertelen))")
_EXAM = re.compile(r"(?i)\b(?:mid-?term|final|quiz|exam|sınav|vize)\w*\b")
_NOT_CANCEL = re.compile(r"(?i)office\s+hours?|as\s+usual|no\s+class(?:es)?\s+(?:will\s+be\s+)?missed")
_NEXT_CLASS = re.compile(r"(?i)\b(?:in\s+)?(?:our\s+|the\s+)?next\s+(?P<k>class|lecture|session|lab)\b|bir\s+sonraki\s+ders")
_REL = re.compile(r"(?i)\b(today|tonight|tomorrow|this\s+week|next\s+week|bugün|yarın|bu\s+hafta|gelecek\s+hafta|"
                  r"haftaya)\b")
_DMY = re.compile(r"(?<![\d:])(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?(?![\d:])")
_RANGE = re.compile(r"(?<![\d:])(\d{1,2})[./](\d{1,2})(?:[./]\d{4})?\s*[-–]\s*(\d{1,2})[./](\d{1,2})(?:[./]\d{4})?")
_DMON = re.compile(rf"(?i)\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MON})\b\.?(?:,?\s+(\d{{4}}))?")
_MOND = re.compile(rf"(?i)\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?")
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
# Eski (geçersiz) tarih: "which was initially the 9th of December", "originally due Nov 5", "instead of 3 Dec".
# Yalnızca anahtar kelimeden sonraki İLK tarih silinir ("was due Friday is now due 9 Dec" yeni tarihi korur).
_DATE_TOKEN = (rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MON})\b\.?(?:,?\s+\d{{4}})?"
               rf"|(?:{_MON})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}})?"
               r"|\d{1,2}[./]\d{1,2}(?:[./]\d{4})?)")
_OLD_DATE = re.compile(r"(?i)\b(?:initially|originally|previously|formerly|instead\s+of|was\s+due|"
                       rf"eskiden|önceden|başta)\b[^.,;)\n]{{0,40}}?{_DATE_TOKEN}")
_NOON = re.compile(r"(?i)\b(?:noon|midday|öğlen?|öğle\s+vakti)\b")
_MIDNIGHT = re.compile(r"(?i)\b(?:midnight|gece\s+yarısı)\b")
_CLOCK = re.compile(r"(?i)(?<![\d.:/])(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])"
                    r"|(?<![\d.:/])(?:saat\s+)?([01]?\d|2[0-3])[:.]([0-5]\d)(?![\d.:/])")


@dataclass(frozen=True)
class MailTask:
    kind: str
    scope: str
    date_from: date
    date_to: date
    text: str
    relative: str | None = None
    due_time: str | None = None     # yerel "HH:MM"; yalnızca görev ve son tarih değişikliğinde


def due_time(text: str) -> str | None:
    """Cümledeki son tarih saati: noon → 12:00, midnight → 23:59, "5 pm" → 17:00, "23:59"."""
    if _NOON.search(text):
        return "12:00"
    if _MIDNIGHT.search(text):
        return "23:59"
    m = _CLOCK.search(text)
    if not m:
        return None
    if m.group(3):
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= h <= 12 or mi > 59:
            return None
        pm = m.group(3).lower().startswith("p")
        h = (h % 12) + (12 if pm else 0)
    else:
        h, mi = int(m.group(4)), int(m.group(5))
    return f"{h:02d}:{mi:02d}"


def _year(month: int, day: int, base: date, year: str | None) -> date | None:
    try:
        if year:
            return date(int(year), month, day)
        d = date(base.year, month, day)
    except ValueError:
        return None
    if (base - d).days > 180:      # Aralık'ta yazılan "5 January"
        d = date(base.year + 1, month, day)
    return d


def explicit_dates(text: str, base: date) -> list[date]:
    out: list[date] = []
    for m in _DMON.finditer(text):
        d = _year(MONTHS[m.group(2).lower()], int(m.group(1)), base, m.group(3))
        if d:
            out.append(d)
    for m in _MOND.finditer(text):
        d = _year(MONTHS[m.group(1).lower()], int(m.group(2)), base, m.group(3))
        if d and d not in out:
            out.append(d)
    for m in _DMY.finditer(text):
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            d = _year(month, day, base, m.group(3))
            if d and d not in out:
                out.append(d)
    return out


def _week(d: date) -> tuple[date, date]:
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=6)


def _relative(word: str, base: date) -> tuple[date, date]:
    w = word.lower()
    if w in ("today", "tonight", "bugün"):
        return base, base
    if w in ("tomorrow", "yarın"):
        return base + timedelta(days=1), base + timedelta(days=1)
    if w.replace(" ", "") in ("thisweek", "buhafta"):
        return _week(base)
    return _week(base + timedelta(days=7))


def next_block(slots: list[tuple[int, str, str]], after: datetime) -> date | None:
    """Programdaki (weekday, start, kind) dilimlerinden `after`'dan sonraki ilk dersin tarihi."""
    if not slots:
        return None
    for offset in range(0, 15):
        d = after.date() + timedelta(days=offset)
        for wd, start, _ in sorted(slots, key=lambda s: s[1]):
            if wd != d.weekday():
                continue
            hh, mm = (int(x) for x in start.split(":"))
            if offset > 0 or (hh, mm) > (after.hour, after.minute):
                return d
    return None


def _scope(word: str | None) -> str:
    return "lab" if word and word.lower().startswith("lab") else "lecture"


def _sentence_kind(s: str) -> str | None:
    """Cümlenin türü: son tarih değişikliği > görev > sınav bilgisi (sıra önemli: "extend the deadline … (separate
    from the midterm)" sınav bilgisi değildir)."""
    if _DEADLINE_CHANGE.search(s):
        return "deadline_change"
    if _TASK.search(s):
        return "task"
    if _EXAM.search(s):
        return "exam_info"
    return None


def extract(subject: str, body: str, sent: datetime, slots: list[tuple[int, str, str]]) -> list[MailTask]:
    """Tek mailden görev/iptal listesi. `sent` yerel zaman; `slots` dersin programı (weekday, start, kind)."""
    base = sent.date()
    sentences = [subject] + [s.strip() for s in _SPLIT.split(body[:6000]) if s.strip()]
    lab_slots = [s for s in slots if "lab" in (s[2] or "").lower()]
    lec_slots = [s for s in slots if "lab" not in (s[2] or "").lower()]
    out: dict[tuple, MailTask] = {}

    def dates_for(s: str, scope: str) -> list[tuple[date, date, str | None]]:
        rng = _RANGE.search(_OLD_DATE.sub(" ", s))
        if rng:
            a = _year(int(rng.group(2)), int(rng.group(1)), base, None)
            b = _year(int(rng.group(4)), int(rng.group(3)), base, None)
            if a and b and a <= b:
                return [(a, b, None)]
        found = explicit_dates(_OLD_DATE.sub(" ", s), base)
        if found:
            return [(d, d, None) for d in found]
        nxt = _NEXT_CLASS.search(s)
        if nxt:
            lab = (nxt.group("k") or "").lower() == "lab" or scope == "lab"
            d = next_block(lab_slots if lab and lab_slots else lec_slots or slots, sent)
            if d:
                return [(d, d, nxt.group(0).strip())]
        rel = _REL.search(s)
        if rel:
            a, b = _relative(rel.group(1), base)
            return [(a, b, rel.group(1).lower())]
        return []

    # Konu satırı yalnızca gövde aynı iptali tarihiyle vermediyse kullanılır (gövdedeki açık tarih kazanır).
    subj = _CANCEL.search(subject)
    subj_scope = _scope(subj.group("what") or subj.group("what2") or subj.group("what3") or subj.group("what4")) \
        if subj and not _NOT_CANCEL.search(subject) else None
    subject_dates = dates_for(subject, subj_scope or "lecture")
    hits: dict[str, list[tuple[str, list[tuple[date, date, str | None]]]]] = {
        "deadline_change": [], "task": [], "exam_info": []}
    for s in sentences[1:]:
        c = _CANCEL.search(s)
        if c and not _NOT_CANCEL.search(s):
            scope = _scope(c.group("what") or c.group("what2") or c.group("what3") or c.group("what4"))
            for a, b, rel in dates_for(s, scope) or (subject_dates if subj_scope == scope else []):
                out.setdefault(("cancellation", scope, a), MailTask("cancellation", scope, a, b, s[:TEXT_MAX], rel))
            continue
        kind = _sentence_kind(s)
        if kind:
            hits[kind].append((s, dates_for(s, "lecture")))
    if subj_scope and not any(k[0] == "cancellation" and k[1] == subj_scope for k in out):
        for a, b, rel in subject_dates:
            out[("cancellation", subj_scope, a)] = MailTask("cancellation", subj_scope, a, b, subject[:TEXT_MAX], rel)
    elif not subj_scope and (kind := _sentence_kind(subject)):
        hits[kind].insert(0, (subject, subject_dates))
    # Aynı türdeki cümleler mail başına tek kayıtta birleşir; tarihi ilk tarihli cümleden.
    for kind, found in hits.items():
        dated = [(s, ds) for s, ds in found if ds]
        if dated:
            text = " · ".join(dict.fromkeys(s for s, _ in found))[:TEXT_MAX]
            first, ((a, b, rel), *_) = dated[0]
            when = due_time(first) if kind in ("task", "deadline_change") else None
            out.setdefault((kind, "all", a), MailTask(kind, "all", a, b, text, rel, when))
    return list(out.values())


# -- depo -------------------------------------------------------------------------------------------

_SOURCE = """(m.subject LIKE '%AIRS%' OR m.subject LIKE '%CLSMAIL%' OR m.category = 'ders')
              AND m.from_addr NOT LIKE '%donot.reply@%metu.edu.tr%'"""


def _slots(conn: sqlite3.Connection, course_id: int) -> list[tuple[int, str, str]]:
    return [(int(r["weekday"]), r["start"], r["kind"] or "") for r in conn.execute(
        "SELECT weekday, start, kind FROM schedule WHERE course_id = ? AND spare = 0", (course_id,))]


def scan_mails(store: Store, tz: str, now: datetime) -> int:
    """Taranmamış ders maillerinden görev/iptal çıkarır, `mail_tasks`'a yazar. Eklenen kayıt sayısı."""
    conn = store.conn
    zone = ZoneInfo(tz)
    rows = conn.execute(
        f"""SELECT m.id, m.course_id, m.subject, m.body_text, COALESCE(m.date, m.first_seen) AS sent
            FROM mails m WHERE m.tasks_scanned = 0 AND m.course_id IS NOT NULL AND {_SOURCE}
              AND COALESCE(m.date, m.first_seen) >= ?""",
        (to_iso(now - timedelta(days=SCAN_DAYS)),)).fetchall()
    added = 0
    with store.transaction():
        for r in rows:
            sent = from_iso(r["sent"]).astimezone(zone)
            # Yeniden tarama (ör. 0020 sonrası): mailin eski satırları yeni kurallarla değişir.
            conn.execute("DELETE FROM mail_tasks WHERE mail_id = ?", (r["id"],))
            for t in extract(r["subject"] or "", r["body_text"] or "", sent, _slots(conn, int(r["course_id"]))):
                cur = conn.execute(
                    """INSERT OR IGNORE INTO mail_tasks(mail_id, course_id, kind, scope, date_from, date_to, relative,
                       text, created_at, due_time) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (r["id"], r["course_id"], t.kind, t.scope, t.date_from.isoformat(), t.date_to.isoformat(),
                     t.relative, t.text, to_iso(now), t.due_time))
                added += cur.rowcount
        conn.execute(f"UPDATE mails SET tasks_scanned = 1 WHERE tasks_scanned = 0 AND id IN "
                     f"({','.join(str(int(r['id'])) for r in rows) or 'NULL'})")
    return added


def mail_items(conn: sqlite3.Connection, start: date, end: date, course_id: int | None = None,
               kind: str | None = None) -> list[dict[str, Any]]:
    """[start, end] yerel tarih aralığıyla kesişen görev/iptaller (kaynak: mail)."""
    sql = """SELECT t.*, c.code AS course_code FROM mail_tasks t LEFT JOIN courses c ON c.id = t.course_id
             WHERE t.date_to >= ? AND t.date_from <= ?"""
    args: list[Any] = [start.isoformat(), end.isoformat()]
    if course_id is not None:
        sql += " AND t.course_id = ?"
        args.append(course_id)
    if kind:
        sql += " AND t.kind = ?"
        args.append(kind)
    return [item_view(r) for r in conn.execute(sql + " ORDER BY t.date_from, t.id", args)]


def item_view(r: sqlite3.Row) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": r["kind"], "source": "mail", "course": r["course_code"], "scope": r["scope"],
                           "date_from": r["date_from"], "date_to": r["date_to"], "mail_id": int(r["mail_id"]),
                           "untrusted_text": r["text"]}
    if r["relative"]:
        out["resolved_from"] = r["relative"]   # "next class" → programdaki bir sonraki ders
    if "due_time" in r.keys() and r["due_time"]:
        out["due_time"] = r["due_time"]          # maildeki saat ("by noon" → 12:00)
    return out


def local_today(now: datetime, tz: str) -> date:
    return now.astimezone(ZoneInfo(tz)).date()


# -- Moodle kaydıyla bağlama (madde 5) ----------------------------------------------------------------

LINK_MAX_DAYS = 7          # mail tarihi ile Moodle son tarihi en çok bu kadar gün uzaksa bağlanabilir
TOPIC_MIN_WORDS = 2        # Moodle kaydı olmayan iki mail aynı konu sayılmak için en az bu kadar ortak kelime
LINK_KINDS = ("task", "deadline_change")
_LINK_STOP = {"the", "your", "you", "our", "for", "and", "with", "this", "that", "will", "are", "due", "deadline",
              "assignment", "assignments", "submit", "submission", "please", "dear", "students", "class", "remind",
              "reminder", "till", "until", "midnight", "extend", "separate", "from", "have", "been", "into",
              "today", "tomorrow", "week", "next", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday",
              "saturday", "november", "december", "october", "september", "january"}


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 4 and w.endswith("s") else w


def _keywords(text: str | None) -> set[str]:
    from odtu_asistan.text import fold

    return {_stem(w) for w in re.findall(r"[a-z]{4,}", fold(text)) if w not in _LINK_STOP}


@dataclass
class MailResolution:
    items: list[dict[str, Any]]                  # görünür mail kayıtları
    hidden: list[dict[str, Any]]                 # geçersizleşen ya da Moodle kaydına katılanlar
    annotations: dict[int, dict[str, Any]]       # Moodle item id → {mail_confirms, mail_conflicts}

    def annotate(self, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Moodle kayıt görünümlerine mail_confirms / mail_conflicts ekler (yerinde)."""
        for v in views:
            extra = self.annotations.get(int(v["id"])) if v.get("id") is not None else None
            if extra:
                v.update(extra)
        return views


def resolve_mail_items(conn: sqlite3.Connection, start: date, end: date, now: datetime, tz: str,
                       course_id: int | None = None) -> MailResolution:
    """[start, end] aralığındaki mail kayıtları, Moodle kayıtlarıyla bağlanmış ve sadeleşmiş hâliyle.

    - Görev/son tarih değişikliği aynı dersteki Moodle ödev/quiz'iyle eşleşir (başlık kelimeleri + tarih en çok
      LINK_MAX_DAYS gün uzak): `linked_item_id`.
    - Aynı Moodle kaydına bağlı maillerden en yenisi geçerlidir, eskiler `superseded_by: <mail_id>`.
    - En yeni mailin tarihi Moodle son tarihiyle aynıysa mail ayrıca gösterilmez, Moodle kaydına `mail_confirms`.
      Farklıysa Moodle ancak son tarihi mailden SONRA değiştiyse (kayıtlı due_changed) esastır
      (`superseded_by_item`); aksi hâlde `conflict: true` ile iki tarih de gösterilir. Kaydın ilk görülme zamanı
      ölçüt değildir: o, hocanın Moodle'ı ne zaman düzenlediğini değil sync'in kaydı ne zaman gördüğünü söyler
      (ör. mail 11:14'te "11 Aralık öğlen" der, sync ödevi 12:38'de görür, Moodle'da 13 Aralık yazar).
    - Moodle kaydı olmayan aynı konulu mailler (≥ TOPIC_MIN_WORDS ortak kelime) arasında da en yenisi geçerlidir.
    Geçersizleşen ve tarihi geçmiş kayıtlar varsayılan listede yoktur, `hidden`'da durur.
    """
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    sql = """SELECT t.*, c.code AS course_code, COALESCE(m.date, m.first_seen) AS mail_at
             FROM mail_tasks t LEFT JOIN courses c ON c.id = t.course_id JOIN mails m ON m.id = t.mail_id
             WHERE t.date_to >= ?"""
    args: list[Any] = [(min(start, today) - timedelta(days=LINK_MAX_DAYS)).isoformat()]
    if course_id is not None:
        sql += " AND t.course_id = ?"
        args.append(course_id)
    rows = conn.execute(sql + " ORDER BY t.date_from, t.id", args).fetchall()
    courses = {int(r["course_id"]) for r in rows if r["course_id"] is not None}
    items: dict[int, list[sqlite3.Row]] = {}
    last_change: dict[int, str] = {}
    if courses:
        marks = ",".join("?" * len(courses))
        for it in conn.execute(
                f"""SELECT id, course_id, title, due_at, first_seen FROM items WHERE course_id IN ({marks})
                    AND kind IN ('assignment', 'quiz') AND due_at IS NOT NULL AND removed_at IS NULL""",
                tuple(courses)):
            items.setdefault(int(it["course_id"]), []).append(it)
        for ch in conn.execute("""SELECT entity_id, MAX(at) AS at FROM changes WHERE entity = 'item'
                                  AND kind = 'due_changed' GROUP BY entity_id"""):
            last_change[int(ch["entity_id"])] = ch["at"]

    views: list[dict[str, Any]] = []
    for r in rows:
        v = item_view(r)
        v["_at"], v["_kw"], v["_course_id"] = r["mail_at"], _keywords(r["text"]), r["course_id"]
        if r["kind"] in LINK_KINDS and r["course_id"] is not None:
            when = date.fromisoformat(r["date_from"])
            best: tuple[int, int, sqlite3.Row] | None = None
            for it in items.get(int(r["course_id"]), []):
                overlap = len(v["_kw"] & _keywords(it["title"]))
                gap = abs((from_iso(it["due_at"]).astimezone(zone).date() - when).days)
                if overlap and gap <= LINK_MAX_DAYS and (best is None or (overlap, -gap) > (best[0], best[1])):
                    best = (overlap, -gap, it)
            if best is not None:
                v["linked_item_id"] = int(best[2]["id"])
                v["_item"] = best[2]
        views.append(v)

    annotations: dict[int, dict[str, Any]] = {}
    hidden_ids: set[int] = set()
    by_item: dict[int, list[dict[str, Any]]] = {}
    for v in views:
        if "linked_item_id" in v:
            by_item.setdefault(v["linked_item_id"], []).append(v)
    for iid, group in by_item.items():
        group.sort(key=lambda v: v["_at"] or "")
        newest = group[-1]
        for old in group[:-1]:
            old["superseded_by"] = newest["mail_id"]
            hidden_ids.add(id(old))
        it = newest["_item"]
        due_local = from_iso(it["due_at"]).astimezone(zone)
        changed_at = last_change.get(iid)
        if newest["date_from"] == due_local.date().isoformat():
            annotations.setdefault(iid, {}).setdefault("mail_confirms", []).append(newest["mail_id"])
            newest["merged_into_item"] = iid
            hidden_ids.add(id(newest))
        elif changed_at is None or (newest["_at"] or "") > changed_at:
            newest["conflict"] = True
            newest["moodle_due_local"] = due_local.isoformat(timespec="minutes")
            annotations.setdefault(iid, {}).setdefault("mail_conflicts", []).append(
                {"mail_id": newest["mail_id"], "mail_date": newest["date_from"]})
        else:
            newest["superseded_by_item"] = iid   # Moodle tarihi maildeki tarihten sonra değişti: Moodle esas
            hidden_ids.add(id(newest))

    # Moodle karşılığı olmayan, aynı konuyu anlatan maillerde en yenisi geçerli.
    loose = [v for v in views if "linked_item_id" not in v and v["kind"] in LINK_KINDS]
    loose.sort(key=lambda v: v["_at"] or "")
    for i, old in enumerate(loose):
        for newer in loose[i + 1:]:
            if newer["_course_id"] == old["_course_id"] and newer["mail_id"] != old["mail_id"] \
                    and len(old["_kw"] & newer["_kw"]) >= TOPIC_MIN_WORDS:
                old["superseded_by"] = newer["mail_id"]
                hidden_ids.add(id(old))
                break

    def clean(v: dict[str, Any]) -> dict[str, Any]:
        return {k: val for k, val in v.items() if not k.startswith("_")}

    in_window = [v for v in views if v["date_to"] >= start.isoformat() and v["date_from"] <= end.isoformat()]
    shown = [clean(v) for v in in_window if id(v) not in hidden_ids and v["date_to"] >= today.isoformat()]
    hidden = [clean(v) for v in in_window if id(v) in hidden_ids or v["date_to"] < today.isoformat()]
    return MailResolution(shown, hidden, annotations)


def mail_block(res: MailResolution, include_hidden: bool) -> dict[str, Any]:
    """Tool çıktısı için: görünür mail kayıtları + gizlenenlerin sayısı (istenirse kendileri)."""
    out: dict[str, Any] = {"hidden_mail_items": len(res.hidden)}
    if include_hidden:
        out["hidden_mail_item_list"] = res.hidden
    return out

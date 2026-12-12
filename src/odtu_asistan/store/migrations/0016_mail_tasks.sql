-- 0016: hoca maillerinden (AIRS/CLSMAIL) çıkarılan görevler ve iptaller (madde 15–16).
-- kind: task (ör. "bir sonraki derse laptop getir", ders içi ödev) | cancellation (ders/lab yapılmayacak).
-- scope: lecture | lab | all. date_from/date_to: yerel tarih (YYYY-MM-DD); göreli ifadeler ("next class",
-- "this week") mailin tarihine ve ders programına göre çözülür. text: mailden kısa alıntı (dış içerik).
-- mails.tasks_scanned: kurallar bu maile bakıldı mı (yeniden taramayı önler).

CREATE TABLE mail_tasks (
    id         INTEGER PRIMARY KEY,
    mail_id    INTEGER NOT NULL REFERENCES mails(id) ON DELETE CASCADE,
    course_id  INTEGER REFERENCES courses(id),
    kind       TEXT NOT NULL CHECK (kind IN ('task', 'cancellation')),
    scope      TEXT NOT NULL CHECK (scope IN ('lecture', 'lab', 'all')),
    date_from  TEXT NOT NULL,
    date_to    TEXT NOT NULL,
    relative   TEXT,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (mail_id, kind, scope, date_from)
);
CREATE INDEX mail_tasks_dates ON mail_tasks(date_to, date_from);

ALTER TABLE mails ADD COLUMN tasks_scanned INTEGER NOT NULL DEFAULT 0;

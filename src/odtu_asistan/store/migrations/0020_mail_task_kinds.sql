-- 0020 (madde 5): mail cümlesi türleri genişler: task | deadline_change ("extend the deadline to …") |
-- cancellation | exam_info. SQLite CHECK değiştirilemediği için tablo yeniden kurulur; satırlar aynen
-- kopyalanır. Mailler yeni kurallarla yeniden taransın diye tasks_scanned sıfırlanır: yeniden taranan
-- mailin eski satırları o tarama sırasında yenileriyle değiştirilir (taranma penceresi dışındakiler kalır).
-- Geri alma: migrations/down/0020.sql

CREATE TABLE mail_tasks_new (
    id         INTEGER PRIMARY KEY,
    mail_id    INTEGER NOT NULL REFERENCES mails(id) ON DELETE CASCADE,
    course_id  INTEGER REFERENCES courses(id),
    kind       TEXT NOT NULL CHECK (kind IN ('task', 'deadline_change', 'cancellation', 'exam_info')),
    scope      TEXT NOT NULL CHECK (scope IN ('lecture', 'lab', 'all')),
    date_from  TEXT NOT NULL,
    date_to    TEXT NOT NULL,
    relative   TEXT,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (mail_id, kind, scope, date_from)
);
INSERT INTO mail_tasks_new SELECT id, mail_id, course_id, kind, scope, date_from, date_to, relative, text, created_at
    FROM mail_tasks;
DROP TABLE mail_tasks;
ALTER TABLE mail_tasks_new RENAME TO mail_tasks;
CREATE INDEX mail_tasks_dates ON mail_tasks(date_to, date_from);

UPDATE mails SET tasks_scanned = 0;

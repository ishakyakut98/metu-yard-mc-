CREATE TABLE mail_tasks_old (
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
INSERT OR IGNORE INTO mail_tasks_old SELECT id, mail_id, course_id,
    CASE WHEN kind = 'cancellation' THEN 'cancellation' ELSE 'task' END, scope, date_from, date_to, relative, text,
    created_at FROM mail_tasks;
DROP TABLE mail_tasks;
ALTER TABLE mail_tasks_old RENAME TO mail_tasks;
CREATE INDEX mail_tasks_dates ON mail_tasks(date_to, date_from);

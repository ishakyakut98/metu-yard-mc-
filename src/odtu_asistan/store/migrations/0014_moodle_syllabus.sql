-- 0014: Moodle syllabus'ı sync'te ayrıştırılır ve saklanır (kurallar ve ağırlıklar için asıl kaynak).
-- rules: services/syllabus_rules.RuleSet JSON'u. fingerprint dosyanınkidir (file_texts), text_hash
-- çıkarılan metnin; ikisi de değişmediyse dosya yeniden ayrıştırılmaz. Dosya değişince changes'e
-- 'syllabus_changed' yazılır (CHECK değiştiği için changes yeniden kurulur).

CREATE TABLE moodle_syllabus (
    course_id    INTEGER PRIMARY KEY REFERENCES courses(id) ON DELETE CASCADE,
    item_id      INTEGER REFERENCES items(id) ON DELETE SET NULL,
    file_name    TEXT,
    fingerprint  TEXT,
    text_hash    TEXT,
    status       TEXT NOT NULL CHECK (status IN ('ok', 'empty', 'unreadable')),
    method       TEXT CHECK (method IN ('kural', 'model')),
    rules        TEXT,
    note         TEXT,
    parsed_at    TEXT NOT NULL
);

CREATE TABLE changes_new (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    source       TEXT NOT NULL,
    entity       TEXT NOT NULL CHECK (entity IN ('item', 'grade', 'attendance', 'letter', 'semester')),
    entity_id    INTEGER NOT NULL,
    course_id    INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('new', 'due_changed', 'updated', 'restored', 'removed',
                                               'grade_posted', 'grade_changed', 'absence_added',
                                               'letter_posted', 'gpa_posted', 'mentions_me',
                                               'syllabus_changed')),
    old          TEXT,
    new          TEXT,
    seen_at      TEXT,
    notified_at  TEXT
);
INSERT INTO changes_new SELECT id, at, source, entity, entity_id, course_id, kind, old, new, seen_at, notified_at
    FROM changes;
DROP TABLE changes;
ALTER TABLE changes_new RENAME TO changes;
CREATE INDEX changes_at ON changes(at);
CREATE INDEX changes_seen ON changes(seen_at);
CREATE INDEX changes_entity ON changes(entity, entity_id);

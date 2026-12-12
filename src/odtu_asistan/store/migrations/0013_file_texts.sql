-- 0013: Moodle dosya içerikleri aranabilir olsun (oturma planı gibi bilgi dosyanın içindedir).
-- Sync küçük dosyaları indirip metne çevirir; dosya diske kalıcı yazılmaz, yalnızca metin tutulur.
-- fingerprint değişmedikçe dosya yeniden indirilmez. changes'e 'mentions_me' eklenir:
-- yeni gelen metinde öğrencinin numarası/adı geçti (CHECK değişmediği için tablo yeniden kurulur).

CREATE TABLE file_texts (
    item_id       INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    fingerprint   TEXT NOT NULL,             -- "<filesize>:<timemodified>" (core_course_get_contents)
    status        TEXT NOT NULL CHECK (status IN ('ok', 'no_text', 'unsupported', 'too_large', 'error')),
    text          TEXT,                      -- normalize edilmiş metin (dış içerik)
    folded        TEXT,                      -- fold(text): arama için
    extracted_at  TEXT NOT NULL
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
                                               'letter_posted', 'gpa_posted', 'mentions_me')),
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

-- 0004: değişiklik yakalama (M2). Store'un yazma yolları (upsert_item, mark_removed,
-- upsert_grade, ...) baseline olmayan her anlamlı farkı buraya bir satır olarak yazar.
-- old/new JSON'dur ve yalnızca değişen alanları taşır (gizli bilgi yok; metinler güvenilmez).

CREATE TABLE changes (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,           -- sync anı (UTC)
    source       TEXT NOT NULL,           -- moodle | stars
    entity       TEXT NOT NULL CHECK (entity IN ('item', 'grade', 'attendance')),
    entity_id    INTEGER NOT NULL,        -- items.id / grades.id / attendance.id
    course_id    INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('new', 'due_changed', 'updated', 'restored', 'removed',
                                               'grade_posted', 'grade_changed', 'absence_added')),
    old          TEXT,                    -- JSON
    new          TEXT,                    -- JSON
    seen_at      TEXT,                    -- kullanıcı terminalde gördü (brief / changes)
    notified_at  TEXT                     -- macOS bildirimi gönderildi
);
CREATE INDEX changes_at ON changes(at);
CREATE INDEX changes_seen ON changes(seen_at);
CREATE INDEX changes_entity ON changes(entity, entity_id);

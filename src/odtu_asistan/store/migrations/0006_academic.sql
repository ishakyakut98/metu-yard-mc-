-- 0006: STARS akademik durum (M2 revizyonu): CGPA/standing, dönem GPA'ları, harf notları.
-- Kaynak: /srs/ajax/userInfo.php ("Academic Status") ve /srs/ajax/transcript.php.
-- changes tablosunun CHECK kısıtları SQLite'ta değiştirilemediği için tablo yeniden kurulur.

CREATE TABLE academic_status (
    source                 TEXT PRIMARY KEY,   -- stars
    cgpa_text              TEXT,               -- "3.21" (STARS'ın gösterdiği gibi)
    cgpa                   REAL,
    standing               TEXT,               -- SATISFACTORY, HONOUR, ...
    class_year             TEXT,               -- "3"
    curriculum_semester    INTEGER,
    registration_semester  INTEGER,
    fetched_at             TEXT NOT NULL
);

CREATE TABLE semester_records (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL,
    semester       TEXT NOT NULL,             -- "2025-2026 Spring"
    ord            INTEGER NOT NULL,          -- transkriptteki sıra, 0 = en yeni
    gpa_text       TEXT,
    gpa            REAL,
    cumgpa_text    TEXT,
    cumgpa         REAL,
    standing       TEXT,
    credits        REAL,
    points         REAL,
    total_credits  REAL,
    total_points   REAL,
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    UNIQUE (source, semester)
);

CREATE TABLE letter_grades (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    external_id  TEXT NOT NULL,                -- "<dönem>:<ders kodu>"
    semester     TEXT NOT NULL,
    course_id    INTEGER REFERENCES courses(id) ON DELETE SET NULL,  -- yalnızca bilinen derslerde
    code         TEXT NOT NULL,
    name         TEXT NOT NULL,
    letter       TEXT,                         -- dönem sürüyorsa NULL
    credits      REAL,
    points       REAL,
    repeating    TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    removed_at   TEXT,
    UNIQUE (source, external_id)
);
CREATE INDEX letter_grades_semester ON letter_grades(semester);

CREATE TABLE changes_new (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    source       TEXT NOT NULL,
    entity       TEXT NOT NULL CHECK (entity IN ('item', 'grade', 'attendance', 'letter', 'semester')),
    entity_id    INTEGER NOT NULL,
    course_id    INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('new', 'due_changed', 'updated', 'restored', 'removed',
                                               'grade_posted', 'grade_changed', 'absence_added',
                                               'letter_posted', 'gpa_posted')),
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

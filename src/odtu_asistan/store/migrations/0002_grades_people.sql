-- 0002: notlar, ders kadrosu, rol sayıları, öğrencinin kendi grupları (M1 Adım 3).
-- Öğrenci adı hiçbir tabloda tutulmaz; course_staff yalnızca öğretim rollerini alır.

CREATE TABLE grades (
    id               INTEGER PRIMARY KEY,
    source           TEXT NOT NULL,     -- "moodle"; M2'de "stars" da
    external_id      TEXT NOT NULL,     -- "gradeitem:<id>"
    course_id        INTEGER REFERENCES courses(id) ON DELETE CASCADE,
    title            TEXT NOT NULL,     -- güvenilmez dış içerik (hocanın verdiği ad)
    item_type        TEXT,              -- mod, manual, category, course
    module           TEXT,              -- assign, quiz, ... (item_type = mod ise)
    grade_raw        REAL,
    grade_text       TEXT,              -- Moodle'ın biçimlendirdiği not ("87,50", "-")
    range_text       TEXT,              -- "0–100"
    percentage_text  TEXT,
    weight_text      TEXT,
    feedback         TEXT,              -- güvenilmez dış içerik (düz metin)
    hidden           INTEGER NOT NULL DEFAULT 0,
    graded_at        TEXT,              -- Moodle'ın notlama zamanı
    grade_seen_at    TEXT,              -- notun öğrenciye görünür hale geldiği an (bkz. repo.upsert_grade)
    baseline         INTEGER NOT NULL DEFAULT 0,
    content_hash     TEXT NOT NULL,
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    removed_at       TEXT,
    UNIQUE (source, external_id)
);
CREATE INDEX grades_course ON grades(course_id);
CREATE INDEX grades_seen ON grades(grade_seen_at);

CREATE TABLE course_staff (
    id         INTEGER PRIMARY KEY,
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    source     TEXT NOT NULL,
    fullname   TEXT NOT NULL,
    role       TEXT NOT NULL,           -- kısa ad: editingteacher, teacher, ta_editing
    role_name  TEXT NOT NULL
);
CREATE INDEX course_staff_course ON course_staff(course_id);

CREATE TABLE course_role_counts (
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    source     TEXT NOT NULL,
    role       TEXT NOT NULL,
    count      INTEGER NOT NULL,
    PRIMARY KEY (course_id, source, role)
);

CREATE TABLE course_groups (
    id         INTEGER PRIMARY KEY,
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    source     TEXT NOT NULL,
    name       TEXT NOT NULL            -- güvenilmez dış içerik
);
CREATE INDEX course_groups_course ON course_groups(course_id);

-- Kadro/grup bilgisinin en son ne zaman tazelendiği (ders başına).
CREATE TABLE course_people_meta (
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (course_id, source)
);

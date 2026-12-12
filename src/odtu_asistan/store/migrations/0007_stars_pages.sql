-- 0007: STARS sayfa haritasındaki sayfalar (docs/STARS Sayfa Haritası - Agent Prompt.md).
-- Kaynaklar: ajax/courses.php (her sync), ajax/curriculum.php, ajax/infoCard.php,
-- /srs-v2/withdraw/course/ (günde bir), /syllabus/view/... (ders başına dönemde bir).
-- Metinler STARS'tan gelen dış içeriktir.

-- Dönemin ders listesinden (courses.php): kredi, ECTS, ders türü. Hoca ve dönem mevcut sütunlarda.
ALTER TABLE courses ADD COLUMN credits REAL;
ALTER TABLE courses ADD COLUMN ects REAL;
ALTER TABLE courses ADD COLUMN course_type TEXT;      -- Mandatory, General Elective, ...
ALTER TABLE courses ADD COLUMN withdrawn INTEGER NOT NULL DEFAULT 0;

-- Bilgi kartının akademik alanları + çekilme hakları + müfredat özeti. Kimlik/iletişim/aile
-- alanları hiç saklanmaz.
CREATE TABLE academic_profile (
    source               TEXT PRIMARY KEY,   -- stars
    advisor_name         TEXT,
    advisor_email        TEXT,
    nominal_credit_load  INTEGER,
    course_load_min      INTEGER,
    course_load_max      INTEGER,
    cohort               TEXT,
    agpa                 REAL,
    rank                 INTEGER,
    rank_of              INTEGER,
    scholarship          TEXT,
    withdraw_limit       INTEGER,
    withdraw_used        INTEGER,
    withdraw_remaining   INTEGER,
    withdraw_start       TEXT,               -- yerel "YYYY-MM-DDTHH:MM"
    withdraw_deadline    TEXT,
    curriculum_program   TEXT,
    curriculum_counts    TEXT                -- JSON: "Summary of Course Counts" etiket → sayı
);

-- Müfredat: her okumada baştan yazılır (durumlar dönem içinde değişir, geçmişi tutulmaz).
CREATE TABLE curriculum_items (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL,
    ord            INTEGER NOT NULL,          -- sayfadaki sıra
    year           INTEGER,
    term           TEXT NOT NULL,             -- "Fall Semester"
    code           TEXT,                      -- seçmeli satırında NULL
    name           TEXT NOT NULL,             -- ders adı ya da "Mathematics Elective"
    status         TEXT NOT NULL,             -- Successful, Not graded, Not taken
    grade          TEXT,
    credits        REAL,
    semester       TEXT,
    taken_instead  TEXT,                      -- seçmeliyi karşılayan ders
    attempts       TEXT                       -- JSON: önceki denemeler [{grade, credits, semester}]
);
CREATE INDEX curriculum_items_source ON curriculum_items(source, ord);

CREATE TABLE elective_sets (
    source    TEXT NOT NULL,
    name      TEXT NOT NULL,                  -- "Mathematics Elective"
    required  INTEGER,
    set_code  TEXT,                           -- "CTIS_F_MATH"
    PRIMARY KEY (source, name)
);

-- Syllabus: ders başına (dönem değişince yeniden okunur).
CREATE TABLE syllabi (
    course_id          INTEGER PRIMARY KEY REFERENCES courses(id) ON DELETE CASCADE,
    source             TEXT NOT NULL,
    semester           TEXT,                  -- "2026-2027 Fall"
    section            INTEGER,
    coordinator        TEXT,
    instructors        TEXT,                  -- JSON listesi
    prerequisites      TEXT,
    final_requirement  TEXT,                  -- FZ kuralı
    weekly             TEXT,                  -- JSON listesi: haftalık konular
    fetched_at         TEXT NOT NULL
);

CREATE TABLE assessment_weights (
    course_id  INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    ord        INTEGER NOT NULL,
    type       TEXT NOT NULL,                 -- "Midterm:Essay/written"
    label      TEXT NOT NULL,
    count      INTEGER,
    weight     REAL,                          -- toplam katkı (puan)
    PRIMARY KEY (course_id, ord)
);

-- Seyrek okunan sayfaların son başarılı okunuşu (gereksiz istek atmamak için).
CREATE TABLE page_fetches (
    source      TEXT NOT NULL,
    page        TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (source, page)
);

-- 0005: STARS (M2 Adım 3). Sınavlar items'a (kind = 'exam') yazılır; derslik ve bitiş
-- zamanı için items'a iki sütun eklenir. Devamsızlık, STARS'ın verdiği devam oranı ve
-- haftalık program ayrı tablolarda. Metinler STARS'tan gelen dış içeriktir.

ALTER TABLE items ADD COLUMN location TEXT;   -- sınav derslikleri ("CE-104, CE-106")
ALTER TABLE items ADD COLUMN ends_at TEXT;    -- sınav için ayrılan bloğun bitişi (UTC)

CREATE TABLE attendance (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,           -- stars
    external_id  TEXT NOT NULL,           -- "<ders kodu>:<tarih>:<başlık>"
    course_id    INTEGER REFERENCES courses(id) ON DELETE CASCADE,
    title        TEXT NOT NULL,           -- "Week3-1"
    date         TEXT NOT NULL,           -- yerel tarih, YYYY-MM-DD
    attended     REAL,                    -- katıldığı saat
    hours        REAL,                    -- o oturumun saati
    content_hash TEXT NOT NULL,
    baseline     INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    removed_at   TEXT,
    UNIQUE (source, external_id)
);
CREATE INDEX attendance_course ON attendance(course_id, date);

-- STARS'ın kendi hesapladığı devam oranı (kod hesaplamaz, olduğu gibi tutulur).
CREATE TABLE attendance_summary (
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    ratio_text  TEXT,                     -- "57.14%"
    ratio       REAL,                     -- 57.14
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (course_id, source)
);

-- Haftalık program: her satır bir saat dilimi; her sync'te baştan yazılır.
CREATE TABLE schedule (
    id         INTEGER PRIMARY KEY,
    source     TEXT NOT NULL,
    course_id  INTEGER REFERENCES courses(id) ON DELETE CASCADE,
    weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),   -- 0 = Pazartesi
    start      TEXT NOT NULL,             -- "08:30" yerel
    "end"      TEXT NOT NULL,             -- "09:20" yerel
    room       TEXT,
    kind       TEXT,                      -- "Face-to-face Lecture", "Face-to-face Lab/Studio", ...
    spare      INTEGER NOT NULL DEFAULT 0,  -- "(Spare Hour)"
    section    TEXT
);
CREATE INDEX schedule_day ON schedule(weekday, start);

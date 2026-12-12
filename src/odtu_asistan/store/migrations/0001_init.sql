-- 0001: M1 çekirdek tabloları. Zamanlar UTC ISO-8601 (ör. 2026-11-10T09:30:00Z).

CREATE TABLE courses (
    id          INTEGER PRIMARY KEY,
    code        TEXT,                 -- "CTIS 365"; regex'le bulunamazsa NULL (eşleştirme M4)
    section     TEXT,
    name        TEXT NOT NULL,
    instructor  TEXT,
    semester    TEXT
);
CREATE INDEX courses_code ON courses(code);

CREATE TABLE course_aliases (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL,     -- "moodle", ileride "stars"
    external_id    TEXT NOT NULL,     -- kaynaktaki ders kimliği
    external_name  TEXT NOT NULL,     -- "CTIS 365 (All Sections)"
    course_id      INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    UNIQUE (source, external_id)
);

CREATE TABLE items (
    id                 INTEGER PRIMARY KEY,
    source             TEXT NOT NULL,
    external_id        TEXT NOT NULL,
    kind               TEXT NOT NULL CHECK (kind IN ('assignment', 'quiz', 'exam', 'announcement', 'resource')),
    module             TEXT,          -- resource için: file, folder, url, page, forum, ...
    course_id          INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    parent_id          INTEGER REFERENCES items(id) ON DELETE SET NULL,  -- klasör içi dosya → klasör
    title              TEXT NOT NULL,
    due_at             TEXT,
    opens_at           TEXT,
    body               TEXT,          -- güvenilmez dış içerik (düz metin)
    url                TEXT,
    status             TEXT,          -- ödev teslim durumu vb.
    content_hash       TEXT NOT NULL,
    source_created_at  TEXT,          -- kaynağın verdiği oluşturma zamanı; yoksa NULL
    first_seen         TEXT NOT NULL,
    last_seen          TEXT NOT NULL,
    removed_at         TEXT,
    baseline           INTEGER NOT NULL DEFAULT 0,  -- ilk kez bir baseline sync'inde görüldü
    UNIQUE (source, external_id)
);
CREATE INDEX items_course ON items(course_id);
CREATE INDEX items_due ON items(due_at);
CREATE INDEX items_first_seen ON items(first_seen);

CREATE TABLE sync_runs (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    ok           INTEGER,             -- 1 tam başarılı, 0 kısmi/başarısız, NULL sürüyor
    baseline     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,                -- yalnızca hata kodları; gizli bilgi yok
    counts       TEXT,                -- JSON
    requests     INTEGER
);
CREATE INDEX sync_runs_source ON sync_runs(source, started_at);

CREATE TABLE traces (
    id             INTEGER PRIMARY KEY,
    run_id         TEXT NOT NULL,
    step           INTEGER NOT NULL,
    role           TEXT NOT NULL,
    tool           TEXT,
    args           TEXT,
    result_digest  TEXT,
    tokens         INTEGER,
    ms             INTEGER,
    at             TEXT NOT NULL
);
CREATE INDEX traces_run ON traces(run_id, step);

-- Gizli olmayan küçük durum bilgileri (ör. moodle userid önbelleği).
CREATE TABLE meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

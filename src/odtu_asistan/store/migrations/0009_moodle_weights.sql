-- 0009: Moodle'daki syllabus dosyasından (ya da elle) alınan not ağırlıkları.
-- Bir derste satır varsa `odtu grade` STARS'ın assessment_weights'i yerine bunu kullanır.
-- method: "model" (seçili model okudu), "kural" (kurallı ayrıştırıcı), "elle" (--weight).
CREATE TABLE moodle_weights (
    course_id    INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    ord          INTEGER NOT NULL,
    label        TEXT NOT NULL,                -- dış içerik (syllabus metninden)
    count        INTEGER NOT NULL DEFAULT 1,
    weight       REAL NOT NULL,
    method       TEXT NOT NULL CHECK (method IN ('model', 'kural', 'elle')),
    source_file  TEXT,                         -- Moodle'daki dosya adı
    saved_at     TEXT NOT NULL,
    PRIMARY KEY (course_id, ord)
);

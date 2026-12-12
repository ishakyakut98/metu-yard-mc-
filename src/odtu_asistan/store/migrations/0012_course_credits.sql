-- Müfredatta henüz alınmamış derslerin kredileri (curriculum.php bunları boş gösterir).
-- key: ders kodu ("CTIS 411", syllabus'tan) ya da seçmeli set kodu ("CTIS_F_RE", set sayfasından).
-- Setteki dersler farklı kredideyse credits en sık görülen değerdir, uniform = 0.
CREATE TABLE course_credits (
    source      TEXT NOT NULL,
    key         TEXT NOT NULL,
    credits     REAL,                      -- NULL: bulunamadı (30 gün sonra yeniden denenir)
    uniform     INTEGER NOT NULL DEFAULT 1,
    origin      TEXT NOT NULL,             -- 'syllabus:20252' ya da 'elective_set'
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (source, key)
);

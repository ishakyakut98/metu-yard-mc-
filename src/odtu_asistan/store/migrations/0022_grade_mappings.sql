-- 0022 (madde 9): elle not eşleştirmesi. Bir not kalemi (kaynak + dış kimlik; sync'ten sonra da aynı) bir
-- syllabus bileşenine bağlanır; `fraction` kalemin bileşendeki payı (NULL = 1/adet). Sezgisel eşleştirmenin
-- önüne geçer. Bileşen etiketi değişirse (syllabus yeniden okundu) kayıt yok sayılır ve uyarı verilir.
-- Geri alma: migrations/down/0022.sql

CREATE TABLE grade_mappings (
    course_id          INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    grade_source       TEXT NOT NULL,
    grade_external_id  TEXT NOT NULL,
    component_ord      INTEGER NOT NULL,
    component_label    TEXT NOT NULL,
    fraction           REAL CHECK (fraction IS NULL OR (fraction > 0 AND fraction <= 1)),
    set_at             TEXT NOT NULL,
    PRIMARY KEY (course_id, grade_source, grade_external_id)
);

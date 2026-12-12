-- 0008: `odtu grade DERS --set N=PUAN` ile elle girilen notlar (M4'ün ilk parçası).
-- Bileşen, assessment_weights'teki sırayla (ord) anılır; puan yüzde (0–100).
-- Syllabus yeniden okunup sıra değişirse eski kayıt yanlış bileşene düşmesin diye etiket de saklanır.
CREATE TABLE manual_scores (
    course_id      INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    component_ord  INTEGER NOT NULL,
    label          TEXT NOT NULL,
    score          REAL NOT NULL CHECK (score >= 0 AND score <= 100),
    set_at         TEXT NOT NULL,
    PRIMARY KEY (course_id, component_ord)
);

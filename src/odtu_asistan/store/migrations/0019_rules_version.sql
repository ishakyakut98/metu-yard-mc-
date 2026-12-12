-- 0019 (madde 4): Moodle syllabus kurallarının hangi ayrıştırıcı sürümüyle çıkarıldığı. Sürüm
-- (syllabus_rules.RULES_VERSION) artınca dosya değişmemiş olsa da bir sonraki sync'te yeniden ayrıştırılır;
-- FZ koşul ağacı ve puan kuralı ölçüsü böylece mevcut kayıtlara da gelir. Mevcut satırlar 0 (eski) sayılır.
-- Geri alma: migrations/down/0019.sql

ALTER TABLE moodle_syllabus ADD COLUMN rules_version INTEGER NOT NULL DEFAULT 0;

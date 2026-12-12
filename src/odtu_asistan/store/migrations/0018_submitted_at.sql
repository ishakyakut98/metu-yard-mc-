-- 0018 (madde 2): ödevin Moodle'daki teslim zamanı (mod_assign_get_submission_status →
-- lastattempt.submission.timemodified). Geç teslim (`submitted_late`) bunun son tarihle karşılaştırılmasıdır.
-- NULL: bilinmiyor (henüz sync edilmedi ya da teslim yok). Bir sonraki Moodle sync'te dolar.
-- Geri alma: migrations/down/0018.sql

ALTER TABLE items ADD COLUMN submitted_at TEXT;

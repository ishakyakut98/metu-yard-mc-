-- 0026: hoca mailindeki son tarihin saati ("by noon", "till midnight", "23:59", "5 pm"). NULL = mailde saat yok.
-- Saat yerel HH:MM; "midnight" o günün sonu sayılır (23:59). Mailler yeni kurallarla (teslim/yükle … by,
-- "initially the 9th" gibi eski tarihlerin ayıklanması) yeniden taranır.
-- Geri alma: migrations/down/0026.sql

ALTER TABLE mail_tasks ADD COLUMN due_time TEXT;
UPDATE mails SET tasks_scanned = 0;

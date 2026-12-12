-- 0017 (madde 1): STARS'ta başka adla duran Moodle notunun değişiklik olayı yinelenen olarak işaretlenir.
-- duplicate_of: aynı notu gösteren Moodle not kaleminin grades.id'si. İşaretli olay "önemli" sayılmaz.
-- Mevcut olaylar bir sonraki sync'te (Moodle ya da STARS) yeniden değerlendirilir.
-- Geri alma: migrations/down/0017.sql

ALTER TABLE changes ADD COLUMN duplicate_of INTEGER;

-- 0025 (madde 18): ders bölüm başlıkları ("14 September - 20 September") "yeni eklenen" sayılmaz. Bölümler ilk
-- senkronize edildikleri sync'te baseline'sız yazılmıştı; o kayıtlar baseline sayılır. Eski değerler geri alma
-- için items_baseline_0025'te saklanır.
-- Geri alma: migrations/down/0025.sql

CREATE TABLE items_baseline_0025 (id INTEGER PRIMARY KEY, baseline INTEGER NOT NULL);
INSERT INTO items_baseline_0025 SELECT id, baseline FROM items WHERE module = 'section' AND baseline = 0;
UPDATE items SET baseline = 1 WHERE module = 'section' AND baseline = 0;

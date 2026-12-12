-- 0015: mail süzmede "yapılacak iş" bayrağı ve taslakların sunucudaki Drafts klasörüne yazılması.
-- action_needed: kişiye özel, yapılması gereken iş (borç, bekleyen başvuru, ödeme/son tarih).
-- Kuralla süzülmüş mailler yeni kurallarla yeniden süzülsün diye sıfırlanır (model kararları kalır);
-- ders eşlemesi de kurallar konudan/gövdeden yeniden bulsun diye boşaltılır (ör. CTIS310 → CTIS 290 hatası).
-- drafts.server_status: NULL (sunucuya yazılması istenmedi) | pending | saved | error.

ALTER TABLE mails ADD COLUMN action_needed INTEGER NOT NULL DEFAULT 0;
UPDATE mails SET category = NULL, importance = NULL, needs_reply = NULL, triage_reason = NULL, course_id = NULL
    WHERE triage_reason LIKE 'kural:%';

ALTER TABLE drafts ADD COLUMN server_status TEXT CHECK (server_status IN ('pending', 'saved', 'error'));
ALTER TABLE drafts ADD COLUMN server_at TEXT;
ALTER TABLE drafts ADD COLUMN server_error TEXT;

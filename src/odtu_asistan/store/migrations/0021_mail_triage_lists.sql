-- 0021 (madde 7): toplu liste başlıkları ve kural güveni.
-- list_id / list_unsubscribe: mailin List-Id ve List-Unsubscribe başlıkları (toplu gönderim işareti).
-- triage_confidence: high | medium | low; düşük güvenli kural kararları ([mail] model_triage açıksa) modele gider.
-- Kuralla süzülmüş mailler yeni kural sırasıyla (toplu liste kişiye özel işten önce) yeniden süzülsün diye
-- sıfırlanır; model kararları ve ders eşlemesi kalır. Eski mailler başlıksızdır; gönderen kalıbı yine işler.
-- Geri alma: migrations/down/0021.sql

ALTER TABLE mails ADD COLUMN list_id TEXT;
ALTER TABLE mails ADD COLUMN list_unsubscribe TEXT;
ALTER TABLE mails ADD COLUMN triage_confidence TEXT CHECK (triage_confidence IN ('high', 'medium', 'low'));
UPDATE mails SET category = NULL, importance = NULL, needs_reply = NULL, triage_reason = NULL, action_needed = 0
    WHERE triage_reason LIKE 'kural:%';

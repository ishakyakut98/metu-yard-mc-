-- 0011: mail taslakları (M3, services/drafts.py). Taslak yalnızca lokal kayıttır: hiçbir şey gönderilmez.
-- Yanıt adresi ve konu yanıtlanan mailden kodla çıkar; gövdeyi model (ajan, MCP istemcisi ya da
-- `odtu draft`) yazar. Kullanıcı kopyalayıp kendi mail istemcisinden gönderir.
CREATE TABLE drafts (
    id           INTEGER PRIMARY KEY,
    mail_id      INTEGER REFERENCES mails(id) ON DELETE SET NULL,
    course_id    INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    to_addr      TEXT,
    subject      TEXT NOT NULL,
    in_reply_to  TEXT,                 -- yanıtlanan mailin Message-ID'si
    intent       TEXT NOT NULL,        -- kullanıcının istediği (ne yazılsın)
    body         TEXT NOT NULL,
    author       TEXT NOT NULL,        -- 'ajan' | 'mcp' | 'model'
    created_at   TEXT NOT NULL
);
CREATE INDEX drafts_mail ON drafts(mail_id);

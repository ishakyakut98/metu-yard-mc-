-- 0010: okul mailleri (M3, connectors/mail.py). IMAP salt okunur; sunucuda hiçbir şey değişmez.
-- (folder, uidvalidity, uid) bir mesajın IMAP kimliği; UIDVALIDITY değişirse UID'ler yeniden sayılır.
-- from/to/subject/body dış içeriktir (kural 4): tool'lar bunları `untrusted_*` alanlarında döner.
-- Süzme alanları (category, importance, needs_reply, triage_reason) sonraki adım (triage) için boş.
CREATE TABLE mails (
    id             INTEGER PRIMARY KEY,
    folder         TEXT NOT NULL DEFAULT 'INBOX',
    uidvalidity    INTEGER NOT NULL,
    uid            INTEGER NOT NULL,
    message_id     TEXT,
    from_addr      TEXT,                 -- "Ad <adres>" olduğu gibi (çözülmüş)
    to_addr        TEXT,
    cc_addr        TEXT,
    subject        TEXT,
    date           TEXT,                 -- UTC ISO (Date başlığı, yoksa INTERNALDATE)
    body_text      TEXT,                 -- düz metin, HTML ayıklanmış, boyutu sınırlı
    body_truncated INTEGER NOT NULL DEFAULT 0,
    attachments    TEXT,                 -- JSON: ek adları (ekler indirilmez)
    course_id      INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    category       TEXT,
    importance     TEXT,
    needs_reply    INTEGER,
    triage_reason  TEXT,
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    UNIQUE (folder, uidvalidity, uid)
);
CREATE INDEX mails_date ON mails(date);
CREATE INDEX mails_course ON mails(course_id);
CREATE INDEX mails_message_id ON mails(message_id);

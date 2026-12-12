-- 0023 (madde 12): lokal arama indeksi (FTS5; porter kökü + önek sorgusu). Türetilmiş veridir: metinler
-- Python'da katlanıp (text.fold) yazılır; içerik imzası değişince store/search.py baştan kurar. kind: mail | item,
-- ref: mails.id / items.id. Kaynak tablolara dokunulmaz.
-- Geri alma: migrations/down/0023.sql

CREATE VIRTUAL TABLE search_fts USING fts5(kind UNINDEXED, ref UNINDEXED, title, body,
                                           tokenize = 'porter unicode61 remove_diacritics 2');

-- 0024 (madde 15): dosya metninin nasıl çıkarıldığı. NULL = metin katmanından (eski kayıtlar dahil);
-- 'ocr' = taranmış PDF'den OCR ile okundu; 'ocr_empty' = OCR denendi, metin çıkmadı (yeniden denenmez).
-- OCR isteğe bağlı ektir (odtu-asistan[ocr] + Tesseract); kuruluysa 'no_text' PDF'ler bir sonraki
-- sync'te OCR ile yeniden okunur.
-- Geri alma: migrations/down/0024.sql

ALTER TABLE file_texts ADD COLUMN method TEXT CHECK (method IS NULL OR method IN ('ocr', 'ocr_empty'));

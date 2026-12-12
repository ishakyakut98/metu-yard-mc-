# Değişiklikler

## 0.1.0-odtu — 2026-12-12 (ODTÜ sürümü)

- Bilkent Asistan'dan ODTÜ'ye uyarlandı: paket `odtu_asistan`, komut `odtu`, uygulama "ODTÜ Asistan".
- SAIS (student.metu.edu.tr) okuyucusu: CGPA, dönemler, harf notları, yandal transkripti, sıralama,
  program, final takvimi, müfredat. `odtu sais login | import | status | sync | logout`.
- ODTÜ not sistemi (AA–FF), onur/yüksek onur eşikleri, yandal ortalaması.
- ODTÜClass adresi dönemden otomatik; ODTÜ IMAP (imap.metu.edu.tr, kullanıcı adı e123456).
- STARS oturumu, otomatik giriş ve 2FA kod okuma kaldırıldı.
- Release iş akışı: Windows .exe/.msi ve macOS .dmg; PyPI yayını kaldırıldı.

## Bilkent Asistan geçmişi

## 0.1.0 — 2026-12-12 (ilk yayın)

### Düzeltme
- STARS'ta boş devam hücresi ("/ 2": yoklama işlenmemiş ya da ders yapılmamış) artık kaçırılmış
  sayılmaz. `get_attendance` limit satırlarında `unrecorded_sessions` / `unrecorded_hours`, ders
  özetinde `ratio_recorded` (yalnızca işlenmiş oturumlardan oran) ve `unrecorded_note`.
- Hoca mailindeki son tarih kaçmıyor: "upload/submit … by" (edilgen "should be submitted … by" dahil) ve
  "teslim … kadar" görev sayılır; "which was initially the 9th" gibi eski tarih yeni tarih sanılmaz; saat
  `due_time` olarak saklanır ("by noon" 12:00, "midnight" 23:59, "5 pm"). Migration 0026, mailler yeniden taranır.
- Mail ile Moodle tarihi farklıysa Moodle ancak son tarihi mailden sonra gerçekten değiştiyse (kayıtlı
  `due_changed`) esas alınır; sync'in kaydı ilk görme zamanı artık ölçüt değil (çelişki sessizce gizleniyordu).

### 28 Kasım test bulguları (madde 1–18)

MCP tool'larının gerçek veriyle 28 Kasım testinde bulunan 18 sorun düzeltildi. Düzeltmeler ortak servis
katmanında olduğu için CLI (`week`, `brief`, `grade`, `course` …) da aynı sonucu verir. MCP alan adları
değişmedi; yeni alanlar eklendi, kaldırılacaklar "DEPRECATED" diye işaretlendi. Moodle, STARS ya da mail'e
yeni yazma çağrısı yok; Moodle fonksiyon izin listesi ve STARS giriş akışı aynı.

### Yanlış bilgi (P0)
- **#1** STARS notu Moodle'daki aynı kalemle eşleşince (tür/numara, geri bildirim metni, aralık, değer;
  puanlı eşleşme) ikinci kez sayılmaz: `stars_shadowed_items` (shadowed_by, match_score, match_reasons),
  kararsız eşleşmeler `match_suggestions`'ta. Eşleşen STARS not olayları `duplicate_of` ile önemsiz.
- **#2** Teslim edilmiş ödev hiçbir yerde "süresi geçmiş" görünmez; `submitted_at` ve `submitted_late`.
- **#3** Yoklama kaydı olmayan ders/kapsam `status: "unknown"` (eskiden `ok`), `has_unknown_scopes`, `reason`.
- **#4** Syllabus'taki FZ kuralı VE/VEYA koşul ağacı olarak tutulur (`fz.condition`, De Morgan ile
  başarısızlık tarafı; belirsizse `op: "unknown"` ve uyarı). Puan kuralı `measure` (toplam/ortalama).
- **#5** Hoca maillerindeki tarihler Moodle kalemine bağlanır: aynı tarih → `mail_confirms`, farklı tarih →
  `conflict: true`; yeni mail eskisini geçersiz kılar (`superseded_by`, `hidden_mail_items`,
  `include_hidden`). Mail türleri: görev, son tarih değişikliği, iptal, sınav bilgisi.
- **#6** `course_total_check` yalnızca Moodle kaynaklı bileşenleri karşılaştırır; ağırlık farkı
  `weighting_differs`, boş not defterinde `null` ve `course_total_check_reason`.

### Gürültü ve güven (P1)
- **#7** Toplu liste maili (List-Id / List-Unsubscribe) kişisel iş kuralından önce ayrılır; sistem
  gönderenleri (STS, BILDORM, STARS) kişisel iş; `needs_reply` yalnızca doğrudan ve soru soran mailde;
  her kural sonucunda `confidence`. Model ile süzme `[mail] model_triage = true` ile açılır (varsayılan kapalı).
- **#8** 30 dakikadan az öne çekilen ya da 24 saatten az kayan son tarih kaydedilir ama önemli sayılmaz
  (yerel 00:00 bir önceki günün 23:59'u sayılır).
- **#9** Not eşleştirmesi syllabus'taki haftalık konuları ve ödev açıklamalarını da kullanır;
  `match_confidence` / `match_reason`, "A + B" bileşenlerde kısmi doldurma, `unmatched_items`. Elle eşleme:
  `bilkent grade DERS --map N=ID[:ORAN]` / `--unmap ID`, MCP `set_grade_mapping` (onaylı yazma; sync'ten
  sonra da kalır).
- **#10** Syllabus'taki harf notu tablosu okunur (`letter_scale`, `boundary_rule`); `targets` harf alır
  (`["B", "A-"]`), varsayılan hedefler tablo varsa harf alt sınırları.
- **#11** a) devamsızlık `limit` ile bağlayıcı `limits[]` satırı aynı değer (tek ondalık; `limit`
  DEPRECATED). b) müfredat ve not ortalaması tahmini aynı kredi kaynağını kullanır (`credits_source`).
  c) ders özetinde dersin mail kalemleri. d) her notta sayısal `grade_value`, `range_min`, `range_max`.
  e) STARS hemen ardından çalışıyorsa "stars sync çalıştırın" ipucu çıkmaz; giriş metni ayardan gelir.

### Ürünleşme (P2)
- **#12** Lokal arama SQLite FTS5 ile: önek ve kök eşleşmesi ("cancel" → "cancelled", "iptal" → "iptali"),
  tam kelime önce, reklam mailleri sonda; aynı klasörde farklı uzantılı aynı dosya tek sonuç (`alternates`).
- **#13** `mark_changes_seen` tool'u (id listesi ya da `until`).
- **#14** `[mcp] verbosity = compact` (varsayılan): MCP yanıtları %42–53 küçük (get_week, list_changes,
  get_attendance, calc_needed_grade); karar alanlarına dokunulmaz. `full` eski biçim.
- **#15** `sync_status.file_index.unreadable_files` (ad, ders, neden); isteğe bağlı OCR:
  `pip install 'odtu-asistan[ocr]'` + Tesseract; `doctor` OCR durumunu gösterir.
- **#16** Metin kataloğu, `language = "tr" | "en"` (config.toml üst düzey) ve `[mcp] description_language`.
  Bugün kapsanan: `bilkent week` / `brief`, gün adları, süreler, bütün MCP tool açıklamaları. Diğer CLI
  komutları sonraki adımda.
- **#17** Program bloklarında saat saat `slots` ve STARS'ın "Spare Hour" işareti.
- **#18** Moodle bölüm başlıkları "derse eklenenler"de görünmez; bir modül türü bir derste ilk kez
  görüldüğünde "yeni" sayılmaz.

### Veritabanı
Migration 0017–0025 (yalnızca ekleme; her birinin `store/migrations/down/NNNN.sql` geri alma dosyası var,
`store.db.rollback(conn, to_version)`). Türetilmiş veri (mail görevleri, kural ile süzme, syllabus kuralları)
bir sonraki sync'te yeniden hesaplanır; kullanıcının girdiği veri silinmez.

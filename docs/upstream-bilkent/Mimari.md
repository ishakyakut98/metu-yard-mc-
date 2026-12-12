---
title: Bilkent Asistan - Mimari
status: taslak v1 (kod başlamadı)
updated: 2026-11-09
tags: [claude-context, proje, harness, mimari]
---
# Bilkent Asistan · Mimari

Kapsam, aşamalar ve M0 bulguları için: [[Bilkent Asistan]]. Bu not, coding agent'a verilecek teknik çerçevedir. Kemal'in onayladığı kararlar "karar", Claude'un seçtiği ama henüz konuşulmamış olanlar "öneri" diye işaretli.

## 1. Tek cümleyle
Öğrencinin bilgisayarında çalışan tek bir Python çekirdeği: connector'lar Moodle, STARS ve maili düz kodla okuyup SQLite'a yazar; servisler bu veriden değişiklik, özet ve not hesabı üretir; agent yalnızca bu lokal veri üzerinde tool'larla çalışır; CLI, MCP ve Tauri aynı çekirdeğin üç ayrı yüzüdür.

## 2. Katmanlar

```mermaid
flowchart TB
    subgraph Kaynaklar
        MO[Moodle REST API]
        ST[STARS web sayfalari]
        MA[Bilkent IMAP]
    end
    subgraph Connectorlar["Connector'lar - duz kod, model yok"]
        CM[moodle]
        CS[stars]
        CI[mail]
    end
    subgraph Cekirdek["Cekirdek"]
        DB[(SQLite)]
        CH[Degisiklik yakalama]
        SV[Servisler: ozet, mail suzme, not hesabi, taslak]
    end
    subgraph Harness
        TR[Tool registry - izin seviyeli]
        AG[Agent dongusu]
        LLM[Model istemcisi - OpenAI uyumlu]
    end
    subgraph Arayuzler
        CLI[CLI]
        MCP[MCP server]
        UI[Tauri + React]
    end
    KC[OS keychain]
    SCH[Zamanlayici - launchd]

    MO --> CM
    ST --> CS
    MA --> CI
    CM --> DB
    CS --> DB
    CI --> DB
    DB --> CH --> DB
    DB --> SV
    SV --> TR
    DB --> TR
    TR --> AG
    AG <--> LLM
    AG --> CLI
    AG --> UI
    TR --> MCP
    SV --> CLI
    KC -.-> CM
    KC -.-> CS
    KC -.-> CI
    SCH --> CM
    SCH --> CI
    SCH --> SV
```

Bağımlılık yönü tek: arayüz → harness → servis → store. Connector'lar yalnızca store'u bilir. Hiçbir alt katman üsttekini import etmez.

## 3. Mimari kurallar (ilkelerden türeyen, pazarlık dışı)
1. **Veri çekme modelin işi değildir.** Sync her zaman deterministik koddur; model kapalıyken de `sync`, `week`, `changes` çalışır.
2. **Model yalnızca lokal veriyi görür.** Agent tool'ları SQLite'ı okur; canlı kaynağa giden tool yoktur (detay gerekirse sync tetiklenir, sonuç yine depodan okunur).
   - **2a (tek istisna, Kemal'in onayı 2026-11-10):** `refresh_person` roster'daki tek bir kişinin profilini Moodle'dan canlı tazeler. Yalnızca `connectors/moodle_live.py`'deki `LIVE_FUNCTIONS` (`core_user_get_course_user_profiles`, `core_message_get_member_info`) çağrılır; model Moodle id'si veremez, yalnızca lokal kişi id'si verir; sonuç önce depoya yazılır, tool depodan okuyup döner; `ask` çalışması başına en çok 3 tazeleme.
   - **2a, dosyalar (Kemal'in onayı 2026-11-10):** `download_files` bir kaydın (dosya, klasör, klasördeki dosya, ödev ekleri) dosyalarını `webservice/pluginfile.php`'den `[files] download_dir`'e (varsayılan `~/Downloads/Bilkent/<ders>/`) indirir; dosya adresleri `core_course_get_contents` / `mod_assign_get_assignments` ile canlı alınır (ikisi de `LIVE_FUNCTIONS`'ta). Token yalnızca bu sitenin pluginfile adresine, POST gövdesinde gider; dosya adları temizlenir, indirme klasörünün dışına çıkamaz. Çalışma başına en çok 3 indirme çağrısı.
3. **Gizli bilgi modele ulaşmaz.** Şifre, token, doğrulama kodu ve iCal/oturum çerezleri hiçbir prompt'a, tool çıktısına ya da log'a girmez.
4. **Dış içerik güvenilmezdir.** Mail gövdesi, Moodle açıklaması ve duyurular modele "veri" olarak verilir. Bu içeriği okuyabilen bir agent döngüsünde WRITE yetkili tek tool `submit_assignment`'tır (Kemal'in kararı, 2026-11-10; önceki hali: hiç WRITE yok). Yalnızca onay sorulabilen etkileşimli terminalde modele gösterilir ve model yazmayı yürütemez: planı kod kurar, öğrenci tam planı (mutlak dosya yolu, boyut, SHA-256, ders, ödev, son tarih) görüp düz kodla onaylar, onaylayıcı yalnızca o plandaki isteklere izin verir.
5. **İzin seviyeleri:** READ (okur), DRAFT (lokal taslak üretir), WRITE (dış sistemi değiştirir; her çağrıda kullanıcı onayı). Tek WRITE tool: onaylı ödev teslimi (§4.2).
6. **Aritmetiği kod yapar.** Not hesabı, kalan süre, devamsızlık sayımı saf fonksiyondur; model sonucu anlatır, hesaplamaz.
7. **Her veri tazelik damgası taşır.** Her cevap ve özet, ilgili kaynağın en son ne zaman senkronize edildiğini bilir ve eskiyse söyler.

## 4. Bileşenler

### 4.1 Store (SQLite)
Tek dosya: `~/.bilkent-asistan/data.db`. ORM yok, stdlib `sqlite3`; şema sürümü `PRAGMA user_version` ile, migration'lar numaralı SQL dosyaları (öneri).

| Tablo | Ne tutar | Önemli alanlar |
|---|---|---|
| `courses` | Kanonik dersler | `code` (ör. "CTIS 365"), `section`, `name`, `instructor`, `semester` |
| `course_aliases` | Kaynaklardaki farklı adlar | `source`, `external_name` → `course_id` |
| `items` | Zamanı olan her şey | `source`, `external_id`, `kind` (assignment, quiz, exam, announcement, resource), `course_id`, `title`, `due_at`, `body`, `url`, `status`, `content_hash`, `first_seen`, `last_seen`, `removed_at` |
| `grades` | STARS notları | `course_id`, `title`, `type`, `date`, `grade`, `comment` |
| `attendance` | STARS devamsızlık | `course_id`, `title`, `date`, `status` |
| `schedule` | Haftalık program | `course_id`, `weekday`, `start`, `end`, `room` |
| `mails` | Okul mailleri (M3, migration 0010) | `folder`, `uidvalidity`, `uid`, `message_id`, `from_addr`, `to_addr`, `cc_addr`, `subject`, `date`, `body_text` (düz metin, en çok 20 000 karakter), `body_truncated`, `attachments` (yalnızca adlar), `course_id`, `first_seen`, `last_seen`; süzme için boş: `category`, `importance`, `needs_reply`, `triage_reason` |
| `grade_weights` | Elle girilen ağırlıklar | `course_id`, `component`, `weight` |
| `changes` | Yakalanan değişiklikler (M2, migration 0004) | `at`, `source`, `entity` (item, grade, attendance), `entity_id`, `course_id`, `kind` (new, due_changed, updated, restored, removed, grade_posted, grade_changed, absence_added), `old`, `new` (JSON, yalnızca değişen alanlar), `seen_at`, `notified_at` |
| `drafts` | Lokal taslaklar | `kind`, `to`, `subject`, `body`, `context_refs`, `created_at` |
| `people` | Derslerimin katılımcıları (Adım 4) | `external_id`, `fullname`, `email`, `city`, `description`, `customfields`, `lastaccess`; canlı tazelemede `online`, `timezone`, `profile_fetched_at` |
| `course_members` | Kişinin ortak dersteki rolü ve grupları | `course_id`, `person_id`, `kind` (kadro/öğrenci), `roles`, `groups`, `lastcourseaccess` |
| `person_courses` | Kişinin görünen diğer dersleri | `person_id`, `external_id`, `shortname`, `fullname` |
| `sync_runs` | Her sync'in kaydı | `source`, `started_at`, `finished_at`, `ok`, `error`, `counts` |
| `traces` | Agent adımları | `run_id`, `step`, `role`, `tool`, `args`, `result_digest`, `tokens`, `ms` |

Zamanlar UTC ISO-8601 saklanır, gösterimde `Europe/Istanbul`. Ders eşleştirme: Moodle "CTIS 365 (All Sections)" ve STARS "CTIS 365-1" aynı `courses` satırına `course_aliases` üzerinden bağlanır; ders kodu regex'i (`[A-Z]{2,5} \d{3}`) ilk eşleştirmeyi yapar, tutmayanlar kullanıcıya sorulur.

### 4.2 Connector'lar
Ortak arayüz:

```python
class Connector(Protocol):
    name: str
    def sync(self, ctx: SyncContext) -> SyncResult: ...   # idempotent, tam ya da artımlı
    def health(self, ctx: SyncContext) -> Health: ...     # kimlik geçerli mi, kaynak ayakta mı
```

`SyncContext` store, keychain erişimi, saat ve logger taşır. Connector model çağırmaz, bildirim göndermez, sadece normalize edilmiş kayıtları store'a verir. Her connector kayıtlı HTML/JSON fixture'larıyla test edilir (kişisel veri temizlenmiş).

**moodle** (arka planda çalışır)
- Taban adres `https://moodle.bilkent.edu.tr/current` (dönem değişse de aynı kalır).
- Kimlik: token. Bir kez `login/token.php` (service `moodle_mobile_app`) ile alınır; kullanıcı şifreyi terminalde girer, şifre saklanmaz, token keychain'e yazılır.
- Okuma: `webservice/rest/server.php` üzerinden `core_webservice_get_site_info` (izinli fonksiyon listesi), `core_enrol_get_users_courses`, `mod_assign_get_assignments`, `mod_assign_get_submission_status`, `core_course_get_contents`, `mod_forum_get_forums_by_courses`, `mod_forum_get_forum_discussions`, `core_calendar_get_action_events_by_timesort`.
- M1'in ilk işi: `get_site_info` ile bu fonksiyonların Bilkent'te gerçekten açık olduğunu doğrulamak. Açık olmayan için yedek: aynı bilgiyi veren başka fonksiyon ya da ders sayfası HTML'i.
- Üretilen kayıtlar: ödev (açıklama, tarih, teslim durumu), ders içeriğine eklenen dosya/klasör/bağlantı, duyuru.
- Onaylı ödev teslimi (2026-11-10, `connectors/moodle_submit.py`): plan (lokal dosya denetimi + ödev ayarları ve teslim durumu canlı) → öğrenci onayı (teslimde dosya varsa koru/değiştir seçimi öğrencinin) → `webservice/upload.php` (tek taslak alanı) → `mod_assign_save_submission` → durum yeniden okunup doğrulanır. Ödevde taslak açıksa `mod_assign_submit_for_grading` ayrı bir onayla. Hata olursa taslak `core_files_delete_draft_files` ile silinir. Süreli ödevler reddedilir (`mod_assign_start_submission` hiç çağrılmaz). Bilkent'te 5 ödevin hepsinde taslak kapalı: kaydetmek teslim etmektir, onay ekranı bunu söyler.

**stars** (oturum gerektirir)
- Giriş `signin.bilkent.edu.tr` (Keycloak) üzerinden. Elle giriş (varsayılan, `bilkent stars login`): Playwright kurulu Chrome'u (`[stars] browser_channel`, tarayıcı indirmesi yok) görünür ve boş bir profille açar, kullanıcı şifre ve kodu girer; araç hiçbir alana yazmaz. Pencere STARS'a her döndüğünde tek bir GET ile oturum doğrulanır; doğrulanınca oturum kaydedilir ve pencere kapanır (en çok 5 dk). Vazgeçilirse eski oturum dosyası değişmez.
- Oturum `~/.bilkent-asistan/stars/state.json` dosyasında, Playwright `storage_state` biçiminde tutulur (dizin 0700, dosya 0600). Kalıcı tarayıcı profili kullanılmaz: profil oturum çerezlerini tarayıcı kapanınca düşürür, `storage_state` düşürmez.
- Sayfa okumaları tarayıcısız, `httpx` ile ve bu çerezlerle yapılır (`connectors/stars_client.py`); yanıtların yenilediği çerezler dosyaya geri yazılır. İstemci yönlendirmeleri kendisi izler, yalnızca STARS ve SSO sunucusuna gider. SSO (Keycloak) oturumu hâlâ geçerliyse Keycloak yeni bir STARS oturumunu kendiliğinden verir; şifre ya da kod girilmez. Giriş sayfasına düşülürse `SessionExpired`.
- İzinli sayfalar tek kaynaktır: `STARS_READ_PATHS` (modül sabiti, testler monkeypatch eder). `bilkent doctor --stars` her birini bir kez okur ve yalnızca durum/boyut/başlık basar; `--save-raw DİZİN` ham HTML'i (kişisel veri) parser yazımı için verilen dizine yazar, ayrıca çerezsiz bir istekle giriş formunun HTML'ini alır (M2b alan adları için).
- Oturum ömrü (ölçüldü, 2026-11-11): 1 saatten kısa; `PHPSESSID` ve Keycloak çerezleri tarayıcı oturumu çerezleri, SSO oturumu da aynı sürede bitiyor. Oturum bitince `/srs/ajax/*.php` yönlendirmez, 200 ile "You are logged out from SRS" döner; istemci bunu da `SessionExpired` sayar.
- Arka plan okuması (Kemal'in kararı + ölçüm): yalnızca son girişten bu yana `[stars] session_minutes` (varsayılan 40) dakika geçmediyse, yalnızca GET. Geçtiyse STARS'a istek atılmaz. Oturumu canlı tutmak için düzenli istek atılmaz (STARS'ın zaman aşımını aşmak olur). Arka plan giriş yapmaz; otomatik giriş açıksa yalnızca sabah özeti işi günde bir dener.
- 2FA (Kemal, 2026-11-11; kaydedilen sayfa): şifreden sonra kod SMS'le gider. Kod sayfası "Enter the verification code sent to +90 *** with the reference code XXXXX" der; 5 tek haneli kutu (`input.bk-pin-input`, `#code-1`…`#code-5`), gizli `#code`, kutular dolunca etkinleşen `#kc-login` ve `#try-another-way` düğmesi vardır. Otomatik giriş "Try Another Way" → "Choose Verification Method" sayfasında `button.bk-auth-item` "Email" (SMS seçeneği "Text Message (SMS)") → e-posta kod sayfası (adres maskeli, "@" içerir) yolunu izler, SMS kodunu hiçbir zaman beklemez ya da girmez; kod sayfadaki referansla birebir eşleşen mailden alınır. Elle girişte SSO sayfalarının yapısı `stars/login-pages/`'a kaydedilir (input değerleri silinmiş, jetonlar maskeli; aynı yapıdaki SMS ve e-posta sayfaları metinden ayrılır). Üç sayfa da Kemal'in elle girişlerinde kaydedildi ve kurallar bu sayfalarla doğrulandı (2026-11-11); sayfa yapısı değişirse `EMAIL_SWITCH_READY = False` otomatik girişi tarayıcı açmadan kapatır.
- STARS'ta asıl bakılanlar: GPA, CGPA, devam, sınav tarihleri, haftalık program. STARS'ta ödev ya da teslim bilgisi yok.
- Otomatik giriş (opsiyonel, varsayılan kapalı; karar 2026-11-09; M2b, `connectors/stars_auto.py`): şifre keychain'den, kod Bilkent IMAP'ten. Bkz. 5.4.
- Sync'te her seferinde okunan sayfalar (8 GET; tam harita `docs/STARS Sayfa Haritası - Agent Prompt.md`; yapı 2026-11-11'de Kemal'in hesabıyla kaydedilen gerçek sayfalardan, `connectors/stars_parse.py`):
  - `/srs/ajax/courses.php`: dönemin ders listesi; kanonik ders adı, şube, hocalar, kredi, ECTS, ders türü, çekilinmiş mi. Syllabus linkleri buradan çıkar.
  - `/srs/ajax/userInfo.php`: STARS'ın sol panosu ("Academic Status"): CGPA, Standing, Class, müfredat/kayıt dönemi. Aynı panodaki telefon ve e-posta okunmaz.
  - `/srs/ajax/transcript.php`: dönem dönem dersler (harf notu, kredi, puan, tekrar), dönem GPA'sı, CUMGPA, Standing, kredi toplamları. İngilizce hazırlık tabloları atlanır.
  - `/srs-v2/exams/finals`: sınav tablosu (ders-şube, tür, ad, tarih + ayrılan blok, oturum türü, derslikler).
  - `/srs/ajax/exam/index.php`: sınav kartları; gerçek başlangıç saati (ör. blok 17:30, başlangıç 17:45), "Will be announced by the instructor" gibi derslik notu ve dersin tam adı. Tabloyla ders + ad + tarihle eşleştirilir.
  - `/srs/ajax/gradeAndAttend/grade.php`: ders başına not kayıtları (başlık, tür, tarih, `34,5 / 100`, yorum) ve h4 başlıklarından öğrencinin dönemdeki tüm dersleri (Moodle'da olmayanlar dahil).
  - `/srs/ajax/gradeAndAttend/attend.php`: ders başına devam kayıtları (`katılınan / saat`) ve STARS'ın kendi "Attendance Ratio"su.
  - `/srs-v2/schedule/index/weekly`: saat × gün program tablosu (ders-şube, derslik, tür, "(Spare Hour)").
  - `/srs/` yalnızca oturum denetimi için. Hiçbir form gönderilmez.
- Seyrek okunanlar (son başarılı okuma `page_fetches`'te): `/srs/ajax/curriculum.php` (müfredat: ders ders durum, seçmeli yuvaları, eski denemeler, kalan sayılar), `/srs/ajax/infoCard.php` (yalnızca akademik alanlar: danışman, ders yükü sınırları, cohort, AGPA, sıralama, burs; kimlik/aile/iletişim alanları modelde bile yok), `/srs-v2/withdraw/course/` (çekilme hakkı ve dönemi) 20 saatte bir; `/syllabus/view/{DEPT}/{NO}/{YYYYT}?section=N` her ders için dönemde bir (çekilinen dersler atlanır). Syllabus okunamazsa sync bozulmaz, yalnızca log'a yazılır ve sonraki sync'te yeniden denenir. Parametreli sayfalar `STARS_READ_TEMPLATES`'teki desenlerle doğrulanır.
- Bilinçli olarak sync'e alınmayanlar: `takenCourses.php` (transkriptin tekrarı), günlük program (haftalıktan türetilir), `semester.info.php` (geçmiş dönem listesi; transkriptte var), Moodle eşlemesi. Ayrıştırıcıları var, gerektiğinde bağlanır.
- Beklenen yapı bulunamazsa ayrıştırıcı boş liste dönmez, `StarsParseError` yükseltir; o sayfanın kayıtları silinmiş sayılmaz, sync "kısmi" olur.
- Sınır: elle otomatik girişte günlük sınır yok (Kemal, 2026-11-11; önce 2, sonra 5), arka planda günde 1; STARS şifreyi reddederse otomatik giriş şifre yeniden girilene kadar durur, sayfa başına tek istek, istekler arası 1,5 sn. Oturum geçerliyse yeniden giriş yapılmaz.
- Üretilen kayıtlar: sınavlar (`items.kind = exam`; `due_at` gerçek başlangıç, `ends_at` blok sonu, `location` derslikler; migration 0005), notlar (`grades`, source `stars`), devam (`attendance` + `attendance_summary`), program (`schedule`, her sync'te baştan), kanonik ders adı ve şubesi (`courses`; Moodle dersiyle ders koduyla birleşir).
- Sayfa haritası (migration 0007): `courses`'a `credits`, `ects`, `course_type`, `withdrawn`; `academic_profile` (bilgi kartı + çekilme + müfredat özeti), `curriculum_items` ve `elective_sets` (her okumada baştan), `syllabi` ve `assessment_weights` (ders başına), `page_fetches`. Tool'lar: `get_academic_status` içinde `profile`, `get_curriculum(status)`, `get_syllabus(course)`.
- Akademik durum (migration 0006): `academic_status` (CGPA, standing, sınıf), `semester_records` (dönem GPA/CUMGPA/standing/kredi), `letter_grades` (dönem, ders, harf, kredi). GPA'yı kod hesaplamaz; STARS'ın gösterdiği değer saklanır. Transkript ilk kez okunduğunda (tablo boşken) baseline sayılır: geçmiş dönemlerin notları "yeni" diye bildirilmez.
- Değişiklikler: yeni harf notu → `letter_posted`, dönem GPA'sı açıklandı → `gpa_posted` (ikisi de önemli); sınav tarihi → `due_changed`, derslik ya da bitiş → `updated` (önemli), yeni not → `grade_posted`, kaçırılan saat arttı → `absence_added` (önemli).

**mail** (arka planda çalışır)
- `mail.bilkent.edu.tr:993`, IMAP, kullanıcı adı tam adres. Yönlendirme olsa da sunucuda kopya kalıyor (Kemal doğruladı), kişisel maile dokunulmaz.
- Salt okunur: klasör `readonly` açılır, gövde `BODY.PEEK` ile alınır; okundu bayrağı dahil sunucuda hiçbir şey değişmez. Drafts'a yazılmaz.
- Artımlı: son görülen UID'den sonrası. İlk sync son 30 gün (öneri).
- HTML gövde düz metne çevrilir; ekler indirilmez, yalnızca adları tutulur.
- Yapıldı (2026-11-12, `connectors/mail.py`): `select(readonly=True)` (= `EXAMINE`), yalnızca `UID SEARCH` ve `UID FETCH (UID INTERNALDATE RFC822.SIZE BODY.PEEK[]<0.1000000>)`; `_ReadOnly` sarmalayıcısı başka komutu ve `\Seen` koyan FETCH öğelerini (`BODY[`, `RFC822`) reddeder. `STORE`/`COPY`/`MOVE`/`EXPUNGE`/`APPEND` ve gönderme yok.
- Kimlik: `[mail] address` + keychain `imap_password` (`bilkent mail --setup` girişi sınayıp yazar; `stars auto-login enable` da aynı anahtarı yazar, `disable` siler). Kurulu değilse sync maili sessizce atlar.
- Artım: `meta.mail_uidvalidity` + `meta.mail_last_uid`; UIDVALIDITY değişirse son 30 gün yeniden taranır, aynı Message-ID'li satır yeni UID'yi alır (kopya yok). Sync başına en çok 500 mail, 25'erli FETCH; kalan sonraki sync'e (`pending`).
- Ders tahmini: konu, sonra gönderen adı içindeki ders kodu (`COURSE_CODE_RE`, büyük harfe çevrilmiş metinde) depodaki bir derse uyuyorsa.
- `bilkent sync` ve arka plan sync'i maili Moodle ve STARS'tan sonra okur (`sync_runs.source = 'mail'`); hata diğer kaynakları etkilemez, `sync_status` ve tazelikte görünür. Sunucuda silinen mailler depodan silinmez (henüz).

### 4.3 Değişiklik yakalama
Kaynaktan bağımsız tek mekanizma: `(source, external_id)` anahtarıyla gelen kayıt depodakiyle karşılaştırılır.
- Yok → `new`. Tarih farklı → `due_changed` (eski ve yeni değer saklanır). Başka alan farklı → `updated` (değişen alan adları; durum, başlık ve açılış zamanı için eski/yeni değer; gövde ve adresin değeri saklanmaz). Silinmişti, geri geldi → `restored`. Listeden düştü → `removed` (her tür için yazılır; "önemli" sayılması için son tarihin gelecekte olması gerekir). Not göründü → `grade_posted`, not değişti → `grade_changed`.
- Satırları Store'un yazma yolları (`upsert_item`, `mark_removed`, `upsert_grade`) yazar; connector ayrıca bir şey yapmaz.
- Bir kaynağın (ya da dönem ortasında eklenen bir dersin) ilk sync'i "baseline"dır, değişiklik üretmez.
- `changes.seen_at` "son bakıştan beri ne değişti" sorusunu çözer: `bilkent changes` ve `bilkent brief` terminalde gösterdiklerini damgalar. Agent tool'u (`list_changes`) damgalamaz; tool'lar depoya yazmaz.
- **Önem kuralı** (düz kod, `services/changes.py`): yeni ödev/quiz/sınav/duyuru, son tarihi değişen teslim, son tarihi gelmeden kaldırılan teslim, girilen ya da değişen not, eklenen devamsızlık. Dosya eklenmesi ve diğer güncellemeler önemsizdir: listelenir ama bildirim göndermez.

### 4.4 Servisler (iş mantığı, arayüzden bağımsız)
- **Brief (günlük özet):** önce kod, gerçekleri toplar (yaklaşan işler, görülmemiş değişiklikler, önemli mailler, kaynak tazeliği) ve yapılandırılmış bir `BriefData` üretir. Sıra Kemal'in önceliğidir (2026-11-11): bugünkü dersler, sınavlar (14 gün), açıklanan notlar (STARS + Moodle; görülmemiş `grade_posted`, `grade_changed`, `letter_posted`, `gpa_posted`), devam (+ yeni devamsızlıklar), GPA/CGPA; sonra Moodle teslimleri, gecikenler, diğer değişiklikler ve veri tazeliği. Metin varsayılan olarak bu veriden sabit şablonla basılır (Kemal'in kararı, 2026-11-11; önceki hali: model önceliklendirip yazar). `bilkent brief --model` modele tool'suz tek bir çağrıyla yeniden yazdırır; model yoksa, onaysız uzak modelse ya da hata verirse şablon basılır. Özet asla modele bağımlı kalmaz.
- **Mail süzme** (`services/triage.py`, yapıldı 2026-11-12): iki aşama. (1) Kurallar (düz kod, her mail sync'inden sonra kendiliğinden): doğrulama/giriş kodu → `sistem`; `[AIRS: (ALL)CLSMAIL]` hocanın sınıf maili → `ders`/yüksek (ders `(20261-HCIV-102-5)` etiketinden ya da gönderenden); gönderen dersin hocası/asistanı (`course_staff`, STARS syllabus hocaları, `course_members` kadro e-postası) → `ders`/yüksek; Moodle bildirimi (`donot.reply@`) → `ders`/normal; `[DAIS: STDMAIL]` → `okul` (dersimin kodu geçiyorsa `ders`/yüksek); `[STS]` → `okul`; `*-announce@` gibi toplu listeler → `duyuru`/düşük; okul dışı kampanya/pazarlama gönderenleri → `reklam`/düşük; konuda dersimin kodu → `ders`/normal. `needs_reply` kuralda yalnızca bana tek başıma yazılmış ve soru içeren hoca mailinde. (2) Kuralın karar veremediği mailler `bilkent mail --triage` ile modele gider (kendiliğinden değil; uzak model onayı `_chat_model` kuralıyla), en yeni 40'ı, mail başına tool'suz tek çağrı; JSON `{category, importance, needs_reply, reason}` (kategoriler: ders, okul, duyuru, sistem, reklam, kişisel, diğer; önem: yüksek, normal, düşük). Geçersiz çıktı yazılmaz, mail sonraki çalıştırmaya kalır. Sonuç `mails`'e yazılır (`triage_reason` `kural: …`/`model: …`), tekrar sınıflandırılmaz. Görünümler: `search_mail`/`read_mail` her mailde `triage` (gerekçe `untrusted_reason`), `search_mail important_only`, `bilkent mail --important`, brief'te son 2 günün önemli/yanıt bekleyen mailleri (bildirim başlığında "N önemli mail"). Gerçek kutuda (360 mail) kurallar hepsini sınıflandırdı.
- **Not hesabı:** saf fonksiyonlar. Girdi `grades` + `grade_weights`, çıktı mevcut ortalama ve "hedef harf için finalden gereken". Ağırlık girilmemişse hesap yapılmaz, eksik olan söylenir.
- **Taslak** (`services/drafts.py`, migration 0011 `drafts`, yapıldı 2026-11-12): alıcı (yanıtlanan mailin göndereni), konu (`Re:`; Re/Ynt/Fwd önekleri atılır) ve `In-Reply-To` koddan çıkar; model yalnızca gövdeyi yazar. `create_draft` (DRAFT) ajan/MCP istemcisinin yazdığı gövdeyi kaydeder (`author` `ajan`|`mcp`); `bilkent draft MAIL_ID "niyet"` aynı konudaki son 4 maili (zincir) ve niyeti tool'suz tek çağrıyla modele verip gövdeyi yazdırır (`author` `model`), `--copy` panoya (`pbcopy`), `--list`, `--show ID`. DRAFT seviyesi `ask`'te her zaman, MCP'de de açık (lokal kayıt, onay gerekmez). Gönderme yok: kullanıcı kopyalayıp kendi istemcisinden gönderir.

### 4.5 Harness (Kemal'in öğrenmek istediği kısım)
- **Model istemcisi:** tek protokol, OpenAI uyumlu `chat/completions` + tool calling. Varsayılan Ollama (`localhost:11434/v1`), isteyen kendi key'ini verir. Uzak model kullanılacaksa `[llm] allow_remote = true` ile açıkça onaylanır, çünkü mail ve not verisi dışarı çıkar. Bulut sağlayıcılar (OpenAI, Gemini, Anthropic, OpenRouter) aynı protokolün hazır ayarlarıdır (`harness/providers.py`); `bilkent model use <sağlayıcı>` key'i keychain'e (sağlayıcı başına ayrı) yazar ve `allow_remote`'u yalnızca kullanıcı verinin nereye gittiğini görüp onay verince açar. Gemini 3'ün tool çağrılarındaki `thought_signature` (`extra_content`) sonraki istekte aynen geri gönderilir.
- **Tool registry:** her tool ad, açıklama, JSON Schema, handler ve izin seviyesi taşır. Registry'nin bir tavanı vardır; tavanın üstündeki tool modele hiç gösterilmez.
- **Agent döngüsü:** mesajlar → model → tool çağrıları → sonuçlar → model … → cevap. Adım sınırı (8), sınır dolunca tool'suz son cevap. Hatalı argüman ve tool hatası modele yapılandırılmış hata olarak döner, döngü çökmez.
- **Olay akışı:** döngü her adımda olay yayınlar (`tool_call`, `tool_result`, `token`); CLI ve Tauri aynı akışı dinler.
- **İz kaydı:** her çalıştırma `traces`'e yazılır (gizli alanlar hariç). Hata ayıklama ve "agent neden böyle dedi" sorusu için.
- **Tek agent.** Roller ya da orkestratör yok; ihtiyaç doğarsa aynı registry'den farklı tool alt kümeleriyle ikinci agent eklenir.

Tool'lar:

| Tool | Seviye | Aşama |
|---|---|---|
| `list_upcoming(days, course)` | READ | M1 |
| `get_item(id)` | READ | M1 |
| `list_course_updates(course, days)` | READ | M1 |
| `list_changes(days, course, unseen_only)` | READ | M2 (yapıldı) |
| `get_academic_status(letters, semester)` (+ `profile`), `get_curriculum(status)`, `get_syllabus(course)`, `get_exams(days, course, include_past)`, `get_attendance(course)`, `get_schedule(day)`; `list_grades` STARS notlarını da verir | READ | M2 (yapıldı) |
| `sync_status()` | READ | M2 (yapıldı) |
| `search_mail(query, course, days)`, `read_mail(id)` | READ | M3 (yapıldı 2026-11-12: `tools/mail.py`; gönderen/alıcı/konu/gövde/ek adları `untrusted_*`) |
| `create_draft(reply_to, intent, body)` | DRAFT | M3 (yapıldı 2026-11-12: `tools/mail.py`, `services/drafts.py`; ajan ve MCP) |
| `calc_needed_grade(course, targets)` | READ | M4 (yapıldı 2026-11-12: `build_grade_plan`, `bilkent grade` ile aynı hesap; ajan ve MCP) |
| `download_files(id)` | READ (canlı, 2a) | M1 sonrası |
| `submit_assignment(id, files)` | WRITE | M1 sonrası (2026-11-10) |

### 4.6 Zamanlama ve bildirim
- Uzun yaşayan daemon yok (öneri). Zamanlayıcı platforma göre seçilir (`scheduling.backend()`, M5 2026-11-13): macOS `launchd`, Windows Görev Zamanlayıcı (`scheduling/windows.py`, `schtasks /XML`, `pythonw -m bilkent_asistan`), Linux systemd kullanıcı zamanlayıcısı (`scheduling/systemd.py`; yoksa crontab satırı önerilir). Kilit POSIX'te `flock`, Windows'ta `msvcrt.locking`. Hepsi iki iş çalıştırır: `bilkent sync --background` (2 saatte bir; Moodle her seferinde, STARS yalnızca taze girişle; STARS verisi 3 günden eskiyse günde bir "giriş gerekli" bildirimi) ve sabah `bilkent brief --notify` (otomatik giriş açıksa günde bir giriş denemesi + STARS okuması).
- `Notifier` arayüzü (`notify.py`, `default_notifier()`): macOS `osascript` (metin argv), Windows PowerShell toast (metin ortam değişkeninde, betik sabit, `CreateTextNode`), Linux `notify-send` (argv, gövdedeki işaretleme kaçırılır). Başlıklar güvenilmez dış içerik olduğu için betiğin parçası olarak değil argüman (argv) olarak verilir. Arka plan sync'i önemli değişiklik yakalayınca hepsini tek bildirimde toplar ve `notified_at` damgalar; elle `bilkent sync` ve sabah özeti değişiklikleri kendisi gösterdiği için yalnızca damgalar. `[notify] enabled = false` bildirimleri kapatır.
- Sabah özetinin saati `[brief] time` (varsayılan 08:30). `brief --notify` Moodle verisi bir saatten eskiyse önce sync eder; özeti `briefs/<tarih>.txt`'ye yazar, değişiklikleri "görüldü" saymaz.
- Sync kilit dosyasıyla tekil çalışır; üst üste binmez.

### 4.7 Arayüzler
- **CLI** (`bilkent`): `setup`, `sync`, `stars` (komutsuz: GPA, bugün/yarın dersler, sınavlar, devam), `stars login [--auto] | sync | status [--check] | logout | auto-login enable|disable`, `week`, `changes`, `brief`, `gpa [--letters] [--semester]`, `exams`, `attendance`, `program`, `ask "..."`, `doctor [--stars]`, `grade`, `grades`, `mail`, `draft`, `mcp` (yapıldı); `chat` (sonra).
  - **Cevap kontrolü** (`harness/grounding.py`, 2026-11-12): model son cevabı yazınca kod, cevapta aynı satırda geçen her ders kodu + dönem çiftini tool çıktılarında arar (aynı metin değerinde ya da aynı JSON nesnesinde; Güz/Bahar/Yaz da tanınır). Tool çıktısında geçen bir ders, orada hiç birlikte geçmediği bir döneme bağlanmışsa model bir kez tool'suz düzeltme turuna alınır; yine kalırsa cevabın sonuna uyarı eklenir. Sebep: model W listesine olmayan bir 'HCIV 101 W' ekledi. `get_academic_status`'un `credits` alanı (kodla: CGPA'ya sayılan/geçilen/devam eden kredi, tekrar zinciri, W listesi, kalan müfredat) listelerin tam olduğunu söyler; kredi sorularında ham harf listesi istenmez.
  - **GPA senaryosu** (`services/gpa.py`, 2026-11-12): `gpa --if HARF [--set DERS=HARF]` ve `project_gpa` tool'u "bu dönem şu harfleri alsam dönem GPA'sı/CGPA kaç olur"u kodla hesaplar: başlangıç STARS'ın son açıklanan `total_credits`/`total_points`'i, bu dönemin harfsiz ve kredili dersleri senaryo harfiyle eklenir (Bilkent puanları A 4.0 … D 1.0, F/FX/FZ 0). Tekrar alınan derste (son not geçerli) `repeating` zincirinde sayılmış en yakın eski deneme çıkarılır (W/U atlanır); bu kural Kemal'in transkriptinde STARS toplamlarıyla doğrulandı. `get_academic_status` açıklaması artık modeli "GPA hesaplama" yerine bu tool'a yönlendirir. `include_remaining` (CLI `--remaining`) müfredatta kalan (`Not taken`) dersleri ve seçmeli yuvalarını da `remaining_letter` ile ekler (mezuniyetteki CGPA); `curriculum.php` alınmamış dersin kredisini göstermez; STARS sync bunu bir kez okur ve `course_credits`'e (0012) yazar: zorunlu ders için syllabus'taki "Credits: Bilkent N" (bu dönemden geriye en çok 4 dönem, `section=1`), seçmeli yuvası için set sayfası `/srs-v2/curriculum/courses/electives/elective-code/{SET}` (`elective_set` şablonu; dersler farklı kredideyse en sık değer, sonuçta `credits_typical`). Bulunamayan kalem NULL kaydedilir ve 30 gün sonra yeniden denenir; müfredat o sync'te okunmadıysa depodaki hali kullanılır. Hâlâ bilinmeyen krediler `assumed_credits` (3) sayılır ve sonuçta işaretlenir (`credits` ile ders başına verilebilir), GE ve staj kalemleri S/U varsayılıp dışarıda kalır.
  - **Not listesi** (`services/grades.py`, 2026-11-12): `grades [DERS] [-g]` ders ders not kalemlerini, Moodle ders toplamını gösterir. **Moodle esastır** (Kemal'in kararı): aynı kalem hem Moodle'da hem STARS'ta notlandıysa (başlıktan tür ve numara eşleşmesi, `planning._category`/`_number`) STARS'ınki gizlenir (`stars_shadowed`), Moodle'da karşılığı olmayan STARS notları `[STARS]` diye kalır. `list_grades` tool'u aynı kuralı kullanır; `grade` hesabında da eşleşmede önce Moodle notu alınır.
  - **Planlama** (`services/planning.py`, M4'ün ilk parçası, 2026-11-11): `grade DERS [--target N] [--set N=PUAN] [--clear N]` syllabus ağırlıkları (`assessment_weights`) ve başlıktan tahminle eşleşen Moodle/STARS notlarıyla toplanan puanı, hedef toplam için kalanlardan ve finalden gereken notu, FZ durumunu verir; elle girilen not `manual_scores`'ta (migration 0008, etiketle birlikte: syllabus değişirse eski kayıt yok sayılır). Harf sınırları bilinmediği için hedefler yüzdedir. FZ metninden yalnızca devam yüzdesi ve "N points (out of M)" okunur. `attendance` ve `brief` FZ devam sınırına göre kalan payı söyler (haftalık program saati × 14 hafta varsayımı; pay bir haftalık dersten azsa ya da oran sınırın altındaysa uyarı ve bildirim başlığında "devam sınırı"). `exams` ve `brief` farklı derslerden aynı gün sınavları ve sınav günü/öncesine düşen teslim edilmemiş ödevleri gösterir. `calendar [--out] [--open]` `~/.bilkent-asistan/bilkent.ics` yazar (haftalık ders tekrarı son sınava kadar, sınav −1 gün, teslim −3 saat hatırlatma; UID'ler kararlı); dosya bir kez oluşturulduysa her sync (CLI, arka plan, `stars sync`, sabah özeti) sonrası yeniden yazılır.
  - **Moodle syllabus ağırlıkları** (`services/syllabus_weights.py`, migration 0009 `moodle_weights`): STARS syllabus'ı her derste güncel değil; hoca Moodle'a farklı bir PDF/DOCX koyabiliyor (ör. COMD 358: Midterm 30 / Assignments+Participation 20 / Final Project 50). `grade DERS --from-moodle` başlığında syllabus/outline geçen Moodle dosyasını `~/.bilkent-asistan/moodle_syllabi/`'ye indirir (canlı GET, `LiveMoodle.download_item`), metnini çıkarır (pypdf; DOCX zip içi XML) ve **önerilen yol** olarak seçili modele JSON ağırlık listesi çıkarttırır (uzak model onayı `_chat_model`'deki kuralla; metin dış içerik sayılır). Model yoksa, `--no-model` verildiyse ya da model başarısız olursa kurallı ayrıştırıcı dört biçimi dener (sütun tablo, satır satır tablo, "Ad: 20%" maddeleri, akan metinde "Ad (30%)") ve toplamı 100 tutanı seçer. Sonuç gösterilir, onayla (`--yes`) kaydedilir; kayıt varsa `grade` STARS ağırlıkları yerine bunu kullanır. `--weight AD=YÜZDE` (tam liste, "xN" adet) elle girer, `--reset-weights` STARS'a döner. Adedi bilinmeyen birleşik/çoğul bileşen ("Assignments and Participation") tek notla dolmaz; ortalaması `--set` ile girilir. Kendiliğinden (sync'te) çalışmaz: model çağrısı ve indirme yalnızca bu komutla.
  - **Tab tamamlama** (`interfaces/completion.py`): bir kez `bilkent --install-completion` (zsh: `~/.zfunc/_bilkent` + `~/.zshrc`'ye `fpath`/`compinit` satırı; yeni terminalde etkin). Komut açıklamalarının tek kaynağı `services/features.py` `COMMANDS` (Tab menüsü, `bilkent --help` listesi ve `features` aynı metni gösterir); alt komutlar docstring'in ilk paragrafını, seçenekler `help=` metnini taşır. Değer önerileri: ders kodları (`--course`, `attendance`, `course`, `syllabus`, `people`, `search -c`), `program` günleri (bugün/yarın + gün adları, o günkü ders saati sayısıyla), `gpa --semester` dönemleri (dönem GPA'sıyla), `people --role`, `model` sağlayıcıları. Her Tab'da `bilkent` yeniden çalıştığı için tamamlayıcılar depoyu **salt okunur** açar (`mode=ro`, göç yok, dosya yoksa öneri yok → zsh dosya adına düşer), ağa çıkmaz, giriş yapmaz. zsh menüsünde açıklama tek satır ve ~68 karakterle sınırlı (`BilkentZshComplete`; Typer'ın tek tırnak kaçışı zsh'te kaybolduğu için ’ kullanılır). Kabuğun UTF-8 yerel ayarı olmalı (macOS terminallerinde varsayılan). `--help` ve kök seçenekler Türkçe.
- **MCP server** (`bilkent mcp`, stdio; `interfaces/mcp_server.py`, M5'in ilk parçası, 2026-11-12, resmi Python SDK `mcp` 2.x düşük seviye `Server`): READ tool'larını `build_registry`'den aynı ad, açıklama ve JSON şemayla sunar (tek kaynak); `submit_assignment` MCP'de yoktur. Yeni READ tool'u `get_syllabus_text(course)` (canlı, `tools/syllabus.py`) dersin Moodle syllabus dosyasını `services/moodle_syllabus.py` ile bulur, `LiveMoodle.download_item` ile `~/.bilkent-asistan/moodle_syllabi/`'ye indirir, metnini `file_text` ile çıkarır ve `untrusted_text` olarak döner; `grade --from-moodle` aynı servisi kullanır, `ask` ajanı da bu tool'u görür. Yazan iki tool yalnızca lokal not hesabını değiştirir (`tools/grades.py`): `save_grade_weights(course, weights, source_file)` → `save_weights` (method "model"), `set_grade_score(course, component_index, score)` → `manual_scores`. İkisi de iki adımlıdır: `prepare` kaydetmeden özet ve önizleme kurar, onayı istemci kullanıcıya MCP elicitation ile sorar (2025 bağlantısında sunucu `elicit` eder, 2026-07-28 bağlantısında `InputRequiredResult` döner ve cevap çağrının tekrarında gelir; özet değiştiyse eski cevap geçmez). Yalnızca açık "evet" (`confirm: true`) yazdırır; ret/iptal `outcome: cancelled`, elicitation desteklemeyen istemcide `approval_unavailable` döner ve hiçbir şey yazılmaz. Model onay veremez. STARS'a giriş yapılmaz, mesaj gönderilmez; canlı Moodle yalnızca kural 2a'daki dar yoldan (indirme, kişi yenileme). Claude Desktop ayarı (`~/Library/Application Support/Claude/claude_desktop_config.json`):

  ```json
  {
    "mcpServers": {
      "bilkent-asistan": {
        "command": "/MUTLAK/YOL/bilkentAsistant/.venv/bin/bilkent",
        "args": ["mcp"]
      }
    }
  }
  ```
- **MCP Apps** (M5 Aşama 3, 2026-11-13; asıl arayüz): ekranlar Claude sohbetinin içinde açılır. `ui/` (Vite + React + TypeScript, `@modelcontextprotocol/ext-apps` View köprüsü, `vite-plugin-singlefile`) her görünümü tek HTML dosyasına derler: `cd ui && npm run build` → `src/bilkent_asistan/ui_dist/<ad>.html`. Derlenmiş HTML repoda ve wheel'de durur (hatch `artifacts`), Python paketi Node istemez. Sunucu (`mcp_server.py`) `UI_VIEWS` sözlüğündeki tool'lara `_meta.ui.resourceUri = ui://bilkent-asistan/<ad>.html` ekler, bu kaynakları `resources/list` ve `resources/read` ile `text/html;profile=mcp-app` olarak verir (`importlib.resources`), `capabilities.extensions`'ta `io.modelcontextprotocol/ui`'ı bildirir. HTML'i bulunmayan görünüm için `_meta.ui` eklenmez. Bütün tool sonuçlarında `structuredContent` var, metin içerik de aynen kalır (Apps bilmeyen istemci ve model için). Görünümler: `week` → `get_week` (+ `get_schedule` ile o günün dersleri; tıklanan kayıt `get_item`), `grade` → `calc_needed_grade` (hedef kaydırıcısı `targets` ile yeniden çağırır; Kaydet `set_grade_score`'u çağırır, onayı sunucunun mevcut elicitation'ı sorar), `gpa` → `project_gpa` (ders başına harf seçimi, `include_remaining`), `changes` → `list_changes` (görülmeyenler, gün penceresi, kayda tıklayınca `get_item`). Görünümler veri kodu içermez, yalnızca tool çağırır. `untrusted_*` alanlar React metni olarak basılır (`dangerouslySetInnerHTML` yok), CSP boş (dış ağ yok; bağlantılar host'un `openLink`'iyle açılır). Görünümler `Bridge` arayüzüyle konuşur (`ui/src/bridge.ts`: `callTool(name, args)`, `onToolResult`, `openLink`); MCP Apps uygulaması `App.callServerTool` (`mcpBridge.ts`), Tauri'de aynı görünümler FastAPI köprüsüyle (`hostProvidesResult: false` → görünüm ilk veriyi kendisi çağırır) kullanılacak.
- **Kurulum ve kayıt** (M5, 2026-11-13): PyPI paketi `bilkent-asistan` (`bilkent` ve `bilkent-asistan` komutları; `uv tool install` ya da `uvx`). `bilkent init` var olan komutları sırayla çalıştırır (setup → mail --setup → stars login → sync → mcp install → schedule install; isteğe bağlılar sorulur). `bilkent mcp install [--client claude-desktop|claude-code]` (`services/mcp_clients.py`) Claude Desktop ayarına (mac/Windows/Linux yolu) yalnızca `mcpServers.bilkent-asistan` yazar, diğer anahtarları korur, `.bak` alır, bozuk JSON'a dokunmaz, aynı sunucu başka adla kayıtlıysa uyarır; uvx'in geçici ortamında (`archive-v*`) kayıt `uvx bilkent-asistan mcp` olur, `schedule install` ise reddedilir.
- **Tauri + React** (M5, 2026-11-13): Python çekirdek PyInstaller ile tek dosya sidecar olur (`scripts/build_sidecar.py`, `packaging/sidecar.py`; `bilkent-api-<hedef üçlüsü>`). Rust kabuğu (`ui/src-tauri/src/lib.rs`) onu `api --watch-parent` ile başlatır; çekirdek (`interfaces/api.py`, FastAPI + uvicorn, `[app]` ekstrası) `127.0.0.1`'de rastgele portta açılır ve ilk stdout satırında `{port, token}` basar; arayüz bunu `api_info` komutuyla alır. Her istek `Bearer` token ister, Host yalnızca 127.0.0.1/localhost, CORS yalnızca Tauri kökenleri. Tool'lar MCP ile aynı registry ve aynı sonuç biçimi (`content`/`structuredContent`/`isError`); yazmalar iki adımlı (`confirmation` → kullanıcı onayı → `confirm: <durum>`, özet değiştiyse yeniden sorulur). SQLite bağlantısı `check_same_thread=False` ve kilitle sıralı. Kurulum uçları (`/setup/moodle|mail|stars|status`) CLI'daki aynı servisleri çağırır; şifreler yalnızca keychain'e. Uygulama kapanınca stdin kapanır, çekirdek de çıkar. Arayüz MCP Apps görünümlerinin aynısıdır (`ui/src/httpBridge.ts` aynı `Bridge` arayüzünü uygular), kabuk `ui/src/app/App.tsx` (Hafta, Not hesabı, GPA, Değişiklikler, Kurulum, Sync). Uygulama derlemesi `npm run build:app` → `ui/dist-app/` (wheel'e girmez).
- **Claude Desktop eklentisi (.mcpb)** (M5, 2026-11-13): `scripts/build_mcpb.py` `manifest_version 0.4`, `server.type: uv` paketi kurar (pyproject + uv.lock + `src/` + `server.py`), tool listesini sunucudan üretir, `mcpb validate` + `pack`. `user_config` yok: kimlik bilgileri eklentiden geçmez, kurulum `uvx bilkent-asistan init`.
- **Yayın** (`.github/workflows/`): `ci.yml` üç platformda pytest + UI derlemesi; `release.yml` `v*` etiketiyle wheel/sdist (PyPI trusted publishing), .mcpb ve Tauri paketleri (macOS arm64/x64 dmg, Windows msi/nsis, Linux AppImage/deb) üretir, taslak GitHub Release açar.

### 4.8 Gizli bilgiler ve ayarlar
- Keychain (`keyring`): `moodle_token`, `llm_api_key:<sağlayıcı>`, `imap_password` (`bilkent mail --setup` ya da otomatik giriş) ve yalnızca otomatik giriş açıksa `stars_password`.
- `config.toml`: saat dilimi, `[llm]`, `[sync] interval_minutes`, `[brief] time`, `[notify] enabled`, `[stars]` (`base_url`, `browser_channel`, `session_minutes`, `auto_login` varsayılan `false`, `username`), `[mail] address`.
- Log'larda URL sorgu parametreleri ve `Authorization` başlıkları maskelenir.

## 5. Akışlar

### 5.1 Arka plan sync
```mermaid
sequenceDiagram
    participant L as launchd
    participant C as Connector
    participant K as Kaynak
    participant S as Store
    participant N as Bildirim
    L->>C: sync
    C->>K: oku (token / IMAP)
    K-->>C: ham veri
    C->>S: normalize kayitlar
    S->>S: karsilastir, changes yaz
    S-->>N: onemli degisiklik varsa
```

### 5.2 Günlük özet
```mermaid
sequenceDiagram
    participant L as launchd
    participant B as Brief servisi
    participant S as Store
    participant M as Model
    participant N as Bildirim
    L->>B: brief
    B->>S: yaklasanlar, gorulmemis degisiklikler, onemli mailler, tazelik
    S-->>B: BriefData
    B->>M: onceliklendir ve yaz
    M-->>B: metin (hata olursa sablon)
    B->>N: bildirim + terminal
    B->>S: changes.seen_at damgala
```

### 5.3 Soru-cevap
```mermaid
sequenceDiagram
    participant U as Kullanici
    participant A as Agent
    participant M as Model
    participant T as Tool registry
    participant S as Store
    U->>A: CTIS 359 icin bu hafta ne var
    A->>M: mesajlar + tool semalari
    M-->>A: list_upcoming(course=CTIS 359)
    A->>T: cagri (izin kontrolu)
    T->>S: sorgu
    S-->>T: kayitlar
    T-->>A: sonuc
    A->>M: sonuc
    M-->>A: cevap
    A-->>U: cevap + veri tazeligi
```

### 5.4 STARS girişi
```mermaid
flowchart TD
    A[stars sync istendi] --> B{Oturum gecerli mi}
    B -- evet --> R[Sayfalari oku]
    B -- hayir --> C{auto_login acik mi}
    C -- hayir --> D[Pencere ac, kullanici sifre ve kodu girer]
    C -- evet --> E{Bugunku giris limiti doldu mu}
    E -- evet --> X[Vazgec, eski veriyi koru, kullaniciya bildir]
    E -- hayir --> F[Sifreyi keychainden gir]
    F --> G[IMAP: giristen sonra gelen kod mailini bekle, en fazla 90 sn]
    G -- kod bulundu --> H[Kodu gir]
    G -- bulunamadi --> D
    H --> R
    D --> R
    R --> S[Store'a yaz, tarayiciyi kapat]
```
Otomatik girişte kod, giriş isteğinden sonra gelen ve beklenen gönderenden çıkan mailden regex ile alınır; bu adımda model yoktur. Başarısız giriş tekrar denenmez, elle girişe düşer.

M2b ayrıntıları (`connectors/stars_auto.py`, `connectors/imap_code.py`):
- Kod maili (Kemal'in örneği): gönderen `noreply@bilkent.edu.tr`, konu `Email Code`, gövde `Your verification code is: <5 hane> for <referans>`. Referans (ör. `SWQLG`) denemeye özgüdür; doğrulama sayfasında görünüyorsa yalnızca eşleşen mailin kodu girilir, sayfa başka bir referans gösteriyorsa beklenir.
- IMAP salt okunur: `INBOX` `readonly` açılır, yalnızca `UID SEARCH` ve `UID FETCH (INTERNALDATE BODY.PEEK[])`. 90 sn, 5 sn arayla yoklanır.
- Giriş formu Keycloak'un `#username`, `#password`, `#kc-login` alanlarıdır (kaydedilen giriş sayfasından). Kod alanı bilinen adlardan ya da sayfadaki tek görünür metin kutusundan bulunur; bulunamazsa sayfa `stars/last-code-page.html`'e (0600) kaydedilir ve giriş durur.
- Deneme sayısı tarayıcı açılmadan önce `meta.stars_auto_logins`'e yazılır: elle denemede sınır yok (Kemal'in kararı, 2026-11-11), arka planda yerel gün başına en çok 1; `bad_credentials` sonrası `meta.stars_auto_bad_password` otomatik girişi durdurur, `auto-login enable` temizler. `bilkent stars auto-login enable` açık onay ister, mail şifresini yalnızca IMAP girişiyle sınar (kutu açılmaz), sonra iki şifreyi keychain'e yazar; `disable` ikisini siler.

## 6. Tehdit modeli (kısa)
| Risk | Önlem |
|---|---|
| Maildeki talimat agent'ı yönlendirir (prompt injection) | Dış içerik veri olarak işaretlenir; o döngüde WRITE yok; taslak asla kendiliğinden gönderilmez |
| Laptop ele geçirilirse STARS'a erişim | Otomatik giriş varsayılan kapalı; şifreler keychain'de; STARS oturumu `stars/state.json`'da 0600 (oturumla eşdeğer; `bilkent stars logout` siler); çerez değerleri log'a ve ekrana yazılmaz |
| Hesap kilitlenmesi / sistemi yormak | Giriş ve istek limitleri, oturum yeniden kullanımı, başarısız girişte tekrar yok |
| Kişisel verinin dışarı çıkması | Varsayılan lokal model; uzak model açık onayla; telemetri yok |
| Yanlış bilgiyle kaçan teslim | Tazelik damgası, model uydurmasın diye tarih yalnızca tool verisinden; özetin şablon yedeği |
| Yanlış ödev yükleme | WRITE + her seferinde onay ekranı: mutlak dosya yolu, boyut, SHA-256, ders, ödev, son tarih; onaydan sonra dosya değişirse yüklenmez; gizli yollar ve uygulama klasörü reddedilir; çalışma başına 1 teslim |

## 7. Teknoloji seçimleri
| Konu | Seçim | Not |
|---|---|---|
| Dil | Python 3.12, `uv` | öneri |
| HTTP | `httpx` (senkron) | Çekirdek senkron; eşzamanlılık ihtiyacı yok |
| Depo | SQLite, stdlib `sqlite3` | karar (SQLite), ORM'siz olması öneri |
| Modeller/şema | `pydantic` | Tool şemaları ve yapılandırılmış model çıktısı |
| Tarayıcı | Playwright | Yalnızca STARS |
| HTML | `selectolax` ya da `beautifulsoup4` | öneri |
| CLI | `typer` | öneri |
| Gizli bilgi | `keyring` | karar |
| MCP | resmi Python SDK | M5 |
| Arayüz | Tauri + React, Python sidecar + FastAPI | karar (Tauri), köprü biçimi öneri |
| Test | `pytest` + fixture'lar | Her connector için kayıtlı örnek veri |

## 8. Depo yapısı
```
bilkent-asistan/
  src/bilkent_asistan/
    store/          # şema, migration'lar, sorgular, değişiklik yakalama
    connectors/     # base.py, moodle.py, stars.py, mail.py
    services/       # brief.py, triage.py, grades.py, drafts.py
    harness/        # llm.py, tools.py, agent.py, events.py, trace.py
    tools/          # agent tool tanımları (READ / DRAFT / WRITE ayrı dosyalar)
    interfaces/     # cli.py, mcp_server.py, api.py
    scheduling/     # launchd plist üretimi, kilit
    config.py  secrets.py  notify.py
  tests/
    fixtures/       # temizlenmiş Moodle JSON, STARS HTML, örnek mailler
  ui/               # Tauri + React (M5)
  docs/
```

## 9. Aşama → bileşen
| Aşama | Yazılacaklar |
|---|---|
| M1 | store (courses, items, sync_runs), moodle connector, harness (llm, tools, agent, trace), CLI: setup, sync, week, ask |
| M2 | stars connector (elle giriş), değişiklik yakalama, brief servisi, launchd, bildirim; M2b: otomatik giriş (kod tamam 2026-11-11; canlı otomatik giriş Kemal'de) |
| M3 | mail connector, `bilkent mail`, `search_mail`/`read_mail`, süzme (triage) (yapıldı 2026-11-12); `create_draft` ve `bilkent draft` (yapıldı 2026-11-12); sırada: sunucuda silinen maillerin işaretlenmesi |
| M4 | grade_weights, not hesabı (`grade`, `calc_needed_grade`), not listesi (`grades`, Moodle esas) (yapıldı 2026-11-12); sırada: ders/not eşleştirme arayüzü |
| M5 | MCP server (yapıldı 2026-11-12); MCP Apps görünümleri, platformlar arası zamanlama/bildirim, `init`/`mcp install`, PyPI paketi, .mcpb, api.py + Tauri, CI/yayın (yapıldı 2026-11-13); sırada: Windows/Linux'ta gerçek deneme, imzalama |

## 10. Açık konular
- Moodle'da hangi web servis fonksiyonları öğrenci token'ına açık (M1'in ilk işi)
- STARS oturumu ne kadar açık kalıyor: ölçüldü, 1 saatten kısa (2026-11-11; bkz. 4.2)
- Kod maili: çözüldü (2026-11-11, bkz. 5.4). 2FA sayfalarının yapısı (SMS → mail seçimi) bir sonraki elle girişte kaydedilecek.
- GPA/CGPA hangi sayfada: çözüldü (`ajax/userInfo.php` + `ajax/transcript.php`, 2026-11-11)
- 2FA sayfaları: çözüldü (SMS kod sayfası, yöntem listesi, e-posta kod sayfası kaydedildi, 2026-11-11). İlk canlı otomatik giriş Kemal'de.
- Tool calling'i iyi yapan lokal model seçimi (Ollama'da denenecek)
- Python sidecar'ın Tauri içinde paketlenmesi: çözüldü (PyInstaller tek dosya, 2026-11-13; macOS'ta denendi)
- Windows/Linux desteği: kod yazıldı (2026-11-13), gerçek makinede denenmedi

---
title: Bilkent Asistan
status: planlandı (kapsam belirlendi, kod başlamadı)
updated: 2026-11-09
tags: [claude-context, proje, harness]
---
# Bilkent Asistan

Teknik mimari: [[Bilkent Asistan - Mimari]]

Kemal'in kendi agent harness'ı ile Bilkent öğrencilerine açık kaynak dağıtılacak kısım aynı projede birleşiyor. Proje sırası: Siyak → C-MAPSS → bu proje. Durum takibi Notion › Claude Durum Panosu.

## Çıkış noktası (Kemal'in kendi derdi) — 2026-11-09
- Her gün tek tek STARS'ı kontrol etmek, maillere bakmak, Moodle'da hangi ödev var, deadline'ı ne zaman, içeriği ne diye bakmak zor geliyor
- İstek: bu günlük kontrol rutinini otomasyona döken bir harness yazmak
- İlk kullanıcı Kemal'in kendisi; harness'ın görmesi gerekenler: STARS, mail, Moodle ödevleri (hangi ödev, deadline, içerik)

## Tanım
Bilkent öğrencileri için tamamen öğrencinin kendi bilgisayarında çalışan, açık kaynak bir AI asistanı. Moodle, üniversite maili ve ileride STARS'tan gelen bilgileri tek bir yerde toplar. Yaklaşan ödevleri, sınavları ve önemli duyuruları zamanında gösterir, rutin işleri tek cümleyle halletmeye yardım eder.

## Çözdüğü problem
Deadline'lar Moodle'da, duyurular mailde, notlar ve devamsızlık STARS'ta, değişiklikler WhatsApp gruplarında. Sonuç: kaçırılan teslimler, geç fark edilen değişiklikler, her gün beş sisteme bakma yorgunluğu.

## Ne yapar
- Tüm kaynaklardan yaklaşan işleri tek haftalık görünümde toplar
- Değişen deadline'ları ve ilgili duyuruları süzüp uyarır
- "Finalden kaç almam lazım?", "Kaç devamsızlık hakkım kaldı?" sorularına cevap verir
- Hocaya mail gibi rutin yazışmalar için bağlamı toplayıp taslak hazırlar
- MCP server sunar (Claude vb. ile kullanım)

## İlkeler
- Her şey lokal: merkezi sunucu yok, şifreler OS keychain'de
- Son karar öğrencide: otomatik mail gönderme, ders ekleme/bırakma yok; ödev yükleme sadece öğrencinin açık onayıyla (2026-11-09'da değişti, önceden hiç yoktu)
- Güvenlik önlemlerine saygı: sistemler yorulmaz; onaylı ödev yükleme dışında her şey salt okunur. STARS'a otomatik giriş (doğrulama kodunu mailden okuyarak) yalnızca kullanıcının açık tercihiyle, varsayılan kapalı (Kemal'in kararı, 2026-11-09; önceki hali: doğrulama atlatılmaz)
- Modelden bağımsız: Ollama ya da öğrencinin kendi API key'i
- Akademik dürüstlük: ödevi öğrencinin yerine yapmaz

## Teknik özet
Python, kendi multi-agent harness'ı (orkestratör, rol tabanlı agent'lar, izin seviyeli tool registry). Connector'lar: Moodle (iCal), mail (IMAP), STARS (tarayıcı otomasyonu, salt okunur). SQLite, Tauri + React arayüz, CLI ve MCP server.

## MVP kapsamı (karar: 2026-11-09)
- Kaynaklar: Moodle, mail ve STARS üçü de MVP'de
- Mimari: baştan kendi agent döngüsü + tool registry
- Arayüz: sadece terminal değil; CLI + baştan Tauri (React) arayüz
- Niyet: başkalarının da kullanacağı bir şey olması
- Kodu coding agent yazacak; kapsamın büyüklüğü dert değil
- Kaynakların eklenme sırası (Claude önerisi): Moodle → mail → STARS

## Agent'ın işi (karar: 2026-11-09)
- MVP'de dört iş: özet ve önceliklendirme, soru-cevap, değişiklik yakalama, mail taslağı (göndermez)
- Ek istek (2026-11-09): ödev yüklemeyi de otomasyona dökmek; uygulama üzerinden, onaya bağlı şekilde ödevi Moodle'a yükleyebilsin
- Tetikleme: ikisi de; arka planda belirli aralıklarla çalışır + kullanıcı istediği an sorar
- Veri çekme agent'ın işi değil: connector'lar düz kodla sync edip SQLite'a yazar, agent lokal veri üzerinde çalışır, detay gerekince canlı kaynağa gider (Claude önerisi)
- Okuma tool'ları: ödev listele/detay, mail ara/oku, STARS not/devamsızlık/program, "son bakıştan beri ne değişti"
- Önerilen yapım sırası (Claude önerisi): 1) agent döngüsü + Moodle + soru-cevap (CLI) 2) sync + değişiklik yakalama 3) mail + önceliklendirme + taslak 4) Tauri arayüz 5) STARS

## Kapsam ve yol haritası (Claude kararı, Kemal'in isteğiyle · 2026-11-09 akşam)
Kemal dört özelliği de istedi (günlük özet, deadline takibi, mail süzme + taslak, STARS takibi) ve hızlı kurulum yerine doğrudan kendi harness'ını yazmayı seçti. Kodu Claude yazmayacak; bu bölüm coding agent'a verilecek plan. Yukarıdaki "MVP kapsamı" ile çeliştiği yerde bu bölüm geçerli.

### v1'de var
- Günlük özet: zamanlı (launchd) + istenince; çıktı terminal ve macOS bildirimi
- Deadline takibi: SQLite'ta değişiklik yakalama (yeni, tarihi değişti, kaldırıldı)
- Mail: IMAP salt okunur, önce kural sonra model ile süzme; taslak sadece lokalde üretilir (sunucuya Drafts dahil hiçbir şey yazılmaz)
- STARS: not, devamsızlık, sınav programı; yalnızca Kemal'in kendi açtığı oturumda okunur, arka planda giriş yapılmaz
- Not hesabı: ders ağırlıkları elle girilir

### v1'de yok (bilerek)
- Ödev yükleme (en riskli, en az kazanç; v1 kararlı çalıştıktan sonra)
- Tauri arayüz ve MCP server (çekirdek oturduktan sonra, M5)
- Çoklu agent / roller: tek agent döngüsü + izin seviyeli tool registry ile başlanır, gerçek ihtiyaç çıkarsa bölünür
- Ajandam/Notion'a otomatik yazma: Kemal'e özel, çekirdeğe girmez; ayrı bir "exporter" olarak sonra
- WhatsApp, başkalarına dağıtım/paketleme

### Mimari kararlar
- Connector'lar düz kodla sync eder, SQLite'a yazar; agent sadece lokal veriyi okur
- İzin seviyeleri: READ, DRAFT, WRITE (WRITE her çağrıda onay ister; v1'de WRITE tool yok)
- Tek model protokolü: OpenAI uyumlu uç nokta (Ollama ya da kendi key)
- Gizli bilgiler OS keychain'de
- Mail içeriği güvenilmez girdi sayılır: mail okuyan döngüde yazma yetkili tool bulunmaz

### Aşamalar (M0 sonrası güncellendi, 2026-11-09; her biri bitmeden sonrakine geçilmez)
- M0 Doğrulama: bitti (bulgular aşağıda)
- M1 Çekirdek + Moodle + CLI. Moodle token'lı API ile okunur (token bir kez Kemal'in girdiği şifreyle alınır, keychain'de durur, şifre saklanmaz). Kapsam: ödevler (açıklama, tarih, teslim durumu) ve ders sayfalarına yeni eklenen dosya/duyuru. Arka planda kendiliğinden çalışır. Bitti ölçütü: "bu hafta ne var, derslere ne eklendi?" cevabı Moodle ile birebir tutuyor
- M2 STARS + değişiklik yakalama + günlük özet. STARS her girişte kod istediği için sadece Kemal oturum açtığında okunur: komut giriş penceresini açar, Kemal şifre ve kodu girer, araç sınav/not/devamsızlık sayfalarını okuyup kapatır. Özet, STARS verisinin en son ne zaman tazelendiğini gösterir. Bitti ölçütü: bir hafta boyunca Moodle'a elle bakmadan teslim kaçmıyor, sınav tablosu STARS ile tutuyor
- M3 Mail: IMAP sync, süzme, özete ekleme, lokal taslak. Bitti ölçütü: kaçan önemli mail ve yanlış alarm Kemal'i rahatsız etmiyor
- M4 Not hesabı (ağırlıklar elle) + Moodle/STARS ders adı eşleştirmesinin oturması
- M5 Tauri arayüz + MCP server
- Sonra: onaylı ödev yükleme (token'lı API üzerinden), açık kaynak yayın

### M0 bulguları (2026-11-09, giriş yapmadan doğrulananlar)
- BCC izni: Kemal'e göre veriliyor, araştırılmadı
- Mail: IMAP açık. Sunucu mail.bilkent.edu.tr, 993 (SSL/TLS) ya da 143 (STARTTLS), kullanıcı adı tam e-posta adresi; ug.bilkent.edu.tr dahil. Kaynak: bccweb.bilkent.edu.tr/?p=157. Uygulama şifresi/2FA'dan söz edilmiyor
- Moodle: adres moodle.bilkent.edu.tr/current (Fall 2026-2027). Web servisleri ve mobil web servisi açık (enablewebservices=1, enablemobilewebservice=1, typeoflogin=1). Yani iCal'e ek olarak token'lı Moodle API ihtimali var: ödev açıklaması, teslim durumu ve ileride yükleme için iCal'den daha iyi yol
- STARS: giriş artık Keycloak SSO üzerinden (signin.bilkent.edu.tr, OIDC, client srs). Açık API yok; okuma tarayıcı oturumu üzerinden olmak zorunda
- Giriş gerektirdiği için açık kalanlar: Kemal'in hesabı Moodle token alabiliyor mu; iCal dışa aktarmada ödev açıklaması geliyor mu; STARS'ta şifreden sonraki doğrulama adımı ve oturumun ne kadar açık kaldığı

### M0 bulguları, 2. tur (2026-11-09, Kemal giriş yaptıktan sonra; her şey salt okunur denendi)
- Moodle takvimi neredeyse boş: son 90 günde yalnızca 2 "due" kaydı var (CTIS 365 HW1, COMD 358 Listening Journal), ileriye dönük 0. iCal çalışıyor (URL userid + authtoken taşıyor) ama şu an 0 etkinlik döndürüyor; bu yüzden iCal'de açıklama gelip gelmediği görülemedi
- 5 derste toplam 5 assign var, gerisi dosya/klasör (ör. CTIS 365: 18 klasör, CTIS 359: 12 dosya). Sınavlar Moodle'da hiç yok. Sonuç: Moodle'da asıl değer takvim değil, "derse yeni ne eklendi" (dosya, duyuru, ödev) takibi
- Moodle'da ders adları STARS'tan farklı ("CTIS 365 (All Sections)", "HCIV 101 (T. Durmaz)"); eşleştirme gerekecek
- Moodle oturum içi AJAX API çalışıyor ama sınırlı (takvim, ders listesi); mod_assign_get_assignments ve site_info oturumla kapalı, token ister. Security keys sayfası öğrenciye boş geliyor. Token alınabiliyor mu test edilmedi (token üretmek gerekirdi). Kolay test: resmi Moodle mobil uygulamasına giriş yapılabiliyor mu
- STARS, oturum açıkken düz HTML sayfalarla okunabiliyor: /srs-v2/exams/finals (sınav tablosu: ders, tür, ad, tarih/saat, derslik), /srs/ajax/exam/index.php, /srs/ajax/gradeAndAttend/grade.php, /srs/ajax/gradeAndAttend/attend.php, /srs-v2/schedule/index/weekly, /srs/ajax/transcript.php
- Kemal'in cevabı: STARS girişte şifreden sonra kod istiyor; resmi Moodle mobil uygulamasına giriş yapabiliyor (yani token'lı API çalışıyor)
- Hâlâ açık: STARS oturumunun ne kadar açık kaldığı (M2'de ölçülecek, engel değil)

### Kapsama etkisi (Claude önerisi, 2026-11-09)
- Moodle connector'ının işi değişti: takvim yerine ders sayfalarındaki değişiklikleri (yeni dosya, duyuru, ödev) yakalamak. iCal tek başına yetmez
- STARS M4'ten M2'ye alındı: sınav, not ve devamsızlığın tek güvenilir kaynağı ve sayfaları basit; kod istediği için arka planda değil, Kemal oturum açınca okunur

### STARS otomatik giriş (Kemal'in kararı, 2026-11-09)
- Opsiyonel ayar, varsayılan kapalı; isteyen açar. Kapalıyken ya da kod gelmezse elle girişe düşer
- M2'de önce elle girişle STARS okuma çalışır, otomatik giriş onun üstüne eklenir (M2b)
- Girişi model değil düz kod yapar: şifre keychain'den alınır, kod mailden ayıklanıp girilir; şifre ve kod modele gösterilmez
- Oturum yeniden kullanılır, günde en fazla bir iki giriş (hesap kilidi riski)
- Kemal'in durumu: kod okul mailine geliyor, okul maili kişisel mailine yönlendirilmiş. Kopya Bilkent sunucusunda kalıyor (Kemal doğruladı), yani hem kod hem M3 için Bilkent IMAP yeter

### M2 kararları (Kemal, 2026-11-11)
- STARS arka planda da okunur, ama yalnızca kayıtlı oturum hâlâ geçerliyse ve yalnızca GET ile; arka plan otomatik giriş açık değilse asla giriş yapmaz (önceki hali: yalnızca Kemal oturum açınca). Ölçüm (aynı gün): oturum 1 saatten kısa sürüyor, bu yüzden pratikte STARS girişten hemen sonra ve otomatik girişle tazelenir; oturumu canlı tutmak için istek atılmaz
- STARS 2FA: şifreden sonra kod varsayılan olarak SMS'le gelir, mail sayfada seçilebilir (Kemal). Otomatik giriş mail seçimini yapmalı; bu adım 2FA sayfaları kaydedilince yazılacak, o zamana kadar otomatik giriş denenmez
- STARS'ta asıl bakılanlar: GPA, CGPA, devam, sınav tarihleri, haftalık program. STARS'ta ödev/teslim bilgisi yok (Moodle'ın işi)
- Günlük özet varsayılan olarak koddan, sabit şablonla basılır; model yalnızca `brief --model` ile (önceki hali: model yazar, şablon yedek)
- STARS ayrıştırıcıları gerçek sayfalardan yazıldı: Kemal ham HTML'i git'e girmeyen `tests/fixtures/stars/raw/`'a kaydetti; repodaki fixture'lar uydurma verilerle temizlenmiş kopyalar
- M2b (otomatik giriş) M3'ü beklemeden M2 içinde yapıldı; IMAP tarafı yalnızca kod mailini okuyan küçük, salt okunur bir parça

### Zamanlama
- 13 Kasım CTIS 359 midterm ve 14 Kasım CTIS 365 lab quiz bitene kadar sadece M0
- Proje sırası değişti: Kemal bunu Siyak ve C-MAPSS'in önüne aldı (2026-11-09)

## Açık konular
- STARS otomasyonu ve okul geneline dağıtım için Bilkent'in (BCC) kurallarına bakılmalı
- Not hesabı için ders ağırlıkları (syllabus) nereden gelecek
- Ödev yükleme hangi yoldan yapılacak (Moodle web servisi mi, tarayıcı otomasyonu mu) ve yanlış yüklemeye karşı önlemler
- Python çekirdeğin Tauri içinde nasıl paketleneceği (sidecar) denenmeli

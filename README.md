# ODTÜ Asistan

ODTÜ öğrencisinin kendi bilgisayarında çalışan, **ODTÜClass**, **SAIS** (student.metu.edu.tr) ve
**ODTÜ mail**ini tek yerde toplayan açık kaynak asistan. Veriler yalnızca senin bilgisayarında
(`~/.odtu-asistan/`) durur; şifreler işletim sisteminin anahtar zincirinde saklanır.

Kemal Özyön'ün Bilkent Asistan projesinin (MIT) ODTÜ'ye uyarlanmış çatalıdır;
mimari ve tasarım notları `docs/upstream-bilkent/` altında.

## Ne yapar

| Kaynak | Ne okunur | Nasıl |
|---|---|---|
| ODTÜClass | ödevler, quizler, duyurular, dosyalar, not defteri, katılımcılar, syllabus | Moodle mobil token'ı; her 2 saatte bir arka planda |
| SAIS | CGPA, dönem dönem GPA, harf notları, **yandal transkripti ve ayrı ortalaması**, bölüm sıralaması, haftalık program, **final takvimi**, müfredat | giriş elle; araç "Student Information" sayfasını bir kez okur |
| ODTÜ mail | gelen kutusu (salt okunur; okundu işareti bile değişmez), hoca maillerinden görevler | IMAP `imap.metu.edu.tr:993` |

ODTÜ'ye özel olanlar:

- **ODTÜ not sistemi:** AA 4.0 · BA 3.5 · BB 3.0 · CB 2.5 · CC 2.0 · DC 1.5 · DD 1.0 · FD 0.5 · FF/NA 0;
  S/U/EX/W/I ortalamaya girmez; tekrar alınan derste son not geçerli.
- **GPA senaryosu:** `odtu gpa --if BB --set EE301=AA` → dönem GPA'sı, yeni CGPA ve onur listesi
  (3.00+ onur, 3.50+ yüksek onur). `-r` ile kalan müfredat da eklenip mezuniyet CGPA'sı.
- **Yandal / ÇAP:** ayrı transkript, ayrı ortalama; ana GPA'ya karışmaz.
- **Ders kodları:** SAIS'in sayısal kodları (5670301) müfredattan EE 301'e çevrilir.
- **ODTÜClass adresi:** her dönem değişen `odtuclassYYYYf/s.metu.edu.tr` tarihten seçilir
  (yaz okulunda `config.toml`'a `[moodle] base_url = "..."` yaz).

## Kurulum (masaüstü uygulaması)

GitHub **Releases** sayfasından indir:

- **Windows:** `ODTU Asistan_x.y.z_x64-setup.exe` (ya da `.msi`). Uygulama imzasız olduğu için SmartScreen
  uyarır: "Ek bilgi" → "Yine de çalıştır".
- **macOS:** `.dmg`. Açmayı bir kez dene, sonra Sistem Ayarları → Gizlilik ve Güvenlik → "Yine de Aç".

İlk açılışta **Kurulum** sekmesi:

1. **ODTÜClass:** ODTÜ kullanıcı kodun (e123456) ve şifren. Şifre saklanmaz, yalnızca ODTÜClass'ın verdiği
   token kaydedilir.
2. **ODTÜ mail:** `e123456@metu.edu.tr` ve şifren (anahtar zincirine yazılır).
3. **SAIS:** "SAIS'e giriş yap" → Chrome açılır, kendin girersin. "Student Information" görünür görünmez
   uygulama sayfayı okur ve pencereyi kapatır. Form göndermez, hiçbir şeye tıklamaz. Notlar açıklandıkça
   bu adımı tekrarla.

Chrome yoksa Edge kullanılır; ikisi de yoksa `odtu sais install-browser`.

## Komut satırı

```sh
uv tool install git+https://github.com/ishakyakut98/metu-yard-mc-   # `odtu` komutu
odtu init                     # ODTÜClass, mail, SAIS, ilk sync, Claude'a kayıt, arka plan işi
odtu sais login               # SAIS'i oku (görünür Chrome, giriş elle)
odtu sais import "Metu Sais_files/content.html"   # tarayıcıdan kaydedilmiş sayfayı içe aktar
odtu gpa                      # CGPA, dönemler, sıralama, yandal
odtu gpa --if BB --set EE301=AA -r
odtu exams                    # final takvimi + ODTÜClass sınav duyuruları
odtu program yarın            # ders programı
odtu week                     # bu hafta: teslimler, gecikenler, notlar, duyurular
odtu brief                    # sabah özeti
odtu mail --important         # yanıt bekleyen mailler
odtu ask "Bu hafta ne var?"   # lokal veri üzerinde soru-cevap (model gerekir)
odtu mcp install              # Claude Desktop / Antigravity'ye kaydet
odtu features                 # bütün komutlar ve sınırlar
```

## Gizlilik

- SAIS sayfası `~/.odtu-asistan/stars/sais.html`'e yalnızca senin okuyabileceğin izinle yazılır. Sayfadaki
  TC kimlik no, doğum tarihi, adres, telefon ve burs bilgisi okunmaz, depoya yazılmaz.
- Arka planda SAIS'e hiç istek atılmaz; ODTÜClass ve mail yalnızca okunur. Tek yazma, onayınla yapılan
  ödev teslimidir.
- Mail ve not verisi bir bulut modele yalnızca açık onayla gider (`[llm] allow_remote`).

## Geliştirme

```sh
uv sync --all-extras
uv run pytest
cd ui && npm ci && npm run build      # MCP/arayüz HTML'leri
```

Sürüm: `pyproject.toml`'daki sürümü artır, `git tag vX.Y.Z && git push --tags`. GitHub Actions Windows
`.exe`/`.msi` ve macOS `.dmg` üretip Release'e ekler (Actions sekmesinden "Run workflow" ile elle de çalışır).

Lisans: MIT (bkz. `LICENSE`; özgün telif Kemal Özyön'e aittir).

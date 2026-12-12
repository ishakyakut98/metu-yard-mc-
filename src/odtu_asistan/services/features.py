"""Yetenek listesi: `odtu features` ve `list_features` tool'u.

Tool listesi registry'den üretilir, elle tutulmaz. CLI komut listesi burada
sabittir; testler typer'da kayıtlı komutlarla birebir eşleştiğini doğrular.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Komut → kısa açıklama. Yeni komut eklenince burası da güncellenir (test zorlar).
COMMANDS: dict[str, str] = {
    "init": "İlk kurulum sihirbazı: ODTÜClass, ODTÜ mail, SAIS, ilk sync, Claude'a kayıt, arka plan işi.",
    "setup": "ODTÜClass (Moodle) token'ını bir kez alıp keychain'e kaydeder (şifre saklanmaz).",
    "doctor": "Kurulumu, ODTÜClass bağlantısını ve kayıtlı SAIS sayfasını kontrol eder (--probe, --shapes, --roles, --people, --all-functions, --stars).",
    "sync": "ODTÜClass'ı ve maili okur, yeni bir SAIS sayfası alındıysa onu işler; --background arka plan işi içindir.",
    "week": "Bu haftanın özeti: teslimler, gecikenler, yeni notlar, duyurular, eklenenler.",
    "changes": "Sync'lerin yakaladığı değişiklikler: yeni ödev/duyuru, tarihi değişen, kaldırılan, girilen not (--all, --days, --course).",
    "brief": "Günlük özet: yaklaşan teslim ve sınavlar, gecikenler, görülmemiş değişiklikler, veri tazeliği (--model, --notify).",
    "course": "Bir dersin her şeyi: hoca/TA, notlar, yaklaşanlar, son eklenenler, gruplarım.",
    "people": "Katılımcılar: bir dersin listesi ya da ad/e-posta araması (--role kadro|öğrenci).",
    "person": "Tek kişinin profili; --refresh Moodle'dan şimdi tazeler.",
    "mail": "Okul maili (lokal kopya): son mailler, arama (--course, --days), --show ID tek mail; --important önemliler, --triage süz; --setup giriş. Salt okunur, göndermez.",
    "grades": "Notlar ders ders: ODTÜClass not defteri esas, SAIS notu yalnızca Moodle’da karşılığı yoksa; -g yalnızca notlananlar.",
    "draft": "Mail yanıtı taslağı: odtu draft MAIL_ID NİYET; model yazar, lokal kaydedilir, --copy panoya. Göndermez.",
    "search": "Lokal depoda kelime araması: ödev, duyuru, dosya başlık/açıklamaları ve kişiler.",
    "features": "Bu listeyi gösterir.",
    "sais": "SAIS (öğrenci bilgi sistemi): komutsuz özet (CGPA, bugün/yarın dersler, sınavlar); login, import, sync, status, logout, install-browser.",
    "gpa": "SAIS GPA/CGPA: genel durum (CGPA, onur durumu, sıralama), dönem dönem GPA, yandal ortalaması; --letters harf notları; --if senaryo.",
    "exams": "Final takvimi (SAIS): tarih, saat, derslik; aynı gün sınav ve sınav öncesi teslim uyarısı.",
    "attendance": "Devam: syllabus sınırları (ders/lab ayrı, saat ya da yüzde), kalan pay ve durum (ok/warning/critical/exceeded); ders verilirse oturum oturum.",
    "program": "SAIS haftalık ders programı; gün verilirse (bugün, yarın, pazartesi …) yalnızca o gün.",
    "syllabus": "ODTÜClass'taki syllabus dosyasından: ağırlıklar, devam ve NA kuralları, çelişkiler, haftalık konular.",
    "grade": "Not hesabı: ağırlıklarla toplanan puan, hedef için kalanlardan/finalden gereken not, FZ durumu; --from-moodle Moodle syllabus'ını okur, --set elle not.",
    "calendar": "Takvim dosyası (.ics): ders programı, sınavlar, teslimler; sync'ten sonra kendiliğinden tazelenir.",
    "schedule": "Arka plan işlerini (sync ve sabah özeti; launchd, Görev Zamanlayıcı ya da systemd) kurar, kaldırır, durumunu gösterir.",
    "download": "Bir dosyayı, klasörü ya da ödev eklerini Moodle'dan indirir (~/Downloads/ODTU/<ders>/).",
    "submit": "Ödeve dosya yükler; önce tam planı gösterip onay ister, gerekirse ayrıca 'gönder' onayı.",
    "model": "Model seçimi ve API key'leri: yerel Ollama ya da OpenAI, Gemini, Anthropic, OpenRouter (use, key, forget, status).",
    "ask": "Lokal veri üzerinde soru-cevap; model yerel (Ollama) ya da onaylı bir bulut sağlayıcı.",
    "mcp": "MCP sunucusu (stdio): Claude, Antigravity gibi istemciler lokal veriyi okur; `mcp install` istemciye kaydeder.",
}

DATA_SOURCES: list[dict[str, Any]] = [
    {"source": "Moodle", "status": "açık",
     "data": ["ödevler (açıklama, son tarih, teslim durumu)", "quizler", "duyurular",
              "dosya, klasör, bağlantı ve sayfalar", "not defteri (kalemler, ders toplamı, hoca yorumu)",
              "hoca ve asistanlar", "katılımcı listesi (ad, e-posta, rol, grup, profil alanları)",
              "katılımcı sayıları (rol başına)", "gruplarım",
              "syllabus dosyası: sync'te ayrıştırılır (ağırlıklar, devam ve FZ puan kuralları); kurallar için "
              "SAIS'ten önce gelir, değişince syllabus_changed"]},
    {"source": "SAIS", "status": "açık (`odtu sais login`: giriş elle; araç 'Student Information' sayfasını bir kez "
                                  "okur, arka planda SAIS'e istek atmaz)",
     "data": ["GPA, CGPA, onur durumu, dönem dönem GPA ve harf notları", "yandal/ÇAP transkripti ve ayrı ortalaması",
              "bölüm sıralaması (SAIS gösteriyorsa)", "final sınavı takvimi (I. ve II. oturum, derslik)",
              "haftalık ders programı (derslik)", "müfredat (dönem dönem zorunlu ve seçmeli yuvalar, kalanlar)"]},
    {"source": "Okul maili", "status": "açık (IMAP, salt okunur; `odtu mail --setup` ile)",
     "data": ["gelen kutusu: gönderen, alıcılar, konu, tarih, düz metin gövde, ek adları (ekler indirilmez)",
              "ders eşleştirmesi: konudaki/gövdedeki ders kodu, hoca adı, Moodle bildirim satırı",
              "süzme: kategori, önem, yanıt bekliyor, yapılacak iş (action_needed); kural + isteğe bağlı model",
              "hoca maillerinden görev ve ders/lab iptalleri (get_week, list_upcoming, get_schedule)",
              "yanıt taslakları (lokal; [mail] server_drafts=true ise sunucudaki Taslaklar klasörüne de)",
              "ilk sync son 30 gün, sonra yalnızca yeni mailler"]},
]

STARS_LOGIN_MANUAL = ("SAIS'e araç kendisi giriş yapmaz: giriş penceresinde kullanıcı adı ve şifreyi kullanıcı girer; "
                      "araç yalnızca açılan 'Student Information' sayfasını okur, form göndermez.")
STARS_LOGIN_AUTO = STARS_LOGIN_MANUAL
STARS_LOGIN_UNKNOWN = STARS_LOGIN_MANUAL

LIMITS = [
    "Moodle'a tek yazma: onaylı ödev teslimi (her seferinde tam plan + onay; foruma yazmaz, mesaj göndermez).",
    "Süreli ödevler buradan teslim edilmez (Moodle sayacını başlatmamak için).",
    "Not hesabı (`odtu grade`) bizim hesabımızdır: syllabus ağırlıkları + tahminle eşleşen notlar (her eşleşmede güven ve gerekçe; elle: `--map`). Syllabus'ta harf tablosu varsa (ör. '70-74 B') hedefler harf olarak verilebilir ve varsayılan hedefler harf sınırlarıdır; yoksa hedefler yüzdedir. Sınır puanının hangi harfe dahil olduğu yazmıyorsa alt sınır dahil sayılır (boundary_rule).",
    "Moodle syllabus'ından ağırlık (`grade --from-moodle`): dosya Moodle'dan indirilir; model ayarlıysa metni model okur (uzak modelse metin oraya gider), yoksa kurallı ayrıştırıcı; kaydetmeden önce onay ister.",
    "Devam kuralları ODTÜClass syllabus'ından; SAIS devam kaydı tutmadığı için kaçırılan saat bilinmez.",
    "ODTÜClass her dönem ayrı adreste (odtuclass2026f…); adres tarihten seçilir, yaz okulunda [moodle] base_url yazılmalı.",
    "Okul maili okunurken hiçbir şey değişmez (okundu işareti dahil); mail gönderilmez, silinmez, taşınmaz. Tek yazma, açıkça açılırsa ([mail] server_drafts=true) taslağın Taslaklar klasörüne eklenmesidir; göndermek kullanıcının işidir.",
    "Doğrulama/giriş kodları mail önizlemesinde ve gövdesinde maskelenir.",
    "search_local yalnızca senkronize edilmiş veride arar.",
]


def build_features(tools: Iterable[Any], live: set[str] | frozenset[str] = frozenset(), *,
                   stars_auto_login: bool | None = None) -> dict[str, Any]:
    """`tools`: bu istemcide çağrılabilen tool'lar (ad + açıklama taşıyan nesneler; registry ya da MCP listesi).

    `live`: Moodle'a canlı giden tool adları. Sınırlar metnindeki canlı tool listesi de buradan üretilir.
    """
    tools = list(tools)
    names = {t.name for t in tools}
    live_names = sorted(t.name for t in tools if t.name in live or getattr(t, "live", False))
    # Giriş metni gerçek ayardan (madde 11e): sabit "araç giriş yapmaz" cümlesi otomatik girişle çelişiyordu.
    login = {True: STARS_LOGIN_AUTO, False: STARS_LOGIN_MANUAL}.get(stars_auto_login, STARS_LOGIN_UNKNOWN)
    limits = [login, *LIMITS, "Moodle'a canlı giden tool'lar: " + (", ".join(live_names) or "yok")
              + "; geri kalan her şey lokal depodan."]
    if "submit_assignment" not in names:
        limits.append("Ödev teslimi bu istemcide yok (submit_assignment yalnızca terminalde `odtu submit` / "
                      "`odtu ask` ile, tam plan ve onayla).")
    return {
        "tools": [{"name": t.name, "description": t.description,
                   **({"live": "canlı (Moodle'a gider)"} if t.name in live_names else {})} for t in tools],
        "commands": [{"name": f"odtu {k}", "description": v} for k, v in COMMANDS.items()],
        "data_sources": DATA_SOURCES,
        "limits": limits,
    }

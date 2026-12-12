"""Moodle web servis fonksiyonlarının izin listeleri. Tek kaynak burasıdır.

Bilkent'te öğrenci token'ı 437 fonksiyona erişebiliyor; aralarında ödev teslimi,
foruma yazma, mesaj gönderme ve web oturumu açma da var. Bu yüzden istemci
yalnızca aşağıdaki sabit listelerdeki fonksiyonları çağırır:

- READ_FUNCTIONS  → `MoodleClient.call()` (okuma yolu)
- WRITE_FUNCTIONS → `MoodleClient.write()` (ayrı yazma yolu; her çağrıda
  kullanıcı onay geri çağrısı zorunlu)
- WRITE_ENDPOINTS → `MoodleClient.upload_draft()` (wsfunction olmayan yazma
  uçları; aynı onay kuralı)

Dosya indirme (`webservice/pluginfile.php`) Moodle'da durum değiştirmez; bir
wsfunction değildir ve yalnızca `MoodleClient.download()` kullanır.

Listeler yalnızca bu dosyada değişir. Üretim kodunda bunları genişleten bir
parametre ya da enjeksiyon noktası yoktur; testler monkeypatch kullanır.

Agent'a hiçbir zaman "genel Moodle fonksiyonu çağır" türü bir tool verilmez.
Her tool tek bir iş yapar; Moodle'a canlı giden dar yollar yalnızca
connectors/moodle_live.py'dedir (kural 2a).
"""

from __future__ import annotations

import re

# Okuma yolu: sync, doctor --probe ve doctor --shapes'in çağırdıkları.
# Buraya eklenen her fonksiyonun Moodle'da hiçbir durum değiştirmediğinden
# (görüntüleme/okundu kaydı dahil) emin olunmalı.
READ_FUNCTIONS: frozenset[str] = frozenset({
    "core_webservice_get_site_info",
    "core_enrol_get_users_courses",
    "core_course_get_contents",
    "mod_assign_get_assignments",
    "mod_assign_get_submission_status",
    "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions",
    "mod_quiz_get_quizzes_by_courses",
    # Adım 3 (MOODLE_501_STABLE kaynağı okundu, 2026-11-10): hiçbiri event
    # tetiklemiyor, görüntüleme/tamamlanma/okundu kaydı yazmıyor.
    # - gradereport_user_get_grade_items: grade_report_viewed event'i yalnızca
    #   gradereport_user_view_grade_report'ta. Tek yan etki
    #   grade_regrade_final_grades(): bekleyen notları yeniden hesaplar (not
    #   sayfası açılınca da olan iç hesap; kullanıcıya görünür durum değil).
    "gradereport_user_get_grade_items",
    "core_completion_get_activities_completion_status",
    # options[userfields] ile yalnızca id,fullname,roles istenir. Ayrı gruplu
    # derslerde yalnızca öğrencinin kendi grubundakiler döner.
    "core_enrol_get_enrolled_users",
    # courseid=0: öğrencinin tüm derslerindeki kendi grupları, tek istek.
    "core_group_get_course_user_groups",
    # Adım 4 (MOODLE_501_STABLE kaynağı okundu, 2026-11-10):
    # - core_user_get_course_user_profiles, core_enrol_search_users: yalnızca
    #   yetki kontrolü + user_get_user_details(); event, kayıt yazımı yok.
    #   (user_list_view'daki event bu yolda çağrılmıyor.)
    # - core_message_get_member_info: yetki kontrolü + okuma.
    # - core_search_get_results, core_search_get_search_areas_list: event yok.
    #   Tek yazım manager::instance()'taki set_config('lastschemacheck'): arama
    #   motorunun en çok 10 dakikada bir tuttuğu iç kayıt, kullanıcıya görünür
    #   durum değil. Görüntüleme kaydı yazan core_search_view_results _VIEW_RE
    #   ile zaten yasak.
    "core_user_get_course_user_profiles",
    "core_enrol_search_users",
    "core_message_get_member_info",
    "core_search_get_results",
    "core_search_get_search_areas_list",
    # Yalnızca doctor --probe'un denedikleri:
    "core_calendar_get_action_events_by_timesort",
    "core_course_get_updates_since",
    "mod_resource_get_resources_by_courses",
    "mod_folder_get_folders_by_courses",
    "mod_url_get_urls_by_courses",
    "mod_page_get_pages_by_courses",
    "core_course_get_enrolled_courses_by_timeline_classification",
    # BİLEREK YOK: core_calendar_get_calendar_{upcoming,day,monthly}_view —
    # salt okuma olsalar da adları "_view" ile bitiyor; yasak deseni dar tutup
    # istisna açmak yerine kullanmıyoruz (takvim için action_events yeterli).
    # BİLEREK YOK: mod_forum_get_discussion_posts — sync kullanmıyor ve
    # gönderileri okundu olarak işaretleyip işaretlemediği doğrulanmadı.
})

# Yazma yolu: yalnızca onaylı ödev teslimi (Kemal'in kararı, 2026-11-10).
# Kural: model yazmayı yürütmez. Teslim planını kod kurar, öğrenci tam içeriği
# (dosya yolu, boyut, SHA-256, ders, ödev, son tarih) görüp onaylar, isteği düz
# kod atar. Ayrıntı: connectors/moodle_submit.py.
# BİLEREK YOK: mod_assign_start_submission (süreli ödevde sayacı başlatır),
# mod_assign_remove_submission, not/kilit fonksiyonları, forum ve mesaj yazımı.
WRITE_FUNCTIONS: frozenset[str] = frozenset({
    "mod_assign_save_submission",      # taslak alanındaki dosyaları teslime bağlar
    "mod_assign_submit_for_grading",   # taslağı notlandırmaya gönderir (geri alınamaz)
    "core_files_delete_draft_files",   # yarıda kalan yüklemenin taslağını temizler
})

# wsfunction olmayan yazma uçları. Taslak alanına dosya yükler (öğrenciye özel,
# hocaya görünmez; teslime ancak mod_assign_save_submission ile bağlanır).
UPLOAD_ENDPOINT = "webservice/upload.php"
WRITE_ENDPOINTS: frozenset[str] = frozenset({UPLOAD_ENDPOINT})

# İki listeye de HİÇBİR ZAMAN girmeyenler.
FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset({
    # Tarayıcıda oturum açan anahtar üretir; token'dan daha güçlü.
    "tool_mobile_get_autologin_key",
    # Toplu çağrı sarmalayıcısı: içine istediği fonksiyonu alır, listeyi baypas eder.
    "tool_mobile_call_external_functions",
    # Yeni token / gizli anahtar döndürenler.
    "tool_mobile_get_tokens_for_qr_login",
    "core_calendar_get_calendar_export_token",
    "tiny_premium_get_api_key",
})

# *_view_* ve *_viewed fonksiyonları Moodle'a görüntüleme olayı ve tamamlanma
# kaydı yazar (ör. mod_resource_view_resource dersi "tamamlandı" işaretleyebilir).
_VIEW_RE = re.compile(r"_view(ed)?(_|$)")


def is_forbidden(name: str) -> bool:
    return name in FORBIDDEN_FUNCTIONS or bool(_VIEW_RE.search(name))


def is_readable(name: str) -> bool:
    return name in READ_FUNCTIONS and not is_forbidden(name)


def is_writable(name: str) -> bool:
    return name in WRITE_FUNCTIONS and not is_forbidden(name)


def is_endpoint_writable(path: str) -> bool:
    return path in WRITE_ENDPOINTS


def check_invariants(read: frozenset[str], write: frozenset[str]) -> None:
    overlap = read & write
    if overlap:
        raise RuntimeError(f"okuma ve yazma listeleri kesişiyor: {sorted(overlap)}")
    bad = sorted(n for n in read | write if is_forbidden(n))
    if bad:
        raise RuntimeError(f"yasaklı fonksiyon listede: {bad}")


check_invariants(READ_FUNCTIONS, WRITE_FUNCTIONS)

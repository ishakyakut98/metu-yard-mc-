"""Kural 2a: agent'ın Moodle'a canlı gidebildiği dar yollar.

1. Tek kişi profilini tazelemek (`refresh_person`).
2. Bir kaydın dosyalarını diske indirmek (`download_item`, connectors/moodle_files.py).
3. Onaylı ödev teslimi (`submit_assignment`, connectors/moodle_submit.py); yazmalar
   `MoodleClient.write/upload_draft` kapılarından ve öğrencinin onayından geçer.

Kemal'in onayı (2026-11-10). Kural 2'nin (tool'lar yalnızca lokal depoyu okur)
dar istisnası:
- Yalnızca `LIVE_FUNCTIONS`'taki iki okuma fonksiyonu çağrılır; ikisi de
  `READ_FUNCTIONS`'ta olmalı (import anında doğrulanır). Liste yalnızca bu
  dosyada değişir; genişleten parametre yoktur, testler monkeypatch kullanır.
- Model Moodle id'si veremez: yalnızca roster'daki bir kişinin lokal id'sini
  verir. Hedef (userid, ortak ders) depodan çözülür.
- Sonuç önce depoya yazılır, tool depodan okuyup döner.
- Bir `ask` çalışmasında en çok `MAX_REFRESHES` tazeleme (her biri 2 istek),
  `MAX_DOWNLOADS` indirme ve `MAX_SUBMISSIONS` teslim.
"""

from __future__ import annotations

from datetime import timedelta

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from odtu_asistan.connectors import moodle_files, moodle_functions, moodle_submit
from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.connectors.moodle_files import DownloadResult, FilesError
from odtu_asistan.connectors.moodle_people import parse_user
from odtu_asistan.connectors.moodle_submit import ConfirmUI, SubmissionPlan, SubmitError, SubmitOutcome
from odtu_asistan.connectors.moodle_sync import USERID_META, person_record
from odtu_asistan.store import read
from odtu_asistan.store.repo import LiveProfile, Store
from odtu_asistan.timeutil import Clock, to_iso, utc_now

PROFILE_FN = "core_user_get_course_user_profiles"
MEMBER_FN = "core_message_get_member_info"
LIVE_FUNCTIONS: frozenset[str] = frozenset({
    PROFILE_FN, MEMBER_FN,
    moodle_files.CONTENTS_FN, moodle_files.ASSIGNMENTS_FN, moodle_submit.STATUS_FN,
})
MAX_REFRESHES = 3
MAX_DOWNLOADS = 3
MAX_SUBMISSIONS = 1
# MCP: sunucu Desktop açık kaldıkça yaşar; bütçe "çalışma" yerine kayan pencerede sayılır.
MCP_WINDOW_MINUTES = 10
# MCP'de indirme sınırsız (Kemal'in kararı, 2026-11-13): unlimited_downloads=True.
# Moodle'da "sunucu saat dilimini kullan".
_SERVER_TZ = "99"

_bad = sorted(f for f in LIVE_FUNCTIONS if not moodle_functions.is_readable(f))
if _bad:
    raise RuntimeError(f"canlı fonksiyonlar okuma listesinde değil: {_bad}")


class LiveError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LiveMoodle:
    def __init__(self, client: MoodleClient, store: Store, *, clock: Clock = utc_now,
                 window: timedelta | None = None, max_downloads: int | None = None,
                 unlimited_downloads: bool = False) -> None:
        """max_downloads=None: MAX_DOWNLOADS; unlimited_downloads=True: indirme sınırı yok (MCP)."""
        self._client = client
        self._store = store
        self._clock = clock
        self._window = window
        self._max_downloads = max_downloads
        self._unlimited_downloads = unlimited_downloads
        self._window_start = clock()
        self._used = 0
        self._downloads = 0
        self._submissions = 0

    def _roll(self) -> None:
        """window verilmişse (MCP) süre dolunca sayaçlar sıfırlanır; ask'ta çalışma başına kalır."""
        now = self._clock()
        if self._window is not None and now - self._window_start >= self._window:
            self._window_start, self._used, self._downloads, self._submissions = now, 0, 0, 0

    def _budget_msg(self, n: int, what: str) -> str:
        if self._window is None:
            return f"bu çalışmada en çok {n} {what} yapılabilir"
        mins = int(self._window.total_seconds() // 60)
        return f"{mins} dakikada en çok {n} {what} yapılabilir; biraz sonra tekrar dene"

    def _call(self, fn: str, **params: Any) -> Any:
        if fn not in LIVE_FUNCTIONS:  # sabit çağrı anında okunur
            raise LiveError("not_live", f"{fn} canlı çağrı listesinde değil")
        return self._client.call(fn, **params)

    @property
    def used(self) -> int:
        return self._used

    def refresh_person(self, person_id: int) -> None:
        self._roll()
        if self._used >= MAX_REFRESHES:
            raise LiveError("live_budget", f"bu çalışmada en çok {MAX_REFRESHES} kişi tazelenebilir")
        target = read.person_moodle_target(self._store.conn, person_id)
        if target is None:
            raise LiveError("person_not_found", f"{person_id} id'li kişi katılımcı listesinde yok")
        self._used += 1
        uid, cid = target
        try:
            data = self._call(PROFILE_FN, userlist=[{"userid": uid, "courseid": cid}])
        except MoodleError as exc:
            raise LiveError("moodle_error", f"profil alınamadı ({exc.errorcode or 'bağlantı'})") from None
        profile = next((p for p in data if isinstance(p, Mapping) and int(p.get("id") or 0) == uid), None) \
            if isinstance(data, list) else None
        entry = parse_user(profile) if profile is not None else None
        if entry is None:
            raise LiveError("profile_unavailable", "Moodle bu kişinin profilini döndürmedi")

        online, profile_url = None, None
        me = self._store.get_meta(USERID_META)
        if me:
            try:
                info = self._call(MEMBER_FN, referenceuserid=int(me), userids=[uid])
            except MoodleError:
                info = None  # profil yine kaydedilir; çevrimiçi bilgisi bilinmez
            member = next((m for m in info if isinstance(m, Mapping)), None) if isinstance(info, list) else None
            if member is not None:
                online = member.get("isonline") if isinstance(member.get("isonline"), bool) else None
                profile_url = str(member["profileurl"]) if member.get("profileurl") else None

        tz = str(profile.get("timezone") or "") or None
        suspended = profile.get("suspended")
        live = LiveProfile(timezone=None if tz == _SERVER_TZ else tz,
                           suspended=suspended if isinstance(suspended, bool) else None,
                           online=online, profile_url=profile_url)
        with self._store.transaction():
            self._store.update_person_profile(person_id, person_record(entry), live, to_iso(self._clock()))

    # -- dosyalar ve teslim -------------------------------------------------------------

    def _target(self, item_id: int) -> read.ItemTarget:
        target = read.item_moodle_target(self._store.conn, item_id)
        if target is None:
            raise LiveError("item_not_found", f"{item_id} id'li Moodle kaydı yok")
        return target

    def download_item(self, item_id: int, root: Path) -> DownloadResult:
        self._roll()
        limit = self._max_downloads if self._max_downloads is not None else MAX_DOWNLOADS
        if not self._unlimited_downloads and self._downloads >= limit:
            raise LiveError("live_budget", self._budget_msg(limit, "indirme"))
        target = self._target(item_id)
        self._downloads += 1
        try:
            return moodle_files.download_item(self._client, self._call, target, root)
        except FilesError as exc:
            raise LiveError(exc.code, exc.message) from None
        except MoodleError as exc:
            raise LiveError("moodle_error", f"dosya listesi alınamadı ({exc.errorcode or 'bağlantı'})") from None

    def prepare_submission(self, item_id: int, paths: list[str], app_home: Path) -> SubmissionPlan:
        target = self._target(item_id)
        try:
            return moodle_submit.prepare(self._call, target, paths, app_home=app_home,
                                         now_epoch=self._clock().timestamp())
        except SubmitError as exc:
            raise LiveError(exc.code, exc.message) from None
        except MoodleError as exc:
            raise LiveError("moodle_error", f"ödev bilgisi alınamadı ({exc.errorcode or 'bağlantı'})") from None

    def submit(self, plan: SubmissionPlan, ui: ConfirmUI) -> SubmitOutcome:
        self._roll()
        if self._submissions >= MAX_SUBMISSIONS:
            raise LiveError("live_budget", f"bu çalışmada en çok {MAX_SUBMISSIONS} teslim yapılabilir")
        self._submissions += 1
        try:
            return moodle_submit.execute(self._client, self._call, plan, ui)
        except SubmitError as exc:
            raise LiveError(exc.code, exc.message) from None
        except MoodleError as exc:
            raise LiveError("moodle_error", f"Moodle hatası ({exc.errorcode or 'bağlantı'})") from None

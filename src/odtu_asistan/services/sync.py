"""Sync orkestrasyonu: `odtu sync`, `odtu brief --notify` ve launchd aynı yolu kullanır.

Kilit (tek sync), kaynak connector'ları ve sync sonrası bildirim burada. Ekrana
bir şey basmaz; sonucu `SyncOutcome` olarak döner, arayüz kendisi anlatır.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from odtu_asistan.config import Settings, ensure_home
from odtu_asistan.connectors.base import SyncContext, SyncResult
from odtu_asistan.connectors.mail import ImapFactory, MailConnector
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.connectors.sais import (
    SAIS_APPLIED_AT,
    STARS_LOGIN_NOTIFIED,
    apply_sais,
    capture_path,
)
from odtu_asistan.notify import Notifier, notify_changes
from odtu_asistan.scheduling.lock import sync_lock
from odtu_asistan.secrets import IMAP_PASSWORD, SecretStore
from odtu_asistan.services.drafts import pending_server_drafts, push_draft
from odtu_asistan.services.mail_tasks import scan_mails
from odtu_asistan.services.moodle_syllabus import refresh_syllabi
from odtu_asistan.services.syllabus_rules import RuleSet, model_rules, parse_rules
from odtu_asistan.services.triage import run_rules, run_triage
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import Clock, from_iso, to_iso, utc_now

log = logging.getLogger(__name__)

# "SAIS girişi gerekli" bildirimi yalnızca veri bundan eskiyse (not ve sınav takvimi seyrek değişir).
STARS_NOTIFY_AFTER = timedelta(days=7)


def _no_http(_cookies: object = None) -> None:  # eski imza uyumu; SAIS'e arka planda istek atılmaz
    return None

AutoLogin = Callable[[Store], None]


@dataclass
class SyncOutcome:
    locked: bool = False                                     # başka bir sync sürüyordu, hiçbir şey yapılmadı
    results: dict[str, SyncResult] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)  # kaynak → kod (ör. no_token)
    skipped: dict[str, str] = field(default_factory=dict)   # kaynak → neden (fresh, no_session, ...)
    notified: int = 0
    auto_login_failure: str | None = None                   # M2b denendi ama olmadı (kod)

    @property
    def ok(self) -> bool:
        return not self.locked and not self.problems and all(r.ok for r in self.results.values())


def run_sync(settings: Settings, *, secrets: SecretStore, http_factory: Callable[[], httpx.Client],
             notifier: Notifier | None = None, clock: Clock = utc_now, moodle: bool = True,
             stars: str = "auto", background: bool = False,
             stars_http_factory: Callable[..., object] = _no_http,
             auto_login: AutoLogin | None = None, mail: bool = True,
             imap_factory: ImapFactory | None = None, gate: bool = False) -> SyncOutcome:
    """Kilidi alır, kaynakları sync eder; `notifier` verilirse önemli değişiklikleri bildirir.

    `stars`: SAIS (ODTÜ öğrenci bilgi sistemi). SAIS'e arka planda istek atılmaz; `odtu sais login`
    görünür tarayıcıda sayfayı alıp `~/.odtu-asistan/stars/sais.html`'e yazar. "auto": o dosya son
    işlenişten yeniyse işlenir; "force": her durumda yeniden işlenir; "off": atlanır.

    `mail`: `[mail] address` ve keychain'de mail şifresi varsa okul maili salt okunur, artımlı okunur
    (M3). Kurulmamışsa sessizce atlanır; mail hatası diğer kaynakları etkilemez.

    `gate`: zamanlayıcının uyanışı (`odtu sync --background`). Zamanlayıcı sınav günleri için
    `[sync] exam_day_minutes`'ta bir uyanır; sync zamanı gelmediyse (`moodle_due`) hiçbir kaynağa
    istek atılmaz, `skipped["moodle"] = "not_due"` döner.
    """
    auto_login = None  # ODTÜ sürümünde otomatik giriş yok
    ensure_home(settings.home)
    out = SyncOutcome()
    with sync_lock(settings.home) as acquired:
        if not acquired:
            out.locked = True
            return out
        store = Store(connect(settings.db_path))
        if gate and moodle and not moodle_due(settings, store, clock()):
            out.skipped["moodle"] = "not_due"
            return out
        if moodle:
            with http_factory() as http:
                connector = MoodleConnector(settings.moodle_base_url, secrets, http)
                if not connector.client.has_token:
                    out.problems["moodle"] = "no_token"
                else:
                    out.results["moodle"] = connector.sync(SyncContext(
                        store=store, clock=clock,
                        me_ids=tuple(x for x in (settings.me.student_id, settings.stars.username) if x),
                        me_names=settings.me.names,
                        after_index=_syllabus_hook(settings, secrets)))

        reason = _stars_skip_reason(settings, store, clock(), stars, background)
        if reason is None:
            _sync_stars(settings, store, out, clock)
        elif stars == "force":
            out.problems["stars"] = reason
        else:
            out.skipped["stars"] = reason

        if mail:
            _sync_mail(settings, store, secrets, out, clock, imap_factory)

        if out.results:
            # Moodle notu SAIS kopyasından sonra geldiyse eski SAIS olayı yinelenen olarak işaretlenir (madde 1).
            from odtu_asistan.services.grades import reconcile_grade_events

            with store.transaction():
                reconcile_grade_events(store)

        if notifier is not None and settings.notify.enabled:
            out.notified = notify_changes(store, notifier, clock(), settings.timezone)
            _notify_login_needed(settings, store, notifier, clock())
    return out


# Zamanlayıcı birkaç dakika erken uyanabilir; aralığın bu kadarı eksik olsa da sync zamanı gelmiştir.
DUE_SLACK = timedelta(minutes=5)
# Bu pencerede sınav (ya da açılacak quiz) varsa sync exam_day_minutes'ta bir yapılır.
EXAM_LOOKAHEAD = timedelta(hours=24)
EXAM_LOOKBACK = timedelta(hours=3)


def _syllabus_hook(settings: Settings, secrets: SecretStore) -> Callable[[Store, str, bool], dict[str, int]]:
    """Moodle syllabus'ı sync'te ayrıştırılır. Model ayarlıysa önce model denenir; hata kurallıya düşer."""
    parser: Callable[[str], RuleSet] | None = None
    if settings.llm.model:
        def parser(text: str) -> RuleSet:
            from odtu_asistan.harness.llm import (
                OpenAICompatModel,
                make_llm_http_client,
            )

            try:
                with make_llm_http_client(settings.llm) as http:
                    return model_rules(OpenAICompatModel(settings.llm, http, secrets), text)
            except Exception:
                log.info("syllabus: model okuyamadı, kurallı ayrıştırıcı")
                return parse_rules(text)

    def hook(store: Store, now: str, baseline: bool) -> dict[str, int]:
        return refresh_syllabi(store, now, baseline=baseline, parser=parser)

    return hook


def exam_soon(store: Store, now: datetime) -> bool:
    lo, hi = to_iso(now - EXAM_LOOKBACK), to_iso(now + EXAM_LOOKAHEAD)
    row = store.conn.execute(
        """SELECT 1 FROM items WHERE removed_at IS NULL AND (
               (kind = 'exam' AND due_at BETWEEN ? AND ?)
            OR (kind = 'quiz' AND COALESCE(opens_at, due_at) BETWEEN ? AND ?)) LIMIT 1""",
        (lo, hi, lo, hi)).fetchone()
    return row is not None


def moodle_due(settings: Settings, store: Store, now: datetime) -> bool:
    """Arka plan sync'inin zamanı geldi mi: son başarılı sync `interval_minutes`'tan eskiyse,
    ya da sınav yaklaşıyorsa `exam_day_minutes`'tan eskiyse."""
    last = read.freshness(store.conn, "moodle").last_ok_at
    if last is None:
        return True
    age = now - from_iso(last)
    if age >= timedelta(minutes=settings.sync.interval_minutes) - DUE_SLACK:
        return True
    minutes = settings.sync.exam_day_minutes
    return bool(minutes) and age >= timedelta(minutes=minutes) - DUE_SLACK and exam_soon(store, now)


def model_triage_enabled(settings: Settings) -> bool:
    """Model süzmesi sync'te çalışsın mı: model ayarlı VE `[mail] model_triage = true` (varsayılan kapalı)."""
    return bool(settings.llm.model) and settings.mail.model_triage


def _model_triage(settings: Settings, store: Store, secrets: SecretStore) -> None:
    from odtu_asistan.harness.llm import LLMError, OpenAICompatModel, make_llm_http_client

    try:
        with make_llm_http_client(settings.llm) as http:
            out = run_triage(store, OpenAICompatModel(settings.llm, http, secrets), settings.mail.address,
                             settings.me.names)
        if out.model_error:
            log.info("mail süzme: model yarıda kaldı (%s)", out.model_error)
    except LLMError as exc:   # RemoteLLMNotAllowed dahil
        log.info("mail süzme: model çalışmadı (%s); yalnızca kurallar", type(exc).__name__)
        run_rules(store, settings.mail.address, settings.me.names)


def mail_configured(settings: Settings, secrets: SecretStore) -> bool:
    return bool(settings.mail.address) and bool(secrets.get(IMAP_PASSWORD))


def _sync_mail(settings: Settings, store: Store, secrets: SecretStore, out: SyncOutcome, clock: Clock,
               imap_factory: ImapFactory | None) -> None:
    password = secrets.get(IMAP_PASSWORD) if settings.mail.address else None
    if not password or not settings.mail.address:
        return
    connector = MailConnector(settings.mail.address, password, host=settings.mail.imap_host,
                              port=settings.mail.imap_port, imap_factory=imap_factory)
    out.results["mail"] = connector.sync(SyncContext(store=store, clock=clock))
    # Süzme: kurallar her zaman (yerel). Model aşaması yalnızca `[mail] model_triage = true` ise (madde 7);
    # kapalıysa `odtu mail --triage` ile elle.
    try:
        if model_triage_enabled(settings):
            _model_triage(settings, store, secrets)
        else:
            run_rules(store, settings.mail.address, settings.me.names)
    except Exception:
        log.exception("mail süzme çalışmadı")
    # Hoca maillerinden görev/iptal (kural tabanlı; get_week/list_upcoming/get_schedule kullanır).
    try:
        scan_mails(store, settings.timezone, clock())
    except Exception:
        log.exception("mail görev çıkarma çalışmadı")
    # Sunucuya yazılamamış taslaklar (server_drafts açıksa) yeniden denenir. Gönderme yok.
    push = draft_pusher(settings, store, secrets, imap_factory=imap_factory, clock=clock)
    if push is not None:
        for did in pending_server_drafts(store):
            push(did)


def draft_pusher(settings: Settings, store: Store, secrets: SecretStore, *, imap_factory: ImapFactory | None = None,
                 clock: Clock = utc_now) -> Callable[[int], dict[str, str]] | None:
    """`[mail] server_drafts = true` ve IMAP şifresi varsa taslağı Drafts klasörüne yazan çağrı; yoksa None."""
    from keyring.errors import KeyringError

    if not settings.mail.server_drafts or not settings.mail.address:
        return None
    try:
        password = secrets.get(IMAP_PASSWORD)
    except KeyringError:
        return None
    if not password:
        return None
    address = settings.mail.address

    def push(draft_id: int) -> dict[str, str]:
        status = push_draft(store, draft_id, address=address, password=password, host=settings.mail.imap_host,
                            port=settings.mail.imap_port, folder=settings.mail.drafts_folder, now=clock(),
                            imap_factory=imap_factory)
        return {"server_drafts": status}

    return push


def _stars_skip_reason(settings: Settings, store: Store, now: datetime, mode: str,
                       background: bool, *, auto: bool = False) -> str | None:
    if mode == "off":
        return "off"
    path = capture_path(settings)
    if not path.exists():
        return "no_session"
    if mode == "force":
        return None
    applied = store.get_meta(SAIS_APPLIED_AT)
    if applied and from_iso(applied).timestamp() >= int(path.stat().st_mtime):
        return "fresh"
    return None


def _sync_stars(settings: Settings, store: Store, out: SyncOutcome, clock: Clock) -> None:
    html = capture_path(settings).read_text(encoding="utf-8", errors="replace")
    result = apply_sais(store, html, settings.timezone, clock)
    out.results["stars"] = result
    if "parse" in result.errors:
        out.problems["stars"] = "parse"
        return
    with store.transaction():
        store.set_meta(SAIS_APPLIED_AT, to_iso(clock()))


def _notify_login_needed(settings: Settings, store: Store, notifier: Notifier, now: datetime) -> None:
    """SAIS verisi 7 günden eskiyse günde en çok bir bildirim; SAIS hiç okunmadıysa çalmaz."""
    f = read.freshness(store.conn, "stars")
    if f.last_ok_at is None or now - from_iso(f.last_ok_at) <= STARS_NOTIFY_AFTER:
        return
    today = now.astimezone(ZoneInfo(settings.timezone)).date().isoformat()
    if store.get_meta(STARS_LOGIN_NOTIFIED) == today:
        return
    if notifier.send("ODTÜ: SAIS girişi gerekli",
                     "SAIS verisi 7 günden eski; not, sınav ve program tazelenmiyor — `odtu sais login`"):
        with store.transaction():
            store.set_meta(STARS_LOGIN_NOTIFIED, today)


def is_stale(store: Store, source: str, now: datetime, max_age: timedelta) -> bool:
    """Kaynağın son başarılı sync'i `max_age`'den eski mi (ya da hiç yok mu)?"""
    f = read.freshness(store.conn, source)
    return f.last_ok_at is None or now - from_iso(f.last_ok_at) > max_age

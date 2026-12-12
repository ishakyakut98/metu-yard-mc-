"""Ayarlar: dosya yolları ve config.toml.

config.toml gizli bilgi içermez (gizli bilgiler OS keychain'de, bkz. secrets.py).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from odtu_asistan.harness.providers import DEFAULT_PROVIDER, PROVIDERS

HOME_ENV = "ODTU_ASISTAN_HOME"
DEFAULT_HOME = Path.home() / ".odtu-asistan"
# ODTÜClass her dönem ayrı bir adreste: odtuclass2026f (güz), odtuclass2025s (bahar). config.toml'da
# [moodle] base_url yoksa adres bugünün tarihinden seçilir (bkz. odtuclass_url).
DEFAULT_MOODLE_BASE_URL = "auto"
DEFAULT_TIMEZONE = "Europe/Istanbul"
DEFAULT_LLM_BASE_URL = "http://localhost:11434/v1"  # Ollama'nın OpenAI uyumlu ucu
DEFAULT_LLM_TIMEOUT = 120.0
DEFAULT_SYNC_INTERVAL_MINUTES = 120
MIN_SYNC_INTERVAL_MINUTES = 30  # Moodle'a gereksiz yük bindirmemek için alt sınır
# Sınav günü (önümüzdeki 24 saatte sınav varken) arka plan sync aralığı; 0 = kapalı.
DEFAULT_EXAM_DAY_MINUTES = 30
MIN_EXAM_DAY_MINUTES = 15
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / "ODTU"
DEFAULT_STARS_BASE_URL = "https://student.metu.edu.tr"  # SAIS (Öğrenci Bilgi Sistemi)
DEFAULT_SIGNIN_HOST = "login.metu.edu.tr"   # ODTÜ giriş sayfası (yalnızca kayıt amaçlı)
# SAIS oturumu bir saatten kısa sürüyor (2026-11-11: 18:23 giriş, 19:25'te bitmiş); arka plan yalnızca
# bu kadar yeni bir girişle okur, gerisinde istek bile atmaz.
DEFAULT_STARS_SESSION_MINUTES = 40
DEFAULT_BRIEF_TIME = (8, 30)  # sabah özeti, yerel saat
_HHMM_RE = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")


def odtuclass_url(today: "_dt.date | None" = None) -> str:
    """Bugünün dönemi için ODTÜClass adresi: Eylül–Ocak güz (YYYYf), Şubat–Ağustos bahar ((Y-1)s).

    Yaz okulu ayrı bir adreste açılır; o dönemde config.toml'a [moodle] base_url yazılmalı.
    """
    from datetime import date as _date

    d = today or _date.today()
    if d.month >= 9:
        return f"https://odtuclass{d.year}f.metu.edu.tr"
    if d.month == 1:
        return f"https://odtuclass{d.year - 1}f.metu.edu.tr"
    return f"https://odtuclass{d.year - 1}s.metu.edu.tr"


def _moodle_url(value: str) -> str:
    return odtuclass_url() if value in ("", "auto") else value


def imap_login_name(address: str) -> str:
    """ODTÜ IMAP kullanıcı adı: e123456@metu.edu.tr → e123456. Başka alan adları olduğu gibi kalır."""
    local, _, domain = address.partition("@")
    return local if domain.lower() == "metu.edu.tr" else address


@dataclass(frozen=True)
class LlmSettings:
    # Sağlayıcı (harness/providers.py): adres varsayılanı ve key'in keychain'deki yeri.
    provider: str = DEFAULT_PROVIDER
    # config.toml'da base_url yoksa sağlayıcının adresi kullanılır.
    base_url: str = DEFAULT_LLM_BASE_URL
    # Varsayılan model yok: kullanıcı config.toml'da [llm] model = "..." yazar.
    model: str | None = None
    # Uzak (localhost dışı) model yalnızca açık onayla: mail ve not verisi dışarı çıkar.
    allow_remote: bool = False
    timeout: float = DEFAULT_LLM_TIMEOUT


@dataclass(frozen=True)
class SyncSettings:
    # launchd arka plan sync aralığı (odtu schedule install).
    interval_minutes: int = DEFAULT_SYNC_INTERVAL_MINUTES
    # Sınav yaklaşınca daha sık (oturma planı genelde sınav sabahı gelir). 0 = kapalı.
    exam_day_minutes: int = DEFAULT_EXAM_DAY_MINUTES

    @property
    def tick_minutes(self) -> int:
        """Zamanlayıcının uyanma aralığı; normal günlerde sync kendini interval_minutes'a kadar atlar."""
        if self.exam_day_minutes and self.exam_day_minutes < self.interval_minutes:
            return self.exam_day_minutes
        return self.interval_minutes


@dataclass(frozen=True)
class MeSettings:
    # Dosya/sayfa metninde aranacak kimlik ("oturma planında benim satırım"). Boşsa SAIS
    # kullanıcı adı ve Moodle kullanıcı adı (sayısalsa) ile Moodle'daki tam ad kullanılır.
    student_id: str | None = None
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotifySettings:
    # macOS bildirimi: arka plan sync'i önemli değişiklik yakalayınca ve sabah özeti.
    enabled: bool = True


@dataclass(frozen=True)
class BriefSettings:
    # launchd'nin `odtu brief --notify`'ı çalıştırdığı saat (yerel).
    hour: int = DEFAULT_BRIEF_TIME[0]
    minute: int = DEFAULT_BRIEF_TIME[1]

    @property
    def time_text(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"


@dataclass(frozen=True)
class StarsSettings:
    base_url: str = DEFAULT_STARS_BASE_URL
    signin_host: str = DEFAULT_SIGNIN_HOST
    # Giriş penceresi için tarayıcı: kurulu Chrome (Playwright tarayıcı indirmesi gerekmez).
    browser_channel: str = "chrome"
    # Girişten sonra oturumun açık sayıldığı süre (dakika). Arka plan yalnızca bu süre içinde okur.
    session_minutes: int = DEFAULT_STARS_SESSION_MINUTES
    # M2b: otomatik giriş, varsayılan kapalı.
    auto_login: bool = False
    username: str | None = None


@dataclass(frozen=True)
class MailSettings:
    # ODTÜ IMAP (imap.metu.edu.tr:993, SSL). Kullanıcı adı adresin @'ten önceki kısmı (e123456).
    address: str | None = None
    imap_host: str = "imap.metu.edu.tr"
    imap_port: int = 993
    # Taslakları sunucudaki Drafts klasörüne de yaz (IMAP APPEND, \Draft). Varsayılan kapalı; gönderme yok.
    server_drafts: bool = False
    drafts_folder: str = "Drafts"
    # Kuralın karar veremediği ya da düşük güvenle karar verdiği mailler sync'te modele gitsin mi (madde 7).
    # Varsayılan kapalı: uzak modelde mail metni dışarı çıkar ([llm] allow_remote da gerekir).
    model_triage: bool = False


def parse_hhmm(value: object) -> tuple[int, int] | None:
    m = _HHMM_RE.match(str(value)) if value is not None else None
    return (int(m.group(1)), int(m.group(2))) if m else None


@dataclass(frozen=True)
class McpSettings:
    # Yanıt boyutu (madde 14): compact (varsayılan) | full. Yalnızca MCP; CLI etkilenmez.
    verbosity: str = "compact"
    # MCP tool açıklamalarının dili (madde 16): tr | en; None = üst düzey `language`.
    description_language: str | None = None


@dataclass(frozen=True)
class Settings:
    home: Path
    moodle_base_url: str = DEFAULT_MOODLE_BASE_URL
    timezone: str = DEFAULT_TIMEZONE
    # Kullanıcıya görünen metinlerin dili (madde 16): tr (varsayılan) | en. config.toml üst düzey `language`.
    language: str = "tr"
    llm: LlmSettings = field(default_factory=LlmSettings)
    sync: SyncSettings = field(default_factory=SyncSettings)
    notify: NotifySettings = field(default_factory=NotifySettings)
    brief: BriefSettings = field(default_factory=BriefSettings)
    stars: StarsSettings = field(default_factory=StarsSettings)
    mail: MailSettings = field(default_factory=MailSettings)
    me: MeSettings = field(default_factory=MeSettings)
    mcp: McpSettings = field(default_factory=McpSettings)
    # İndirilen Moodle dosyaları: <download_dir>/<ders>/... ([files] download_dir)
    download_dir: Path = DEFAULT_DOWNLOAD_DIR
    # Ayar dosyasında tanınmayan anahtarlar; doctor gösterebilsin diye tutulur.
    unknown_keys: tuple[str, ...] = field(default=())

    @property
    def db_path(self) -> Path:
        return self.home / "data.db"

    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def stars_dir(self) -> Path:
        return self.home / "stars"

    @property
    def stars_state_path(self) -> Path:
        # Oturum çerezleri (Playwright storage_state biçimi): oturumla eşdeğer, yalnızca kullanıcı okur.
        return self.stars_dir / "state.json"


def resolve_home() -> Path:
    raw = os.environ.get(HOME_ENV)
    return Path(raw).expanduser() if raw else DEFAULT_HOME


def ensure_home(home: Path) -> Path:
    """Veri dizinini yalnızca kullanıcının okuyabileceği izinlerle oluşturur."""
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


def _lang(value: object, default: str | None) -> str | None:
    text = str(value).strip().lower() if value is not None else ""
    return text if text in ("tr", "en") else default


def load_settings(home: Path | None = None) -> Settings:
    """Ayarları okur ve metin dilini (i18n) ayara göre seçer: her giriş noktası (CLI, MCP, uygulama) buradan geçer."""
    from odtu_asistan import i18n

    settings = _read_settings(home)
    i18n.set_language(settings.language, settings.mcp.description_language)
    return settings


def _read_settings(home: Path | None = None) -> Settings:
    home = home or resolve_home()
    config_path = home / "config.toml"
    data: dict = {}
    if config_path.exists():
        with config_path.open("rb") as f:
            data = tomllib.load(f)

    moodle = data.get("moodle", {}) if isinstance(data.get("moodle"), dict) else {}
    llm = data.get("llm", {}) if isinstance(data.get("llm"), dict) else {}
    sync = data.get("sync", {}) if isinstance(data.get("sync"), dict) else {}
    files = data.get("files", {}) if isinstance(data.get("files"), dict) else {}
    notify = data.get("notify", {}) if isinstance(data.get("notify"), dict) else {}
    brief = data.get("brief", {}) if isinstance(data.get("brief"), dict) else {}
    stars = data.get("stars", {}) if isinstance(data.get("stars"), dict) else {}
    mail = data.get("mail", {}) if isinstance(data.get("mail"), dict) else {}
    me = data.get("me", {}) if isinstance(data.get("me"), dict) else {}
    mcp = data.get("mcp", {}) if isinstance(data.get("mcp"), dict) else {}
    known_top = {"moodle", "timezone", "llm", "sync", "files", "notify", "brief", "stars", "mail", "me", "mcp",
                 "language"}
    exam_minutes = int(sync.get("exam_day_minutes", DEFAULT_EXAM_DAY_MINUTES))
    raw_names = me.get("names", [])
    if isinstance(raw_names, str):
        raw_names = [raw_names]
    unknown = tuple(sorted(k for k in data if k not in known_top))

    provider = str(llm.get("provider") or DEFAULT_PROVIDER).strip().lower()
    preset = PROVIDERS.get(provider)
    base_url = llm.get("base_url") or (preset.base_url if preset else DEFAULT_LLM_BASE_URL)

    return Settings(
        home=home,
        moodle_base_url=_moodle_url(str(moodle.get("base_url", DEFAULT_MOODLE_BASE_URL)).rstrip("/")),
        timezone=str(data.get("timezone", DEFAULT_TIMEZONE)),
        llm=LlmSettings(
            provider=provider,
            base_url=str(base_url).rstrip("/"),
            model=(str(llm["model"]).strip() or None) if llm.get("model") else None,
            allow_remote=llm.get("allow_remote") is True,
            timeout=float(llm.get("timeout", DEFAULT_LLM_TIMEOUT)),
        ),
        sync=SyncSettings(
            interval_minutes=max(MIN_SYNC_INTERVAL_MINUTES,
                                 int(sync.get("interval_minutes", DEFAULT_SYNC_INTERVAL_MINUTES))),
            exam_day_minutes=max(MIN_EXAM_DAY_MINUTES, exam_minutes) if exam_minutes > 0 else 0,
        ),
        notify=NotifySettings(enabled=notify.get("enabled", True) is not False),
        brief=BriefSettings(*(parse_hhmm(brief.get("time")) or DEFAULT_BRIEF_TIME)),
        stars=StarsSettings(
            base_url=str(stars.get("base_url", DEFAULT_STARS_BASE_URL)).rstrip("/"),
            signin_host=str(stars.get("signin_host", DEFAULT_SIGNIN_HOST)),
            browser_channel=str(stars.get("browser_channel", "chrome")),
            session_minutes=max(5, int(stars.get("session_minutes", DEFAULT_STARS_SESSION_MINUTES))),
            auto_login=stars.get("auto_login") is True,
            username=(str(stars["username"]).strip() or None) if stars.get("username") else None,
        ),
        mail=MailSettings(
            address=(str(mail["address"]).strip() or None) if mail.get("address") else None,
            imap_host=str(mail.get("imap_host", "imap.metu.edu.tr")),
            imap_port=int(mail.get("imap_port", 993)),
            server_drafts=mail.get("server_drafts") is True,
            drafts_folder=str(mail.get("drafts_folder", "Drafts")).strip() or "Drafts",
            model_triage=mail.get("model_triage") is True,
        ),
        me=MeSettings(
            student_id=(str(me["student_id"]).strip() or None) if me.get("student_id") else None,
            names=tuple(str(n).strip() for n in raw_names if isinstance(n, str) and n.strip())
            if isinstance(raw_names, list) else (),
        ),
        mcp=McpSettings(
            verbosity=str(mcp.get("verbosity", "compact")).strip().lower()
            if str(mcp.get("verbosity", "compact")).strip().lower() in ("compact", "full") else "compact",
            description_language=_lang(mcp.get("description_language"), None),
        ),
        language=_lang(data.get("language"), "tr") or "tr",
        download_dir=Path(str(files["download_dir"])).expanduser() if files.get("download_dir")
        else DEFAULT_DOWNLOAD_DIR,
        unknown_keys=unknown,
    )


_LLM_HEADER_RE = re.compile(r"^\s*\[\s*llm\s*\]\s*(#.*)?$")
_TABLE_RE = re.compile(r"^\s*\[")
_REPLACED_KEYS_RE = re.compile(r"^\s*(provider|model|base_url|allow_remote)\s*=")


def write_llm_section(config_path: Path, *, provider: str, model: str, allow_remote: bool) -> None:
    """config.toml'da yalnızca [llm] tablosunun provider/model/base_url/allow_remote satırlarını yeniler.

    Diğer tablolar, yorumlar ve [llm] içindeki öteki anahtarlar (ör. timeout) olduğu gibi kalır.
    base_url silinir: adres artık sağlayıcıdan gelir. Dosya atomik ve 0600 izinle yazılır.
    """
    new_lines = [
        f"provider = {json.dumps(provider, ensure_ascii=False)}",
        f"model = {json.dumps(model, ensure_ascii=False)}",
        f"allow_remote = {'true' if allow_remote else 'false'}",
    ]
    old = config_path.read_text(encoding="utf-8").splitlines() if config_path.exists() else []

    out: list[str] = []
    in_llm = found = False
    for line in old:
        if _TABLE_RE.match(line):
            in_llm = bool(_LLM_HEADER_RE.match(line))
            if in_llm and not found:
                found = True
                out.append(line)
                out.extend(new_lines)
                continue
        if in_llm and _REPLACED_KEYS_RE.match(line):
            continue
        out.append(line)
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append("[llm]")
        out.extend(new_lines)

    text = "\n".join(out) + "\n"
    tomllib.loads(text)  # bozuk dosya yazmaktansa hata ver
    ensure_home(config_path.parent)
    fd, tmp = tempfile.mkstemp(dir=config_path.parent, prefix=".config-", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, config_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_table_keys(config_path: Path, table: str, values: dict[str, str | bool | int]) -> None:
    """config.toml'da `[table]` içindeki yalnızca verilen anahtarları yazar/yeniler.

    Diğer tablolar, anahtarlar ve yorumlar korunur. Atomik, 0600.
    """
    def fmt(v: str | bool | int) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, int):
            return str(v)
        return json.dumps(v, ensure_ascii=False)

    header_re = re.compile(r"^\s*\[\s*" + re.escape(table) + r"\s*\]\s*(#.*)?$")
    key_re = re.compile(r"^\s*(" + "|".join(re.escape(k) for k in values) + r")\s*=")
    new_lines = [f"{k} = {fmt(v)}" for k, v in values.items()]
    old = config_path.read_text(encoding="utf-8").splitlines() if config_path.exists() else []
    out: list[str] = []
    in_table = found = False
    for line in old:
        if _TABLE_RE.match(line):
            in_table = bool(header_re.match(line))
            if in_table and not found:
                found = True
                out.append(line)
                out.extend(new_lines)
                continue
        if in_table and key_re.match(line):
            continue
        out.append(line)
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append(f"[{table}]")
        out.extend(new_lines)
    _atomic_write(config_path, "\n".join(out) + "\n")


def _atomic_write(config_path: Path, text: str) -> None:
    tomllib.loads(text)  # bozuk dosya yazmaktansa hata ver
    ensure_home(config_path.parent)
    fd, tmp = tempfile.mkstemp(dir=config_path.parent, prefix=".config-", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, config_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise

"""Moodle dosya içeriği indeksi ve kişisel eşleşme.

Oturma planı, grup listesi gibi bilgiler dosya adında değil içindedir. Sync, ders içeriğinde
gördüğü küçük dosyaları (PDF/DOCX/XLSX/PPTX/CSV/TXT) indirip metne çevirir ve `file_texts`'e
yazar; dosya geçici dizine iner ve hemen silinir, diske kalıcı yazılmaz.

- Parmak izi (`<boyut>:<timemodified>`) değişmeyen dosya yeniden indirilmez.
- Çalışma başına en çok MAX_FILES_PER_RUN dosya / MAX_BYTES_PER_RUN bayt; kalanlar sonraki
  sync'lere kalır (ilk kurulumda backlog birkaç sync'e yayılır). Yeni dosyalar önce.
- Ağ hatası kayıt yazmaz (sonraki sync yeniden dener); bozuk ya da Moodle'ın vermediği dosya
  `error` olarak kalır (parmak izi değişince yeniden denenir).

Kişisel eşleşme: yeni ya da değişmiş metinde (dosya veya sayfa/bölüm/label gövdesi) öğrencinin
numarası ya da adı geçerse `changes`'e `mentions_me` yazılır, satırıyla birlikte. Baseline
yazımlarında (ilk kurulum, yeni ders, backlog) yazılmaz: eski dosyalar için bildirim gelmez.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from odtu_asistan.connectors.moodle import MoodleAPIError, MoodleClient, MoodleError
from odtu_asistan.extract import SUPPORTED, ExtractFailure, extract_text, ocr_available
from odtu_asistan.store.repo import Store
from odtu_asistan.text import fold

SOURCE = "moodle"
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_FILES_PER_RUN = 40
MAX_BYTES_PER_RUN = 150 * 1024 * 1024
TEXT_MAX = 200_000
MIN_TEXT = 20
MAX_MENTIONS = 3
PENDING_META = "file_index_pending"
# İçerik indeksinin (ve bölüm özetlerinin) ilk çalıştığı an. Bundan önce görülmüş kayıtlar
# backlog'dur: metinleri ilk kez okunduğunda "yeni" sayılmaz, bildirim üretmez.
SINCE_META = "content_index_since"
PAUSE_SECONDS = 0.3


@dataclass(frozen=True)
class FileTarget:
    external_id: str
    course_id: int
    fileurl: str
    filename: str
    size: int | None
    timemodified: int

    @property
    def fingerprint(self) -> str:
        return f"{self.size if self.size is not None else '?'}:{self.timemodified}"

    @property
    def suffix(self) -> str:
        return Path(self.filename).suffix.lower()


@dataclass(frozen=True)
class Identity:
    ids: tuple[str, ...] = ()
    names: tuple[tuple[str, ...], ...] = ()   # fold edilmiş ad parçaları (en az iki)

    @property
    def empty(self) -> bool:
        return not self.ids and not self.names

    @classmethod
    def build(cls, ids: Iterable[str | None], names: Iterable[str | None]) -> Identity:
        clean_ids: list[str] = []
        for raw in ids:
            s = (raw or "").strip()
            if s.isdigit() and len(s) >= 5 and s not in clean_ids:
                clean_ids.append(s)
        clean_names: list[tuple[str, ...]] = []
        for raw in names:
            words = re.findall(r"\w+", fold(raw or ""))
            words = [w for w in words if not w.isdigit()]
            if len(words) >= 2:
                key = (words[0], words[-1])  # ara adlar plandan çoğu zaman düşer
                if key not in clean_names:
                    clean_names.append(key)
        return cls(tuple(clean_ids), tuple(clean_names))


@dataclass
class IndexStats:
    indexed: int = 0
    pending: int = 0
    failed: int = 0
    requests: int = 0
    mentions: int = 0
    errors: list[str] = field(default_factory=list)


# -- kişisel eşleşme ------------------------------------------------------------------------

def find_mentions(text: str, me: Identity, limit: int = MAX_MENTIONS) -> list[dict[str, str]]:
    """Kimliğin geçtiği satırlar: {"line": ..., "header": ...}. Tablo satırında (tab'lı) üstteki
    başlık satırı da verilir ki "Lab / Sıra" gibi sütun adları görünsün."""
    if me.empty or not text:
        return []
    id_res = [re.compile(rf"(?<!\d){re.escape(i)}(?!\d)") for i in me.ids]
    found: list[dict[str, str]] = []
    block_head: str | None = None
    for line in text.splitlines():
        if not line.strip():
            block_head = None
            continue
        if block_head is None:
            block_head = line
        hit = any(r.search(line) for r in id_res)
        if not hit and me.names:
            words = set(re.findall(r"\w+", fold(line)))
            hit = any(all(w in words for w in name) for name in me.names)
        if not hit:
            continue
        view = {"line": line.replace("\t", " | ")[:300]}
        if "\t" in line and block_head is not line and "\t" in block_head:
            view["header"] = block_head.replace("\t", " | ")[:300]
        if view not in found:
            found.append(view)
        if len(found) >= limit:
            break
    return found


def record_mentions(store: Store, now: str, me: Identity, item_id: int, course_id: int | None,
                    text: str) -> int:
    """Eşleşen satırları `mentions_me` olarak yazar; aynı kayıt için aynı satır tekrar yazılmaz."""
    n = 0
    known = store.mention_lines(item_id)
    for m in find_mentions(text, me):
        if m["line"] in known:
            continue
        store.record_change(now, source=SOURCE, entity="item", entity_id=item_id, course_id=course_id,
                            kind="mentions_me", new=m)
        known.add(m["line"])
        n += 1
    return n


# -- indeks --------------------------------------------------------------------------------

def _clip(text: str) -> str:
    return text[:TEXT_MAX]


def index_files(client: MoodleClient, store: Store, targets: list[FileTarget], now: str, *,
                me: Identity, baseline: bool, sleep: Callable[[float], None] | None = None) -> IndexStats:
    """Yeni/değişmiş dosyaların metnini çıkarır. Çağıran işlem açmaz; her dosya kendi yazımıdır."""
    stats = IndexStats()
    ids: dict[str, int] = {}
    for t in targets:
        item_id = store.item_id(SOURCE, t.external_id)
        if item_id is not None:
            ids[t.external_id] = item_id
    since = store.get_meta(SINCE_META)
    if since is None:
        since = now
        store.set_meta(SINCE_META, now)
    known = store.file_text_fingerprints(ids.values())

    ocr = ocr_available()

    def needed(t: FileTarget) -> bool:
        prev = known.get(ids[t.external_id])
        if prev is None or prev[0] != t.fingerprint:
            return True
        if prev[1] == "no_text" and t.suffix == ".pdf" and ocr and prev[2] is None:
            return True   # OCR eki sonradan kuruldu: taranmış PDF bir kez OCR ile denenir
        return prev[1] == "unsupported" and t.suffix in SUPPORTED   # yeni sürüm bu türü okuyabiliyor

    todo = [t for t in targets if t.external_id in ids and needed(t)]
    todo.sort(key=lambda t: t.timemodified, reverse=True)

    budget_files, budget_bytes = MAX_FILES_PER_RUN, MAX_BYTES_PER_RUN
    with tempfile.TemporaryDirectory(prefix="bilkent-index-") as tmp:
        for t in todo:
            item_id = ids[t.external_id]
            previous = item_id in known and known[item_id][1] != "unsupported"
            if t.suffix not in SUPPORTED:
                store.set_file_text(item_id, t.fingerprint, "unsupported", None, now)
                continue
            if t.size is not None and t.size > MAX_FILE_BYTES:
                store.set_file_text(item_id, t.fingerprint, "too_large", None, now)
                continue
            if budget_files <= 0 or (t.size or 0) > budget_bytes:
                stats.pending += 1
                continue
            dest = Path(tmp) / f"f{item_id}{t.suffix}"
            if stats.requests and sleep is not None:
                sleep(PAUSE_SECONDS)
            stats.requests += 1
            budget_files -= 1
            try:
                n = client.download(t.fileurl, dest, expected_size=t.size)
            except MoodleAPIError as exc:
                # Moodle dosyayı vermiyor (filenotfound, erişim yok): aynı parmak iziyle yeniden denenmez.
                stats.errors.append(f"pluginfile:{exc.errorcode or 'api'}")
                store.set_file_text(item_id, t.fingerprint, "error", None, now)
                continue
            except MoodleError as exc:
                # Ağ/zaman aşımı/eksik indirme: kayıt yazılmaz, sonraki sync yeniden dener.
                stats.failed += 1
                stats.errors.append(f"pluginfile:{exc.errorcode or 'transport'}")
                continue
            budget_bytes -= n
            try:
                extracted, method = extract_text(dest, ocr=ocr)
                text = _clip(extracted)
            except ExtractFailure:
                store.set_file_text(item_id, t.fingerprint, "error", None, now)
                continue
            except Exception:  # noqa: BLE001 — tek bozuk dosya sync'i düşürmesin
                store.set_file_text(item_id, t.fingerprint, "error", None, now)
                continue
            finally:
                dest.unlink(missing_ok=True)
            status = "ok" if len(text) >= MIN_TEXT else "no_text"
            store.set_file_text(item_id, t.fingerprint, status, text if status == "ok" else None, now, method)
            stats.indexed += 1
            # Backlog (indeks başlamadan önce görülmüş, hiç okunmamış dosya) bildirim üretmez.
            first_seen, item_baseline = store.item_first_seen(item_id)
            fresh = previous or (not item_baseline and first_seen is not None and first_seen >= since)
            if status == "ok" and not baseline and fresh and not me.empty:
                stats.mentions += record_mentions(store, now, me, item_id, t.course_id, text)
    store.set_meta(PENDING_META, str(stats.pending + stats.failed))
    return stats

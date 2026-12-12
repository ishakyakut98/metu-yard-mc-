"""Moodle dosyalarını diske indirme (Kemal'in kararı, 2026-11-10).

- Hangi dosyaların indirileceği lokal kayıttan (items) çözülür, dosya adresleri
  canlı alınır: `cm:<cmid>` (dosya/klasör) ve klasör içi dosya için
  `core_course_get_contents`, `assign:<aid>` için `mod_assign_get_assignments`
  (ödev ekleri). Okumalar çağıranın verdiği `call` ile yapılır; böylece
  moodle_live'ın LIVE_FUNCTIONS kapısı geçerli kalır.
- Hedef: `<kök>/<ders>/<klasör ya da ödev adı>/<alt yol>/<dosya>`. Her parça
  temizlenir (ayraç, `..`, baştaki nokta, kontrol karakteri yok) ve sonuç kökün
  dışına çıkamaz. Dosya ve klasör adları dış içeriktir.
- Aynı ad ve aynı boyutta dosya varsa atlanır; boyut farklıysa `ad (2).uzantı`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.store.read import ItemTarget

CONTENTS_FN = "core_course_get_contents"
ASSIGNMENTS_FN = "mod_assign_get_assignments"
MAX_FILES_PER_CALL = 50
MAX_BYTES_PER_CALL = 2 * 1024 * 1024 * 1024
_NAME_MAX = 120
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f/\\:]")

Reader = Callable[..., Any]


class FilesError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RemoteFile:
    fileurl: str
    filename: str
    subdir: str          # kökten sonraki göreli yol ("Lab Files/lab1"); dış içerik
    size: int | None


@dataclass
class DownloadResult:
    course: str
    title: str
    folder: Path
    saved: list[tuple[Path, int]] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    truncated: int = 0


# -- ad temizleme ---------------------------------------------------------------

def safe_component(name: str) -> str:
    """Tek bir yol parçası: ayraç/kontrol karakteri yok, baş/son nokta ve boşluk yok."""
    s = _BAD_CHARS.sub("_", str(name)).strip().strip(".").strip()
    if not s:
        return "_"
    if len(s) > _NAME_MAX:
        stem, dot, ext = s.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            s = stem[: _NAME_MAX - len(ext) - 1].rstrip() + "." + ext
        else:
            s = s[:_NAME_MAX].rstrip()
    return s


def safe_target(root: Path, parts: list[str], filename: str) -> Path:
    comps = [safe_component(seg) for p in parts for seg in str(p).split("/") if seg.strip()]
    path = root.joinpath(*comps, safe_component(filename))
    if not path.resolve().is_relative_to(root.resolve()):
        raise FilesError("unsafe_path", "dosya adı indirme klasörünün dışına çıkıyor")
    return path


def _free_name(path: Path, size: int | None) -> tuple[Path, bool]:
    """(hedef, zaten_var). Aynı ad + aynı boyut → zaten var; yoksa ilk boş 'ad (n).uzantı'."""
    candidate = path
    for n in range(2, 1000):
        if not candidate.exists():
            return candidate, False
        if size is not None and candidate.is_file() and candidate.stat().st_size == size:
            return candidate, True
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
    raise FilesError("name_conflict", f"{path.name} için boş ad bulunamadı")


# -- uzak dosyaları çözme -------------------------------------------------------------

def _file_entry(x: Any, subdir: str) -> RemoteFile | None:
    if not isinstance(x, Mapping) or x.get("type", "file") != "file":
        return None
    if x.get("isexternalfile") or not x.get("fileurl") or not x.get("filename"):
        return None
    path = str(x.get("filepath") or "/").strip("/")
    size = x.get("filesize")
    return RemoteFile(fileurl=str(x["fileurl"]), filename=str(x["filename"]),
                      subdir="/".join(p for p in (subdir, path) if p),
                      size=int(size) if isinstance(size, int) else None)


def _module(call: Reader, target: ItemTarget, cmid: int) -> Mapping[str, Any]:
    sections = call(CONTENTS_FN, courseid=target.moodle_course_id,
                    options=[{"name": "cmid", "value": cmid}])
    for section in sections if isinstance(sections, list) else []:
        for mod in (section.get("modules") or []) if isinstance(section, Mapping) else []:
            if isinstance(mod, Mapping) and int(mod.get("id") or 0) == cmid:
                return mod
    raise FilesError("not_found_on_moodle", "bu kayıt Moodle'da artık görünmüyor (silinmiş ya da gizlenmiş olabilir)")


def resolve_files(call: Reader, target: ItemTarget) -> list[RemoteFile]:
    ext = target.external_id
    if ext.startswith("assign:"):
        aid = int(ext.split(":", 1)[1])
        data = call(ASSIGNMENTS_FN, courseids=[target.moodle_course_id])
        for c in (data.get("courses") or []) if isinstance(data, Mapping) else []:
            for a in (c.get("assignments") or []) if isinstance(c, Mapping) else []:
                if isinstance(a, Mapping) and int(a.get("id") or 0) == aid:
                    files = [*(a.get("introattachments") or []), *(a.get("activityattachments") or [])]
                    return [f for x in files if (f := _file_entry(x, target.title))]
        raise FilesError("not_found_on_moodle", "bu ödev Moodle'da artık görünmüyor")

    if not ext.startswith("cm:"):
        raise FilesError("not_downloadable", "bu kayıtta indirilecek dosya yok (duyuru, quiz vb.)")
    head, sep, fpath = ext.partition(":file:")
    cmid = int(head.split(":", 1)[1])
    if sep:  # klasör içi tek dosya
        mod = _module(call, target, cmid)
        for x in mod.get("contents") or []:
            if isinstance(x, Mapping) and f"{x.get('filepath') or '/'}{x.get('filename')}" == fpath:
                f = _file_entry(x, target.parent_title or "")
                if f:
                    return [f]
        raise FilesError("not_found_on_moodle", "bu dosya klasörde artık yok")

    if target.module not in ("resource", "folder"):
        raise FilesError("not_downloadable",
                         f"'{target.module}' türünde indirilecek dosya yok (yalnızca dosya, klasör ve ödev ekleri)")
    mod = _module(call, target, cmid)
    subdir = target.title if target.module == "folder" else ""
    return [f for x in mod.get("contents") or [] if (f := _file_entry(x, subdir))]


# -- indirme ----------------------------------------------------------------------------

def download_item(client: MoodleClient, call: Reader, target: ItemTarget, root: Path) -> DownloadResult:
    files = resolve_files(call, target)
    if not files:
        raise FilesError("no_files", "bu kayıtta indirilebilir dosya yok")
    course_dir = safe_target(root, [], target.course_label)
    shown = target.title if target.module != "file" else (target.parent_title or target.title)
    folder = safe_target(root, [target.course_label], shown) if target.module in ("folder", "file") \
        or target.kind == "assignment" else course_dir
    result = DownloadResult(course=target.course_label, title=target.title, folder=folder)

    if len(files) > MAX_FILES_PER_CALL:
        result.truncated = len(files) - MAX_FILES_PER_CALL
        files = files[:MAX_FILES_PER_CALL]
    total = 0
    for f in files:
        try:
            dest, exists = _free_name(safe_target(root, [target.course_label, f.subdir], f.filename), f.size)
        except FilesError as exc:
            result.failed.append((f.filename, exc.code))
            continue
        if exists:
            result.skipped.append((dest, "already_exists"))
            continue
        if f.size is not None and total + f.size > MAX_BYTES_PER_CALL:
            result.failed.append((f.filename, "call_size_limit"))
            continue
        try:
            n = client.download(f.fileurl, dest, expected_size=f.size)
        except MoodleError as exc:
            result.failed.append((f.filename, exc.errorcode or "transport"))
            continue
        total += n
        result.saved.append((dest, n))
    return result

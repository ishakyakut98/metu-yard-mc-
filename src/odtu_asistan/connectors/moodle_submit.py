"""Onaylı ödev teslimi (Kemal'in kararı, 2026-11-10).

Akış:
1. `prepare` — yalnızca okur. Lokal dosyaları denetler (var mı, normal dosya mı,
   gizli yol ya da uygulama klasörü değil mi; boyut + SHA-256). Moodle'dan
   ödev ayarlarını ve teslim durumunu canlı alır; kurallara uymayan istek daha
   hiçbir yazma olmadan reddedilir.
2. `ConfirmUI.confirm_save` — öğrenci planın tamamını görür. Teslimde dosya
   varsa ne olacağına (koru/değiştir) ÖĞRENCİ karar verir; model veremez.
3. Plana bağlı onaylayıcı: yalnızca plandaki dosyaların yüklenmesine ve bu
   ödevin id'siyle yapılan yazmalara True der. Başka hiçbir istek geçmez.
4. Yükleme (`webservice/upload.php`, tek taslak alanı) → `mod_assign_save_submission`
   → durum yeniden okunup dosya adları/boyutları doğrulanır. Kayıttan önce bir
   adım hata verirse taslak silinir (`core_files_delete_draft_files`).
5. Ödevde taslak açıksa (`submissiondrafts`) notlandırmaya gönderme AYRI bir
   onayla yapılır; geri alınamaz. Taslak kapalıysa (Bilkent'teki 5 ödevin hepsi,
   2026-11-10) kaydetmek zaten teslim etmektir; onay ekranı bunu söyler.

`mod_assign_start_submission` hiç çağrılmaz: süreli ödevler reddedilir.
"""

from __future__ import annotations

import mimetypes
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from odtu_asistan.connectors.moodle import (
    MoodleClient,
    MoodleError,
    UploadRequest,
    WriteRequest,
    file_digest,
)
from odtu_asistan.connectors.moodle_files import ASSIGNMENTS_FN
from odtu_asistan.store.read import ItemTarget

STATUS_FN = "mod_assign_get_submission_status"
SAVE_FN = "mod_assign_save_submission"
FINALISE_FN = "mod_assign_submit_for_grading"
DELETE_DRAFT_FN = "core_files_delete_draft_files"
MAX_NEW_FILES = 20

Reader = Callable[..., Any]

# Moodle dosya türü gruplarının yaygın uzantıları. Yalnızca OLUMLU eşleşme için:
# bir grup burada yoksa ya da uzantı listede değilse dosya reddedilmez,
# "doğrulanamadı" diye gösterilir (son sözü Moodle söyler).
_TYPE_GROUPS: dict[str, frozenset[str]] = {
    "document": frozenset({".doc", ".docx", ".pdf", ".odt", ".rtf", ".txt", ".xls", ".xlsx", ".ppt",
                           ".pptx", ".odp", ".ods", ".csv", ".epub", ".md"}),
    "image": frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".svg", ".webp", ".heic", ".tif", ".tiff"}),
    "video": frozenset({".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".mpg", ".mpeg", ".3gp"}),
    "audio": frozenset({".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma"}),
    "archive": frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".tgz"}),
    "spreadsheet": frozenset({".xls", ".xlsx", ".ods", ".csv"}),
    "presentation": frozenset({".ppt", ".pptx", ".odp", ".key"}),
}


class SubmitError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LocalFile:
    path: Path
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ExistingFile:
    filename: str
    size: int
    fileurl: str


@dataclass(frozen=True)
class SubmissionPlan:
    item_id: int
    assignment_id: int
    course: str
    title: str                       # dış içerik
    due_epoch: int | None
    cutoff_epoch: int | None
    status: str                      # new, draft, submitted, reopened
    new_files: tuple[LocalFile, ...]
    existing: tuple[ExistingFile, ...]
    drafts: bool                     # submissiondrafts: kaydetmek teslim etmek değil
    statement: str | None            # requiresubmissionstatement ise beyan metni
    team: bool
    max_files: int | None
    max_bytes: int | None
    accepted_types: str
    types_unverified: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    approved: bool
    existing: Literal["keep", "replace"] = "replace"


class ConfirmUI(Protocol):
    def confirm_save(self, plan: SubmissionPlan) -> Decision: ...
    def confirm_finalise(self, plan: SubmissionPlan) -> bool: ...


@dataclass
class SubmitOutcome:
    outcome: Literal["cancelled", "draft_saved", "submitted", "saved"]
    status: str | None = None
    files: list[tuple[str, int]] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)


# -- yardımcılar ----------------------------------------------------------------------

def _configs(assign: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    return {(str(c.get("plugin")), str(c.get("name"))): str(c.get("value") or "")
            for c in assign.get("configs") or []
            if isinstance(c, Mapping) and c.get("subtype") == "assignsubmission"}


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _submission_files(status: Mapping[str, Any]) -> list[ExistingFile]:
    sub = (status.get("lastattempt") or {}).get("submission") or {}
    out: list[ExistingFile] = []
    for plugin in sub.get("plugins") or []:
        if not isinstance(plugin, Mapping) or plugin.get("type") != "file":
            continue
        for area in plugin.get("fileareas") or []:
            for f in (area.get("files") or []) if isinstance(area, Mapping) else []:
                if isinstance(f, Mapping) and f.get("filename") and f.get("fileurl"):
                    out.append(ExistingFile(str(f["filename"]), _int(f.get("filesize")), str(f["fileurl"])))
    return out


def _type_check(name: str, accepted: str) -> bool | None:
    """True kabul, False red, None doğrulanamadı."""
    tokens = [t.strip().lower() for t in re.split(r"[,;\s]+", accepted) if t.strip()]
    if not tokens or "*" in tokens:
        return True
    ext = Path(name).suffix.lower()
    mime = (mimetypes.guess_type(name)[0] or "").lower()
    unknown = False
    for t in tokens:
        if t.startswith("."):
            if t == ext:
                return True
        elif "/" in t:
            if t == mime or (t.endswith("/*") and mime.startswith(t[:-1])):
                return True
        elif t in _TYPE_GROUPS:
            if ext in _TYPE_GROUPS[t]:
                return True
            unknown = True  # grup listesi tam değil; red için yetmez
        else:
            unknown = True
    return None if unknown else False


def check_local_file(raw: str, app_home: Path) -> LocalFile:
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise SubmitError("file_not_found", f"dosya bulunamadı: {raw}") from None
    if not resolved.is_file():
        raise SubmitError("not_a_file", f"normal bir dosya değil: {resolved}")
    if any(part.startswith(".") for part in resolved.parts[1:]):
        raise SubmitError("hidden_path", f"gizli dosya ya da gizli klasördeki dosya yüklenmez: {resolved}")
    if resolved.is_relative_to(app_home.expanduser().resolve()):
        raise SubmitError("app_data_path", "uygulamanın kendi veri klasöründen dosya yüklenmez")
    try:
        size, digest = file_digest(resolved)
    except OSError:
        raise SubmitError("unreadable", f"dosya okunamadı: {resolved}") from None
    if size == 0:
        raise SubmitError("empty_file", f"dosya boş: {resolved}")
    return LocalFile(path=resolved, name=resolved.name, size=size, sha256=digest)


# -- 1. plan ---------------------------------------------------------------------------

def prepare(call: Reader, target: ItemTarget, paths: list[str], *, app_home: Path,
            now_epoch: float) -> SubmissionPlan:
    if target.kind != "assignment" or not target.external_id.startswith("assign:"):
        raise SubmitError("not_assignment", "bu kayıt bir ödev değil; get_item/list_upcoming'den ödev id'si verin")
    if target.removed:
        raise SubmitError("assignment_removed", "bu ödev Moodle'dan kaldırılmış")
    if not paths:
        raise SubmitError("no_files", "yüklenecek dosya verilmedi")
    if len(paths) > MAX_NEW_FILES:
        raise SubmitError("too_many_files", f"tek seferde en çok {MAX_NEW_FILES} dosya")
    new = [check_local_file(p, app_home) for p in paths]
    names = Counter(f.name for f in new)
    if dup := [n for n, c in names.items() if c > 1]:
        raise SubmitError("duplicate_name", f"aynı adlı birden çok dosya: {', '.join(dup)}")

    aid = int(target.external_id.split(":", 1)[1])
    data = call(ASSIGNMENTS_FN, courseids=[target.moodle_course_id])
    courses = (data.get("courses") or []) if isinstance(data, Mapping) else []
    assign = next((a for c in courses if isinstance(c, Mapping)
                   for a in (c.get("assignments") or []) if isinstance(a, Mapping) and _int(a.get("id")) == aid),
                  None)
    if assign is None:
        raise SubmitError("not_found_on_moodle", "bu ödev Moodle'da görünmüyor")
    status = call(STATUS_FN, assignid=aid)
    if not isinstance(status, Mapping):
        raise SubmitError("status_unavailable", "teslim durumu alınamadı")
    last = status.get("lastattempt") or {}

    cfg = _configs(assign)
    if cfg.get(("file", "enabled")) != "1":
        raise SubmitError("file_submission_disabled", "bu ödev dosya teslimi kabul etmiyor")
    if _int(assign.get("nosubmissions")):
        raise SubmitError("no_submissions", "bu ödev çevrimiçi teslim kabul etmiyor")
    if last.get("submissionsenabled") is False:
        raise SubmitError("submissions_disabled", "bu ödevde teslim kapalı")
    if last.get("locked"):
        raise SubmitError("locked", "teslim hoca tarafından kilitlenmiş")
    if last.get("canedit") is False:
        raise SubmitError("cannot_edit", "Moodle bu teslimi değiştirmeye izin vermiyor")
    if _int(assign.get("timelimit")) or _int(last.get("timelimit")):
        raise SubmitError("timed_assignment", "süreli ödev: sayacı başlatmamak için buradan teslim edilmez")

    opens = _int(assign.get("allowsubmissionsfromdate"))
    if opens and now_epoch < opens:
        raise SubmitError("not_open", "bu ödev henüz teslime açılmadı")
    cutoff = _int(assign.get("cutoffdate")) or None
    extension = _int(last.get("extensionduedate"))
    if cutoff and now_epoch > cutoff and now_epoch > extension:
        raise SubmitError("cutoff_passed", "son kabul tarihi geçti; Moodle teslim almıyor")

    max_files = _int(cfg.get(("file", "maxfilesubmissions"))) or None
    max_bytes = _int(cfg.get(("file", "maxsubmissionsizebytes"))) or None
    accepted = cfg.get(("file", "filetypeslist"), "")
    if max_files and len(new) > max_files:
        raise SubmitError("too_many_files", f"bu ödev en çok {max_files} dosya kabul ediyor")
    unverified = []
    for f in new:
        if max_bytes and f.size > max_bytes:
            raise SubmitError("file_too_large", f"{f.name} ödevin dosya boyutu sınırını aşıyor")
        ok = _type_check(f.name, accepted)
        if ok is False:
            raise SubmitError("file_type_not_allowed", f"{f.name}: bu ödev yalnızca şunları kabul ediyor: {accepted}")
        if ok is None:
            unverified.append(f.name)

    sub = last.get("submission") or {}
    statement = None
    if _int(assign.get("requiresubmissionstatement")):
        statement = str(assign.get("submissionstatement") or "") or "(Moodle beyan metnini göndermedi)"
    return SubmissionPlan(
        item_id=target.id, assignment_id=aid, course=target.course_label, title=target.title,
        due_epoch=_int(assign.get("duedate")) or None, cutoff_epoch=cutoff,
        status=str(sub.get("status") or "new"), new_files=tuple(new),
        existing=tuple(_submission_files(status)), drafts=bool(_int(assign.get("submissiondrafts"))),
        statement=statement, team=bool(_int(assign.get("teamsubmission"))),
        max_files=max_files, max_bytes=max_bytes, accepted_types=accepted,
        types_unverified=tuple(unverified),
    )


# -- 2-5. yürütme -------------------------------------------------------------------------

class _PlanApproval:
    """Öğrencinin onayladığı plana bağlı onaylayıcı: plan dışı hiçbir isteğe True demez."""

    def __init__(self, assignment_id: int) -> None:
        self.assignment_id = assignment_id
        self.uploads: set[tuple[Path, str, int]] = set()
        self.draft_itemid: int | None = None
        self.finalise_ok = False

    def __call__(self, request: WriteRequest | UploadRequest) -> bool:
        if isinstance(request, UploadRequest):
            return (request.path, request.sha256, request.size) in self.uploads
        params = request.params
        if request.wsfunction == SAVE_FN:
            plugindata = params.get("plugindata") or {}
            return (params.get("assignmentid") == self.assignment_id and self.draft_itemid is not None
                    and plugindata.get("files_filemanager") == self.draft_itemid)
        if request.wsfunction == FINALISE_FN:
            return self.finalise_ok and params.get("assignmentid") == self.assignment_id
        if request.wsfunction == DELETE_DRAFT_FN:
            return self.draft_itemid is not None and params.get("draftitemid") == self.draft_itemid
        return False


def _warnings(result: Any) -> list[str]:
    items = result.get("warnings") if isinstance(result, Mapping) else result
    return [str(w.get("message") or w.get("warningcode") or w) if isinstance(w, Mapping) else str(w)
            for w in items or []] if isinstance(items, list) else []


def _delete_draft(client: MoodleClient, approve: _PlanApproval, itemid: int, names: list[str]) -> None:
    approve.draft_itemid = itemid
    try:
        client.write(WriteRequest(DELETE_DRAFT_FN, {
            "draftitemid": itemid, "files": [{"filepath": "/", "filename": n} for n in names]}), approve)
    except MoodleError:
        pass  # en iyi çaba: Moodle kullanılmayan taslakları kendisi de temizler


def execute(client: MoodleClient, call: Reader, plan: SubmissionPlan, ui: ConfirmUI) -> SubmitOutcome:
    decision = ui.confirm_save(plan)
    if decision.approved is not True:
        return SubmitOutcome(outcome="cancelled", status=plan.status)

    new_names = {f.name for f in plan.new_files}
    keep = decision.existing == "keep"
    kept = [e for e in plan.existing if e.filename not in new_names] if keep else []
    replaced = [e.filename for e in plan.existing if e not in kept]
    if plan.max_files and len(kept) + len(plan.new_files) > plan.max_files:
        raise SubmitError("too_many_files",
                          f"mevcut {len(kept)} dosya korunursa toplam {plan.max_files} sınırı aşılıyor")

    approve = _PlanApproval(plan.assignment_id)
    with tempfile.TemporaryDirectory(prefix="bilkent-submit-") as tmp:
        uploads: list[LocalFile] = []
        for e in kept:  # korunacak dosyalar aynı taslak alanına yeniden yüklenir
            dest = Path(tmp) / f"{len(uploads)}" / e.filename.replace("/", "_")
            try:
                client.download(e.fileurl, dest, expected_size=e.size or None)
                size, digest = file_digest(dest)
            except (MoodleError, OSError):
                raise SubmitError("keep_download_failed",
                                  f"korunacak dosya indirilemedi: {e.filename}; hiçbir şey yüklenmedi") from None
            uploads.append(LocalFile(dest, e.filename, size, digest))
        uploads.extend(plan.new_files)
        approve.uploads = {(f.path, f.sha256, f.size) for f in uploads}

        itemid = 0
        done: list[str] = []
        try:
            for f in uploads:
                entries = client.upload_draft(UploadRequest(f.path, f.name, f.size, f.sha256, itemid), approve)
                got = entries[0]
                itemid = _int(got.get("itemid")) or itemid
                done.append(str(got.get("filename") or f.name))
                if got.get("filename") != f.name:
                    raise SubmitError("upload_renamed", f"Moodle dosyayı farklı adla kaydetti: {f.name}")
            if not itemid:
                raise SubmitError("upload_failed", "Moodle taslak alanı numarası döndürmedi")
            approve.draft_itemid = itemid
            result = client.write(WriteRequest(SAVE_FN, {
                "assignmentid": plan.assignment_id, "plugindata": {"files_filemanager": itemid}}), approve)
            if warns := _warnings(result):
                raise SubmitError("save_rejected", "Moodle teslimi kaydetmedi: " + "; ".join(warns)[:300])
        except (SubmitError, MoodleError) as exc:
            if itemid and done:
                _delete_draft(client, approve, itemid, done)
            if isinstance(exc, SubmitError):
                raise
            raise SubmitError("upload_failed", f"yükleme başarısız ({exc.errorcode or 'bağlantı'}); teslim değişmedi") from None

    expected = Counter((f.name, f.size) for f in uploads)
    status = call(STATUS_FN, assignid=plan.assignment_id)
    got_files = Counter((e.filename, e.size) for e in _submission_files(status if isinstance(status, Mapping) else {}))
    if got_files != expected:
        raise SubmitError("verify_mismatch",
                          "kayıt yapıldı ama Moodle'daki dosyalar beklenenle tutmuyor; Moodle'da kontrol edin")
    state = str(((status.get("lastattempt") or {}).get("submission") or {}).get("status") or "")
    out = SubmitOutcome(outcome="saved", status=state, files=sorted(expected.elements()),
                        kept=[e.filename for e in kept], replaced=replaced)

    if state == "submitted":
        out.outcome = "submitted"
        return out
    if not plan.drafts:
        return out  # taslak kapalı ama durum 'submitted' değil: olduğu gibi raporla
    if ui.confirm_finalise(plan) is not True:
        out.outcome = "draft_saved"
        return out
    approve.finalise_ok = True
    try:
        result = client.write(WriteRequest(FINALISE_FN, {
            "assignmentid": plan.assignment_id, "acceptsubmissionstatement": True}), approve)
    except MoodleError as exc:
        raise SubmitError("finalise_failed",
                          f"dosyalar taslak olarak kaydedildi ama gönderilemedi ({exc.errorcode or 'bağlantı'})") from None
    if warns := _warnings(result):
        raise SubmitError("finalise_rejected",
                          "dosyalar taslak olarak kaydedildi ama Moodle göndermeyi reddetti: " + "; ".join(warns)[:300])
    status = call(STATUS_FN, assignid=plan.assignment_id)
    out.status = str((((status if isinstance(status, Mapping) else {}).get("lastattempt") or {})
                      .get("submission") or {}).get("status") or "")
    out.outcome = "submitted" if out.status == "submitted" else "draft_saved"
    return out

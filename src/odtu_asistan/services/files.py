"""İndirme ve teslim için görünüm modelleri: tool'lar ve CLI aynı sözlükleri kullanır.

Dosya ve ödev adları dış içeriktir (`untrusted_` önekli). Yerel yollar ve
boyutlar koddan gelir.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from odtu_asistan.connectors.moodle_files import DownloadResult
from odtu_asistan.connectors.moodle_submit import SubmissionPlan, SubmitOutcome
from odtu_asistan.services.common import deadline_state, humanize, local_time
from odtu_asistan.timeutil import to_iso

_OUTCOME_NOTE = {
    "cancelled": "Öğrenci onaylamadı; Moodle'a hiçbir şey gönderilmedi.",
    "submitted": "Teslim edildi (Moodle durumu: submitted).",
    "draft_saved": "Dosyalar taslak olarak kaydedildi, notlandırmaya GÖNDERİLMEDİ.",
    "saved": "Dosyalar kaydedildi; Moodle durumu aşağıda.",
}


def human_size(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def download_view(r: DownloadResult) -> dict[str, Any]:
    return {
        "course": r.course,
        "untrusted_title": r.title,
        "folder": str(r.folder),
        "saved": [{"path": str(p), "size": human_size(n)} for p, n in r.saved],
        "skipped": [{"path": str(p), "reason": why} for p, why in r.skipped],
        "failed": [{"untrusted_filename": name, "error": code} for name, code in r.failed],
        "not_attempted": r.truncated,
    }


def _due(epoch: int | None, now: datetime, tz: str, status: str | None = None) -> dict[str, Any]:
    if not epoch:
        return {"due_local": None}
    due = datetime.fromtimestamp(epoch, UTC)
    state = deadline_state({"kind": "assignment", "due_at": to_iso(due), "status": status}, now)
    out: dict[str, Any] = {"due_local": local_time(to_iso(due), tz)}
    out.update({k: v for k, v in state.items() if k in ("remaining", "overdue_by")})
    return out


def plan_view(plan: SubmissionPlan, now: datetime, tz: str) -> dict[str, Any]:
    return {
        "course": plan.course,
        "untrusted_title": plan.title,
        **_due(plan.due_epoch, now, tz, plan.status),
        "status": plan.status,
        "new_files": [{"path": str(f.path), "size": human_size(f.size), "sha256": f.sha256}
                      for f in plan.new_files],
        "existing": [{"untrusted_filename": e.filename, "size": human_size(e.size)} for e in plan.existing],
        "drafts": plan.drafts,
        "untrusted_statement": plan.statement,
        "team": plan.team,
        "accepted_types": plan.accepted_types or "hepsi",
        "types_unverified": list(plan.types_unverified),
    }


def outcome_view(plan: SubmissionPlan, out: SubmitOutcome, now: datetime, tz: str) -> dict[str, Any]:
    return {
        "outcome": out.outcome,
        "note": _OUTCOME_NOTE[out.outcome],
        "moodle_status": out.status,
        "course": plan.course,
        "untrusted_title": plan.title,
        **_due(plan.due_epoch, now, tz, plan.status),
        "files_on_moodle": [{"untrusted_filename": n, "size": human_size(s)} for n, s in out.files],
        "kept": out.kept,
        "replaced": out.replaced,
    }

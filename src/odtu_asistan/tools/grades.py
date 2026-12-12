"""Not hesabının lokal kayıtları: ağırlıklar ve elle girilen notlar (MCP, 2026-11-12).

Bu tool'lar yalnızca lokal depoya yazar ama kullanıcının not hesabını değiştirir; bu yüzden
iki adımlıdır: `prepare` kaydı yapmadan ne değişeceğini (özet + önizleme) kurar, onayı
arayüz (MCP'de elicitation) kullanıcıya sorar, yalnızca "evet" gelirse `apply` yazar.
Model onay veremez. Onay sorulamayan oturumda hiçbir şey yazılmaz.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import Field, ValidationError

from odtu_asistan.harness.tools import Level, Tool, ToolContext, ToolError, _error, _validation_details
from odtu_asistan.services.planning import grade_components
from odtu_asistan.services.syllabus_weights import Weight, save_weights
from odtu_asistan.timeutil import to_iso
from odtu_asistan.tools.read import _Args, _course


class WeightArg(_Args):
    label: str = Field(min_length=1, max_length=120, description="Kalemin adı, syllabus'taki gibi, ör. 'Midterm'.")
    weight: float = Field(gt=0, le=100, description="Toplam nottaki yüzdesi (kalemin tamamı), ör. 30.")
    count: int = Field(1, ge=1, le=50, description="Kalem kaç parçadan oluşuyor (ör. 4 quiz → 4).")


class SaveWeightsArgs(_Args):
    course: str = Field(min_length=1, description="Ders kodu ya da adı, ör. 'CTIS 365'.")
    weights: list[WeightArg] = Field(min_length=1, max_length=30,
                                     description="Değerlendirme kalemlerinin TAM listesi; eskisinin yerine geçer.")
    source_file: str = Field("", max_length=200,
                             description="Ağırlıkların okunduğu dosyanın adı (get_syllabus_text'in 'file'ı), varsa.")


class SetScoreArgs(_Args):
    course: str = Field(min_length=1, description="Ders kodu ya da adı, ör. 'CTIS 365'.")
    component_index: int = Field(ge=1, description=("Bileşen sırası, 1'den başlar: `odtu grade` listesindeki "
                                                    "[n] (kayıtlı ağırlıkların sırası)."))
    score: float = Field(ge=0, le=100, description="Puan, yüzde (0–100).")


class SetMappingArgs(_Args):
    course: str = Field(min_length=1, description="Ders kodu ya da adı, ör. 'COMD 358'.")
    component_index: int = Field(ge=1, description=("Bileşen sırası, 1'den başlar: calc_needed_grade / `odtu "
                                                    "grade` listesindeki [n]."))
    grade_id: int = Field(ge=1, description="Not kaleminin id'si (list_grades'teki 'id').")
    fraction: float | None = Field(None, gt=0, le=1, description=(
        "Kalemin bileşendeki payı (0–1], ör. bileşenin yarısıysa 0.5. Verilmezse 1/adet."))
    clear: bool = Field(False, description="true: bu kalemin elle eşleştirmesini sil (sezgisel eşleştirmeye dön).")


@dataclass(frozen=True)
class PendingWrite:
    summary: str                   # kullanıcıya onay için gösterilen Türkçe metin
    preview: dict[str, Any]
    apply: Callable[[], dict[str, Any]]


@dataclass(frozen=True)
class WriteTool:
    name: str
    description: str
    params: type[_Args]
    prepare: Callable[[ToolContext, Any], PendingWrite]
    level: Level = Level.WRITE

    def schema(self) -> dict[str, Any]:
        return Tool(self.name, self.description, self.params, handler=lambda c, a: {}, level=self.level).schema()

    def plan(self, raw_args: str | None, ctx: ToolContext) -> PendingWrite | dict[str, Any]:
        """Argümanları Registry ile aynı biçimde doğrular; hata dict'i ya da bekleyen yazma döner."""
        try:
            args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
            if not isinstance(args, dict):
                return _error("invalid_arguments", "argümanlar bir JSON nesnesi olmalı")
            parsed = self.params.model_validate(args)
        except json.JSONDecodeError:
            return _error("invalid_arguments", "argümanlar geçerli JSON değil")
        except ValidationError as exc:
            return _error("invalid_arguments", "argümanlar şemaya uymuyor", details=_validation_details(exc))
        try:
            return self.prepare(ctx, parsed)
        except ToolError as exc:
            return _error(exc.code, exc.message, **exc.extra)


def _required_course(ctx: ToolContext, text: str) -> Any:
    ref = _course(ctx, text)
    assert ref is not None  # min_length=1
    return ref


def prepare_save_weights(ctx: ToolContext, args: SaveWeightsArgs) -> PendingWrite:
    ref = _required_course(ctx, args.course)
    weights = [Weight(w.label.strip(), round(w.weight, 2), w.count) for w in args.weights]
    total = round(sum(w.weight for w in weights), 2)
    current, source = grade_components(ctx.store.conn, ref.id)
    lines = [f"{ref.label}: not hesabının ağırlıkları değişecek (şu an: {source}).", "Yeni ağırlıklar:"]
    lines += [f"  [{i}] {w.label}{f' ×{w.count}' if w.count > 1 else ''} — %{w.weight:g}"
              for i, w in enumerate(weights, 1)]
    lines.append(f"  toplam %{total:g}" + ("" if abs(total - 100) <= 1 else "  ⚠ 100 değil"))
    lines.append("Elle girilen notlar sırayla eşleşir; sıra değişirse etiketi tutmayanlar yok sayılır.")
    preview = {"course": ref.label, "current_source": source, "current_count": len(current), "total": total,
               "weights": [{"label": w.label, "weight": w.weight, "count": w.count} for w in weights]}

    def apply() -> dict[str, Any]:
        with ctx.store.transaction():
            save_weights(ctx.store.conn, ref.id, weights, method="model",
                         source_file=args.source_file.strip() or None, at=to_iso(ctx.clock()))
        return {"saved": preview}

    return PendingWrite("\n".join(lines), preview, apply)


def prepare_set_score(ctx: ToolContext, args: SetScoreArgs) -> PendingWrite:
    ref = _required_course(ctx, args.course)
    comps, source = grade_components(ctx.store.conn, ref.id)
    if not comps:
        raise ToolError("no_weights", "bu dersin ağırlıkları yok; önce save_grade_weights ya da SAIS syllabus'ı")
    if args.component_index > len(comps):
        raise ToolError("component_not_found", f"[{args.component_index}] yok; dersin {len(comps)} bileşeni var",
                        components=[c["label"] or c["type"] for c in comps])
    c = comps[args.component_index - 1]
    label = c["label"] or c["type"]
    old = ctx.store.conn.execute(
        "SELECT score, label FROM manual_scores WHERE course_id = ? AND component_ord = ?",
        (ref.id, c["ord"])).fetchone()
    old_score = float(old["score"]) if old and old["label"] == label else None
    summary = (f"{ref.label}: [{args.component_index}] {label} (ağırlık %{float(c['weight']):g}, kaynak: {source}) "
               f"için elle not {args.score:g}/100 girilecek"
               + (f" (önceki: {old_score:g})." if old_score is not None else "."))
    preview = {"course": ref.label, "component_index": args.component_index, "component": label,
               "weight": float(c["weight"]), "score": args.score, "previous_score": old_score}

    def apply() -> dict[str, Any]:
        with ctx.store.transaction():
            ctx.store.conn.execute(
                """INSERT INTO manual_scores(course_id, component_ord, label, score, set_at) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(course_id, component_ord) DO UPDATE SET label = excluded.label,
                   score = excluded.score, set_at = excluded.set_at""",
                (ref.id, c["ord"], label, args.score, to_iso(ctx.clock())))
        return {"saved": preview}

    return PendingWrite(summary, preview, apply)


def save_mapping(conn: Any, course_id: int, grade: Any, comp: dict[str, Any] | None, fraction: float | None,
                 at: str) -> None:
    """Elle eşleştirmeyi yazar (comp None ise siler). CLI ve MCP aynı yolu kullanır."""
    if comp is None:
        conn.execute("DELETE FROM grade_mappings WHERE course_id = ? AND grade_source = ? AND grade_external_id = ?",
                     (course_id, grade["source"], grade["external_id"]))
        return
    conn.execute(
        """INSERT INTO grade_mappings(course_id, grade_source, grade_external_id, component_ord, component_label,
                                      fraction, set_at) VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(course_id, grade_source, grade_external_id) DO UPDATE SET component_ord = excluded.component_ord,
             component_label = excluded.component_label, fraction = excluded.fraction, set_at = excluded.set_at""",
        (course_id, grade["source"], grade["external_id"], comp["ord"], comp["label"] or comp["type"], fraction, at))


def mapping_target(conn: Any, course_id: int, component_index: int, grade_id: int) -> tuple[dict[str, Any], Any]:
    comps, _ = grade_components(conn, course_id)
    if not comps:
        raise ToolError("no_weights", "bu dersin ağırlıkları yok; önce save_grade_weights ya da SAIS syllabus'ı")
    if component_index > len(comps):
        raise ToolError("component_not_found", f"[{component_index}] yok; dersin {len(comps)} bileşeni var",
                        components=[c["label"] or c["type"] for c in comps])
    grade = conn.execute("SELECT id, source, external_id, title, course_id FROM grades WHERE id = ? "
                         "AND removed_at IS NULL", (grade_id,)).fetchone()
    if grade is None or int(grade["course_id"]) != course_id:
        raise ToolError("grade_not_found", f"bu derste {grade_id} id'li not kalemi yok (list_grades'teki id)")
    return comps[component_index - 1], grade


def prepare_set_mapping(ctx: ToolContext, args: SetMappingArgs) -> PendingWrite:
    ref = _required_course(ctx, args.course)
    comp, grade = mapping_target(ctx.store.conn, ref.id, args.component_index, args.grade_id)
    label = comp["label"] or comp["type"]
    if args.clear:
        summary = f"{ref.label}: '{grade['title']}' kaleminin elle eşleştirmesi silinecek (sezgisel eşleştirmeye döner)."
    else:
        share = f"pay {args.fraction:g}" if args.fraction is not None else "pay 1/adet"
        summary = (f"{ref.label}: '{grade['title']}' not kalemi [{args.component_index}] {label} bileşenine elle "
                   f"bağlanacak ({share}). Sezgisel eşleştirmenin önüne geçer, sync'ten sonra da kalır.")
    preview = {"course": ref.label, "component_index": args.component_index, "component": label,
               "grade_id": args.grade_id, "untrusted_grade_title": grade["title"], "fraction": args.fraction,
               "clear": args.clear}

    def apply() -> dict[str, Any]:
        with ctx.store.transaction():
            save_mapping(ctx.store.conn, ref.id, grade, None if args.clear else comp, args.fraction,
                         to_iso(ctx.clock()))
        return {"saved": preview}

    return PendingWrite(summary, preview, apply)


WRITE_TOOLS = (
    WriteTool(
        name="save_grade_weights",
        description=("Bir dersin not hesabı ağırlıklarını kaydeder (lokal depoya YAZAR; SAIS'inkinin yerine geçer). "
                     "Ağırlıkları önce get_syllabus_text / get_syllabus ile oku ve kullanıcıya göster; tam listeyi "
                     "ver. Onayı uygulama kullanıcıya kendisi sorar; sen onay isteme. Sonuç 'outcome': saved ya da "
                     "cancelled (cancelled ise hiçbir şey yazılmadı)."),
        params=SaveWeightsArgs, prepare=prepare_save_weights,
    ),
    WriteTool(
        name="set_grade_score",
        description=("Bir dersin bir not bileşenine elle puan girer (lokal depoya YAZAR), `odtu grade --set` gibi. "
                     "component_index `odtu grade` listesindeki [n]'dir. Yalnızca kullanıcı puanı söylediyse "
                     "çağır. Onayı uygulama sorar; sonuç 'outcome': saved ya da cancelled."),
        params=SetScoreArgs, prepare=prepare_set_score,
    ),
    WriteTool(
        name="set_grade_mapping",
        description=("Bir not kalemini (list_grades'teki id) bir syllabus bileşenine elle bağlar (lokal depoya YAZAR), "
                     "`odtu grade DERS --map N=ID[:ORAN]` gibi; sezgisel eşleştirmenin önüne geçer ve sync'ten "
                     "sonra da kalır. fraction: kalemin bileşendeki payı (verilmezse 1/adet); clear=true siler. "
                     "Yalnızca kullanıcı eşleştirmeyi onayladıysa çağır (calc_needed_grade'deki match_confidence/"
                     "match_reason'ı göster). Onayı uygulama sorar; sonuç 'outcome': saved ya da cancelled."),
        params=SetMappingArgs, prepare=prepare_set_mapping,
    ),
)

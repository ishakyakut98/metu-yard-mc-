"""Adım 4 tool'ları: katılımcılar, tek kişi ve lokal arama.

`search_people`, `get_person`, `search_local` yalnızca lokal depoyu okur
(kural 2). `refresh_person` kural 2a'nın tek istisnasıdır: Moodle'dan tek
kişinin profilini canlı alır (connectors/moodle_live.py), depoya yazar ve
depodan okuyup döner.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from odtu_asistan.connectors.moodle_live import MAX_REFRESHES, LiveError
from odtu_asistan.harness.tools import Level, Tool, ToolContext, ToolError
from odtu_asistan.services.people import build_people, build_person, build_search
from odtu_asistan.tools.read import _Args, _course

KIND_ALIASES = {"kadro": "kadro", "staff": "kadro", "hoca": "kadro", "asistan": "kadro",
                "öğrenci": "öğrenci", "ogrenci": "öğrenci", "student": "öğrenci"}


class SearchPeopleArgs(_Args):
    query: str = Field("", description="Ad, soyad ya da e-posta parçası. Boş: dersin tüm katılımcıları.")
    course: str = Field("", description="Ders kodu ya da adı, ör. 'CTIS 365'. Boş: tüm derslerim.")
    role: Literal["", "kadro", "öğrenci"] = Field(
        "", description="'kadro' (hoca, asistan) ya da 'öğrenci'. Boş: hepsi.")

    @field_validator("query", "course", mode="before")
    @classmethod
    def _none_is_empty(cls, v: Any) -> Any:
        return "" if v is None else v

    @field_validator("role", mode="before")
    @classmethod
    def _role_alias(cls, v: Any) -> Any:
        if v is None:
            return ""
        return KIND_ALIASES.get(str(v).strip().casefold(), v)


class PersonArgs(_Args):
    id: int = Field(ge=1, description="search_people'ın döndürdüğü kişi id'si.")


class SearchLocalArgs(_Args):
    query: str = Field(min_length=2, description="Aranacak kelime(ler). Her kelime eşleşmeli.")
    course: str = Field("", description="Ders kodu ya da adı. Boş: tüm dersler.")

    @field_validator("course", mode="before")
    @classmethod
    def _none_is_all(cls, v: Any) -> Any:
        return "" if v is None else v


def search_people(ctx: ToolContext, args: SearchPeopleArgs) -> dict[str, Any]:
    course = _course(ctx, args.course)
    if not args.query.strip() and course is None and not args.role:
        raise ToolError("query_required", "bir ad, ders ya da rol verin (tüm derslerin tüm listesi çok uzun)")
    return build_people(ctx.store, ctx.clock(), ctx.tz, query=args.query, course=course,
                        kind=args.role or None)


def get_person(ctx: ToolContext, args: PersonArgs) -> dict[str, Any]:
    out = build_person(ctx.store, args.id, ctx.clock(), ctx.tz)
    if out is None:
        raise ToolError("person_not_found", f"{args.id} id'li kişi yok")
    return out


def refresh_person(ctx: ToolContext, args: PersonArgs) -> dict[str, Any]:
    if ctx.live is None:
        raise ToolError("live_unavailable", "bu oturumda Moodle'a canlı bağlantı yok; get_person depodakini verir")
    try:
        ctx.live.refresh_person(args.id)
    except LiveError as exc:
        raise ToolError(exc.code, exc.message) from None
    out = build_person(ctx.store, args.id, ctx.clock(), ctx.tz)
    assert out is not None
    return out


def search_local(ctx: ToolContext, args: SearchLocalArgs) -> dict[str, Any]:
    return build_search(ctx.store, ctx.clock(), ctx.tz, args.query, _course(ctx, args.course))


TOOLS = (
    Tool(
        name="search_people",
        description=("Derslerimdeki katılımcıları arar: ad/e-posta parçası, ders ve rol (kadro/öğrenci) ile. "
                     "Her kişide id, e-posta, ortak derslerdeki rolü ve grupları vardır. "
                     "'X hangi grupta', 'CTIS 365'in asistanları kim', 'Ali'nin maili' için."),
        params=SearchPeopleArgs, handler=search_people, level=Level.READ,
    ),
    Tool(
        name="get_person",
        description=("Tek kişinin depodaki tam profili: e-posta, şehir, profil açıklaması, özel alanlar, "
                     "son erişim, ortak derslerdeki rol ve grupları, benimle ortak olmayan diğer dersleri."),
        params=PersonArgs, handler=get_person, level=Level.READ,
    ),
    Tool(
        name="refresh_person",
        description=("Tek kişinin profilini Moodle'dan ŞİMDİ tazeler (canlı) ve get_person gibi döner; ek olarak "
                     f"çevrimiçi durumu ve profil adresi. Yalnızca güncel bilgi gerekiyorsa; çalışma başına en çok "
                     f"{MAX_REFRESHES} kişi."),
        params=PersonArgs, handler=refresh_person, level=Level.READ, live=True,
    ),
    Tool(
        name="search_local",
        description=("Lokal depoda kelime araması: ödev, quiz, duyuru, dosya ve klasör başlıkları/açıklamaları, "
                     "ders sayfasındaki metinler (bölüm özetleri, label), dosyaların içi (PDF/DOCX/XLSX/PPTX/CSV) "
                     "ve katılımcı adları. 'X konusu nerede geçiyordu', 'lab dosyası hangisi', 'oturma planında "
                     "numaram nerede' için; dosya içi eşleşmede match_in='file' ve eşleşen satır gelir. Kelime başı/"
                     "önek ve kök eşleşmesi, tam kelime üstte. Aynı klasörde aynı adlı farklı uzantılı dosyalar "
                     "(ör. .pptx ve .ppsx) tek sonuçtur: alternates (diğer id'ler), alternate_formats. "
                     "Sonuçtaki note indekslenmemiş dosya sayısını söyler."),
        params=SearchLocalArgs, handler=search_local, level=Level.READ,
    ),
)

"""Dosya indirme ve onaylı ödev teslimi tool'ları (kural 2a, 2026-11-10).

- `download_files` (READ, canlı): bir kaydın dosyalarını indirme klasörüne yazar.
- `submit_assignment` (WRITE): teslim planını kod kurar, öğrenciye onayı düz kod
  (CLI) sorar. Model onay veremez, koru/değiştir seçimini yapamaz; yalnızca
  hangi ödeve hangi dosyaların gideceğini önerir.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from odtu_asistan.connectors.moodle_live import LiveError
from odtu_asistan.harness.tools import Level, Tool, ToolContext, ToolError
from odtu_asistan.services import common
from odtu_asistan.services.files import download_view, outcome_view
from odtu_asistan.tools.read import _Args


class DownloadArgs(_Args):
    id: int = Field(ge=1, description=("İndirilecek kaydın id'si: dosya, klasör, klasördeki tek dosya ya da "
                                       "ödev (ödevin ek dosyaları). id diğer tool'ların çıktısından alınır."))


class SubmitArgs(_Args):
    id: int = Field(ge=1, description="Ödevin kayıt id'si (list_upcoming / get_item çıktısından).")
    files: list[str] = Field(min_length=1, max_length=20,
                             description="Yüklenecek dosyaların bu bilgisayardaki yolları, kullanıcının verdiği gibi.")


def download_files(ctx: ToolContext, args: DownloadArgs) -> dict[str, Any]:
    if ctx.live is None or ctx.download_root is None:
        raise ToolError("live_unavailable", "bu oturumda Moodle'a canlı bağlantı yok; `odtu setup` gerekli")
    try:
        result = ctx.live.download_item(args.id, ctx.download_root)
    except LiveError as exc:
        raise ToolError(exc.code, exc.message) from None
    return common.envelope(ctx.store, ctx.clock(), ctx.tz, download=download_view(result))


def submit_assignment(ctx: ToolContext, args: SubmitArgs) -> dict[str, Any]:
    if ctx.live is None:
        raise ToolError("live_unavailable", "bu oturumda Moodle'a canlı bağlantı yok; `odtu setup` gerekli")
    if ctx.confirm is None or ctx.app_home is None:
        raise ToolError("approval_unavailable",
                        "onay sorulamayan bir oturum; öğrenci `odtu submit` komutunu kullanabilir")
    try:
        plan = ctx.live.prepare_submission(args.id, args.files, ctx.app_home)
        out = ctx.live.submit(plan, ctx.confirm)
    except LiveError as exc:
        raise ToolError(exc.code, exc.message) from None
    return {"submission": outcome_view(plan, out, ctx.clock(), ctx.tz)}


TOOLS = (
    Tool(
        name="download_files",
        description=("Bir kaydın dosyalarını Moodle'dan ŞİMDİ bu bilgisayara indirir (canlı): tek dosya, "
                     "klasörün tamamı, klasördeki tek dosya ya da ödevin ek dosyaları. İndirilen yolları döner. "
                     "Yalnızca kullanıcı indirmek istediğinde; sınır aşılırsa live_budget hatası döner."),
        params=DownloadArgs, handler=download_files, level=Level.READ, live=True,
    ),
    Tool(
        name="submit_assignment",
        description=("Ödeve dosya yükler (Moodle'a YAZAR). Yalnızca kullanıcı hem ödevi hem dosya yolunu açıkça "
                     "söylediyse çağır. Onayı uygulama kullanıcıya kendisi sorar (dosya yolu, boyut, ödev, son "
                     "tarih; teslimde dosya varsa koru/değiştir seçimi); sen onay isteme, seçim yapma. "
                     "Sonucu `outcome` alanından aynen aktar: cancelled ise hiçbir şey gönderilmedi."),
        params=SubmitArgs, handler=submit_assignment, level=Level.WRITE, live=True,
    ),
)

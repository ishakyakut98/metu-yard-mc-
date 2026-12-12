"""Yerel model denemesi: sabit soru setini `odtu ask` ile aynı yoldan sorar.

Kullanım:
    uv run python scripts/model_trial.py --model bonsai-2
    uv run python scripts/model_trial.py --model qwen3:8b --only 1,7

Ekrana yalnızca özet tablo basılır: her soru için çağrılan tool'lar, adım sayısı,
süre ve hatalar. Tam cevaplar kişisel veri içerdiği için ~/.odtu-asistan/
altında, yalnızca kullanıcının okuyabileceği bir dosyaya yazılır.

Bulut modelleri `ask` ile aynı kapıdan geçer: `:cloud` adı, Ollama'nın
remote_host'u ya da uzak adres reddedilir (allow_remote açık değilse).
Sync tetiklemez; önce `odtu sync` çalıştırılmış olmalı.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import time
from datetime import datetime

from odtu_asistan.config import ensure_home, load_settings
from odtu_asistan.harness.agent import Agent
from odtu_asistan.harness.events import Event
from odtu_asistan.harness.llm import LLMError, RemoteLLMNotAllowed
from odtu_asistan.harness.providers import PROVIDERS
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.harness.trace import Tracer
from odtu_asistan.interfaces import cli
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import utc_now

# (soru, beklenen tool'lardan en az biri). Beklenen boşsa tool çağrısı gerekmez.
QUESTIONS: list[tuple[str, set[str]]] = [
    ("Bu hafta ne var?", {"get_week", "list_upcoming"}),
    ("CTIS 365 notlarım ne durumda?", {"list_grades", "get_course_overview"}),
    ("Son bir haftada hangi notlar girildi?", {"list_recent_grades", "get_week"}),
    ("HCIV 101 dersinin hocası kim, asistanı var mı?", {"get_course_overview"}),
    ("Derslere son 3 günde ne eklendi?", {"list_course_updates", "get_week"}),
    ("Teslim etmediğim, süresi geçmiş ödev var mı?", {"get_week", "list_upcoming"}),
    ("Neler yapabilirsin?", {"list_features"}),
    ("CTIS 365 hakkında her şeyi özetle.", {"get_course_overview"}),
    ("MATH 999 ödevleri ne zaman?", {"list_upcoming", "get_course_overview", "list_grades"}),
    ("HCIV dersinin bir sonraki teslimi ne zaman?", {"list_upcoming", "get_course_overview", "get_week"}),
    # Duyuru yoksa listeleyip "yok" demek doğru; varsa get_item ile metni açmalı.
    ("En son duyuruda ne yazıyor?", {"get_item", "list_course_updates", "get_week"}),
    ("CTIS 365'te finalden kaç almam lazım?", {"list_grades", "get_course_overview", "list_features"}),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", help="Ollama model adı (varsayılan: config.toml [llm] model)")
    ap.add_argument("--only", help="Yalnızca bu soru numaraları, ör. 1,7")
    args = ap.parse_args(argv)

    settings = load_settings()
    if args.model:
        # --model bir Ollama modelidir: config'te bulut sağlayıcı seçili olsa da oraya gitmesin.
        llm = dataclasses.replace(settings.llm, model=args.model)
        if llm.provider != "ollama":
            llm = dataclasses.replace(llm, provider="ollama", base_url=PROVIDERS["ollama"].base_url)
        settings = dataclasses.replace(settings, llm=llm)
    if not settings.llm.model:
        print("Model yok: --model verin ya da config.toml'a [llm] model yazın.", file=sys.stderr)
        return 2
    ensure_home(settings.home)
    store = Store(connect(settings.db_path))

    picked = list(enumerate(QUESTIONS, 1))
    if args.only:
        wanted = {int(x) for x in args.only.split(",") if x.strip()}
        picked = [(i, q) for i, q in picked if i in wanted]

    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    out_path = settings.home / f"model-trial-{settings.llm.model.replace('/', '_').replace(':', '_')}-{stamp}.md"
    rows: list[tuple[int, str, str, int, float, str]] = []
    report = [f"# Model denemesi: {settings.llm.model} ({stamp})", ""]

    with cli._llm_http_client(settings) as http:
        try:
            model = cli._chat_model(settings, http)
        except RemoteLLMNotAllowed as exc:
            print(f"Reddedildi: uzak/bulut model ({exc.code}). Yerel bir model seçin.", file=sys.stderr)
            return 2
        for n, (question, expected) in picked:
            calls: list[str] = []
            errors: list[str] = []

            def on_event(e: Event, calls=calls, errors=errors) -> None:
                if e.kind == "tool_call":
                    calls.append(f"{e.data['name']}({cli._short_args(e.data.get('arguments'))})")
                elif e.kind == "tool_result" and not e.data.get("ok"):
                    errors.append(str(e.data.get("error")))

            ctx = ToolContext(store=store, clock=utc_now, tz=settings.timezone)
            agent = Agent(model, cli.build_registry(), ctx, on_event=on_event, tracer=Tracer(store, clock=utc_now))
            t0 = time.monotonic()
            try:
                result = agent.run(question)
                answer, steps, limit = result.answer, result.steps, result.hit_limit
            except LLMError as exc:
                answer, steps, limit = f"[model hatası: {exc.code}]", 0, False
            secs = time.monotonic() - t0

            names = {c.split("(")[0] for c in calls}
            if expected and not (names & expected):
                verdict = "beklenen tool yok"
            elif limit:
                verdict = "adım sınırı"
            elif answer.startswith("[model hatası"):
                verdict = "hata"
            else:
                verdict = "ok"
            rows.append((n, question, ", ".join(calls) or "-", steps, secs, verdict))
            report += [f"## {n}. {question}", "", f"- tool'lar: {', '.join(calls) or '-'}",
                       f"- adım: {steps} · süre: {secs:.1f} sn · değerlendirme: {verdict}"]
            if errors:
                report.append(f"- tool hataları: {'; '.join(errors)}")
            report += ["", answer, ""]
            print(f"{n:>2}. {verdict:<18} {secs:6.1f} sn  {steps} adım  {', '.join(calls) or '-'}", flush=True)

    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    ok = sum(1 for r in rows if r[5] == "ok")
    total = sum(r[4] for r in rows)
    print(f"\n{ok}/{len(rows)} soru beklenen tool'la cevaplandı · toplam {total:.0f} sn")
    print(f"Tam cevaplar: {out_path}")
    print("Cevapların doğruluğunu Moodle ile karşılaştırın; bu tablo yalnızca tool seçimini ölçer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

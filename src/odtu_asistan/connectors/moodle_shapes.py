"""`odtu doctor --shapes`: sync'in kullanacağı yanıtların yalnızca şeklini çıkarır.

Aynı fonksiyonun bütün yanıtları tek bir şekilde birleştirilir: nesnelerde
anahtar adı, tür birleşimi ve bulunma oranı; listelerde eleman şekli ve uzunluk
aralığı. Hiçbir değer basılmaz ya da saklanmaz. Anahtar adları da içerik
taşıyabileceği için sayısal ya da çok sayıda anahtarı olan nesneler tek satıra
indirilir.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.connectors.moodle_people import ENROLLED_USERFIELDS

PAUSE_SECONDS = 0.3
DYNAMIC_KEY_LIMIT = 50


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "list"
    return type(value).__name__


def _looks_dynamic(obj: Mapping[str, Any]) -> bool:
    return len(obj) > DYNAMIC_KEY_LIMIT or (bool(obj) and all(str(k).lstrip("-").isdigit() for k in obj))


@dataclass
class Shape:
    """Bir JSON konumunda görülen değerlerin birleşik şekli (değerler tutulmaz)."""

    kinds: Counter[str] = field(default_factory=Counter)
    # nesne
    objects: int = 0
    fields: dict[str, Shape] = field(default_factory=dict)
    present: Counter[str] = field(default_factory=Counter)
    dynamic: bool = False
    dynamic_max_keys: int = 0
    dynamic_values: Shape | None = None
    # liste
    items: Shape | None = None
    min_len: int | None = None
    max_len: int | None = None

    def add(self, value: Any) -> None:
        kind = _type_name(value)
        self.kinds[kind] += 1
        if kind == "object":
            self._add_object(value)
        elif kind == "list":
            n = len(value)
            self.min_len = n if self.min_len is None else min(self.min_len, n)
            self.max_len = n if self.max_len is None else max(self.max_len, n)
            if self.items is None:
                self.items = Shape()
            for v in value:
                self.items.add(v)

    def _add_object(self, obj: Mapping[str, Any]) -> None:
        self.objects += 1
        if self.dynamic or _looks_dynamic(obj):
            self.dynamic = True
            self.dynamic_max_keys = max(self.dynamic_max_keys, len(obj))
            if self.dynamic_values is None:
                self.dynamic_values = Shape()
            for v in obj.values():
                self.dynamic_values.add(v)
            return
        for k, v in obj.items():
            key = str(k)
            self.present[key] += 1
            self.fields.setdefault(key, Shape()).add(v)

    def type_label(self) -> str:
        return "|".join(sorted(self.kinds)) or "?"

    def render(self, indent: int = 0) -> Iterator[str]:
        pad = "  " * indent
        if "object" in self.kinds:
            if self.dynamic:
                yield f"{pad}{{dinamik anahtar: en çok {self.dynamic_max_keys}}}"
                if self.dynamic_values is not None:
                    yield from self.dynamic_values.render(indent + 1)
            else:
                for key in sorted(self.fields):
                    child = self.fields[key]
                    ratio = f"{self.present[key]}/{self.objects}"
                    yield f"{pad}{key}: {child.describe()}  {ratio}"
                    if child.has_children():
                        yield from child.render(indent + 1)
        elif "list" in self.kinds and self.items is not None and self.items.has_children():
            yield from self.items.render(indent)

    def describe(self) -> str:
        label = self.type_label()
        if "list" in self.kinds:
            rng = f"{self.min_len}" if self.min_len == self.max_len else f"{self.min_len}–{self.max_len}"
            inner = self.items.type_label() if self.items and self.items.kinds else "boş"
            label = label.replace("list", f"list[{inner}] uzunluk {rng}")
        return label

    def has_children(self) -> bool:
        if "object" in self.kinds:
            return True
        return "list" in self.kinds and self.items is not None and self.items.has_children()


@dataclass
class FunctionShape:
    function: str
    calls: int = 0
    errors: Counter[str] = field(default_factory=Counter)
    shape: Shape = field(default_factory=Shape)

    def render(self) -> Iterator[str]:
        ok = self.calls - sum(self.errors.values())
        head = f"{self.function}  ({self.calls} çağrı, {ok} başarılı"
        if self.errors:
            head += ", hatalar: " + ", ".join(f"{c}×{n}" for c, n in sorted(self.errors.items()))
        yield head + ")"
        if ok:
            yield f"  kök: {self.shape.describe()}"
            yield from self.shape.render(2)


class ShapeCollector:
    def __init__(
        self,
        client: MoodleClient,
        userid: int,
        *,
        now: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.client = client
        self.userid = userid
        self._now = now or time.time
        self._sleep = sleep or time.sleep
        self._requests = 0
        self.shapes: dict[str, FunctionShape] = {}

    def _call(self, fn: str, **params: Any) -> Any | None:
        fs = self.shapes.setdefault(fn, FunctionShape(fn))
        if self._requests:
            self._sleep(PAUSE_SECONDS)
        self._requests += 1
        fs.calls += 1
        try:
            data = self.client.call(fn, **params)
        except MoodleError as exc:
            fs.errors[exc.errorcode or "transport"] += 1
            return None
        fs.shape.add(data)
        return data

    def run(self) -> list[FunctionShape]:
        courses = self._call("core_enrol_get_users_courses", userid=self.userid)
        course_ids = [int(c["id"]) for c in courses or [] if isinstance(c, Mapping) and "id" in c]

        for cid in course_ids:
            self._call("core_course_get_contents", courseid=cid)

        if course_ids:
            assigns = self._call("mod_assign_get_assignments", courseids=course_ids)
            target = self._closest_assignment(assigns)
            if target is not None:
                self._call("mod_assign_get_submission_status", assignid=target)

            forums = self._call("mod_forum_get_forums_by_courses", courseids=course_ids)
            for f in forums or []:
                if isinstance(f, Mapping) and f.get("type") == "news" and "id" in f:
                    self._call("mod_forum_get_forum_discussions", forumid=int(f["id"]), page=0, perpage=10)

            self._call("mod_quiz_get_quizzes_by_courses", courseids=course_ids)

            # Adım 3. Not ve tamamlanma tüm derslerde denenir: bazı derslerde not
            # defteri kapalı olabilir, hata dağılımı ayrıştırıcının tasarımını etkiler.
            for cid in course_ids:
                self._call("gradereport_user_get_grade_items", courseid=cid, userid=self.userid)
            for cid in course_ids:
                self._call("core_completion_get_activities_completion_status",
                           courseid=cid, userid=self.userid)
            # Katılımcılar yalnızca bir derste: şekil için yeter, başkalarının verisi az dolaşır.
            self._call("core_enrol_get_enrolled_users", courseid=course_ids[0],
                       options=[dict(ENROLLED_USERFIELDS)])
            self._call("core_group_get_course_user_groups", courseid=0, userid=self.userid)

        return list(self.shapes.values())

    def _closest_assignment(self, data: Any) -> int | None:
        if not isinstance(data, Mapping):
            return None
        now = self._now()
        best: tuple[float, int] | None = None
        for c in data.get("courses") or []:
            for a in (c.get("assignments") or []) if isinstance(c, Mapping) else []:
                if not isinstance(a, Mapping) or "id" not in a:
                    continue
                due = a.get("duedate") or 0
                dist = abs(float(due) - now) if due else float("inf")
                if best is None or dist < best[0]:
                    best = (dist, int(a["id"]))
        return best[1] if best else None

    @property
    def request_count(self) -> int:
        return self._requests

"""Madde 8: küçük son tarih kaymaları kaydedilir ama önemli sayılmaz; öne çekilme ve büyük kaymalar önemlidir."""

import json
from datetime import UTC, datetime

import pytest

from odtu_asistan.services.changes import is_important

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def row(old, new, kind="due_changed", item_kind="assignment"):
    return {"kind": kind, "item_kind": item_kind, "old": json.dumps({"due_at": old}),
            "new": json.dumps({"due_at": new}), "due_at": new, "duplicate_of": None}


@pytest.mark.parametrize(("old", "new", "important"), [
    ("2026-11-18T07:00:00Z", "2026-11-18T07:05:00Z", False),   # 10:00 → 10:05 (5 dk ileri)
    ("2026-11-27T21:00:00Z", "2026-11-27T20:59:00Z", False),   # ertesi gün 00:00 → 23:59 (1 dk)
    ("2026-11-18T07:00:00Z", "2026-11-18T06:30:00Z", True),    # 10:00 → 09:30 (30 dk öne)
    ("2026-12-03T20:59:00Z", "2026-12-01T20:59:00Z", True),    # 2 gün öne çekildi
    ("2026-12-01T20:59:00Z", "2026-12-04T20:59:00Z", True),    # 3 gün uzatıldı
    ("2026-12-01T20:59:00Z", "2026-12-02T08:59:00Z", False),   # 12 saat uzatıldı
    (None, "2026-12-01T20:59:00Z", True),                       # son tarih eklendi
    ("2026-12-01T20:59:00Z", None, True),                       # son tarih kaldırıldı
])
def test_due_shift_thresholds(old, new, important):
    assert is_important(row(old, new), NOW) is important


def test_midnight_equivalence_both_directions():
    # 23:59 → ertesi gün 00:00 de bir dakikadır (ileri).
    assert is_important(row("2026-11-27T20:59:00Z", "2026-11-27T21:00:00Z"), NOW) is False

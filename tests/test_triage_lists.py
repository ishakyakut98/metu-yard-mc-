"""Madde 7: toplu liste kuralı kişiye özel iş kuralından önce; needs_reply adayı; güven; model aşaması ayarlı.

Yapı 28 Kasım gerçek verisinden (BAIS deney/kan bağışı duyuruları, seminer iptali, STS, BILDORM, hocanın kişisel
cevabı); metinler ve adlar değiştirildi.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from odtu_asistan.harness.llm import ChatResponse
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.services import triage as T
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
ME = "deniz.ornek@ug.metu.edu.tr"
BAIS = "BAIS Duyuru / BAIS Announcements <bais-bilkent-announce@metu.edu.tr>"


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    c = s.conn
    s.comd = c.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'x')").lastrowid
    c.execute("INSERT INTO course_staff(course_id, source, fullname, role, role_name) VALUES (?, 'moodle', "
              "'Selin Hoca', 'editingteacher', 'Teacher')", (s.comd,))
    c.execute("INSERT INTO meta(key, value) VALUES ('moodle_fullname', 'Deniz Örnek')")
    return s


_uid = iter(range(1, 10_000))


def mail(store, from_addr, subject, body="", to=ME, list_id=None, unsubscribe=None):
    when = to_iso(NOW)
    return store.conn.execute(
        """INSERT INTO mails(uidvalidity, uid, from_addr, to_addr, subject, date, body_text, list_id,
           list_unsubscribe, first_seen, last_seen) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (next(_uid), from_addr, to, subject, when, body, list_id, unsubscribe, when, when)).lastrowid


def row(store, mid):
    return store.conn.execute("SELECT category, importance, needs_reply, action_needed, triage_reason, "
                              "triage_confidence FROM mails WHERE id = ?", (mid,)).fetchone()


@pytest.mark.parametrize(("subject", "body"), [
    ("EXPERIMENT / DEPARTMENT OF PSYCHOLOGY", "Dear students, please complete the online survey before the "
                                              "deadline. Your participation is appreciated."),
    ("EXPERIMENT- DENEY / NSC", "Katılımcı arıyoruz; son tarih 30 Kasım. Please sign up."),
    ("Urgent Blood and Platelet Donation", "Your help is needed. Please confirm your appointment."),
    ("Experiment Announcement / Interior Architecture", "Action required: please submit the form by Friday."),
])
def test_bulk_list_announcements_are_low(store, subject, body):
    mid = mail(store, BAIS, subject, body)
    T.run_rules(store, ME)
    r = row(store, mid)
    assert (r["category"], r["importance"], r["action_needed"]) == ("duyuru", "düşük", 0), r["triage_reason"]


def test_list_headers_mark_bulk_even_from_unknown_sender(store):
    mid = mail(store, "Club <club@metu.edu.tr>", "Deadline for event tickets", "Your ticket: please confirm",
               list_id="<club.lists.metu.edu.tr>")
    T.run_rules(store, ME)
    assert row(store, mid)["importance"] == "düşük" and row(store, mid)["action_needed"] == 0


def test_cancelled_seminar_unchanged(store):
    mid = mail(store, BAIS, "CANCELLED SEMINAR / DEPARTMENT OF MATHEMATICS", "The seminar is cancelled.")
    T.run_rules(store, ME)
    assert (row(store, mid)["category"], row(store, mid)["importance"]) == ("duyuru", "düşük")


@pytest.mark.parametrize(("from_addr", "subject", "body", "to"), [
    ("STS - Summer Training System <no-reply@metu.edu.tr>", "[STS] You have an application pending in draft "
     "form", "Your application is pending.", f"Deniz Örnek <{ME}>"),
    ("<bildorm@metu.edu.tr>", "Ödenmemiş Çamaşır Ücretiniz hk.", "Ödenmemiş borcunuz bulunmaktadır.",
     "<bildorm@metu.edu.tr>"),
])
def test_system_senders_stay_high_with_action(store, from_addr, subject, body, to):
    mid = mail(store, from_addr, subject, body, to=to)
    T.run_rules(store, ME)
    r = row(store, mid)
    assert (r["importance"], r["action_needed"]) == ("yüksek", 1)


def test_personal_reply_from_instructor_needs_reply(store):
    mid = mail(store, "Selin Hoca <selin.hoca@metu.edu.tr>",
               "Re: Subject: Re: COMD 358 Final Project – Topic Approval (Team 4)",
               "Hi Deniz,\n\nThank you for the update. Could you send me the revised outline by Monday?\n\nBest",
               to=f"deniz.personal@example.com, {ME}")
    T.run_rules(store, ME)
    r = row(store, mid)
    assert r["needs_reply"] == 1 and r["triage_confidence"] in ("high", "medium")


def test_rule_output_has_confidence_and_view_shows_it(store):
    mid = mail(store, BAIS, "SEMINAR / CS")
    T.run_rules(store, ME)
    r = store.conn.execute("SELECT * FROM mails WHERE id = ?", (mid,)).fetchone()
    v = T.triage_view(r)
    assert v["confidence"] == "high" and v["by"] == "kural"


def test_low_confidence_rule_rows_go_to_model(store):
    mid = mail(store, "Bir Kişi <kisi@metu.edu.tr>", "COMD 358 question", "Hello, about COMD 358.")

    class Fake:
        calls = 0

        def complete(self, messages, tools):
            Fake.calls += 1
            return ChatResponse(content=json.dumps({"category": "kişisel", "importance": "normal",
                                                    "needs_reply": True, "reason": "soru soruyor"}))

    out = T.run_triage(store, Fake(), ME)
    assert Fake.calls == 1 and out.by_model == 1
    r = row(store, mid)
    assert r["triage_reason"].startswith("model:") and r["needs_reply"] == 1


def test_model_triage_is_opt_in():
    from pathlib import Path

    from odtu_asistan.config import LlmSettings, MailSettings, Settings
    from odtu_asistan.services.sync import model_triage_enabled

    model = LlmSettings(provider="ollama", model="m")
    home = Path("/nonexistent")
    assert model_triage_enabled(Settings(home=home)) is False                                  # model yok
    assert model_triage_enabled(Settings(home=home, llm=model)) is False                         # model var, ayar kapalı
    assert model_triage_enabled(Settings(home=home, llm=model, mail=MailSettings(model_triage=True))) is True

"""Onaylı ödev teslimi: upload_draft kapısı, moodle_submit, submit_assignment tool'u ve `odtu submit`."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.connectors import moodle_functions
from odtu_asistan.connectors.moodle import (
    MoodleClient,
    MoodleForbiddenFunction,
    MoodleWriteRejected,
    UploadRequest,
    WriteRequest,
    file_digest,
)
from odtu_asistan.connectors.moodle_live import LiveError, LiveMoodle
from odtu_asistan.connectors.moodle_submit import (
    DELETE_DRAFT_FN,
    FINALISE_FN,
    SAVE_FN,
    Decision,
    _PlanApproval,
)
from odtu_asistan.harness.tools import Level
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

from .conftest import FAKE_TOKEN, FakeMoodle, parse_multipart
from .harness_world import ASK_AT, SYNC_AT, ctx_at, item_id, no_sleep, sync  # noqa: F401
from .moodle_world import BASE, standard_world

runner = CliRunner()
WRITES = {SAVE_FN, FINALISE_FN, DELETE_DRAFT_FN}


def configs(enabled="1", maxfiles="20", maxbytes="524288000", types=""):
    return [{"plugin": "file", "subtype": "assignsubmission", "name": n, "value": v}
            for n, v in [("enabled", enabled), ("maxfilesubmissions", maxfiles),
                         ("maxsubmissionsizebytes", maxbytes), ("filetypeslist", types)]] + [
        {"plugin": "comments", "subtype": "assignsubmission", "name": "enabled", "value": "1"}]


class Submission:
    """Moodle'daki tek teslimin sahte durumu (ödev 55)."""

    def __init__(self, fake: FakeMoodle, *, drafts: bool = False, existing=(), **last) -> None:
        self.fake = fake
        self.drafts = drafts
        self.files: list[tuple[str, bytes]] = list(existing)
        self.status = "submitted" if existing else "new"
        self.last = {"submissionsenabled": True, "locked": False, "canedit": True, "timelimit": 0,
                     "extensionduedate": 0, **last}
        self.save_result: list = []
        self.finalise_result: list = []
        self.apply_save = True
        self._publish()

    def _key(self, name):
        return f"7/assignsubmission_file/submission_files/1/{name}"

    def _publish(self):
        for name, body in self.files:
            self.fake.files[self._key(name)] = (body, "application/octet-stream")

    def status_route(self, form):
        files = [{"filename": n, "filepath": "/", "filesize": len(b), "mimetype": "application/pdf",
                  "fileurl": f"{BASE}/webservice/pluginfile.php/{self._key(n)}", "timemodified": 0,
                  "isexternalfile": False} for n, b in self.files]
        return {"lastattempt": {"submission": {"id": 1, "assignment": 55, "status": self.status, "plugins": [
            {"type": "file", "name": "File submissions",
             "fileareas": [{"area": "submission_files", "files": files}]},
            {"type": "comments", "name": "Submission comments"}]}, **self.last}, "warnings": []}

    def save_route(self, form):
        if self.apply_save and not self.save_result:
            self.files = list(self.fake.drafts[int(form["plugindata[files_filemanager]"])])
            self.status = "draft" if self.drafts else "submitted"
            self._publish()
        return self.save_result

    def finalise_route(self, form):
        if not self.finalise_result:
            self.status = "submitted"
        return self.finalise_result


@pytest.fixture
def world():
    w = standard_world()
    a = w.assignments[0]  # HW1, ödev 55, CTIS 365, son tarih ASK_AT + ~3 gün
    a.update(configs=configs(), submissiondrafts=0, requiresubmissionstatement=0, teamsubmission=0,
             timelimit=0, nosubmissions=0, introattachments=[], activityattachments=[])
    return w


@pytest.fixture
def store(world):
    s = Store(connect(":memory:"))
    sync(world, s)
    return s


@pytest.fixture
def hw(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    (d / "hw.pdf").write_bytes(b"%PDF homework")
    (d / "notes.txt").write_bytes(b"notes")
    return d


class UI:
    def __init__(self, save=True, existing="replace", finalise=True, on_save=None):
        self.save, self.existing, self.finalise, self.on_save = save, existing, finalise, on_save
        self.calls: list[str] = []
        self.plans = []

    def confirm_save(self, plan):
        self.calls.append("save")
        self.plans.append(plan)
        if self.on_save:
            self.on_save(plan)
        return Decision(self.save, self.existing)

    def confirm_finalise(self, plan):
        self.calls.append("finalise")
        return self.finalise


def setup_live(store, world, **sub_kw):
    fake = FakeMoodle()
    sub = Submission(fake, **sub_kw)
    routes = world.routes()
    routes.update({"mod_assign_get_submission_status": sub.status_route, SAVE_FN: sub.save_route,
                   FINALISE_FN: sub.finalise_route,
                   DELETE_DRAFT_FN: lambda form: {"parentpaths": [], "warnings": []}})
    fake.routes = routes
    live = LiveMoodle(MoodleClient(BASE, fake.client(), token=FAKE_TOKEN), store, clock=lambda: ASK_AT)
    return live, fake, sub


def written(fake):
    return [f for f in WRITES if fake.calls(f)] + (["upload"] if fake.uploads() else [])


def run(live, store, paths, ui, home=Path("/nonexistent-app-home")):
    plan = live.prepare_submission(item_id(store, "assign:55"), [str(p) for p in paths], home)
    return plan, live.submit(plan, ui)


# -- upload_draft kapısı ----------------------------------------------------------------------

def upload_req(path):
    size, digest = file_digest(path)
    return UploadRequest(path, path.name, size, digest)


def test_upload_gate_order(hw, monkeypatch):
    fake = FakeMoodle()
    client = MoodleClient(BASE, fake.client(), token=FAKE_TOKEN)
    req = upload_req(hw / "hw.pdf")
    with pytest.raises(MoodleWriteRejected):
        client.upload_draft(req, lambda r: False)
    with pytest.raises(MoodleWriteRejected):
        client.upload_draft(req, lambda r: "yes")  # tam olarak True olmalı
    with pytest.raises(MoodleWriteRejected):
        client.upload_draft(req, None)  # type: ignore[arg-type]
    monkeypatch.setattr(moodle_functions, "WRITE_ENDPOINTS", frozenset())
    with pytest.raises(MoodleForbiddenFunction):
        client.upload_draft(req, lambda r: True)
    assert fake.requests == []


def test_upload_sends_token_in_body_and_rejects_changed_file(hw):
    fake = FakeMoodle()
    client = MoodleClient(BASE, fake.client(), token=FAKE_TOKEN)
    req = upload_req(hw / "hw.pdf")
    [entry] = client.upload_draft(req, lambda r: True)
    [up] = fake.uploads()
    fields, files = parse_multipart(up)
    assert FAKE_TOKEN not in str(up.url) and fields == {"token": FAKE_TOKEN, "itemid": "0", "filepath": "/"}
    assert files["file_1"] == ("hw.pdf", b"%PDF homework") and entry["itemid"] in fake.drafts

    (hw / "hw.pdf").write_bytes(b"%PDF changed after approval")
    with pytest.raises(MoodleWriteRejected) as exc:
        client.upload_draft(req, lambda r: True)
    assert exc.value.errorcode == "filechanged" and len(fake.uploads()) == 1


def test_bound_approver_refuses_everything_outside_the_plan(hw):
    a = _PlanApproval(55)
    req = upload_req(hw / "hw.pdf")
    a.uploads = {(req.path, req.sha256, req.size)}
    assert a(req) is True
    assert a(UploadRequest(req.path, "hw.pdf", req.size, "0" * 64)) is False
    assert a(upload_req(hw / "notes.txt")) is False
    assert a(WriteRequest(SAVE_FN, {"assignmentid": 55, "plugindata": {"files_filemanager": 1}})) is False  # taslak yok
    a.draft_itemid = 1
    assert a(WriteRequest(SAVE_FN, {"assignmentid": 55, "plugindata": {"files_filemanager": 1}})) is True
    assert a(WriteRequest(SAVE_FN, {"assignmentid": 56, "plugindata": {"files_filemanager": 1}})) is False
    assert a(WriteRequest(SAVE_FN, {"assignmentid": 55, "plugindata": {"files_filemanager": 2}})) is False
    assert a(WriteRequest(FINALISE_FN, {"assignmentid": 55})) is False  # ikinci onay yok
    a.finalise_ok = True
    assert a(WriteRequest(FINALISE_FN, {"assignmentid": 55})) is True
    assert a(WriteRequest(DELETE_DRAFT_FN, {"draftitemid": 1})) is True
    assert a(WriteRequest(DELETE_DRAFT_FN, {"draftitemid": 9})) is False
    assert a(WriteRequest("mod_assign_remove_submission", {"assignmentid": 55})) is False


# -- akış ---------------------------------------------------------------------------------------

def test_no_drafts_assignment_save_is_submission(store, world, hw):
    live, fake, _sub = setup_live(store, world)
    ui = UI()
    plan, out = run(live, store, [hw / "hw.pdf"], ui)
    assert ui.calls == ["save"]  # taslak yok: ikinci onay sorulmaz
    assert not plan.drafts and plan.status == "new" and plan.title == "HW1" and plan.course == "CTIS 365"
    assert (out.outcome, out.status, out.files) == ("submitted", "submitted", [("hw.pdf", 13)])
    [save] = fake.calls(SAVE_FN)
    itemid = int(save["plugindata[files_filemanager]"])
    assert save["assignmentid"] == "55" and fake.drafts[itemid] == [("hw.pdf", b"%PDF homework")]
    assert not fake.calls(FINALISE_FN) and not fake.calls(DELETE_DRAFT_FN)
    assert not fake.calls("mod_assign_start_submission")


def test_declined_sends_no_write(store, world, hw):
    live, fake, _ = setup_live(store, world)
    _plan, out = run(live, store, [hw / "hw.pdf"], UI(save=False))
    assert out.outcome == "cancelled" and written(fake) == []


@pytest.mark.parametrize("mode,expected,replaced", [
    ("keep", [("hw.pdf", b"%PDF homework"), ("old.pdf", b"OLD")], []),
    ("replace", [("hw.pdf", b"%PDF homework")], ["old.pdf"]),
])
def test_existing_files_keep_or_replace(store, world, hw, mode, expected, replaced):
    live, fake, sub = setup_live(store, world, existing=[("old.pdf", b"OLD")])
    ui = UI(existing=mode)
    plan, out = run(live, store, [hw / "hw.pdf"], ui)
    assert [e.filename for e in plan.existing] == ["old.pdf"]
    assert sorted(sub.files) == expected and out.replaced == replaced
    # Korunan dosya aynı taslak alanına yüklenir: tek itemid.
    [save] = fake.calls(SAVE_FN)
    assert sorted(fake.drafts[int(save["plugindata[files_filemanager]"])]) == expected


def test_keep_with_same_name_replaces_only_that_file(store, world, hw):
    live, _fake, sub = setup_live(store, world, existing=[("hw.pdf", b"OLD"), ("extra.pdf", b"EX")])
    _, out = run(live, store, [hw / "hw.pdf"], UI(existing="keep"))
    assert sorted(sub.files) == [("extra.pdf", b"EX"), ("hw.pdf", b"%PDF homework")]
    assert out.kept == ["extra.pdf"] and out.replaced == ["hw.pdf"]


def test_keep_exceeding_max_files_fails_before_any_write(store, world, hw):
    world.assignments[0]["configs"] = configs(maxfiles="1")
    s = Store(connect(":memory:"))
    sync(world, s)
    live, fake, _ = setup_live(s, world, existing=[("old.pdf", b"OLD")])
    with pytest.raises(LiveError) as exc:
        run(live, s, [hw / "hw.pdf"], UI(existing="keep"))
    assert exc.value.code == "too_many_files" and written(fake) == []


@pytest.mark.parametrize("accept", [True, False])
def test_drafts_assignment_needs_second_approval(store, world, hw, accept):
    world.assignments[0].update(submissiondrafts=1, requiresubmissionstatement=1,
                                submissionstatement="Bu ödev kendi çalışmamdır.")
    s = Store(connect(":memory:"))
    sync(world, s)
    live, fake, _sub = setup_live(s, world, drafts=True)
    ui = UI(finalise=accept)
    plan, out = run(live, s, [hw / "hw.pdf"], ui)
    assert ui.calls == ["save", "finalise"] and plan.statement == "Bu ödev kendi çalışmamdır."
    if accept:
        assert (out.outcome, out.status) == ("submitted", "submitted")
        [fin] = fake.calls(FINALISE_FN)
        assert fin == {**fin, "assignmentid": "55", "acceptsubmissionstatement": "1"}
    else:
        assert (out.outcome, out.status) == ("draft_saved", "draft") and not fake.calls(FINALISE_FN)


def test_save_warning_cleans_draft(store, world, hw):
    live, fake, sub = setup_live(store, world)
    sub.save_result = [{"item": "x", "warningcode": "couldnotsavesubmission", "message": "Could not save"}]
    with pytest.raises(LiveError) as exc:
        run(live, store, [hw / "hw.pdf"], UI())
    assert exc.value.code == "save_rejected" and "Could not save" in exc.value.message
    [delete] = fake.calls(DELETE_DRAFT_FN)
    assert delete["files[0][filename]"] == "hw.pdf" and int(delete["draftitemid"]) in fake.drafts


def test_upload_error_stops_before_save(store, world, hw):
    live, fake, _ = setup_live(store, world)
    fake.upload_error = {"error": "Quota exceeded", "errorcode": "userquotalimit"}
    with pytest.raises(LiveError) as exc:
        run(live, store, [hw / "hw.pdf"], UI())
    assert exc.value.code == "upload_failed" and "userquotalimit" in exc.value.message
    assert not fake.calls(SAVE_FN) and not fake.calls(DELETE_DRAFT_FN)


def test_file_changed_after_approval_is_not_uploaded(store, world, hw):
    live, fake, _ = setup_live(store, world)
    ui = UI(on_save=lambda plan: (hw / "hw.pdf").write_bytes(b"%PDF swapped"))
    with pytest.raises(LiveError) as exc:
        run(live, store, [hw / "hw.pdf"], ui)
    assert exc.value.code == "upload_failed" and "filechanged" in exc.value.message
    assert fake.uploads() == [] and not fake.calls(SAVE_FN)


def test_verify_mismatch_is_reported(store, world, hw):
    live, _fake, sub = setup_live(store, world)
    sub.apply_save = False
    with pytest.raises(LiveError) as exc:
        run(live, store, [hw / "hw.pdf"], UI())
    assert exc.value.code == "verify_mismatch"


def test_one_submission_per_run(store, world, hw):
    live, _, _ = setup_live(store, world)
    run(live, store, [hw / "hw.pdf"], UI())
    with pytest.raises(LiveError) as exc:
        run(live, store, [hw / "hw.pdf"], UI())
    assert exc.value.code == "live_budget"


# -- reddedilenler: hiçbir yazma olmadan --------------------------------------------------------

@pytest.mark.parametrize("assign,last,code", [
    ({"timelimit": 3600}, {}, "timed_assignment"),
    ({}, {"timelimit": 600}, "timed_assignment"),
    ({}, {"locked": True}, "locked"),
    ({}, {"canedit": False}, "cannot_edit"),
    ({}, {"submissionsenabled": False}, "submissions_disabled"),
    ({"configs": configs(enabled="0")}, {}, "file_submission_disabled"),
    ({"nosubmissions": 1}, {}, "no_submissions"),
    ({"configs": configs(maxfiles="1")}, {}, "too_many_files"),
    ({"configs": configs(maxbytes="5")}, {}, "file_too_large"),
    ({"configs": configs(types=".zip,.rar")}, {}, "file_type_not_allowed"),
    ({"cutoffdate": int(ASK_AT.timestamp()) - 60}, {}, "cutoff_passed"),
    ({"allowsubmissionsfromdate": int(ASK_AT.timestamp()) + 60}, {}, "not_open"),
])
def test_refusals_happen_before_any_write(world, hw, assign, last, code):
    world.assignments[0].update(assign)
    s = Store(connect(":memory:"))
    sync(world, s)
    live, fake, _ = setup_live(s, world, **last)
    with pytest.raises(LiveError) as exc:
        run(live, s, [hw / "hw.pdf", hw / "notes.txt"], UI())
    assert exc.value.code == code and written(fake) == []


def test_extension_overrides_cutoff(world, hw):
    world.assignments[0]["cutoffdate"] = int(ASK_AT.timestamp()) - 60
    s = Store(connect(":memory:"))
    sync(world, s)
    live, _, _ = setup_live(s, world, extensionduedate=int(ASK_AT.timestamp()) + 3600)
    _, out = run(live, s, [hw / "hw.pdf"], UI())
    assert out.outcome == "submitted"


@pytest.mark.parametrize("types,verified", [(".pdf", True), ("application/pdf", True),
                                            ("document", True), ("video", False), ("mystery", False)])
def test_type_groups_never_refuse_falsely(world, hw, types, verified):
    world.assignments[0]["configs"] = configs(types=types)
    s = Store(connect(":memory:"))
    sync(world, s)
    live, _, _ = setup_live(s, world)
    plan = live.prepare_submission(item_id(s, "assign:55"), [str(hw / "hw.pdf")], Path("/nonexistent"))
    assert plan.types_unverified == (() if verified else ("hw.pdf",))


def test_local_file_checks(store, world, hw, tmp_path):
    live, fake, _ = setup_live(store, world)
    (hw / ".secret").write_text("x")
    (hw / ".git").mkdir()
    (hw / ".git" / "config").write_text("x")
    (hw / "empty.pdf").write_bytes(b"")
    app_home = tmp_path / "apphome"
    app_home.mkdir()
    (app_home / "data.db").write_text("x")
    link = hw / "link.pdf"
    link.symlink_to(hw / ".secret")
    for path, code in [(hw / ".secret", "hidden_path"), (hw / ".git" / "config", "hidden_path"),
                       (link, "hidden_path"),  # sembolik bağ çözülür
                       (hw / "missing.pdf", "file_not_found"), (hw, "not_a_file"),
                       (hw / "empty.pdf", "empty_file"), (app_home / "data.db", "app_data_path")]:
        with pytest.raises(LiveError) as exc:
            live.prepare_submission(item_id(store, "assign:55"), [str(path)], app_home)
        assert exc.value.code == code, path
    with pytest.raises(LiveError) as exc:
        live.prepare_submission(item_id(store, "cm:2"), [str(hw / "hw.pdf")], app_home)
    assert exc.value.code == "not_assignment"
    with pytest.raises(LiveError) as exc:
        live.prepare_submission(item_id(store, "assign:55"), [str(hw / "hw.pdf"), str(hw / "hw.pdf")], app_home)
    assert exc.value.code == "duplicate_name"
    assert written(fake) == []


# -- tool ve CLI -----------------------------------------------------------------------------------

def test_submit_tool_visibility_and_outcome(store, world, hw):
    assert "submit_assignment" not in {t.name for t in build_registry().visible()}
    reg = build_registry(Level.WRITE)
    assert "submit_assignment" in {t.name for t in reg.visible()}

    live, _fake, _ = setup_live(store, world)
    ctx = ctx_at(store)
    ctx.live, ctx.app_home = live, Path("/nonexistent")
    args = json.dumps({"id": item_id(store, "assign:55"), "files": [str(hw / "hw.pdf")]})
    assert reg.call("submit_assignment", args, ctx)["error"]["code"] == "approval_unavailable"

    ctx.confirm = UI()
    out = reg.call("submit_assignment", args, ctx)["submission"]
    assert out["outcome"] == "submitted" and out["moodle_status"] == "submitted"
    assert out["files_on_moodle"] == [{"untrusted_filename": "hw.pdf", "size": "13 B"}]
    assert out["remaining"] and out["untrusted_title"] == "HW1"


@pytest.fixture
def cli_env(isolated_home, monkeypatch, world):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text(f'[moodle]\nbase_url = "{BASE}"\n')
    s = Store(connect(isolated_home / "data.db"))
    sync(world, s, at=SYNC_AT)
    return s


def cli_live(monkeypatch, store, world, **kw):
    _, fake, sub = setup_live(store, world, **kw)
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    return fake, sub


def test_cli_submit_declined_by_default(cli_env, world, hw, monkeypatch):
    fake, _ = cli_live(monkeypatch, cli_env, world)
    result = runner.invoke(cli.app, ["submit", "HW1", str(hw / "hw.pdf")], input="\n")
    assert result.exit_code == 1, result.output
    assert "doğrudan TESLİM EDİLMİŞ" in result.output and str(hw / "hw.pdf") in result.output
    assert written(fake) == [] and FAKE_TOKEN not in result.output


def test_cli_submit_with_existing_files_asks_student(cli_env, world, hw, monkeypatch):
    fake, sub = cli_live(monkeypatch, cli_env, world, existing=[("old.pdf", b"OLD")])
    result = runner.invoke(cli.app, ["submit", str(item_id(cli_env, "assign:55")), str(hw / "hw.pdf")],
                           input="k\ny\n")
    assert result.exit_code == 0, result.output
    assert "Teslimdeki mevcut dosyalar ne olsun?" in result.output and "Teslim edildi" in result.output
    assert sorted(n for n, _ in sub.files) == ["hw.pdf", "old.pdf"]

    # Seçim boş bırakılırsa iptal: hiçbir şey yazılmaz.
    fake, _ = cli_live(monkeypatch, cli_env, world, existing=[("old.pdf", b"OLD")])
    result = runner.invoke(cli.app, ["submit", "HW1", str(hw / "hw.pdf")], input="\n")
    assert result.exit_code == 1 and written(fake) == []

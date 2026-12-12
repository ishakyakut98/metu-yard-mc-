"""Dosya indirme: MoodleClient.download, moodle_files ve download_files tool'u / `odtu download`."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.connectors import moodle_live
from odtu_asistan.connectors.moodle import MoodleAPIError, MoodleClient, MoodleError, MoodleForbiddenFunction
from odtu_asistan.connectors.moodle_files import safe_component, safe_target
from odtu_asistan.connectors.moodle_live import LiveError, LiveMoodle
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

from .conftest import FAKE_TOKEN, FakeMoodle
from .harness_world import ASK_AT, SYNC_AT, ctx_at, item_id, no_sleep, sync  # noqa: F401
from .moodle_world import BASE, file_entry, module, standard_world

runner = CliRunner()
PDF = b"%PDF" + b"A" * 996          # file_entry boyutu 1000
LAB = b"%PDF" + b"B" * 996
CSV = b"x,y\n" + b"1" * 996


def attachment(name, size=3):
    return {"filename": name, "filepath": "/", "filesize": size, "mimetype": "application/pdf",
            "fileurl": f"{BASE}/webservice/pluginfile.php/9/mod_assign/introattachment/0/{name}",
            "timemodified": 0, "isexternalfile": False}


@pytest.fixture
def world():
    w = standard_world()
    w.assignments[0]["introattachments"] = [attachment("spec.pdf")]
    w.assignments[0]["activityattachments"] = []
    return w


@pytest.fixture
def store(world):
    s = Store(connect(":memory:"))
    sync(world, s)
    return s


def fake_for(world):
    fake = FakeMoodle(routes=world.routes())
    fake.files = {"1/x/w1.pdf": (PDF, "application/pdf"), "1/x/lab1.pdf": (LAB, "application/pdf"),
                  "1/x/lab1/data.csv": (CSV, "text/csv; charset=UTF-8"),
                  "9/mod_assign/introattachment/0/spec.pdf": (b"abc", "application/pdf")}
    return fake


def live_for(store, world):
    fake = fake_for(world)
    return LiveMoodle(MoodleClient(BASE, fake.client(), token=FAKE_TOKEN), store, clock=lambda: ASK_AT), fake


def pluginfile_requests(fake):
    return [r for r in fake.requests if "/webservice/pluginfile.php/" in r.url.path]


# -- MoodleClient.download --------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://evil.test/webservice/pluginfile.php/1/x/w1.pdf",
    f"{BASE}.evil.test/webservice/pluginfile.php/1/x/w1.pdf",
    f"{BASE}/webservice/rest/server.php",
    f"{BASE}/pluginfile.php/1/x/w1.pdf",
    f"{BASE}/webservice/pluginfile.php/1/../../login/x",
    f"{BASE}/webservice/pluginfile.php/",
])
def test_download_refuses_foreign_urls_without_sending(tmp_path, url):
    fake = FakeMoodle()
    with pytest.raises(MoodleForbiddenFunction):
        MoodleClient(BASE, fake.client(), token=FAKE_TOKEN).download(url, tmp_path / "f")
    assert fake.requests == []


def test_download_sends_token_in_body_only_and_drops_query(tmp_path, world):
    fake = fake_for(world)
    n = MoodleClient(BASE, fake.client(), token=FAKE_TOKEN).download(
        f"{BASE}/webservice/pluginfile.php/1/x/w1.pdf?forcedownload=1", tmp_path / "w1.pdf", expected_size=1000)
    assert n == 1000 and (tmp_path / "w1.pdf").read_bytes() == PDF
    [req] = fake.requests
    assert req.method == "POST" and FAKE_TOKEN not in str(req.url) and not req.url.query
    assert fake.form(req) == {"token": FAKE_TOKEN}


@pytest.mark.parametrize("token,key,code", [
    ("WRONG", "1/x/w1.pdf", "invalidtoken"),        # HTTP 200 + JSON hata
    (FAKE_TOKEN, "1/x/missing.pdf", "filenotfound"),  # HTTP 404 + JSON
])
def test_download_errors_leave_no_file(tmp_path, world, token, key, code):
    fake = fake_for(world)
    with pytest.raises(MoodleAPIError) as exc:
        MoodleClient(BASE, fake.client(), token=token).download(
            f"{BASE}/webservice/pluginfile.php/{key}", tmp_path / "out.pdf")
    assert exc.value.errorcode == code
    assert list(tmp_path.iterdir()) == []


def test_download_size_mismatch_leaves_no_file(tmp_path, world):
    fake = fake_for(world)
    with pytest.raises(MoodleError) as exc:
        MoodleClient(BASE, fake.client(), token=FAKE_TOKEN).download(
            f"{BASE}/webservice/pluginfile.php/1/x/w1.pdf", tmp_path / "w1.pdf", expected_size=5)
    assert exc.value.errorcode == "sizemismatch" and list(tmp_path.iterdir()) == []


def test_download_real_json_file_is_kept(tmp_path):
    fake = FakeMoodle()
    fake.files = {"1/x/data.json": (b'{"a": 1}', "application/json")}
    n = MoodleClient(BASE, fake.client(), token=FAKE_TOKEN).download(
        f"{BASE}/webservice/pluginfile.php/1/x/data.json", tmp_path / "data.json", expected_size=8)
    assert n == 8 and json.loads((tmp_path / "data.json").read_text()) == {"a": 1}


# -- ad temizleme ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,clean", [
    (".bashrc", "bashrc"), ("..", "_"), ("a/b\\c:d", "a_b_c_d"), ("  x\x00y.pdf ", "x_y.pdf"),
    ("rapor.pdf", "rapor.pdf"), ("...", "_"),
])
def test_safe_component(raw, clean):
    assert safe_component(raw) == clean


def test_safe_target_never_leaves_root(tmp_path):
    for parts, name in [(["../../etc"], "passwd"), (["/abs/path"], "/etc/passwd"), ([".."], ".."),
                        (["Lab Files", "../.."], "../x.pdf")]:
        path = safe_target(tmp_path, parts, name)
        assert path.resolve().is_relative_to(tmp_path.resolve())
        assert not any(p.startswith(".") for p in path.relative_to(tmp_path).parts)
    assert len(safe_component("a" * 300 + ".pdf")) <= 120 and safe_component("a" * 300 + ".pdf").endswith(".pdf")


# -- download_item ------------------------------------------------------------------------------

def test_download_resource_folder_child_and_assignment(store, world, tmp_path):
    live, fake = live_for(store, world)
    root = tmp_path / "dl"

    r = live.download_item(item_id(store, "cm:2"), root)
    assert [(p.relative_to(root).as_posix(), n) for p, n in r.saved] == [("CTIS 365/w1.pdf", 1000)]

    r = live.download_item(item_id(store, "cm:3"), root)
    assert sorted(p.relative_to(root).as_posix() for p, _ in r.saved) == [
        "CTIS 365/Lab Files/lab1.pdf", "CTIS 365/Lab Files/lab1/data.csv"]
    assert (root / "CTIS 365/Lab Files/lab1/data.csv").read_bytes() == CSV

    r = live.download_item(item_id(store, "assign:55"), root)
    assert [p.relative_to(root).as_posix() for p, _ in r.saved] == ["CTIS 365/HW1/spec.pdf"]

    # Liste canlı alınırken cmid seçeneği gönderilir; yalnızca LIVE_FUNCTIONS çağrılır.
    forms = fake.calls("core_course_get_contents")
    assert forms[0]["options[0][name]"] == "cmid" and forms[0]["options[0][value]"] == "2"
    sent = {fake.form(r).get("wsfunction") for r in fake.requests if r.url.path.endswith("server.php")}
    assert sent <= moodle_live.LIVE_FUNCTIONS


def test_folder_child_and_conflicts(store, world, tmp_path, monkeypatch):
    monkeypatch.setattr(moodle_live, "MAX_DOWNLOADS", 10)
    live, _ = live_for(store, world)
    root = tmp_path / "dl"
    child = item_id(store, "cm:3:file:/lab1/data.csv")
    r = live.download_item(child, root)
    assert [p.relative_to(root).as_posix() for p, _ in r.saved] == ["CTIS 365/Lab Files/lab1/data.csv"]

    r = live.download_item(child, root)  # aynı ad + aynı boyut: atlanır
    assert r.saved == [] and [why for _, why in r.skipped] == ["already_exists"]

    (root / "CTIS 365/Lab Files/lab1/data.csv").write_bytes(b"degisti")  # farklı boyut: yeni ad
    r = live.download_item(child, root)
    assert [p.name for p, _ in r.saved] == ["data (2).csv"]
    assert (root / "CTIS 365/Lab Files/lab1/data.csv").read_bytes() == b"degisti"


def test_hostile_names_stay_inside_root(world, tmp_path):
    world.contents[101].append(module(30, "folder", "../../Evil", [
        file_entry("../x.pdf", "/../../"), file_entry(".hidden.pdf")]))
    s = Store(connect(":memory:"))
    sync(world, s)
    fake = fake_for(world)
    fake.files["1/x/../../../x.pdf"] = (PDF, "application/pdf")
    live = LiveMoodle(MoodleClient(BASE, fake.client(), token=FAKE_TOKEN), s, clock=lambda: ASK_AT)
    r = live.download_item(item_id(s, "cm:30"), tmp_path / "dl")
    for p, _ in r.saved:
        assert p.resolve().is_relative_to((tmp_path / "dl").resolve())
    # "../" içeren adres token'la gönderilmez; yalnızca o dosya başarısız olur.
    assert ("../x.pdf", "foreignurl") in r.failed


def test_not_downloadable_and_budget(store, world, tmp_path, monkeypatch):
    live, _ = live_for(store, world)
    root = tmp_path / "dl"
    announcement = store.conn.execute("SELECT id FROM items WHERE kind = 'announcement'").fetchone()["id"]
    for target in (item_id(store, "cm:4"), announcement):  # bağlantı, duyuru
        with pytest.raises(LiveError) as exc:
            live.download_item(target, root)
        assert exc.value.code == "not_downloadable"
    with pytest.raises(LiveError) as exc:
        live.download_item(999_999, root)
    assert exc.value.code == "item_not_found"

    monkeypatch.setattr(moodle_live, "MAX_DOWNLOADS", 2)
    live, _ = live_for(store, world)
    live.download_item(item_id(store, "cm:2"), root)
    live.download_item(item_id(store, "cm:2"), root)
    with pytest.raises(LiveError) as exc:
        live.download_item(item_id(store, "cm:2"), root)
    assert exc.value.code == "live_budget"


def test_item_removed_on_moodle(store, world, tmp_path):
    world.contents[101] = [m for m in world.contents[101] if m["id"] != 2]
    live, _ = live_for(store, world)
    with pytest.raises(LiveError) as exc:
        live.download_item(item_id(store, "cm:2"), tmp_path)
    assert exc.value.code == "not_found_on_moodle"


# -- tool ve CLI --------------------------------------------------------------------------------

def test_download_files_tool(store, world, tmp_path):
    live, _ = live_for(store, world)
    ctx = ctx_at(store)
    ctx.live, ctx.download_root = live, tmp_path / "dl"
    out = build_registry().call("download_files", json.dumps({"id": item_id(store, "cm:2")}), ctx)
    d = out["download"]
    assert d["course"] == "CTIS 365" and d["untrusted_title"] == "Week 1 Slides"
    assert d["saved"] == [{"path": str(tmp_path / "dl/CTIS 365/w1.pdf"), "size": "1000 B"}]
    assert "freshness" in out
    no_live = build_registry().call("download_files", json.dumps({"id": 1}), ctx_at(store))
    assert no_live["error"]["code"] == "live_unavailable"


@pytest.fixture
def cli_env(isolated_home, monkeypatch, world, tmp_path):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text(
        f'[moodle]\nbase_url = "{BASE}"\n[files]\ndownload_dir = "{(tmp_path / "dl").as_posix()}"\n')
    s = Store(connect(isolated_home / "data.db"))
    sync(world, s, at=SYNC_AT)
    return s


def test_cli_download_by_id_and_by_name(cli_env, world, monkeypatch, tmp_path):
    assert runner.invoke(cli.app, ["download", "w1"]).exit_code == 1  # token yok

    fake = fake_for(world)
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    result = runner.invoke(cli.app, ["download", "Lab Files"])
    assert result.exit_code == 1 and "id ile seçin" in result.output  # klasör + içindeki dosyalar

    result = runner.invoke(cli.app, ["download", str(item_id(cli_env, "cm:3"))])
    assert result.exit_code == 0, result.output
    assert str(Path("Lab Files/lab1.pdf")) in result.output and FAKE_TOKEN not in result.output  # OS ayırıcısı
    assert (tmp_path / "dl/CTIS 365/Lab Files/lab1/data.csv").read_bytes() == CSV
    assert len(pluginfile_requests(fake)) == 2


def test_mcp_budget_rolls_over_window(store, world, tmp_path):
    from datetime import timedelta

    now = [ASK_AT]
    fake = fake_for(world)
    live = LiveMoodle(MoodleClient(BASE, fake.client(), token=FAKE_TOKEN), store, clock=lambda: now[0],
                      window=timedelta(minutes=10), max_downloads=1)
    live.download_item(item_id(store, "cm:2"), tmp_path)
    with pytest.raises(LiveError) as exc:
        live.download_item(item_id(store, "cm:2"), tmp_path)
    assert "10 dakikada" in exc.value.message
    now[0] = ASK_AT + timedelta(minutes=10)
    live.download_item(item_id(store, "cm:2"), tmp_path)


def test_mcp_downloads_unlimited(store, world, tmp_path):
    from odtu_asistan.connectors.moodle_live import MAX_DOWNLOADS

    fake = fake_for(world)
    live = LiveMoodle(MoodleClient(BASE, fake.client(), token=FAKE_TOKEN), store, unlimited_downloads=True)
    for _ in range(MAX_DOWNLOADS + 2):
        live.download_item(item_id(store, "cm:2"), tmp_path)

"""launchd plist üretimi ve `odtu schedule` komutları (launchctl sahte)."""

import plistlib
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from odtu_asistan.config import load_settings
from odtu_asistan.interfaces import cli
from odtu_asistan.scheduling import launchd

runner = CliRunner()


class FakeLaunchctl:
    def __init__(self, bootstrap_rc=0, print_rc=0):
        self.calls = []
        self.bootstrap_rc = bootstrap_rc
        self.print_rc = print_rc

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        rc = {"bootstrap": self.bootstrap_rc, "print": self.print_rc}.get(cmd[1], 0)
        out = "\tstate = not running\n\trun interval = 7200 seconds\n\tlast exit code = 0\n"
        return subprocess.CompletedProcess(cmd, rc, stdout=out if rc == 0 else "", stderr="boom" if rc else "")


@pytest.mark.skipif(sys.platform == "win32", reason="launchd yalnızca macOS")
def test_plist_contents(isolated_home, tmp_path):
    (isolated_home).mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[sync]\ninterval_minutes = 90\nexam_day_minutes = 0\n[brief]\ntime = "7:05"\n', encoding="utf-8")
    settings = load_settings()
    fake = FakeLaunchctl()
    sync_path, brief_path = launchd.install(settings, directory=tmp_path / "agents", run=fake,
                                            executable="/x/bin/odtu")
    data = plistlib.loads(sync_path.read_bytes())
    assert data["Label"] == launchd.SYNC_LABEL
    assert data["ProgramArguments"] == ["/x/bin/odtu", "sync", "--background"]
    assert data["StartInterval"] == 90 * 60 and data["RunAtLoad"] is True
    assert data["StandardErrorPath"].startswith(str(isolated_home / "logs"))
    assert data["EnvironmentVariables"] == {"ODTU_ASISTAN_HOME": str(isolated_home)}
    brief = plistlib.loads(brief_path.read_bytes())
    assert brief["Label"] == launchd.BRIEF_LABEL
    assert brief["ProgramArguments"] == ["/x/bin/odtu", "brief", "--notify"]
    assert brief["StartCalendarInterval"] == {"Hour": 7, "Minute": 5}
    assert "StartInterval" not in brief and "RunAtLoad" not in brief
    assert brief["StandardErrorPath"] != data["StandardErrorPath"]
    assert [c[1] for c in fake.calls] == ["bootout", "bootstrap", "bootout", "bootstrap"]


def test_brief_time_parsing(isolated_home):
    isolated_home.mkdir(parents=True)
    cfg = isolated_home / "config.toml"
    cfg.write_text('[brief]\ntime = "25:00"\n', encoding="utf-8")
    assert load_settings().brief.time_text == "08:30"  # geçersiz → varsayılan
    cfg.write_text('[brief]\ntime = "06:45"\n[notify]\nenabled = false\n', encoding="utf-8")
    s = load_settings()
    assert (s.brief.hour, s.brief.minute) == (6, 45) and s.notify.enabled is False
    assert s.unknown_keys == ()


@pytest.mark.skipif(sys.platform == "win32", reason="launchd yalnızca macOS")
def test_plist_wakes_on_exam_day_tick(isolated_home, tmp_path):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text("[sync]\ninterval_minutes = 120\n", encoding="utf-8")
    settings = load_settings()
    assert settings.sync.exam_day_minutes == 30
    sync_path, _ = launchd.install(settings, directory=tmp_path / "agents", run=FakeLaunchctl(),
                                   executable="/x/bin/odtu")
    assert plistlib.loads(sync_path.read_bytes())["StartInterval"] == 30 * 60
    assert launchd.installed_interval(tmp_path / "agents") == 30


def test_exam_day_minutes_floor_and_off(isolated_home):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text("[sync]\nexam_day_minutes = 5\n", encoding="utf-8")
    assert load_settings().sync.exam_day_minutes == 15
    (isolated_home / "config.toml").write_text("[sync]\nexam_day_minutes = 0\n", encoding="utf-8")
    s = load_settings().sync
    assert s.exam_day_minutes == 0 and s.tick_minutes == s.interval_minutes


def test_interval_has_floor(isolated_home):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text("[sync]\ninterval_minutes = 1\n", encoding="utf-8")
    assert load_settings().sync.interval_minutes == 30
    assert load_settings().unknown_keys == ()


@pytest.mark.skipif(sys.platform == "win32", reason="launchd yalnızca macOS")
def test_install_failure_reported(isolated_home, tmp_path):
    settings = load_settings()
    try:
        launchd.install(settings, directory=tmp_path, run=FakeLaunchctl(bootstrap_rc=5), executable="/b")
    except RuntimeError as exc:
        assert "boom" in str(exc)
    else:
        raise AssertionError("hata bekleniyordu")


@pytest.mark.skipif(sys.platform == "win32", reason="launchd yalnızca macOS")
def test_uninstall_and_status(tmp_path):
    fake = FakeLaunchctl()
    assert launchd.uninstall(directory=tmp_path, run=fake) is False
    (tmp_path / f"{launchd.SYNC_LABEL}.plist").write_bytes(b"x")
    sync_st, brief_st = launchd.status(directory=tmp_path, run=fake)
    assert sync_st.installed and sync_st.loaded and "run interval = 7200 seconds" in sync_st.detail
    assert brief_st.label == launchd.BRIEF_LABEL and not brief_st.installed
    assert launchd.uninstall(directory=tmp_path, run=fake) is True
    assert not (tmp_path / f"{launchd.SYNC_LABEL}.plist").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="launchd yalnızca macOS")
def test_schedule_cli(isolated_home, tmp_path, monkeypatch):
    fake = FakeLaunchctl(print_rc=113)
    monkeypatch.setattr(cli, "schedule_backend", lambda: launchd)  # her OS'ta launchd yolu
    monkeypatch.setattr(launchd, "_run", fake)
    monkeypatch.setattr(launchd, "agents_dir", lambda: tmp_path)
    monkeypatch.setattr(launchd, "odtu_executable", lambda: "/x/odtu")
    result = runner.invoke(cli.app, ["schedule", "install"])
    assert result.exit_code == 0, result.output
    assert "Kuruldu" in result.output and "120 dakikada" in result.output
    assert "her gün 08:30" in result.output
    assert {p.name for p in tmp_path.glob("*.plist")} == {f"{label}.plist" for label in launchd.LABELS}
    result = runner.invoke(cli.app, ["schedule", "status"])
    assert "yüklü değil" in result.output
    result = runner.invoke(cli.app, ["schedule", "uninstall"])
    assert "Kaldırıldı" in result.output

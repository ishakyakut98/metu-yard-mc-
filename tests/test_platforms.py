"""Platformlar arası parçalar: Windows/systemd zamanlayıcıları, bildirimler, pano, tarayıcı, kilit."""

import sys
import subprocess
import xml.etree.ElementTree as ET

import pytest
from typer.testing import CliRunner

from odtu_asistan import notify, osutil
from odtu_asistan.config import load_settings
from odtu_asistan.connectors import browser
from odtu_asistan.interfaces import cli
from odtu_asistan.scheduling import backend, launchd, systemd, windows
from odtu_asistan.scheduling.lock import sync_lock

runner = CliRunner()


class FakeRun:
    def __init__(self, rc=0, stdout=""):
        self.calls, self.rc, self.stdout = [], rc, stdout

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, self.rc, stdout=self.stdout, stderr="boom" if self.rc else "")


def _settings(home, interval=90, brief="07:45", exam=0):
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(f'[sync]\ninterval_minutes = {interval}\nexam_day_minutes = {exam}\n'
                                      f'[brief]\ntime = "{brief}"\n')
    return load_settings(home)


def test_exam_day_tick_used_by_all_backends(tmp_path):
    """Sınav günü sıklaştırması açıkken zamanlayıcı daha sık uyanır; sync kendini atlar."""
    settings = _settings(tmp_path / "h", interval=120, exam=30)
    assert settings.sync.tick_minutes == 30
    assert "OnUnitActiveSec=30min" in systemd.build_units(settings, "/x/odtu")["odtu-asistan-sync.timer"]
    assert systemd.cron_lines(settings, "/x/odtu")[0].startswith("*/30 * * * *")
    assert "<Interval>PT30M</Interval>" in windows.build_tasks(settings, "/x/odtu")[windows.SYNC_LABEL]


def test_backend_by_platform():
    assert backend("darwin") is launchd
    assert backend("win32") is windows
    assert backend("linux") is systemd
    assert backend("sunos5") is None


# -- systemd ------------------------------------------------------------------

def test_systemd_units(isolated_home, monkeypatch):
    monkeypatch.delenv("ODTU_ASISTAN_HOME")
    settings = _settings(isolated_home.parent / "default-home")
    units = systemd.build_units(settings, '/opt/my apps/bil"kent')
    sync_service = units["odtu-asistan-sync.service"]
    assert 'ExecStart="/opt/my apps/bil\\"kent" "sync" "--background"' in sync_service
    assert "Environment=" not in sync_service
    assert "OnUnitActiveSec=90min" in units["odtu-asistan-sync.timer"]
    brief_timer = units["odtu-asistan-brief.timer"]
    assert "OnCalendar=*-*-* 07:45:00" in brief_timer and "Persistent=true" in brief_timer


@pytest.mark.skipif(sys.platform == "win32", reason="systemd yalnızca Linux")
def test_systemd_passes_custom_home(isolated_home):
    settings = _settings(isolated_home)
    service = systemd.build_units(settings, "/x/odtu")["odtu-asistan-brief.service"]
    assert f'Environment="ODTU_ASISTAN_HOME={isolated_home}"' in service
    assert '"brief" "--notify"' in service


def test_systemd_install_status_uninstall(isolated_home, tmp_path):
    settings = _settings(isolated_home)
    units = tmp_path / "units"
    fake = FakeRun()
    paths = systemd.install(settings, directory=units, run=fake, executable="/x/odtu")
    assert [p.name for p in paths] == ["odtu-asistan-sync.timer", "odtu-asistan-brief.timer"]
    assert len(list(units.iterdir())) == 4
    assert ["systemctl", "--user", "daemon-reload"] in fake.calls
    assert ["systemctl", "--user", "enable", "--now", "odtu-asistan-sync.timer"] in fake.calls

    shown = FakeRun(stdout="ActiveState=active\nLastTriggerUSec=n/a\nNextElapseUSecRealtime=Fri 08:00\n")
    sync_st, _ = systemd.status(directory=units, run=shown)
    assert sync_st.installed and sync_st.loaded and "sonraki = Fri 08:00" in sync_st.detail

    assert systemd.uninstall(directory=units, run=FakeRun()) is True
    assert list(units.iterdir()) == []


def test_systemd_install_failure(isolated_home, tmp_path):
    with pytest.raises(RuntimeError, match="daemon-reload"):
        systemd.install(_settings(isolated_home), directory=tmp_path, run=FakeRun(rc=1), executable="/x/b")


def test_cron_lines(isolated_home):
    lines = systemd.cron_lines(_settings(isolated_home, interval=120, brief="08:30"), "/x/odtu")
    assert lines == ["0 */2 * * * /x/odtu sync --background", "30 8 * * * /x/odtu brief --notify"]


# -- Windows ------------------------------------------------------------------

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def test_windows_task_xml(isolated_home, monkeypatch):
    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setenv("USERNAME", "ogrenci")
    tasks = windows.build_tasks(_settings(isolated_home), r"C:\Users\o\odtu & co.exe")
    sync = ET.fromstring(tasks["sync"].split("\n", 1)[1])
    assert sync.find(".//t:LogonTrigger/t:UserId", NS).text == r"PC\ogrenci"
    assert sync.find(".//t:LogonTrigger/t:Repetition/t:Interval", NS).text == "PT90M"
    assert sync.find(".//t:Exec/t:Command", NS).text == r"C:\Users\o\odtu & co.exe"
    assert sync.find(".//t:Exec/t:Arguments", NS).text == "sync --background"
    assert sync.find(".//t:RunLevel", NS).text == "LeastPrivilege"
    brief = ET.fromstring(tasks["brief"].split("\n", 1)[1])
    assert brief.find(".//t:CalendarTrigger/t:StartBoundary", NS).text.endswith("T07:45:00")
    assert brief.find(".//t:Exec/t:Arguments", NS).text == "brief --notify"


def test_windows_prefers_pythonw(tmp_path, monkeypatch):
    exe = tmp_path / "python.exe"
    exe.write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    monkeypatch.setattr(windows.sys, "executable", str(exe))
    assert windows.command_line() == (str(tmp_path / "pythonw.exe"), ["-m", "odtu_asistan"])


def test_windows_install_refuses_custom_home(isolated_home, tmp_path):
    with pytest.raises(RuntimeError, match="ODTU_ASISTAN_HOME"):
        windows.install(_settings(isolated_home), directory=tmp_path, run=FakeRun(), executable="b.exe")


def test_windows_install_status_uninstall(isolated_home, tmp_path, monkeypatch):
    settings = _settings(isolated_home)
    monkeypatch.delenv("ODTU_ASISTAN_HOME")
    fake = FakeRun()
    paths = windows.install(settings, directory=tmp_path, run=fake, executable="b.exe")
    assert [p.name for p in paths] == ["sync.xml", "brief.xml"]
    assert paths[0].read_bytes()[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16 (schtasks bunu ister)
    assert fake.calls[0][:3] == ["schtasks", "/Create", "/TN"] and fake.calls[0][3] == "\\OdtuAsistan\\sync"
    st = windows.status(directory=tmp_path, run=FakeRun(stdout="son sonuç = 0; sonraki = 2026-11-14T08:30:00"))
    assert st[0].installed and st[0].loaded and "sonraki" in st[0].detail
    assert windows.uninstall(directory=tmp_path, run=FakeRun()) is True
    assert not paths[0].exists()


def test_schedule_cli_unsupported_platform(isolated_home, monkeypatch):
    monkeypatch.setattr(cli, "schedule_backend", lambda: None)
    result = runner.invoke(cli.app, ["schedule", "install"])
    assert result.exit_code == 1 and "desteklenmiyor" in result.output


def test_schedule_cli_uses_backend(isolated_home, tmp_path, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(systemd, "_run", fake)
    monkeypatch.setattr(systemd, "units_dir", lambda: tmp_path)
    monkeypatch.setattr(systemd, "odtu_executable", lambda: "/x/odtu")
    monkeypatch.setattr(systemd, "has_systemctl", lambda: True)
    monkeypatch.setattr(cli, "schedule_backend", lambda: systemd)
    result = runner.invoke(cli.app, ["schedule", "install"])
    assert result.exit_code == 0, result.output
    assert "Kuruldu" in result.output and (tmp_path / "odtu-asistan-sync.timer").exists()
    result = runner.invoke(cli.app, ["schedule", "status"])
    assert "systemd: yüklü değil" in result.output


# -- bildirimler --------------------------------------------------------------

def test_windows_notifier_keeps_text_out_of_script(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_run", lambda cmd, env=None: calls.append((cmd, env))
                        or subprocess.CompletedProcess(cmd, 0))
    evil = "'); Remove-Item ~ -Recurse; ('"
    assert notify.WindowsNotifier().send(f"Bilkent {evil}", "satır\x07 1")
    [(cmd, env)] = calls
    assert cmd[-1] == notify._PS_SCRIPT and evil not in cmd[-1]
    assert "CreateTextNode($env:BILKENT_NOTIFY_TITLE)" in cmd[-1]
    assert env[notify.TITLE_ENV] == f"Bilkent {evil}" and env[notify.BODY_ENV] == "satır 1"


def test_linux_notifier_escapes_markup(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_run", lambda cmd: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    assert notify.LinuxNotifier().send("-u critical", "<b>yeni</b> & not")
    [cmd] = calls
    assert cmd[:3] == ["notify-send", "--app-name=ODTÜ Asistan", "--"]
    assert cmd[3] == "-u critical" and cmd[4] == "&lt;b&gt;yeni&lt;/b&gt; &amp; not"


def test_default_notifier(monkeypatch):
    assert isinstance(notify.default_notifier("darwin"), notify.MacNotifier)
    assert isinstance(notify.default_notifier("win32"), notify.WindowsNotifier)
    monkeypatch.setattr(notify.shutil, "which", lambda name: None)
    assert isinstance(notify.default_notifier("linux"), notify.NullNotifier)
    monkeypatch.setattr(notify.shutil, "which", lambda name: "/usr/bin/notify-send")
    assert isinstance(notify.default_notifier("linux"), notify.LinuxNotifier)


# -- pano, tarayıcı, kilit ----------------------------------------------------

def test_clipboard_commands(monkeypatch):
    assert osutil._clipboard_command("darwin") == (["pbcopy"], "utf-8")
    assert osutil._clipboard_command("win32") == (["clip"], "utf-16-le")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(osutil.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert osutil._clipboard_command("linux") == (["wl-copy"], "utf-8")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    assert osutil._clipboard_command("linux")[0][0] == "xclip"
    monkeypatch.setattr(osutil.shutil, "which", lambda name: None)
    assert osutil._clipboard_command("linux") is None
    assert osutil.copy_to_clipboard("x", "linux") is False


def test_browser_channels():
    assert browser.channels("chrome", "darwin") == ["chrome", None]
    assert browser.channels("chrome", "win32") == ["chrome", "msedge", None]
    assert browser.channels(None, "linux") == [None]


def test_launch_chromium_falls_back(monkeypatch):
    from playwright.sync_api import Error as PlaywrightError

    tried = []

    class Chromium:
        def launch(self, channel, headless):
            tried.append(channel)
            if channel == "chrome":
                raise PlaywrightError("Chromium distribution 'chrome' is not found")
            return "browser"

    monkeypatch.setattr(browser.sys, "platform", "darwin")
    pw = type("PW", (), {"chromium": Chromium()})()
    assert browser.launch_chromium(pw, "chrome", headless=True) == "browser"
    assert tried == ["chrome", None]


def test_launch_chromium_hint_when_nothing_works(monkeypatch):
    from playwright.sync_api import Error as PlaywrightError

    class Chromium:
        def launch(self, channel, headless):
            raise PlaywrightError("Executable doesn't exist")

    monkeypatch.setattr(browser.sys, "platform", "linux")
    with pytest.raises(PlaywrightError, match="install-browser"):
        browser.launch_chromium(type("PW", (), {"chromium": Chromium()})(), "chrome", headless=False)


def test_sync_lock_is_exclusive(tmp_path):
    with sync_lock(tmp_path) as first:
        assert first is True
        with sync_lock(tmp_path) as second:
            assert second is False
    with sync_lock(tmp_path) as again:
        assert again is True

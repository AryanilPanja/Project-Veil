"""macOS RAM-disk runtime directory (ramdisk.py)."""

import os
import plistlib
import pwd
import sys
from pathlib import Path

import pytest

from veil import paths, ramdisk
from veil.crypto.keystore import KeyStore
from veil.errors import UnsafeEnvironment
from veil.exitcodes import ExitCode
from veil.persona.status import persona_status
from veil.persona.store import PersonaStore

real = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("VEIL_TEST_RAMDISK") != "1",
    reason="set VEIL_TEST_RAMDISK=1 on macOS to create the real RAM disk",
)


def info_plist(path: str, dev: str) -> str:
    return plistlib.dumps(
        {"images": [{"image-path": path, "system-entities": [{"dev-entry": dev}]}]}
    ).decode()


class FakeTools:
    """Answers mount / hdiutil info / diskutil like macOS would, and records every call."""

    def __init__(self, point, *, image="ram://32768", mounted=False):
        self.point, self.image, self.mounted, self.calls = str(point), image, mounted, []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == ramdisk.MOUNT:
            return f"/dev/disk9 on {self.point} (hfs, local)\n" if self.mounted else ""
        if argv[0] == ramdisk.HDIUTIL:
            return info_plist(self.image, "/dev/disk9")
        if argv[:3] == [ramdisk.DISKUTIL, "image", "attach"]:
            return "/dev/disk9\n"
        if argv[:2] == [ramdisk.DISKUTIL, "mount"]:
            self.mounted = True
        return ""


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    base = tmp_path / "T"
    base.mkdir(mode=0o700)
    monkeypatch.setattr(ramdisk, "user_temp_dir", lambda: base)
    return base


def test_creates_and_verifies(temp_dir):
    tools = FakeTools(temp_dir / "veil-runtime")
    assert ramdisk.ensure(tools) == temp_dir / "veil-runtime"
    tools_run = {Path(c[0]).name if c[0] != ramdisk.DISKUTIL else c[1] for c in tools.calls}
    assert {"image", "newfs_hfs", "mount"} <= tools_run
    mount = next(c for c in tools.calls if c[:2] == [ramdisk.DISKUTIL, "mount"])
    assert ramdisk.MOUNT_OPTIONS in mount
    assert "nobrowse" in ramdisk.MOUNT_OPTIONS


def test_reuses_existing_mount(temp_dir):
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    tools = FakeTools(temp_dir / "veil-runtime", mounted=True)
    ramdisk.ensure(tools)
    assert not any(c[:3] == [ramdisk.DISKUTIL, "image", "attach"] for c in tools.calls)


def test_second_call_runs_no_subprocess(temp_dir):
    tools = FakeTools(temp_dir / "veil-runtime", mounted=True)
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    assert ramdisk.ensure(tools) == temp_dir / "veil-runtime"
    first = len(tools.calls)
    assert first > 0
    assert ramdisk.ensure(tools) == temp_dir / "veil-runtime"
    assert len(tools.calls) == first


def _no_proc(_path):
    raise FileNotFoundError


def test_runtime_dir_twice_runs_no_subprocess(temp_dir, monkeypatch):

    tools = FakeTools(temp_dir / "veil-runtime", mounted=True)
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    monkeypatch.setattr(ramdisk, "_run", tools)
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(temp_dir))  # set, but macOS has no /proc
    paths.runtime_dir(_no_proc)
    first = len(tools.calls)
    assert first > 0
    assert paths.runtime_dir(_no_proc) == temp_dir / "veil-runtime" / "veil"
    assert len(tools.calls) == first


def _only_looked(tools):
    return {c[0] for c in tools.calls} <= {ramdisk.MOUNT, ramdisk.HDIUTIL}


@pytest.fixture
def status_on_mac(temp_dir, tmp_path, monkeypatch, capsys):
    """`persona status` as on a Mac, with fake tools; creating a disk fails the test."""

    def forbidden(*_a, **_k):
        raise AssertionError("persona status tried to create or mount the RAM disk")

    monkeypatch.setattr(ramdisk, "ensure", forbidden)
    monkeypatch.setattr(ramdisk, "_create", forbidden)
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    def run(tools):
        monkeypatch.setattr(ramdisk, "_run", tools)
        config = tmp_path / "config"
        code = persona_status(KeyStore(config), PersonaStore(config), _no_proc)
        return code, capsys.readouterr().out

    return run


@pytest.mark.parametrize("xdg", [False, True])
def test_status_does_not_mount(temp_dir, status_on_mac, monkeypatch, xdg):
    if xdg:  # set, but macOS has no /proc: the other road to the RAM disk
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(temp_dir))
    tools = FakeTools(temp_dir / "veil-runtime")
    code, out = status_on_mac(tools)
    assert code == ExitCode.OK
    assert "runtime dir: not mounted" in out
    assert tools.calls
    assert _only_looked(tools)
    assert not (temp_dir / "veil-runtime").exists()


def test_status_reports_a_mounted_disk(temp_dir, status_on_mac):
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    tools = FakeTools(temp_dir / "veil-runtime", mounted=True)
    code, out = status_on_mac(tools)
    assert code == ExitCode.OK
    assert "runtime dir: ok" in out
    assert _only_looked(tools)


@pytest.mark.parametrize("problem", ["disk-backed", "symlink"])
def test_status_fails_where_edit_would_refuse(temp_dir, status_on_mac, problem):
    point = temp_dir / "veil-runtime"
    if problem == "symlink":
        point.symlink_to(temp_dir)
        tools = FakeTools(point)
    else:
        point.mkdir(mode=0o700)
        tools = FakeTools(point, image="disk.dmg", mounted=True)
    code, out = status_on_mac(tools)
    assert code == ExitCode.UNSAFE_ENVIRONMENT
    assert "runtime dir: FAILED" in out
    assert _only_looked(tools)


def test_status_on_linux_checks_mountinfo_only(temp_dir, tmp_path, monkeypatch, capsys):
    base = tmp_path / "run"
    base.mkdir(mode=0o700)
    mountinfo = f"1 0 0:1 / / rw - ext4 x rw\n2 1 0:2 / {base.resolve()} rw - tmpfs t rw\n"
    files = {"/proc/self/mountinfo": mountinfo, "/proc/swaps": "header\n"}
    tools = FakeTools(temp_dir / "veil-runtime")
    monkeypatch.setattr(ramdisk, "_run", tools)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(base))
    assert paths.runtime_ready(files.__getitem__) is True
    config = tmp_path / "config"
    assert persona_status(KeyStore(config), PersonaStore(config), files.__getitem__) == ExitCode.OK
    assert "runtime dir: ok" in capsys.readouterr().out
    assert tools.calls == []


def test_changed_identity_triggers_a_full_check(temp_dir, monkeypatch):
    tools = FakeTools(temp_dir / "veil-runtime", mounted=True)
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    ramdisk.ensure(tools)
    first = len(tools.calls)
    monkeypatch.setattr(ramdisk, "_identity", lambda _p: (1, 2))
    ramdisk.ensure(tools)
    assert len(tools.calls) > first


def test_refuses_a_disk_backed_image(temp_dir):
    (temp_dir / "veil-runtime").mkdir(mode=0o700)
    tools = FakeTools(temp_dir / "veil-runtime", image="/Users/x/disk.dmg", mounted=True)
    with pytest.raises(UnsafeEnvironment, match="not in memory"):
        ramdisk.ensure(tools)


def test_refuses_open_temp_dir(temp_dir):
    temp_dir.chmod(0o755)
    with pytest.raises(UnsafeEnvironment, match="accessible to other users"):
        ramdisk.ensure(FakeTools(temp_dir / "veil-runtime"))


def test_failed_mount_ejects_the_new_device(temp_dir):
    tools = FakeTools(temp_dir / "veil-runtime")

    def failing(argv):
        if argv[:2] == [ramdisk.DISKUTIL, "mount"]:
            tools.calls.append(list(argv))
            raise UnsafeEnvironment("diskutil failed (exit 1)")
        return tools(argv)

    with pytest.raises(UnsafeEnvironment):
        ramdisk.ensure(failing)
    assert [ramdisk.DISKUTIL, "eject", "/dev/disk9"] in tools.calls


def test_garbage_hdiutil_output_is_not_ram():
    assert ramdisk.is_ram_backed("/dev/disk9", lambda _argv: "not a plist") is False


def test_tests_cannot_reach_the_real_tools():
    with pytest.raises(AssertionError, match="real macOS RAM disk"):
        ramdisk._run([ramdisk.MOUNT])


@real
@pytest.mark.real_ramdisk
def test_real_ramdisk_round_trip(monkeypatch):
    # conftest points HOME at a temp dir; diskutil's image framework needs the real one.
    monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)
    point = ramdisk.ensure()
    probe = point / "probe.txt"
    probe.write_text("synthetic", encoding="utf-8")
    assert ramdisk.is_ram_backed(ramdisk.mounted_device(point))
    probe.unlink()
    assert ramdisk.eject() is True
    assert ramdisk.mounted_device(point) is None

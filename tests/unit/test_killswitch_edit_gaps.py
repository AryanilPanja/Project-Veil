"""Coverage gaps in the kill switch and persona edit (T9).

Every test uses the conftest fakes: the watcher, timers, keyring, editor, desktop and runtime dir
are all in-memory or per-test. Synthetic persona only; assertions on output carry codes and
counts, never persona values. No real `veil on/off/edit` command is run.
"""

import sys
import threading
from datetime import timedelta

import pytest

from tests.unit.test_edit import (
    BROKEN,
    DRAFT,
    Answers,
    FakeEditor,
    replace,
    run_edit,
    stored_text,
)
from tests.unit.test_edit import (
    imported as imported,
)
from tests.unit.test_edit import (
    ready as ready,
)
from tests.unit.test_edit import (
    runtime as runtime,
)
from tests.unit.test_edit import (
    tty as tty,
)
from tests.unit.test_killswitch import M30, T0, Runs
from tests.unit.test_killswitch import config as config
from veil import killswitch, paths
from veil.errors import Aborted, StorageError, UnsafeEnvironment, ValidationFailed, VeilError
from veil.exitcodes import ExitCode
from veil.killswitch import (
    OFF,
    Switch,
    SystemdTimers,
    SystemdWatcher,
    parse_duration,
    read_switch,
    write,
)
from veil.persona import canary, edit
from veil.persona.report import make_report
from veil.persona.store import Payload, PersonaStore

# Bound at import time: conftest's autouse fakes replace these during each test.
REAL_DETECT_WATCHER = killswitch.detect_watcher
REAL_DETECT_TIMERS = killswitch.detect_timers

# ── kill switch: corrupt state, directories, detection and timers ────────────


def test_state_with_a_non_string_timestamp_is_untrusted(config):
    """Corrupt input fails closed: a problem is reported and no time limit is believed."""
    config.mkdir(parents=True, mode=0o700)
    state = killswitch.state_path(config)
    state.write_text('{"format": 2, "on": true, "since": 5}', encoding="ascii")
    state.chmod(0o600)
    switch, problem = read_switch(config)
    assert switch == OFF
    assert problem
    assert "5" not in problem  # no value in the message


def test_unit_dir_uses_the_sandbox_config():
    assert killswitch.unit_dir() == paths.config_dir().parent / "systemd" / "user"


def test_detect_watcher_with_and_without_systemctl(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # macOS always picks launchd
    assert isinstance(REAL_DETECT_WATCHER(lambda name: "/bin/" + name), SystemdWatcher)
    assert isinstance(REAL_DETECT_WATCHER(lambda name: None), killswitch.NoWatcher)


def test_detect_timers_with_and_without_systemd_run(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # macOS always picks launchd
    both = REAL_DETECT_TIMERS(lambda name: "/bin/" + name)
    assert isinstance(both, SystemdTimers)
    assert isinstance(REAL_DETECT_TIMERS(lambda name: None), killswitch.NoTimers)


class TestScheduleCheck:
    def timers(self, runs):
        env = {"XDG_CONFIG_HOME": "/cfg", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/bus"}
        return SystemdTimers("/sr", "/sc", python="/py", env=env, run=runs)

    def test_success(self):
        runs = Runs()
        assert self.timers(runs).schedule_check(timedelta(seconds=5)) is True
        assert runs.argvs[0] == ["/sc", "--user", "stop", "veil-check.timer"]
        argv = runs.argvs[1]
        assert "--unit=veil-check" in argv
        assert "--on-active=5s" in argv
        assert "--setenv=XDG_CONFIG_HOME=/cfg" in argv
        assert "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/bus" in argv
        assert argv[-5:] == ["/py", "-m", "veil", "kill-switch-timer", "check"]

    def test_failure_is_reported_not_raised(self):
        assert self.timers(lambda argv: 1).schedule_check(timedelta(seconds=5)) is False


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, []),
        (
            {"XDG_CONFIG_HOME": "/cfg", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/bus"},
            ["--setenv=XDG_CONFIG_HOME=/cfg", "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/bus"],
        ),
    ],
)
def test_timer_argv_repeat_and_setenv(env, expected):
    argv = killswitch.timer_argv(
        "/sr", "unit", timedelta(seconds=7), ["x"], repeat=True, env=env, python="/py"
    )
    assert "--on-unit-active=7s" in argv
    assert [arg for arg in argv if arg.startswith("--setenv=")] == expected
    assert argv[-1] == "x"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1m", timedelta(minutes=1)), ("60s", timedelta(minutes=1)), ("24h", timedelta(hours=24))],
)
def test_duration_boundaries(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["24h1m", "0s", chr(0x661) + chr(0x660) + "m", "99999s"])
def test_invalid_duration_boundaries(text):
    with pytest.raises(ValueError):  # noqa: PT011
        parse_duration(text)


def test_corrupt_state_never_switches_off_by_itself(config, copy_watcher, switch_timers):
    """A timer with no trustworthy end time leaves the running watcher alone (ADR-0022)."""
    config.mkdir(parents=True, mode=0o700)
    killswitch.state_path(config).write_text("{", encoding="ascii")
    killswitch.state_path(config).chmod(0o600)
    copy_watcher.running = True
    reading = killswitch.read(config, copy_watcher)
    assert reading.problem
    assert reading.is_on(T0)
    assert killswitch.on_timer("expire", config, copy_watcher, switch_timers, T0 + M30) is None
    assert copy_watcher.running
    assert switch_timers.cancelled == 0


def test_write_then_read_with_end_time_round_trips(config):
    write(config, Switch(True, T0, T0 + M30))
    assert read_switch(config) == (Switch(True, T0, T0 + M30), None)


# ── persona edit: defensive branches ─────────────────────────────────────────


def test_vi_detection_when_version_probe_fails(tmp_path, monkeypatch):
    """A probe that fails is treated as 'not vim', so the editor is refused."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    vi = bindir / "vi"
    vi.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    vi.chmod(0o755)

    def explode(*_args, **_kwargs):
        raise OSError("probe failed")

    monkeypatch.setattr(edit.subprocess, "run", explode)
    with pytest.raises(UnsafeEnvironment, match="unknown editor"):
        edit.editor_command("vi", tmp_path / "f", tmp_path, base_env={"PATH": str(bindir)})


def test_ask_what_next_delegates_to_the_terminal_chooser(monkeypatch):
    seen = {}

    def choose(prompt, choices, default):
        seen.update(prompt=prompt, choices=choices, default=default)
        return "k"

    monkeypatch.setattr(edit.ui, "choose", choose)
    assert edit.ask_what_next("the problem") == "k"
    assert seen["choices"] == edit.CHOICES
    assert seen["default"] == "k"
    assert seen["prompt"].startswith("veil: ")
    assert "the problem" in seen["prompt"]


def test_persona_without_a_canary_is_refused(imported, runtime, tty, monkeypatch, capsys):
    """A store with no canary cannot be edited: fail before any plaintext is shown."""
    _, read, _ = runtime
    plaintext = canary.remove(stored_text(imported)).encode()
    monkeypatch.setattr(PersonaStore, "load", lambda self, identity: Payload(plaintext))
    with pytest.raises(ValidationFailed, match="no canary") as info:
        run_edit(imported, read, FakeEditor())
    assert info.value.exit_code == ExitCode.FINDINGS
    out = capsys.readouterr()
    assert "Jane" not in out.out + out.err
    assert "Alex" not in out.out + out.err


def test_resume_draft_with_no_changes_removes_the_draft(ready, capsys):
    home, read, _ = ready
    with pytest.raises(Aborted):
        run_edit(home, read, FakeEditor(replace(*BROKEN)), choose=Answers("k"))
    before = (home.config / "persona.age").read_bytes()
    capsys.readouterr()
    # Reverting the draft's broken line makes the editor's text equal the saved persona:
    # that is the "no changes" path, which drops the draft we just resumed.
    revert = replace("not_a_field: 1\n", "")
    result = run_edit(home, read, FakeEditor(revert), resume_draft=True)
    assert result == edit.EditResult(changed=False, saved=False, warnings=0)
    assert not (home.config / DRAFT).exists()
    assert (home.config / "persona.age").read_bytes() == before
    assert "no changes" in capsys.readouterr().err


def test_save_failure_and_draft_failure_keep_the_original_store(ready, monkeypatch):
    """When both writes fail, the save error wins and the session is still wiped."""
    from veil.persona.draft import DraftStore

    home, read, base = ready
    before = (home.config / "persona.age").read_bytes()

    def fail_save(self, *_args, **_kwargs):
        raise StorageError("save failed")

    def fail_draft(self, *_args, **_kwargs):
        raise StorageError("draft failed")

    monkeypatch.setattr(PersonaStore, "save", fail_save)
    monkeypatch.setattr(DraftStore, "save", fail_draft)
    with pytest.raises(StorageError, match="save failed"):
        run_edit(home, read, FakeEditor(replace("fidelity: semantic", "fidelity: loose")))
    assert (home.config / "persona.age").read_bytes() == before
    assert list((base / "veil").iterdir()) == []


def test_success_without_findings_prints_nothing(ready, monkeypatch, capsys):
    """The no-findings branch is quiet: not even a value-free report is printed."""
    home, read, _ = ready
    monkeypatch.setattr(edit, "check_bytes", lambda data: make_report([]))
    result = run_edit(home, read, FakeEditor(replace("fidelity: semantic", "fidelity: loose")))
    assert result.saved
    captured = capsys.readouterr()
    assert captured.out == ""


def test_signal_guards_are_no_ops_on_a_worker_thread():
    """Signals can only be handled on the main thread; the guards must simply yield there."""
    seen = []

    def worker():
        with edit._terminate_as_interrupt():
            seen.append("terminate")
        with edit._editor_owns_ctrl_c():
            seen.append("ctrl-c")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert seen == ["terminate", "ctrl-c"]


def test_wipe_session_falls_back_when_secure_remove_fails(tmp_path, monkeypatch):
    """A failing secure remove still removes the entry: no plaintext is left behind."""
    session = tmp_path / "edit-gap"
    session.mkdir(mode=0o700)
    victim = session / "f"
    victim.write_text("synthetic placeholder", encoding="utf-8")
    real_remove = edit.fsutil.secure_remove

    def flaky(path, what):
        if path == victim:
            raise VeilError("secure remove failed")
        return real_remove(path, what)

    monkeypatch.setattr(edit.fsutil, "secure_remove", flaky)
    edit.wipe_session(session)
    assert not session.exists()
    assert not victim.exists()


def test_unicode_edit_is_stored_and_reports_no_values(ready, capsys):
    """Indic text goes through the same fail-closed path; output stays value-free."""
    home, read, _ = ready
    word = "নমুনা"  # synthetic test word, not a persona value
    # A comment keeps the document valid without colliding with the fixture's existing keys.
    change = replace("fidelity: semantic", f"fidelity: semantic\n# synthetic unicode: {word}")
    result = run_edit(home, read, FakeEditor(change))
    assert result.saved
    assert word in stored_text(home)
    captured = capsys.readouterr()
    for value in ("Jane", "Alex", "জেন", "অ্যালেক্স"):
        assert value not in captured.out + captured.err

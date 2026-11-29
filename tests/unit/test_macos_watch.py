"""macOS watcher: the polling loop, the launchd agent, osascript notifications and dialogs."""

import contextlib
import plistlib
import sys

import pytest

from veil import killswitch
from veil.clip import ask, macnotify, macwatch, watch
from veil.clip import notify as notifymod
from veil.clip.commands import Skip
from veil.clip.notify import Message
from veil.clip.proc import Captured

# Bound before conftest replaces the detectors with fakes.
REAL = {
    "watcher": killswitch.detect_watcher,
    "timers": killswitch.detect_timers,
    "chooser": killswitch.detect_chooser,
    "notify": notifymod.detect,
    "ask": ask.detect,
}


class Script:
    """A fake clock and pasteboard: `counts` are successive changeCount reads."""

    def __init__(self, counts, *, idle=0.0, clock_ok=10**9):
        self.counts, self.idle, self.clock_ok = list(counts), idle, clock_ok
        self.copies = self.clock_calls = 0
        self.slept: list[float] = []
        self.now = 0.0

    def change_count(self):
        if not self.counts:
            raise StopIteration  # ends the test loop
        return self.counts.pop(0)

    def on_copy(self):
        self.copies += 1

    def on_clock(self):
        self.clock_calls += 1
        return self.clock_calls <= self.clock_ok

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def run(self):
        with contextlib.suppress(StopIteration):
            macwatch.run(
                self.change_count,
                self.on_copy,
                self.on_clock,
                idle=lambda: self.idle,
                sleep=self.sleep,
                monotonic=lambda: self.now,
            )


def test_copy_then_own_write_each_get_one_run():
    # start 5; poll 5; poll 6 (copy) -> on_copy; poll 7 (veil's own write: the callback
    # skips it as its own); poll 7; poll 7
    script = Script([5, 5, 6, 7, 7, 7])
    script.run()
    assert script.copies == 2


def test_copy_made_while_on_copy_runs_is_not_absorbed():
    counts = iter([5, 5, 6, 9, 9, 9])
    seen: list[int] = []
    state = {"count": 0}

    def change_count():
        state["count"] = next(counts)  # StopIteration ends the loop
        return state["count"]

    def on_copy():
        # the user copies again (count 9) while the first copy is being sanitized
        seen.append(state["count"])

    with contextlib.suppress(StopIteration):
        macwatch.run(
            change_count,
            on_copy,
            lambda: True,
            idle=lambda: 0.0,
            sleep=lambda _s: None,
            monotonic=lambda: 0.0,
        )
    # copy 6 ran, then the poll that read 9 ran again: the second copy is sanitized
    assert seen == [6, 9]


def test_image_write_bumps_change_count_and_is_ignored():
    from tests.helpers.fakeclip import FakeBoard
    from tests.unit.test_imagemeta import build_png
    from veil.clip import commands

    png, _ = build_png((b"tEXt", b"Author\x00Jane Doe"))
    board = FakeBoard({"image/png": png})
    counter = [10]
    outcomes = []

    def on_copy():
        outcomes.append(commands.sanitize(board, lambda: pytest.fail("must not load"), auto=True))
        counter[0] = 12  # pasteboard.write_image bumps changeCount

    polls = iter([10, 11, 12, 12])  # initial 10; poll 11 (copy); poll 12 (veil's write); poll 12
    ticks = 0

    def next_count():
        nonlocal ticks
        ticks += 1
        if ticks == 3:
            return counter[0]
        return next(polls)

    with contextlib.suppress(StopIteration):
        macwatch.run(
            next_count,
            on_copy,
            lambda: True,
            idle=lambda: 0.0,
            sleep=lambda _s: None,
            monotonic=lambda: 0.0,
        )
    # the poll that sees veil's own image write runs once more and skips it as its own
    assert len(outcomes) == 2
    assert outcomes[0].image_removed == 1
    assert outcomes[1].skipped is Skip.OWN
    assert len(board.image_writes) == 1


def test_polls_fast_while_active_and_slow_when_idle():
    active = Script([1, 1, 1])
    active.run()
    assert set(active.slept) == {macwatch.ACTIVE_SECONDS}
    idle = Script([1, 1, 1], idle=macwatch.IDLE_AFTER_SECONDS + 1)
    idle.run()
    assert set(idle.slept) == {macwatch.IDLE_SECONDS}


def test_off_at_start_never_polls():
    script = Script([1], clock_ok=0)
    script.run()
    assert script.slept == []


def test_clock_check_ends_the_loop():
    polls = int(macwatch.CLOCK_CHECK_SECONDS / macwatch.ACTIVE_SECONDS) + 5
    script = Script([1] * (polls + 10), clock_ok=1)
    script.run()
    assert script.clock_calls == 2
    assert len(script.slept) <= polls


def test_watch_run_on_macos_does_not_need_wayland(monkeypatch):
    called = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(watch, "run_macos", lambda: called.append(True))
    watch.run(which=lambda _name: None, env={}, execv=lambda *_a: pytest.fail("execv"))
    assert called == [True]


def test_run_macos_fast_path_skips_cli_main(monkeypatch, copy_watcher, switch_timers):
    from veil import cli, paths
    from veil.clip import pasteboard

    now = killswitch.utc_now()
    killswitch.switch_on(paths.config_dir(), copy_watcher, switch_timers, now)

    counts = iter([1, 2, 2])
    auto_calls: list[int] = []

    def fake_sanitize_auto(**_k):
        auto_calls.append(1)
        killswitch.switch_off(paths.config_dir(), copy_watcher, switch_timers)
        return 0

    monkeypatch.setattr(pasteboard, "change_count", lambda: next(counts))
    monkeypatch.setattr(cli, "sanitize_auto", fake_sanitize_auto)
    monkeypatch.setattr(cli, "main", lambda *_a: pytest.fail("cli.main must not run per copy"))
    monkeypatch.setattr(macwatch, "idle_seconds", lambda: 0.0)
    monkeypatch.setattr(macwatch, "CLOCK_CHECK_SECONDS", 0.0)
    monkeypatch.setattr(macwatch.time, "sleep", lambda _s: None)
    watch.run_macos()
    assert auto_calls == [1]


@pytest.mark.skipif(sys.platform != "darwin", reason="CoreGraphics is macOS only")
def test_idle_seconds_reads_core_graphics():
    assert macwatch.idle_seconds() >= 0.0


# ── launchd ──────────────────────────────────────────────────────────────────


def agent(tmp_path, codes=None):
    calls = []

    def run(argv):
        calls.append(list(argv))
        return (codes or {}).get(argv[1], 0)

    def capture(argv):
        calls.append(list(argv))
        return (codes or {}).get(argv[1], 0), LAUNCHCTL_RUNNING

    watcher = killswitch.LaunchdWatcher(
        tmp_path / "LaunchAgents", python="/opt/py 3/python", env={"XDG_CONFIG_HOME": "/x y"},
        uid=501, run=run, capture=capture,
    )  # fmt: skip
    return watcher, calls


def test_plist_runs_the_watcher_and_survives_odd_paths(tmp_path):
    watcher, _ = agent(tmp_path)
    data = plistlib.loads(watcher.plist_bytes())
    assert data["Label"] == killswitch.LAUNCHD_LABEL
    assert data["ProgramArguments"] == ["/opt/py 3/python", "-m", "veil", "clip", "watch"]
    assert data["KeepAlive"] == {"SuccessfulExit": False}
    assert data["EnvironmentVariables"] == {"XDG_CONFIG_HOME": "/x y"}
    assert data["StandardErrorPath"] == "/dev/null"


def test_start_writes_plist_and_bootstraps(tmp_path):
    watcher, calls = agent(tmp_path)
    assert watcher.start() is True
    assert watcher.plist_path.exists()
    assert oct(watcher.plist_path.stat().st_mode & 0o777) == "0o644"
    verbs = [c[1] for c in calls]
    assert verbs == ["bootout", "bootstrap", "print"]
    assert calls[1][2:] == ["gui/501", str(watcher.plist_path)]


def test_failed_bootstrap_reports_false(tmp_path):
    watcher, _ = agent(tmp_path, codes={"bootstrap": 5})
    assert watcher.start() is False


def test_stop_removes_plist_before_bootout(tmp_path):
    watcher, _ = agent(tmp_path)
    watcher.start()
    seen = []
    watcher._run = lambda argv: seen.append(watcher.plist_path.exists()) or 0
    watcher.stop()
    assert seen == [False]


LAUNCHCTL_RUNNING = """gui/501/io.github.veil.watch = {
\tactive count = 1
\tpath = /Users/x/Library/LaunchAgents/io.github.veil.watch.plist
\tstate = running

\tprogram = /opt/py/python
\tpid = 4242
\tproperties = keepalive | runatload
}
"""
LAUNCHCTL_THROTTLED = """gui/501/io.github.veil.watch = {
\tactive count = 0
\tstate = spawn scheduled
\tlast exit code = 1
\tproperties = keepalive | runatload
\tjetsam properties = {
\t\tstate = ignored
\t}
}
"""
LAUNCHCTL_NOT_RUNNING = LAUNCHCTL_THROTTLED.replace("spawn scheduled", "not running")


def agent_with_print(tmp_path, code, output):
    watcher, _ = agent(tmp_path)
    watcher._capture = lambda argv: (code, output) if argv[1] == "print" else (0, "")
    return watcher


def test_active_needs_a_running_process(tmp_path):
    assert agent_with_print(tmp_path, 0, LAUNCHCTL_RUNNING).active() is True


@pytest.mark.parametrize("output", [LAUNCHCTL_THROTTLED, LAUNCHCTL_NOT_RUNNING])
def test_loaded_but_not_running_is_not_active(tmp_path, output):
    watcher = agent_with_print(tmp_path, 0, output)
    assert watcher.loaded() is True
    assert watcher.active() is False


def test_not_loaded_is_not_active(tmp_path):
    watcher = agent_with_print(tmp_path, 113, "Could not find service")
    assert watcher.loaded() is False
    assert watcher.active() is False


def test_status_warns_when_on_but_the_agent_is_down(tmp_path, monkeypatch, capsys):
    from veil import cli, paths

    watcher = agent_with_print(tmp_path, 0, LAUNCHCTL_THROTTLED)
    monkeypatch.setattr(killswitch, "detect_watcher", lambda *a, **k: watcher)
    killswitch.write(paths.config_dir(), killswitch.Switch(True, killswitch.utc_now(), None))
    assert cli.main(["status"]) != 0
    captured = capsys.readouterr()
    assert "isn't running" in captured.err
    assert "NOT sanitized" in captured.err
    assert "OFF" in captured.out


def test_on_timer_check_reports_a_loaded_but_stopped_agent(tmp_path):
    from veil import paths

    watcher = agent_with_print(tmp_path, 0, LAUNCHCTL_NOT_RUNNING)
    config = paths.config_dir()
    now = killswitch.utc_now()
    killswitch.write(config, killswitch.Switch(True, now, None))
    message = killswitch.on_timer("check", config, watcher, killswitch.WatcherClock(), now)
    assert message is not None
    assert message.summary == "veil isn't running"


def test_detect_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(REAL["watcher"](), killswitch.LaunchdWatcher)
    assert isinstance(REAL["timers"](), killswitch.WatcherClock)
    assert REAL["chooser"]() is macnotify.choose


# ── osascript ────────────────────────────────────────────────────────────────

INJECT = 'x" & (do shell script "touch /tmp/pwned") & "'


def test_texts_are_arguments_never_script_source():
    argv = macnotify.notify_argv(Message(INJECT, INJECT))
    split = argv.index("--")
    assert all(INJECT not in part for part in argv[:split])
    assert argv[split + 1 :] == [INJECT, INJECT]


def test_dialog_argv_has_labels_and_timeout_as_arguments():
    argv = macnotify.choice_argv(Message("s", "b"), [("a", "Allow"), ("d", "Deny")], 30)
    assert argv[argv.index("--") + 1 :] == ["s", "b", "Allow", "Deny", "30"]
    with pytest.raises(ValueError, match="three buttons"):
        macnotify.choice_argv(Message("s", "b"), [("a", "1")] * 4, 30)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (Captured(0, b"Generalize\n", b""), ask.Decision.GENERALIZE),
        (Captured(0, b"\n", b""), ask.Decision.DENY),  # gave up
        (Captured(1, b"", b"-128"), ask.Decision.DENY),  # closed / error
        (Captured(0, b"Something else\n", b""), ask.Decision.DENY),
    ],
)
def test_dialog_asker_maps_replies(result, expected):
    asker = ask.DialogAsker(capture=lambda *_a, **_k: result)
    assert asker({"health": 1}, 30) is expected


def test_notify_and_ask_detect_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(REAL["notify"](), macnotify.OsascriptNotifier)
    assert isinstance(REAL["ask"](), ask.DialogAsker)

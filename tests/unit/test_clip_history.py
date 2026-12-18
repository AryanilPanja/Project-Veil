"""Removing the original from KDE's clipboard history (M2.6): rebuild without it.

Never the owner's real history: a fake with the history's semantics (row 0 = newest, re-adding
moves to the top), and a fake history service on a private dbus-daemon for the jeepney layer.
conftest's autouse `clip_history` fixture keeps every CLI test off the real session bus.
"""

import contextlib
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.helpers import privatebus
from tests.helpers.fakeclip import FakeBoard
from tests.unit.test_clip_commands import FAKE, REAL, REALS, Loader, assert_no_reals, run
from tests.unit.test_clip_commands import board as board
from tests.unit.test_clip_commands import engine as engine
from tests.unit.test_textcmd import imported  # noqa: F401 - pytest fixture
from veil.clip import commands, history, messages
from veil.clip.commands import (
    DENIED_PLACEHOLDER,
    ERROR_PLACEHOLDER,
    WAITING_PLACEHOLDER,
    Action,
    Outcome,
)
from veil.clip.history import (
    INTERFACE,
    OBJECT_PATH,
    SERVICE,
    Forget,
    HistoryError,
    JeepneyBus,
    forget,
    keepable,
    same,
)
from veil.clip.history import detect as real_detect  # bound before conftest patches it
from veil.clip.io import Selection
from veil.exitcodes import ExitCode

IMAGE = "▨ 800x600"


class FakeHistory:
    """The history's D-Bus behaviour, in memory. `fail` names methods that raise."""

    def __init__(self, entries=(), *, running=True) -> None:
        self.items = list(entries)  # row 0 = newest
        self.is_running = running
        self.fail: set[str] = set()
        self.calls: list[str] = []
        self.fail_adds_of: set[str] = set()

    def _check(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise HistoryError(f"D-Bus error {name}")

    def running(self) -> bool:
        self._check("running")
        return self.is_running

    def entries(self) -> list[str]:
        self._check("entries")
        return list(self.items)

    def clear(self) -> None:
        self._check("clear")
        self.items = []

    def add(self, text: str) -> None:
        self._check("add")
        if text in self.fail_adds_of:
            raise HistoryError("D-Bus error add")
        if text in self.items:
            self.items.remove(text)
        self.items.insert(0, text)

    def captures(self, text: str):
        """put_back: the history picks up the sanitized write like any copy."""
        return lambda: self.add(text)


# ── forget ────────────────────────────────────────────────────────────────────


class TestForget:
    def test_removes_original_keeps_order(self):
        bus = FakeHistory([FAKE, REAL, "older one", "oldest"])
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.REMOVED
        assert bus.items == [FAKE, "older one", "oldest"]

    def test_sanitized_ends_on_top(self):
        bus = FakeHistory([REAL, "a", FAKE, "b"])
        forget(bus, REAL, bus.captures(FAKE))
        assert bus.items[0] == FAKE
        assert bus.items == [FAKE, "a", "b"]

    def test_every_copy_of_the_original_goes(self):
        bus = FakeHistory([FAKE, REAL, "x", f"  {REAL}\n", REAL.strip()])
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.REMOVED
        assert bus.items == [FAKE, "x"]

    def test_drops_images_and_veil_placeholders(self):
        bus = FakeHistory([FAKE, WAITING_PLACEHOLDER, REAL, IMAGE, ERROR_PLACEHOLDER, "keep"])
        forget(bus, REAL, bus.captures(FAKE))
        assert bus.items == [FAKE, "keep"]

    def test_not_found_touches_nothing(self):
        bus = FakeHistory([FAKE, "other"])
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.NOT_FOUND
        assert bus.calls == ["running", "entries"]
        assert bus.items == [FAKE, "other"]

    def test_not_running_touches_nothing(self):
        bus = FakeHistory([REAL], running=False)
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.NOT_RUNNING
        assert bus.calls == ["running"]

    @pytest.mark.parametrize("step", ["running", "entries", "clear"])
    def test_failure_before_rebuild_leaves_history(self, step):
        bus = FakeHistory([FAKE, REAL, "x"])
        bus.fail = {step}
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.FAILED
        assert bus.items == [FAKE, REAL, "x"]

    def test_failed_adds_are_partial(self):
        bus = FakeHistory([FAKE, REAL, "a", "b"])
        bus.fail_adds_of = {"a"}
        assert forget(bus, REAL, bus.captures(FAKE)) is Forget.PARTIAL
        assert bus.items == [FAKE, "b"]

    def test_put_back_failure_is_failed(self):
        bus = FakeHistory([FAKE, REAL])

        def broken():
            raise OSError

        assert forget(bus, REAL, broken) is Forget.FAILED

    def test_original_still_there_after_rebuild_is_failed(self):
        bus = FakeHistory([FAKE, REAL])
        assert forget(bus, REAL, bus.captures(REAL)) is Forget.FAILED  # recaptured

    def test_never_raises(self):
        class Exploding(FakeHistory):
            def entries(self):
                raise RuntimeError(REAL)

        assert forget(Exploding([REAL]), REAL, lambda: None) is Forget.FAILED

    def test_unicode_entries_survive(self):
        others = ["জেন দো নয়", "名前のない行", "emoji 🙂 line", "tab\tand\nnewline"]
        bus = FakeHistory([FAKE, REAL, *others])
        forget(bus, REAL, bus.captures(FAKE))
        assert bus.items == [FAKE, *others]

    def test_url_entries_are_kept_as_text(self):
        bus = FakeHistory([FAKE, REAL, "file:///tmp/a.txt"])
        forget(bus, REAL, bus.captures(FAKE))
        assert "file:///tmp/a.txt" in bus.items


class TestMatching:
    @pytest.mark.parametrize(
        ("entry", "original", "expected"),
        [
            ("abc", "abc", True),
            (" abc\n", "abc", True),
            ("abc", "abc\n", True),
            ("ab", "abc", False),
            ("ABC", "abc", False),
            ("", "   ", False),
            ("   ", "   ", True),
        ],
    )
    def test_same(self, entry, original, expected):
        assert same(entry, original) is expected

    @pytest.mark.parametrize(
        ("entry", "expected"),
        [
            ("text", True),
            ("", False),
            (IMAGE, False),
            ("▨ 12 × 34", False),
            ("▨ is a square", True),
            (WAITING_PLACEHOLDER, False),
            (ERROR_PLACEHOLDER, False),
            ("[veil is a word]", True),
        ],
    )
    def test_keepable(self, entry, expected):
        assert keepable(entry) is expected


TEXTS = st.text(st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=12)


@given(
    others=st.lists(TEXTS, unique=True, max_size=8),
    copies=st.integers(1, 3),
    data=st.data(),
)
def test_property_original_gone_rest_in_order(others, copies, data):
    original, sanitized = "the original text", "the sanitized text"
    others = [o for o in others if not same(o, original) and o != sanitized and keepable(o)]
    entries = [sanitized, *others]
    for _ in range(copies):
        entries.insert(data.draw(st.integers(0, len(entries))), original)
    entries = list(dict.fromkeys(entries))  # the history holds each entry once
    bus = FakeHistory(entries)
    assert forget(bus, original, bus.captures(sanitized)) is Forget.REMOVED
    assert original not in bus.items
    assert bus.items[0] == sanitized
    assert bus.items[1:] == [e for e in entries if e not in (original, sanitized)]


# ── commands, messages, CLI ───────────────────────────────────────────────────


class Spy:
    def __init__(self, result=Forget.REMOVED) -> None:
        self.result, self.originals = result, []

    def __call__(self, original, put_back):
        self.originals.append(original)
        put_back()
        return self.result


class TestCommands:
    def test_sanitize_forgets_the_original(self, engine):
        board = FakeBoard.with_text(REAL)
        spy = Spy()
        outcome = commands.sanitize(board, Loader(engine), forget=spy)
        assert outcome.history is Forget.REMOVED
        assert spy.originals == [REAL]
        assert board.writes == [FAKE, FAKE]  # put_back rewrites the sanitized text
        assert board.text() == FAKE

    def test_from_selection_forgets_the_selection(self, engine):
        board = FakeBoard(primary={"text/plain": REAL.encode()})
        spy = Spy(Forget.NOT_FOUND)
        outcome = commands.from_selection(board, Loader(engine), forget=spy)
        assert spy.originals == [REAL]
        assert outcome.history is Forget.NOT_FOUND

    def test_no_forgetter(self, engine):
        outcome = commands.sanitize(FakeBoard.with_text(REAL), Loader(engine))
        assert outcome.history is None

    def test_skips_do_not_forget(self, engine):
        spy = Spy()
        commands.sanitize(FakeBoard({"application/octet-stream": b"x"}), Loader(engine), forget=spy)
        assert spy.originals == []

    def test_image_strip_does_not_forget(self, engine):
        from tests.unit.test_imagemeta import build_png

        png, _ = build_png((b"tEXt", b"Author\x00Jane Doe"))
        spy = Spy()
        outcome = commands.sanitize(FakeBoard({"image/png": png}), Loader(engine), forget=spy)
        assert outcome.image_removed == 1
        assert outcome.history is None
        assert spy.originals == []

    def test_errors_do_not_forget(self, engine):
        board = FakeBoard.with_text(REAL)
        board.fail_write = True
        spy = Spy()
        with pytest.raises(Exception):  # noqa: B017, PT011 - any error
            commands.sanitize(board, Loader(engine), forget=spy)
        assert spy.originals == []

    def test_deny_forgets_the_original(self, engine):
        spy = Spy()
        board = FakeBoard.with_text("Jane has asthma.")
        outcome = commands.sanitize(board, Loader(engine), forget=spy)  # default asker: Deny
        assert outcome.asked == {"health": 1}
        assert outcome.skipped is commands.Skip.DENIED
        assert outcome.history is Forget.REMOVED
        assert spy.originals == ["Jane has asthma."]
        # put_back: a veil placeholder first, then a clear, so only a placeholder can come back
        assert board.writes[-1] == DENIED_PLACEHOLDER
        assert board.text() is None

    def test_deny_without_forgetter(self, engine):
        board = FakeBoard.with_text("Jane has asthma.")
        outcome = commands.sanitize(board, Loader(engine))
        assert outcome.skipped is commands.Skip.DENIED
        assert outcome.history is None

    def test_deny_in_watcher_run_is_the_callers_choice(self, engine):
        # the CLI passes no forgetter for auto runs; commands only follows what it is given
        board = FakeBoard.with_text("Jane has asthma.")
        assert commands.sanitize(board, Loader(engine), auto=True).history is None

    def test_capture_holds_the_text_read(self, engine):
        capture = commands.ReadCapture()
        commands.sanitize(FakeBoard.with_text(REAL), Loader(engine), capture=capture)
        assert capture.original == REAL

    def test_capture_survives_an_error(self, engine):
        capture = commands.ReadCapture()
        board = FakeBoard.with_text(REAL)
        board.fail_write = True
        with pytest.raises(Exception):  # noqa: B017, PT011 - any error
            commands.sanitize(board, Loader(engine), capture=capture)
        assert capture.original == REAL


class TestForgetAfterError:
    def test_forgets_with_placeholder_then_clear(self):
        board = FakeBoard.with_text(ERROR_PLACEHOLDER)
        spy = Spy(Forget.REMOVED)
        assert commands.forget_after_error(board, spy, REAL) is Forget.REMOVED
        assert spy.originals == [REAL]
        assert board.writes[-1] == ERROR_PLACEHOLDER
        assert board.text() is None

    def test_swallows_exceptions(self):
        def broken(original, put_back):
            raise RuntimeError(original)

        board = FakeBoard.with_text(REAL)
        assert commands.forget_after_error(board, broken, REAL) is None

    def test_put_back_failure_is_swallowed(self):
        board = FakeBoard.with_text(REAL)
        board.fail_write = True
        result = commands.forget_after_error(
            board, lambda o, put_back: put_back() or Forget.FAILED, REAL
        )
        assert result is None

    def test_nothing_to_forget(self):
        spy = Spy()
        assert commands.forget_after_error(None, spy, REAL) is None
        assert commands.forget_after_error(FakeBoard(), spy, "") is None
        assert spy.originals == []

    def test_forget_failure_keeps_sanitized_clipboard(self, engine):
        board = FakeBoard.with_text(REAL)
        outcome = commands.sanitize(board, Loader(engine), forget=Spy(Forget.FAILED))
        assert outcome.changed
        assert board.text() == FAKE


class TestMessages:
    def outcome(self, result):
        return Outcome(Action.SANITIZE, replaced={"name": 1}, history=result)

    def test_removed(self):
        assert "veil: original removed from the clipboard history (Klipper)" in (
            messages.stderr_lines(self.outcome(Forget.REMOVED))
        )
        body = messages.notification(self.outcome(Forget.REMOVED)).body
        assert body.endswith("Original removed from Klipper's history.")

    def test_failed_warns(self):
        lines = messages.stderr_lines(self.outcome(Forget.FAILED))
        assert any(line.startswith("veil: warning: the original may still be") for line in lines)
        assert "Warning: the original may still be in Klipper's history." in (
            messages.notification(self.outcome(Forget.FAILED)).body
        )

    def test_partial(self):
        assert any(
            "could not be put back" in x
            for x in messages.stderr_lines(self.outcome(Forget.PARTIAL))
        )

    @pytest.mark.parametrize("result", [Forget.NOT_FOUND, Forget.NOT_RUNNING, None])
    def test_silent(self, result):
        quiet = messages.stderr_lines(self.outcome(None))
        assert messages.stderr_lines(self.outcome(result)) == quiet
        assert messages.notification(self.outcome(result)) == messages.notification(
            self.outcome(None)
        )

    @pytest.mark.parametrize("result", list(Forget))
    def test_value_free(self, result):
        lines = messages.stderr_lines(self.outcome(result))
        assert_no_reals(*lines, messages.notification(self.outcome(result)).body)


class TestDenyAndErrorMessages:
    def denied(self, result):
        return Outcome(Action.SANITIZE, commands.Skip.DENIED, asked={"health": 1}, history=result)

    def test_deny_reports_removed(self):
        outcome = self.denied(Forget.REMOVED)
        assert "veil: original removed from the clipboard history (Klipper)" in (
            messages.stderr_lines(outcome)
        )
        assert messages.notification(outcome).body.endswith(
            "Original removed from Klipper's history."
        )

    def test_deny_failure_warns_and_notifies_when_auto(self):
        outcome = self.denied(Forget.FAILED)
        assert any(
            "may still be in the clipboard history" in x for x in messages.stderr_lines(outcome)
        )
        assert "may still be in Klipper's history" in messages.notification(outcome).body

    @pytest.mark.parametrize("result", [Forget.NOT_FOUND, Forget.NOT_RUNNING, None])
    def test_deny_silent(self, result):
        assert messages.stderr_lines(self.denied(result)) == messages.stderr_lines(
            self.denied(None)
        )
        assert messages.notification(self.denied(result)) == messages.notification(
            self.denied(None)
        )

    @pytest.mark.parametrize("result", list(Forget))
    def test_error_messages_are_value_free(self, result):
        line = messages.error_line(commands.Scrub.CLEARED, result)
        note = messages.error_notification("x", commands.Scrub.CLEARED, result)
        assert_no_reals(line, note.body)

    def test_error_reports_history(self):
        assert "original removed from the clipboard history" in messages.error_line(
            commands.Scrub.CLEARED, Forget.REMOVED
        )
        assert (
            "may still be in Klipper's history"
            in messages.error_notification("x", commands.Scrub.CLEARED, Forget.FAILED).body
        )
        assert messages.error_line(commands.Scrub.CLEARED, Forget.NOT_FOUND) == messages.error_line(
            commands.Scrub.CLEARED
        )


class TestCli:
    @pytest.mark.usefixtures("imported")
    def test_deny_forgets(self, board, capsys, clip_history):
        board.offers[Selection.CLIPBOARD] = {"text/plain": b"Jane has asthma."}
        clip_history.result = Forget.REMOVED
        code, _, err = run(capsys, "sanitize")
        assert code == ExitCode.OK
        assert clip_history.originals == ["Jane has asthma."]
        assert "original removed from the clipboard history" in err

    @pytest.mark.usefixtures("imported")
    def test_error_forgets_the_captured_original(self, board, capsys, clip_history, monkeypatch):
        from veil.engine import load as engine_load

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(engine_load, "load_engine", broken)
        board.offers[Selection.CLIPBOARD] = {"text/plain": REAL.encode()}
        clip_history.result = Forget.REMOVED
        code, _, err = run(capsys, "sanitize")
        assert code == ExitCode.INTERNAL
        assert clip_history.originals == [REAL]
        assert "original removed from the clipboard history" in err
        assert_no_reals(err)

    @pytest.mark.usefixtures("imported")
    def test_watcher_never_forgets(self, board, capsys, clip_history, monkeypatch):
        from veil import cli
        from veil.engine import load as engine_load

        board.offers[Selection.CLIPBOARD] = {"text/plain": b"Jane has asthma."}
        cli.sanitize_auto(no_notify=True)  # Deny
        assert board.text() is None

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(engine_load, "load_engine", broken)
        board.offers[Selection.CLIPBOARD] = {"text/plain": REAL.encode()}
        assert cli.sanitize_auto(no_notify=True) == ExitCode.INTERNAL
        assert clip_history.calls == 0

    @pytest.mark.usefixtures("imported")
    def test_error_without_text_does_not_forget(self, board, capsys, clip_history, monkeypatch):
        from veil.engine import load as engine_load

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(engine_load, "load_engine", broken)
        board.offers[Selection.CLIPBOARD] = {}
        run(capsys, "sanitize")
        assert clip_history.originals == []

    @pytest.mark.usefixtures("imported")
    def test_restore_error_never_forgets(self, board, capsys, clip_history, monkeypatch):
        from veil.engine import load as engine_load

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(engine_load, "load_engine", broken)
        board.offers[Selection.CLIPBOARD] = {"text/plain": FAKE.encode()}
        run(capsys, "restore")
        assert clip_history.calls == 0

    @pytest.mark.usefixtures("imported")
    def test_sanitize_forgets(self, board, capsys, clip_history):
        board.offers[Selection.CLIPBOARD] = {"text/plain": REAL.encode()}
        clip_history.result = Forget.REMOVED
        code, _, err = run(capsys, "sanitize")
        assert code == ExitCode.OK
        assert clip_history.calls == 1
        assert "original removed from the clipboard history" in err

    @pytest.mark.usefixtures("imported")
    def test_failure_is_a_warning_not_an_error(self, board, capsys, clip_history):
        board.offers[Selection.CLIPBOARD] = {"text/plain": REAL.encode()}
        clip_history.result = Forget.FAILED
        code, out, err = run(capsys, "sanitize")
        assert code == ExitCode.OK
        assert board.text() == FAKE
        assert "warning: the original may still be in the clipboard history" in err
        assert_no_reals(out, err)

    @pytest.mark.usefixtures("imported")
    def test_restore_never_forgets(self, board, capsys, clip_history):
        board.offers[Selection.CLIPBOARD] = {"text/plain": FAKE.encode()}
        assert run(capsys, "restore")[0] == ExitCode.OK
        assert clip_history.calls == 0


def test_detect_without_session_bus():
    assert real_detect({}) is None
    assert callable(real_detect({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent"}))


# ── jeepney against a private bus (never the session bus) ─────────────────────


@pytest.fixture
def private_bus(tmp_path):
    with privatebus.private_bus(tmp_path) as address:
        yield address


@pytest.fixture
def service(private_bus):
    """A fake history service on the private bus, backed by FakeHistory."""
    with contextlib.ExitStack() as stack:

        def start(entries):
            store = FakeHistory(entries)

            def clear(body):
                store.clear()
                return None, ()

            def add(body):
                store.add(body[0])
                return None, ()

            handlers = {
                "getClipboardHistoryMenu": lambda body: ("as", (store.entries(),)),
                "clearClipboardHistory": clear,
                "setClipboardContents": add,
            }
            svc = stack.enter_context(
                privatebus.fake_service(private_bus, SERVICE, INTERFACE, handlers)
            )
            svc.store = store
            return svc

        yield start


class KlipperBoard(FakeBoard):
    """A clipboard that Klipper watches: every write lands in the history, and a clear puts the
    newest history entry back ("prevent empty clipboard")."""

    def __init__(self, store: FakeHistory, text: str) -> None:
        super().__init__({"text/plain": text.encode()})
        self.store = store

    def write_text(self, text):
        super().write_text(text)
        self.store.add(text)

    def clear(self, selection):
        super().clear(selection)
        if self.store.items:
            super().write_text(self.store.items[0])


class TestJeepneyBus:
    def test_rebuild_over_dbus(self, private_bus, service):
        svc = service([FAKE, REAL, "জেন দো নয় 🙂", IMAGE, "oldest"])
        bus = JeepneyBus(private_bus)
        try:
            assert bus.running()
            assert forget(bus, REAL, lambda: bus.add(FAKE)) is Forget.REMOVED
        finally:
            bus.close()
        assert svc.store.items == [FAKE, "জেন দো নয় 🙂", "oldest"]

    def test_deny_over_dbus(self, private_bus, service, engine):
        svc = service([FAKE, "Jane has asthma.", "oldest"])
        board = KlipperBoard(svc.store, "Jane has asthma.")
        bus = JeepneyBus(private_bus)
        try:
            outcome = commands.sanitize(
                board, Loader(engine), forget=lambda o, put_back: forget(bus, o, put_back)
            )
        finally:
            bus.close()
        assert outcome.skipped is commands.Skip.DENIED
        assert outcome.history is Forget.REMOVED
        assert not any("asthma" in item for item in svc.store.items)
        # "prevent empty clipboard" re-added the newest history entry: never the original
        assert board.text() in (None, DENIED_PLACEHOLDER)

    def test_error_over_dbus(self, private_bus, service):
        svc = service([REAL, "oldest"])
        board = KlipperBoard(svc.store, REAL)
        bus = JeepneyBus(private_bus)
        try:
            result = commands.forget_after_error(
                board, lambda o, put_back: forget(bus, o, put_back), REAL
            )
        finally:
            bus.close()
        assert result is Forget.REMOVED
        assert not any(same(item, REAL) for item in svc.store.items)
        assert svc.store.items[1:] == ["oldest"]
        assert board.text() in (None, ERROR_PLACEHOLDER)

    def test_not_running(self, private_bus):
        bus = JeepneyBus(private_bus)
        try:
            assert bus.running() is False
            assert forget(bus, REAL, lambda: None) is Forget.NOT_RUNNING
        finally:
            bus.close()

    def test_dbus_error_carries_the_name_only(self, private_bus, service):
        service([])
        bus = JeepneyBus(private_bus)
        try:
            with pytest.raises(HistoryError) as caught:
                bus._method("noSuchMethod", "s", (REAL,))
        finally:
            bus.close()
        assert str(caught.value) == "D-Bus error org.freedesktop.DBus.Error.UnknownMethod"

    def test_no_auto_start(self, private_bus):
        from jeepney import DBusAddress, new_method_call
        from jeepney.low_level import MessageFlag

        bus = JeepneyBus(private_bus)
        sent = []
        try:
            bus.running()  # opens the connection
            original = bus._connection.send_and_get_reply

            def record(message, **kwargs):
                sent.append(message.header.flags)
                return original(message, **kwargs)

            bus._connection.send_and_get_reply = record
            with pytest.raises(HistoryError):
                bus._call(new_method_call(DBusAddress(OBJECT_PATH, SERVICE, INTERFACE), "x"))
        finally:
            bus.close()
        assert sent
        assert all(flags & MessageFlag.no_auto_start for flags in sent)

    def test_unreachable_bus_is_failed(self, tmp_path):
        bus = JeepneyBus(f"unix:path={tmp_path / 'none'}", timeout=0.5)
        assert forget(bus, REAL, lambda: None) is Forget.FAILED

    def test_history_text_never_in_argv(self):
        # jeepney talks over the socket; nothing is spawned with history text as an argument.
        source = Path(history.__file__).read_text(encoding="utf-8")
        for spawner in ("subprocess", "busctl", "qdbus", "gdbus", "os.system"):
            assert spawner not in source, spawner

    def test_reprs_hold_no_values(self, private_bus):
        bus = JeepneyBus(private_bus)
        assert all(real not in repr(bus) for real in REALS)

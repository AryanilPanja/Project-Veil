"""The restore key flips: fake → real, and pressed again, real → fake (`commands.flip`).

In-memory clipboard and synthetic persona only. Going back to fake must behave like sanitize in
every way: asking, generalizing, history, and failing closed.
"""

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from tests.helpers.fakeclip import FakeBoard
from tests.unit.test_clip_commands import FAKE, REAL, REALS, Loader, assert_no_reals, run
from tests.unit.test_clip_commands import board as board  # pytest fixture
from tests.unit.test_clip_commands import engine as engine  # pytest fixture
from tests.unit.test_textcmd import imported  # noqa: F401 - pytest fixture
from veil.clip import commands
from veil.clip.ask import Decision
from veil.clip.commands import Action, Skip
from veil.clip.history import Forget
from veil.clip.io import Selection
from veil.engine.matcher import Engine
from veil.errors import ClipboardError
from veil.exitcodes import ExitCode


def put(board: FakeBoard, text: str) -> None:
    board.offers[Selection.CLIPBOARD] = {"text/plain": text.encode()}


class TestFlip:
    def test_presses_alternate(self, engine):
        board = FakeBoard.with_text(FAKE)
        seen = []
        for _ in range(4):
            outcome = commands.flip(board, Loader(engine))
            seen.append((outcome.action, board.text()))
        assert seen == [(Action.RESTORE, REAL), (Action.SANITIZE, FAKE)] * 2

    def test_after_the_copy_watcher(self, engine):
        # veil ON: copy real text → fake. Restore key → real, and the watcher leaves it alone.
        # Again → fake, and the watcher leaves that alone too.
        board = FakeBoard.with_text(REAL)
        commands.sanitize(board, Loader(engine), auto=True)
        assert commands.sanitize(board, Loader(engine), auto=True).skipped is Skip.OWN
        for expected in (REAL, FAKE, REAL):
            commands.flip(board, Loader(engine))
            assert commands.sanitize(board, Loader(engine), auto=True).skipped is Skip.OWN
            assert board.text() == expected

    def test_sanitize_never_flips(self, engine):
        board = FakeBoard.with_text(REAL)
        for _ in range(3):
            commands.sanitize(board, Loader(engine))
            assert board.text() == FAKE

    def test_text_without_details_is_unchanged(self, engine):
        board = FakeBoard.with_text("plain answer\n")
        outcome = commands.flip(board, Loader(engine))
        assert outcome.action is Action.RESTORE
        assert outcome.total == 0
        assert board.writes == ["plain answer\n"]

    def test_mixed_text_is_restored_first(self, engine):
        # Same as before the flip existed: anything fake is restored.
        board = FakeBoard.with_text("Alex Smith wrote to jane.doe@xyz.example.test")
        assert commands.flip(board, Loader(engine)).action is Action.RESTORE
        assert board.text() == "Jane Doe wrote to jane.doe@xyz.example.test"
        assert commands.flip(board, Loader(engine)).action is Action.SANITIZE
        assert_no_reals(board.text())

    @pytest.mark.parametrize(
        "text", ["জেন ডো", "JANE DOE", "Jane\xa0Doe", "jane.doe@xyz.example.test"]
    )
    def test_scripts_case_and_spacing(self, engine, text):
        fake = engine.forward(text)
        assert fake != text
        board = FakeBoard.with_text(fake)
        commands.flip(board, Loader(engine))
        assert board.text() == text
        commands.flip(board, Loader(engine))
        assert board.text() == fake

    @pytest.mark.parametrize(
        ("offer", "skip"),
        [
            (None, Skip.EMPTY),
            ({"application/octet-stream": b"x"}, Skip.NON_TEXT),
            ({"text/html": b"<b>Jane Doe</b>"}, Skip.RICH_ONLY),
            ({"text/plain": b"Jane Doe", "x-kde-passwordManagerHint": b"secret"}, Skip.SECRET),
        ],
    )
    def test_skips_without_decrypting(self, offer, skip):
        board = FakeBoard(offer)
        load = Loader(error=AssertionError("must not load"))
        assert commands.flip(board, load).skipped is skip
        assert board.writes == []

    def test_loads_the_persona_once(self, engine):
        load = Loader(engine)
        commands.flip(FakeBoard.with_text(REAL), load)
        assert load.calls == 1

    @given(
        st.lists(
            st.sampled_from([*REALS, "hello", "জেন", "(", ",", "2024", "Smithsonian"]), max_size=20
        ),
        st.sampled_from([" ", ", ", "\n", "\t"]),
    )
    def test_property_flipping_twice_changes_nothing(self, engine, parts, sep):
        text = sep.join(parts)
        assume(not engine.ambiguous(text))
        fake = engine.forward(text)
        assume(not engine.sensitive(text))
        board = FakeBoard.with_text(fake)
        commands.flip(board, Loader(engine))
        assert board.text() == text
        commands.flip(board, Loader(engine))
        assert board.text() == fake

    @given(st.text(max_size=60))
    def test_property_restoring_leaves_nothing_to_restore(self, engine, text):
        # Otherwise a second press would restore again instead of going back to fake.
        restored = engine.reverse(f"Alex Smith {text} alexs")
        assert engine.reverse_counted(restored)[1] == {}


class TestBackToFakeIsASanitize:
    SENSITIVE = "Jane Doe has asthma"

    def test_sensitive_terms_are_generalized(self, engine):
        board = FakeBoard.with_text(self.SENSITIVE)
        outcome = commands.flip(board, Loader(engine), lambda *_: Decision.GENERALIZE)
        assert outcome.action is Action.SANITIZE
        assert "asthma" not in board.text()
        assert_no_reals(board.text())

    def test_only_a_sensitive_term_also_counts_as_real(self, engine):
        board = FakeBoard.with_text("has asthma")
        commands.flip(board, Loader(engine), lambda *_: Decision.GENERALIZE)
        assert "asthma" not in board.text()

    def test_history_forgets_the_real_text(self, engine):
        forgotten = []
        board = FakeBoard.with_text(REAL)
        commands.flip(
            board, Loader(engine), forget=lambda text, _: forgotten.append(text) or Forget.REMOVED
        )
        assert forgotten == [REAL]

    def test_restoring_never_touches_the_history(self, engine):
        def forget(*_):
            raise AssertionError("restore must not rebuild the history")

        commands.flip(FakeBoard.with_text(FAKE), Loader(engine), forget=forget)


@pytest.mark.usefixtures("imported")
class TestCli:
    def test_restore_twice_goes_back_to_fake(self, board, capsys, notifications):
        put(board, FAKE)
        code, out, err = run(capsys, "restore")
        assert (code, out, board.text()) == (ExitCode.OK, "", REAL)
        assert "Restore again to switch back" in notifications[-1].body
        code, out, err = run(capsys, "restore")
        assert (code, out, board.text()) == (ExitCode.OK, "", FAKE)
        assert err.startswith("veil: sanitized: 6 replacement(s)")
        assert notifications[-1].summary == "veil: sanitized, 6 replaced"
        for note in notifications:
            assert_no_reals(note.summary, note.body)
        assert_no_reals(out, err)

    def test_error_while_going_back_clears_the_clipboard(self, board, capsys, monkeypatch):
        put(board, REAL)

        def broken(self, text):
            raise RuntimeError("Jane Doe")

        monkeypatch.setattr(Engine, "forward_counted", broken)
        code, out, err = run(capsys, "restore")
        assert code == ExitCode.INTERNAL
        assert board.text() in (None, "")
        assert "clipboard cleared (fail closed)" in err
        assert_no_reals(out, err)

    def test_error_reading_again_clears_the_clipboard(self, board, capsys, monkeypatch):
        # The direction is chosen, then the second read fails: real text may still be there.
        put(board, REAL)
        real_read, calls = board.read, []

        def flaky(source):
            calls.append(source)
            if len(calls) == 2:
                raise ClipboardError("the clipboard tool failed")
            return real_read(source)

        monkeypatch.setattr(board, "read", flaky)
        code, _, err = run(capsys, "restore")
        assert code == ExitCode.CLIPBOARD
        assert board.text() in (None, "")
        assert "clipboard cleared (fail closed)" in err

    def test_error_while_restoring_leaves_the_clipboard(self, board, capsys, monkeypatch):
        put(board, FAKE)

        def broken(self, text):
            raise RuntimeError("Jane Doe")

        monkeypatch.setattr(Engine, "reverse_counted", broken)
        code, _, err = run(capsys, "restore")
        assert code == ExitCode.INTERNAL
        assert board.text() == FAKE
        assert "nothing restored; the clipboard is unchanged" in err
        assert_no_reals(err)

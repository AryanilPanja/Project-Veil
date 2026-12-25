"""`veil clip sanitize | restore | from-selection` (M2.2, spec §4, ADR-0023).

- sanitize: CLIPBOARD plain text → forward → CLIPBOARD as `text/plain` only.
- from-selection: PRIMARY (highlighted text) → forward → CLIPBOARD. PRIMARY is left as is.
- restore: CLIPBOARD → reverse → CLIPBOARD. Its result holds real values (denied to agents).
  Run again on that real text, it sanitizes it: the restore key switches back and forth (`flip`).

The clipboard is read before the persona is decrypted, so an empty or image clipboard costs no
key access. Then:
- no plain text (nothing copied, an image or file, rich text only) → the clipboard is left
  unchanged (owner decision 2026-10-25, decision tracks §AK);
- the source marked it as a password (x-kde-passwordManagerHint) → left unchanged, so veil
  never turns a password into a plain entry that clipboard histories keep;
- otherwise the result is **always** written back, even with zero replacements: the original
  copy may carry rich types (an HTML `mailto:` link) that hold details the plain text doesn't.

Ask before send (M2.4, ADR-0012), sanitize and from-selection only. Listed special-category
terms with policy GENERALIZE are always replaced by their phrase; ASK terms trigger the question:
- while waiting, the clipboard holds a harmless placeholder (a reflexive Ctrl+V pastes nothing
  real, and it becomes the newest Klipper entry, so "prevent empty clipboard" can't bring the
  original back after a Deny);
- Allow: sent as is; Generalize: replaced by the phrase; Deny (or no answer): clipboard cleared.
Generalizing happens before translation, so the phrase is translated like any other text.

After a successful write, or after a Deny or an error (#39), the original is removed from
KDE's clipboard history (M2.6, `history.py`); best effort, reported in the Outcome, never an
error.

Forward output that newly contains a `never_reverse` phrase gets a count-only warning (#34):
restore will leave that phrase alone. The warning never blocks or changes the sanitized text.

The result is computed in full before anything is written. Errors propagate to the caller,
which runs `fail_closed` for sanitize and from-selection (M2.5, spec §4.4): the clipboard may
still hold the real text the user believes is about to be sanitized. Restore errors leave the
clipboard alone: it holds the fake text, nothing to protect (decision tracks §AP). Two exceptions
fail closed: an error while the restore key is going back to fake (`flip`), and a macOS read that
timed out, where nobody knows which side the clipboard held (#75).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

from veil.clip import imagemeta, recent
from veil.clip.ask import Asker, Decision, deny_all
from veil.clip.history import Forget, Forgetter
from veil.clip.io import Clipboard, ClipContent, Kind, Selection
from veil.engine import residue
from veil.engine.matcher import Engine, RawMatch
from veil.persona.policy import Policy
from veil.timing import STAGES

EngineLoader = Callable[[], Engine]

WAITING_PLACEHOLDER = "[veil: waiting for your answer about a sensitive detail]"
ERROR_PLACEHOLDER = "[veil: error, nothing to paste. Copy the text again and retry]"
DENIED_PLACEHOLDER = "[veil: withheld, nothing to paste]"


class Action(Enum):
    SANITIZE = "sanitize"
    FROM_SELECTION = "from-selection"
    RESTORE = "restore"


class Skip(Enum):
    """Why the clipboard was left unchanged."""

    EMPTY = "nothing copied"
    NOTHING_SELECTED = "nothing selected"
    NON_TEXT = "no plain text (an image or a file)"
    RICH_ONLY = "no plain text (rich text only)"
    NO_METADATA = "image has no metadata"
    SECRET = "marked as a password by a password manager"  # noqa: S105 - a message
    DENIED = "sensitive detail withheld"
    OWN = "veil's own write"  # the copy watcher saw veil's result (or a restore) come back


class Pasted(Enum):
    """`veil clip paste` (ADR-0030): what happened after sanitizing."""

    PASTED = "pasted"
    REFUSED = "refused"  # the desktop's permission dialog said no
    FAILED = "failed"  # the desktop portal didn't work


@dataclass(frozen=True)
class Outcome:
    """What a clip command did: counts and reasons only, never text."""

    action: Action
    skipped: Skip | None = None
    replaced: dict[str, int] = field(default_factory=dict)  # entity kind → count
    preexisting_fakes: int = 0  # sanitize: fake forms already in the input (can't round-trip)
    asked: dict[str, int] = field(default_factory=dict)  # ASK category → count
    decision: Decision | None = None  # set when the user was asked
    generalized: int = 0  # spans replaced by their generalized phrase
    history: Forget | None = None  # removing the original from the clipboard history (M2.6)
    residue: dict[str, int] = field(default_factory=dict)  # restore: fake-name leftovers (M2.7)
    never_reverse: int = 0  # sanitize: new phrases restore won't undo (#34), count only
    pasted: Pasted | None = None  # `clip paste` only (ADR-0030)
    image_removed: int | None = None  # metadata blocks stripped from an image (0 = converted only)

    @property
    def changed(self) -> bool:
        return self.skipped is None

    @property
    def total(self) -> int:
        return sum(self.replaced.values())


@dataclass
class ReadCapture:
    """Holds the text `_forward` read, so the CLI can still forget it from the clipboard
    history if the command then fails (the CLI never sees the text otherwise)."""

    original: str | None = None
    sanitizing: bool = False  # `flip` chose real → fake: an error must now fail closed


class Scrub(Enum):
    """What fail_closed managed to do."""

    CLEARED = "cleared"
    REPLACED = "replaced"  # clearing failed, but the placeholder replaced the original
    FAILED = "failed"  # the original may still be on the clipboard


def sanitize(
    board: Clipboard,
    load: EngineLoader,
    ask: Asker = deny_all,
    forget: Forgetter | None = None,
    *,
    auto: bool = False,
    capture: ReadCapture | None = None,
) -> Outcome:
    """`auto`: run by the copy watcher after every clipboard change (ADR-0031): veil's own
    writes are skipped before anything is decrypted, and a plain-text clipboard that sanitizing
    wouldn't change isn't rewritten (so the watcher never loops on its own result)."""
    return _forward(
        board, load, Selection.CLIPBOARD, Action.SANITIZE, ask, forget, auto=auto, capture=capture
    )


def from_selection(
    board: Clipboard,
    load: EngineLoader,
    ask: Asker = deny_all,
    forget: Forgetter | None = None,
    *,
    capture: ReadCapture | None = None,
) -> Outcome:
    return _forward(
        board, load, Selection.PRIMARY, Action.FROM_SELECTION, ask, forget, capture=capture
    )


def restore(board: Clipboard, load: EngineLoader) -> Outcome:
    content = board.read(Selection.CLIPBOARD)
    STAGES.mark("read")
    skipped = _skip(content, Selection.CLIPBOARD, Action.RESTORE)
    if skipped is not None:
        return Outcome(Action.RESTORE, skipped)
    engine = load()
    text = content.text or ""
    out, counts = engine.reverse_counted(text)
    return _write_restored(board, engine, text, out, counts)


def flip(
    board: Clipboard,
    load: EngineLoader,
    ask: Asker = deny_all,
    forget: Forgetter | None = None,
    *,
    capture: ReadCapture | None = None,
) -> Outcome:
    """The restore key: fake → real; pressed again on the real text, real → fake.

    Anything to restore is restored, as before. Only a text with nothing to restore that holds
    real details is sanitized, with everything `sanitize` does (asking, generalizing, history,
    fail closed). Restoring leaves no fake form behind, so the next press always goes back.
    Sanitize never flips: that key always means "safe to paste"."""
    content = board.read(Selection.CLIPBOARD)
    STAGES.mark("read")
    skipped = _skip(content, Selection.CLIPBOARD, Action.RESTORE)
    if skipped is not None:
        return Outcome(Action.RESTORE, skipped)
    engine = load()
    text = content.text or ""
    out, counts = engine.reverse_counted(text)
    if not counts and (engine.sensitive(text) or engine.forward(text) != text):
        if capture is not None:
            capture.sanitizing = True
        return _forward(
            board,
            lambda: engine,
            Selection.CLIPBOARD,
            Action.SANITIZE,
            ask,
            forget,
            capture=capture,
        )
    return _write_restored(board, engine, text, out, counts)


def _write_restored(
    board: Clipboard, engine: Engine, text: str, out: str, counts: dict[str, int]
) -> Outcome:
    leftovers = engine.residue(text)
    STAGES.mark("reverse")
    board.write_text(out)
    STAGES.mark("write")
    return Outcome(Action.RESTORE, replaced=counts, residue=leftovers)


def _forward(
    board: Clipboard,
    load: EngineLoader,
    source: Selection,
    action: Action,
    ask: Asker,
    forget: Forgetter | None,
    *,
    auto: bool = False,
    capture: ReadCapture | None = None,
) -> Outcome:
    content = board.read(source)
    STAGES.mark("read")
    if capture is not None:
        capture.original = content.text
    skipped = _skip(content, source, action)
    if skipped is not None:
        return Outcome(action, skipped)
    if content.kind is Kind.IMAGE:
        image = content.image
        fmt = content.image_format
        if image is None or fmt is None:
            return Outcome(action, Skip.NON_TEXT)
        if auto and recent.consume_bytes(image):
            return Outcome(action, Skip.OWN)
        result = imagemeta.strip(image, fmt)
        STAGES.mark("strip")
        # Other offered types (JPEG/HEIC with EXIF, HTML with an <img>) stay on the clipboard
        # unless the image is rewritten, so skip only when the image is all there is.
        if result.removed == 0 and not content.image_converted and content.image_only:
            return Outcome(action, Skip.NO_METADATA)
        board.write_image(result.data, fmt)
        STAGES.mark("write")
        return Outcome(action, image_removed=result.removed)
    if auto and recent.consume(content.text or ""):
        return Outcome(action, Skip.OWN)
    engine = load()
    text = content.text or ""  # TEXT and convertible RICH_ONLY carry text

    hits = engine.sensitive(text)
    to_ask = [h for h in hits if h.form.entity.policy is Policy.ASK]
    to_generalize = [h for h in hits if h.form.entity.policy is Policy.GENERALIZE]
    asked = _categories(to_ask)
    decision = None
    if to_ask:
        board.write_text(WAITING_PLACEHOLDER)
        STAGES.mark("ask")
        decision = ask(asked, engine.lexicon.ask_timeout_seconds)
        if decision is Decision.DENY:
            board.clear(Selection.CLIPBOARD)
            history = None
            if forget is not None:
                # The original is still in the history: drop it. Klipper's "prevent empty
                # clipboard" must only be able to put a placeholder back after the clear.
                history = forget(content.text or "", _scrubber(board, DENIED_PLACEHOLDER))
                STAGES.mark("history")
            return Outcome(action, Skip.DENIED, asked=asked, decision=decision, history=history)
        if decision is Decision.GENERALIZE:
            to_generalize += to_ask
    if to_generalize:
        text = Engine.generalize(text, to_generalize)

    out, counts = engine.forward_counted(text)
    preexisting = sum(engine.ambiguous(text).values())
    new_phrases = residue.never_reverse_hits(engine.lexicon, text, out)
    STAGES.mark("translate")
    if auto and out == content.text and content.plain_only:
        # Nothing to change and no rich types to drop: rewriting would only wake the watcher.
        return Outcome(action, preexisting_fakes=preexisting, never_reverse=new_phrases)
    board.write_text(out)  # always CLIPBOARD, plain text only
    STAGES.mark("write")
    history = None
    if forget is not None:
        history = forget(content.text or "", lambda: board.write_text(out))
        STAGES.mark("history")
    return Outcome(
        action,
        replaced=counts,
        preexisting_fakes=preexisting,
        asked=asked,
        decision=decision,
        generalized=len(to_generalize),
        history=history,
        never_reverse=new_phrases,
    )


def fail_closed(board: Clipboard | None) -> Scrub:
    """After an error: leave nothing real on CLIPBOARD (M2.5). Never raises.

    The placeholder goes first: Klipper's "prevent empty clipboard" puts its newest history
    entry back after a clear, and that entry must not be the original. Both steps are tried
    whatever the other did. `board` is None when no clipboard tool could be found.
    """
    if board is None:
        return Scrub.FAILED
    replaced = _attempt(board.write_text, ERROR_PLACEHOLDER)
    if _attempt(board.clear, Selection.CLIPBOARD):
        # Without the placeholder, Klipper's "prevent empty clipboard" may put the original
        # back: only a clear after a placeholder counts as cleared (sweep 2026-10-26).
        return Scrub.CLEARED if replaced else Scrub.FAILED
    return Scrub.REPLACED if replaced else Scrub.FAILED


def forget_after_error(board: Clipboard | None, forget: Forgetter, original: str) -> Forget | None:
    """After an error: remove the original from the clipboard history too, ending on the same
    placeholder-then-clear state as `fail_closed`. Never raises; None when it can't be tried."""
    if board is None or not original:
        return None
    try:
        return forget(original, _scrubber(board, ERROR_PLACEHOLDER))
    except Exception:  # noqa: BLE001 - best effort, the clipboard is already scrubbed
        return None


def _scrubber(board: Clipboard, placeholder: str) -> Callable[[], None]:
    """The history rebuild's `put_back` for a clipboard that must hold nothing real: a veil
    placeholder first, then a clear (see `fail_closed` for why in that order)."""

    def put_back() -> None:
        board.write_text(placeholder)
        board.clear(Selection.CLIPBOARD)

    return put_back


def _attempt(step: Callable[..., None], *args: object) -> bool:
    try:
        step(*args)
    except Exception:  # noqa: BLE001 - fail closed: try the next step regardless
        return False
    return True


def _categories(hits: list[RawMatch]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for hit in hits:
        category = hit.form.entity.meta_value("category", "sensitive")
        counts[category] = counts.get(category, 0) + 1
    return counts


def _skip(content: ClipContent, source: Selection, action: Action) -> Skip | None:
    if content.kind is Kind.EMPTY:
        return Skip.NOTHING_SELECTED if source is Selection.PRIMARY else Skip.EMPTY
    if content.secret:
        return Skip.SECRET
    if content.kind is Kind.NON_TEXT:
        return Skip.NON_TEXT
    if content.kind is Kind.IMAGE and (action is Action.RESTORE or content.image is None):
        return Skip.NON_TEXT
    if content.kind is Kind.RICH_ONLY and (action is Action.RESTORE or content.text is None):
        return Skip.RICH_ONLY
    return None

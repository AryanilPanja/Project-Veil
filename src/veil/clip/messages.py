"""What the clip commands tell the user (M2.3): one stderr line and one notification per run.

Value-free by construction: built only from an Outcome (action, skip reason, counts per entity
kind) or a VeilError's safe message. Category labels are fixed words, never field contents.

Urgency (spec §1.5: a reflexive Ctrl+V must never paste text you believed was sanitized):
- the clipboard was sanitized, restored, or is empty → normal;
- the clipboard still holds content that was NOT sanitized (rich text, an image or file, a
  password, or older content when nothing was selected) → critical: it stays until dismissed;
- an error → critical, saying whether the clipboard was cleared (M2.5).
"""

import sys

from veil.clip.ask import Decision, describe
from veil.clip.commands import Action, Outcome, Pasted, Scrub, Skip
from veil.clip.history import Forget
from veil.clip.notify import Message, Urgency
from veil.engine import residue
from veil.errors import VeilError

LABELS = {
    "name": "name",
    "person_name": "person",
    "email": "email",
    "phone": "phone",
    "username": "username",
    "handle": "handle",
    "org": "organisation",
    "domain": "domain",
    "place": "place",
    "address": "address",
    "postal_code": "postal code",
    "path": "path",
    "hostname": "hostname",
    "identifier": "ID",
    "date": "date",
    "class_term": "degree/year",
    "year": "year",
    "pet_name": "pet",
    "token": "other",
    "text": "phrase",
}


# Removing the original from the clipboard history (M2.6). Silent when there is nothing to do.
HISTORY_LINES = {
    Forget.REMOVED: "veil: original removed from the clipboard history (Klipper)",
    Forget.PARTIAL: "veil: original removed from the clipboard history (Klipper); "
    "some older entries could not be put back",
    Forget.FAILED: "veil: warning: the original may still be in the clipboard history (Klipper); "
    "clear it there before pasting from the history",
}
HISTORY_NOTES = {
    Forget.REMOVED: "Original removed from Klipper's history.",
    Forget.PARTIAL: "Original removed from Klipper's history (some older entries lost).",
    Forget.FAILED: "Warning: the original may still be in Klipper's history.",
}


def categories(replaced: dict[str, int]) -> str:
    """ "name 3, email 1": by count (largest first), then label."""
    labelled: dict[str, int] = {}
    for kind, count in replaced.items():
        label = LABELS.get(kind, "other")
        labelled[label] = labelled.get(label, 0) + count
    ordered = sorted(labelled.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{label} {count}" for label, count in ordered)


def stderr_lines(outcome: Outcome) -> list[str]:
    lines = [_line(outcome)]
    sensitive = _sensitive_note(outcome)
    if sensitive:
        lines.append(f"veil: {sensitive[:1].lower()}{sensitive[1:]}")
    history = HISTORY_LINES.get(outcome.history)
    if history:
        lines.append(history)
    if outcome.pasted is not None:
        lines.append(_paste_line(outcome.pasted))
    leftover = residue.warning(outcome.residue)
    if leftover:
        lines.append(leftover)
    if outcome.preexisting_fakes:
        lines.append(
            f"veil: warning: the text already contained {outcome.preexisting_fakes} fake "
            "form(s); restore can't tell them apart from translated ones"
        )
    if outcome.never_reverse:
        lines.append(
            f"veil: warning: {outcome.never_reverse} phrase(s) won't be restored (never_reverse); "
            "check the text before sending"
        )
    return lines


def _paste_key() -> str:
    return "Cmd+V" if sys.platform == "darwin" else "Ctrl+V"


def _paste_line(pasted: Pasted) -> str:
    key = _paste_key()
    if pasted is Pasted.PASTED:
        return "veil: pasted"
    if pasted is Pasted.REFUSED:
        if sys.platform == "darwin":
            return (
                "veil: not pasted (Accessibility permission required in System Settings); "
                f"press {key} yourself"
            )
        return f"veil: not pasted (the desktop refused the permission); press {key} yourself"
    reason = "macOS paste failed" if sys.platform == "darwin" else "the desktop portal failed"
    return f"veil: not pasted ({reason}); press {key} yourself"


# Nothing to sanitize: the copy watcher stays quiet about these (ADR-0031).
QUIET_SKIPS = frozenset({Skip.EMPTY, Skip.NON_TEXT, Skip.NO_METADATA, Skip.SECRET, Skip.OWN})


def worth_notifying(outcome: Outcome, *, auto: bool) -> bool:
    """The copy watcher runs after every copy: it speaks up only when something was replaced,
    a warning applies, or the clipboard still holds content it couldn't sanitize. Commands you
    run yourself always notify."""
    if not auto:
        return True
    if outcome.skipped in QUIET_SKIPS:
        return False
    if outcome.skipped is not None:
        return True  # rich text only, a Deny: the user must know
    if outcome.image_removed is not None:
        return bool(outcome.image_removed)
    # Fake forms already in the text are normal here (copying an AI answer): only worth a word
    # when something was also replaced (the stderr line always says it).
    return bool(outcome.total or outcome.asked or outcome.generalized or outcome.never_reverse) or (
        outcome.history in (Forget.FAILED, Forget.PARTIAL)
    )


def notification(outcome: Outcome) -> Message:
    key = _paste_key()
    if outcome.skipped is Skip.DENIED:
        return Message(
            "veil: withheld, clipboard cleared",
            "\n".join(
                [
                    f"Sensitive: {describe(outcome.asked)}. Nothing to paste.",
                    *filter(None, [HISTORY_NOTES.get(outcome.history)]),
                ]
            ),
        )
    if outcome.skipped is not None:
        return _skipped(outcome.action, outcome.skipped)
    if outcome.image_removed is not None:
        suffix = {
            None: "Ready to paste.",
            Pasted.PASTED: "Pasted.",
        }.get(outcome.pasted, f"Not pasted: press {key} yourself.")
        if outcome.image_removed:
            return Message(
                "veil: image sanitized",
                f"Removed {_blocks(outcome.image_removed)} from the image. {suffix}",
            )
        return Message("veil: image sanitized", f"Converted image to clean PNG. {suffix}")
    detail = categories(outcome.replaced)
    if outcome.action is Action.RESTORE:
        leftover = sum(outcome.residue.values())
        note = f"\nCheck: {leftover} leftover fake-name piece(s) not restored." if leftover else ""
        if not outcome.total:
            return Message(
                "veil: nothing to restore", f"No fake details found. Plain text only.{note}"
            )
        return Message(
            f"veil: {outcome.total} restored",
            f"{detail}\nThe clipboard now holds your real details. "
            f"Restore again to switch back.{note}",
        )
    where = "selection sanitized" if outcome.action is Action.FROM_SELECTION else "sanitized"
    found = f"{outcome.total} replaced" if outcome.total else "no personal details found"
    body = [detail] if detail else []
    sensitive = _sensitive_note(outcome)
    if sensitive:
        body.append(sensitive)
    body.append(
        {
            None: "Plain text only. Ready to paste.",
            Pasted.PASTED: "Plain text only. Pasted.",
        }.get(outcome.pasted, f"Plain text only. Not pasted: press {key} yourself.")
    )
    history = HISTORY_NOTES.get(outcome.history)
    if history:
        body.append(history)
    if outcome.preexisting_fakes:
        body.append(
            f"Note: {outcome.preexisting_fakes} fake form(s) were already in the text; "
            "restoring may change them."
        )
    if outcome.never_reverse:
        body.append(f"Note: {outcome.never_reverse} phrase(s) won't be restored (never_reverse).")
    return Message(f"veil: {where}, {found}", "\n".join(body))


def error_line(scrub: Scrub | None, history: Forget | None = None) -> str:
    """The stderr line after an error (M2.5). The error itself is reported by the CLI.
    `history`: what removing the original from the clipboard history did (#39)."""
    if scrub is None:
        return "veil: nothing restored; the clipboard is unchanged"
    line = {
        Scrub.CLEARED: "veil: clipboard cleared (fail closed); copy the text again and retry",
        Scrub.REPLACED: "veil: clipboard replaced by a placeholder (clearing failed); "
        "copy the text again and retry",
        Scrub.FAILED: "veil: clipboard NOT cleared: do not paste, it may hold unsanitized text",
    }[scrub]
    warning = HISTORY_LINES.get(history)
    return f"{line}\n{warning}" if warning else line


def error_notification(
    safe_message: str, scrub: Scrub | None, history: Forget | None = None
) -> Message:
    """After an error (M2.5). `safe_message` is value-free (a VeilError's message or a class
    name); `scrub` is what fail_closed did, None when a failed restore left the clipboard alone."""
    detail = f"({_plain(safe_message)})"
    if scrub is None:
        summary, body = "veil error: nothing restored", "The clipboard is unchanged."
    elif scrub is Scrub.FAILED:
        summary = "veil error: clipboard NOT cleared"
        body = "Do not paste: the clipboard may hold unsanitized text."
    else:
        summary = f"veil error: clipboard {scrub.value}"
        body = "Nothing to paste. Copy the text again and retry."
    note = HISTORY_NOTES.get(history)
    if note:
        body = f"{body}\n{note}"
    return Message(summary, f"{body}\n{detail}", Urgency.CRITICAL, icon="dialog-error")


def error_detail(error: BaseException) -> str:
    """A value-free description of any error: exception text may hold persona values."""
    if isinstance(error, VeilError):
        return error.safe_message
    if isinstance(error, KeyboardInterrupt):
        return "interrupted"
    return f"internal error ({type(error).__name__})"


def _sensitive_note(outcome: Outcome) -> str:
    """What happened to listed special-category terms; categories and counts only."""
    if outcome.decision is Decision.ALLOW:
        note = f"Sensitive sent as is ({describe(outcome.asked)})."
        if outcome.generalized:
            note += f" {outcome.generalized} other detail(s) generalized."
        return note
    if outcome.generalized:
        return f"Generalized {outcome.generalized} sensitive detail(s)."
    return ""


def _blocks(count: int) -> str:
    return f"{count} metadata block" if count == 1 else f"{count} metadata blocks"


def _line(outcome: Outcome) -> str:
    if outcome.skipped is Skip.DENIED:
        return (
            f"veil: clipboard NOT sanitized: {Skip.DENIED.value} ({describe(outcome.asked)}); "
            "clipboard cleared"
        )
    if outcome.skipped is not None:
        verb = "restored" if outcome.action is Action.RESTORE else "sanitized"
        return f"veil: clipboard NOT {verb}: {outcome.skipped.value}; left unchanged"
    if outcome.image_removed is not None:
        if outcome.image_removed:
            return f"veil: sanitized: removed {_blocks(outcome.image_removed)} from the image"
        return "veil: sanitized: converted image to clean PNG"
    detail = f" ({categories(outcome.replaced)})" if outcome.replaced else ""
    if outcome.action is Action.RESTORE:
        return f"veil: restored {outcome.total} detail(s){detail}"
    found = f"{outcome.total} replacement(s){detail}" if outcome.total else "no personal details"
    source = " from the selection" if outcome.action is Action.FROM_SELECTION else ""
    return f"veil: sanitized{source}: {found}; clipboard holds plain text only"


def _skipped(action: Action, skip: Skip) -> Message:
    if action is Action.RESTORE:
        return Message("veil: clipboard NOT restored", f"{_sentence(skip.value)}. Left unchanged.")
    if action is Action.FROM_SELECTION:
        # The clipboard still holds whatever was copied before: maybe real text.
        return Message(
            "veil: selection NOT sanitized",
            f"{_sentence(skip.value)}. The clipboard is unchanged: don't paste it unchecked.",
            Urgency.CRITICAL,
            icon="dialog-warning",
        )
    if skip is Skip.EMPTY:
        return Message("veil: nothing to sanitize", "Nothing is copied.")
    if skip is Skip.NO_METADATA:
        return Message("veil: image unchanged", "Image has no metadata. Left unchanged.")
    return Message(
        "veil: clipboard NOT sanitized",
        f"{_sentence(skip.value)}. It still holds the original: don't paste it into a chat.",
        Urgency.CRITICAL,
        icon="dialog-warning",
    )


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _plain(text: str) -> str:
    """Notification bodies may be rendered as markup: keep error text markup-free."""
    return "".join(c for c in text if c not in "<>&")

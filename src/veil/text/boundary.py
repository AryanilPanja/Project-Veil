"""Word-boundary rule shared by the validator and the matcher (ADR-0026).

A form occurring in a text is *bounded* on a side when any of these holds:
  1. the form's edge character on that side is "other" (punctuation, space, symbol);
  2. there is no neighbour (start or end of the text);
  3. the neighbour's class (letter / digit / other) differs from the edge character's class;
  4. both are base letters of different scripts (Latin next to Bengali); combining marks and
     modifier letters take their base letter's script;
  5. there is a lower→Upper case transition across the edge (`janeResume`, `myJane`).

On the left side, combining marks are looked through to their base letter, which supplies the
class, script and case for rules 3 to 5.

Combining marks (Unicode M*) count as letters, so Indic vowel signs never split a word.
The matcher alone may relax the right side for a person name followed by a listed Indic case
ending (endings.py, #36).

Digit next to digit is never a boundary: `2021` does not occur bounded inside `20217`.
"""

import unicodedata
from enum import Enum


class CharClass(Enum):
    LETTER = "letter"
    DIGIT = "digit"
    OTHER = "other"


def char_class(ch: str) -> CharClass:
    category = unicodedata.category(ch)
    if category[0] in ("L", "M"):
        return CharClass.LETTER
    if category[0] == "N":
        return CharClass.DIGIT
    return CharClass.OTHER


def script(ch: str) -> str:
    """Heuristic script name: the first word of the Unicode name (LATIN, BENGALI, …)."""
    name = unicodedata.name(ch, "")
    return name.split(" ", 1)[0] if name else "UNKNOWN"


def _has_own_script(ch: str) -> bool:
    """Combining marks (M*) and modifier letters (Lm, e.g. the Hawaiian okina) belong to their
    base letter.

    Their Unicode names start with COMBINING / MODIFIER, not a script, so comparing scripts
    across them would invent a word boundary inside "q + U+0301" or "Hawai + U+02BB + i".
    """
    category = unicodedata.category(ch)
    return not (category[0] == "M" or category == "Lm")


def is_bounded(text: str, start: int, end: int) -> bool:
    """Is text[start:end] bounded on both sides? Indices are into `text` (NFKC, original case)."""
    if not 0 <= start < end <= len(text):
        return False
    return left_bounded(text, start) and right_bounded(text, end)


def left_bounded(text: str, start: int) -> bool:
    left = _base_before(text, start) if start > 0 else None
    return _side_ok(edge=text[start], neighbour=left, neighbour_is_left=True)


def right_bounded(text: str, end: int) -> bool:
    right = text[end] if end < len(text) else None
    return _side_ok(edge=text[end - 1], neighbour=right, neighbour_is_left=False)


_MARK_SCAN_LIMIT = 32  # longest run of marks looked through; real text has two or three


def _base_before(text: str, start: int) -> str:
    """The character before `start`, or the base letter its combining marks belong to.

    Case and script are properties of the base: in "q + U+0301 + JD" the left side of "JD" is
    a lowercase q, so the lower→Upper rule applies as it does for "qJD" (sweep 2026-11).
    """
    i = start - 1
    floor = max(0, start - 1 - _MARK_SCAN_LIMIT)
    while i > floor and unicodedata.category(text[i])[0] == "M":
        i -= 1
    return text[i] if unicodedata.category(text[i])[0] != "M" else text[start - 1]


def _side_ok(*, edge: str, neighbour: str | None, neighbour_is_left: bool) -> bool:
    if neighbour is None:
        return True
    edge_class = char_class(edge)
    if edge_class is CharClass.OTHER:
        return True
    if char_class(neighbour) is not edge_class:
        return True
    if edge_class is CharClass.DIGIT:
        return False
    if _has_own_script(neighbour) and _has_own_script(edge) and script(neighbour) != script(edge):
        return True
    lower, upper = (neighbour, edge) if neighbour_is_left else (edge, neighbour)
    return lower.islower() and upper.isupper()

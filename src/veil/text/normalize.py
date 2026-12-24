"""Canonical form of text for comparison (ADR-0026).

canon(s) = NFKC → drop invisible format characters → join hyphenated line breaks → casefold →
collapse whitespace → strip.

Dropped: every Unicode format character (category Cf: zero-width space, word joiner, BOM, soft
hyphen, bidi overrides such as U+202E, …) plus the combining grapheme joiner and variation
selectors. They are invisible and are exactly what someone would use, deliberately or by
copy-paste, to dodge a match. Kept: zero-width joiner and non-joiner (U+200D/U+200C), which change
meaning in Bengali and Devanagari; between ASCII characters they are dropped too.

Joined (#35): a hyphen (U+002D, U+2010 or U+2011), one line break (LF or CRLF) and any
horizontal whitespace that follows, when the characters on both sides are lowercase Latin
letters. Dropped characters next to or inside the break do not block the join. Text wrapped
from a PDF or an email splits words this way ("Jane Do-⏎e"). A blank line, a second hyphen, a
capital or a digit next to the break keeps it, so "well-⏎Known" and list items stay apart.
Folding joins every such break; the matcher then drops a joined match that has a complete match on
each side of the break ("jane-⏎doe").
"""

import functools
import re
import unicodedata

KEPT_FORMAT_CHARS = frozenset({chr(0x200C), chr(0x200D)})
_EXTRA_DROPPED = frozenset(
    {chr(0x034F)}  # combining grapheme joiner (category Mn)
    | {chr(cp) for cp in range(0xFE00, 0xFE10)}  # variation selectors 1-16
)


def is_dropped(ch: str) -> bool:
    if ch in KEPT_FORMAT_CHARS:
        return False
    return ch in _EXTRA_DROPPED or unicodedata.category(ch) == "Cf"


def _dropped_at(text: str, i: int) -> bool:
    """`is_dropped`, plus the joiners (ZWJ/ZWNJ) when they sit between ASCII characters (or at
    an edge): there they can only hide a name ("Ja<ZWJ>ne"; sweep 2026-10-26). Next to Indic
    or other non-ASCII text they keep their meaning."""
    ch = text[i]
    if ch not in KEPT_FORMAT_CHARS:
        return is_dropped(ch)
    before = _visible_neighbor(text, i, -1)
    after = _visible_neighbor(text, i, 1)
    return before.isascii() and after.isascii()


_NEIGHBOR_SCAN_LIMIT = 32


def _visible_neighbor(text: str, i: int, step: int) -> str:
    """The nearest character in direction `step` that is neither a joiner nor dropped, so a
    run of joiners or a joiner plus a variation selector ("Ja<ZWJ><ZWJ>ne") is judged by the
    letters around it. A text edge counts as ASCII; so does a run longer than the scan limit
    (bounded work per character; folding more is the safe direction)."""
    j = i + step
    for _ in range(_NEIGHBOR_SCAN_LIMIT):
        if not 0 <= j < len(text):
            return " "
        c = text[j]
        if c not in KEPT_FORMAT_CHARS and not is_dropped(c):
            return c
        j += step
    return " "


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


_WHITESPACE_RUN = re.compile(r"\s+")
_NEEDS_COLLAPSE = re.compile(r"[^\S ]|  ")  # any whitespace but a single space


_ASCII_RUN = re.compile(r"[\x00-\x7f]+")
_HYPHENS = "-\u2010\u2011"
_LINE_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"


def _lower_latin(ch: str) -> bool:
    if "a" <= ch <= "z":
        return True
    return ch.islower() and unicodedata.name(ch, "").startswith("LATIN SMALL")


def hyphen_breaks(text: str) -> list[tuple[int, int]]:
    """(start, end) of each hyphenated line break that folding joins, in order.

    `text[start:end]` lies between the two letters of the split word: the hyphen, the line break,
    the indentation and any dropped characters among them."""
    breaks: list[tuple[int, int]] = []
    newline = text.find("\n")
    while newline != -1:
        i = _before(text, newline - 1)
        if i >= 0 and text[i] == "\r":
            i = _before(text, i - 1)
        if i >= 0 and text[i] in _HYPHENS:
            i = _before(text, i - 1)
            end = newline + 1
            while end < len(text) and (_horizontal_space(text[end]) or _dropped_at(text, end)):
                end += 1
            if i >= 0 and end < len(text) and _lower_latin(text[i]) and _lower_latin(text[end]):
                breaks.append((i + 1, end))
        newline = text.find("\n", newline + 1)
    return breaks


def _before(text: str, i: int) -> int:
    """The index of the last character at or before `i` that folding keeps, or -1."""
    while i >= 0 and _dropped_at(text, i):
        i -= 1
    return i


def _horizontal_space(ch: str) -> bool:
    return ch.isspace() and ch not in _LINE_BREAKS


def join_breaks(text: str) -> str:
    """`text` with its hyphenated line breaks removed ("do-⏎e" → "doe")."""
    breaks = hyphen_breaks(text)
    if not breaks:
        return text
    out: list[str] = []
    pos = 0
    for start, end in breaks:
        out.append(text[pos:start])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _kept_ranges(text: str) -> list[tuple[int, int]]:
    """The stretches of `text` between hyphenated line breaks (all of it when there are none)."""
    ranges: list[tuple[int, int]] = []
    pos = 0
    for start, end in hyphen_breaks(text):
        ranges.append((pos, start))
        pos = end
    ranges.append((pos, len(text)))
    return ranges


def fold_with_map(text: str) -> tuple[str, list[int]]:
    """Same result as `_fold_with_map_general`, faster: ASCII stretches are folded in bulk.

    For ASCII, casefold is lower(), no character is ever dropped (no ASCII character is in
    category Cf), and `str.isspace` equals the regex `\\s`; so only whitespace runs need work.
    Non-ASCII characters go through the general per-character rules. The whitespace-run state
    is carried across stretches, so a run spanning both kinds still collapses to one space.
    """
    if text.isascii() and not _NEEDS_COLLAPSE.search(text):
        return text.lower(), list(range(len(text)))
    out: list[str] = []
    origin: list[int] = []
    in_space = False
    for start, end in _kept_ranges(text):
        pos = start
        for run in _ASCII_RUN.finditer(text, start, end):
            in_space = _fold_general_into(text, pos, run.start(), out, origin, in_space)
            in_space = _fold_ascii_into(text, run.start(), run.end(), out, origin, in_space)
            pos = run.end()
        in_space = _fold_general_into(text, pos, end, out, origin, in_space)
    return "".join(out), origin


def _fold_ascii_into(
    text: str, start: int, end: int, out: list[str], origin: list[int], in_space: bool
) -> bool:
    lowered = text[start:end].lower()
    pos = 0
    for run in _WHITESPACE_RUN.finditer(lowered):
        if run.start() > pos:
            out.append(lowered[pos : run.start()])
            origin.extend(range(start + pos, start + run.start()))
            in_space = False
        if not in_space:
            out.append(" ")
            origin.append(start + run.start())
        in_space = True
        pos = run.end()
    if pos < len(lowered):
        out.append(lowered[pos:])
        origin.extend(range(start + pos, end))
        in_space = False
    return in_space


def _fold_general_into(
    text: str, start: int, end: int, out: list[str], origin: list[int], in_space: bool
) -> bool:
    for i in range(start, end):
        ch = text[i]
        if _dropped_at(text, i):
            continue
        if ch.isspace():
            if not in_space:
                out.append(" ")
                origin.append(i)
            in_space = True
            continue
        in_space = False
        for produced in ch.casefold():
            out.append(produced)
            origin.append(i)
    return in_space


def _fold_with_map_general(text: str) -> tuple[str, list[int]]:
    """Fold an already-NFKC string for matching, remembering where each output char came from.

    Returns (folded, origin) where origin[k] is the index in `text` of the character that
    produced folded[k]. Whitespace runs become one space; dropped characters and hyphenated line
    breaks vanish; casefold may
    expand one character into several (ß → ss), all mapped to the same origin index.

    Offsets refer to the NFKC text, not the raw input. Code that rewrites the user's text (M1)
    must map back to raw offsets itself, or it would silently apply NFKC to the user's text.
    """
    out: list[str] = []
    origin: list[int] = []
    in_space = False
    joined = {i for start, end in hyphen_breaks(text) for i in range(start, end)}
    for i, ch in enumerate(text):
        if i in joined or _dropped_at(text, i):
            continue
        if ch.isspace():
            if not in_space:
                out.append(" ")
                origin.append(i)
            in_space = True
            continue
        in_space = False
        for produced in ch.casefold():
            out.append(produced)
            origin.append(i)
    return "".join(out), origin


@functools.lru_cache(maxsize=65536)
def canon(text: str) -> str:
    """Cached: the engine canonicalizes the same few thousand forms over and over. Pure, so
    caching can't change a result. The cache lives only in this process's memory."""
    folded, _ = fold_with_map(nfkc(text))
    return folded.strip(" ")

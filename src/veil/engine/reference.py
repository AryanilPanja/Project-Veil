"""Reference translator: slow, obviously correct, and the test oracle for the real matcher.

Semantics (spec v0.2 §5.3), deliberately naive:
- candidates: every bounded occurrence of every form (M0 `find_bounded`, case-insensitive);
- a form whose entity has `contexts` counts only if a context keyword occurs (bounded) within
  the entity's window, measured in length-independent units (context.py);
- a candidate overlapping an occurrence of a `never_translate` (forward) or `never_reverse`
   (reverse) phrase is skipped ("Smith" inside "Alex Smith Stadium" stays);
- a candidate that would split a base character from its combining marks is skipped;
- a person name also occurs where "name + listed case ending" is
  bounded and not a stop-list word; only the name is replaced. Which endings apply depends on
  the real value (#36, `Endings.allowed` in text/endings.py);
- leftmost-longest: sort by (start, -length) and take non-overlapping candidates greedily;
- each match is replaced by `variant.fake_for(matched text)` (keeps the case pattern).

Works on the NFKC form of the input and returns NFKC text. The production matcher (M1.4) maps
spans back to the raw input instead, so it never normalizes untouched text.
"""

import unicodedata
from dataclasses import dataclass

from veil.engine.context import Distances, context_near, overlaps_any
from veil.engine.lexicon import Form, Lexicon
from veil.engine.residue import NAME_KINDS
from veil.text.containment import PreparedText, Span, find_bounded
from veil.text.endings import Endings, load_endings
from veil.text.normalize import canon


@dataclass(frozen=True, slots=True)
class Match:
    start: int
    end: int
    form: Form


def forward(text: str, lexicon: Lexicon, endings: Endings | None = None) -> str:
    return _apply(text, lexicon.forward, lexicon.never_translate, endings)


def reverse(text: str, lexicon: Lexicon, endings: Endings | None = None) -> str:
    skip = lexicon.never_reverse | lexicon.never_translate
    return _apply(text, lexicon.reverse, skip, endings, reverse=True)


def matches(
    text: str,
    forms: tuple[Form, ...],
    skip: frozenset[str],
    endings: Endings | None = None,
    *,
    reverse: bool = False,
) -> tuple[str, list[Match]]:
    """(the NFKC text, chosen matches in order)."""
    endings = load_endings() if endings is None else endings
    prepared = PreparedText(text)
    protected = [
        (s.start, s.end)
        for phrase in skip
        for s in find_bounded(phrase, prepared)
        + _glued(phrase, prepared, endings, endings.for_form(phrase))
    ]
    candidates: list[Match] = []
    for form in forms:
        real = form.variant.fake if reverse else form.variant.real
        spans = [(s, False) for s in find_bounded(form.variant.real, prepared)]
        if form.entity.kind in NAME_KINDS:
            allowed = endings.allowed(form.variant.real, real)
            spans += [(s, True) for s in _glued(form.variant.real, prepared, endings, allowed)]
        for span, glued in spans:
            if overlaps_any(span.start, span.end, protected):
                continue
            # never edit half of a base character + combining marks
            end = span.start if glued else span.end  # an ending may start with a vowel sign
            if _splits_cluster(prepared.text, span.start, end):
                continue
            candidates.append(Match(span.start, span.end, form))
    candidates.sort(key=lambda m: (m.start, -(m.end - m.start)))
    # Context guards, measured in units over the spans the unguarded forms replace.
    unguarded: list[tuple[int, int]] = []
    cursor = 0
    for m in candidates:
        if not m.form.entity.contexts and m.start >= cursor:
            unguarded.append((m.start, m.end))
            cursor = m.end
    distances = Distances(len(prepared.text), unguarded)
    found: dict[str, list] = {}
    candidates = [
        m
        for m in candidates
        if context_near(prepared, m.start, m.end, m.form.entity, distances, found)
    ]
    chosen: list[Match] = []
    cursor = 0
    for m in candidates:
        if m.start >= cursor:
            chosen.append(m)
            cursor = m.end
    return prepared.text, chosen


def _glued(
    name: str, prepared: PreparedText, endings: Endings, allowed: tuple[str, ...]
) -> list[Span]:
    """Where `name` + one of the `allowed` endings is bounded: the span of the name alone."""
    spans: list[Span] = []
    key = canon(name)
    for ending in allowed:
        for whole in find_bounded(key + ending, prepared):
            if canon(prepared.text[whole.start : whole.end]) in endings.stop:
                continue
            for end in range(whole.start + 1, whole.end):
                if canon(prepared.text[whole.start : end]) == key:
                    spans.append(Span(whole.start, end))
                    break
    return spans


def _apply(
    text: str,
    forms: tuple[Form, ...],
    skip: frozenset[str],
    endings: Endings | None = None,
    *,
    reverse: bool = False,
) -> str:
    normalized, chosen = matches(text, forms, skip, endings, reverse=reverse)
    out: list[str] = []
    cursor = 0
    for m in chosen:
        out.append(normalized[cursor : m.start])
        out.append(m.form.variant.fake_for(normalized[m.start : m.end]))
        cursor = m.end
    out.append(normalized[cursor:])
    return "".join(out)


def _splits_cluster(text: str, start: int, end: int) -> bool:
    starts_on_mark = start < len(text) and unicodedata.combining(text[start]) != 0
    mark_follows = end < len(text) and unicodedata.combining(text[end]) != 0
    return starts_on_mark or mark_follows

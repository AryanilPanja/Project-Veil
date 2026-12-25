"""Reference translator: slow, obviously correct, and the test oracle for the real matcher.

Semantics (spec v0.2 §5.3), deliberately naive:
- candidates: every bounded occurrence of every form (M0 `find_bounded`, case-insensitive);
- a form whose entity has `contexts` counts only if a context keyword occurs (bounded) within
  the entity's window, measured in length-independent units (context.py);
- a candidate overlapping an occurrence of a `never_translate` (forward) or `never_reverse`
   (reverse) phrase is skipped ("Smith" inside "Alex Smith Stadium" stays);
- a candidate that would split a base character from its combining marks is skipped;
- forward only, a form whose entity has `fold` is also searched in the skeleton of the text
  (skeleton.py); such a hit sees `never_translate` phrases in the skeleton too;
- leftmost-longest: sort by (start, -length), strict before folded, and take non-overlapping
  candidates greedily;
- each match is replaced by `variant.fake_for(matched text)` (keeps the case pattern).

Works on the NFKC form of the input and returns NFKC text. The production matcher (M1.4) maps
spans back to the raw input instead, so it never normalizes untouched text.
"""

import unicodedata
from dataclasses import dataclass

from veil.engine.context import Distances, context_near, overlaps_any
from veil.engine.lexicon import Form, Lexicon
from veil.text.containment import PreparedText, find_bounded
from veil.text.skeleton import has_accent, skeleton


@dataclass(frozen=True, slots=True)
class Match:
    start: int
    end: int
    form: Form
    found: str  # the matched text (from the skeleton for a folded hit)
    folded: bool = False


def forward(text: str, lexicon: Lexicon) -> str:
    return _apply(text, lexicon.forward, lexicon.never_translate, fold=True)


def reverse(text: str, lexicon: Lexicon) -> str:
    return _apply(text, lexicon.reverse, lexicon.never_reverse | lexicon.never_translate)


def matches(
    text: str, forms: tuple[Form, ...], skip: frozenset[str], *, fold: bool = False
) -> tuple[str, list[Match]]:
    """(the NFKC text, chosen matches in order)."""
    prepared = PreparedText(text)
    protected = [(s.start, s.end) for phrase in skip for s in find_bounded(phrase, prepared)]
    candidates: list[Match] = []
    for form in forms:
        folds = set(form.entity.fold) if fold else set()
        if has_accent(form.variant.real):
            folds.discard("accents")
        views = [(prepared, False, protected)]
        if folds:
            view = PreparedText.from_normalized(skeleton(prepared.text, folds))
            also = [(s.start, s.end) for phrase in skip for s in find_bounded(phrase, view)]
            views = [(prepared, False, protected + also), (view, True, protected + also)]
        seen: set[tuple[int, int]] = set()
        for hay, folded, blocked in views:
            for span in find_bounded(form.variant.real, hay):
                if (span.start, span.end) in seen or overlaps_any(span.start, span.end, blocked):
                    continue
                if _splits_cluster(prepared.text, span.start, span.end):
                    continue  # never edit half of a base character + combining marks
                seen.add((span.start, span.end))
                found = hay.text[span.start : span.end]
                candidates.append(Match(span.start, span.end, form, found, folded))
    candidates.sort(key=lambda m: (m.start, -(m.end - m.start), m.folded))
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


def _apply(text: str, forms: tuple[Form, ...], skip: frozenset[str], *, fold: bool = False) -> str:
    normalized, chosen = matches(text, forms, skip, fold=fold)
    out: list[str] = []
    cursor = 0
    for m in chosen:
        out.append(normalized[cursor : m.start])
        out.append(m.form.variant.fake_for(m.found))
        cursor = m.end
    out.append(normalized[cursor:])
    return "".join(out)


def _splits_cluster(text: str, start: int, end: int) -> bool:
    starts_on_mark = start < len(text) and unicodedata.combining(text[start]) != 0
    mark_follows = end < len(text) and unicodedata.combining(text[end]) != 0
    return starts_on_mark or mark_follows

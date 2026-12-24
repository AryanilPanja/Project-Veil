"""Indic case endings written attached to a name (#36).

The lists are data: `suffixes/<language>.txt`, one ending per line. `!word` puts a real word on
the stop-list: a name form plus a listed ending that must not be read as one.

Which endings a form may take is judged on the *real* value in both directions, so that
reverse restores what forward replaced (`Endings.allowed`):
- at least `MIN_CLUSTERS` grapheme clusters: every ending that applies to the form;
- shorter: only endings that start a new script after the real value. Forward already matches
  there by the ordinary boundary rule, so reverse must too.
The ending stays in the text; only the name is replaced.
"""

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from veil.text.boundary import script
from veil.text.normalize import canon

MIN_CLUSTERS = 3
LANGUAGE_SCRIPTS = {"bengali": "BENGALI", "hindi": "DEVANAGARI", "tamil": "TAMIL"}
_DIRECTORY = Path(__file__).with_name("suffixes")
# A virama that binds the next consonant into the same cluster (not Tamil's pulli).
_CONJUNCT_VIRAMAS = frozenset("\u09cd\u094d")


@dataclass(frozen=True)
class Endings:
    by_script: Mapping[str, tuple[str, ...]]  # script name → endings, canon form
    stop: frozenset[str]  # canon form of whole words (name + ending) that never match

    def for_form(self, form: str) -> tuple[str, ...]:
        """The endings that may follow `form`: those of its last character's script, plus every
        ending that starts with a combining mark. A vowel sign is never a script change, so
        without the latter "Alex" + Bengali genitive could not be restored."""
        key = canon(form)
        if not key:
            return ()
        own = script(key[-1])
        found = dict.fromkeys(self.by_script.get(own, ()))
        for endings in self.by_script.values():
            found.update(dict.fromkeys(e for e in endings if _is_mark(e[0])))
        return tuple(found)

    def allowed(self, form: str, real: str) -> tuple[str, ...]:
        """The endings `form` may take when it stands for the person name `real`."""
        endings = self.for_form(form)
        if long_enough(real):
            return endings
        key = canon(real)
        if not key:
            return ()
        own = script(key[-1])
        return tuple(e for e in endings if not _is_mark(e[0]) and script(e[0]) != own)

    def for_phrases(self, phrases: Sequence[str]) -> dict[int, tuple[str, ...]]:
        """PatternIndex endings for protected phrases: they stay protected with one attached."""
        return {i: self.for_form(p) for i, p in enumerate(phrases)}


NO_ENDINGS = Endings({}, frozenset())


def parse(text: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """(endings, stop words) of one list file, in canon form."""
    endings: dict[str, None] = {}
    stop: set[str] = set()
    for line in text.splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry.startswith("!"):
            stop.add(canon(entry[1:]))
        elif entry:
            endings[canon(entry)] = None
    return tuple(e for e in endings if e), frozenset(w for w in stop if w)


@cache
def load_endings() -> Endings:
    by_script: dict[str, tuple[str, ...]] = {}
    stop: frozenset[str] = frozenset()
    for language, name in LANGUAGE_SCRIPTS.items():
        endings, words = parse((_DIRECTORY / f"{language}.txt").read_text(encoding="utf-8"))
        by_script[name] = endings
        stop |= words
    return Endings(by_script, stop)


def final_sound(name: str) -> tuple[str, str] | None:
    """(script, class of the last sound) of a name, or None if it does not end in a letter.

    The class is "consonant" or "vowel"; Tamil splits vowels by the glide an ending takes. A
    spelling heuristic: a bare Bengali or Devanagari consonant counts as consonant-final, a
    bare Tamil one carries the vowel "a". Letters of other scripts have class "".
    """
    key = canon(name)
    if not key:
        return None
    own = script(key[-1])
    if own not in LANGUAGE_SCRIPTS.values():
        return own, ""
    ignored = {"\u09bc", "\u093c", "\u0981"}  # nukta, Bengali candrabindu
    if own == "DEVANAGARI":
        ignored |= {"\u0901", "\u0902"}  # nasalisation does not change the class
    last = next((ch for ch in reversed(key) if ch not in ignored), "")
    if not last or unicodedata.category(last)[0] not in "LM":
        return None
    description = unicodedata.name(last, "")
    sound = description.rsplit(" ", 1)[-1]
    if " VOWEL SIGN " in description or (" LETTER " in description and sound[0] in "AEIOU"):
        pass
    elif own == "TAMIL" and unicodedata.category(last) == "Lo" and last != "\u0b83":
        sound = "A"
    else:
        return own, "consonant"
    if own != "TAMIL":
        return own, "vowel"
    return own, "vowel (ய glide)" if sound in {"I", "II", "E", "EE", "AI"} else "vowel (வ glide)"


def long_enough(name: str) -> bool:
    """At least `MIN_CLUSTERS` grapheme clusters (letters with their marks; Bengali and
    Devanagari conjuncts count once). Spaces and punctuation do not count."""
    count = 0
    previous = ""
    for ch in unicodedata.normalize("NFKC", name):
        if ch.isalnum() and previous not in _CONJUNCT_VIRAMAS:
            count += 1
        previous = ch
    return count >= MIN_CLUSTERS


def _is_mark(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M")

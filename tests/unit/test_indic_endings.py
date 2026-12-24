"""Indic case endings written attached to a name (#36): corpus per language and properties."""

import unicodedata
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from veil.engine import reference, residue
from veil.engine.lexicon import build_lexicon
from veil.engine.matcher import Engine
from veil.persona.entities import flatten
from veil.persona.schema import parse_persona
from veil.persona.validate import validate
from veil.persona.yamlio import load_yaml
from veil.text.endings import (
    LANGUAGE_SCRIPTS,
    NO_ENDINGS,
    Endings,
    final_sound,
    load_endings,
    long_enough,
    parse,
)
from veil.text.normalize import canon

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ENDINGS = load_endings()


def build(persona):
    return build_lexicon(flatten(parse_persona(persona)))


def load(language):
    corpus = load_yaml((FIXTURES / f"indic_{language}.yaml").read_text(encoding="utf-8"))
    lex = build(corpus["persona"])
    names = corpus["persona"]["person"]["name_in_other_scripts"] + corpus["persona"]["people"]
    pairs = [(entry["real"], entry["fake"]) for entry in names]
    return corpus, lex, pairs


CORPORA = {language: load(language) for language in LANGUAGE_SCRIPTS}


def with_stop(corpus):
    return Endings(ENDINGS.by_script, frozenset(canon(w) for w in corpus["stop"]))


ENGINES = {
    language: Engine(lex, with_stop(corpus)) for language, (corpus, lex, _) in CORPORA.items()
}


def _swap(text, pairs):
    for real, fake in pairs:
        text = text.replace(real, fake)
    return text


@pytest.mark.parametrize("language", LANGUAGE_SCRIPTS)
class TestCorpus:
    def test_every_name_form_with_an_ending_is_replaced_and_restored(self, language):
        corpus, lex, pairs = CORPORA[language]
        engine = ENGINES[language]
        for sentence in corpus["match"]:
            expected = _swap(sentence, pairs)
            assert expected != sentence
            assert engine.forward(sentence) == expected == reference.forward(sentence, lex)
            assert engine.reverse(expected) == sentence == reference.reverse(expected, lex)

    def test_every_listed_ending_and_name_is_covered(self, language):
        corpus, _, pairs = CORPORA[language]
        text = " ".join(corpus["match"])
        for ending in ENDINGS.by_script[LANGUAGE_SCRIPTS[language]]:
            assert any(f"{real}{ending}" in text for real, _ in pairs), ending
        for real, _ in pairs:
            assert real in text

    def test_ordinary_words_are_left_alone(self, language):
        corpus, lex, _ = CORPORA[language]
        for sentence in corpus["nomatch"]:
            assert ENGINES[language].forward(sentence) == sentence
            assert reference.forward(sentence, lex, with_stop(corpus)) == sentence

    def test_words_made_of_a_name_and_an_ending_need_the_stop_list(self, language):
        corpus = CORPORA[language][0]
        for name, word in corpus["collisions"]:
            lex = lexicon_of(name, "Zorvik")
            text = f"({word})"
            assert long_enough(name)
            assert Engine(lex).forward(text) != text  # a real hazard without the stop-list
            stopped = with_stop(corpus)
            assert Engine(lex, stopped).forward(text) == text
            assert reference.forward(text, lex, stopped) == text

    def test_short_names_leave_words_alone(self, language):
        corpus = CORPORA[language][0]
        endings = ENDINGS.by_script[LANGUAGE_SCRIPTS[language]]
        for name, word in corpus["short"]:
            assert not long_enough(name)
            assert word[len(name) :] in endings
            lex = lexicon_of(name, "Zorvik")
            assert Engine(lex).forward(f"({word})") == f"({word})"
            assert reference.forward(f"({word})", lex) == f"({word})"
            assert Engine(lex).forward(f"({name})") == "(Zorvik)"


WORDS = ["", " ", "। ", "(", ") ", "x ", "42 ", "\n", "\u00a0", "আর ", "और ", "மற்றும் ", "ﬁ "]
AFTER = ["", " ", ".", ", x", "\n", " আর", " और", " ﬁ", "42", "\u200c "]
ALL_ENDINGS = sorted({e for endings in ENDINGS.by_script.values() for e in endings})


@st.composite
def cases(draw):
    language = draw(st.sampled_from(sorted(LANGUAGE_SCRIPTS)))
    _, lex, pairs = CORPORA[language]
    real, fake = draw(st.sampled_from(pairs))
    ending = draw(st.sampled_from(ENDINGS.by_script[LANGUAGE_SCRIPTS[language]]))
    return (
        language,
        lex,
        real,
        fake,
        ending,
        draw(st.sampled_from(WORDS)),
        draw(st.sampled_from(AFTER)),
    )


@given(cases(), st.sampled_from(["NFC", "NFD"]))
def test_forward_is_fake_plus_the_same_ending(case, form):
    language, _, real, fake, ending, before, after = case
    if canon(f"{real}{ending}") in with_stop(CORPORA[language][0]).stop:
        return
    tail = unicodedata.normalize(form, ending + after)
    text = before + unicodedata.normalize(form, real) + tail
    out = ENGINES[language].forward(text)
    assert out == before + fake + tail  # everything outside the name is byte-identical
    assert ENGINES[language].reverse(out) == before + real + tail


@given(cases(), st.lists(st.sampled_from(ALL_ENDINGS + WORDS), max_size=5))
def test_engine_matches_reference(case, extra):
    language, lex, real, fake, ending, before, after = case
    text = unicodedata.normalize(
        "NFKC", before + real + ending + after + "".join(extra) + real + fake + ending
    )
    stopped = with_stop(CORPORA[language][0])
    assert ENGINES[language].forward(text) == reference.forward(text, lex, stopped)
    assert ENGINES[language].reverse(text) == reference.reverse(text, lex, stopped)


@given(cases())
def test_empty_lists_leave_glued_names_alone(case):
    _, lex, real, _, ending, before, after = case
    text = before + real + ending + after
    assert Engine(lex, NO_ENDINGS).forward(text) == text
    assert reference.forward(text, lex, NO_ENDINGS) == unicodedata.normalize("NFKC", text)


def lexicon_of(real, fake, **extra):
    return build(
        {"version": "1", "people": [{"real": real, "fake": fake, "relation": "friend"}], **extra}
    )


class TestRules:
    def check(self, lex, text, expected):
        assert Engine(lex).forward(text) == expected
        assert reference.forward(text, lex) == unicodedata.normalize("NFKC", expected)

    def test_short_names_never_take_endings(self):
        lex = lexicon_of("রিমা", "Tanvi")
        self.check(lex, "রিমার বই", "রিমার বই")
        self.check(lex, "রিমা", "Tanvi")

    def test_the_ending_must_itself_be_bounded(self):
        lex = lexicon_of("দিবাক", "Rohan")
        self.check(lex, "দিবাকেরাম", "দিবাকেরাম")

    def test_left_side_is_not_relaxed(self):
        lex = lexicon_of("দিবাক", "Rohan")
        self.check(lex, "অদিবাকের", "অদিবাকের")

    def test_latin_name_before_a_vowel_sign_ending(self):
        lex = lexicon_of("Jane", "Alex")
        self.check(lex, "Janeের বই", "Alexের বই")
        assert Engine(lex).reverse("Alexের বই") == "Janeের বই"

    def test_non_names_never_take_endings(self):
        lex = build(
            {"version": "1", "handles": {"github": {"real": "jane-dev", "fake": "alex-dev"}}}
        )
        self.check(lex, "jane-devের", "jane-devের")

    def test_never_translate_still_holds_with_an_ending(self):
        lex = lexicon_of("দিবাক", "Rohan", never_translate=["দিবাক সংঘ"])
        self.check(lex, "দিবাক সংঘের সভা", "দিবাক সংঘের সভা")

    def test_nfd_split_inside_a_cluster(self):
        lex = lexicon_of("নীলোমা", "Tanvi")
        text = unicodedata.normalize("NFD", "নীলোমাকে য়")
        assert Engine(lex).forward(text) == "Tanvi" + text[text.index("ক") :]

    def test_a_precomposed_letter_elsewhere_keeps_offsets(self):
        lex = lexicon_of("দিবাক", "Rohan")
        assert Engine(lex).forward("\u09df দিবাকের") == "\u09df Rohanের"

    def test_short_latin_real_round_trips_before_a_script_change(self):
        lex = lexicon_of("Al", "দিবাক")
        out = Engine(lex).forward("Alকে বলো")
        assert out == "দিবাককে বলো" == reference.forward("Alকে বলো", lex)
        assert Engine(lex).reverse(out) == "Alকে বলো" == reference.reverse(out, lex)
        # A vowel sign is not a script change: forward leaves it, so reverse does too.
        assert Engine(lex).forward("Alের") == "Alের"
        assert Engine(lex).reverse("দিবাকের") == "দিবাকের" == reference.reverse("দিবাকের", lex)

    def test_vowel_final_fake_keeps_a_consonant_stem_ending(self):
        """A documented limitation: the ending is not re-inflected for the fake."""
        lex = lexicon_of("দিবাক", "সুদেষ্ণা")
        self.check(lex, "দিবাকের বই", "সুদেষ্ণা" + "ের বই")
        assert Engine(lex).reverse("সুদেষ্ণা" + "ের বই") == "দিবাকের বই"

    @pytest.mark.parametrize(
        ("real", "fake", "warned"),
        [
            ("দিবাক", "সুদেষ্ণা", True),
            ("দিবাক", "Rohan", True),
            ("দিবাক", "অমিত", False),
            ("நிலானி", "அமுதா", True),  # ய glide against வ glide
            ("நிலானி", "மாலதி", False),
            ("கவின்", "அருண்", False),
            ("रोहित", "निधि", False),  # Hindi suffixes attach the same after any sound
            ("கவின்", "அமுதா", False),  # consonant-final Tamil takes only தான்
            ("রিমা", "Tanvi", False),  # too short to take endings
            ("Jane", "সুদেষ্ণা", False),
        ],
    )
    def test_check_warns_on_a_different_final_sound(self, real, fake, warned):
        persona = {"version": "1", "people": [{"real": real, "fake": fake, "relation": "friend"}]}
        codes = [f.code for f in validate(parse_persona(persona)).findings]
        assert ("W114" in codes) is warned

    def test_final_sound_edges(self):
        assert final_sound("") is None
        assert final_sound("42") == ("DIGIT", "")
        assert final_sound("नहीं") == ("DEVANAGARI", "vowel")
        assert final_sound("அம") == ("TAMIL", "vowel (வ glide)")

    def test_never_reverse_counts_a_phrase_with_an_ending(self):
        lex = lexicon_of("Jane", "Alex", never_reverse=["দিবাক"])
        assert residue.never_reverse_hits(lex, "", "দিবাকের") == 1
        assert residue.never_reverse_hits(lex, "", "দিবাকের", NO_ENDINGS) == 0

    def test_clusters(self):
        assert long_enough("দিবাক")
        assert not long_enough("রিমা")
        assert not long_enough("প্তা ক")  # a conjunct counts once
        assert long_enough("கவின்")

    def test_parse(self):
        assert parse("# c\n র  # x\n\n!দিবাকর\nর\n") == (("র",), frozenset({"দিবাকর"}))

    def test_for_form(self):
        endings = Endings({"BENGALI": ("কে", "ের"), "TAMIL": ("வை",)}, frozenset())
        assert endings.for_form("அமுதா") == ("வை", "ের")
        assert endings.for_form("Jane") == ("ের",)
        assert endings.for_form("") == ()

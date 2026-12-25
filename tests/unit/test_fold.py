"""Opt-in matching of look-alike letters and accents in names (#37).

Synthetic persona only (Jane Doe → Alex Smith); every other word here is invented.
"""

import functools
import re
import unicodedata
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from veil.engine import cache, reference
from veil.engine.lexicon import build_lexicon
from veil.engine.matcher import Engine
from veil.persona.entities import flatten
from veil.persona.schema import PersonaSchemaError, parse_persona
from veil.persona.yamlio import load_yaml
from veil.text.confusables import CONFUSABLES
from veil.text.skeleton import _accent_table, _unaccented, skeleton

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic_jane.yaml"
BOTH = ("confusables", "accents")
NAMES = ("first_name", "short_name", "last_name", "full_name")
ACUTE = "\u0301"
CYR_A, CYR_O = "\u0430", "\u043e"


def _data() -> dict:
    return load_yaml(FIXTURE.read_text(encoding="utf-8"))


def _opted_in(folds=BOTH) -> dict:
    data = _data()
    person = data["person"]
    for name in NAMES:
        person[name]["fold"] = list(folds)
    for pair in (*person["nicknames"], *person["name_in_other_scripts"]):
        pair["fold"] = list(folds)
    return data


def _lexicon(data: dict):
    return build_lexicon(flatten(parse_persona(data)))


LEXICON = _lexicon(_opted_in())
ENGINE = Engine(LEXICON)
PLAIN_LEXICON = _lexicon(_data())
PLAIN = Engine(PLAIN_LEXICON)
FORMS = sorted(
    {
        spelling
        for form in LEXICON.forward
        if form.entity.fold
        for spelling, _ in form.variant.spellings
        if spelling.isascii()
    }
)
LOOKALIKES: dict[str, list[str]] = {}
for _char, _latin in CONFUSABLES.items():
    if _char.isupper() == _latin.isupper():
        LOOKALIKES.setdefault(_latin, []).append(_char)


@st.composite
def spoofed_forms(draw):
    """(form, the same form with some letters swapped; every word keeps a Latin letter)."""
    form = draw(st.sampled_from(FORMS))
    out = list(form)
    for word in re.finditer(r"[A-Za-z]+", form):
        positions = [i for i in range(*word.span()) if form[i] in LOOKALIKES]
        keep = draw(st.sampled_from(range(*word.span())))
        for i in positions:
            if i != keep and draw(st.booleans()):
                out[i] = draw(st.sampled_from(LOOKALIKES[form[i]]))
    return form, "".join(out)


OUTSIDE = st.text(alphabet=" .,\n\u00a0\ufb01\uff31\u00e9\u09ac\u09be", max_size=8)


@given(spoofed_forms(), OUTSIDE, OUTSIDE)
def test_spoofed_form_translates_like_the_plain_form(pair, before, after):
    form, spoofed = pair
    fake = ENGINE.forward(form)
    assert fake != form
    head, tail = f"{before} (", f") {after}"
    assert ENGINE.forward(f"{head}{spoofed}{tail}") == f"{head}{fake}{tail}"
    assert ENGINE.forward_counted(spoofed)[1] == ENGINE.forward_counted(form)[1]


TEXTS = st.lists(
    st.sampled_from(
        [
            "Jane",
            "Doe",
            "J",
            "ne",
            "a",
            "o",
            "e",
            CYR_A,
            CYR_O,
            "\u0435",
            "\u00e9",
            ACUTE,
            "\u09c7",
            "\u0130",
            " ",
            "_",
            ".",
            "\n",
            "\u200b",
            "x",
            "1",
            "\u0434",
        ]
    ),
    max_size=12,
).map(lambda parts: unicodedata.normalize("NFKC", "".join(parts)))


@given(TEXTS)
def test_engine_equals_reference(text):
    out = ENGINE.forward(text)
    assert unicodedata.normalize("NFKC", out) == reference.forward(text, LEXICON)
    assert PLAIN.forward(text) == reference.forward(text, PLAIN_LEXICON)


@given(st.text(max_size=30), st.sampled_from([("confusables",), ("accents",), BOTH]))
def test_skeleton_keeps_length_and_is_idempotent(text, folds):
    text = unicodedata.normalize("NFKC", text)
    once = skeleton(text, folds)
    assert len(once) == len(text)
    assert skeleton(once, folds) == once


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"J{CYR_A}ne wrote", "Alex wrote"),
        (f"J{CYR_A}NE".replace(CYR_A, "\u0410"), "ALEX"),
        ("J\u00e1ne D\u00f6e", "Alex Smith"),
        (f"Ja{ACUTE}ne", "Alex"),
        (f"J{CYR_A}n\u00e9", "Alex"),
        (f"J{CYR_A}\u200bne.", "Alex."),
    ],
)
def test_examples(text, expected):
    assert ENGINE.forward(text) == expected
    assert unicodedata.normalize("NFKC", PLAIN.forward(text)) == reference.forward(
        text, PLAIN_LEXICON
    )


def test_off_by_default():
    text = f"J{CYR_A}ne D\u00f6e"
    assert PLAIN.forward(text) == text


def test_each_fold_is_separate():
    confusables = Engine(_lexicon(_opted_in(["confusables"])))
    accents = Engine(_lexicon(_opted_in(["accents"])))
    assert confusables.forward(f"J{CYR_A}ne J\u00e1ne") == "Alex J\u00e1ne"
    assert accents.forward(f"J{CYR_A}ne J\u00e1ne") == f"J{CYR_A}ne Alex"


# (input, the plain text it would fold to without the guard). The plain text does translate.
FALSE_POSITIVES = [
    ("\u0501\u043e\u0435", "doe"),  # wholly Cyrillic, all look-alikes
    ("\u03b9\u03bd\u03bf", "ivo"),  # wholly Greek
    (f"J{CYR_A}ne\u0434", "Jane\u0434"),  # a Cyrillic letter with no Latin look-alike
    (f"J{CYR_A}ne\u09ac", "Jane\u09ac"),  # a Bengali letter in the same run
    ("\u0130ra", "Ira"),  # Turkish dotted capital I
    ("\u092c\u0947\u0932", "\u092c\u0932"),  # Devanagari vowel sign
    ("\u09ac\u09c1\u09b2", "\u09ac\u09b2"),  # Bengali vowel sign
]


@pytest.fixture(scope="module")
def guarded():
    data = _opted_in()
    for real, fake in (("Ivo", "Max"), ("Ira", "Kim"), ("\u092c\u0932", "\u0930\u092e"),
                       ("\u09ac\u09b2", "\u09b0\u09ae")):  # fmt: skip
        data["person"]["nicknames"].append(
            {"real": real, "fake": fake, "allow_short": True, "fold": list(BOTH)}
        )
    return Engine(_lexicon(data))


@pytest.mark.parametrize(("text", "unguarded"), FALSE_POSITIVES)
def test_false_positive_corpus_is_unchanged(guarded, text, unguarded):
    assert guarded.forward(unguarded) != unguarded
    assert guarded.forward(text) == text


def test_look_alike_with_a_combining_accent_is_a_known_limit():
    text = f"J{CYR_A}{ACUTE}ne"
    assert ENGINE.forward(text) == text


def test_accent_table_covers_every_precomposed_latin_letter():
    everything = (chr(cp) for cp in range(0x110000))
    expected = {
        ord(c): _unaccented(c)
        for c in everything
        if unicodedata.is_normalized("NFKC", c) and _unaccented(c) != c
    }
    assert {cp: b for cp, b in _accent_table().items() if cp in expected} == expected


# ── different folds per field, with never_translate ───────────────────────────

FOLD_CHOICES = [(), ("accents",), ("confusables",), BOTH]
FIRST_NAMES = ["Jane", "Jos\u00e9"]
PHRASES = [
    "Cafe Doe",
    "Caf\u00e9 Doe",
    "Cafe Jose",
    "Cafe Jane",
    "Jane Stadium",
    f"C{CYR_A}fe Doe",
    f"Jane D{CYR_O}e",
]


@functools.cache
def _mixed_lexicon(first: str, folds: tuple, skip: frozenset):
    names = (("first_name", first, "Alex"), ("last_name", "Doe", "Smith"))
    person = {
        field: {"real": real, "fake": fake, "allow_short": True, "fold": list(fold)}
        for (field, real, fake), fold in zip(names, folds, strict=True)
    }
    return _lexicon({"version": "1", "person": person, "never_translate": sorted(skip)})


@pytest.mark.parametrize(
    ("first", "folds", "phrase", "text", "expected"),
    [
        ("Jane", (("accents",), ("confusables",)), "Cafe Doe", "Caf\u00e9 Doe", "Caf\u00e9 Smith"),
        ("Jos\u00e9", (("accents",), ()), "Cafe Jose", "Caf\u00e9 Jos\u00e9", "Caf\u00e9 Alex"),
    ],
)
def test_never_translate_in_one_fold_group_does_not_block_another(
    first, folds, phrase, text, expected
):
    lexicon = _mixed_lexicon(first, folds, frozenset({phrase}))
    assert Engine(lexicon).forward(text) == expected
    assert reference.forward(text, lexicon) == expected


MIXED_WORDS = st.sampled_from(
    [
        "Cafe",
        "Caf\u00e9",
        f"C{CYR_A}fe",
        "Jane",
        "J\u00e1ne",
        f"J{CYR_A}ne",
        "Jose",
        "Jos\u00e9",
        f"J{CYR_O}se",
        "Doe",
        "D\u00f6e",
        f"D{CYR_O}e",
        "Stadium",
        "JaneDoe",
        f"J{CYR_A}ne.D\u00f6e",
    ]
)


@given(
    st.sampled_from(FIRST_NAMES),
    st.tuples(st.sampled_from(FOLD_CHOICES), st.sampled_from(FOLD_CHOICES)),
    st.frozensets(st.sampled_from(PHRASES), max_size=3),
    st.lists(MIXED_WORDS, max_size=6).map(" ".join),
)
def test_engine_equals_reference_with_mixed_folds(first, folds, skip, text):
    lexicon = _mixed_lexicon(first, folds, skip)
    out = Engine(lexicon).forward(text)
    assert unicodedata.normalize("NFKC", out) == reference.forward(text, lexicon)


def test_accented_persona_form_stays_strict():
    data = _opted_in()
    data["person"]["first_name"]["real"] = "Z\u00f3ra"
    engine = Engine(_lexicon(data))
    assert engine.forward("Z\u00f3ra") == "Alex"
    assert engine.forward("Zora Z\u00f2ra") == "Zora Z\u00f2ra"
    assert engine.forward(f"Z\u00f3r{CYR_A}") == "Alex"


def test_never_translate_covers_the_spoofed_phrase():
    data = _opted_in()
    data["never_translate"] = ["Jane Doe Stadium"]
    engine = Engine(_lexicon(data))
    text = f"Jane D{CYR_O}e Stadium"
    assert engine.forward(text) == text
    assert reference.forward(text, engine.lexicon) == text


def test_reverse_gives_the_plain_name_and_does_not_fold():
    assert ENGINE.reverse(ENGINE.forward(f"J{CYR_A}ne")) == "Jane"
    assert ENGINE.reverse(f"{CYR_A}lex") == f"{CYR_A}lex"


def test_audit_reports_a_spoofed_name():
    assert [hit.path for hit in ENGINE.audit(f"J{CYR_A}ne")] == ["person.first_name"]


def test_cache_round_trip_keeps_folds():
    loaded = cache.decode(cache.encode(LEXICON, "k"), "k")
    assert loaded is not None
    assert Engine(loaded).forward(f"J{CYR_A}ne") == "Alex"


# ── schema ────────────────────────────────────────────────────────────────────


def test_every_name_field_accepts_fold():
    data = _data()
    named = {"real": "Zed Quill", "fake": "Ann Reed", "fold": "accents"}
    data["person"]["middle_name"] = named
    data["people"] = [dict(named, real="Ora Vale", fake="Bo Finch")]
    data["work"] = [{"manager": dict(named, real="Ivo Marsh", fake="Cy Holt")}]
    data["education"][0]["advisor"]["fold"] = ["confusables"]
    persona = parse_persona(data)
    assert persona.person.middle_name.fold == ("accents",)
    folds = {s: e.fold for e in flatten(persona).entities for s in e.sources}
    assert folds["people[0]"] == folds["work[0].manager"] == ("accents",)
    assert folds["education[0].advisor"] == ("confusables",)


def test_unknown_fold_value_is_rejected():
    data = _data()
    data["person"]["first_name"]["fold"] = ["emoji"]
    with pytest.raises(PersonaSchemaError) as caught:
        parse_persona(data)
    assert caught.value.issues[0].path == "person.first_name.fold[0]"
    assert "emoji" not in str(caught.value)


@pytest.mark.parametrize("section", ["handles.github", "person.hometown", "emails"])
def test_fold_is_rejected_outside_names(section):
    data = _data()
    node = data
    for part in section.split("."):
        node = node[part]
    (node[0] if isinstance(node, list) else node)["fold"] = ["accents"]
    with pytest.raises(PersonaSchemaError, match="unknown field"):
        parse_persona(data)

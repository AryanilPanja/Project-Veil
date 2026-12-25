"""engine/matcher.py (M1.4): AC matcher with raw-offset rewriting.

Oracles: the reference translator (same selection semantics) and the raw input itself (text
outside replaced spans must come out byte-identical, never NFKC-normalized).
"""

import unicodedata
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from veil.engine import reference
from veil.engine.lexicon import build_lexicon
from veil.engine.matcher import Engine, Mapped, Matcher, _clusters
from veil.persona.entities import flatten
from veil.persona.schema import parse_persona
from veil.persona.yamlio import load_yaml
from veil.text.normalize import hyphen_breaks

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic_jane.yaml"
ZWSP, SHY = chr(0x200B), chr(0x00AD)
LIG_FI, LIG_FL = chr(0xFB01), chr(0xFB02)
FW_Q, FW_J = chr(0xFF31), chr(0xFF2A)
ACUTE = chr(0x0301)


def lexicon_from(text: str):
    return build_lexicon(flatten(parse_persona(load_yaml(text))))


@pytest.fixture(scope="module")
def lex():
    return lexicon_from(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def engine(lex):
    return Engine(lex)


# ── raw ↔ normalized mapping ──────────────────────────────────────────────────


class TestMapped:
    def test_plain_ascii_is_identity(self):
        m = Mapped("Jane Doe")
        assert m.text == "Jane Doe"
        assert m.to_raw(0, 4) == (0, 4)

    def test_ligature_expands_inside_one_cluster(self):
        m = Mapped(f"a{LIG_FI}b")
        assert m.text == "afib"
        assert m.to_raw(1, 3) == (1, 2)  # "fi" ↔ the ligature
        assert m.to_raw(1, 2) is None  # half the ligature: rejected
        assert m.to_raw(0, 4) == (0, 3)

    def test_combining_mark_composes_with_its_base(self):
        m = Mapped("e" + ACUTE + "x")
        assert m.text == "\N{LATIN SMALL LETTER E WITH ACUTE}x"
        assert m.to_raw(0, 1) == (0, 2)

    def test_fullwidth(self):
        m = Mapped(FW_J + "ane")
        assert m.text == "Jane"
        assert m.to_raw(0, 4) == (0, 4)

    def test_leading_combining_mark(self):
        m = Mapped(ACUTE + "a")
        assert m.raw == ACUTE + "a"
        assert m.to_raw(0, 1) is None  # a span starting on a mark would split a cluster
        assert m.to_raw(1, 2) == (1, 2)

    def test_normalized_text_with_marks_uses_identity_but_never_splits(self):
        text = "Janq" + ACUTE + " Doe"  # q + acute has no precomposed form: already NFKC
        m = Mapped(text)
        assert m.identity
        assert m.to_raw(0, 4) is None  # "Janq" would leave its accent behind
        assert m.to_raw(0, 5) == (0, 5)
        assert m.to_raw(6, 9) == (6, 9)

    def test_empty(self):
        m = Mapped("")
        assert m.text == ""
        assert m.to_raw(0, 0) is None


# ── matcher behaviour ─────────────────────────────────────────────────────────


class TestBoundaries:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("timeout", "timeout"),
            ("Janet", "Janet"),
            ("jane04", "alex04"),
            ("janeResume", "alexResume"),
            ("JaneDoe", "AlexSmith"),
            ("/home/janed/", "/home/alexs/"),
            ("Jane's", "Alex's"),
            ("20240", "20240"),  # batch year 2024 must not match inside a longer number
            ("2024-25", "2023-25"),
            ("জেন লিখেছে", "অ্যালেক্স লিখেছে"),
            ("জেনা", "জেনা"),
            ("जेन", "एलेक्स"),
        ],
    )
    def test_cases(self, engine, text, expected):
        assert engine.forward(text) == expected


class TestRawPreservation:
    def test_ligatures_outside_matches_are_kept(self, engine):
        assert engine.forward(f"{LIG_FI}le by Jane") == f"{LIG_FI}le by Alex"

    def test_fullwidth_outside_matches_is_kept(self, engine):
        assert engine.forward(f"{FW_Q} Jane") == f"{FW_Q} Alex"

    def test_invisible_chars_outside_matches_are_kept(self, engine):
        text = f"a{ZWSP}b Jane c{SHY}d"
        assert engine.forward(text) == f"a{ZWSP}b Alex c{SHY}d"

    def test_crlf_and_tabs_kept(self, engine):
        # One match across the whitespace run, which is kept inside the fake (board Q15).
        assert engine.forward("Jane\r\n\tDoe") == "Alex\r\n\tSmith"
        assert engine.forward("x\r\n\ty") == "x\r\n\ty"

    def test_fullwidth_match_is_replaced_whole(self, engine):
        assert engine.forward(FW_J + "ANE wrote") == "ALEX wrote"

    def test_zero_width_inside_a_name_still_matches(self, engine):
        assert engine.forward("Ja" + ZWSP + "ne") == "Alex"

    def test_name_with_accent_is_a_different_name(self, engine):
        assert engine.forward("Jane" + ACUTE) == "Jane" + ACUTE

    def test_never_replaces_half_a_character(self):
        lex = lexicon_from(
            'version: "1"\nperson:\n  first_name: { real: f, fake: q, allow_short: true }\n'
        )
        assert Engine(lex).forward(f"{LIG_FI} f") == f"{LIG_FI} q"

    def test_whole_ligature_cluster_can_match(self):
        lex = lexicon_from(
            'version: "1"\nperson:\n  first_name: { real: Fi, fake: Xy, allow_short: true }\n'
        )
        assert Engine(lex).forward(f"{LIG_FI} Fi") == "xy Xy"


class TestSelection:
    def test_leftmost_longest(self, engine):
        assert engine.forward("Jane Doe") == "Alex Smith"

    def test_context_guard(self, engine):
        assert engine.forward("ssh orion") == "ssh kepler"
        assert engine.forward("the Orion nebula") == "the Orion nebula"

    def test_context_far_away_does_not_count(self, engine):
        text = "ssh" + " pad" * 80 + " orion"
        assert engine.forward(text).endswith("orion")

    def test_never_translate(self):
        lex = lexicon_from(
            'version: "1"\nperson:\n  first_name: { real: Ruby, fake: Opal }\nnever_translate: [Ruby]\n'
        )
        assert Engine(lex).forward("Ruby") == "Ruby"

    def test_never_reverse(self):
        lex = lexicon_from(
            'version: "1"\nperson:\n  first_name: { real: Jane, fake: Alex }\nnever_reverse: [Alex]\n'
        )
        engine = Engine(lex)
        assert engine.forward("Jane") == "Alex"
        assert engine.reverse("Alex") == "Alex"

    def test_find_reports_raw_spans(self, engine):
        matches = engine.forward_matcher.find(f"{LIG_FI} Jane")
        assert [(m.start, m.end, m.replacement) for m in matches] == [(2, 6, "Alex")]

    def test_repr_is_value_free(self, engine):
        text = (
            repr(engine)
            + repr(engine.forward_matcher)
            + repr(engine.forward_matcher.find("Jane")[0])
        )
        assert "Jane" not in text
        assert "Alex" not in text

    def test_empty_matcher(self):
        assert Matcher((), frozenset()).apply("anything") == "anything"


# ── properties ────────────────────────────────────────────────────────────────

REAL_BITS = st.sampled_from(
    [
        "Jane",
        "JANE DOE",
        "jane.doe@xyz.example.test",
        "/home/janed/",
        "jdoe@okaxis",
        "JDoe",
        "jane-thesis",
        "Ravi Kumar",
        "Springfield",
        "XYZIT",
        "ssh orion",
        "Orion",
        "2024",
        "জেন",
        "MS thesis",
    ]
)
FILLER = st.sampled_from(["the", "report", "42", "notes", "zq", "/srv/x", "ok", "timeout", "Janet"])
NASTY = st.sampled_from([LIG_FI, LIG_FL, FW_Q, ZWSP, SHY, ACUTE, "\t", "\r\n", "ß", "क"])
SEPARATORS = st.sampled_from([" ", "\n", ", ", ".", "/", "@", "-", "_", ""])
PIECES = st.lists(st.tuples(st.one_of(REAL_BITS, FILLER, NASTY), SEPARATORS), max_size=14)
# Round trip: no empty separator (glued tokens make casings like "DOEJane" that cannot be mirrored).
ROUND_TRIP_PIECES = st.lists(
    st.tuples(st.one_of(REAL_BITS, FILLER, NASTY), SEPARATORS.filter(bool)), max_size=14
)


def joined(parts) -> str:
    return "".join(a + b for a, b in parts)


@settings(max_examples=300)
@given(PIECES)
def test_property_matches_reference_on_normalized_text(lex, engine, parts):
    """Same selection semantics as the oracle wherever the input is already NFKC."""
    text = joined(parts)
    assume(unicodedata.normalize("NFKC", text) == text)
    assert engine.forward(text) == reference.forward(text, lex)
    assert engine.reverse(text) == reference.reverse(text, lex)


@settings(max_examples=300)
@given(PIECES)
def test_property_text_outside_matches_is_byte_identical(engine, parts):
    """M1.4 DoD: only matched raw spans change; everything else is copied verbatim."""
    text = joined(parts)
    matches = engine.forward_matcher.find(text)
    out = engine.forward(text)
    cursor_in, cursor_out = 0, 0
    for m in matches:
        gap = text[cursor_in : m.start]
        assert out[cursor_out : cursor_out + len(gap)] == gap
        cursor_out += len(gap) + len(m.replacement)
        cursor_in = m.end
    assert out[cursor_out:] == text[cursor_in:]


@settings(max_examples=300)
@given(st.lists(st.tuples(st.one_of(FILLER, NASTY), SEPARATORS), max_size=14))
def test_property_text_without_forms_is_untouched(engine, parts):
    text = joined(parts)
    assert engine.forward(text) == text


@settings(max_examples=300)
@given(ROUND_TRIP_PIECES)
def test_property_round_trip_on_normalized_text(engine, parts):
    """spec §5.5 for the production engine (text without fake forms, already NFKC)."""
    text = joined(parts)
    assume(unicodedata.normalize("NFKC", text) == text)
    assume(not engine.ambiguous(text))
    assert engine.reverse(engine.forward(text)) == text


@settings(max_examples=200)
@given(PIECES)
def test_property_normalizing_the_output_gives_the_reference(lex, engine, parts):
    """Even on messy input, the only difference from the oracle is the untouched raw text."""
    text = joined(parts)
    out = engine.forward(text)
    assert unicodedata.normalize("NFKC", out) == unicodedata.normalize(
        "NFKC", reference.forward(text, lex)
    )


def reference_mapping(raw: str):
    """Per-cluster NFKC normalization oracle: maps every cluster on its own."""
    clusters, cluster_of, pieces, norm_len = [], [], [], 0
    for raw_start, raw_end in _clusters(raw):
        piece = unicodedata.normalize("NFKC", raw[raw_start:raw_end])
        clusters.append((raw_start, raw_end, norm_len, norm_len + len(piece)))
        cluster_of.extend([len(clusters) - 1] * len(piece))
        pieces.append(piece)
        norm_len += len(piece)

    def to_raw(start, end):
        if start >= end:
            return None
        first, last = cluster_of[start], cluster_of[end - 1]
        if clusters[first][2] != start or clusters[last][3] != end:
            return None
        return clusters[first][0], clusters[last][1]

    return "".join(pieces), to_raw


@settings(max_examples=300)
@given(st.text(alphabet=[chr(i) for i in range(32, 127)] + ["\n", "\t"], max_size=60), st.data())
def test_property_ascii_mapping_fast_path_equals_general(text, data):
    """Mapped's ASCII fast path must map spans exactly like the per-cluster reference."""
    fast = Mapped(text)
    ref_text, ref_to_raw = reference_mapping(text)
    assert fast.text == ref_text
    if text:
        start = data.draw(st.integers(0, len(text) - 1))
        end = data.draw(st.integers(start + 1, len(text)))
        assert fast.to_raw(start, end) == ref_to_raw(start, end)


# ── names split by a hyphenated line break (#35) ──────────────────────────────


def lower_latin(ch: str) -> bool:
    return "a" <= ch <= "z"


def split_cases(forms) -> list[tuple[str, int]]:
    """(form, i): `form` can be broken before index i, inside a word."""
    return sorted(
        (real, i)
        for real in {f.variant.real for f in forms}
        for i in range(1, len(real))
        if lower_latin(real[i - 1]) and lower_latin(real[i])
    )


INDENT = st.text(alphabet=" \t", max_size=8)
BREAK = st.tuples(st.sampled_from(["-", "\u2010"]), st.sampled_from(["\n", "\r\n"]), INDENT).map(
    "".join
)


def expected_split(lex, translate, direction: str, before: str, brk: str, after: str) -> str:
    """What a form cut into `before` and `after` should become: two complete names stay two."""
    forms = getattr(lex, direction)
    skip = lex.never_translate | (lex.never_reverse if direction == "reverse" else frozenset())
    left, right = (reference.matches(part, forms, skip)[1] for part in (before, after))
    if left and right and left[-1].end == len(before) and right[0].start == 0:
        return translate(before) + brk + translate(after)
    whole = translate(before + after)
    # A context-guarded form alone is left as it is, and so is its break.
    return before + brk + after if whole == before + after else whole


@pytest.mark.parametrize("direction", ["forward", "reverse"])
def test_every_split_of_every_form_translates_like_the_unbroken_form(lex, engine, direction):
    """Except where the break falls between two complete names: those stay two names."""
    translate = getattr(engine, direction)
    cases = split_cases(getattr(lex, direction))
    assert cases
    kept = 0
    for real, i in cases:
        expected = expected_split(lex, translate, direction, real[:i], "-\n  ", real[i:])
        assert translate(real[:i] + "-\n  " + real[i:]) == expected, (real, i)
        kept += "-\n  " in expected
    assert 0 < kept < len(cases)  # both kinds of split occur


@settings(max_examples=300)
@given(data=st.data(), brk=BREAK, direction=st.sampled_from(["forward", "reverse"]))
def test_property_split_form_translates_like_the_unbroken_form(lex, engine, data, brk, direction):
    real, i = data.draw(st.sampled_from(split_cases(getattr(lex, direction))))
    before, after = "zq \ufb01 report:\t", ";\r\nnotes  wrap-\nped"
    translate = getattr(engine, direction)
    expected = expected_split(lex, translate, direction, real[:i], brk, real[i:])
    assert translate(before + real[:i] + brk + real[i:] + after) == before + expected + after


BREAKS = ["-\n", "-\r\n", "-\n  ", "-\r\n\t", "\u2010\n", "-\u200b\n"]


@pytest.mark.parametrize("brk", BREAKS)
@pytest.mark.parametrize(
    ("real", "fake"),
    [
        ("jane{}doe", "alex{}smith"),
        ("doe{}jane", "smith{}alex"),
        ("- jane{}doe: 1", "- alex{}smith: 1"),
        ("jane{}doe_j", "alex{}smith_a"),  # the initial after the longer match goes too
        ("jane{}doe{}jane", "alex{}smith{}alex"),
    ],
)
def test_a_break_between_two_complete_names_is_kept(lex, engine, brk, real, fake):
    real, fake = real.replace("{}", brk), fake.replace("{}", brk)
    assert engine.forward(real) == reference.forward(real, lex) == fake
    assert engine.reverse(fake) == reference.reverse(fake, lex) == real


@pytest.mark.parametrize("brk", BREAKS)
@pytest.mark.parametrize(
    ("text", "expected"), [("Jane Do{}e", "Alex Smith"), ("jan{}edoe", "alexsmith")]
)
def test_a_break_inside_a_name_is_still_joined(lex, engine, brk, text, expected):
    text = text.replace("{}", brk)
    assert engine.forward(text) == reference.forward(text, lex) == expected


def test_one_complete_side_is_not_enough_to_keep_the_break(lex, engine):
    assert engine.reverse("alex-\ns") == reference.reverse("alex-\ns", lex) == "janed"


RUBY = """
version: "1"
person:
  full_name: { real: Ruby Quill, fake: Opal Marsh }
  first_name: { real: Ruby, fake: Opal, fold: [confusables] }
  last_name: { real: Quill, fake: Marsh, fold: [confusables] }
"""


def ruby(extra: str = ""):
    return lexicon_from(RUBY + extra)


@pytest.mark.parametrize("phrase", ["rubyquill", "rubyquill notes"])
def test_a_protected_phrase_joined_over_a_break_does_not_hide_two_names(phrase):
    lex = ruby(f"never_translate: [{phrase}]\n")
    text = "ruby-\nquill notes"
    assert Engine(lex).forward(text) == reference.forward(text, lex) == "opal-\nmarsh notes"


def test_a_protected_phrase_split_inside_a_word_still_protects():
    lex = ruby("never_translate: [ruby slippers]\n")
    text = "ruby slip-\npers"
    assert Engine(lex).forward(text) == reference.forward(text, lex) == text


def test_a_name_that_its_context_rules_out_does_not_keep_the_break():
    """Keeping the break there would leave the real last name in the text."""
    lex = lexicon_from(
        RUBY.replace("real: Quill, fake: Marsh,", "real: Quill, fake: Marsh, contexts: [ssh],")
    )
    for text, expected in [
        ("ruby-\nquill", "opalmarsh"),
        ("ssh ruby-\nquill", "ssh opal-\nmarsh"),
    ]:
        assert Engine(lex).forward(text) == reference.forward(text, lex) == expected


def test_two_look_alike_names_around_a_break_stay_two():
    lex = ruby()
    text = "rub\u0443-\nquill"  # Cyrillic y next to the break
    assert Engine(lex).forward(text) == reference.forward(text, lex) == "opal-\nmarsh"


@settings(max_examples=500)
@given(
    st.lists(
        st.sampled_from(
            [
                "a",
                "e",
                "A",
                "1",
                "ß",
                "é",
                "а",
                " ",
                "\t",
                "\xa0",
                "-",
                "‐",
                "‑",
                "\n",
                "\r\n",
                "\r",
                "-\n",
                "-\r\n",
                "\u200b",
                "\u200d",
                "\xad",
                "\x0c",
                "\x1f",
            ]
        ),
        max_size=30,
    ).map("".join)
)
def test_property_both_break_finders_agree(text):
    """The reference reads the line-break rule on its own; the two must not drift apart."""
    assert hyphen_breaks(text) == reference._breaks(text)


BROKEN_PIECES = st.lists(
    st.tuples(
        st.one_of(REAL_BITS, FILLER, NASTY, st.sampled_from(["Do", "e", "Ja", "ne", "nald"])),
        st.one_of(SEPARATORS, BREAK),
    ),
    max_size=14,
)


@settings(max_examples=300)
@given(BROKEN_PIECES)
def test_property_matches_reference_with_line_breaks(lex, engine, parts):
    text = joined(parts)
    assume(unicodedata.normalize("NFKC", text) == text)
    assert engine.forward(text) == reference.forward(text, lex)
    assert engine.reverse(text) == reference.reverse(text, lex)


def test_split_name_round_trip_loses_only_the_break(engine):
    out = engine.forward("Hi Jane Do-\ne, bye")
    assert out == "Hi Alex Smith, bye"
    assert engine.reverse(out) == "Hi Jane Doe, bye"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Jane\xa0Do-\ne", "Alex Smith"),
        ("Jane Do-\n\xa0\u3000e", "Alex Smith"),
        ("Jane Do-\xa0\n\xa0e", "Alex Do- \n e"),  # space before the newline: not joined
        (FW_J + "ane Do-\n\uff45", "Alex Smith"),  # full-width J and e
        ("Jane Do-\u200b\ne", "Alex Smith"),
        ("Jane Do\u00ad-\ne", "Alex Smith"),
        ("Jane Do-\n\u200de", "Alex Smith"),
    ],
)
def test_split_name_next_to_nfkc_changing_characters(lex, engine, text, expected):
    out = unicodedata.normalize("NFKC", engine.forward(text))
    assert out == expected
    assert out == unicodedata.normalize("NFKC", reference.forward(text, lex))


@pytest.mark.parametrize(
    "text",
    [
        "Jane Do-\ne",
        "Jane Do-\r\ne",
        "Jane Do-\n \t e",
        "Ja-\r\n  ne Do-\n\te and Jane Do-\ne",
        "ab-\ncd Jane ab-\r\n  cd Doe",
    ],
)
def test_engine_matches_reference_across_breaks(lex, engine, text):
    assert engine.forward(text) == reference.forward(text, lex)
    assert engine.reverse(text) == reference.reverse(text, lex)


@pytest.mark.parametrize("hyphen", ["\uff0d", "\ufe63", "\u2011"])
def test_split_name_at_a_compatibility_hyphen(lex, engine, hyphen):
    text = f"Jane Do{hyphen}\ne"
    assert engine.forward(text) == "Alex Smith"
    assert reference.forward(text, lex) == "Alex Smith"


def test_split_name_in_non_nfkc_text(engine):
    assert engine.forward("\ufb01le Jane Do-\r\n  e") == "\ufb01le Alex Smith"


@pytest.mark.parametrize(
    "text",
    [
        "well-\nknown",
        "Do-\nE",
        "Do--\ne",
        "Do-\n\ne",
        "Do-\n2",
        "Ja\n- ne",
        "tur-\nmoil",
    ],
)
def test_line_break_false_positives_are_untouched(engine, text):
    assert engine.forward(text) == text


@pytest.mark.parametrize("tail", [" Do-\nE", " Do--\ne", " Do-\n\ne", " Do-\n2"])
def test_line_break_does_not_complete_a_name(engine, tail):
    assert engine.forward("Jane" + tail) == "Alex" + tail


def test_a_hyphen_still_ends_a_word_at_a_line_break(engine):
    """A break does not take away the boundary the hyphen already gives."""
    assert engine.forward("Jane Doe-\nnald") == "Alex Smith-\nnald"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Jane-\nsmith", "Alex-\nsmith"), ("x-\njane", "x-\nalex"), ("win-\ndoe", "win-\nsmith")],
)
def test_name_next_to_a_line_break_still_matches(engine, text, expected):
    assert engine.forward(text) == expected
    assert reference.forward(text, engine.lexicon) == expected


def test_list_item_is_not_joined_to_the_line_above(engine):
    assert engine.forward("notes\n- Jane") == "notes\n- Alex"


# ── counted translation (M2.2: per-category counts for notifications) ─────────


class TestCounted:
    @given(
        st.lists(
            st.sampled_from(
                [
                    "Jane",
                    "Doe",
                    "jane.doe@xyz.example.test",
                    "XYZIT",
                    " ",
                    "x",
                    "\n",
                    "জেন",
                    "Alex Smith",
                ]
            ),
            max_size=20,
        )
    )
    def test_counted_matches_plain_and_find(self, engine, parts):
        text = "".join(parts)
        for matcher in (engine.forward_matcher, engine.reverse_matcher):
            out, counts = matcher.apply_counted(text)
            found = matcher.find(text)
            assert out == matcher.apply(text)
            assert sum(counts.values()) == len(found)
            assert all(n > 0 for n in counts.values())
            assert set(counts) == {m.form.entity.kind.value for m in found}

    def test_engine_counted_directions(self, engine):
        out, counts = engine.forward_counted("Jane Doe, jane.doe@xyz.example.test")
        assert out == engine.forward("Jane Doe, jane.doe@xyz.example.test")
        assert counts == {"name": 1, "email": 1}
        back, rcounts = engine.reverse_counted(out)
        assert back == "Jane Doe, jane.doe@xyz.example.test"
        assert rcounts == counts

    def test_counts_hold_kinds_only(self, engine):
        _, counts = engine.forward_counted("Jane Doe")
        assert all(k.isascii() and "jane" not in k.lower() for k in counts)

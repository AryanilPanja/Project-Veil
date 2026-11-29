"""Coverage gaps in engine/compose.py and engine/load.py (#T7).

Only synthetic persona data is used (Jane Doe → Alex Smith and hand-built equivalents). The
reference translator is the oracle for the round-trip properties. Nothing here edits `src/`.
"""

import shutil
import sys
import threading
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from veil import cli
from veil.crypto.keystore import KeyStore
from veil.engine import compose, reference
from veil.engine import load as load_module
from veil.engine.cache import CACHE_FILE
from veil.engine.lexicon import build_lexicon
from veil.engine.variants import expand, expand_all
from veil.engine.vault import Vault, VaultFile
from veil.errors import PersonaFormatError, ValidationFailed
from veil.exitcodes import ExitCode
from veil.persona.entities import Entity, FlatPersona
from veil.persona.model import Settings
from veil.persona.policy import Policy
from veil.persona.schema import PersonaSchemaError, SchemaIssue
from veil.persona.store import PersonaStore
from veil.persona.walk import EntityKind
from veil.text.normalize import canon

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic_jane.yaml"


@pytest.fixture(autouse=True)
def _hooks_isolated(monkeypatch):
    """`cli.main` installs veil's hooks for the process lifetime; keep them out of other tests."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)


# ── helpers (synthetic data only) ──────────────────────────────────────────────


def entity(real: str, fake: str, *, role: str = "derived", kind=EntityKind.USERNAME) -> Entity:
    return Entity(
        id="synthetic",
        sources=("synthetic",),
        kind=kind,
        role=role,
        real_forms=(real,),
        fake_forms=(fake,),
        policy=Policy.SWAP,
        needs_generation=False,
        reversible=True,
        contexts=(),
        allow_short=False,
        meta=(),
    )


def flat_of(*rows: tuple[str, str, str, object]) -> FlatPersona:
    """Rows: (real, fake, role, kind). A minimal FlatPersona for compositional tests."""
    return FlatPersona(
        entities=tuple(entity(r, f, role=role, kind=kind) for r, f, role, kind in rows),
        sensitive=(),
        pattern_rules=(),
        never_translate=frozenset(),
        never_reverse=frozenset(),
        settings=Settings("high", 0, 30, Policy.GENERALIZE),
        canary="",
    )


def owner_flat(given: str, family: str, fake_given: str, fake_family: str) -> FlatPersona:
    return flat_of(
        (given, fake_given, "given", EntityKind.NAME),
        (family, fake_family, "family", EntityKind.NAME),
    )


def derived_map(flat: FlatPersona) -> dict[str, str]:
    return {
        canon(v.real): canon(v.fake)
        for item in compose.derived_entities(flat, expand_all(flat))
        for v in item.variants
    }


# ── compose: the branches the suite never reached ──────────────────────────────


class TestComposeBranches:
    def test_full_name_role_without_given_or_family(self):
        # _name_parts's `elif "full" in by_role` branch (compose.py:75-77).
        flat = flat_of(("Jane Doe", "Alex Smith", "full", EntityKind.NAME))
        derived = derived_map(flat)
        assert derived["jdoe"] == "asmith"
        assert derived["doejane"] == "smithalex"
        assert "Jane" not in repr(derived)

    def test_unsplittable_full_name_derives_nothing(self):
        # The `if split:` at compose.py:76 is false for a one-word name on either side.
        flat = flat_of(("Jane", "Alex", "full", EntityKind.NAME))
        assert compose.derived_entities(flat, expand_all(flat)) == []

    @pytest.mark.parametrize(
        ("declared_real", "declared_fake", "candidate_real", "candidate_fake"),
        [
            # candidate fake inside a declared real (compose.py:157-158)
            ("the asmith case", "nothinghere", "jdoe", "asmith"),
            # candidate real inside a declared fake (compose.py:159-160)
            ("nothinghere", "the jdoe account", "jdoe", "asmith"),
            # declared fake inside a candidate real (compose.py:161-162)
            ("nothinghere", "asmith", "asmith extra", "qwerpoiu"),
            # declared real inside a candidate fake (compose.py:163-164)
            ("jdoe", "nothinghere", "qwerpoiu", "jdoe extra"),
        ],
    )
    def test_containment_rejects_candidate(
        self, declared_real, declared_fake, candidate_real, candidate_fake
    ):
        declared = [expand(entity(declared_real, declared_fake))]
        candidates = [(True, entity(candidate_real, candidate_fake))]
        assert compose._filter(candidates, declared) == []

    def test_all_variants_pairs_each_form_with_its_entity(self):
        flat = owner_flat("Jane", "Doe", "Alex", "Smith")
        pairs = compose.all_variants(expand_all(flat))
        assert len(pairs) == sum(len(e.variants) for e in expand_all(flat))
        assert pairs
        assert all(isinstance(v.real, str) and e.id == "synthetic" for v, e in pairs)


# ── load: the branches the suite never reached ─────────────────────────────────


@pytest.fixture
def imported(veil_home, tmp_path, capsys):
    source = tmp_path / "draft.yaml"
    shutil.copyfile(FIXTURE, source)
    assert cli.main(["persona", "import", str(source)]) == ExitCode.OK
    capsys.readouterr()
    return veil_home


def stores(home):
    return KeyStore(home.config, timeout=2), PersonaStore(home.config)


def cold(home) -> None:
    """Start each test on the cold path: the import pre-warmed the cache."""
    (home.config / CACHE_FILE).unlink(missing_ok=True)


def assert_value_free(error: BaseException, count: int) -> None:
    message = str(error)
    assert f"has {count} error(s)" in message
    assert "veil persona check" in message
    assert "Jane" not in message
    assert "Alex" not in message


class TestLoadBranches:
    def test_malformed_yaml_is_a_value_free_validation_failure(self, imported, monkeypatch):
        from veil.persona import yamlio

        def broken(_data):
            raise PersonaFormatError("E001", "bad persona document", 1, 1)

        monkeypatch.setattr(yamlio, "load_yaml", broken)
        cold(imported)
        with pytest.raises(ValidationFailed) as caught:
            load_module.load_engine(*stores(imported))
        assert_value_free(caught.value, 1)

    def test_schema_failure_is_a_value_free_validation_failure(self, imported, monkeypatch):
        from veil.persona import schema

        def broken(_data):
            raise PersonaSchemaError((SchemaIssue("E002", "person", "bad shape"),))

        monkeypatch.setattr(schema, "parse_persona", broken)
        cold(imported)
        with pytest.raises(ValidationFailed) as caught:
            load_module.load_engine(*stores(imported))
        assert_value_free(caught.value, 1)

    def test_validation_errors_are_counted_without_values(self, imported, monkeypatch):
        from veil.persona import validate

        monkeypatch.setattr(
            validate, "validate", lambda _persona: SimpleNamespace(errors=[object(), object()])
        )
        cold(imported)
        with pytest.raises(ValidationFailed) as caught:
            load_module.load_engine(*stores(imported))
        assert_value_free(caught.value, 2)

    def test_a_racing_vault_save_is_not_overwritten(self, imported, monkeypatch):
        """The 92->94 branch: the vault is dirty at first, clean after the lock is taken."""
        ks, store = stores(imported)
        identity = ks.load(None)
        on_disk = VaultFile(imported.config).load(identity)
        assert not on_disk.dirty  # the import already saved a complete vault

        class SpyVaultFile:
            instances: ClassVar[list] = []

            def __init__(self, directory):
                self.calls = 0
                self.saves = 0
                self.instances.append(self)

            def load(self, _identity):
                self.calls += 1
                if self.calls == 1:
                    return Vault(seed=on_disk.seed, dirty=True)
                return Vault(
                    seed=on_disk.seed,
                    entries=dict(on_disk.entries),
                    shift_days=on_disk.shift_days,
                    dirty=False,
                )

            def save(self, *_args, **_kwargs):
                self.saves += 1

        monkeypatch.setattr(load_module, "VaultFile", SpyVaultFile)
        cold(imported)
        engine = load_module.load_engine(ks, store)
        spy = SpyVaultFile.instances[-1]
        assert spy.calls == 2  # once before _build, once under the store lock
        assert spy.saves == 0  # the other process's vault is left alone
        assert "Alex" in engine.forward("Jane")


# ── Hypothesis properties (engine/): fixed-size draws, no nested @given ───────


NAME_PAIRS = st.sampled_from(
    [
        ("jane", "doe", "alex", "smith"),
        ("ravi", "kumar", "omar", "prakash"),
        ("meera", "sharma", "lena", "stone"),
        ("tara", "kapoor", "mia", "river"),
        ("জেন", "সেন", "অ্যালেক্স", "স্মিথ"),
        ("जेन", "शर्मा", "एलेक्स", "स्टोन"),
    ]
)


@settings(max_examples=100)
@given(pair=NAME_PAIRS)
def test_property_derived_forms_are_a_bijection(pair):
    real_given, real_family, fake_given, fake_family = pair
    assume(len(real_given) >= 3 and len(real_family) >= 3)
    flat = owner_flat(real_given, real_family, fake_given, fake_family)
    rows = [
        (canon(v.real), canon(v.fake))
        for item in compose.derived_entities(flat, expand_all(flat))
        for v in item.variants
    ]
    assert rows
    reals = [r for r, _ in rows]
    fakes = [f for _, f in rows]
    assert len(set(reals)) == len(reals)  # no duplicate real form
    assert len(set(fakes)) == len(fakes)  # no duplicate fake form
    for real, fake in rows:
        assert real != fake
        assert all(fake not in other for other in reals)  # no fake inside a real
        assert all(real not in other for other in fakes)  # no real inside a fake


@settings(max_examples=100)
@given(pair=NAME_PAIRS)
def test_property_reference_round_trip_for_composed_names(pair):
    real_given, real_family, fake_given, fake_family = pair
    lex = build_lexicon(owner_flat(real_given, real_family, fake_given, fake_family))
    for text in (f"{real_given} {real_family}", real_given, real_family):
        translated = reference.forward(text, lex)
        assert reference.reverse(translated, lex) == text


# ── edge cases ─────────────────────────────────────────────────────────────────


def test_indic_names_derive_and_round_trip():
    flat = owner_flat("जेन", "सेन", "एलेक्स", "स्मिथ")
    derived = derived_map(flat)
    assert derived["सेनजेन"] == "स्मिथएलेक्स"  # family+given survives; given+family is declared
    lex = build_lexicon(flat)
    assert reference.reverse(reference.forward("जेन सेन", lex), lex) == "जेन सेन"


def test_nfd_input_is_composed_before_matching():
    flat = owner_flat("Renée", "Doe", "Alexia", "Stone")
    lex = build_lexicon(flat)
    text = "Rene\u0301e Doe"  # NFD: e + combining acute
    assert unicodedata.is_normalized("NFD", text)
    assert reference.forward(text, lex) == "Alexia Stone"
    assert reference.reverse("Alexia Stone", lex) == "Renée Doe"


def test_empty_and_whitespace_only_names_derive_nothing():
    assert derived_map(owner_flat("", "", "alex", "smith")) == {}
    assert derived_map(owner_flat("   ", "  ", "alex", "smith")) == {}


def test_single_letter_initials_in_a_person_name_derive_nothing():
    flat = flat_of(
        ("J. Doe", "A. Smith", "friend", EntityKind.PERSON_NAME),
    )
    assert compose.derived_entities(flat, expand_all(flat)) == []


def test_no_synthetic_value_in_load_error_output(imported, monkeypatch, capsys):
    from veil.persona import yamlio

    monkeypatch.setattr(
        yamlio,
        "load_yaml",
        lambda _data: (_ for _ in ()).throw(
            PersonaFormatError("E001", "bad persona document", 1, 1)
        ),
    )
    cold(imported)
    with pytest.raises(ValidationFailed):
        load_module.load_engine(*stores(imported))
    captured = capsys.readouterr()
    assert "Jane" not in captured.out + captured.err
    assert "9876543210" not in captured.out + captured.err

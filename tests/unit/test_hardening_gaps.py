"""Gap tests for hardening.py failure paths and redacting hooks (T6).

The real process is never hardened here: umask, rlimits, prctl and os._exit are all faked, and
exception hooks are installed only in subprocesses elsewhere (tests/unit/test_hardening.py).
All "secret" strings are synthetic test values and must never reach stdout/stderr.
"""

import importlib.util
import sys
import threading
from types import SimpleNamespace

import pytest

from veil import hardening as veil_hardening
from veil.exitcodes import ExitCode

SECRETS = ("Jane Doe", "9876543210", "जेन", "example.test", "/home/janed/x")
SECRET = " ".join(SECRETS)
TEMPLATE = "veil: internal error (RuntimeError); details withheld to protect personal data\n"


class Exited(Exception):
    """Stand-in for os._exit, which would end the test process."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class FakeLibc:
    def __init__(self, results: tuple[int, ...]) -> None:
        self.results = iter(results)
        self.calls: list[tuple[int, ...]] = []

    def prctl(self, *args: int) -> int:
        self.calls.append(args)
        return next(self.results, 0)


@pytest.fixture
def hardening(monkeypatch):
    """A fresh copy of hardening.py (conftest stubs `veil.hardening.apply` in every test).

    Loading the same file under another module name keeps coverage attribution intact while
    giving these tests the real functions and their own caches. sys.modules needs the entry
    because the module's postponed annotations make @dataclass look itself up there.
    """
    spec = importlib.util.spec_from_file_location("_hardening_under_test", veil_hardening.__file__)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _restore_hooks(monkeypatch):
    """No test may leave a redacting hook installed in the pytest process."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)


def assert_no_secrets(*texts: str) -> None:
    for text in texts:
        for value in SECRETS:
            assert value.lower() not in text.lower()


def fake_exit(monkeypatch, hardening) -> list[int]:
    calls: list[int] = []

    def exit_(code: int) -> None:
        calls.append(code)
        raise Exited(code)

    monkeypatch.setattr(hardening.os, "_exit", exit_)
    return calls


# ── apply and the OS calls ────────────────────────────────────────────────────


def test_apply_reports_each_step_and_installs_hooks(hardening, monkeypatch):
    monkeypatch.setattr(hardening, "_set_umask", lambda: True)
    monkeypatch.setattr(hardening, "_disable_core_dumps", lambda: False)
    monkeypatch.setattr(hardening, "_set_non_dumpable", lambda: True)
    installed: list[int] = []
    monkeypatch.setattr(hardening, "install_exception_hooks", lambda: installed.append(1))

    report = hardening.apply()

    assert report == hardening.HardeningReport(True, False, True)
    assert report.complete is False
    assert installed == [1]


def test_set_umask_passes_077_and_never_changes_the_process(hardening, monkeypatch):
    calls: list[int] = []

    def remember(mask: int) -> int:
        calls.append(mask)
        return 0o022  # pretend the old mask was the default

    monkeypatch.setattr(hardening.os, "umask", remember)
    assert hardening._set_umask() is True
    assert calls == [0o077]


def test_disable_core_dumps_true_when_limits_are_zero(hardening, monkeypatch):
    calls: list[tuple[object, tuple[int, int]]] = []

    def setrlimit(resource_id, limits):
        calls.append((resource_id, limits))

    monkeypatch.setattr(hardening.resource, "setrlimit", setrlimit)
    monkeypatch.setattr(hardening.resource, "getrlimit", lambda _r: (0, 0))
    assert hardening._disable_core_dumps() is True
    assert calls == [(hardening.resource.RLIMIT_CORE, (0, 0))]


def test_disable_core_dumps_false_when_readback_disagrees(hardening, monkeypatch):
    monkeypatch.setattr(hardening.resource, "setrlimit", lambda *_a: None)
    monkeypatch.setattr(hardening.resource, "getrlimit", lambda _r: (0, 1))
    assert hardening._disable_core_dumps() is False


def test_disable_core_dumps_oserror_is_tolerated(hardening, monkeypatch):
    def fail(*_a):
        raise OSError("operation not permitted")

    monkeypatch.setattr(hardening.resource, "setrlimit", fail)
    assert hardening._disable_core_dumps() is False


def test_non_dumpable_succeeds_when_readback_is_zero(hardening, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # the prctl path; macOS uses PT_DENY_ATTACH
    libc = FakeLibc((0, 0))  # SET, then GET from is_dumpable()
    monkeypatch.setattr(hardening, "_libc", lambda: libc)
    assert hardening._set_non_dumpable() is True
    assert [call[0] for call in libc.calls] == [
        hardening._PR_SET_DUMPABLE,
        hardening._PR_GET_DUMPABLE,
    ]


def test_non_dumpable_fails_when_still_dumpable(hardening, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # the prctl path; macOS uses PT_DENY_ATTACH
    libc = FakeLibc((0, 1))
    monkeypatch.setattr(hardening, "_libc", lambda: libc)
    assert hardening._set_non_dumpable() is False


def test_is_dumpable_reads_prctl(hardening, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")  # the prctl path; macOS uses PT_DENY_ATTACH
    dumpable = FakeLibc((1,))
    monkeypatch.setattr(hardening, "_libc", lambda: dumpable)
    assert hardening.is_dumpable() is True
    not_dumpable = FakeLibc((0,))
    monkeypatch.setattr(hardening, "_libc", lambda: not_dumpable)
    assert hardening.is_dumpable() is False


def test_libc_is_loaded_on_linux(hardening, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    libc = FakeLibc(())
    monkeypatch.setattr(hardening.ctypes, "CDLL", lambda *_a, **_k: libc)
    assert hardening._libc() is libc
    assert hardening._libc() is libc  # functools.cache: no second CDLL call


def test_libc_load_failure_is_tolerated(hardening, monkeypatch):
    def fail(*_a, **_k):
        raise OSError("no libc")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(hardening.ctypes, "CDLL", fail)
    assert hardening._libc() is None


def test_libc_without_prctl_is_unusable(hardening, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(hardening.ctypes, "CDLL", lambda *_a, **_k: SimpleNamespace())
    assert hardening._libc() is None


# ── the three redacting hooks ─────────────────────────────────────────────────


def test_excepthook_reports_interrupted_and_exits(hardening, monkeypatch, capsys):
    calls = fake_exit(monkeypatch, hardening)
    error = KeyboardInterrupt(SECRET)
    with pytest.raises(Exited) as caught:
        hardening._redacting_excepthook(type(error), error, None)
    out, err = capsys.readouterr()
    assert caught.value.code == calls[-1] == int(ExitCode.INTERRUPTED)
    assert err == "veil: interrupted\n"
    assert out == ""
    assert_no_secrets(out, err)


def test_excepthook_prints_the_class_only(hardening, monkeypatch, capsys):
    calls = fake_exit(monkeypatch, hardening)
    error = RuntimeError(SECRET)
    with pytest.raises(Exited) as caught:
        hardening._redacting_excepthook(type(error), error, None)
    out, err = capsys.readouterr()
    assert caught.value.code == calls[-1] == int(ExitCode.INTERNAL)
    assert err == TEMPLATE
    assert out == ""
    assert_no_secrets(out, err)


def test_thread_excepthook_ignores_system_exit(hardening, monkeypatch, capsys):
    calls = fake_exit(monkeypatch, hardening)
    args = SimpleNamespace(exc_type=SystemExit, value=SystemExit(SECRET))
    hardening._redacting_thread_excepthook(args)
    out, err = capsys.readouterr()
    assert calls == []
    assert (out, err) == ("", "")
    assert_no_secrets(out, err)


def test_thread_excepthook_redacts_and_fails_closed(hardening, monkeypatch, capsys):
    calls = fake_exit(monkeypatch, hardening)
    args = SimpleNamespace(exc_type=ValueError, value=ValueError(SECRET))
    with pytest.raises(Exited) as caught:
        hardening._redacting_thread_excepthook(args)
    out, err = capsys.readouterr()
    assert caught.value.code == calls[-1] == int(ExitCode.INTERNAL)
    assert err == "veil: internal error (ValueError); details withheld to protect personal data\n"
    assert out == ""
    assert_no_secrets(out, err)


def test_unraisablehook_prints_the_class_only_without_exiting(hardening, monkeypatch, capsys):
    calls = fake_exit(monkeypatch, hardening)
    args = SimpleNamespace(exc_type=RuntimeError, exc_value=RuntimeError(SECRET))
    hardening._redacting_unraisablehook(args)
    out, err = capsys.readouterr()
    assert calls == []
    assert err == TEMPLATE
    assert out == ""
    assert_no_secrets(out, err)


def test_flush_streams_tolerates_oserror(hardening, monkeypatch):
    class Broken:
        def flush(self):
            raise OSError("closed")

    monkeypatch.setattr(sys, "stdout", Broken())
    monkeypatch.setattr(sys, "stderr", Broken())
    hardening._flush_streams()  # must not raise

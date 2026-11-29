"""Autouse conftest guards (T11): no test may run a real `launchctl print`.

The guard lives in conftest so it applies even to tests written later. The only way past it is
an explicit injected `capture=` (as the macOS watcher tests do).
"""

import pytest

from veil import killswitch


def test_launchctl_capture_guard_is_active():
    with pytest.raises(AssertionError, match="launchctl print"):
        killswitch._capture(["/bin/launchctl", "print", "gui/501/io.github.veil.watch"])

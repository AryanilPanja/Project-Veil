"""The agent guard keeps the rules veil promises (P0.5, Q11, M2.2).

One list of required deny rules (`SHARED_RULES`) is held against both the tracked template
(`contrib/agent-guard/claude-settings.json`) and, when present, the local
`.claude/settings.json`. The macOS-only rules, the sandbox keys and the bypass-mode lock are
held against the template only: the owner's local file may carry a different subset. The local
file is git-ignored, so a CI checkout has none and its checks skip there; anywhere else a
missing file fails, so the rules can't silently disappear.
"""

import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "contrib" / "agent-guard" / "claude-settings.json"
LOCAL = ROOT / ".claude" / "settings.json"

# fmt: off
SHARED_RULES = [
    # human-only or switching veil off (ADR-0018, ADR-0027)
    "Bash(*veil off*)", "Bash(*veil toggle*)", "Bash(*veil disable*)",
    "Bash(*veil reverse*)", "Bash(*veil persona edit*)", "Bash(*veil diff*)",
    "Bash(*veil vault review*)",
    # guess oracles (Q11)
    "Bash(*veil translate*)", "Bash(*veil audit*)",
    # the clipboard: restore puts real values there, sanitize is a guess oracle, and the
    # owner's clipboard holds real text (M2.2)
    "Bash(*veil clip*)", "Bash(*wl-paste*)", "Bash(*xsel*)", "Bash(*xclip*)",
    "Bash(*klipper*)", "Bash(*Klipper*)",
    # the key (ADR-0025) and the keyring / D-Bus tools that reach it
    "Bash(*secret-tool*)", "Bash(*kwallet-query*)", "Bash(*keyring*)",
    "Bash(*busctl*)", "Bash(*dbus-send*)", "Bash(*qdbus*)",
    # the key, persona and store files themselves, named in a command
    "Bash(*persona.yaml*)", "Bash(*.age*)", "Bash(*store.db*)",
    # veil ON / the copy watcher (ADR-0031; sweep 2026-10-26: stopping the service or
    # killing wl-paste was an unguarded way to switch veil OFF)
    "Bash(*veil on*)", "Bash(*veil-watch*)", "Bash(*kill-switch-timer*)",
    "Bash(*pkill*)", "Bash(*killall*)",
    # rebinding the hotkeys (the bare command and its flags; `--print`/`--status` too)
    "Bash(*veil install-shortcuts*)",
    # tools that type into the owner's windows
    "Bash(*paste_spike*)",
    # Linux: the encrypted store, the runtime dir (the only place plaintext lives), the config
    "Read(~/.config/veil/**)", "Read(~/.local/share/veil/**)", "Read(/run/user/*/veil/**)",
    "Read(**/persona.yaml)", "Read(**/*.age)", "Read(**/store.db)",
    "Edit(~/.config/veil/**)", "Edit(~/.local/share/veil/**)", "Edit(/run/user/*/veil/**)",
]

MACOS_RULES = [
    # the clipboard, the Keychain item, AppleScript and the LaunchAgent
    "Bash(*pbpaste*)", "Bash(*pbcopy*)", "Bash(*osascript*)",
    "Bash(*security find-generic-password*)", "Bash(*security dump-keychain*)",
    "Bash(*launchctl*veil*)",
    "Read(~/Library/Keychains/**)", "Read(~/Library/Application Support/veil/**)",
    "Edit(~/Library/Application Support/veil/**)",
]

SANDBOX_DENY_READ = [
    "~/.config/veil", "~/.local/share/veil", "~/Library/Application Support/veil",
    "/run/user/*/veil",
]
# fmt: on


def _load(which: str) -> dict[str, object]:
    path = TEMPLATE if which == "template" else LOCAL
    if not path.exists():
        if which == "template":
            pytest.fail(f"the tracked template {TEMPLATE} is missing")
        if os.environ.get("CI"):
            pytest.skip(".claude/settings.json is local-only (git-ignored); not in a CI checkout")
        pytest.fail(f"{LOCAL} is absent, so its deny rules were not checked")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} must hold a JSON object"
    return data


def _deny(which: str) -> list[str]:
    permissions = _load(which).get("permissions")
    assert isinstance(permissions, dict), f"{which} settings have no 'permissions' object"
    rules = permissions.get("deny")
    assert isinstance(rules, list), f"{which} settings have no 'permissions.deny' list"
    return rules


@pytest.fixture(scope="module", params=["template", "local"])
def deny(request: pytest.FixtureRequest) -> list[str]:
    return _deny(request.param)


@pytest.fixture(scope="module")
def template_deny() -> list[str]:
    return _deny("template")


@pytest.fixture(scope="module")
def template() -> dict[str, object]:
    return _load("template")


@pytest.mark.parametrize("rule", SHARED_RULES)
def test_rule_present(deny: list[str], rule: str):
    assert rule in deny, f"deny rule {rule!r} is missing"


@pytest.mark.parametrize("rule", MACOS_RULES)
def test_macos_rule_present_in_template(template_deny: list[str], rule: str):
    assert rule in template_deny, f"macOS deny rule {rule!r} is missing from the template"


def test_no_duplicates(deny: list[str]):
    assert len(deny) == len(set(deny)), "a deny rule is listed twice"


def test_sandbox_denies_reads_of_veil_data_on_both_platforms(template: dict[str, object]):
    sandbox = template.get("sandbox")
    assert isinstance(sandbox, dict), "template has no 'sandbox' object"
    filesystem = sandbox.get("filesystem")
    assert isinstance(filesystem, dict), "template sandbox has no 'filesystem' object"
    deny_read = filesystem.get("denyRead")
    assert isinstance(deny_read, list), "template sandbox.filesystem has no 'denyRead' list"
    for entry in SANDBOX_DENY_READ:
        assert entry in deny_read, f"sandbox.filesystem.denyRead lacks {entry!r}"


def test_shell_commands_run_sandboxed_with_no_escape_hatch(template: dict[str, object]):
    sandbox = template.get("sandbox")
    assert isinstance(sandbox, dict), "template has no 'sandbox' object"
    assert sandbox.get("enabled") is True, "template sandbox.enabled must be true"
    assert sandbox.get("allowUnsandboxedCommands") is False, (
        "template sandbox.allowUnsandboxedCommands must be false"
    )


def test_bypass_mode_is_disabled(template: dict[str, object]):
    permissions = template.get("permissions")
    assert isinstance(permissions, dict), "template has no 'permissions' object"
    assert permissions.get("disableBypassPermissionsMode") == "disable", (
        "template must set permissions.disableBypassPermissionsMode to 'disable'"
    )

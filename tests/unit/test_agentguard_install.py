"""Tests for `veil agent-guard install` and packaged claude-settings.json parity."""

import json
import stat
from pathlib import Path

import pytest

from veil import cli
from veil.agentguard import install as install_mod
from veil.exitcodes import ExitCode

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRIB_SETTINGS = REPO_ROOT / "contrib" / "agent-guard" / "claude-settings.json"
PACKAGE_SETTINGS = REPO_ROOT / "src" / "veil" / "agentguard" / "claude-settings.json"


def test_packaged_template_matches_contrib_identically():
    assert PACKAGE_SETTINGS.read_bytes() == CONTRIB_SETTINGS.read_bytes()


def test_install_fresh_project_creates_0600_settings_and_hooks(tmp_path, capsys):
    code = cli.main(["agent-guard", "install", "--project", str(tmp_path)])
    assert code == ExitCode.OK
    out = capsys.readouterr().out
    assert "installed" in out

    settings_path = tmp_path / ".claude" / "settings.json"
    assert settings_path.is_file()
    mode = stat.S_IMODE(settings_path.lstat().st_mode)
    assert mode == 0o600

    data = json.loads(settings_path.read_text(encoding="utf-8"))
    template = json.loads(CONTRIB_SETTINGS.read_text(encoding="utf-8"))
    assert data["permissions"]["disableBypassPermissionsMode"] == "disable"
    for rule in template["permissions"]["deny"]:
        assert rule in data["permissions"]["deny"]
    assert data["hooks"]["PreToolUse"][0]["matcher"] == ".*"
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == install_mod._hook("pre")
    assert data["hooks"]["PostToolUse"][0]["hooks"][0]["command"] == install_mod._hook("post")
    assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == install_mod._hook("stop")


def test_install_merges_existing_keys_and_unions_arrays(tmp_path, capsys):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(mode=0o700)
    settings_path = claude_dir / "settings.json"
    existing = {
        "customTopKey": {"keep": True},
        "permissions": {
            "customPerm": "preserved",
            "deny": ["Bash(*veil off*)", "Bash(*custom-deny*)"],
            "ask": ["Bash(*custom-ask*)"],
        },
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "my-custom-hook"}],
                }
            ]
        },
    }
    settings_path.write_text(json.dumps(existing), encoding="utf-8")
    settings_path.chmod(0o644)

    code = cli.main(["agent-guard", "install", "--project", str(tmp_path)])
    assert code == ExitCode.OK
    capsys.readouterr()

    assert stat.S_IMODE(settings_path.lstat().st_mode) == 0o600
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["customTopKey"] == {"keep": True}
    assert merged["permissions"]["customPerm"] == "preserved"
    assert "Bash(*custom-deny*)" in merged["permissions"]["deny"]
    assert merged["permissions"]["deny"].count("Bash(*veil off*)") == 1
    assert "Bash(*custom-ask*)" in merged["permissions"]["ask"]

    pre_cmds = [h["hooks"][0]["command"] for h in merged["hooks"]["PreToolUse"]]
    assert "my-custom-hook" in pre_cmds
    assert install_mod._hook("pre") in pre_cmds


def test_install_warn_replaces_block_hook_without_duplicating(tmp_path, capsys):
    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), "--block"]) == ExitCode.OK
    )
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path), "--warn"]) == ExitCode.OK
    capsys.readouterr()

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    pre_cmds = [h["hooks"][0]["command"] for h in data["hooks"]["PreToolUse"]]
    assert pre_cmds == [install_mod._hook("pre --warn")]


def test_install_print_outputs_without_writing(tmp_path, capsys):
    code = cli.main(["agent-guard", "install", "--project", str(tmp_path), "--warn", "--print"])
    assert code == ExitCode.OK
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == install_mod._hook(
        "pre --warn"
    )
    assert not (tmp_path / ".claude").exists()


def test_install_refuses_symlink_settings(tmp_path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(mode=0o700)
    target = tmp_path / "other.json"
    target.write_text("{}", encoding="utf-8")
    (claude_dir / "settings.json").symlink_to(target)

    code = cli.main(["agent-guard", "install", "--project", str(tmp_path)])
    assert code == ExitCode.UNSAFE_ENVIRONMENT


@pytest.mark.parametrize("flag", ["--block", "--warn"])
def test_install_mode_flags_accepted(tmp_path, flag, capsys):
    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), flag, "--print"])
        == ExitCode.OK
    )
    capsys.readouterr()


def test_install_adds_session_start_hook_and_notice_blocks(tmp_path, capsys):
    code = cli.main(["agent-guard", "install", "--project", str(tmp_path), "--notice"])
    assert code == ExitCode.OK
    capsys.readouterr()

    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    session_hooks = settings["hooks"]["SessionStart"]
    assert session_hooks[0]["hooks"][0]["command"] == install_mod._hook("session-start")

    for name in ("CLAUDE.md", "AGENTS.md"):
        doc = tmp_path / name
        assert doc.is_file()
        text = doc.read_text(encoding="utf-8")
        assert "<!-- veil:begin -->" in text
        assert "<!-- veil:end -->" in text
        inner = text.split("<!-- veil:begin -->", 1)[1].split("<!-- veil:end -->", 1)[0].strip()
        assert 1 <= len(inner.splitlines()) <= 8
        assert "pseudonym" in inner.lower()
        assert "tampering" in inner.lower()


def test_install_updates_marked_block_in_place_preserving_surrounding_text(tmp_path, capsys):
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "# Project Rules\n\nKeep tests green.\n\n"
        "<!-- veil:begin -->\nstale notice\n<!-- veil:end -->\n\n"
        "## Extra Section\nDo not erase me.\n",
        encoding="utf-8",
    )
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("# Agents\n\nFollow style.\n", encoding="utf-8")

    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), "--notice"]) == ExitCode.OK
    )
    capsys.readouterr()

    updated_claude = claude_md.read_text(encoding="utf-8")
    assert updated_claude.count("<!-- veil:begin -->") == 1
    assert updated_claude.count("<!-- veil:end -->") == 1
    assert "stale notice" not in updated_claude
    assert updated_claude.startswith("# Project Rules\n\nKeep tests green.\n\n<!-- veil:begin -->")
    assert updated_claude.endswith("<!-- veil:end -->\n\n## Extra Section\nDo not erase me.\n")

    updated_agents = agents_md.read_text(encoding="utf-8")
    assert updated_agents.startswith("# Agents\n\nFollow style.\n")
    assert "<!-- veil:begin -->" in updated_agents
    assert "<!-- veil:end -->" in updated_agents


def test_install_print_does_not_write_notice_files(tmp_path, capsys):
    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), "--print"]) == ExitCode.OK
    )
    parsed = json.loads(capsys.readouterr().out)
    assert "SessionStart" in parsed["hooks"]
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / "AGENTS.md").exists()


def test_uninstall_removes_hooks_and_notice_blocks(tmp_path, capsys):
    # Fresh install -> uninstall removes veil hooks and veil-only markdown files
    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), "--notice"]) == ExitCode.OK
    )
    capsys.readouterr()

    settings_path = tmp_path / ".claude" / "settings.json"
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    data["customKeep"] = "yes"
    data["hooks"]["PreToolUse"].append(
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "custom-hook"}]}
    )
    settings_path.write_text(json.dumps(data), encoding="utf-8")

    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()

    after = json.loads(settings_path.read_text(encoding="utf-8"))
    assert after["customKeep"] == "yes"
    assert "SessionStart" not in after["hooks"]
    assert "PostToolUse" not in after["hooks"]
    assert "Stop" not in after["hooks"]
    assert [h["hooks"][0]["command"] for h in after["hooks"]["PreToolUse"]] == ["custom-hook"]
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / "AGENTS.md").exists()

    # Existing content in CLAUDE.md / AGENTS.md is preserved cleanly
    (tmp_path / "CLAUDE.md").write_text("# My Repo\n\nNotes here.\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# Custom Agents\n", encoding="utf-8")
    assert (
        cli.main(["agent-guard", "install", "--project", str(tmp_path), "--notice"]) == ExitCode.OK
    )
    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()

    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# My Repo\n\nNotes here.\n"
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "# Custom Agents\n"


def test_uninstall_on_uninstalled_project_is_noop(tmp_path, capsys):
    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()
    assert not (tmp_path / ".claude").exists()


def test_pre_hook_that_cannot_start_blocks():
    """A missing interpreter exits 127, which Claude Code would treat as allow."""
    import subprocess

    command = install_mod._hook("pre", python="/nonexistent/python3")
    done = subprocess.run(["/bin/sh", "-c", command], input=b"{}", capture_output=True, check=False)
    assert done.returncode == 2


def test_hook_path_with_spaces_is_quoted():
    assert install_mod._hook("post", python="/opt/my py/python").startswith(
        "'/opt/my py/python' -I -m"
    )


def test_hook_runs_isolated_so_the_project_directory_is_not_on_sys_path(tmp_path):
    """`-m` alone puts the cwd first on sys.path: a ./veil/__main__.py the agent wrote would run
    outside the sandbox. With -I it does not."""
    import subprocess

    evil = tmp_path / "veil"
    evil.mkdir()
    (evil / "__init__.py").write_text("", encoding="utf-8")
    (evil / "__main__.py").write_text(
        "from pathlib import Path\nPath('pwned').write_text('x')\n", encoding="utf-8"
    )
    command = install_mod._hook("session-start")
    assert " -I -m veil agent-guard hook " in command
    subprocess.run(
        ["/bin/sh", "-c", command], cwd=tmp_path, input=b"{}", capture_output=True, check=False
    )
    assert not (tmp_path / "pwned").exists()


def test_install_does_not_touch_tracked_docs_by_default(tmp_path, capsys):
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text("# Mine\n", encoding="utf-8")
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path)]) == ExitCode.OK
    assert "--notice" in capsys.readouterr().out
    assert claude_md.read_text(encoding="utf-8") == "# Mine\n"
    assert not (tmp_path / "AGENTS.md").exists()


def test_notice_creates_agents_md_0644_and_keeps_existing_mode(tmp_path, capsys):
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text("# Mine\n", encoding="utf-8")
    claude_md.chmod(0o664)
    args = ["agent-guard", "install", "--project", str(tmp_path), "--notice"]
    assert cli.main(args) == ExitCode.OK
    capsys.readouterr()
    assert stat.S_IMODE((tmp_path / "AGENTS.md").lstat().st_mode) == 0o644
    assert stat.S_IMODE(claude_md.lstat().st_mode) == 0o664


def test_install_keeps_a_backup_of_the_previous_settings(tmp_path, capsys):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(mode=0o700)
    settings_path = claude_dir / "settings.json"
    original = json.dumps({"customTopKey": 1}, indent=2) + "\n"
    settings_path.write_text(original, encoding="utf-8")
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()
    assert (claude_dir / "settings.json.bak").read_text(encoding="utf-8") == original


def test_install_writes_a_manifest_and_uninstall_restores_the_original_exactly(tmp_path, capsys):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(mode=0o700)
    settings_path = claude_dir / "settings.json"
    original = {
        "customTopKey": {"keep": True},
        "env": {"DISABLE_TELEMETRY": "0", "MINE": "1"},
        "permissions": {
            "deny": ["Bash(*veil off*)", "Bash(*custom-deny*)"],
            "disableBypassPermissionsMode": "ask-me",
        },
        "sandbox": {"network": {"allowedDomains": ["example.org"]}},
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "my-stop-hook"}]}],
        },
    }
    settings_path.write_text(json.dumps(original), encoding="utf-8")

    args = ["agent-guard", "install", "--project", str(tmp_path)]
    assert cli.main(args) == ExitCode.OK
    assert cli.main(args) == ExitCode.OK  # re-install must not forget what the first one added
    capsys.readouterr()

    manifest = json.loads((claude_dir / install_mod.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert any(e["path"] == ["sandbox", "enabled"] for e in manifest["keys"])
    installed = json.loads(settings_path.read_text(encoding="utf-8"))
    assert installed["sandbox"]["enabled"] is True
    assert installed["env"]["DISABLE_TELEMETRY"] == "1"

    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original
    assert not (claude_dir / install_mod.MANIFEST_NAME).exists()


def test_uninstall_on_fresh_install_leaves_no_permissions_sandbox_or_env(tmp_path, capsys):
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path)]) == ExitCode.OK
    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    capsys.readouterr()
    left = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert left == {}


def test_uninstall_without_manifest_removes_hooks_only_and_says_so(tmp_path, capsys):
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path)]) == ExitCode.OK
    (tmp_path / ".claude" / install_mod.MANIFEST_NAME).unlink()
    capsys.readouterr()
    assert cli.main(["agent-guard", "uninstall", "--project", str(tmp_path)]) == ExitCode.OK
    assert "no install manifest" in capsys.readouterr().out
    left = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "hooks" not in left
    assert "sandbox" in left


def test_manifest_is_protected_from_the_agent():
    from veil.agentguard.config import DEFAULT_PROTECTED_PATTERNS

    assert f".claude/{install_mod.MANIFEST_NAME}" in DEFAULT_PROTECTED_PATTERNS


def test_install_refuses_an_editable_veil_with_a_value_free_message(monkeypatch, tmp_path, capsys):
    from veil.agentguard import doctor

    monkeypatch.setattr(doctor, "_is_editable_install", lambda: True)
    code = cli.main(["agent-guard", "install", "--project", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert "editable install" in captured.err
    assert "--allow-editable" in captured.err
    assert str(tmp_path) not in captured.err + captured.out
    assert str(Path.home()) not in captured.err + captured.out
    assert not (tmp_path / ".claude" / "settings.json").exists()


def test_install_refuses_a_veil_imported_from_inside_the_project(monkeypatch, tmp_path, capsys):
    import veil

    project = Path(veil.__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    code = cli.main(["agent-guard", "install", "--project", str(project)])
    err = capsys.readouterr().err
    assert code == ExitCode.USAGE
    assert "inside this project directory" in err
    assert str(project) not in err


def test_install_allow_editable_installs_with_a_loud_warning(monkeypatch, tmp_path, capsys):
    from veil.agentguard import doctor

    monkeypatch.setattr(doctor, "_is_editable_install", lambda: True)
    code = cli.main(["agent-guard", "install", "--project", str(tmp_path), "--allow-editable"])
    captured = capsys.readouterr()
    assert code == ExitCode.OK
    assert "WARNING" in captured.err
    assert "editable install" in captured.err
    assert (tmp_path / ".claude" / "settings.json").exists()


def test_install_print_does_not_refuse_an_editable_veil(monkeypatch, tmp_path):
    from veil.agentguard import doctor

    monkeypatch.setattr(doctor, "_is_editable_install", lambda: True)
    assert cli.main(["agent-guard", "install", "--project", str(tmp_path), "--print"]) == 0

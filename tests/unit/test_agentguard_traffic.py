"""Telemetry opt-outs: the all-traffic switch, `--keep-updates`, `veil agent-guard telemetry`,
the doctor's reading of them, and `veil agent-guard sbx` for Docker Sandboxes."""

import json

import pytest

from veil import cli
from veil.agentguard import doctor, sbx, telemetry
from veil.agentguard import install as install_mod
from veil.errors import UnsafeEnvironment, VeilError
from veil.exitcodes import ExitCode

ALL_OFF = install_mod.ALL_TRAFFIC_OFF


@pytest.fixture
def claude_home(monkeypatch, tmp_path):
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# --- the template ----------------------------------------------------------------------------


def test_template_turns_off_all_nonessential_traffic_by_default():
    env = install_mod.load_template()["env"]
    assert env[ALL_OFF] == "1"
    assert all(env[name] == "1" for name in doctor.OPT_OUTS)


def test_keep_updates_drops_only_the_all_traffic_switch():
    env = install_mod.load_template(keep_updates=True)["env"]
    assert ALL_OFF not in env
    assert all(env[name] == "1" for name in doctor.OPT_OUTS)


def test_env_only_template_has_nothing_but_env():
    assert set(install_mod.load_template(env_only=True)) == {"env"}


# --- install --------------------------------------------------------------------------------


def test_install_keep_updates_leaves_the_switch_out(tmp_path, capsys):
    argv = ["agent-guard", "install", "--keep-updates", "--project", str(tmp_path)]
    assert cli.main(argv) == ExitCode.OK
    env = _read(tmp_path / ".claude" / "settings.json")["env"]
    assert ALL_OFF not in env
    assert "still updates itself" in capsys.readouterr().out


def test_install_says_it_stops_auto_update(tmp_path, capsys):
    cli.main(["agent-guard", "install", "--project", str(tmp_path)])
    assert "auto-update" in capsys.readouterr().out


def test_uninstall_removes_the_all_traffic_switch_it_added(tmp_path):
    install_mod.install_settings(tmp_path)
    install_mod.uninstall_settings(tmp_path)
    settings = _read(tmp_path / ".claude" / "settings.json")
    assert ALL_OFF not in settings.get("env", {})


def test_keep_updates_after_a_default_install_takes_the_switch_back_out(tmp_path):
    install_mod.install_settings(tmp_path)
    install_mod.install_settings(tmp_path, keep_updates=True)
    settings = _read(tmp_path / ".claude" / "settings.json")
    assert ALL_OFF not in settings["env"]
    manifest = _read(tmp_path / ".claude" / install_mod.MANIFEST_NAME)
    assert ["env", ALL_OFF] not in [e["path"] for e in manifest["keys"]]


def test_keep_updates_restores_a_switch_value_the_owner_had(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text(json.dumps({"env": {ALL_OFF: "true"}}))
    install_mod.install_settings(tmp_path)
    install_mod.install_settings(tmp_path, keep_updates=True)
    assert _read(claude / "settings.json")["env"][ALL_OFF] == "true"


def test_keep_updates_leaves_a_switch_the_owner_set_alone(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text(json.dumps({"env": {ALL_OFF: "1"}}))
    install_mod.install_settings(tmp_path, keep_updates=True)
    assert _read(claude / "settings.json")["env"][ALL_OFF] == "1"


# --- telemetry off / on: every project -------------------------------------------------------


def test_telemetry_off_merges_env_into_user_settings_and_on_restores(tmp_path, claude_home):
    claude_home.mkdir()
    user_settings = claude_home / "settings.json"
    before = {"model": "opus", "env": {"DISABLE_TELEMETRY": "0", "MINE": "x"}}
    user_settings.write_text(json.dumps(before), encoding="utf-8")

    assert cli.main(["agent-guard", "telemetry", "off"]) == ExitCode.OK
    after = _read(user_settings)
    assert after["model"] == "opus"
    assert after["env"]["MINE"] == "x"
    assert after["env"]["DISABLE_TELEMETRY"] == "1"
    assert after["env"][ALL_OFF] == "1"
    assert "hooks" not in after
    assert "permissions" not in after
    assert (claude_home / telemetry.USER_MANIFEST_NAME).is_file()

    assert cli.main(["agent-guard", "telemetry", "on"]) == ExitCode.OK
    assert _read(user_settings) == before
    assert not (claude_home / telemetry.USER_MANIFEST_NAME).exists()


def test_telemetry_off_creates_a_private_user_dir_when_missing(claude_home):
    cli.main(["agent-guard", "telemetry", "off", "--keep-updates"])
    assert ALL_OFF not in _read(claude_home / "settings.json")["env"]
    assert claude_home.stat().st_mode & 0o077 == 0


def test_telemetry_off_leaves_an_existing_user_dir_mode_alone(claude_home):
    claude_home.mkdir()
    claude_home.chmod(0o755)
    telemetry.off_everywhere()
    assert claude_home.stat().st_mode & 0o777 == 0o755


def test_telemetry_off_refuses_a_symlinked_user_dir(tmp_path, claude_home):
    real = tmp_path / "elsewhere"
    real.mkdir()
    claude_home.symlink_to(real)
    with pytest.raises(UnsafeEnvironment):
        telemetry.off_everywhere()
    assert not (real / "settings.json").exists()


def test_telemetry_off_twice_keeps_the_first_recorded_previous_value(claude_home):
    claude_home.mkdir()
    user_settings = claude_home / "settings.json"
    user_settings.write_text(json.dumps({"env": {"DISABLE_TELEMETRY": "0"}}), encoding="utf-8")
    telemetry.off_everywhere()
    telemetry.off_everywhere()
    telemetry.on_everywhere()
    assert _read(user_settings) == {"env": {"DISABLE_TELEMETRY": "0"}}


def test_telemetry_keep_updates_after_a_default_off(claude_home):
    telemetry.off_everywhere()
    telemetry.off_everywhere(keep_updates=True)
    assert ALL_OFF not in _read(claude_home / "settings.json")["env"]


def test_telemetry_on_without_a_manifest_changes_nothing(claude_home, capsys):
    claude_home.mkdir()
    user_settings = claude_home / "settings.json"
    user_settings.write_text('{"env": {"DISABLE_TELEMETRY": "1"}}', encoding="utf-8")
    telemetry.on_everywhere()
    assert _read(user_settings) == {"env": {"DISABLE_TELEMETRY": "1"}}
    assert "nothing to undo" in capsys.readouterr().out


# --- telemetry off / on: one project ---------------------------------------------------------


def test_telemetry_off_project_writes_only_env(tmp_path, capsys):
    argv = ["agent-guard", "telemetry", "off", "--project", str(tmp_path)]
    assert cli.main(argv) == ExitCode.OK
    settings = _read(tmp_path / ".claude" / "settings.json")
    assert set(settings) == {"env"}
    assert settings["env"][ALL_OFF] == "1"
    assert "no hooks" in capsys.readouterr().out


def test_telemetry_off_project_skips_the_editable_install_check(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "current_veil_problems", lambda _p: ["is an editable install"])
    with pytest.raises(VeilError):
        install_mod.install_settings(tmp_path)
    assert telemetry.off_in_project(tmp_path) == ExitCode.OK


def test_telemetry_on_project_after_off_restores_and_drops_the_manifest(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text(json.dumps({"model": "opus"}))
    telemetry.off_in_project(tmp_path)
    assert cli.main(["agent-guard", "telemetry", "on", "--project", str(tmp_path)]) == 0
    assert _read(claude / "settings.json") == {"model": "opus"}
    assert not (claude / install_mod.MANIFEST_NAME).exists()


def test_telemetry_on_project_keeps_the_guard(tmp_path):
    install_mod.install_settings(tmp_path)
    telemetry.on_in_project(tmp_path)
    settings = _read(tmp_path / ".claude" / "settings.json")
    assert "env" not in settings
    assert settings["hooks"]
    assert settings["permissions"]["deny"]
    manifest = _read(tmp_path / ".claude" / install_mod.MANIFEST_NAME)
    assert manifest["lists"]
    assert not [e for e in manifest["keys"] if e["path"][0] == "env"]
    install_mod.uninstall_settings(tmp_path)
    assert "hooks" not in _read(tmp_path / ".claude" / "settings.json")


# --- telemetry status ------------------------------------------------------------------------


def test_status_shows_each_layer_and_exits_1_while_telemetry_is_on(tmp_path, claude_home, capsys):
    code = telemetry.status(tmp_path, {})
    out = capsys.readouterr().out
    assert code == ExitCode.FINDINGS
    for label in ("every project", "this project", "your shell"):
        assert label in out
    assert "Fix: veil agent-guard telemetry off" in out


def test_status_is_clean_after_telemetry_off(tmp_path, claude_home, capsys):
    telemetry.off_everywhere()
    capsys.readouterr()
    assert cli.main(["agent-guard", "telemetry", "status", "--project", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "off (all non-essential traffic, updates included)" in out


def test_status_names_a_partial_layer(tmp_path, claude_home, capsys):
    telemetry.status(tmp_path, {"DISABLE_TELEMETRY": "1"})
    assert "partly off (1 of 4)" in capsys.readouterr().out


# --- doctor ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["0", "false", "no"])
def test_doctor_counts_any_nonempty_all_traffic_value_as_on(value):
    checks = doctor.privacy_checks({ALL_OFF: value}, 7)
    assert all(c.level != "warn" for c in checks)
    assert any("still counts as on" in c.message for c in checks)


def test_doctor_says_what_the_all_traffic_switch_also_stops():
    messages = [c.message for c in doctor.privacy_checks({ALL_OFF: "1"}, 7)]
    assert any("does not update itself" in m and "Remote Control" in m for m in messages)
    assert not any("still counts as on" in m for m in messages)


def test_doctor_blank_all_traffic_value_is_off():
    checks = doctor.privacy_checks({ALL_OFF: "  "}, 7)
    assert any(c.level == "warn" for c in checks)


def test_doctor_user_coverage():
    assert doctor.user_coverage_checks({})[0].level == "info"
    assert "telemetry off" in doctor.user_coverage_checks({})[0].message
    assert doctor.user_coverage_checks({"env": {ALL_OFF: "1"}})[0].level == "ok"
    opt_outs = {"env": dict.fromkeys(doctor.OPT_OUTS, "1")}
    assert doctor.user_coverage_checks(opt_outs)[0].level == "ok"


def test_doctor_reports_user_coverage_after_telemetry_off(
    tmp_path, claude_home, monkeypatch, capsys
):
    telemetry.off_everywhere()
    capsys.readouterr()
    monkeypatch.chdir(tmp_path)
    cli.main(["agent-guard", "doctor"])
    assert "user settings turn telemetry off for every project" in capsys.readouterr().out


# --- sbx -------------------------------------------------------------------------------------

DENY_LISTING = "\n".join(f"deny  network  {host}" for host in sbx.TELEMETRY_HOSTS)


@pytest.fixture
def installed(sbx_cli):
    sbx_cli.path = "/opt/bin/sbx"
    return sbx_cli


def test_deny_and_remove_commands_cover_each_telemetry_host():
    assert [c[-1] for c in sbx.deny_commands()] == list(sbx.TELEMETRY_HOSTS)
    assert all(c[:4] == ["sbx", "policy", "deny", "network"] for c in sbx.deny_commands())
    assert all(c[-2:] == ["--sandbox", "work"] for c in sbx.deny_commands("work"))
    removes = sbx.remove_commands()
    assert all(c[:5] == ["sbx", "policy", "rm", "network", "--resource"] for c in removes)


def test_setup_dry_run_changes_nothing(tmp_path, sbx_cli, capsys):
    argv = ["agent-guard", "sbx", "setup", "--dry-run", "--project", str(tmp_path)]
    assert cli.main(argv) == ExitCode.OK
    out = capsys.readouterr().out
    for host in sbx.TELEMETRY_HOSTS:
        assert f"sbx policy deny network {host}" in out
    assert not (tmp_path / ".claude").exists()
    assert sbx_cli.calls == []


def test_setup_writes_project_opt_outs_and_adds_the_rules(tmp_path, installed, capsys):
    argv = ["agent-guard", "sbx", "setup", "--sandbox", "work", "--project", str(tmp_path)]
    assert cli.main(argv) == ExitCode.OK
    assert _read(tmp_path / ".claude" / "settings.json")["env"][ALL_OFF] == "1"
    assert installed.calls == [
        ["/opt/bin/sbx", "policy", "deny", "network", host, "--sandbox", "work"]
        for host in sbx.TELEMETRY_HOSTS
    ]
    assert "veil agent-guard sbx run" in capsys.readouterr().out


def test_setup_without_sbx_writes_nothing(tmp_path, sbx_cli):
    with pytest.raises(VeilError) as info:
        sbx.setup(tmp_path)
    assert info.value.exit_code == ExitCode.USAGE
    assert not (tmp_path / ".claude").exists()


def test_setup_refuses_a_project_with_the_guard_hooks(tmp_path, installed):
    install_mod.install_settings(tmp_path)
    with pytest.raises(VeilError, match="agent-guard uninstall"):
        sbx.setup(tmp_path)
    assert installed.calls == []


def test_setup_reports_a_rule_sbx_refused(tmp_path, installed, capsys):
    installed.returncode = 1
    installed.stderr = "governance is enabled; local rules are inactive\n"
    assert sbx.setup(tmp_path) == ExitCode.FINDINGS
    err = capsys.readouterr().err
    assert "governance is enabled" in err
    assert "admin" in err


def test_check_is_clean_after_setup(tmp_path, installed, capsys):
    sbx.setup(tmp_path)
    installed.outputs[("policy", "ls")] = DENY_LISTING
    capsys.readouterr()
    assert cli.main(["agent-guard", "sbx", "check", "--project", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "usage metrics blocked" in out
    assert "no attempt to reach a telemetry host" in out


def test_check_reports_blocked_attempts_from_the_log(tmp_path, installed, capsys):
    sbx.setup(tmp_path)
    installed.outputs[("policy", "ls")] = DENY_LISTING
    host = next(iter(sbx.TELEMETRY_HOSTS))
    installed.outputs[("policy", "log")] = f"BLOCKED  {host}:443  <deny rule>"
    capsys.readouterr()
    assert sbx.check(tmp_path) == ExitCode.OK
    assert f"tried to reach {host}; blocked" in capsys.readouterr().out


def test_check_warns_about_missing_rules_and_unblocked_attempts(tmp_path, installed, capsys):
    telemetry.off_in_project(tmp_path)
    host = next(iter(sbx.TELEMETRY_HOSTS))
    installed.outputs[("policy", "log")] = f"ALLOWED  {host}:443"
    capsys.readouterr()
    assert sbx.check(tmp_path) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "no deny rule for" in out
    assert "with no deny rule" in out


def test_check_without_sbx_still_reports_the_project(tmp_path, sbx_cli, capsys):
    install_mod.install_settings(tmp_path)
    capsys.readouterr()
    assert sbx.check(tmp_path) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "agent-guard hooks are installed" in out
    assert "not installed" in out


def test_run_starts_claude_in_a_sandbox_with_extra_args(tmp_path, installed, capsys):
    sbx.setup(tmp_path)
    installed.outputs[("policy", "ls")] = DENY_LISTING
    installed.session_status = 0
    argv = ["agent-guard", "sbx", "run", "--project", str(tmp_path), "--", "--model", "opus"]
    assert cli.main(argv) == ExitCode.OK
    assert installed.interactive == [
        ["/opt/bin/sbx", "run", "claude", str(tmp_path.resolve()), "--", "--model", "opus"]
    ]
    assert "veil agent-guard review" in capsys.readouterr().out


def test_run_refuses_before_setup(tmp_path, installed):
    with pytest.raises(VeilError, match="sbx setup"):
        sbx.run(tmp_path, [])
    assert installed.interactive == []


def test_run_refuses_when_the_rules_are_missing(tmp_path, installed):
    telemetry.off_in_project(tmp_path)
    with pytest.raises(VeilError, match="deny rules are missing"):
        sbx.run(tmp_path, [])
    assert installed.interactive == []


def test_remove_takes_the_rules_out(installed, capsys):
    assert cli.main(["agent-guard", "sbx", "remove", "--sandbox", "work"]) == ExitCode.OK
    assert installed.calls == [
        ["/opt/bin/sbx", "policy", "rm", "network", "--resource", host, "--sandbox", "work"]
        for host in sbx.TELEMETRY_HOSTS
    ]
    assert "telemetry on --project" in capsys.readouterr().out


def test_bare_group_commands_print_help(capsys):
    with pytest.raises(SystemExit):
        cli.main(["agent-guard", "sbx"])
    with pytest.raises(SystemExit):
        cli.main(["agent-guard", "telemetry"])

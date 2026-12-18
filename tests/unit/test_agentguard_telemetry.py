"""`veil agent-guard telemetry off | on | status` and the doctor's reading of the opt-outs."""

import json

import pytest

from veil import cli
from veil.agentguard import doctor, telemetry
from veil.agentguard import install as install_mod
from veil.errors import UnsafeEnvironment, VeilError
from veil.exitcodes import ExitCode

ALL_OFF = doctor.ALL_TRAFFIC_OFF


@pytest.fixture
def claude_home(monkeypatch, tmp_path):
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# --- the template ----------------------------------------------------------------------------


def test_template_leaves_auto_update_alone():
    env = install_mod.load_template()["env"]
    assert ALL_OFF not in env
    assert all(env[name] == "1" for name in doctor.OPT_OUTS)


def test_env_only_template_has_nothing_but_env():
    assert set(install_mod.load_template(env_only=True)) == {"env"}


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
    assert ALL_OFF not in after["env"]
    assert "hooks" not in after
    assert "permissions" not in after
    assert (claude_home / telemetry.USER_MANIFEST_NAME).is_file()

    assert cli.main(["agent-guard", "telemetry", "on"]) == ExitCode.OK
    assert _read(user_settings) == before
    assert not (claude_home / telemetry.USER_MANIFEST_NAME).exists()


def test_telemetry_off_creates_a_private_user_dir_when_missing(claude_home):
    cli.main(["agent-guard", "telemetry", "off"])
    assert _read(claude_home / "settings.json")["env"]["DISABLE_TELEMETRY"] == "1"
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
    assert settings["env"]["DISABLE_ERROR_REPORTING"] == "1"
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
    assert "every project          off " in out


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


def test_bare_telemetry_prints_help():
    with pytest.raises(SystemExit):
        cli.main(["agent-guard", "telemetry"])

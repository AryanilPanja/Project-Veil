"""`veil agent-guard telemetry off | on | status`: Claude Code's telemetry opt-outs.

`off` writes the opt-outs into Claude Code's user settings (every project) or, with a project
directory, into that project's `.claude/settings.json`. Each write is recorded in a manifest
next to the settings file, so `on` takes back exactly what `off` added and puts back values
it replaced. `status` shows each settings layer and what Claude Code will send.
"""

import json
import stat
from copy import deepcopy
from pathlib import Path
from typing import Any

from veil import fsutil, ui
from veil.agentguard import doctor
from veil.agentguard.install import (
    ALL_TRAFFIC_OFF,
    MANIFEST_NAME,
    _deep_merge,
    _merge_plans,
    _plan_changes,
    _read_existing_settings,
    _read_manifest,
    _release_switch,
    _revert_manifest,
    _write_settings,
    install_settings,
    load_template,
    say_update_tradeoff,
)
from veil.errors import StorageError, UnsafeEnvironment
from veil.exitcodes import ExitCode

USER_MANIFEST_NAME = "veil-agent-guard.installed.json"


def _user_dir_ready(user_dir: Path) -> None:
    """Use an existing user settings directory as it is; create a missing one private."""
    try:
        info = user_dir.lstat()
    except FileNotFoundError:
        fsutil.ensure_private_dir(user_dir, "the Claude user settings directory")
        return
    except OSError as exc:
        raise StorageError("cannot inspect the Claude user settings directory") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise UnsafeEnvironment("the Claude user settings directory is not a plain directory")


def _write_manifest(path: Path, plan: dict[str, Any]) -> None:
    fsutil.atomic_write(
        path,
        (json.dumps({"version": 1, **plan}, indent=2) + "\n").encode("utf-8"),
        what="the agent-guard install manifest",
    )


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise StorageError("cannot remove the agent-guard install manifest") from exc


def off_everywhere(*, keep_updates: bool = False) -> int:
    """Write the opt-outs into the user settings, so every project is covered."""
    user_dir = doctor.user_config_dir()
    _user_dir_ready(user_dir)
    settings_path = user_dir / "settings.json"
    existing = _read_existing_settings(settings_path)
    template = load_template(keep_updates=keep_updates, env_only=True)
    manifest_path = user_dir / USER_MANIFEST_NAME
    plan = _merge_plans(_read_manifest(manifest_path) or {}, _plan_changes(existing, template))
    merged = _deep_merge(existing, template)
    if keep_updates:
        _release_switch(merged, plan)
    if merged != existing:
        _write_settings(settings_path, merged)
    _write_manifest(manifest_path, plan)
    ui.out(f"veil agent-guard: telemetry turned off for every project ({settings_path})")
    say_update_tradeoff(keep_updates)
    return int(ExitCode.OK)


def on_everywhere() -> int:
    """Undo `off_everywhere`: put the user settings' env back as the manifest recorded."""
    user_dir = doctor.user_config_dir()
    settings_path = user_dir / "settings.json"
    manifest_path = user_dir / USER_MANIFEST_NAME
    manifest = _read_manifest(manifest_path)
    if manifest is None:
        ui.out("veil agent-guard: veil did not change the user settings; nothing to undo")
        return int(ExitCode.OK)
    if settings_path.exists() or settings_path.is_symlink():
        existing = _read_existing_settings(settings_path)
        original = deepcopy(existing)
        _revert_manifest(existing, manifest)
        if existing != original:
            _write_settings(settings_path, existing)
    _remove(manifest_path)
    ui.out("veil agent-guard: user settings put back as they were before `telemetry off`")
    return int(ExitCode.OK)


def off_in_project(project_dir: Path, *, keep_updates: bool = False) -> int:
    """Write the opt-outs into one project's settings (no hooks or permissions)."""
    return install_settings(project_dir, env_only=True, keep_updates=keep_updates)


def _is_env_path(path: object) -> bool:
    return isinstance(path, list) and bool(path) and path[0] == "env"


def on_in_project(project_dir: Path) -> int:
    """Take back the env entries veil recorded for this project; leave the guard's rules."""
    settings_path = project_dir / ".claude" / "settings.json"
    manifest_path = settings_path.parent / MANIFEST_NAME
    manifest = _read_manifest(manifest_path)
    if manifest is None:
        ui.out("veil agent-guard: veil did not change this project's settings; nothing to undo")
        return int(ExitCode.OK)
    env_part = {
        "keys": [e for e in manifest.get("keys", []) if _is_env_path(e.get("path"))],
        "dicts": [p for p in manifest.get("dicts", []) if _is_env_path(p)],
    }
    rest = {
        "lists": manifest.get("lists", []),
        "keys": [e for e in manifest.get("keys", []) if not _is_env_path(e.get("path"))],
        "dicts": [p for p in manifest.get("dicts", []) if not _is_env_path(p)],
    }
    if settings_path.exists() or settings_path.is_symlink():
        existing = _read_existing_settings(settings_path)
        original = deepcopy(existing)
        _revert_manifest(existing, env_part)
        if existing != original:
            _write_settings(settings_path, existing)
    if any(rest.values()) or manifest.get("notice"):
        _write_manifest(manifest_path, {**rest, "notice": bool(manifest.get("notice"))})
    else:
        _remove(manifest_path)
    ui.out("veil agent-guard: this project's telemetry settings put back as they were")
    return int(ExitCode.OK)


def _describe(env: dict[str, str]) -> str:
    if env.get(ALL_TRAFFIC_OFF, "").strip():
        return "off (all non-essential traffic, updates included)"
    off = [what for name, what in doctor.OPT_OUTS.items() if doctor._truthy(env.get(name))]
    if not off:
        return "not set"
    if len(off) == len(doctor.OPT_OUTS):
        return "off (updates still on)"
    return f"partly off ({len(off)} of {len(doctor.OPT_OUTS)})"


def _env_of(settings: dict[str, Any]) -> dict[str, str]:
    return doctor.effective_env([settings], {})


def status(project_dir: Path, environ: dict[str, str]) -> int:
    """Each settings layer, then what Claude Code will do; exit 1 if anything is still sent."""
    user_path = doctor.user_config_dir() / "settings.json"
    project_path = project_dir / ".claude" / "settings.json"
    local_path = project_dir / ".claude" / "settings.local.json"
    paths = (user_path, project_path, local_path)
    layers = [doctor.read_settings(path) for path in paths]
    labels = ("every project", "this project", "this project (local)")
    ui.out(f"Claude Code telemetry for {project_dir.resolve()}")
    for label, path, layer in zip(labels, paths, layers, strict=True):
        ui.out(f"  {label:<22} {_describe(_env_of(layer)):<50} {path}")
    shell = {k: v for k, v in environ.items() if k in doctor.OPT_OUTS or k == ALL_TRAFFIC_OFF}
    ui.out(f"  {'your shell':<22} {_describe(shell)}")
    checks = doctor.telemetry_checks(doctor.effective_env(layers, environ))
    ui.out("What Claude Code does here:")
    for check in checks:
        ui.out(f"  {check.level:<4}  {check.message}")
    if any(c.level == "warn" for c in checks):
        ui.out("Fix: veil agent-guard telemetry off   (or --project DIR for one project)")
        return int(ExitCode.FINDINGS)
    return int(ExitCode.OK)

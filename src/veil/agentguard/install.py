"""`veil agent-guard install`: merge Claude Code guard settings and hooks safely."""

import contextlib
import json
import shlex
import stat
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

from veil import fsutil, ui
from veil.agentguard.config import AGENT_NOTICE
from veil.errors import StorageError, UnsafeEnvironment, VeilError
from veil.exitcodes import ExitCode

_TEMPLATE_PATH = Path(__file__).with_name("claude-settings.json")
_MAX_SETTINGS_BYTES = 1_048_576
_VEIL_HOOK_PREFIX = "veil agent-guard hook "  # written by older installs; still recognised
_HOOK_MARK = " -m veil agent-guard hook "  # also matches the isolated form `-I -m veil ...`
MANIFEST_NAME = "agent-guard.installed.json"
# Turns off telemetry, error reports and /feedback, and also auto-update, plugin auto-update,
# release notes and feature flags (Remote Control needs those). `--keep-updates` leaves it out.
ALL_TRAFFIC_OFF = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"


def _hook(event: str, python: str | None = None) -> str:
    """This interpreter by absolute path, so the hook works when `veil` is not on PATH, in
    isolated mode (`-I`): without it `-m` puts the project directory first on `sys.path`, and
    code the agent writes at `./veil/__main__.py` would run outside the sandbox. A hook that
    can't start exits 127, which Claude Code treats as "allow"; `|| exit 2` turns any such
    failure of the pre-tool hook into a block."""
    command = f"{shlex.quote(python or sys.executable)} -I{_HOOK_MARK}{event}"
    return f"{command} || exit 2" if event.startswith("pre") else command


_NOTICE_BEGIN = "<!-- veil:begin -->"
_NOTICE_END = "<!-- veil:end -->"
_NOTICE_FILES = ("CLAUDE.md", "AGENTS.md")
_NEW_DOC_MODE = 0o644


def load_template(*, keep_updates: bool = False, env_only: bool = False) -> dict[str, Any]:
    """Load the packaged claude-settings.json template.

    `keep_updates` drops the all-traffic switch so Claude Code still updates itself;
    `env_only` keeps just the `env` block (the telemetry opt-outs)."""
    template = json.loads(_TEMPLATE_PATH.read_text(encoding="utf-8"))
    if keep_updates:
        template.get("env", {}).pop(ALL_TRAFFIC_OFF, None)
    if env_only:
        template = {"env": template.get("env", {})}
    return template


def build_hooks(*, warn: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Build the Claude Code hooks block for SessionStart, PreToolUse, PostToolUse, and Stop."""
    pre_cmd = _hook("pre --warn" if warn else "pre")
    return {
        "SessionStart": [
            {
                "hooks": [{"type": "command", "command": _hook("session-start")}],
            }
        ],
        "PreToolUse": [
            {
                "matcher": ".*",
                "hooks": [{"type": "command", "command": pre_cmd}],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "",
                "hooks": [{"type": "command", "command": _hook("post")}],
            }
        ],
        "Stop": [
            {
                # test_command (up to 600 s) plus the second-model review (up to 1200 s).
                "hooks": [{"type": "command", "command": _hook("stop"), "timeout": 1900}],
            }
        ],
    }


def _union_lists(existing: list[Any], incoming: list[Any]) -> list[Any]:
    result = list(existing)
    for item in incoming:
        if item not in result:
            result.append(deepcopy(item))
    return result


def is_veil_hook_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    inner = entry.get("hooks")
    if not isinstance(inner, list):
        return False
    return any(
        isinstance(h, dict)
        and isinstance(h.get("command"), str)
        and (h["command"].startswith(_VEIL_HOOK_PREFIX) or _HOOK_MARK in h["command"])
        for h in inner
    )


def _merge_hooks(
    existing_hooks: dict[str, Any], desired_hooks: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    merged = deepcopy(existing_hooks)
    for event, entries in desired_hooks.items():
        current = merged.get(event)
        if not isinstance(current, list):
            merged[event] = deepcopy(entries)
            continue
        kept = [item for item in current if not is_veil_hook_entry(item)]
        for entry in entries:
            if entry not in kept:
                kept.append(deepcopy(entry))
        merged[event] = kept
    return merged


def _deep_merge(existing: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(existing)
    for key, tmpl_val in template.items():
        if key not in merged:
            merged[key] = deepcopy(tmpl_val)
            continue
        cur_val = merged[key]
        if isinstance(cur_val, dict) and isinstance(tmpl_val, dict):
            merged[key] = _deep_merge(cur_val, tmpl_val)
        elif isinstance(cur_val, list) and isinstance(tmpl_val, list):
            merged[key] = _union_lists(cur_val, tmpl_val)
        else:
            merged[key] = deepcopy(tmpl_val)
    return merged


def merge_settings(
    existing: dict[str, Any], template: dict[str, Any], *, warn: bool = False, hooks: bool = True
) -> dict[str, Any]:
    """Merge `template` and agent-guard hooks into `existing`, keeping existing keys & arrays."""
    merged = _deep_merge(existing, template)
    if not hooks:
        return merged
    existing_hooks = merged.get("hooks")
    if not isinstance(existing_hooks, dict):
        existing_hooks = {}
    merged["hooks"] = _merge_hooks(existing_hooks, build_hooks(warn=warn))
    return merged


_Path = tuple[str, ...]


def _plan_changes(
    existing: dict[str, Any],
    template: dict[str, Any],
    path: _Path = (),
) -> dict[str, list[Any]]:
    """What merging `template` into `existing` adds or overwrites, as manifest records."""
    plan: dict[str, list[Any]] = {"lists": [], "keys": [], "dicts": []}
    for key, tmpl_val in template.items():
        here = (*path, key)
        if key not in existing:
            if isinstance(tmpl_val, dict):
                plan["dicts"].append(list(here))
                sub = _plan_changes({}, tmpl_val, here)
                for kind in plan:
                    plan[kind].extend(sub[kind])
            elif isinstance(tmpl_val, list):
                plan["lists"].append(
                    {"path": list(here), "items": deepcopy(tmpl_val), "created": True}
                )
            else:
                plan["keys"].append({"path": list(here), "had": False})
            continue
        cur_val = existing[key]
        if isinstance(cur_val, dict) and isinstance(tmpl_val, dict):
            sub = _plan_changes(cur_val, tmpl_val, here)
            for kind in plan:
                plan[kind].extend(sub[kind])
        elif isinstance(cur_val, list) and isinstance(tmpl_val, list):
            added = [item for item in tmpl_val if item not in cur_val]
            if added:
                plan["lists"].append(
                    {"path": list(here), "items": deepcopy(added), "created": False}
                )
        elif cur_val != tmpl_val:
            plan["keys"].append({"path": list(here), "had": True, "previous": deepcopy(cur_val)})
    return plan


def _merge_plans(old: dict[str, Any], new: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """Fold a new install's plan into the manifest of earlier installs (re-install adds nothing
    new, and must not forget what the first install added or overwrote)."""
    merged: dict[str, list[Any]] = {
        "lists": deepcopy(old.get("lists", [])),
        "keys": deepcopy(old.get("keys", [])),
        "dicts": deepcopy(old.get("dicts", [])),
    }
    for entry in new["lists"]:
        match = next((e for e in merged["lists"] if e.get("path") == entry["path"]), None)
        if match is None:
            merged["lists"].append(entry)
        else:
            match["items"] = _union_lists(match.get("items", []), entry["items"])
    for entry in new["keys"]:
        if not any(e.get("path") == entry["path"] for e in merged["keys"]):
            merged["keys"].append(entry)
    for entry in new["dicts"]:
        if entry not in merged["dicts"]:
            merged["dicts"].append(entry)
    return merged


def _read_manifest(manifest_path: Path) -> dict[str, Any] | None:
    try:
        info = manifest_path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError("cannot inspect the agent-guard install manifest") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_SETTINGS_BYTES:
        raise UnsafeEnvironment("the agent-guard install manifest is not a regular small file")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise VeilError(
            f".claude/{MANIFEST_NAME} is not valid JSON", exit_code=ExitCode.USAGE
        ) from None
    return data if isinstance(data, dict) else None


def _get_parent(root: dict[str, Any], path: list[str]) -> dict[str, Any] | None:
    node: Any = root
    for part in path[:-1]:
        node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            return None
    return node


def _revert_manifest(settings: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Undo exactly what install recorded: added list items, added keys, overwritten values."""
    for entry in manifest.get("lists", []):
        path = entry.get("path")
        if not isinstance(path, list) or not path:
            continue
        parent = _get_parent(settings, path)
        current = parent.get(path[-1]) if parent is not None else None
        if not isinstance(current, list):
            continue
        items = entry.get("items", [])
        current[:] = [item for item in current if item not in items]
        if not current and entry.get("created") and parent is not None:
            del parent[path[-1]]
    for entry in manifest.get("keys", []):
        path = entry.get("path")
        if not isinstance(path, list) or not path:
            continue
        parent = _get_parent(settings, path)
        if parent is None or path[-1] not in parent:
            continue
        if entry.get("had"):
            parent[path[-1]] = deepcopy(entry.get("previous"))
        else:
            del parent[path[-1]]
    for path in sorted(manifest.get("dicts", []), key=len, reverse=True):
        if not isinstance(path, list) or not path:
            continue
        parent = _get_parent(settings, path)
        if parent is not None and parent.get(path[-1]) == {}:
            del parent[path[-1]]


def _read_existing_settings(settings_path: Path) -> dict[str, Any]:
    try:
        info = settings_path.lstat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise StorageError("cannot inspect existing .claude/settings.json") from exc
    if settings_path.is_symlink():
        raise UnsafeEnvironment(".claude/settings.json is a symbolic link; refusing to use it")
    if info.st_size > _MAX_SETTINGS_BYTES:
        raise StorageError("existing .claude/settings.json is too large")
    try:
        raw = settings_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise StorageError("cannot read existing .claude/settings.json") from exc
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise VeilError(
            "existing .claude/settings.json is not valid JSON", exit_code=ExitCode.USAGE
        ) from None
    if not isinstance(parsed, dict):
        raise VeilError(
            "existing .claude/settings.json must contain a JSON object", exit_code=ExitCode.USAGE
        )
    return parsed


def _read_doc_file(doc_path: Path, name: str) -> str | None:
    try:
        info = doc_path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError(f"cannot inspect {name}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise UnsafeEnvironment(f"{name} is not a regular file; refusing to modify it")
    if info.st_size > _MAX_SETTINGS_BYTES:
        raise StorageError(f"{name} is too large")
    try:
        return doc_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise StorageError(f"cannot read {name}") from exc


def _upsert_notice_text(existing: str) -> str:
    block = f"{_NOTICE_BEGIN}\n{AGENT_NOTICE}\n{_NOTICE_END}"
    begin_idx = existing.find(_NOTICE_BEGIN)
    if begin_idx != -1:
        end_idx = existing.find(_NOTICE_END, begin_idx + len(_NOTICE_BEGIN))
        if end_idx != -1:
            return existing[:begin_idx] + block + existing[end_idx + len(_NOTICE_END) :]
    if not existing.strip():
        return f"{block}\n"
    return f"{existing.rstrip('\n')}\n\n{block}\n"


def _remove_notice_text(existing: str) -> str | None:
    begin_idx = existing.find(_NOTICE_BEGIN)
    if begin_idx == -1:
        return None
    end_idx = existing.find(_NOTICE_END, begin_idx + len(_NOTICE_BEGIN))
    if end_idx == -1:
        return None
    before = existing[:begin_idx]
    after = existing[end_idx + len(_NOTICE_END) :]
    if not before.strip() and not after.strip():
        return ""
    if not after.strip():
        return f"{before.rstrip('\n')}\n"
    if not before.strip():
        return after.lstrip("\n")
    return f"{before.rstrip('\n')}\n\n{after.lstrip('\n')}"


def _upsert_notice_blocks(project_dir: Path) -> None:
    for name in _NOTICE_FILES:
        doc_path = project_dir / name
        existing = _read_doc_file(doc_path, name)
        mode = _NEW_DOC_MODE
        if existing is not None:
            mode = stat.S_IMODE(doc_path.lstat().st_mode)
        updated = _upsert_notice_text(existing or "")
        fsutil.atomic_write(doc_path, updated.encode("utf-8"), what=f"the {name} file")
        # atomic_write leaves 0600; these are shared project docs, so keep their own mode.
        try:
            doc_path.chmod(mode)
        except OSError as exc:
            raise StorageError(f"cannot set the mode of {name}") from exc


def _remove_notice_blocks(project_dir: Path) -> None:
    for name in _NOTICE_FILES:
        doc_path = project_dir / name
        existing = _read_doc_file(doc_path, name)
        if existing is None:
            continue
        updated = _remove_notice_text(existing)
        if updated is None:
            continue
        if updated == "":
            try:
                doc_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise StorageError(f"cannot remove empty {name}") from exc
        else:
            mode = stat.S_IMODE(doc_path.lstat().st_mode)
            fsutil.atomic_write(doc_path, updated.encode("utf-8"), what=f"the {name} file")
            with contextlib.suppress(OSError):
                doc_path.chmod(mode)


def _check_veil_import(project_dir: Path, allow_editable: bool) -> None:
    """The hooks run outside the sandbox with this interpreter. Refuse to record one whose veil is
    code the agent can edit, unless the owner says so."""
    from veil.agentguard.doctor import current_veil_problems

    problems = current_veil_problems(project_dir)
    if not problems:
        return
    what = " and ".join(problems)
    if not allow_editable:
        raise VeilError(
            f"veil {what}: the hooks run outside the sandbox, so code the agent can edit "
            "would run with your full access. Install from a separate non-editable "
            "environment (`uv tool install project-veil`), or pass --allow-editable to "
            "install anyway",
            exit_code=ExitCode.USAGE,
        )
    ui.err(
        f"WARNING: veil {what}. The hooks run outside the sandbox, so the agent can change "
        "what they execute. Installed anyway because of --allow-editable."
    )


def install_settings(
    project_dir: Path,
    *,
    warn: bool = False,
    print_only: bool = False,
    notice: bool = False,
    allow_editable: bool = False,
    keep_updates: bool = False,
    env_only: bool = False,
) -> int:
    """Merge guard settings and hooks into `project_dir`'s `.claude/settings.json`.

    What was added is recorded in `.claude/agent-guard.installed.json`, so `uninstall` removes
    exactly that. The `CLAUDE.md` / `AGENTS.md` notice is written only with `notice=True`:
    those files are usually tracked, and the SessionStart hook gives the agent the same text.

    `env_only` writes only the telemetry opt-outs (no hooks, permissions or sandbox): what
    `veil agent-guard telemetry off --project` and `sbx setup` use.
    """
    if not print_only and not env_only:
        _check_veil_import(project_dir, allow_editable)
    settings_path = project_dir / ".claude" / "settings.json"
    manifest_path = settings_path.parent / MANIFEST_NAME
    existing = _read_existing_settings(settings_path)
    template = load_template(keep_updates=keep_updates, env_only=env_only)
    merged = merge_settings(existing, template, warn=warn, hooks=not env_only)
    rendered = json.dumps(merged, indent=2) + "\n"
    if print_only:
        ui.write(rendered)
        return int(ExitCode.OK)

    claude_dir = settings_path.parent
    fsutil.ensure_private_dir(claude_dir, "the .claude directory")
    old_manifest = _read_manifest(manifest_path) or {}
    plan = _merge_plans(old_manifest, _plan_changes(existing, template))
    if keep_updates:
        _release_switch(merged, plan)
        rendered = json.dumps(merged, indent=2) + "\n"
    manifest = {"version": 1, **plan, "notice": notice or bool(old_manifest.get("notice"))}
    fsutil.atomic_write(
        settings_path,
        rendered.encode("utf-8"),
        what="the Claude settings file",
        backup=True,
    )
    fsutil.atomic_write(
        manifest_path,
        (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        what="the agent-guard install manifest",
    )
    if notice:
        _upsert_notice_blocks(project_dir)
    if env_only:
        ui.out("veil agent-guard: telemetry turned off in .claude/settings.json (no hooks)")
    else:
        mode = "warn" if warn else "block"
        ui.out(f"veil agent-guard: installed into .claude/settings.json ({mode} mode)")
    say_update_tradeoff(keep_updates)
    if not notice and not env_only:
        ui.out("veil agent-guard: CLAUDE.md and AGENTS.md left alone (add --notice to write them)")
    return int(ExitCode.OK)


def say_update_tradeoff(keep_updates: bool) -> None:
    if keep_updates:
        ui.out(f"veil agent-guard: {ALL_TRAFFIC_OFF} left out, so Claude Code still updates itself")
    else:
        ui.out(
            "veil agent-guard: this also stops Claude Code's auto-update and Remote Control; "
            "run `claude update` yourself, or repeat with --keep-updates"
        )


def _release_switch(settings: dict[str, Any], plan: dict[str, list[Any]]) -> None:
    """`--keep-updates` after an install that added the all-traffic switch: take it back out
    (or restore the value it replaced) and forget it in the manifest."""
    path = ["env", ALL_TRAFFIC_OFF]
    entry = next((e for e in plan["keys"] if e.get("path") == path), None)
    if entry is None:
        return
    _revert_manifest(settings, {"keys": [entry]})
    plan["keys"].remove(entry)


def _write_settings(path: Path, settings: dict[str, Any]) -> None:
    fsutil.atomic_write(
        path,
        (json.dumps(settings, indent=2) + "\n").encode("utf-8"),
        what="the Claude settings file",
        backup=True,
    )


def uninstall_settings(project_dir: Path) -> int:
    """Undo `install`: the hooks, and the permissions, sandbox and env the manifest recorded."""
    settings_path = project_dir / ".claude" / "settings.json"
    manifest_path = settings_path.parent / MANIFEST_NAME
    manifest = _read_manifest(manifest_path)
    if settings_path.exists() or settings_path.is_symlink():
        existing = _read_existing_settings(settings_path)
        original = deepcopy(existing)
        hooks = existing.get("hooks")
        if isinstance(hooks, dict):
            for event in list(hooks.keys()):
                entries = hooks[event]
                if not isinstance(entries, list):
                    continue
                kept = [entry for entry in entries if not is_veil_hook_entry(entry)]
                if kept:
                    hooks[event] = kept
                else:
                    del hooks[event]
            if not hooks:
                del existing["hooks"]
        if manifest is not None:
            _revert_manifest(existing, manifest)
        if existing != original:
            rendered = json.dumps(existing, indent=2) + "\n"
            fsutil.atomic_write(
                settings_path,
                rendered.encode("utf-8"),
                what="the Claude settings file",
                backup=True,
            )
    if manifest is not None:
        try:
            manifest_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StorageError("cannot remove the agent-guard install manifest") from exc
    _remove_notice_blocks(project_dir)
    if manifest is None:
        ui.out(
            "veil agent-guard: removed hooks and notice blocks; no install manifest found, "
            "so permissions, sandbox and env entries were left in place"
        )
    else:
        ui.out("veil agent-guard: uninstalled hooks, recorded settings and notice blocks")
    return int(ExitCode.OK)

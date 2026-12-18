"""`veil agent-guard sbx setup | check | run | remove`: Claude Code in Docker Sandboxes.

A Docker sandbox runs Claude Code in a microVM that mounts only the project, so veil's key and
persona on the host are out of the agent's reach. Its outbound traffic goes through a
deny-by-default proxy; deny rules for Claude Code's telemetry hosts make the block explicit
under every preset (a deny rule wins over any allow rule).

- `setup`: telemetry opt-outs in the project's settings (the sandbox doesn't read ~/.claude)
  and the deny rules in sbx.
- `check`: the project's settings, the rules, and whether the policy log shows Claude Code
  trying to reach a telemetry host.
- `run`: the same checks, then `sbx run claude <project>`.
- `remove`: the deny rules again.
"""

import json
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from veil import ui
from veil.errors import VeilError
from veil.exitcodes import ExitCode

# code.claude.com/docs/en/network-config, checked 2026-12-18.
TELEMETRY_HOSTS = {
    "http-intake.logs.us5.datadoghq.com": "usage metrics",
    "browser-intake-us5-datadoghq.com": "error reports",
}
SBX_DOCS = "https://docs.docker.com/sandboxes/"
_SBX_TIMEOUT_S = 30
_MAX_SETTINGS_BYTES = 1_048_576


@dataclass(frozen=True)
class Problem:
    message: str
    fix: str


def deny_commands(sandbox: str | None = None) -> list[list[str]]:
    """One `sbx policy deny network HOST` per telemetry host, optionally for one sandbox."""
    scope = ["--sandbox", sandbox] if sandbox else []
    return [["sbx", "policy", "deny", "network", host, *scope] for host in TELEMETRY_HOSTS]


def remove_commands(sandbox: str | None = None) -> list[list[str]]:
    scope = ["--sandbox", sandbox] if sandbox else []
    return [["sbx", "policy", "rm", "network", "--resource", h, *scope] for h in TELEMETRY_HOSTS]


def _project_settings(project_dir: Path) -> dict[str, Any]:
    path = project_dir / ".claude" / "settings.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_SETTINGS_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def has_guard_hooks(settings: dict[str, Any]) -> bool:
    from veil.agentguard.install import is_veil_hook_entry

    hooks = settings.get("hooks")
    events = hooks.values() if isinstance(hooks, dict) else []
    return any(is_veil_hook_entry(e) for event in events if isinstance(event, list) for e in event)


def telemetry_off_in(settings: dict[str, Any]) -> bool:
    from veil.agentguard.doctor import OPT_OUTS, effective_env
    from veil.agentguard.install import ALL_TRAFFIC_OFF

    env = effective_env([settings], {})
    return bool(env.get(ALL_TRAFFIC_OFF, "").strip()) or all(env.get(n) == "1" for n in OPT_OUTS)


def project_problems(project_dir: Path) -> list[Problem]:
    """What stops this project from running cleanly in a sandbox."""
    settings = _project_settings(project_dir)
    problems: list[Problem] = []
    if has_guard_hooks(settings):
        problems.append(
            Problem(
                "the agent-guard hooks are installed here. They start your host's Python, "
                "which the sandbox doesn't have, so every tool call would be blocked",
                "veil agent-guard uninstall   (the sandbox keeps the agent away from veil)",
            )
        )
    if not telemetry_off_in(settings):
        problems.append(
            Problem(
                "telemetry is not turned off in this project's settings, and a sandbox "
                "doesn't read your ~/.claude",
                "veil agent-guard sbx setup",
            )
        )
    return problems


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - sbx by absolute path, fixed arguments, no shell
        argv, capture_output=True, text=True, timeout=_SBX_TIMEOUT_S, check=False
    )


def _run_interactive(argv: list[str]) -> int:
    """Hand the terminal to `sbx run` until Claude Code exits."""
    return subprocess.call(argv)  # noqa: S603 - sbx by absolute path, fixed arguments, no shell


def _find_sbx() -> str | None:
    return shutil.which("sbx")


def _sbx_path() -> str:
    sbx = _find_sbx()
    if sbx is None:
        raise VeilError(
            f"`sbx` (Docker Sandboxes) is not installed or not on PATH; see {SBX_DOCS}",
            exit_code=ExitCode.USAGE,
        )
    return sbx


def _show(argv: list[str]) -> str:
    return shlex.join(argv)


def _call(sbx: str, argv: list[str]) -> tuple[bool, str]:
    """Run one sbx command; (ok, output or the first error line)."""
    try:
        result = _run([sbx, *argv[1:]])
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        return False, f"exit {result.returncode}" + (f": {lines[0][:200]}" if lines else "")
    return True, result.stdout or ""


def _apply(sbx: str, commands: list[list[str]]) -> bool:
    ok_all = True
    for argv in commands:
        ok, detail = _call(sbx, argv)
        if ok:
            ui.out(f"  done  {_show(argv)}")
        else:
            ui.err(f"  FAILED  {_show(argv)} ({detail})")
            ok_all = False
    return ok_all


def setup(
    project_dir: Path,
    *,
    sandbox: str | None = None,
    keep_updates: bool = False,
    dry_run: bool = False,
) -> int:
    """Telemetry opt-outs in the project, then the deny rules in sbx."""
    from veil.agentguard import telemetry

    settings = _project_settings(project_dir)
    if has_guard_hooks(settings):
        raise VeilError(
            "this project has the agent-guard hooks, which can't run inside a sandbox (they "
            "start your host's Python). Run `veil agent-guard uninstall` first; the sandbox "
            "keeps the agent away from veil's files instead",
            exit_code=ExitCode.USAGE,
        )
    commands = deny_commands(sandbox)
    if dry_run:
        ui.out("Would do:")
        ui.out("  1. veil agent-guard telemetry off --project " + shlex.quote(str(project_dir)))
        ui.out("  2. block Claude Code's telemetry hosts in Docker Sandboxes:")
        for argv, what in zip(commands, TELEMETRY_HOSTS.values(), strict=True):
            ui.out(f"       {_show(argv)}   # {what}")
        return int(ExitCode.OK)
    sbx = _sbx_path()  # before writing anything
    ui.out("1. Telemetry off in this project's settings")
    telemetry.off_in_project(project_dir, keep_updates=keep_updates)
    ui.out("2. Blocking Claude Code's telemetry hosts in Docker Sandboxes")
    if not _apply(sbx, commands):
        ui.err(
            "Some rules were not added. If your organisation manages sandbox policy, local "
            "rules are inactive; ask its admin to deny the hosts above."
        )
        return int(ExitCode.FINDINGS)
    ui.out("Ready. Start Claude Code with: veil agent-guard sbx run")
    return int(ExitCode.OK)


def _rule_lines(sbx: str, sandbox: str | None) -> tuple[bool, str]:
    argv = ["sbx", "policy", "ls", *([sandbox] if sandbox else []), "--decision", "deny"]
    return _call(sbx, argv)


def _log_text(sbx: str, sandbox: str | None) -> tuple[bool, str]:
    return _call(sbx, ["sbx", "policy", "log", *([sandbox] if sandbox else [])])


def check(project_dir: Path, *, sandbox: str | None = None) -> int:
    """Report the project's settings, the deny rules and the policy log; 1 if anything is off."""
    lines: list[tuple[str, str]] = []
    for problem in project_problems(project_dir):
        lines.append(("warn", f"{problem.message}. Fix: {problem.fix}"))
    if not lines:
        lines.append(("ok", "project settings: telemetry off, no agent-guard hooks"))
    sbx = _find_sbx()
    if sbx is None:
        lines.append(("warn", f"`sbx` (Docker Sandboxes) is not installed; see {SBX_DOCS}"))
        return _report(lines)
    ok, rules = _rule_lines(sbx, sandbox)
    missing: list[str] = []
    if not ok:
        lines.append(("warn", f"could not list sbx rules ({rules})"))
    else:
        for host, what in TELEMETRY_HOSTS.items():
            if host in rules:
                lines.append(("ok", f"{what} blocked: deny rule for {host}"))
            else:
                missing.append(host)
                lines.append(
                    ("warn", f"no deny rule for {host} ({what}). Fix: veil agent-guard sbx setup")
                )
    ok, log = _log_text(sbx, sandbox)
    if ok:
        seen = [host for host in TELEMETRY_HOSTS if host in log]
        for host in seen:
            level, end = ("warn", "with no deny rule") if host in missing else ("ok", "blocked")
            lines.append((level, f"policy log: Claude Code tried to reach {host}; {end}"))
        if not seen:
            lines.append(("ok", "policy log: no attempt to reach a telemetry host"))
    else:
        lines.append(("info", f"could not read the policy log ({log})"))
    return _report(lines)


def _report(lines: list[tuple[str, str]]) -> int:
    for level, text in lines:
        ui.out(f"{level:<4}  {text}")
    warns = any(level == "warn" for level, _ in lines)
    return int(ExitCode.FINDINGS) if warns else int(ExitCode.OK)


def run(project_dir: Path, extra: list[str], *, sandbox: str | None = None) -> int:
    """Check, then start Claude Code in a sandbox on this project."""
    problems = project_problems(project_dir)
    if problems:
        raise VeilError(
            "not starting the sandbox: "
            + "; ".join(f"{p.message} (fix: {p.fix})" for p in problems),
            exit_code=ExitCode.USAGE,
        )
    sbx = _sbx_path()
    ok, rules = _rule_lines(sbx, sandbox)
    if ok and not all(host in rules for host in TELEMETRY_HOSTS):
        raise VeilError(
            "not starting the sandbox: the telemetry deny rules are missing "
            "(fix: veil agent-guard sbx setup)",
            exit_code=ExitCode.USAGE,
        )
    if not ok:
        ui.err(f"WARNING: could not list sbx rules ({rules}); starting anyway")
    argv = [sbx, "run", "claude", str(project_dir.resolve())]
    if extra:
        argv += ["--", *extra]
    ui.out(f"veil agent-guard: {_show(['sbx', *argv[1:]])}")
    status = _run_interactive(argv)
    ui.out("Session over. Review what the agent changed: veil agent-guard review")
    ui.out("What the sandbox reached: veil agent-guard sbx check")
    return status


def remove(*, sandbox: str | None = None, dry_run: bool = False) -> int:
    """Take the telemetry deny rules out of sbx again."""
    commands = remove_commands(sandbox)
    if dry_run:
        ui.out("Would run:")
        for argv in commands:
            ui.out(f"  {_show(argv)}")
        return int(ExitCode.OK)
    ok = _apply(_sbx_path(), commands)
    ui.out(
        "The project's telemetry settings stay; to undo them too: "
        "veil agent-guard telemetry on --project ."
    )
    return int(ExitCode.OK) if ok else int(ExitCode.FINDINGS)

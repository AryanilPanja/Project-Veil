# Contributing

> **Audience:** people contributing code, docs, tests or reviews to Project Veil.
> **Update when:** the setup, checks, review rules, privacy rules or licence terms change.
> **Last updated:** 2026-11-29

Thanks for helping. veil swaps personal details for a consistent fake persona before text reaches
an AI chat or coding agent, and translates the answers back. See
[OVERVIEW.md](docs/humans/OVERVIEW.md) for the plain-language explanation. The project is licensed
under **GNU GPL version 3** with an attribution term ([LICENSE](LICENSE),
[NOTICE](NOTICE)).

## Contents

1. [Welcome and picking a task](#1-welcome-and-picking-a-task)
2. [DCO: sign off every commit](#2-dco-sign-off-every-commit)
3. [Fork, branch, pull request](#3-fork-branch-pull-request)
4. [Development setup](#4-development-setup)
5. [Project layout](#5-project-layout)
6. [Running checks](#6-running-checks)
7. [Testing standards](#7-testing-standards)
8. [Code style](#8-code-style)
9. [Design invariants](#9-design-invariants)
10. [Privacy and security](#10-privacy-and-security)
11. [Dependency audit](#dependency-audit)
12. [Design changes and decisions](#12-design-changes-and-decisions)
13. [Licence](#13-licence)
14. [Getting help](#14-getting-help)
15. [Porting to macOS](#15-porting-to-macos)

## 1. Welcome and picking a task

Every task is a [GitHub issue](https://github.com/AryanilPanja/Project-Veil/issues); the public
summary is [ROADMAP.md](ROADMAP.md). Labels help you choose:

| Label | Meaning |
|---|---|
| `good first task` | Self-contained; a good place to start |
| `needs design` | Write down the approach and get agreement before coding |
| `v0.1`, `v0.2`, `macos`, `later` | Which milestone or track the task belongs to |

1. Read the issue and the relevant public docs.
2. **Comment on the issue to claim it before you start**, so two people don't build the same thing.
3. If the issue is labelled `needs design`, describe your approach first (see §12).
4. New contributor? Your first CI run waits for a maintainer's approval. That is automatic; just
   open the pull request and wait.

For a hands-on introduction, follow
[GETTING-STARTED.md](docs/humans/GETTING-STARTED.md).

## 2. DCO: sign off every commit

By contributing you agree that your contribution is licensed under the same terms (GPL-3.0 with
the NOTICE attribution term), and you certify the
[Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote the change, or
otherwise have the right to submit it under this licence. Show that by signing off **every**
commit:

```bash
git commit -s -m "..."     # adds a Signed-off-by line with your name and git author email
```

Set your git author email to the noreply address GitHub provides for your account, so your real
address never ends up in history. CI checks every commit in a pull request for the sign-off line.
Forgot one? `git rebase --signoff main`, then force-push your branch.

## 3. Fork, branch, pull request

1. Use GitHub's **Fork** button, then clone your fork.
2. Create a branch per task, named `<area>/<short-task>` (for example `macos/t1-ci`).
3. Commit with `-s` (§2), using your GitHub noreply address as the author email.
4. Open a pull request **into `main`** of this repository. One task per pull request; small pull
   requests get reviewed faster. Stacked pull requests only when a maintainer asked for them.
5. Keep the branch up to date with `main` (the branch ruleset requires it), and make sure CI is
   green. A maintainer reviews and merges; please don't push to `main` (it is protected).

## 4. Development setup

Requires [uv](https://docs.astral.sh/uv/); it installs Python 3.13 (pinned in `.python-version`)
and all dependencies from `uv.lock`.
veil is licensed under GPL-3.0-only with an attribution term (see [LICENSE](LICENSE) and
[NOTICE](NOTICE)).

## Sign off your commits (DCO)

By contributing you agree that your contribution is licensed under the same terms, and you
certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote
it, or have the right to submit it under this license. Sign off every commit:

```bash
uv sync                     # create the environment, exactly as locked
uv run veil --version
```

Runtime dependencies are listed in [pyproject.toml](pyproject.toml). For v0.1 clipboard work on
Linux you also need **KDE Plasma 6 on a Wayland session**, `wl-clipboard` (`wl-copy`/`wl-paste`),
`notify-send` (libnotify), a Secret Service keyring such as KDE Wallet, and a systemd user session
(the copy watcher runs there). The persona, encryption and CLI do not need KDE. Other desktops and
X11 are untested or unsupported for the clipboard features; the macOS port is a work in progress
(§15).

To try veil without your own persona, point a throwaway config folder at the synthetic fixture in
`tests/fixtures/`; see [OPERATIONS.md](docs/humans/OPERATIONS.md) and
[GETTING-STARTED.md](docs/humans/GETTING-STARTED.md).

## 5. Project layout

| Path | Purpose |
|---|---|
| `src/veil/cli.py`, `ui.py`, `errors.py`, `exitcodes.py` | The `veil` command; terminal output; value-free errors; exit codes |
| `src/veil/persona/`, `crypto/` | Persona schema, validation, encrypted store (age), key handling |
| `src/veil/text/`, `engine/` | Normalisation and variants; lexicon, matcher, reference translator, generated fakes |
| `src/veil/clip/` | Plain-text clipboard I/O, sanitize/restore, notifications, ask-before-send, copy watcher |
| `src/veil/killswitch.py`, `shortcuts.py` | veil ON/OFF and KDE hotkeys |
| `tests/` | Unit and property tests; synthetic persona and fakes for every desktop service |
| `.github/` | CI, issue templates, Dependabot |

More detail: [ARCHITECTURE.md](docs/humans/ARCHITECTURE.md).

## 6. Running checks

Run these before you push; CI runs the same lint and test commands on every pull request.

```bash
uv run pytest -q                                      # full suite (~2-3 minutes)
uv run pytest -q tests/unit/test_exitcodes.py::test_values_are_unique  # one test
HYPOTHESIS_PROFILE=ci uv run pytest -q                # 500 examples per property (slower)
uv run ruff check . && uv run ruff format --check .   # lint and format
VEIL_PERF_BUDGET_MS=1500 uv run pytest -q             # CI's shared-runner perf budget
uv run --with pytest-cov pytest --cov=veil --cov-branch  # coverage
```

The required CI check names are **`lint + tests (Python 3.13)`** and **`DCO sign-off`**; don't
rename them, because the branch ruleset requires those exact names (a macOS job is coming with the
macOS pull requests). `CI` also runs the stress Hypothesis profile on the engine tests.

## 7. Testing standards

Every change ships tests. Cover:

- the happy path;
- edge cases: Unicode and Indic scripts, NFD (decomposed text), empty values, boundaries;
- failure modes: fail closed, permissions, corrupt input, timeouts;
- a "no persona value in output" check wherever there is output — assertions should show field
  paths, codes and counts, never values;
- property tests (Hypothesis) for anything in `src/veil/engine/`; `engine/reference.py` is the
  slow oracle the matcher is compared against.

Tests use only the synthetic persona (`tests/fixtures/synthetic_jane.yaml`, Jane Doe → Alex Smith).
Autouse fixtures in `tests/conftest.py` isolate the real machine: a temporary XDG config/data/home,
no real desktop, clipboard, keyring or editor, plus fakes for notifications (`notifications`),
ask-before-send (`asker`), clipboard history (`clip_history`), systemd timers (`switch_timers`,
`switch_chooser`), KDE shortcuts (`shortcut_service`), the portal keyboard (`portal_keyboard`) and
the copy watcher (`copy_watcher`). A test that reaches the real clipboard, keyring or desktop
fails on purpose.

Hypothesis gotchas that have already cost someone time:

- draw a **fixed amount** of data in each example; a strategy that draws different amounts gives
  `FlakyStrategyDefinition`;
- don't nest `@given` helpers — use `st.data()` in the outer test;
- never delete or weaken an existing test to make a run pass. If a test looks wrong, say so in the
  pull request and explain why.

## 8. Code style

- Match the surrounding code. Comments are short; module docstrings say what a module is and cite
  the spec section or issue where useful.
- `ruff` is the single lint and format tool ([pyproject.toml](pyproject.toml)). Its T20 rule
  forbids `print`: **all terminal output goes through `src/veil/ui.py`**.
- Errors are value-free. Messages carry field paths, codes and counts — never persona values, and
  never a home directory path, which names a person. Raise the project's error types; they map to
  the global table in [exitcodes.py](src/veil/exitcodes.py). **Don't renumber existing exit codes.**
- Platform-specific code lives in small modules behind an interface (`keystore.SecretBackend`,
  `clip/io.py`, `killswitch.py`, `shortcuts.py`, `paths.py`, `hardening.py`) so another platform can
  swap it.
- Fail closed everywhere a real value could escape.
- Keep dependencies minimal, with platform markers for OS-only packages; explain any new runtime
  dependency in the pull request.

## 9. Design invariants

Don't break these:

- **Strict bijection** between real and fake forms, validated at load: no fake form may occur
  inside a real one, or the other way round.
- **Fail closed:** an error clears the clipboard or refuses the request; it never lets real text
  through. Errors never switch veil off — only a human can do that.
- Logs, errors and notifications contain only field paths, codes and counts, never values.
- For the planned v0.2 proxy (see [ROADMAP.md](ROADMAP.md)): never forward untranslated content;
  never modify `thinking` / `redacted_thinking` blocks or signatures; keep history append-only (a
  block once sent is re-sent byte-identical); pass unknown blocks, fields, headers and SSE events —
  including `ping` — through without dropping or reordering them.

## 10. Privacy and security

- **Never put real personal data** in code, tests, fixtures, docs, logs, issue text, screenshots or
  commit messages. Use the synthetic persona in examples. Your own persona file is git-ignored;
  [persona.example.yaml](persona.example.yaml) is the blank template.
- veil's output is value-free by design; keep it that way and check it in tests.
- **Reporting a vulnerability:** use the repository's **Security** tab → **Report a vulnerability**
  to open a private advisory. See
  [GitHub's guide to privately reporting a vulnerability](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability).
  Please don't open a public issue for a security problem.
- In scope: anything that could leak a real detail to a provider, an agent, a log, clipboard history
  or another process. Out of scope: the fact that your AI account identifies you, and unique
  content you write yourself.

## Dependency audit

The `lint + tests (Python 3.13)` job in [.github/workflows/ci.yml](.github/workflows/ci.yml)
exports the locked dependency set with `uv export --frozen --no-hashes --no-emit-project` and scans
it with a pinned `uvx pip-audit`. A known vulnerability fails the job; the committed lockfile is
the source of truth. Actions are pinned to full commit SHAs, and
[Dependabot](.github/dependabot.yml) groups updates into one pull request per ecosystem.

For a false positive, add `--ignore-vuln <ID>` to the pip-audit command in `ci.yml` with a comment
linking the advisory and the date of the review. Re-check each exception at review time; never
ignore a vulnerability without that record.

## 12. Design changes and decisions

Small fixes can go straight to a pull request. Anything that changes behaviour, adds a dependency
or adds a platform backend should be proposed first — an issue labelled `needs design`, or the pull
request description — with what, why and the alternatives you considered. A maintainer records the
decision; ask for the background on any area you touch. Past decisions and their reasons are in
[DECISIONS.md](docs/humans/DECISIONS.md).

## 13. Licence

Project Veil is **GPL-3.0-only**: you may redistribute and modify it under version 3 of the GNU
General Public License, with one extra term in [NOTICE](NOTICE) — keep the attribution line and the
copyright notices when you convey the work. The DCO sign-off in §2 is your certification that you
have the right to contribute under those terms; it is not a separate licence. See
[LICENSE](LICENSE) for the full text.
## Set up

Pick a task from [ROADMAP.md](ROADMAP.md) (each one is a GitHub issue) and comment on its issue to
claim it before you start. Requires [uv](https://docs.astral.sh/uv/); it installs Python 3.13.

```bash
uv sync                                   # Python 3.13 and the locked dependencies
uv run veil --version
```

## Before you push

```bash
uv run ruff check . && uv run ruff format --check .
uv run python -m pytest --testmon-noselect -n auto -q    # the full suite, in parallel
```

- While you work, run only what your change touches: `uv run python -m pytest --testmon -q`.
- Platform code: run the opt-in tests on a real machine too (see `docs/macos.md`).
- New behaviour needs a test that fails without it: the happy path, edge cases (Unicode and
  Indic scripts, empty values, boundaries) and failure modes.
- Code in `src/veil/engine/` also needs property tests (hypothesis).

## Rules the linter and tests enforce

- Only `src/veil/ui.py` prints. Everything else returns values or raises.
- No `logging`, no `yaml.load` (use `veil.persona.yamlio`), no `tempfile.NamedTemporaryFile`.
- Messages and errors never contain persona values; field paths, counts and fake-side text only.

## Privacy

- Never commit real personal data: not in code, tests, fixtures, docs, logs or commit messages.
  Tests use the synthetic persona Jane Doe → Alex Smith (`tests/fixtures/synthetic_jane.yaml`).
- Your `persona.yaml` is git-ignored; `persona.example.yaml` is the blank template.
- Commit with your GitHub noreply address
  (`git config user.email <id>+<user>@users.noreply.github.com`).
- Fail closed: on any error veil clears the clipboard or refuses; it never lets real text through.
  Errors never switch veil off.

## Pull requests

1. Fork `AryanilPanja/Project-Veil` on GitHub and clone your fork.
2. Create a branch per task, named `<area>/<short-task>` (e.g. `macos/t1-ci`).
3. Open a pull request **into `main`** of `AryanilPanja/Project-Veil`. One topic per pull
   request; describe what changed and why, and link the issue.
4. CI (lint, tests on Linux and macOS, sign-off) must pass, and the owner must approve. On your
   first pull request, CI waits until the owner allows it to run. The owner merges; `main` is
   protected.

- Commits follow Conventional Commits (`fix(engine): ...`, `feat(macos): ...`).
- Design changes (a new platform backend, a new dependency, a change in behaviour) are discussed
  in an issue or the pull request description first: what, why, alternatives.
- Platform-specific code goes behind the existing interfaces (`Clipboard`, `Notifier`,
  `SecretBackend`, `Watcher`, `Timers`) and is picked by `sys.platform` in the matching
  `detect()` function. Shared code stays shared.

## 14. Getting help

Open an issue for a bug, a question or a broader idea. For a security problem,
use the private reporting route in §10. Please include only synthetic values when demonstrating a
problem.

## 15. Porting to macOS

The macOS port arrives as four pull requests, in this order: engine and CLI fixes; macOS backends
plus a macOS CI job (Keychain, pasteboard, copy watcher, notifications, RAM disk for plaintext,
hardening, shortcuts); images and rich-only text; and finally `veil agent-guard`. Start with a
`macos-latest` job in `.github/workflows/ci.yml`; its failures are the to-do list. Keep the required
Linux check names unchanged (§6), keep Linux behaviour unchanged unless the pull request says
otherwise, and test each backend with fakes (real-system tests are opt-in). The platform-specific
code is small and isolated (§8); each backend needs a short design proposal before the code (§12).
For a false positive, add `--ignore-vuln <ID>` to the pip-audit command in `.github/workflows/ci.yml`
with a comment linking the advisory and the date of the review. Re-check each exception at review
time; never ignore a vulnerability without that record.

## License

Keep the attribution in `NOTICE` and `veil --version` intact (GPL-3.0 section 7(b)). A modified
version must say that it is modified (section 7(c)).

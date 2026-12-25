# Roadmap

What's done, what's next, and what you can pick up. This is the public summary of the
maintainer's internal plan; it's updated when a milestone moves. **Every task below is a
[GitHub issue](https://github.com/AryanilPanja/Project-Veil/issues)** (labels: `v0.1`, `macos`,
`v0.2`, `later`, `good first task`, `needs design`). To claim one, comment on it before you start,
so two people don't build the same thing. Workflow and rules: [CONTRIBUTING.md](CONTRIBUTING.md).

_Last updated: 2026-12-25._

## Where things stand

| Milestone | What | Status |
|---|---|---|
| M0 | Persona schema, validation, encrypted storage (age + keyring), `veil persona import/check/edit/status` | Done |
| M1 | Translation engine: variants, compositional mapping, matcher, forward/reverse, `veil translate/reverse/audit` | Done |
| M2 | Clipboard: sanitize/restore, plain-text-only write-back, notifications, ask-before-send, fail-closed, clipboard-history cleanup | Done (Linux, KDE Plasma 6 / Wayland) |
| M3 | veil ON/OFF (a copy watcher sanitizes every copy), agent-proof kill switch, KDE hotkeys, sanitize-and-paste | Done (Linux) |
| **M4** | **Site test matrix → release v0.1.0** | Tools ready; the maintainer runs the matrix |
| **macOS port** | Same features on macOS | Done; tested on macOS 27, Apple silicon |
| v0.2.0 | Local proxy for Claude Code | Designed (#70), tried out with real Claude Code; not built yet |
| v0.3 | Unknown-name detection (lightweight NER) | Proposed |

## Now: v0.1.0

**M4: site test matrix** (maintainer, #15; release #16). Run each case on claude.ai, ChatGPT, Gemini and a generic
page, in Firefox and Chromium: plain text, rich text, a 50 KB terminal dump, Bengali/Devanagari
names, restore, ask-before-send, veil ON/OFF, sanitize-and-paste. The offline test page and slot
template are in `tests/manual/site-matrix/`. Issues found become fixes with regression tests,
then release notes and the `0.1.0` tag.

**macOS port** (one pull request per step, in this order):

1. Engine and CLI fixes found during the port (#17). **Merged** (#50).
2. macOS backends + a macOS CI job: Keychain, pasteboard, copy watcher (launchd), notifications,
   RAM disk for plaintext, hardening, shortcuts (#18). **Merged** (#51); tested on macOS 27,
   Apple silicon.
3. Images (metadata stripped) and rich-only text (converted, then sanitized) (#19). **Merged** (#52).
4. `veil agent-guard` (Claude Code hooks and sandbox settings) (#20). **Merged** (#53).

Open follow-up: clipboard read timeouts (#78).

Rules for these: keep the required CI check name `lint + tests (Python 3.13)`; Linux behaviour
unchanged unless a pull request says otherwise; tests for every backend with fakes, real-system
tests opt-in.

## Next: v0.2.0, a local proxy for Claude Code

Claude Code talks to a local proxy that translates every request (system prompt, messages, file
contents, tool output) into the persona and reverse-translates the answers and tool calls, so the
agent keeps working on your real files. Shares the engine and persona store with v0.1.

**Full design, with examples and open questions: #70.** A throwaway version has run a 37-request
session with real Claude Code without a rejection.

| Step | Contents | Done when |
|---|---|---|
| P1 (#22) | Proxy, non-streaming: Starlette app, the JSON walker over system/tools/messages/tool results, forward memo, replay cache, token counting, fail closed, local auth token | Integration tests with a fake upstream; canary leak test finds 0 |
| P2 (#23) | Streaming: SSE reassembly, holdback restorer, buffered tool calls, thinking blocks and `ping` passed through untouched | Golden SSE suite; chunk-invariance property tests |
| P3 (#24) | Hardening: taint tracking, `never_reverse`, ask-before-send (hold the request), `veil sent/diff/approve` | Spec tests |
| P4 (#25) | Kill-switch levels: passthrough, bypass launcher, dead-proxy handling | Level tests |
| P5 (#26) | End to end with real Claude Code and the test persona | Leak audit 0, an edit task succeeds, a 30-turn thinking session without signature errors, cache reads > 0 |

Invariants that any proxy code must keep: fail closed (never forward untranslated content);
never modify `thinking` / `redacted_thinking` blocks or signatures; history is append-only (a
block once sent is re-sent byte-identical); pass unknown blocks, fields, headers and SSE events
through, never drop or reorder them.

Decided in #21: the proxy follows veil ON/OFF, and a conversation keeps the mode it started in.
Ask the maintainer before picking up P1.

## Later (open for discussion)

- **Unknown-name detection** (v0.3): a small NER pass that proposes names not in the persona,
  shadow mode first (#27).
- **Browser extension** (Firefox + Chromium): cover typing, not just pasting (#28).
- **Other agents** using the OpenAI API format (Codex, Aider, OpenCode) (#29).
- **Media**: PDF text rewriting, OCR + blur for images (#30).
- **Linux desktops beyond KDE**: GNOME, Sway/Hyprland (wl-clipboard works; shortcuts and the
  copy watcher need checking), X11 (#31).

## Smaller tasks anyone can pick up

Self-contained unless the issue is labelled `needs design` (still claim them first):

- **Engine coverage** (each needs a short design note first, since most raise false-positive
  risk): a name split by a hyphenated line break (#35, in review), Indic case endings glued to a name
  (#36, in review).
- **Persona check:** take name folding into account (#79).
- **Clipboard:** cover the PRIMARY selection (middle-click paste) (#40).

Recently done: look-alike letters and accents in names, opt-in (#37), Klipper cleanup after a Deny or
an error (#39), the restore key switching both ways (#72), actions pinned to commit SHAs and a dependency audit in CI (#32, #33), the
`never_reverse` warning (#34), exception hooks installed before anything else (#38), the public
getting-started guide (#41), and branch coverage at 100% for the hardening, engine compose/load,
kill switch and persona edit modules.

## How decisions are made

Small fixes: just open a pull request. Anything that changes behaviour, adds a dependency or a
platform backend: describe it first (an issue or the pull request description: what, why,
alternatives). The maintainer records the decision; ask for the background on any area you
touch.

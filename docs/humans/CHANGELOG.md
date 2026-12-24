# CHANGELOG

> **Audience:** the owner and users: what changed, in plain words.
> **Update when:** at every release (or every merged user-visible change, if there are no releases).
> **Last updated:** 2026-11-27

## Unreleased (towards v0.1.0)

### Added
- Encrypted persona: write it from `persona.example.yaml`, check it (`veil persona check`),
  import it (`veil persona import`), edit it safely (`veil persona edit`), see its health
  (`veil persona status`).
- Translation engine: names in many spellings and scripts, emails, paths, handles, phone and date
  formats, IDs with same-shape fakes, dates shifted by a constant.
- `veil translate`, `veil reverse`, `veil audit` for terminal use.
- Clipboard hotkeys on KDE Plasma 6: sanitize (Meta+Alt+V), sanitize the selection
  (Meta+Alt+C), restore (Meta+Alt+E), sanitize-and-paste (Alt+V, Alt+Shift+V).
- veil ON/OFF (Meta+Alt+K): while ON, every copy is sanitized; OFF needs a click or a typed
  `off`; an alarm if the watcher stops while ON.
- Ask before sending listed sensitive terms (Allow / Generalize / Deny).
- Notifications with counts per kind, never values; fail-closed clipboard on any error; the
  original removed from KDE's clipboard history.
- Contributor setup: GPL-3.0 with attribution (NOTICE), CONTRIBUTING, DCO sign-off check,
  ROADMAP with GitHub issues.
- Early startup errors now use veil's value-free error format and exit code instead of a traceback.
- A warning (count only) when sanitizing produces a `never_reverse` phrase that restore will leave
  as is.
- The restore key switches both ways: Meta+Alt+E turns the clipboard real, and pressing it again
  turns it fake. Meta+Alt+V still always means "safe to paste".
- CI: actions pinned to commit SHAs, a dependency vulnerability audit, grouped Dependabot updates.

- Bengali, Hindi and Tamil case endings, clitics and attached suffixes (Hindi: जी, -वाला) written
  onto a person name: the name is replaced and the ending stays (draft lists, awaiting
  native-speaker review).

### Known gaps
- Typing directly into a chat box, images and files, middle-click paste, names not in your
  persona. See [OVERVIEW](OVERVIEW.md#what-it-doesnt-do-yet).

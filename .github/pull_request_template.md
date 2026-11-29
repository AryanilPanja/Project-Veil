## What and why

<!-- One task per pull request. What does it change, and why? Link the issue if there is one. -->
<!-- For a change in behaviour, a new dependency or a new platform backend, describe the approach and alternatives here. -->

## How it was tested

<!-- Commands you ran and the platform(s) you ran them on. -->
<!-- Mention new tests: happy path, edge cases (Unicode/Indic, NFD, empty values, boundaries), failure modes (fail closed, permissions, corrupt input), and a no-persona-value-in-output check. -->
<!-- For src/veil/engine/ changes, mention the Hypothesis property tests and the reference oracle. -->

## Checklist

- [ ] Every commit is signed off (`git commit -s`): I certify the DCO and license this under GPL-3.0 with the NOTICE attribution term
- [ ] Linked the issue this implements (or explained why there is none); one task, small enough to review
- [ ] Branch is up to date with `main`, and CI is green (both `lint + tests (Python 3.13)` and `DCO sign-off`)
- [ ] No real personal data anywhere in this pull request (code, tests, docs, commit messages, screenshots); examples use the synthetic persona
- [ ] New behaviour has tests: happy path, edge cases, failure modes and a no-persona-value-in-output check
- [ ] Property tests added or updated for anything in `src/veil/engine/`
- [ ] `uv run pytest -q` passes locally
- [ ] `HYPOTHESIS_PROFILE=ci uv run pytest -q` passes for engine changes
- [ ] `uv run ruff check . && uv run ruff format --check .` passes
- [ ] Output and logs show field paths, counts and fake-side text only, never real values
- [ ] Public docs in `docs/humans/` updated where behaviour or setup changed
- [ ] Design changes (new backend, dependency, behaviour) are described above; required check names unchanged

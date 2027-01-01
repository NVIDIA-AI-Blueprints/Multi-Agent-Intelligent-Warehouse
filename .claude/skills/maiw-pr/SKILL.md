---
name: maiw-pr
description: Prepare a MAIW change for review - scope check, tests, SPDX headers, docs, a signed-off conventional commit and a PR description with the evidence. Use when a fix or feature is ready to commit or a PR is about to be opened or updated.
---

# Prepare a MAIW pull request

## 1. Scope

- One logical change per PR. Unrelated cleanups you noticed go in a separate PR or an issue.
- Changes stay inside the architecture: agents recommend, the DecisionEngine decides, only an ActionExecutor writes. Tests such as `tests/unit/test_agent_authority_boundary.py`, `test_architecture_invariants.py` and `test_package_boundaries.py` guard this; if one fails, fix the design, not the test.
- No new dependency without a reason in the PR description. Python floors go in `requirements.txt`; UI security fixes go in `overrides` in `src/ui/web/package.json` with a regenerated lockfile (`npm install --package-lock-only`, then `npm ci` to check it). Never `npm audit fix --force`.

## 2. Checklist before committing

- [ ] A test that fails without the change and passes with it (show both in the PR).
- [ ] The relevant suites pass, and the full CI set for anything non-trivial (skill `maiw-test`).
- [ ] `black --check tests` is clean; new test files are black-formatted.
- [ ] New Python files carry the repo's SPDX Apache-2.0 header (copy it from a neighbouring file).
- [ ] No secrets, tokens, `.env` contents, personal paths or hostnames in code, tests, logs, docs or the PR text. Test secrets are obviously fake values.
- [ ] API errors don't return exception text; they log it with the trace_id.
- [ ] Behaviour changes are reflected in the README, the affected `docs/` page and the notebooks. (`CHANGELOG.md` is written at release time; don't edit it in a feature PR.)
- [ ] For UI changes: lint has 0 errors, `npx tsc --noEmit` is clean, and the change was looked at in the running app (skill `maiw-run-demo`). Say so in the PR if it wasn't.

## 3. Commit

Conventional commit subject, imperative and specific, with a body explaining the why:

```
fix(decision): refuse an approval that was issued for a different proposal

<what was wrong, what changes, anything reviewers should know>
```

Types in use: `fix`, `feat`, `docs`, `test`, `refactor`, `chore`, `ci`, `build`. Scopes follow the area: `demo`, `ui`, `decision`, `execution`, `agents`, `models`, `world`, `mcp`, `deps`, `deploy`, `notebooks`, `security`.

Sign off every commit (`git commit -s`, required by CONTRIBUTING.md). Don't rewrite history that's already pushed; add commits or merge `main` into the branch instead.

## 4. PR description

Cover, briefly:

1. **Problem**: what was wrong or missing, with the symptom a user sees.
2. **Change**: what the PR does, file by file if it's not obvious; what it deliberately leaves alone.
3. **Testing**: commands run and results, the new tests and proof they fail on `main`, anything not verified (e.g. "not checked in a browser").
4. **Follow-ups**, if any, as separate issues.

Reference issues with full links. Keep the tone neutral; MAIW is a public developer example.

## 5. After opening

Required checks: Test & Quality Checks (25–30 min), CodeQL (python, javascript), Security Scan, Image Scan (backend, frontend, mcp). If one fails, read its log, reproduce locally, and push a fix commit. A Trivy or image-scan failure on files the PR didn't touch is usually a new advisory on `main`; check `main`'s latest run before changing anything.

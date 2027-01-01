# AGENTS.md

Guidance for coding agents (Claude Code, Cursor, Codex, Copilot and others) working in this repository. Humans should start with [README.md](README.md) and [CONTRIBUTING.md](CONTRIBUTING.md); this file is the short version plus the things that are easy to get wrong.

Task-specific instructions live in `.claude/skills/`:

| Skill | Use it to |
|---|---|
| [`maiw-run-demo`](.claude/skills/maiw-run-demo/SKILL.md) | Start the API and UI in Demo Mode and drive a scenario end to end |
| [`maiw-test`](.claude/skills/maiw-test/SKILL.md) | Run the same checks CI runs, or the subset a change needs |
| [`maiw-pr`](.claude/skills/maiw-pr/SKILL.md) | Prepare a change for review: tests, headers, commit, PR description |

## What MAIW is

MAIW (Multi-Agent Intelligent Warehouse) is an NVIDIA AI Blueprint: a **developer example** of governed AI agents for warehouse operations, not a production service. Agents reason over warehouse state and *recommend* actions; deterministic layers decide, approve and execute them:

```
state → agent (SOP-driven) → RecommendedAction → ActionProposal → DecisionEngine
      → human approval (when required) → ActionExecutor → MCP tool → outcome → state
```

The authority boundary is the core design rule: **agents and the LLM never execute writes**. Only an `ActionExecutor`, after a `DecisionEngine` decision (and a single-use approval when required), calls a write capability. Tests enforce this; do not add shortcuts around it.

The supported deployment boundary is a single trusted host: every service binds `127.0.0.1` by default ([SECURITY.md](SECURITY.md#supported-deployment-boundary)).

## Repository layout

| Path | What it is |
|---|---|
| `apps/api/maiw_api/` | The FastAPI app (`maiw_api.app:app`) that wires the packages together: routers, bootstrap, Demo Mode (`demo/`), write auth, origin guard |
| `packages/maiw-contracts` | MCP-independent domain capability contracts |
| `packages/maiw-state` | Warehouse state models and snapshots |
| `packages/maiw-world` | Typed warehouse world (DataPack) models and generator; canonical pack in `data/worlds/dc47-demo-v1` |
| `packages/maiw-models` | ModelGateway: model registry, routing, approved deployments, NIM provider |
| `packages/maiw-agents` | Reasoning agents (Equipment, Operations, Safety), SOP engine, runtimes |
| `packages/maiw-skills` | Per-domain skills the agents call (equipment, inventory, labor, wave) |
| `packages/maiw-decision` | DecisionEngine, approvals, audit |
| `packages/maiw-execution` | Execution boundary: `BaseActionExecutor`, guards, outcomes, journal |
| `packages/maiw-mcp` | Shared MCP client infrastructure |
| `mcp_servers/` | MCP domain servers |
| `src/ui/web/` | React UI (Create React App via craco, TypeScript, MUI, TanStack Query) |
| `src/api/` | Older v1 services still used by some routes and tests; new code goes in `apps/api` or `packages/` |
| `tests/` | `unit`, `contract`, `mcp`, `api`, `demo` run in CI; `integration`, `performance`, `quality`, `real_sandbox` need external services |
| `notebooks/` | Getting-started and setup notebooks |
| `docs/developer/` | How to add a capability, agent, skill, provider or scenario |

Each package is installed editable; imports are by package name (`maiw_decision`, `maiw_api`, ...), not by path.

## Environment

- **Python 3.11+** in a virtualenv (`.venv` or `env`). Install as in the README Quickstart: `pip install -r requirements.txt`, then every `packages/maiw-*` and `apps/api` with `pip install -e`.
- **Node.js 22** for the UI (minimum 20.19). Use `npm ci` in `src/ui/web`, not `npm install`, so the lockfile is not rewritten.
- **Editable installs point at one checkout.** If you work in a second checkout or a git worktree with the same virtualenv, Python still imports the packages from the checkout they were installed from. Either install the packages into a venv for that checkout, or put its paths first:
  `PYTHONPATH="$PWD/apps/api:$PWD:$(ls -d $PWD/packages/*/ | tr '\n' ':')"`.
  A stray `PYTHONPATH` in your shell has the same effect; run with `env -u PYTHONPATH` if in doubt.
- **Model access:** an `NVIDIA_API_KEY` (`nvapi-...`) in `.env` or the environment. Demo Mode needs a `.env` with only the key; a copy of `.env.example` selects the reference deployment profile instead.
- **Models:** only Nemotron 3 / 3.5 are approved (`PolicyFilter` enforces it). Agents request a reasoning level; ModelGateway picks the model. Defaults on the hosted endpoint: LOW → Lightning; MEDIUM, HIGH and CRITICAL risk → Nemotron 3.5 Super, Ultra as fallback. Do not hard-code model IDs outside `packages/maiw-models`, and do not add Llama or other retired models.

## Working rules

- **Secrets:** never print, log, commit or paste `NVIDIA_API_KEY`, `MAIW_OPERATOR_WRITE_TOKEN` or any other credential. Don't read or echo `.env`; check that it exists. Error responses must not include exception text (log it with the trace_id and return a generic reason).
- **Tests come with the change.** Add a test that fails without the fix. Keep the existing suites green (see `maiw-test`).
- **Formatting:** CI runs `black --check tests` only. Format new or changed test files with `black`; don't reformat unrelated source files in a fix.
- **Headers:** new Python files start with the NVIDIA SPDX Apache-2.0 header used across the repo (copy it from a neighbouring file).
- **Dependencies:** pin floors in `requirements.txt`; UI security fixes go in `overrides` in `src/ui/web/package.json` plus a regenerated lockfile. Never `npm audit fix --force`. Packages in `requirements.blocklist.txt` must not be installed.
- **Ports:** the API defaults to 8001, the UI to 3001. The API's origin guard only accepts browser writes from `localhost`/`127.0.0.1` on ports 3000 and 3001 unless `CORS_ORIGINS` adds others.
- **Docs:** when behaviour changes, update the README, the affected `docs/` page and the notebooks in the same PR. `CHANGELOG.md` and release notes are written at release time.
- **Commits:** conventional commits (`fix(scope): ...`, `feat`, `docs`, `test`, `refactor`, `chore`), signed off (`git commit -s`, see CONTRIBUTING.md). One logical change per PR.

## CI

Every PR to `main` runs these required checks: **Test & Quality Checks** (black on `tests`, UI lint, `tsc --noEmit`, the Python suites with a coverage floor, `maiw-world` tests, UI tests; about 25–30 minutes), **CodeQL** (Python and JavaScript), **Security Scan** (Trivy over the repo, including dev dependencies) and **Image Scan** (backend, frontend, MCP images). The exact commands are in `.github/workflows/ci-cd.yml` and in the `maiw-test` skill.

## Further reading

- Architecture: [docs/architecture/ARCHITECTURE.md](docs/architecture/ARCHITECTURE.md)
- Extending MAIW: [docs/developer/](docs/developer/) (`ADDING_A_CAPABILITY.md`, `ADDING_AN_AGENT_OR_SKILL.md`, `ADDING_A_PROVIDER.md`, `ADDING_A_SCENARIO.md`)
- Models: [docs/developer/MODEL_DEPLOYMENT.md](docs/developer/MODEL_DEPLOYMENT.md)
- Deployment: [DEPLOYMENT.md](DEPLOYMENT.md)

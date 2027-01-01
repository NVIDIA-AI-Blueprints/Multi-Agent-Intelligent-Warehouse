---
name: maiw-test
description: Run MAIW's Python and UI checks the way CI runs them (black on tests, pytest suites with coverage, maiw-world tests, UI lint, type-check and Jest), or the subset a change needs. Use before opening or updating a PR, and to confirm a fix against main.
---

# Test MAIW like CI

The source of truth is `.github/workflows/ci-cd.yml` (job "Test & Quality Checks"). If this page and the workflow disagree, the workflow wins; update this page.

## Setup once

```bash
pip install -r requirements.txt
pip install pytest pytest-cov pytest-asyncio pytest-timeout black httpx
for p in maiw-mcp maiw-state maiw-decision maiw-models maiw-skills maiw-execution maiw-contracts maiw-world; do
  pip install -e packages/$p; done
pip install -e "packages/maiw-agents[deep-agents]" -e apps/api
(cd src/ui/web && npm ci)
```

Working in a second checkout or a worktree? The editable installs still point at the first one. Run pytest with that checkout's paths first, or you test the wrong code:

```bash
env -u PYTHONPATH PYTHONPATH="$PWD/apps/api:$PWD:$(ls -d $PWD/packages/*/ | tr '\n' ':')" python -m pytest ...
```

Check once with `python -c "import maiw_api, sys; print(maiw_api.__file__)"`.

## Fast loop while changing code

Run the tests next to what you changed, then widen:

```bash
python -m pytest tests/api/test_demo_approve_consume.py -q          # one file
python -m pytest tests/api -k "demo or approve" -q                 # an area
(cd src/ui/web && CI=true npm test -- --watchAll=false src/__tests__/WorldChanges.test.tsx)
```

`pyproject.toml` sets `asyncio_mode = "auto"`, `--strict-markers` and `-q`. Tests that drive the real app use `tests/api/canonical_harness.py` (`running_canonical_app`, `FakeNIM`, `install_gateway`); no real model calls or network are needed.

## Full CI set

Run all of these before asking for review. They take a while (the whole CI job runs 25–30 minutes, installs included), so run them once at the end rather than after every edit.

```bash
black --check tests                       # CI formats only tests/
(cd src/ui/web && npm run lint)           # must report 0 errors (warnings are existing)
(cd src/ui/web && npx tsc --noEmit)

python -m pytest tests/unit tests/contract tests/mcp tests/api packages/maiw-agents/tests \
  apps/api/tests apps/api/maiw_api/demo/tests tests/demo \
  --timeout=120 \
  --ignore=tests/unit/test_mcp_integrated_planner_graph.py \
  --ignore=tests/unit/test_mcp_system.py \
  --ignore=tests/unit/test_guardrails_sdk.py \
  --ignore=tests/unit/test_guardrails.py \
  --ignore=tests/unit/test_all_agents.py \
  --ignore=tests/unit/test_basic.py \
  --ignore=tests/unit/test_db_connection.py \
  --ignore=tests/unit/test_enhanced_retrieval.py \
  --ignore=tests/unit/test_mcp_planner_integration.py \
  --ignore=tests/unit/test_document_pipeline.py \
  --ignore=tests/unit/test_document_action_tools.py \
  --ignore=tests/unit/test_nvidia_integration.py \
  --ignore=tests/unit/test_nvidia_llm.py \
  --ignore=tests/unit/test_chunking_demo.py \
  --ignore=tests/unit/test_caching_demo.py \
  --ignore=tests/unit/test_response_quality_demo.py \
  --ignore=tests/unit/test_evidence_scoring_demo.py \
  --ignore=tests/unit/test_embedding.py \
  --ignore=tests/unit/test_reasoning_evaluation.py \
  --ignore=tests/unit/test_prompt_injection_protection.py \
  --ignore=tests/unit/test_prompt_injection_simple.py \
  --cov=src --cov=apps --cov=packages \
  --cov-fail-under=48 \
  --cov-report=xml \
  --cov-report=term-missing

python -m pytest packages/maiw-world/tests --timeout=120

(cd src/ui/web && CI=true npm test -- --watchAll=false)
```

The pytest command is the "Run Python tests" step as of this writing; if the workflow has changed, use the workflow's version. It ignores ~20 legacy files that need live services and enforces `--cov-fail-under` over `src`, `apps` and `packages`. CI also starts PostgreSQL on port 5435 (`DATABASE_URL=postgresql://warehouse:ci_placeholder@localhost:5435/warehouse`); without it a few database tests fail or skip locally, so compare against `main` before blaming your change.

## Reading results

- If the summary line is missing from the output (large runs, captured output), add `--junitxml=results.xml` and count `tests`/`failures`/`errors` from the XML.
- A failure that also happens on a clean checkout of `main` on the same machine is environmental; say so in the PR rather than "fixing" it.
- Prove a new test catches the bug: run it against the old code (e.g. `git stash` the fix) and confirm it fails.

## Outside the CI set

`tests/integration`, `tests/performance`, `tests/quality` and `tests/real_sandbox` need live services (database, MCP servers, a model endpoint or an OpenShell sandbox) and are not run by CI. Run them only when the change touches that area and the services are available, and never point them at shared or production systems.

Image and dependency checks (Trivy, CodeQL, image scans) run in CI only; a lockfile or Dockerfile change should still be built locally (`docker build -f Dockerfile.frontend .` etc.) when practical.

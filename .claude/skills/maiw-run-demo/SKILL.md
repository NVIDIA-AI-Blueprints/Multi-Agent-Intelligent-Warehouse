---
name: maiw-run-demo
description: Start the MAIW API and UI in Demo Mode and drive a scenario end to end (start, analyze, approve, check the outcome). Use to see a change working in the running app, reproduce a bug, or take screenshots; not for running the test suites (see maiw-test).
---

# Run MAIW in Demo Mode

Demo Mode runs the full pipeline (agents, DecisionEngine, approvals, execution, outcome) against a simulated warehouse. It needs no database, Redis, Milvus or MCP servers; only an `NVIDIA_API_KEY` for the model calls.

## Before you start

- Python packages installed (README Quickstart step 2) and `npm ci` done in `src/ui/web`.
- `.env` in the repo root containing `NVIDIA_API_KEY=nvapi-...`. Check that it exists; do not print or read it. A copy of `.env.example` is fine too: the launcher forces the demo profile.
- Pick free ports. Defaults are API **8001** and UI **3001**. If either is taken, choose others and pass them as below. Never stop or kill processes you did not start to free a port.

## 1. Start the API

```bash
./scripts/start_demo_mode.sh                              # 127.0.0.1:8001
DEMO_PORT=8003 CORS_ORIGINS=http://localhost:3020,http://127.0.0.1:3020 ./scripts/start_demo_mode.sh
```

- `DEMO_PORT`: API port. `CORS_ORIGINS`: needed whenever the UI is not on port 3000 or 3001, or browser actions fail with `403 CROSS_ORIGIN_REQUEST_FORBIDDEN`.
- `DEMO_PYTHON=/path/to/python` selects the interpreter (default `.venv`, then `env`).
- State is in memory and lost on restart unless `DEMO_PERSISTENCE_ROOT` is set.
- It runs in the foreground: start it in a separate terminal or as a background task, and keep its log.

Ready when:

```bash
curl -s http://127.0.0.1:8001/api/v1/ready      # "status": "READY", "profile": "demo"
```

The launcher prints the model bindings check; `[!!]` lines there mean the model configuration in `.env` is wrong.

## 2. Start the UI

```bash
cd src/ui/web && npm start                                              # UI 3001, proxies /api to 8001
cd src/ui/web && PORT=3020 MAIW_API_PROXY_TARGET=http://localhost:8003 npm start
```

Ready when `http://127.0.0.1:<port>/` returns 200 and the log says `Compiled successfully` / `No issues found`. The UI binds `127.0.0.1`; from another machine use an SSH tunnel.

## 3. Drive a scenario from the command line

`curl` sends no `Origin` header, so the origin guard lets these writes through. `labor_constraint_wave_risk` is the recommended first scenario; `GET /api/v1/demo/scenarios` lists all of them.

```bash
API=http://127.0.0.1:8001/api/v1
curl -s -X POST $API/demo/scenario/labor_constraint_wave_risk/start
curl -s -X POST $API/demo/analyze          # model call; takes ~10-60 s
curl -s $API/demo/status                   # pending_approvals[], executions{}
curl -s -X POST $API/demo/approve -H 'Content-Type: application/json' \
     -d '{"pending_id": "<pending_approvals[0].pending_id>"}'
curl -s $API/world/live                    # changed_entities, last_execution (KPI delta)
curl -s -X POST $API/demo/scenario/reset
```

What to check:

- `analyze` → `ok: true`, `assessment.severity`, `assessment.recommendations`, and `proposal_results[].status` (`requires_human_approval` for writes that need a human). `assessment.model_id` / `routing_rule` / `fallback_from` show which model served it.
- `approve` → `status: "executed"` (or `no_op`, `failed`, `unknown`; `unknown` is never retried automatically).
- `demo/status` → the approval is gone from `pending_approvals` and `executions` counts it.
- `world/live` → the entities the action changed, with before/after values.

Other useful routes: `POST /demo/tick` (`{"seconds": 60}`) advances the clock, `POST /demo/inject` injects events (equipment fault, worker absence, MCP outage), `GET /events/stream` is the server-sent event stream the UI listens to.

## 4. Check it in the UI

OPERATIONS (pick scenario → Run MAIW Analysis → approve → outcome), COPILOT (ASK / ANALYZE / "Did it work?"), WORLD (BASE / SCENARIO / LIVE; CHANGES, GRAPH, CONTEXT) and MODELS → `/models/lab`. The status bar's PENDING / EXECUTIONS come from `/demo/status`. If you drive the UI with a browser tool, look at the screenshots: a blank page is a failure.

## Common failures

| Symptom | Cause |
|---|---|
| `/ready` 503 | Not the demo profile: start with `./scripts/start_demo_mode.sh` |
| `MODEL UNAVAILABLE` on analyze | No usable `NVIDIA_API_KEY` in the API's environment, or no access to the routed model; the API log shows the failed call |
| `403 CROSS_ORIGIN_REQUEST_FORBIDDEN` in the UI | UI port missing from `CORS_ORIGINS` |
| Equipment / Operations / Safety pages 500 | Legacy pages that need PostgreSQL; not part of Demo Mode |
| Your code change doesn't show up | The API imports the editable install of another checkout; see "Environment" in AGENTS.md |

## Stop

Stop only the processes you started (Ctrl-C in their terminal, or by their own PID). Don't `pkill` by name or kill by port: other people's servers may be running on the same host.

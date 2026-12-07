# DecisionEngine — Deterministic Proposal Evaluation

## Purpose

The `DecisionEngine` evaluates `ActionProposal` objects against a `WarehouseStateSnapshot` using deterministic rules. It **never executes actions** — it classifies them.

This establishes the approval boundary between agent reasoning and system mutation. No MCP write tool, database write, or external API call is triggered by the engine.

```
Agent reasoning
 │
 ▼
ActionProposal ──────────────────────────┐
 │
WarehouseStateSnapshot ──────────────────┤
 ▼
 DecisionEngine.evaluate()
 │
 ┌─────────┴────────────┐
 ▼ ▼
 DecisionResult DecisionAuditRecord
 (APPROVED / (structured log)
 REJECTED /
 REQUIRES_HUMAN_APPROVAL /
 REQUIRES_FRESH_STATE)
```

## Package

`packages/maiw-decision/` — depends on `maiw-state`, never on `src/api/`.

## Outcomes

| Outcome | Meaning |
|---------|---------|
| `APPROVED` | All rules passed; action may proceed |
| `REJECTED` | Hard constraint violated; action must not proceed |
| `REQUIRES_HUMAN_APPROVAL` | Risk threshold exceeded; human must review |
| `REQUIRES_FRESH_STATE` | Required state is absent or stale; refresh and resubmit |

## Rule Evaluation Order

Rules are evaluated in sequence; the first matching rule determines the outcome.

| # | Rule | Outcome |
|---|------|---------|
| 1 | `risk_level == READ_ONLY` | `APPROVED` immediately — read actions bypass all checks |
| 2 | `domain == equipment` + `asset_id` provided + equipment state **absent** | `REQUIRES_FRESH_STATE` |
| 3 | `domain == equipment` + `asset_id` provided + equipment state **stale** | `REQUIRES_FRESH_STATE` |
| 4 | `domain == equipment` + `asset_id` provided + **asset not in snapshot** | `REJECTED` |
| 4b | `schedule_maintenance` + engine **clock configured** + `scheduled_for` missing, not ISO-8601, or **before the clock's now** | `REJECTED` (`maintenance.scheduled_for_invalid` / `maintenance.scheduled_for_past`) |
| 5 | `risk_level == LOW` + `requires_approval == False` | `APPROVED` |
| 6 | `requires_approval == True` OR `risk_level` in MEDIUM/HIGH/CRITICAL | `REQUIRES_HUMAN_APPROVAL` |
| 7 | *(fallback)* | `APPROVED` |

`authorize_with_approval()` re-applies the hard constraints (rules 2–4b) to an
approved proposal before it may execute; approval evidence cannot override
them. So a maintenance slot that passed while the proposal waited for a human
is rejected rather than executed, and the operator proposes it again.

### Clock

`DecisionEngine(clock=...)` takes a callable returning the warehouse's current
time (timezone-aware; a naive value is read as UTC). Rule 4b runs only when a
clock is configured. The API bootstrap passes the demo world's
`SimulationClock` in demo mode, because demo proposals are dated on that clock,
which is not tied to wall time. Outside demo mode no clock is configured: the
API's maintenance route only proposes, and nothing in it executes maintenance.

## Usage

```python
from maiw_decision import DecisionEngine, DecisionRequest
from maiw_state import WarehouseStateSnapshot

engine = DecisionEngine()

request = DecisionRequest(
 proposal=action_proposal,
 state=warehouse_snapshot,
 trace_id="trace-001",
)

result, audit = engine.evaluate(request)
# result.outcome → DecisionOutcome
# result.violations → list[ConstraintViolation]
# audit.to_log_dict() → the dict the engine has already logged
```

`evaluate()` is **synchronous** — all logic is in-memory. Its only side effect is one log line per evaluation (see below).

## ActionProposal Evaluation Inputs

The engine reads the following fields from `ActionProposal`:

| Field | Used by rule |
|-------|-------------|
| `risk_level` | Rules 1, 5, 6 |
| `requires_approval` | Rules 5, 6 |
| `domain` | Rules 2–4 (equipment domain checks) |
| `parameters["asset_id"]` | Rules 2–4 (existence and freshness gating) |
| `action`, `parameters["scheduled_for"]` | Rule 4b (maintenance slot not in the past) |
| `proposal_id` | Echoed in result and audit |

## DecisionAuditRecord

Every evaluation emits one `DecisionAuditRecord`. The engine returns it to the caller and also logs it, from inside the engine, as one JSON line (`to_log_dict()`) on the `maiw_decision.audit` logger at INFO. Callers do not need to log it, so a caller that ignores the returned record cannot lose it:

```python
audit.result_id # cross-references DecisionResult.result_id
audit.proposal_id # cross-references ActionProposal.proposal_id
audit.snapshot_id # the exact state version evaluated
audit.outcome # DecisionOutcome value
audit.violation_rules # ["equipment.asset_not_found"]
audit.engine_version # "1.3.0"
audit.trace_id # propagated from DecisionRequest
```

A logged record looks like this (one line in the API log):

```json
{"action": "warehouse.labor.allocate", "domain": "labor", "engine_version": "1.3.0", "evaluated_at": "2026-12-05T00:47:08.298526+00:00", "event": "decision_engine.evaluation", "outcome": "requires_human_approval", "proposal_id": "…", "result_id": "…", "risk_level": "medium", "snapshot_id": "…", "trace_id": "…", "violation_count": 1, "violation_rules": ["approval.required"]}
```

**Review after a run.** These lines are the record a second reviewer uses to answer, for a past decision: which proposal was evaluated (`proposal_id`, `action`, `domain`, `risk_level`), against which sealed state version (`snapshot_id`), what the engine decided and why (`outcome`, `violation_rules`), which engine logic decided (`engine_version`), and when (`evaluated_at`). An approved action logs two records with the same `proposal_id`: the first evaluation (`requires_human_approval`) and the re-evaluation with approval evidence (`authorize_with_approval()`), whose `snapshot_id` is the fresh state read at approval time. `result_id` is the `decision_id` that the approval binds to, and `trace_id` joins the records to the rest of the run.

Keeping these lines is the job of whatever collects the API's log (stdout/stderr by default). MAIW does not ship a durable or tamper-evident audit store: it is a developer blueprint for a single trusted host. In-process records (the in-memory approval store, the demo event bus, the lifecycle list in the HTTP response) do not outlive the process.

## Constraint Violations

Each rule that fires adds a `ConstraintViolation`:

```python
class ConstraintViolation(BaseModel):
 rule: str # machine-readable: "equipment.asset_not_found"
 message: str # human-readable explanation
 details: dict # structured context (asset_id, snapshot_id, age_ms, …)
```

`APPROVED` outcomes have zero violations. `REQUIRES_HUMAN_APPROVAL` has exactly one (`approval.required`). `REJECTED` has one or more.

## Deliberate Constraints

The engine is intentionally minimal:

- **No policy engine**: no YAML/JSON rule files, no ML, no external calls
- **No approval UI**: outcomes are returned to the caller; surfacing them to a human is the caller's responsibility
- **No execution**: `APPROVED` means the caller *may* proceed; the engine never proceeds on their behalf
- **No persistence**: the engine logs each audit record and returns it; it stores nothing
- **Synchronous only**: no async I/O; rules are pure functions over in-memory objects

## Extending the Rule Set

To add a rule:
1. Identify the insertion point in `engine.py` (rules are evaluated in order)
2. Add a `_check_<rule_name>()` helper method
3. Call it from `evaluate()` before the fallback
4. Bump `_ENGINE_VERSION`
5. Add a `ConstraintViolation` with a new `rule` slug
6. Add tests in `tests/unit/test_decision_engine.py`

## State Drift Protection

`EquipmentActionExecutor._check_additional_guards()` (the state-drift guard, guard 5) runs **after** all rule-based guards pass and **before** the MCP write tool is called. It is best-effort:

| Classification | Meaning |
|----------------|---------|
| `STATE_DRIFT_PROTECTION = LIMITED` | Only checks asset status for "offline" or "maintenance" — it does NOT re-evaluate the full decision rule set against fresh state |

**Why LIMITED**: The drift check requires a live state fetch (`WarehouseStateProvider.get_state`). If the provider is absent, the check is skipped (no error). If the provider is present, only a single asset status field is validated. A full re-evaluation would require re-running DecisionEngine against a new snapshot, which is the caller's responsibility if the decision token expires.

**`warehouse_id` propagation ():** the drift guard reads `warehouse_id` from `proposal.parameters["warehouse_id"]` (falling back to `"default"` only if the key is absent). All three `ActionProposal` factories include `warehouse_id` in their parameters dict.

## NIM Fallback

The `_llm_generate()` path in `MCPEquipmentAssetOperationsAgent` can fall back to direct NIM calls. This path is:

```
Classification: COMPATIBILITY_ONLY
```

**When active**: `MODEL_GATEWAY_ENABLED=false` (default `true`; emergency rollback only). 
**What it does**: Routes to `nim_client.generate_response()` directly, bypassing `ModelGateway`. 
**Why kept**: Some deployments do not have `ModelGateway` configured; the fallback ensures the agent remains functional. It is not the production path. 
**Invariant**: The NIM fallback path is not a new capability. No new code should use it. All new agent work should use `ModelGateway`.

## Version History

| Version | Changes |
|---------|---------|
| `1.0.0` | Initial: READ_ONLY bypass, freshness check, asset-not-found, approval threshold |
| `1.0.0` () | State drift documentation: `STATE_DRIFT_PROTECTION = LIMITED`; `warehouse_id` propagation fix |
| `1.1.0` | Optional `clock`; rule 4b rejects a `schedule_maintenance` slot that is unparseable or in the past, at evaluation and at authorization (#259) |
| `1.3.0` | `authorize_with_approval()` check 1d (`approval.proposal_changed`): an approval created with a `proposal_hash` authorizes only a proposal that still hashes to it (`ActionProposal.content_hash()`: `action`, `domain`, `parameters`, `idempotency_key`, `risk_level`, `requires_approval`); otherwise `REJECTED` |

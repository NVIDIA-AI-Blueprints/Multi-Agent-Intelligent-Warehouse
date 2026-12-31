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
| 3 | `domain == equipment` + `asset_id` provided + equipment state **stale** by the flag stored when it was read; for an outcome that would be `APPROVED` with no human, also stale by wall-clock age at evaluation (see below) | `REQUIRES_FRESH_STATE` |
| 4 | `domain == equipment` + `asset_id` provided + **asset not in snapshot** | `REJECTED` |
| 4b | `schedule_maintenance` + engine **clock configured** + `scheduled_for` missing, not ISO-8601, or **before the clock's now** | `REJECTED` (`maintenance.scheduled_for_invalid` / `maintenance.scheduled_for_past`) |
| 5 | `risk_level == LOW` + `requires_approval == False` | `APPROVED`, or `REQUIRES_HUMAN_APPROVAL` (`approval.required_unchecked`) when an equipment rule that applies could not be checked (see below) |
| 6 | `requires_approval == True` OR `risk_level` in MEDIUM/HIGH/CRITICAL | `REQUIRES_HUMAN_APPROVAL` |
| 7 | *(fallback)* | `APPROVED` |

`authorize_with_approval()` re-applies the hard constraints (rules 2–4b) to an
approved proposal before it may execute; approval evidence cannot override
them. So a maintenance slot that passed while the proposal waited for a human
is rejected rather than executed, and the operator proposes it again.

### Staleness at decision time

State is read, then the model runs, then the engine decides, so the state can be older at the decision than when it was read. Rule 3 always uses the flag stored at read time. When the outcome would otherwise be `APPROVED` with no human approval (rules 5, 7), the engine also recomputes the age from `observed_at` against the wall clock, and returns `REQUIRES_FRESH_STATE` if it is past `stale_after_ms`, because nobody reviews that write. When the outcome is `REQUIRES_HUMAN_APPROVAL` the wall-clock age is not checked: `/demo/approve` reads state again before `authorize_with_approval()`, so a slow model call does not block the approval request. `authorize_with_approval()` uses the stored flag of that fresh read.

### Rules that could not be checked

Every `DecisionResult` lists in `not_checked` the rules that apply to the proposal but could not be evaluated, each with a `reason`. The list depends only on the proposal and the engine's configuration, not on which rule decided the outcome, so an `APPROVED` result says what it was approved without:

| `rule` | Listed when |
|--------|-------------|
| `decision.all_rules` | `risk_level == READ_ONLY` (declared by the proposal), so no rule runs |
| `state.domain_rules` | the proposal's domain is not `equipment`; the engine has no state rules for it |
| `state.equipment_freshness` | equipment domain, no `asset_id` |
| `equipment.asset_exists` | equipment domain, no `asset_id` |
| `maintenance.scheduled_for` | `schedule_maintenance` and no clock configured |

Only the last three change an outcome, and only rule 5: a LOW-risk proposal with `requires_approval == False` is not auto-approved when one of them is listed; it goes to a human instead. The proposal factories in `ActionProposal` all set an `asset_id`, so none of them is affected. With approval evidence, `authorize_with_approval()` still lists them but does not block on them. The list is recorded on the `DecisionResult` and, as `not_checked_rules`, in the audit log line of each evaluation. It is not part of the analyze response, the pending-approval record or the approval UI, so the approver does not see it today.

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
# result.not_checked → list[UncheckedRule] (rules that could not run, with reason)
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
audit.not_checked_rules # ["maintenance.scheduled_for"]
audit.engine_version # "1.3.0"
audit.trace_id # propagated from DecisionRequest
```

A logged record looks like this (one line in the API log):

```json
{"action": "warehouse.labor.allocate", "domain": "labor", "engine_version": "1.3.0", "evaluated_at": "2026-12-05T00:47:08.298526+00:00", "event": "decision_engine.evaluation", "not_checked_rules": ["state.domain_rules"], "outcome": "requires_human_approval", "proposal_id": "…", "result_id": "…", "risk_level": "medium", "snapshot_id": "…", "trace_id": "…", "violation_count": 1, "violation_rules": ["approval.required"]}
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

`APPROVED` outcomes have zero violations. `REQUIRES_HUMAN_APPROVAL` has exactly one (`approval.required`, or `approval.required_unchecked` for a LOW-risk proposal with a rule that could not be checked). `REJECTED` has one or more.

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

`EquipmentActionExecutor._check_additional_guards()` (the state-drift guard, guard 5) runs **after** all rule-based guards pass and **before** the MCP write tool is called. It is limited in what it checks:

| Classification | Meaning |
|----------------|---------|
| `STATE_DRIFT_PROTECTION = LIMITED` | Only checks asset status for "offline" or "maintenance" — it does NOT re-evaluate the full decision rule set against fresh state |

**Why LIMITED**: The drift check requires a live state fetch (`WarehouseStateProvider.get_state`). If the provider is absent, the check is skipped (no error). If the provider is present but the state cannot be read, the write is refused: the executor returns `FAILED` with `error_code=NOT_DISPATCHED` and nothing is sent. If the state is read, only a single asset status field is validated. A full re-evaluation would require re-running DecisionEngine against a new snapshot, which is the caller's responsibility if the decision token expires.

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
| `1.2.0` | Rule 3 also recomputes equipment staleness from `observed_at` (wall clock) when the engine runs, but only for an outcome that would be `APPROVED` with no human; the flag stored at read time still applies everywhere else. `DecisionResult.not_checked` lists the rules that could not be evaluated, with the reason; a LOW-risk auto-approval with an unchecked equipment rule goes to a human (`approval.required_unchecked`) |
| `1.3.0` | `authorize_with_approval()` check 1d (`approval.proposal_changed`): an approval created with a `proposal_hash` authorizes only a proposal that still hashes to it (`ActionProposal.content_hash()`: `action`, `domain`, `parameters`, `idempotency_key`, `risk_level`, `requires_approval`); otherwise `REJECTED` |

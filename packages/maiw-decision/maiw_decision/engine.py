# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
DecisionEngine — deterministic rule evaluation for ActionProposals.

Rules (evaluated in order, first match wins)
--------------------------------------------
1. READ_ONLY risk → APPROVED immediately (read actions bypass the engine).
2. Required state component absent or stale → REQUIRES_FRESH_STATE.
3. equipment domain + asset_id provided but not found in snapshot → REJECTED.
3b. schedule_maintenance whose scheduled_for is missing, unparseable or
    before the engine clock's now → REJECTED (only when a clock is
    configured; see ``DecisionEngine(clock=...)``).
4. LOW risk + requires_approval=False → APPROVED, unless an equipment rule
   that applies could not be checked (no asset_id, or schedule_maintenance
   without a clock) → REQUIRES_HUMAN_APPROVAL.
5. requires_approval=True (any risk) → REQUIRES_HUMAN_APPROVAL.
6. MEDIUM / HIGH / CRITICAL risk → REQUIRES_HUMAN_APPROVAL.
7. Fallback → APPROVED (LOW risk, requires_approval=False, all checks passed).

Every result lists in ``not_checked`` the rules that apply to the proposal
but could not be evaluated, with the reason, whatever the outcome.

The engine is deliberately small.  It never executes actions, never writes
to any external system, and has no async I/O.  All evaluation is pure
in-memory rule processing.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime, timezone

from maiw_decision.proposal import RiskLevel
from maiw_state.errors import StateFreshnessError

from .audit import DecisionAuditRecord
from .models import (
    ApprovalState,
    ConstraintViolation,
    DecisionOutcome,
    DecisionRequest,
    DecisionResult,
    UncheckedRule,
)

_ENGINE_VERSION = "1.3.0"

# Every DecisionAuditRecord is logged here as one JSON line, from _build(), so
# no caller can drop it. Route or retain this logger to keep decisions for
# review after a run; the engine itself stores nothing.
AUDIT_LOGGER_NAME = "maiw_decision.audit"
_audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)

_SCHEDULE_MAINTENANCE = "warehouse.equipment.schedule_maintenance"

# Rules reported in DecisionResult.not_checked when they cannot run.
_RULE_ALL = "decision.all_rules"
_RULE_DOMAIN_STATE = "state.domain_rules"
_RULE_EQUIPMENT_FRESHNESS = "state.equipment_freshness"
_RULE_ASSET_EXISTS = "equipment.asset_exists"
_RULE_MAINTENANCE_SLOT = "maintenance.scheduled_for"
# Of those, the ones a LOW-risk proposal may not be auto-approved without.
_REQUIRED_FOR_AUTO_APPROVAL = frozenset(
    {_RULE_EQUIPMENT_FRESHNESS, _RULE_ASSET_EXISTS, _RULE_MAINTENANCE_SLOT}
)


class DecisionEngine:
    """
    Evaluate an ActionProposal against a WarehouseStateSnapshot.

    Usage
    -----
        engine = DecisionEngine()
        result, audit = engine.evaluate(request)

    Returns
    -------
    (DecisionResult, DecisionAuditRecord)
        Both are returned together. The engine also logs the audit record
        as one JSON line on the ``maiw_decision.audit`` logger (INFO), so
        every evaluation is recorded whether or not the caller uses it.

    Parameters
    ----------
    clock:
        Returns the warehouse's current time (timezone-aware). When set,
        time-bound parameters are checked against it: a schedule_maintenance
        proposal must name a ``scheduled_for`` that is not in the past, at
        evaluation and again at authorization, so an approval that arrives
        after the slot has passed cannot execute it. The demo runtime passes
        the world's SimulationClock, which is not tied to wall time. When
        ``None`` (the default) no time-bound check runs.
    """

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock

    @property
    def version(self) -> str:
        return _ENGINE_VERSION

    def evaluate(
        self, request: DecisionRequest
    ) -> tuple[DecisionResult, DecisionAuditRecord]:
        """
        Evaluate *request* and return (result, audit_record).

        This method is synchronous — all rules are in-memory checks.
        """
        proposal = request.proposal
        snapshot = request.state
        violations: list[ConstraintViolation] = []

        # Rule 1: READ_ONLY bypasses all further checks
        if proposal.risk_level == RiskLevel.READ_ONLY:
            return self._build(
                request=request,
                outcome=DecisionOutcome.APPROVED,
                violations=[],
            )

        # Rule 2: Equipment domain — check state freshness when asset_id given
        if proposal.domain == "equipment":
            outcome = self._check_equipment_freshness(request, violations)
            if outcome is not None:
                return self._build(
                    request=request, outcome=outcome, violations=violations
                )

            # Rule 3: asset_id given but not found in snapshot
            asset_id = proposal.parameters.get("asset_id")
            if asset_id and snapshot.state.equipment is not None:
                found = snapshot.state.equipment.find_asset(asset_id)
                if found is None:
                    violations.append(
                        ConstraintViolation(
                            rule="equipment.asset_not_found",
                            message=f"Asset '{asset_id}' not found in state snapshot",
                            details={
                                "asset_id": asset_id,
                                "snapshot_id": snapshot.snapshot_id,
                            },
                        )
                    )
                    return self._build(
                        request=request,
                        outcome=DecisionOutcome.REJECTED,
                        violations=violations,
                    )

            # Rule 3b: a maintenance slot must not be in the past
            outcome = self._check_maintenance_slot(request, violations)
            if outcome is not None:
                return self._build(
                    request=request, outcome=outcome, violations=violations
                )

        # Rule 4: LOW risk + no approval required → APPROVED, unless a rule
        # that applies could not be checked: then a human decides.
        if proposal.risk_level == RiskLevel.LOW and not proposal.requires_approval:
            unchecked = [
                u.rule
                for u in self._not_checkable(request)
                if u.rule in _REQUIRED_FOR_AUTO_APPROVAL
            ]
            if unchecked:
                violations.append(
                    ConstraintViolation(
                        rule="approval.required_unchecked",
                        message=(
                            "risk_level=low, but these rules could not be "
                            f"checked: {', '.join(unchecked)}; requires human approval"
                        ),
                        details={"not_checked": unchecked},
                    )
                )
                return self._build(
                    request=request,
                    outcome=DecisionOutcome.REQUIRES_HUMAN_APPROVAL,
                    violations=violations,
                )
            return self._approve_without_human(request)

        # Rule 5+6: requires_approval=True or MEDIUM/HIGH/CRITICAL → human approval
        if proposal.requires_approval or proposal.risk_level in (
            RiskLevel.MEDIUM,
            RiskLevel.HIGH,
            RiskLevel.CRITICAL,
        ):
            violations.append(
                ConstraintViolation(
                    rule="approval.required",
                    message=(
                        f"risk_level={proposal.risk_level.value} with "
                        f"requires_approval={proposal.requires_approval} "
                        "requires human approval"
                    ),
                    details={
                        "risk_level": proposal.risk_level.value,
                        "requires_approval": proposal.requires_approval,
                    },
                )
            )
            return self._build(
                request=request,
                outcome=DecisionOutcome.REQUIRES_HUMAN_APPROVAL,
                violations=violations,
            )

        # Rule 7: Fallback — all checks passed
        return self._approve_without_human(request)

    def authorize_with_approval(
        self,
        request: DecisionRequest,
        approval: "ApprovalRecord",
        *,
        expected_decision_id: str | None = None,
    ) -> tuple[DecisionResult, DecisionAuditRecord]:
        """
        Re-evaluate a REQUIRES_HUMAN_APPROVAL proposal that now has approval evidence.

        Approval grants authority for the human-approval gate only. Hard
        constraints (REQUIRES_FRESH_STATE, REJECTED) still apply and cannot
        be overridden by approval evidence.

        Checks (in order):
        0. Approval has not been consumed (CONSUMED → already used).
        1. ApprovalRecord binds to the correct proposal_id.
        1b. If expected_decision_id provided: decision_id binding check.
        1c. If both warehouse_ids set: warehouse binding check.
        1d. If the approval has a proposal_hash: the proposal's action, domain
            and parameters still hash to it.
        2. Approval has not expired.
        3. Approval is not a rejection (state == APPROVED).
        4. Hard constraints still pass (equipment freshness, asset presence,
           maintenance slot not in the past).
        5. If all pass: return APPROVED.
        """
        proposal = request.proposal
        snapshot = request.state
        violations: list[ConstraintViolation] = []

        # Check 0: single-use — CONSUMED approval must never re-authorize
        if approval.state == ApprovalState.CONSUMED:
            violations.append(
                ConstraintViolation(
                    rule="approval.already_consumed",
                    message=f"ApprovalRecord approval_id={approval.approval_id!r} has already been consumed",
                    details={
                        "approval_id": approval.approval_id,
                        "state": approval.state.value,
                    },
                )
            )
            return self._build(
                request=request, outcome=DecisionOutcome.REJECTED, violations=violations
            )

        # Check 1: proposal_id binding
        if approval.proposal_id != proposal.proposal_id:
            violations.append(
                ConstraintViolation(
                    rule="approval.proposal_mismatch",
                    message=(
                        f"ApprovalRecord.proposal_id={approval.proposal_id!r} "
                        f"does not match proposal.proposal_id={proposal.proposal_id!r}"
                    ),
                    details={
                        "approval_proposal_id": approval.proposal_id,
                        "proposal_id": proposal.proposal_id,
                    },
                )
            )
            return self._build(
                request=request, outcome=DecisionOutcome.REJECTED, violations=violations
            )

        # Check 1b: decision_id binding (when caller supplies expected value)
        if (
            expected_decision_id is not None
            and approval.decision_id != expected_decision_id
        ):
            violations.append(
                ConstraintViolation(
                    rule="approval.decision_mismatch",
                    message=(
                        f"ApprovalRecord.decision_id={approval.decision_id!r} "
                        f"does not match expected_decision_id={expected_decision_id!r}"
                    ),
                    details={
                        "approval_decision_id": approval.decision_id,
                        "expected_decision_id": expected_decision_id,
                    },
                )
            )
            return self._build(
                request=request, outcome=DecisionOutcome.REJECTED, violations=violations
            )

        # Check 1c: warehouse_id binding (confused deputy prevention)
        if approval.warehouse_id is not None:
            proposal_wh = proposal.parameters.get("warehouse_id")
            if proposal_wh is not None and approval.warehouse_id != proposal_wh:
                violations.append(
                    ConstraintViolation(
                        rule="approval.warehouse_mismatch",
                        message=(
                            f"ApprovalRecord.warehouse_id={approval.warehouse_id!r} "
                            f"does not match proposal warehouse_id={proposal_wh!r}"
                        ),
                        details={
                            "approval_warehouse_id": approval.warehouse_id,
                            "proposal_warehouse_id": proposal_wh,
                        },
                    )
                )
                return self._build(
                    request=request,
                    outcome=DecisionOutcome.REJECTED,
                    violations=violations,
                )

        # Check 1d: the proposal is the one that was approved
        if approval.proposal_hash is not None:
            proposal_hash = proposal.content_hash()
            if proposal_hash != approval.proposal_hash:
                violations.append(
                    ConstraintViolation(
                        rule="approval.proposal_changed",
                        message=(
                            "Proposal content changed since approval "
                            f"approval_id={approval.approval_id!r} was created"
                        ),
                        details={
                            "approval_proposal_hash": approval.proposal_hash,
                            "proposal_hash": proposal_hash,
                        },
                    )
                )
                return self._build(
                    request=request,
                    outcome=DecisionOutcome.REJECTED,
                    violations=violations,
                )

        # Check 2: expiry
        if approval.is_expired():
            violations.append(
                ConstraintViolation(
                    rule="approval.expired",
                    message=f"ApprovalRecord expired at {approval.expires_at}",
                    details={"expires_at": str(approval.expires_at)},
                )
            )
            return self._build(
                request=request, outcome=DecisionOutcome.REJECTED, violations=violations
            )

        # Check 3: rejection or non-APPROVED state
        if not approval.approved:
            violations.append(
                ConstraintViolation(
                    rule="approval.not_approved",
                    message=(
                        f"ApprovalRecord is not in APPROVED state "
                        f"(state={approval.state.value!r}, approved_by={approval.approved_by!r})"
                    ),
                    details={
                        "state": approval.state.value,
                        "approved_by": approval.approved_by,
                    },
                )
            )
            return self._build(
                request=request, outcome=DecisionOutcome.REJECTED, violations=violations
            )

        # Check 4: hard constraints still apply
        if proposal.domain == "equipment":
            outcome = self._check_equipment_freshness(request, violations)
            if outcome is not None:
                return self._build(
                    request=request, outcome=outcome, violations=violations
                )

            asset_id = proposal.parameters.get("asset_id")
            if asset_id and snapshot.state.equipment is not None:
                found = snapshot.state.equipment.find_asset(asset_id)
                if found is None:
                    violations.append(
                        ConstraintViolation(
                            rule="equipment.asset_not_found",
                            message=f"Asset '{asset_id}' not found in state snapshot",
                            details={
                                "asset_id": asset_id,
                                "snapshot_id": snapshot.snapshot_id,
                            },
                        )
                    )
                    return self._build(
                        request=request,
                        outcome=DecisionOutcome.REJECTED,
                        violations=violations,
                    )

            outcome = self._check_maintenance_slot(request, violations)
            if outcome is not None:
                return self._build(
                    request=request, outcome=outcome, violations=violations
                )

        # All checks passed — approval grants authority
        return self._build(
            request=request, outcome=DecisionOutcome.APPROVED, violations=[]
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _check_equipment_freshness(
        self,
        request: DecisionRequest,
        violations: list[ConstraintViolation],
        *,
        recheck_wall_clock: bool = False,
    ) -> DecisionOutcome | None:
        """
        Return REQUIRES_FRESH_STATE if equipment state is absent or stale.

        By default staleness is the flag stored when the state was read.
        With ``recheck_wall_clock`` it is also recomputed from ``observed_at``
        at this moment (``observed_at`` is wall-clock UTC, so this uses the
        wall clock, not ``self._clock``).

        Returns None if state is acceptable.
        """
        snapshot = request.state
        asset_id = request.proposal.parameters.get("asset_id")

        if asset_id is None:
            # No specific asset required — no freshness check needed
            return None

        if snapshot.state.equipment is None:
            violations.append(
                ConstraintViolation(
                    rule="state.equipment_absent",
                    message="Equipment state is absent in the snapshot",
                    details={"snapshot_id": snapshot.snapshot_id},
                )
            )
            return DecisionOutcome.REQUIRES_FRESH_STATE

        freshness = snapshot.state.equipment.freshness
        if recheck_wall_clock:
            freshness = freshness.as_of(datetime.now(timezone.utc))
        if snapshot.is_equipment_stale() or freshness.stale:
            age_ms = max(freshness.age_ms or 0, snapshot.equipment_age_ms() or 0)
            stale_after_ms = freshness.stale_after_ms
            violations.append(
                ConstraintViolation(
                    rule="state.equipment_stale",
                    message=(
                        f"Equipment state is stale: age_ms={age_ms} "
                        f"exceeds stale_after_ms={stale_after_ms}"
                    ),
                    details={
                        "age_ms": age_ms,
                        "stale_after_ms": stale_after_ms,
                        "observed_at": freshness.observed_at.isoformat(),
                        "observed_at_basis": freshness.observed_at_basis,
                        "snapshot_id": snapshot.snapshot_id,
                    },
                )
            )
            return DecisionOutcome.REQUIRES_FRESH_STATE

        return None

    def _approve_without_human(
        self, request: DecisionRequest
    ) -> tuple[DecisionResult, DecisionAuditRecord]:
        """
        Build an APPROVED result for a write that no human will approve.

        Nobody reviews this outcome, so equipment state that has aged past
        its threshold since it was read is not accepted: the age is
        recomputed here, not taken from the read. Outcomes that go to a
        human skip this; the approval path reads state again.
        """
        violations: list[ConstraintViolation] = []
        if request.proposal.domain == "equipment":
            outcome = self._check_equipment_freshness(
                request, violations, recheck_wall_clock=True
            )
            if outcome is not None:
                return self._build(
                    request=request, outcome=outcome, violations=violations
                )
        return self._build(
            request=request, outcome=DecisionOutcome.APPROVED, violations=[]
        )

    def _check_maintenance_slot(
        self,
        request: DecisionRequest,
        violations: list[ConstraintViolation],
    ) -> DecisionOutcome | None:
        """
        Return REJECTED if a schedule_maintenance slot is unusable.

        Applies only with a configured clock. The slot must be an ISO-8601
        datetime (a naive one is read as UTC) that is not before the clock's
        now. Approval evidence cannot override this: the human approved that
        slot, so a slot that has passed needs a new proposal, not a silently
        moved one.
        """
        if self._clock is None or request.proposal.action != _SCHEDULE_MAINTENANCE:
            return None

        raw = request.proposal.parameters.get("scheduled_for")
        try:
            slot = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            violations.append(
                ConstraintViolation(
                    rule="maintenance.scheduled_for_invalid",
                    message=f"scheduled_for={raw!r} is not an ISO-8601 datetime",
                    details={"scheduled_for": raw},
                )
            )
            return DecisionOutcome.REJECTED
        if slot.tzinfo is None:
            slot = slot.replace(tzinfo=timezone.utc)

        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if slot < now:
            violations.append(
                ConstraintViolation(
                    rule="maintenance.scheduled_for_past",
                    message=(
                        f"scheduled_for={slot.isoformat()} is before the warehouse's "
                        f"current time {now.isoformat()}; propose the maintenance "
                        "again with a future slot"
                    ),
                    details={
                        "scheduled_for": slot.isoformat(),
                        "now": now.isoformat(),
                    },
                )
            )
            return DecisionOutcome.REJECTED
        return None

    def _not_checkable(self, request: DecisionRequest) -> list[UncheckedRule]:
        """
        List the rules that apply to the proposal but cannot be evaluated.

        Depends only on the proposal and the engine's configuration, not on
        which rule decided the outcome.
        """
        proposal = request.proposal
        if proposal.risk_level == RiskLevel.READ_ONLY:
            return [
                UncheckedRule(
                    rule=_RULE_ALL,
                    reason=(
                        "risk_level=read_only is declared by the proposal; "
                        "read-only proposals skip every rule"
                    ),
                )
            ]
        if proposal.domain != "equipment":
            return [
                UncheckedRule(
                    rule=_RULE_DOMAIN_STATE,
                    reason=f"the engine has no state rules for domain {proposal.domain!r}",
                )
            ]
        unchecked: list[UncheckedRule] = []
        asset_id = proposal.parameters.get("asset_id")
        if asset_id is None:
            unchecked.append(
                UncheckedRule(
                    rule=_RULE_EQUIPMENT_FRESHNESS,
                    reason="no asset_id in the proposal parameters",
                )
            )
        if not asset_id:
            unchecked.append(
                UncheckedRule(
                    rule=_RULE_ASSET_EXISTS,
                    reason="no asset_id in the proposal parameters",
                )
            )
        if proposal.action == _SCHEDULE_MAINTENANCE and self._clock is None:
            unchecked.append(
                UncheckedRule(
                    rule=_RULE_MAINTENANCE_SLOT,
                    reason="no clock configured, so scheduled_for is not checked",
                )
            )
        return unchecked

    def _build(
        self,
        *,
        request: DecisionRequest,
        outcome: DecisionOutcome,
        violations: list[ConstraintViolation],
    ) -> tuple[DecisionResult, DecisionAuditRecord]:
        result = DecisionResult(
            request_id=request.request_id,
            proposal_id=request.proposal.proposal_id,
            outcome=outcome,
            violations=violations,
            not_checked=self._not_checkable(request),
            engine_version=_ENGINE_VERSION,
        )
        audit = DecisionAuditRecord.from_result(
            result,
            snapshot_id=request.state.snapshot_id,
            action=request.proposal.action,
            domain=request.proposal.domain,
            risk_level=request.proposal.risk_level.value,
            trace_id=request.trace_id,
        )
        _audit_logger.info(json.dumps(audit.to_log_dict(), sort_keys=True))
        return result, audit

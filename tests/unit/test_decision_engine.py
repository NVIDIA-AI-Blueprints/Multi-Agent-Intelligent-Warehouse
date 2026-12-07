# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Unit tests for DecisionEngine.

Covers:
  - READ_ONLY proposals are APPROVED immediately
  - LOW risk + requires_approval=False → APPROVED
  - MEDIUM risk → REQUIRES_HUMAN_APPROVAL
  - HIGH risk → REQUIRES_HUMAN_APPROVAL
  - requires_approval=True (any risk) → REQUIRES_HUMAN_APPROVAL
  - Stale equipment state → REQUIRES_FRESH_STATE
  - Absent equipment state + asset_id → REQUIRES_FRESH_STATE
  - Asset not found in snapshot → REJECTED
  - Asset found → passes freshness gate, proceeds to approval rule
  - DecisionAuditRecord: fields, to_log_dict, logged once per evaluation
  - DecisionRequest: construction and field access
  - DecisionResult: construction and field access

All tests are synchronous (DecisionEngine.evaluate is not async).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from maiw_decision import (
    ConstraintViolation,
    DecisionAuditRecord,
    DecisionEngine,
    DecisionOutcome,
    DecisionRequest,
    DecisionResult,
)
from maiw_decision.proposal import ActionProposal, RiskLevel
from maiw_state import (
    EquipmentAssetSummary,
    EquipmentState,
    StateFreshness,
    WarehouseState,
    WarehouseStateSnapshot,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_snapshot(
    *,
    warehouse_id: str = "wh-1",
    with_equipment: bool = False,
    equipment_stale: bool = False,
    assets: list[EquipmentAssetSummary] | None = None,
) -> WarehouseStateSnapshot:
    equipment = None
    if with_equipment:
        if equipment_stale:
            old_ts = datetime.now(timezone.utc) - timedelta(seconds=60)
            freshness = StateFreshness.from_observed_at(old_ts, stale_after_ms=30_000)
        else:
            freshness = StateFreshness.now()
        equipment = EquipmentState(
            warehouse_id=warehouse_id,
            assets=assets or [],
            total_count=len(assets or []),
            freshness=freshness,
        )
    state = WarehouseState(
        warehouse_id=warehouse_id,
        observed_at=datetime.now(timezone.utc),
        equipment=equipment,
    )
    return WarehouseStateSnapshot.seal(state)


_FL_001 = EquipmentAssetSummary(
    asset_id="FL-001",
    equipment_type="forklift",
    model="FL-3000",
    zone="ZONE-A",
    status="available",
)


def _make_proposal(
    *,
    action: str = "assign_equipment",
    domain: str = "equipment",
    risk_level: RiskLevel = RiskLevel.MEDIUM,
    requires_approval: bool = True,
    parameters: dict | None = None,
) -> ActionProposal:
    return ActionProposal(
        action=action,
        domain=domain,
        risk_level=risk_level,
        requires_approval=requires_approval,
        parameters=parameters or {},
        reason="test",
        requested_by="test-agent",
    )


def _make_request(
    proposal: ActionProposal,
    snapshot: WarehouseStateSnapshot,
    *,
    trace_id: str | None = None,
) -> DecisionRequest:
    return DecisionRequest(
        proposal=proposal,
        state=snapshot,
        trace_id=trace_id,
    )


# ---------------------------------------------------------------------------
# READ_ONLY bypass
# ---------------------------------------------------------------------------


class TestReadOnlyBypass:
    def test_read_only_is_approved(self):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            action="get_equipment_status",
            risk_level=RiskLevel.READ_ONLY,
            requires_approval=False,
            parameters={},
        )
        req = _make_request(proposal, snap)
        result, audit = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.APPROVED
        assert result.violations == []

    def test_read_only_audit_has_correct_fields(self):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            action="get_equipment_status",
            risk_level=RiskLevel.READ_ONLY,
            requires_approval=False,
        )
        req = _make_request(proposal, snap, trace_id="trace-001")
        result, audit = engine.evaluate(req)
        assert audit.outcome == DecisionOutcome.APPROVED
        assert audit.trace_id == "trace-001"
        assert audit.action == "get_equipment_status"


# ---------------------------------------------------------------------------
# LOW risk
# ---------------------------------------------------------------------------


class TestLowRisk:
    def test_low_risk_no_approval_approved(self):
        engine = DecisionEngine()
        # Every rule that applies can run: an asset_id, found in fresh state.
        # Without an asset_id see TestNotCheckedRules.
        snap = _make_snapshot(with_equipment=True, assets=[_FL_001])
        proposal = _make_proposal(
            risk_level=RiskLevel.LOW,
            requires_approval=False,
            parameters={"asset_id": "FL-001"},
        )
        req = _make_request(proposal, snap)
        result, audit = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.APPROVED

    def test_low_risk_with_approval_requires_human(self):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            risk_level=RiskLevel.LOW,
            requires_approval=True,
            parameters={},
        )
        req = _make_request(proposal, snap)
        result, audit = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL


# ---------------------------------------------------------------------------
# MEDIUM / HIGH / CRITICAL
# ---------------------------------------------------------------------------


class TestHighRisk:
    @pytest.mark.parametrize(
        "risk", [RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]
    )
    def test_medium_high_critical_requires_human_approval(self, risk):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            risk_level=risk,
            requires_approval=True,
            parameters={},
        )
        req = _make_request(proposal, snap)
        result, audit = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL
        assert len(result.violations) >= 1

    def test_medium_with_asset_requires_human_approval(self):
        asset = EquipmentAssetSummary(
            asset_id="FL-001",
            equipment_type="forklift",
            model="M",
            zone="A",
            status="available",
        )
        snap = _make_snapshot(with_equipment=True, assets=[asset])
        proposal = _make_proposal(
            risk_level=RiskLevel.MEDIUM,
            requires_approval=True,
            parameters={"asset_id": "FL-001"},
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL


# ---------------------------------------------------------------------------
# Freshness checks
# ---------------------------------------------------------------------------


class TestFreshnessChecks:
    def test_absent_equipment_state_with_asset_id_requires_fresh(self):
        snap = _make_snapshot(with_equipment=False)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.MEDIUM,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REQUIRES_FRESH_STATE
        assert any(v.rule == "state.equipment_absent" for v in result.violations)

    def test_stale_equipment_state_requires_fresh(self):
        snap = _make_snapshot(with_equipment=True, equipment_stale=True)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.MEDIUM,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REQUIRES_FRESH_STATE
        assert any(v.rule == "state.equipment_stale" for v in result.violations)

    def test_no_asset_id_skips_freshness_check(self):
        snap = _make_snapshot(with_equipment=False)
        proposal = _make_proposal(
            parameters={},
            risk_level=RiskLevel.MEDIUM,
            requires_approval=True,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        # No asset_id → freshness not checked → falls through to approval rule
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL

    def _snapshot_read_seconds_ago(self, seconds: int) -> WarehouseStateSnapshot:
        """Equipment state that was fresh when read, *seconds* ago."""
        freshness = StateFreshness.now(stale_after_ms=30_000).model_copy(
            update={
                "observed_at": datetime.now(timezone.utc) - timedelta(seconds=seconds)
            }
        )
        assert freshness.stale is False and freshness.age_ms == 0
        asset = EquipmentAssetSummary(
            asset_id="FL-001",
            equipment_type="forklift",
            model="FL-3000",
            zone="ZONE-A",
            status="available",
        )
        equipment = EquipmentState(
            warehouse_id="wh-1", assets=[asset], total_count=1, freshness=freshness
        )
        state = WarehouseState(
            warehouse_id="wh-1",
            observed_at=freshness.observed_at,
            equipment=equipment,
        )
        return WarehouseStateSnapshot.seal(state)

    def test_auto_approvable_write_with_aged_state_is_blocked(self):
        # Read 60 s ago with a 30 s threshold: fresh at read time, stale now.
        # Nobody reviews an auto-approved write, so the age is rechecked.
        snap = self._snapshot_read_seconds_ago(60)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.LOW,
            requires_approval=False,
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.REQUIRES_FRESH_STATE
        (violation,) = [
            v for v in result.violations if v.rule == "state.equipment_stale"
        ]
        assert violation.details["age_ms"] >= 60_000
        assert violation.details["observed_at_basis"] == "read"

    def test_auto_approvable_write_with_recent_state_is_approved(self):
        snap = self._snapshot_read_seconds_ago(5)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.LOW,
            requires_approval=False,
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.APPROVED

    def test_write_that_needs_a_human_is_not_blocked_by_state_age(self):
        # The approval path reads state again, so age since the first read
        # does not block the approval request.
        snap = self._snapshot_read_seconds_ago(60)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"}, risk_level=RiskLevel.MEDIUM
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL

    def test_stored_stale_flag_still_blocks_a_write_that_needs_a_human(self):
        snap = _make_snapshot(
            with_equipment=True, assets=[_FL_001], equipment_stale=True
        )
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"}, risk_level=RiskLevel.MEDIUM
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.REQUIRES_FRESH_STATE

    def test_recently_read_state_passes_freshness(self):
        snap = self._snapshot_read_seconds_ago(5)
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"}, risk_level=RiskLevel.MEDIUM
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL


# ---------------------------------------------------------------------------
# Asset not found → REJECTED
# ---------------------------------------------------------------------------


class TestAssetNotFound:
    def test_asset_not_in_snapshot_rejected(self):
        snap = _make_snapshot(with_equipment=True, assets=[])
        proposal = _make_proposal(
            parameters={"asset_id": "FL-MISSING"},
            risk_level=RiskLevel.MEDIUM,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, audit = engine.evaluate(req)
        assert result.outcome == DecisionOutcome.REJECTED
        assert any(v.rule == "equipment.asset_not_found" for v in result.violations)
        assert audit.outcome == DecisionOutcome.REJECTED

    def test_asset_found_proceeds_past_asset_check(self):
        asset = EquipmentAssetSummary(
            asset_id="FL-001",
            equipment_type="forklift",
            model="M",
            zone="A",
            status="available",
        )
        snap = _make_snapshot(with_equipment=True, assets=[asset])
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.MEDIUM,
            requires_approval=True,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        # Asset found; outcome determined by risk/approval rule
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL


# ---------------------------------------------------------------------------
# DecisionAuditRecord
# ---------------------------------------------------------------------------


class TestDecisionAuditRecord:
    def test_from_result_fields(self):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            risk_level=RiskLevel.MEDIUM,
            requires_approval=True,
            parameters={},
        )
        req = _make_request(proposal, snap, trace_id="t-xyz")
        result, audit = engine.evaluate(req)
        assert audit.result_id == result.result_id
        assert audit.proposal_id == result.proposal_id
        assert audit.snapshot_id == snap.snapshot_id
        assert audit.domain == "equipment"
        assert audit.risk_level == "medium"
        assert audit.trace_id == "t-xyz"
        assert audit.engine_version == engine.version

    def test_to_log_dict_has_event_key(self):
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(risk_level=RiskLevel.MEDIUM, parameters={})
        req = _make_request(proposal, snap)
        _, audit = engine.evaluate(req)
        d = audit.to_log_dict()
        assert d["event"] == "decision_engine.evaluation"
        assert "outcome" in d
        assert "proposal_id" in d
        assert "snapshot_id" in d

    def test_violation_rules_in_log_dict(self):
        snap = _make_snapshot(with_equipment=True, assets=[])
        proposal = _make_proposal(
            parameters={"asset_id": "FL-MISSING"},
            risk_level=RiskLevel.MEDIUM,
        )
        req = _make_request(proposal, snap)
        engine = DecisionEngine()
        _, audit = engine.evaluate(req)
        d = audit.to_log_dict()
        assert "equipment.asset_not_found" in d["violation_rules"]
        assert d["violation_count"] == 1


def _audit_lines(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "maiw_decision.audit"
    ]


class TestDecisionAuditRecordIsLogged:
    """Every evaluation logs its audit record, whatever the caller does with it.

    Callers in the shipped app discard the returned record, so the engine
    itself must emit it for a decision to be reviewable after the run
    (issue #352).
    """

    def test_evaluate_logs_exactly_one_record(self, caplog):
        caplog.set_level(logging.INFO, logger="maiw_decision.audit")
        engine = DecisionEngine()
        proposal = _make_proposal(risk_level=RiskLevel.MEDIUM, parameters={})
        _, audit = engine.evaluate(
            _make_request(proposal, _make_snapshot(), trace_id="t-log")
        )
        lines = _audit_lines(caplog)
        assert lines == [json.loads(json.dumps(audit.to_log_dict()))]
        assert lines[0]["event"] == "decision_engine.evaluation"
        assert lines[0]["engine_version"] == engine.version
        assert lines[0]["trace_id"] == "t-log"

    def test_rejection_is_logged_with_its_rules(self, caplog):
        caplog.set_level(logging.INFO, logger="maiw_decision.audit")
        proposal = _make_proposal(
            parameters={"asset_id": "FL-MISSING"}, risk_level=RiskLevel.MEDIUM
        )
        DecisionEngine().evaluate(
            _make_request(proposal, _make_snapshot(with_equipment=True, assets=[]))
        )
        (line,) = _audit_lines(caplog)
        assert line["outcome"] == DecisionOutcome.REJECTED.value
        assert line["violation_rules"] == ["equipment.asset_not_found"]

    def test_authorize_with_approval_logs_its_record(self, caplog):
        from maiw_decision.approval import InMemoryApprovalStore

        caplog.set_level(logging.INFO, logger="maiw_decision.audit")
        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            risk_level=RiskLevel.MEDIUM, requires_approval=True, parameters={}
        )
        first, _ = engine.evaluate(_make_request(proposal, snap))
        store = InMemoryApprovalStore()
        record = store.create(
            proposal_id=proposal.proposal_id, decision_id=first.result_id
        )
        approval = store.approve(record.approval_id, approved_by="supervisor")
        caplog.clear()

        result, audit = engine.authorize_with_approval(
            _make_request(proposal, snap),
            approval,
            expected_decision_id=first.result_id,
        )
        assert result.outcome == DecisionOutcome.APPROVED
        (line,) = _audit_lines(caplog)
        assert line["result_id"] == audit.result_id
        assert line["outcome"] == DecisionOutcome.APPROVED.value


# ---------------------------------------------------------------------------
# Rules that could not be checked are listed on the result
# ---------------------------------------------------------------------------


def _not_checked(result: DecisionResult) -> list[str]:
    return [u.rule for u in result.not_checked]


class TestNotCheckedRules:
    def test_fully_checked_equipment_proposal_lists_nothing(self):
        snap = _make_snapshot(with_equipment=True, assets=[_FL_001])
        proposal = _make_proposal(
            parameters={"asset_id": "FL-001"},
            risk_level=RiskLevel.LOW,
            requires_approval=False,
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert result.outcome == DecisionOutcome.APPROVED
        assert result.not_checked == []

    def test_read_only_lists_that_no_rule_ran(self):
        proposal = _make_proposal(
            risk_level=RiskLevel.READ_ONLY, requires_approval=False
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, _make_snapshot()))
        assert result.outcome == DecisionOutcome.APPROVED
        assert _not_checked(result) == ["decision.all_rules"]
        assert "read_only" in result.not_checked[0].reason

    def test_non_equipment_domain_lists_missing_state_rules(self):
        proposal = _make_proposal(
            action="warehouse.labor.allocate",
            domain="labor",
            risk_level=RiskLevel.MEDIUM,
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, _make_snapshot()))
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL
        assert _not_checked(result) == ["state.domain_rules"]

    def test_equipment_without_asset_id_lists_freshness_and_existence(self):
        proposal = _make_proposal(parameters={}, risk_level=RiskLevel.MEDIUM)
        result, _ = DecisionEngine().evaluate(_make_request(proposal, _make_snapshot()))
        # Outcome unchanged for a proposal that already needs a human.
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL
        assert _not_checked(result) == [
            "state.equipment_freshness",
            "equipment.asset_exists",
        ]

    def test_low_risk_without_asset_id_is_not_auto_approved(self):
        proposal = _make_proposal(
            parameters={}, risk_level=RiskLevel.LOW, requires_approval=False
        )
        result, _ = DecisionEngine().evaluate(_make_request(proposal, _make_snapshot()))
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL
        (violation,) = result.violations
        assert violation.rule == "approval.required_unchecked"
        assert violation.details["not_checked"] == [
            "state.equipment_freshness",
            "equipment.asset_exists",
        ]

    def test_maintenance_without_clock_lists_the_slot_check(self):
        proposal = _make_proposal(
            action="warehouse.equipment.schedule_maintenance",
            parameters={"asset_id": "FL-001", "scheduled_for": "2020-01-01T00:00"},
            risk_level=RiskLevel.LOW,
            requires_approval=False,
        )
        snap = _make_snapshot(with_equipment=True, assets=[_FL_001])

        result, _ = DecisionEngine().evaluate(_make_request(proposal, snap))
        assert _not_checked(result) == ["maintenance.scheduled_for"]
        assert result.outcome == DecisionOutcome.REQUIRES_HUMAN_APPROVAL

        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)  # noqa: E731
        result, _ = DecisionEngine(clock=clock).evaluate(_make_request(proposal, snap))
        assert result.not_checked == []
        assert result.outcome == DecisionOutcome.REJECTED

    def test_approval_covers_rules_that_could_not_be_checked(self):
        from maiw_decision.approval import InMemoryApprovalStore

        engine = DecisionEngine()
        snap = _make_snapshot()
        proposal = _make_proposal(
            parameters={}, risk_level=RiskLevel.LOW, requires_approval=False
        )
        first, _ = engine.evaluate(_make_request(proposal, snap))
        store = InMemoryApprovalStore()
        record = store.create(
            proposal_id=proposal.proposal_id, decision_id=first.result_id
        )
        approval = store.approve(record.approval_id, approved_by="supervisor")

        result, _ = engine.authorize_with_approval(
            _make_request(proposal, snap),
            approval,
            expected_decision_id=first.result_id,
        )
        assert result.outcome == DecisionOutcome.APPROVED
        assert _not_checked(result) == _not_checked(first)

    def test_not_checked_rules_are_logged(self, caplog):
        caplog.set_level(logging.INFO, logger="maiw_decision.audit")
        proposal = _make_proposal(
            action="warehouse.labor.allocate",
            domain="labor",
            risk_level=RiskLevel.MEDIUM,
        )
        _, audit = DecisionEngine().evaluate(_make_request(proposal, _make_snapshot()))
        (line,) = _audit_lines(caplog)
        assert audit.not_checked_rules == ["state.domain_rules"]
        assert line["not_checked_rules"] == ["state.domain_rules"]


# ---------------------------------------------------------------------------
# DecisionRequest / DecisionResult construction
# ---------------------------------------------------------------------------


class TestModels:
    def test_decision_request_gets_unique_id(self):
        snap = _make_snapshot()
        proposal = _make_proposal(parameters={})
        r1 = DecisionRequest(proposal=proposal, state=snap)
        r2 = DecisionRequest(proposal=proposal, state=snap)
        assert r1.request_id != r2.request_id

    def test_decision_result_echoes_ids(self):
        snap = _make_snapshot()
        proposal = _make_proposal(parameters={})
        req = DecisionRequest(proposal=proposal, state=snap)
        engine = DecisionEngine()
        result, _ = engine.evaluate(req)
        assert result.request_id == req.request_id
        assert result.proposal_id == proposal.proposal_id

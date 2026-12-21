# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
Approval binding to the proposal's content.

An ApprovalRecord created with ``proposal_hash`` (ActionProposal.content_hash())
only authorizes a proposal whose action, domain and parameters still hash to
it. The record also keeps the snapshot_id the decision was evaluated on.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from maiw_decision.approval import InMemoryApprovalStore
from maiw_decision.engine import DecisionEngine
from maiw_decision.models import DecisionOutcome, DecisionRequest
from maiw_decision.proposal import ActionProposal, RiskLevel
from maiw_state.warehouse import WarehouseStateSnapshot


def _labor_proposal() -> ActionProposal:
    return ActionProposal.for_labor_allocate(
        task_id="T-BINDING-01",
        task_type="PICK",
        worker_ids=["W-001"],
        zone="ZONE-A",
        reason="binding test",
        requested_by="test",
    )


def _fresh_snapshot() -> WarehouseStateSnapshot:
    from maiw_state import WarehouseState

    state = WarehouseState(
        warehouse_id="DC-TEST", observed_at=datetime.now(timezone.utc)
    )
    return WarehouseStateSnapshot.seal(state)


def _approved_record(store: InMemoryApprovalStore, proposal: ActionProposal):
    record = store.create(
        proposal_id=proposal.proposal_id,
        decision_id="D-1",
        proposal_hash=proposal.content_hash(),
        snapshot_id="SNAP-1",
    )
    store.approve(record.approval_id, approved_by="ops-lead")
    return record


class TestContentHash:
    def test_stable_across_json_round_trip(self):
        proposal = _labor_proposal()
        restored = ActionProposal.model_validate(proposal.model_dump(mode="json"))
        assert restored.content_hash() == proposal.content_hash()

    def test_changes_with_parameters(self):
        proposal = _labor_proposal()
        before = proposal.content_hash()
        proposal.parameters["zone"] = "ZONE-B"
        assert proposal.content_hash() != before

    def test_changes_with_action(self):
        proposal = _labor_proposal()
        before = proposal.content_hash()
        proposal.action = "warehouse.labor.release"
        assert proposal.content_hash() != before

    @pytest.mark.parametrize(
        "field, value",
        [
            ("idempotency_key", "other-key"),
            ("risk_level", RiskLevel.LOW),
            ("requires_approval", False),
        ],
    )
    def test_changes_with_gating_and_dedup_fields(self, field, value):
        proposal = _labor_proposal()
        before = proposal.content_hash()
        setattr(proposal, field, value)
        assert proposal.content_hash() != before


class TestStoreRecordsBinding:
    def test_create_stores_hash_and_snapshot(self):
        proposal = _labor_proposal()
        store = InMemoryApprovalStore()
        record = store.create(
            proposal_id=proposal.proposal_id,
            decision_id="D-1",
            proposal_hash=proposal.content_hash(),
            snapshot_id="SNAP-1",
        )
        assert record.proposal_hash == proposal.content_hash()
        assert record.snapshot_id == "SNAP-1"

    def test_create_without_binding_leaves_fields_unset(self):
        record = InMemoryApprovalStore().create(proposal_id="P-1", decision_id="D-1")
        assert record.proposal_hash is None
        assert record.snapshot_id is None


class TestEngineEnforcesHash:
    def test_unchanged_proposal_is_authorized(self):
        proposal = _labor_proposal()
        record = _approved_record(InMemoryApprovalStore(), proposal)
        request = DecisionRequest(
            proposal=proposal, state=_fresh_snapshot(), requested_by="ops-lead"
        )
        result, _ = DecisionEngine().authorize_with_approval(
            request, record, expected_decision_id="D-1"
        )
        assert result.outcome == DecisionOutcome.APPROVED

    def test_parameters_changed_after_approval_is_rejected(self):
        proposal = _labor_proposal()
        record = _approved_record(InMemoryApprovalStore(), proposal)
        proposal.parameters["worker_ids"] = ["W-001", "W-002", "W-003"]
        request = DecisionRequest(
            proposal=proposal, state=_fresh_snapshot(), requested_by="ops-lead"
        )
        result, _ = DecisionEngine().authorize_with_approval(
            request, record, expected_decision_id="D-1"
        )
        assert result.outcome == DecisionOutcome.REJECTED
        assert [v.rule for v in result.violations] == ["approval.proposal_changed"]

    @pytest.mark.parametrize(
        "field, value",
        [
            ("idempotency_key", "second-write-key"),
            ("risk_level", RiskLevel.LOW),
            ("requires_approval", False),
        ],
    )
    def test_gating_or_dedup_field_changed_after_approval_is_rejected(
        self, field, value
    ):
        proposal = _labor_proposal()
        record = _approved_record(InMemoryApprovalStore(), proposal)
        setattr(proposal, field, value)
        request = DecisionRequest(
            proposal=proposal, state=_fresh_snapshot(), requested_by="ops-lead"
        )
        result, _ = DecisionEngine().authorize_with_approval(
            request, record, expected_decision_id="D-1"
        )
        assert result.outcome == DecisionOutcome.REJECTED
        assert [v.rule for v in result.violations] == ["approval.proposal_changed"]

    def test_same_proposal_id_different_content_is_rejected(self):
        proposal = _labor_proposal()
        record = _approved_record(InMemoryApprovalStore(), proposal)
        other = proposal.model_copy(
            update={"parameters": {**proposal.parameters, "zone": "ZONE-Z"}}
        )
        assert other.proposal_id == proposal.proposal_id
        request = DecisionRequest(
            proposal=other, state=_fresh_snapshot(), requested_by="ops-lead"
        )
        result, _ = DecisionEngine().authorize_with_approval(
            request, record, expected_decision_id="D-1"
        )
        assert result.outcome == DecisionOutcome.REJECTED
        assert [v.rule for v in result.violations] == ["approval.proposal_changed"]

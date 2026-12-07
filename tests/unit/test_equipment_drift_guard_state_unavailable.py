# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
EquipmentActionExecutor's state-drift guard (guard 5) must fail closed: when a
state provider is configured but the asset state cannot be read, no write is
sent and the result is a typed FAILED / NOT_DISPATCHED.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from maiw_contracts.equipment import EquipmentExecuteAssignResult
from maiw_decision.models import DecisionOutcome, DecisionResult
from maiw_decision.proposal import ActionProposal
from maiw_execution import (
    EquipmentActionExecutor,
    ExecutionOutcome,
    ExecutionRegistry,
)


def _proposal(idempotency_key: str | None = None) -> ActionProposal:
    return ActionProposal.for_equipment_assign(
        asset_id="FL-001",
        assignee="worker-42",
        assignment_type="task",
        task_id="T-1",
        duration_hours=4,
        notes="test",
        reason="test",
        requested_by="worker-42",
        idempotency_key=idempotency_key,
    )


def _decision(proposal: ActionProposal) -> DecisionResult:
    return DecisionResult(
        request_id="req-1",
        proposal_id=proposal.proposal_id,
        outcome=DecisionOutcome.APPROVED,
        evaluated_at=datetime.now(timezone.utc),
    )


def _assign_skill() -> MagicMock:
    skill = MagicMock()
    skill.execute = AsyncMock(
        return_value=EquipmentExecuteAssignResult(
            assignment_id=42,
            success=True,
            proposal_id="p-1",
            decision_id="d-1",
            source="mock",
            message="ok",
        )
    )
    return skill


def _failing_provider(exc: Exception) -> MagicMock:
    provider = MagicMock()
    provider.get_state = AsyncMock(side_effect=exc)
    return provider


@pytest.mark.parametrize(
    "exc", [ConnectionError("down"), TimeoutError("slow"), RuntimeError("boom")]
)
def test_unreadable_state_refuses_the_write(exc):
    skill = _assign_skill()
    proposal = _proposal()
    executor = EquipmentActionExecutor(
        assign_skill=skill, state_provider=_failing_provider(exc)
    )

    result = asyncio.run(executor.execute(proposal, _decision(proposal)))

    assert result.outcome == ExecutionOutcome.FAILED
    assert result.error_code == "NOT_DISPATCHED"
    assert result.dispatch_status == "not_dispatched"
    assert result.physical_mutation_occurred is False
    assert "FL-001" in (result.error_message or "")
    skill.execute.assert_not_called()


def test_refused_write_leaves_no_registry_entry():
    skill = _assign_skill()
    proposal = _proposal()
    provider = _failing_provider(TimeoutError("slow"))
    executor = EquipmentActionExecutor(
        assign_skill=skill, state_provider=provider, registry=ExecutionRegistry()
    )
    decision = _decision(proposal)

    first = asyncio.run(executor.execute(proposal, decision))
    assert first.outcome == ExecutionOutcome.FAILED

    # The state read recovers: the same proposal can now be written.
    provider.get_state = AsyncMock(return_value=MagicMock(equipment=None))
    second = asyncio.run(executor.execute(proposal, decision))
    assert second.outcome == ExecutionOutcome.EXECUTED
    skill.execute.assert_called_once()


def test_retry_of_an_executed_key_replays_while_state_is_unreadable():
    skill = _assign_skill()
    proposal = _proposal("key-1")
    provider = MagicMock()
    provider.get_state = AsyncMock(return_value=MagicMock(equipment=None))
    executor = EquipmentActionExecutor(
        assign_skill=skill, state_provider=provider, registry=ExecutionRegistry()
    )
    decision = _decision(proposal)

    first = asyncio.run(executor.execute(proposal, decision))
    assert first.outcome == ExecutionOutcome.EXECUTED

    # State becomes unreadable; the retry with the same key still replays.
    provider.get_state = AsyncMock(side_effect=TimeoutError("slow"))
    retry = asyncio.run(executor.execute(proposal, decision))

    assert retry.outcome == ExecutionOutcome.NO_OP
    assert retry.backend_response["replayed"] is True
    assert retry.backend_response["original_execution_id"] == first.execution_id
    skill.execute.assert_called_once()


def test_without_a_state_provider_the_guard_is_skipped():
    skill = _assign_skill()
    proposal = _proposal()
    executor = EquipmentActionExecutor(assign_skill=skill)

    result = asyncio.run(executor.execute(proposal, _decision(proposal)))

    assert result.outcome == ExecutionOutcome.EXECUTED
    skill.execute.assert_called_once()

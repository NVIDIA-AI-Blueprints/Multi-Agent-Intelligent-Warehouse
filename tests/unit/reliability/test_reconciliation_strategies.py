# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
Postcondition rules of the API reconciliation strategies (maiw_api.reconciliation).

A strategy may only say CONFIRMED_NOT_EXECUTED or CONFIRMED_EXECUTED when the
state it read shows it.  Missing evidence is INDETERMINATE.
"""

from __future__ import annotations

import pytest

from maiw_api.reconciliation import (
    EquipmentReconciliationStrategy,
    LaborReconciliationStrategy,
    WaveReconciliationStrategy,
)
from maiw_execution import ExecutionIntent, ReconciliationOutcome

EXECUTED = ReconciliationOutcome.CONFIRMED_EXECUTED
NOT_EXECUTED = ReconciliationOutcome.CONFIRMED_NOT_EXECUTED
INDETERMINATE = ReconciliationOutcome.INDETERMINATE


def _intent(capability: str, target: str, effect: dict) -> ExecutionIntent:
    return ExecutionIntent(
        capability=capability,
        proposal_id="prop-1",
        decision_id="dec-1",
        warehouse_id="DC-TEST",
        target=target,
        expected_effect=effect,
    )


# ── Equipment ──────────────────────────────────────────────────────────────────


def _equipment(effect_extra: dict, status: str) -> ReconciliationOutcome:
    effect = {"asset_id": "A1", "expected_status": "assigned"}
    effect.update(effect_extra)
    state = {"equipment": [{"asset_id": "A1", "status": status}]}
    return EquipmentReconciliationStrategy(None).check_postcondition(
        _intent("warehouse.equipment.assign", "A1", effect), state
    )


def test_equipment_status_differs_without_pre_status_is_indeterminate():
    assert _equipment({}, "maintenance") == INDETERMINATE


def test_equipment_status_equals_pre_status_is_not_executed():
    assert _equipment({"pre_status": "available"}, "available") == NOT_EXECUTED


def test_equipment_status_differs_from_pre_status_is_indeterminate():
    assert _equipment({"pre_status": "available"}, "maintenance") == INDETERMINATE


def test_equipment_intended_status_is_executed():
    assert _equipment({}, "assigned") == EXECUTED


# ── Labor ──────────────────────────────────────────────────────────────────────


def _labor(allocations: list[dict]) -> ReconciliationOutcome:
    effect = {"task_id": "T1", "expected_task_status": "in_progress"}
    return LaborReconciliationStrategy(None).check_postcondition(
        _intent("warehouse.labor.allocate", "T1", effect),
        {"allocations": allocations},
    )


def test_labor_missing_allocation_is_indeterminate():
    assert _labor([{"task_id": "T2", "status": "in_progress"}]) == INDETERMINATE
    assert _labor([]) == INDETERMINATE


def test_labor_in_progress_is_executed():
    assert _labor([{"task_id": "T1", "status": "in_progress"}]) == EXECUTED


def test_labor_listed_but_not_in_progress_is_not_executed():
    assert _labor([{"task_id": "T1", "status": "pending"}]) == NOT_EXECUTED


# ── Wave ───────────────────────────────────────────────────────────────────────


def _wave(tasks: list[dict]) -> ReconciliationOutcome:
    effect = {"wave_id": None, "zone": "Z1", "expected_priority": "high"}
    return WaveReconciliationStrategy(None).check_postcondition(
        _intent("warehouse.wave.reprioritize", "Z1", effect), {"tasks": tasks}
    )


def _task(priority: str, status: str = "pending", zone: str = "Z1") -> dict:
    return {"zone": zone, "status": status, "priority": priority}


def test_wave_one_matching_task_of_several_is_indeterminate():
    assert _wave([_task("high"), _task("low"), _task("low")]) == INDETERMINATE


def test_wave_all_tasks_with_intended_priority_is_executed():
    assert _wave([_task("high"), _task("high")]) == EXECUTED


def test_wave_no_task_with_intended_priority_is_not_executed():
    assert _wave([_task("low"), _task("medium")]) == NOT_EXECUTED


def test_wave_closed_and_other_zone_tasks_are_ignored():
    tasks = [
        _task("high"),
        _task("low", status="completed"),
        _task("low", zone="Z2"),
    ]
    assert _wave(tasks) == EXECUTED


def test_wave_status_the_writer_does_not_touch_is_ignored():
    # The writer updates only OPEN_TASK_STATUSES, so a task in any other status
    # (here "blocked") keeps its old priority after a successful write. It must
    # not turn a fully applied write into a partial one.
    tasks = [_task("high"), _task("low", status="blocked")]
    assert _wave(tasks) == EXECUTED


def test_wave_open_statuses_are_the_writers():
    from mcp_servers.wave.adapters import postgres_backend

    from maiw_contracts.wave import OPEN_TASK_STATUSES

    assert postgres_backend.OPEN_TASK_STATUSES is OPEN_TASK_STATUSES


def test_wave_no_open_task_is_indeterminate():
    assert _wave([_task("high", status="completed")]) == INDETERMINATE

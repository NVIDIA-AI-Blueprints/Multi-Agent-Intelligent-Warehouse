# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
/demo/approve only executes the proposal that was approved.

The approval record created for a pending proposal is bound to a hash of the
proposal's action, domain and parameters, and records the snapshot the
decision was evaluated on. If the stored proposal changes before the operator
approves, /demo/approve rejects it (``approval.proposal_changed``) and
nothing is written.

Drives the canonical shipped app ``maiw_api.app:app`` in demo mode, like
test_demo_maintenance_late_approval.py.
"""

from __future__ import annotations

import json
import secrets

import pytest

from tests.api.canonical_harness import (
    FakeNIM,
    canonical_env,
    install_gateway,
    running_canonical_app,
)

SCENARIO = "healthy_baseline"
TARGET = "agv-000"
OTHER = "agv-001"


def _assessment() -> str:
    return json.dumps(
        {
            "summary": f"Inspect {TARGET} before the next wave",
            "recommendations": [
                {
                    "domain": "equipment",
                    "capability": "warehouse.equipment.schedule_maintenance",
                    "target": TARGET,
                    "objective": f"Schedule preventive maintenance for {TARGET}",
                    "rationale": "Drive fault reported on the last shift",
                    "priority": "medium",
                    "subtype": None,
                }
            ],
        }
    )


@pytest.fixture
def demo_app_env(monkeypatch, tmp_path):
    import maiw_api.bootstrap as bootstrap
    from maiw_api.demo.controller import reset_demo_controller

    fake = FakeNIM(content=_assessment())
    canonical_env(monkeypatch, tmp_path, fake)
    monkeypatch.setenv("MAIW_DEMO_MODE", "true")
    monkeypatch.setenv("MAIW_DEPLOYMENT_PROFILE", "demo")
    monkeypatch.setenv("MAIW_OPERATOR_WRITE_TOKEN", secrets.token_hex(32))
    monkeypatch.setattr(bootstrap, "_DEMO_MODE", True)
    reset_demo_controller()
    install_gateway(fake)
    yield
    from maiw_models import reset_model_gateway

    reset_model_gateway()
    reset_demo_controller()
    fake.close()


async def _propose(client, ctrl) -> dict:
    r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/demo/analyze")
    assert r.status_code == 200, r.text
    statuses = [p["status"] for p in r.json()["proposal_results"]]
    assert statuses == ["requires_human_approval"], r.json()["proposal_results"]
    pending = ctrl.status()["pending_approvals"]
    assert len(pending) == 1, pending
    return pending[0]


async def test_approval_records_hash_and_snapshot(demo_app_env):
    from maiw_decision.proposal import ActionProposal

    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)
        approval = ctrl.approval_store.get(pending["approval_id"])
        proposal = ActionProposal.model_validate(pending["proposal_data"])
        assert approval.proposal_hash == proposal.content_hash()
        assert approval.snapshot_id


async def test_proposal_changed_after_decision_is_not_executed(demo_app_env):
    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)
        assert OTHER in ctrl.world.equipment
        before = {a: ctrl.world.equipment[a].status for a in (TARGET, OTHER)}

        # The stored proposal now names a different asset than the one decided on.
        stored = ctrl._pending_approvals[0]
        assert stored["pending_id"] == pending["pending_id"]
        stored["proposal_data"]["parameters"]["asset_id"] = OTHER

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is False
        assert body["status"] == "rejected"
        assert [v["rule"] for v in body["violations"]] == ["approval.proposal_changed"]
        assert {a: ctrl.world.equipment[a].status for a in (TARGET, OTHER)} == before


async def test_unchanged_proposal_executes(demo_app_env):
    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "executed", r.json()
        assert ctrl.world.equipment[TARGET].status == "maintenance"

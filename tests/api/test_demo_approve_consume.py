# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
/demo/approve consumes the approval before the write.

- An approval whose TTL passes after it was authorized is not consumed and
  nothing is executed (410).
- If the executor raises, the approval is still CONSUMED, never left APPROVED,
  and the outcome is recorded as ``execution_error``.
- The happy path consumes the approval and executes as before.

Drives the canonical shipped app ``maiw_api.app:app`` in demo mode, like
test_demo_maintenance_late_approval.py.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone

import pytest

from tests.api.canonical_harness import (
    FakeNIM,
    canonical_env,
    install_gateway,
    running_canonical_app,
)

SCENARIO = "healthy_baseline"
TARGET = "agv-000"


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


async def test_approval_expiring_after_authorization_is_not_executed(
    demo_app_env, monkeypatch
):
    from maiw_decision.models import ApprovalState

    async with running_canonical_app() as (app, client):
        runtime = app.state.runtime
        ctrl = runtime.demo_controller
        pending = await _propose(client, ctrl)
        approval = ctrl.approval_store.get(pending["approval_id"])
        status_before = ctrl.world.equipment[TARGET].status

        calls = []

        async def _execute(*args, **kwargs):
            calls.append(args)
            raise AssertionError("executor must not run")

        monkeypatch.setattr(runtime.equipment_executor, "execute", _execute)

        # The TTL runs out while the handler awaits, after authorization.
        publish_approve = ctrl.bus.publish_approve

        async def _publish_approve(*args, **kwargs):
            approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            return await publish_approve(*args, **kwargs)

        monkeypatch.setattr(ctrl.bus, "publish_approve", _publish_approve)

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 410, r.text
        assert calls == []
        assert approval.state == ApprovalState.EXPIRED
        assert ctrl._pending_approval_outcomes[pending["pending_id"]] == "expired"
        assert ctrl.world.equipment[TARGET].status == status_before


async def test_execution_error_leaves_the_approval_consumed(demo_app_env, monkeypatch):
    from maiw_decision.models import ApprovalState

    async with running_canonical_app() as (app, client):
        runtime = app.state.runtime
        ctrl = runtime.demo_controller
        pending = await _propose(client, ctrl)
        approval = ctrl.approval_store.get(pending["approval_id"])

        async def _execute(*args, **kwargs):
            raise RuntimeError("executor exploded")

        monkeypatch.setattr(runtime.equipment_executor, "execute", _execute)

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "execution_error"
        assert approval.state == ApprovalState.CONSUMED
        assert ctrl.approval_store.consume(approval.approval_id) is None
        assert (
            ctrl._pending_approval_outcomes[pending["pending_id"]] == "execution_error"
        )


async def test_successful_approval_is_consumed_and_executed(demo_app_env):
    from maiw_decision.models import ApprovalState

    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)
        approval = ctrl.approval_store.get(pending["approval_id"])

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "executed", r.json()
        assert approval.state == ApprovalState.CONSUMED
        assert ctrl.world.equipment[TARGET].status == "maintenance"

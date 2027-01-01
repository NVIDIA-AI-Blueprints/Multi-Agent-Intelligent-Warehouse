# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
The demo router does not send unexpected exception text to the client.

When an executor, a proposal builder or the state provider raises something
unexpected, the text of that exception (paths, hosts, internal state) used to
go back in the response ``reason`` or in the event stream.  Now the API logs
the exception with its trace_id and the client gets a reason that points to
the log.  The builders' own ``ValueError`` refusals (no valid target, unknown
capability) are meant for the operator and still come through; see
test_demo_analyze_build_error.py.

Drives the canonical shipped app ``maiw_api.app:app`` in demo mode, like
test_demo_approve_consume.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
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
SECRET = "/srv/internal/secret-host:5432 password=hunter2"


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


def _drain(q: asyncio.Queue) -> str:
    events = []
    while not q.empty():
        ev = q.get_nowait()
        if ev is not None:
            events.append(f"{ev.message} {ev.detail}")
    return "\n".join(events)


async def test_execution_error_on_approve_is_logged_not_returned(
    demo_app_env, monkeypatch, caplog
):
    async with running_canonical_app() as (app, client):
        runtime = app.state.runtime
        ctrl = runtime.demo_controller
        r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
        assert r.status_code == 200, r.text
        r = await client.post("/api/v1/demo/analyze")
        assert r.status_code == 200, r.text
        pending = ctrl.status()["pending_approvals"]
        assert len(pending) == 1, pending

        async def _execute(*args, **kwargs):
            raise RuntimeError(SECRET)

        monkeypatch.setattr(runtime.equipment_executor, "execute", _execute)

        with caplog.at_level(logging.ERROR, logger="maiw_api.routers.demo"):
            r = await client.post(
                "/api/v1/demo/approve", json={"pending_id": pending[0]["pending_id"]}
            )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "execution_error"
    assert SECRET not in r.text
    assert "see the API log (trace_id=" in body["reason"]
    # The operator can still find the cause: it is in the API log.
    assert SECRET in caplog.text


async def test_unexpected_proposal_build_error_is_logged_not_returned(
    demo_app_env, monkeypatch, caplog
):
    import maiw_api.routers.demo as demo_mod

    async def _build(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(demo_mod, "_build_proposal", _build)

    async with running_canonical_app() as (_, client):
        r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
        assert r.status_code == 200, r.text
        with caplog.at_level(logging.ERROR, logger="maiw_api.routers.demo"):
            r = await client.post("/api/v1/demo/analyze")

    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    body = r.json()
    (failed,) = body["proposal_results"]
    assert failed["status"] == "error"
    assert "see the API log (trace_id=" in failed["reason"]
    (propose,) = [l for l in body["lifecycle"] if l["phase"] == "PROPOSE"]
    assert propose["reason"] == failed["reason"]
    assert SECRET in caplog.text


async def test_builder_value_error_still_reaches_the_operator(
    demo_app_env, monkeypatch
):
    import maiw_api.routers.demo as demo_mod

    async def _build(*args, **kwargs):
        raise ValueError("no valid (task, worker) pair for the recommendation")

    monkeypatch.setattr(demo_mod, "_build_proposal", _build)

    async with running_canonical_app() as (_, client):
        r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
        assert r.status_code == 200, r.text
        r = await client.post("/api/v1/demo/analyze")

    assert r.status_code == 200, r.text
    (failed,) = r.json()["proposal_results"]
    assert failed["reason"] == "no valid (task, worker) pair for the recommendation"


async def test_state_assembly_error_is_not_published(demo_app_env, monkeypatch, caplog):
    async with running_canonical_app() as (app, client):
        runtime = app.state.runtime
        ctrl = runtime.demo_controller
        r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
        assert r.status_code == 200, r.text

        async def _get_state(*args, **kwargs):
            raise RuntimeError(SECRET)

        monkeypatch.setattr(runtime.state_provider, "get_state", _get_state)
        q = ctrl.bus.subscribe()
        try:
            with caplog.at_level(logging.ERROR, logger="maiw_api.routers.demo"):
                r = await client.post("/api/v1/demo/analyze")
            published = _drain(q)
        finally:
            ctrl.bus.unsubscribe(q)

    assert r.status_code == 500, r.text
    assert SECRET not in r.text
    assert "State assembly failed" in published
    assert "See the API log (trace_id=" in published
    assert SECRET not in published
    assert SECRET in caplog.text

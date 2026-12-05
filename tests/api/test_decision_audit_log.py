# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
A governed decision in the shipped app leaves its DecisionAuditRecord in the log.

Issue #352: every caller discarded the record returned by
``DecisionEngine.evaluate()`` / ``authorize_with_approval()``, so nothing kept
the engine version or the evaluated snapshot id for review after a run. The
engine now logs each record as one JSON line on ``maiw_decision.audit``.

Checked on the canonical shipped app in demo mode (real lifespan, MCP servers,
DecisionEngine and executors; only the model's answer is scripted): one
analysis and its approval each log a record, and the records can be joined to
the pending approval and to each other by proposal id and decision id.
"""

from __future__ import annotations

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

LABOR = json.dumps(
    {
        "summary": "labor recommendation",
        "recommendations": [
            {
                "domain": "labor",
                "capability": "warehouse.labor.allocate",
                "target": "wave_pending_tasks",
                "objective": "Cover the at-risk pick wave",
                "rationale": "Two operators absent; carrier cutoff in 45 min",
                "priority": "high",
                "subtype": "task",
            }
        ],
    }
)


@pytest.fixture
def fake_nim():
    fake = FakeNIM(content=LABOR)
    yield fake
    fake.close()


@pytest.fixture
def demo_app_env(monkeypatch, tmp_path, fake_nim):
    import maiw_api.bootstrap as bootstrap
    from maiw_api.demo.controller import reset_demo_controller

    canonical_env(monkeypatch, tmp_path, fake_nim)
    monkeypatch.setenv("MAIW_DEMO_MODE", "true")
    monkeypatch.setenv("MAIW_DEPLOYMENT_PROFILE", "demo")
    monkeypatch.setenv("MAIW_OPERATOR_WRITE_TOKEN", secrets.token_hex(32))
    monkeypatch.setattr(bootstrap, "_DEMO_MODE", True)
    reset_demo_controller()
    install_gateway(fake_nim)
    yield
    from maiw_models import reset_model_gateway

    reset_model_gateway()
    reset_demo_controller()


def _audit_lines(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "maiw_decision.audit"
    ]


async def test_analyze_and_approve_each_log_their_audit_record(demo_app_env, caplog):
    from maiw_decision import DecisionEngine

    caplog.set_level(logging.INFO, logger="maiw_decision.audit")
    async with running_canonical_app() as (app, client):
        r = await client.post(f"/api/v1/demo/scenario/{SCENARIO}/start")
        assert r.status_code == 200, r.text
        caplog.clear()

        r = await client.post("/api/v1/demo/analyze")
        assert r.status_code == 200, r.text
        pending = app.state.runtime.demo_controller.status()["pending_approvals"]
        assert len(pending) == 1, pending
        (evaluated,) = _audit_lines(caplog)
        assert evaluated["event"] == "decision_engine.evaluation"
        assert evaluated["outcome"] == "requires_human_approval"
        assert evaluated["domain"] == "labor"
        assert evaluated["engine_version"] == DecisionEngine().version
        assert evaluated["snapshot_id"]
        assert evaluated["evaluated_at"]
        assert evaluated["result_id"] == pending[0]["decision_id"]
        caplog.clear()

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending[0]["pending_id"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "executed", r.json()
        (authorized,) = _audit_lines(caplog)
        assert authorized["outcome"] == "approved"
        assert authorized["proposal_id"] == evaluated["proposal_id"]
        assert authorized["engine_version"] == evaluated["engine_version"]
        assert authorized["trace_id"] == evaluated["trace_id"]

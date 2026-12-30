# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Hosted Nemotron 3.5 Super is the default Super deployment (2026-12-29).

Hosted Ultra began answering HTTP 404 "Function ... Not found for account" on
2026-12-29.  With Super disabled since the hosted Nemotron 3 Super retirement,
every HIGH-reasoning / CRITICAL-risk request (Demo Mode analysis included)
failed with 503 MODEL_UNAVAILABLE.  Super now defaults to
``nvidia/nemotron-3.5-super-vl-120b-a12b`` and is enabled.

Covered here, through the canonical app and its real
ModelGateway → DeploymentResolver → NIMProvider → NIMClient chain against a
local fake provider, plus the resolver and router directly:

* default routing: LOW → Lightning; MEDIUM, HIGH, CRITICAL → Super; judge →
  Ultra; Ultra is Super's fallback; Nemotron 3 Super stays selectable;
* the endpoint reports this deployment as
  ``private/nvidia/nemotron-3.5-super-120b-a12b``: exactly that identity is
  accepted (and cached), anything else is still MODEL_IDENTITY_MISMATCH, and
  the alias is not accepted for any other deployment;
* HIGH requests to this deployment send a 1024-token thinking budget; MEDIUM
  requests and Ultra (which rejects the field) send none.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from maiw_models import ModelRegistry, ModelRequest, ReasoningLevel, RiskLevel
from maiw_models.deployment import (
    APPROVED_DEPLOYMENTS,
    ApprovedDeployment,
    DeploymentResolver,
    default_resolver,
)
from maiw_models.errors import ModelIdentityMismatch
from maiw_models.router import ModelRouter
from tests.api.canonical_harness import (
    FakeNIM,
    canonical_env,
    install_gateway,
    running_canonical_app,
)

SUPER_35 = "nvidia/nemotron-3.5-super-vl-120b-a12b"
SUPER_35_REPORTED = "private/nvidia/nemotron-3.5-super-120b-a12b"
SUPER_3 = "nvidia/nemotron-3-super-120b-a12b"
ULTRA = "nvidia/nemotron-3-ultra-550b-a55b"
LIGHTNING = "nvidia/nemotron-3.5-lightning-30b-a3b"
_ROLE_ENVS = [
    f"NEMOTRON_{r}_{k}"
    for r in ("SUPER", "LIGHTNING", "NANO", "ULTRA", "NANO_OMNI")
    for k in ("MODEL", "ENABLED")
] + ["LLM_MODEL", "MAIW_NIM_MODEL", "LLM_REASONING_BUDGET"]


def _registry(env: dict[str, str] | None = None) -> ModelRegistry:
    clean = {k: v for k, v in os.environ.items() if k not in _ROLE_ENVS}
    clean.update(env or {})
    with patch.dict(os.environ, clean, clear=True):
        return ModelRegistry()


def _route(registry, reasoning, risk=RiskLevel.LOW, task="t"):
    return ModelRouter(registry).route(
        ModelRequest(
            task=task,
            messages=[{"role": "user", "content": "x"}],
            reasoning=reasoning,
            risk_level=risk,
        )
    )


# ── defaults and routing ─────────────────────────────────────────────────────


def test_super_defaults_to_hosted_nemotron_35_super():
    registry = _registry()
    enabled = {c.role: c.model_id for c in registry.all_enabled()}
    assert enabled == {"lightning": LIGHTNING, "super": SUPER_35, "ultra": ULTRA}
    assert default_resolver().generation_for(SUPER_35) == "nemotron-3.5"


@pytest.mark.parametrize(
    "reasoning, risk, task, role, model",
    [
        (ReasoningLevel.LOW, RiskLevel.LOW, "t", "lightning", LIGHTNING),
        (ReasoningLevel.MEDIUM, RiskLevel.LOW, "t", "super", SUPER_35),
        (ReasoningLevel.HIGH, RiskLevel.LOW, "t", "super", SUPER_35),
        (ReasoningLevel.LOW, RiskLevel.CRITICAL, "t", "super", SUPER_35),
        (ReasoningLevel.LOW, RiskLevel.LOW, "judge_answer", "ultra", ULTRA),
    ],
)
def test_default_routing(reasoning, risk, task, role, model):
    decision = _route(_registry(), reasoning, risk, task)
    assert (decision.selected_role, decision.selected_model_id) == (role, model)


def test_high_reasoning_has_no_fallback_from_super():
    decision = _route(_registry(), ReasoningLevel.HIGH)
    assert decision.fallback_from is None


def test_ultra_still_serves_high_when_super_is_disabled():
    decision = _route(
        _registry({"NEMOTRON_SUPER_ENABLED": "false"}), ReasoningLevel.HIGH
    )
    assert decision.selected_model_id == ULTRA
    assert decision.fallback_from == "super"


def test_self_hosted_nemotron_3_super_is_still_selectable():
    registry = _registry({"NEMOTRON_SUPER_MODEL": SUPER_3})
    decision = _route(registry, ReasoningLevel.HIGH)
    assert decision.selected_model_id == SUPER_3
    assert default_resolver().generation_for(SUPER_3) == "nemotron-3"


# ── resolver: reported identities and reasoning budgets ──────────────────────


def test_reported_identity_is_exact_and_per_deployment():
    resolver = default_resolver()
    resolved = resolver.resolve("super", SUPER_35)
    assert resolver.verify_response_identity(resolved, SUPER_35) is True
    assert resolver.verify_response_identity(resolved, SUPER_35_REPORTED) is True
    for reported in (
        SUPER_35_REPORTED.upper(),
        SUPER_35_REPORTED + " ",
        "private/" + SUPER_35,
        "private/nvidia/nemotron-3.5-super-120b-a12b-x",
        SUPER_3,
    ):
        with pytest.raises(ModelIdentityMismatch):
            resolver.verify_response_identity(resolved, reported)
    for role, model in (("ultra", ULTRA), ("super", SUPER_3)):
        other = resolver.resolve(role, model)
        with pytest.raises(ModelIdentityMismatch):
            resolver.verify_response_identity(other, SUPER_35_REPORTED)
    assert resolver.accepts_reported_identity(SUPER_35, SUPER_35_REPORTED)
    assert not resolver.accepts_reported_identity(ULTRA, SUPER_35_REPORTED)
    assert not resolver.accepts_reported_identity(SUPER_35, None)


def test_reported_identity_cannot_be_another_approved_model():
    entries = list(APPROVED_DEPLOYMENTS) + [
        ApprovedDeployment(
            role="lightning",
            model_id="example/approved-test-model",
            generation="nemotron-3.5",
            reported_ids=(ULTRA,),
        )
    ]
    with pytest.raises(ValueError, match="itself an approved model ID"):
        DeploymentResolver(entries)


@pytest.mark.parametrize("alias", ["", " padded", "padded "])
def test_reported_identity_must_be_a_clean_string(alias):
    entry = ApprovedDeployment(
        role="lightning",
        model_id="example/approved-test-model",
        generation="nemotron-3.5",
        reported_ids=(alias,),
    )
    with pytest.raises(ValueError, match="Invalid reported identity"):
        DeploymentResolver([entry])


def test_reasoning_budget_is_per_deployment():
    resolver = default_resolver()
    assert resolver.reasoning_budget_for(SUPER_35) == 1024
    assert resolver.reasoning_budget_for(ULTRA) == 0
    assert resolver.reasoning_budget_for(LIGHTNING) == 0
    assert resolver.reasoning_budget_for("unknown/model") == 0
    with pytest.raises(ValueError, match="Negative reasoning budget"):
        DeploymentResolver(
            [
                ApprovedDeployment(
                    role="lightning",
                    model_id="example/approved-test-model",
                    generation="nemotron-3.5",
                    reasoning_budget=-1,
                )
            ]
        )


# ── end to end through the canonical app ─────────────────────────────────────


@pytest.fixture
def fake():
    f = FakeNIM(content="answer-from {model} thinking={thinking}")
    yield f
    f.close()


@pytest.fixture
def token(monkeypatch, tmp_path, fake):
    for key in _ROLE_ENVS:
        monkeypatch.delenv(key, raising=False)
    tok = canonical_env(monkeypatch, tmp_path, fake)
    yield tok
    from maiw_models import reset_model_gateway

    reset_model_gateway()


async def _infer(client, token, reasoning="high", content="say ok"):
    return await client.post(
        "/api/v1/inference",
        json={
            "task": "hosted_super_35_probe",
            "messages": [{"role": "user", "content": content}],
            "reasoning": reasoning,
        },
        headers={"X-Maiw-Internal-Token": token},
    )


async def test_high_request_is_served_by_hosted_super_35(token, fake):
    fake.return_model = SUPER_35_REPORTED
    install_gateway(fake)
    async with running_canonical_app() as (_, client):
        r = await _infer(client, token)
    assert r.status_code == 200, r.text
    route = r.json()["route"]
    assert route["selected_model_id"] == SUPER_35
    assert route["provider_reported_model_id"] == SUPER_35_REPORTED
    assert route["identity_verified"] is True
    (call,) = fake.chat_requests()
    assert call["model"] == SUPER_35
    assert call["body"]["chat_template_kwargs"] == {"enable_thinking": True}
    assert call["body"]["reasoning_budget"] == 1024


async def test_medium_request_sends_no_thinking_budget(token, fake):
    fake.return_model = SUPER_35_REPORTED
    install_gateway(fake)
    async with running_canonical_app() as (_, client):
        r = await _infer(client, token, reasoning="medium")
    assert r.status_code == 200, r.text
    (call,) = fake.chat_requests()
    assert call["model"] == SUPER_35
    assert call["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_budget" not in call["body"]


async def test_ultra_high_request_sends_no_thinking_budget(token, fake, monkeypatch):
    monkeypatch.setenv("NEMOTRON_SUPER_ENABLED", "false")
    install_gateway(fake)
    async with running_canonical_app() as (_, client):
        r = await _infer(client, token)
    assert r.status_code == 200, r.text
    (call,) = fake.chat_requests()
    assert call["model"] == ULTRA
    assert call["body"]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "reasoning_budget" not in call["body"]


@pytest.mark.parametrize(
    "reported",
    [
        "private/" + SUPER_35,
        SUPER_35_REPORTED.upper(),
        SUPER_35_REPORTED + " ",
        "example-org/substituted-model-y",
    ],
)
async def test_other_reported_identities_still_fail_closed(token, fake, reported):
    fake.return_model = reported
    install_gateway(fake)
    async with running_canonical_app() as (_, client):
        r = await _infer(client, token)
    assert r.status_code == 502
    assert r.json()["code"] == "MODEL_IDENTITY_MISMATCH"
    assert "content" not in r.json()


async def test_listed_identity_is_cached_and_others_are_not(token, fake):
    fake.return_model = SUPER_35_REPORTED
    install_gateway(fake, enable_cache=True)
    async with running_canonical_app() as (_, client):
        a = await _infer(client, token)
        b = await _infer(client, token)
    assert a.status_code == b.status_code == 200
    assert a.json()["content"] == b.json()["content"]
    assert len(fake.chat_requests()) == 1

    fake.requests.clear()
    fake.return_model = "example-org/substituted-model-y"
    install_gateway(fake, enable_cache=True)
    async with running_canonical_app() as (_, client):
        c = await _infer(client, token, content="another prompt")
        d = await _infer(client, token, content="another prompt")
    assert c.status_code == d.status_code == 502
    assert len(fake.chat_requests()) == 2

# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
The LLM TIMEOUT log line must name the model that was actually called.

ModelGateway always passes the routed model as ``model_override``; the
client's configured default (``LLM_MODEL`` / ``MAIW_NIM_MODEL``) is never
dispatched.  The log used to print that default and the configured client
timeout, so a stale .env made an Ultra call that hit its 60 s request
deadline look like a 240 s Llama call.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from maiw_mcp.deadline import RequestDeadline

ULTRA = "nvidia/nemotron-3-ultra-550b-a55b"
STALE_DEFAULT = "nvidia/llama-3.3-nemotron-super-49b-v1.5"


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _timeout_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "LLM TIMEOUT" in r.getMessage()]


def test_maiw_models_client_logs_routed_model_and_deadline_timeout(caplog):
    from maiw_models.providers.nim_client import NIMClient, NIMConfig

    client = NIMClient(
        config=NIMConfig(llm_api_key="test-key", llm_model=STALE_DEFAULT, timeout=240),
        enable_cache=False,
    )
    client.llm_client.post = AsyncMock(side_effect=httpx.TimeoutException("timed out"))
    deadline = RequestDeadline.from_timeout(60.0, clock=FakeClock())

    with caplog.at_level(logging.ERROR), patch("asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(Exception):
            asyncio.run(
                client.generate_response(
                    messages=[{"role": "user", "content": "hi"}],
                    max_retries=1,
                    model_override=ULTRA,
                    deadline=deadline,
                )
            )

    lines = _timeout_lines(caplog)
    assert lines, "no LLM TIMEOUT log line"
    assert f"Model: {ULTRA}" in lines[0]
    assert STALE_DEFAULT not in lines[0]
    assert "timed out after 60.0s" in lines[0]


def test_maiw_models_client_without_deadline_logs_config_timeout(caplog):
    from maiw_models.providers.nim_client import NIMClient, NIMConfig

    client = NIMClient(
        config=NIMConfig(llm_api_key="test-key", llm_model=STALE_DEFAULT, timeout=240),
        enable_cache=False,
    )
    client.llm_client.post = AsyncMock(side_effect=httpx.TimeoutException("timed out"))

    with caplog.at_level(logging.ERROR), patch("asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(Exception):
            asyncio.run(
                client.generate_response(
                    messages=[{"role": "user", "content": "hi"}],
                    max_retries=1,
                    model_override=ULTRA,
                )
            )

    lines = _timeout_lines(caplog)
    assert lines and "timed out after 240.0s" in lines[0]
    assert f"Model: {ULTRA}" in lines[0]


def test_legacy_client_logs_routed_model(caplog):
    from src.api.services.llm.nim_client import NIMClient, NIMConfig

    client = NIMClient(
        config=NIMConfig(llm_api_key="test-key", llm_model=STALE_DEFAULT, timeout=240),
        enable_cache=False,
    )
    client.llm_client.post = AsyncMock(side_effect=httpx.TimeoutException("timed out"))

    with caplog.at_level(logging.ERROR), patch("asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(Exception):
            asyncio.run(
                client.generate_response(
                    messages=[{"role": "user", "content": "hi"}],
                    max_retries=1,
                    model_override=ULTRA,
                )
            )

    lines = _timeout_lines(caplog)
    assert lines, "no LLM TIMEOUT log line"
    assert f"Model: {ULTRA}" in lines[0]
    assert STALE_DEFAULT not in lines[0]

# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Regression tests for the CodeQL py/polynomial-redos and clear-text-logging fixes."""

import logging
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.api.agents.operations.action_tools import OperationsActionTools
from src.api.services.validation.response_validator import ResponseValidator

ID_HINT = "Consider including specific IDs, names, or numbers for clarity"
FILLER = " and the team keeps working through the remaining items today"


def _suggestions(text):
    return ResponseValidator()._validate_natural_language(text)["suggestions"]


@pytest.mark.parametrize("token", ["FL-01", "SKU123", "AB_CD", "DOOR7", "ZONE-A"])
def test_identifier_is_still_detected(token):
    text = f"Forklift status updated for {token}" + FILLER * 2
    assert ID_HINT not in _suggestions(text)


@pytest.mark.parametrize("token", ["A", "I", "Aa-b", "ab-c"])
def test_non_identifier_is_still_ignored(token):
    text = f"Forklift status updated for {token}" + FILLER * 2
    assert ID_HINT in _suggestions(text)


def test_long_run_of_capitals_is_linear():
    # The old pattern took seconds on this input; the new one takes milliseconds.
    text = "AA" * 20000 + "a"
    start = time.perf_counter()
    _suggestions(text)
    assert time.perf_counter() - start < 1.0


@pytest.mark.asyncio
async def test_dock_scheduling_does_not_log_appointment_contents(caplog):
    tools = OperationsActionTools()
    tools.wms_service = MagicMock(create_dock_schedule=AsyncMock())
    secret = "driver-phone=+1-555-0100"
    appointments = [{"carrier": "ACME", "trailer_id": "T1", "notes": secret}]

    with caplog.at_level(logging.WARNING):
        scheduled = await tools.dock_scheduling(appointments, capacity={"D1": 0})

    assert scheduled == []
    assert "No available dock door for appointment 1 of 1" in caplog.text
    assert secret not in caplog.text

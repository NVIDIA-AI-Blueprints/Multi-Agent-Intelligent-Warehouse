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

"""
GET /demo/status reports how many executions ran since the scenario started.

The UI status bar reads these counts, so an action approved from another
client (the notebook, curl, another tab) shows up in every open UI.
"""

from __future__ import annotations

from tests.api.canonical_harness import running_canonical_app
from tests.api.test_demo_approve_consume import (  # noqa: F401 (fixture)
    _propose,
    demo_app_env,
)


async def test_status_counts_an_approved_execution(demo_app_env):  # noqa: F811
    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)

        r = await client.get("/api/v1/demo/status")
        assert r.status_code == 200, r.text
        assert r.json()["executions"] == {}
        assert len(r.json()["pending_approvals"]) == 1

        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "executed", r.json()

        r = await client.get("/api/v1/demo/status")
        assert r.json()["executions"] == {"executed": 1}
        assert r.json()["pending_approvals"] == []


async def test_reset_clears_the_execution_counts(demo_app_env):  # noqa: F811
    async with running_canonical_app() as (app, client):
        ctrl = app.state.runtime.demo_controller
        pending = await _propose(client, ctrl)
        r = await client.post(
            "/api/v1/demo/approve", json={"pending_id": pending["pending_id"]}
        )
        assert r.status_code == 200, r.text

        r = await client.post("/api/v1/demo/scenario/reset")
        assert r.status_code == 200, r.text
        r = await client.get("/api/v1/demo/status")
        assert r.json()["executions"] == {}

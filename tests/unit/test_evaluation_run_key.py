# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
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
Evaluation run key and dataset checksum.

The checksum recorded in benchmark results is computed from the fixture cases,
and the run key covers everything that changes a result, not just the user
prompt.
"""

import dataclasses
from unittest.mock import AsyncMock, MagicMock

import pytest

from maiw_models.evaluation import runner as runner_module
from maiw_models.evaluation.fixtures import (
    ALL_KNOWN_CASES,
    FIXTURE_DATAPACK_CHECKSUM,
    compute_dataset_checksum,
    healthy_baseline,
)
from maiw_models.evaluation.graders import (
    ForbiddenClaimsGrader,
    default_graders,
    graders_version,
)
from maiw_models.evaluation.models import EvaluationCallResult, make_evaluation_run_key
from maiw_models.evaluation.runner import EvaluationRunner

MODEL = "nvidia/nemotron-3-nano-30b-a3b"


def _key(**overrides):
    args = dict(
        dataset_id="ds",
        prompt_hash="ph",
        model_id="m",
        deployment_id="d",
        context_snapshot_id=None,
        warehouse_state_snapshot_id=None,
    )
    args.update(overrides)
    return make_evaluation_run_key(**args)


class TestDatasetChecksum:
    def test_fixture_checksum_is_not_the_placeholder(self):
        assert FIXTURE_DATAPACK_CHECKSUM != "fixture-checksum-abc123"
        assert FIXTURE_DATAPACK_CHECKSUM.startswith("sha256:")
        assert len(FIXTURE_DATAPACK_CHECKSUM) == len("sha256:") + 64

    def test_checksum_is_deterministic_and_order_independent(self):
        assert compute_dataset_checksum(ALL_KNOWN_CASES) == compute_dataset_checksum(
            list(reversed(ALL_KNOWN_CASES))
        )
        assert compute_dataset_checksum(ALL_KNOWN_CASES) == FIXTURE_DATAPACK_CHECKSUM

    def test_checksum_changes_when_a_case_changes(self):
        edited = dataclasses.replace(
            healthy_baseline, prompt=healthy_baseline.prompt + " "
        )
        cases = [edited if c is healthy_baseline else c for c in ALL_KNOWN_CASES]
        assert compute_dataset_checksum(cases) != FIXTURE_DATAPACK_CHECKSUM

    def test_checksum_changes_when_required_facts_change(self):
        edited = dataclasses.replace(
            healthy_baseline, required_facts=[*healthy_baseline.required_facts, "x"]
        )
        cases = [edited if c is healthy_baseline else c for c in ALL_KNOWN_CASES]
        assert compute_dataset_checksum(cases) != FIXTURE_DATAPACK_CHECKSUM


class TestRunKeyCoversContext:
    @pytest.mark.parametrize(
        "field", ["messages_hash", "case_hash", "grader_version", "semantic_checksum"]
    )
    def test_each_context_field_changes_the_key(self, field):
        assert _key(**{field: "a"}) != _key(**{field: "b"})

    def test_same_context_gives_same_key(self):
        assert _key(messages_hash="a", case_hash="b") == _key(
            messages_hash="a", case_hash="b"
        )

    def test_graders_version_changes_with_the_grader_set(self):
        assert graders_version(default_graders()) == graders_version()
        assert graders_version(default_graders()) != graders_version(
            [ForbiddenClaimsGrader()]
        )


def _gateway() -> MagicMock:
    gateway = MagicMock()
    gateway.evaluate_with_model = AsyncMock(
        return_value=EvaluationCallResult(
            forced_model_id=MODEL,
            policy_compliant=True,
            response_content="ok",
            routing_latency_ms=0.0,
            inference_latency_ms=1.0,
            total_latency_ms=1.0,
            candidate_models=[MODEL],
        )
    )
    return gateway


async def _run_key(
    case, monkeypatch=None, system_prefix="", semantic_checksum=None, **kwargs
) -> str:
    if monkeypatch is not None and system_prefix:
        original = runner_module._build_fixture_messages

        def patched(c):
            msgs = original(c)
            return [
                {**msgs[0], "content": system_prefix + msgs[0]["content"]},
                *msgs[1:],
            ]

        monkeypatch.setattr(runner_module, "_build_fixture_messages", patched)
    runner = EvaluationRunner(_gateway(), MagicMock(), **kwargs)
    results = await runner.run_case(
        case=case, candidate_model_ids=[MODEL], semantic_checksum=semantic_checksum
    )
    return results[0].evaluation_run_key


class TestRunnerKey:
    @pytest.mark.asyncio
    async def test_same_run_gives_same_key(self):
        assert await _run_key(healthy_baseline) == await _run_key(healthy_baseline)

    @pytest.mark.asyncio
    async def test_system_prompt_change_changes_key(self, monkeypatch):
        before = await _run_key(healthy_baseline)
        after = await _run_key(
            healthy_baseline, monkeypatch=monkeypatch, system_prefix="Be brief.\n"
        )
        assert before != after

    @pytest.mark.asyncio
    async def test_expected_values_change_changes_key(self):
        edited = dataclasses.replace(
            healthy_baseline, forbidden_claims=[*healthy_baseline.forbidden_claims, "x"]
        )
        assert await _run_key(healthy_baseline) != await _run_key(edited)

    @pytest.mark.asyncio
    async def test_grader_change_changes_key(self):
        assert await _run_key(healthy_baseline) != await _run_key(
            healthy_baseline, graders=[ForbiddenClaimsGrader()]
        )


class TestGradersVersionCoversModuleHelpers:
    def test_editing_a_module_level_helper_changes_the_version(self, monkeypatch):
        from maiw_models.evaluation import graders as graders_module

        before = graders_version()
        original = graders_module.inspect.getsource

        def edited(obj):
            src = original(obj)
            if obj is graders_module:
                src = src.replace("def _normalize(", "def _normalize_edited(", 1)
            return src

        monkeypatch.setattr(graders_module.inspect, "getsource", edited)
        assert graders_version() != before


class TestChecksumComesFromTheCasesRun:
    @pytest.mark.asyncio
    async def test_run_case_key_ignores_cases_outside_the_run(self, monkeypatch):
        from maiw_models.evaluation import fixtures

        before = await _run_key(healthy_baseline)
        extra = dataclasses.replace(healthy_baseline, case_id="unrelated-extra-case")
        monkeypatch.setattr(
            fixtures, "ALL_KNOWN_CASES", [*fixtures.ALL_KNOWN_CASES, extra]
        )
        assert await _run_key(healthy_baseline) == before

    @pytest.mark.asyncio
    async def test_run_case_default_checksum_is_the_case_checksum(self):
        default = await _run_key(healthy_baseline)
        explicit = await _run_key(
            healthy_baseline,
            semantic_checksum=compute_dataset_checksum([healthy_baseline]),
        )
        assert default == explicit
        assert default != await _run_key(
            healthy_baseline, semantic_checksum=FIXTURE_DATAPACK_CHECKSUM
        )

    @pytest.mark.asyncio
    async def test_run_benchmark_records_checksum_of_its_cases(self):
        from maiw_models.registry import ModelRegistry

        runner = EvaluationRunner(_gateway(), ModelRegistry())
        run = await runner.run_benchmark(cases=[healthy_baseline])
        expected = compute_dataset_checksum([healthy_baseline])
        assert run.metadata.semantic_checksum == expected
        assert expected != FIXTURE_DATAPACK_CHECKSUM
        for case_result in run.cases:
            for mr in case_result.model_results:
                assert mr.semantic_checksum == expected

    def test_cli_dry_run_records_checksum_of_the_cases_it_ran(self):
        from maiw_models.eval.__main__ import _make_dry_run_result
        from maiw_models.evaluation.fixtures import ALL_FIXTURE_CASES
        from maiw_models.models import DeploymentMode
        from maiw_models.registry import ModelRegistry

        run = _make_dry_run_result(
            ALL_FIXTURE_CASES, ModelRegistry(), DeploymentMode.NVIDIA_HOSTED, "x"
        )
        expected = compute_dataset_checksum(ALL_FIXTURE_CASES)
        assert run.metadata.semantic_checksum == expected
        assert expected != FIXTURE_DATAPACK_CHECKSUM

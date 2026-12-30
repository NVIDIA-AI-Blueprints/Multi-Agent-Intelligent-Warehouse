# SPDX-FileCopyrightText: Copyright (c) 2026 KoiReader Technologies, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
MAPE in the forecasting scripts must survive zero-demand days.

MAPE divides by the actual value, so one zero in the test window used to turn
the whole metric into inf or NaN.  Both scripts now call
``mape_excluding_zero_actuals``, which leaves those days out and reports how
many.  The scripts need optuna / xgboost / asyncpg to import, so the function is
read out of each source file instead of importing the script.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = [
    ROOT / "scripts" / "forecasting" / "phase3_advanced_forecasting.py",
    ROOT / "scripts" / "data" / "generate_all_sku_forecasts.py",
]
FUNC = "mape_excluding_zero_actuals"


def _load(path: Path):
    tree = ast.parse(path.read_text())
    node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == FUNC
    )
    namespace = {"np": np}
    exec(compile(ast.Module([node], []), str(path), "exec"), namespace)
    return namespace[FUNC]


@pytest.fixture(params=SCRIPTS, ids=lambda p: p.name)
def mape(request):
    return _load(request.param)


def test_plain_mape_without_zeros(mape):
    value, excluded = mape([100, 200], [110, 180])
    assert value == pytest.approx(10.0)
    assert excluded == 0


def test_zero_demand_days_are_left_out_and_counted(mape):
    value, excluded = mape([0, 100, 0, 200], [5, 110, 0, 180])
    assert math.isfinite(value)
    assert value == pytest.approx(10.0)
    assert excluded == 2


def test_all_zero_actuals_give_nan_not_a_number(mape):
    value, excluded = mape([0, 0, 0], [1, 2, 3])
    assert math.isnan(value)
    assert excluded == 3


def test_accepts_lists_and_arrays(mape):
    value, _ = mape(np.array([50.0, 0.0]), [25.0, 3.0])
    assert value == pytest.approx(50.0)


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_scripts_do_not_divide_by_y_test_directly(path):
    assert "/ y_test)" not in path.read_text()

# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
scripts/data/generate_all_sku_forecasts.py builds every forecasting estimator.

The S6709 (fixed seed) fix passed ``random_state`` to ``SVR``, which has no
such parameter, so constructing the engine raised ``TypeError`` and the data
generation script never ran.  Building the engine here makes a bad estimator
keyword fail in CORE CI, and pins a fixed seed on every estimator that takes one.
"""

from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path

import pytest

pytest.importorskip("sklearn")
pytest.importorskip("pandas")
pytest.importorskip("asyncpg")

from sklearn.base import clone

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "data"
    / "generate_all_sku_forecasts.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("generate_all_sku_forecasts", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    # The script silences all warnings at import; keep that out of the test session.
    with warnings.catch_warnings():
        spec.loader.exec_module(mod)
    return mod


def test_engine_builds_every_estimator():
    engine = _load().AllSKUForecastingEngine()

    expected = {
        "Random Forest",
        "Gradient Boosting",
        "Linear Regression",
        "Ridge Regression",
        "Support Vector Regression",
    }
    assert expected <= set(engine.models)
    for name, model in engine.models.items():
        assert model is not None, name
        # clone() round-trips get_params() through the constructor.
        clone(model)


def test_seeded_estimators_use_fixed_random_state():
    engine = _load().AllSKUForecastingEngine()

    for name, model in engine.models.items():
        params = model.get_params()
        if "random_state" in params:
            assert params["random_state"] == 42, name


@pytest.mark.asyncio
async def test_model_metrics_report_zero_demand_days_left_out_of_mape():
    import numpy as np
    import pandas as pd
    from sklearn.linear_model import LinearRegression

    engine = object.__new__(_load().AllSKUForecastingEngine)  # skip __init__
    n = 60
    demand = np.arange(10.0, 10.0 + n)
    demand[-12:] = [0, 0, 0] + list(range(20, 29))  # 3 zero days in the test split
    columns = {
        "date": pd.date_range("2025-01-01", periods=n, freq="D"),
        "demand": demand,
        "sku": "S1",
        "feat": np.arange(float(n)),
    }
    for name in [
        "day_of_week", "month", "quarter", "year", "is_weekend", "is_summer",
        "is_holiday_season", "is_super_bowl", "is_july_4th",
    ] + [f"demand_lag_{lag}" for lag in (1, 3, 7, 14, 30)]:  # fmt: skip
        columns[name] = 0
    feature_df = pd.DataFrame(columns)
    engine.create_features = lambda df: feature_df

    async def history(sku):
        return feature_df

    engine.generate_historical_data = history
    engine.train_models = lambda X, y: {
        "linear": LinearRegression().fit(X.iloc[:40], y.iloc[:40])
    }
    engine.generate_forecast = lambda models, X: (
        {"linear": np.zeros(len(X))},
        {"linear": np.zeros((len(X), 2))},
        {},
    )

    result = await engine.forecast_sku("S1")
    assert result["model_metrics"]["linear"]["mape_excluded_days"] == 3

# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""
StateFreshness — temporal quality annotation for every state component.

Every piece of operational state carries freshness information so that the
DecisionEngine and agents can reason about data age without understanding
backend internals.

Design
------
- ``observed_at``: when the data was observed (UTC).
- ``observed_at_basis``: where ``observed_at`` came from. ``"source"`` means
  the source system's own timestamp for the data; ``"read"`` means the time
  MAIW read it, because the source returned no timestamp.  A ``"read"``
  age says how long ago MAIW fetched the data, not how old the data is.
- ``age_ms``: milliseconds since observed_at, computed when the record is
  built.  ``None`` means the component was pre-loaded and age is unknown.
- ``stale``: True when age_ms > stale_after_ms.
- ``stale_after_ms``: configurable per-component threshold (default 30 s).

``age_ms`` and ``stale`` are fixed when the record is built; ``as_of()``
recomputes them for a later moment.  The DecisionEngine does this at
evaluation time and blocks write proposals when required state is stale.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

_DEFAULT_STALE_MS = 30_000  # 30 seconds


class StateFreshness(BaseModel):
    """Temporal quality annotation for a single state component."""

    observed_at: datetime = Field(
        description="When this data was observed (UTC); see observed_at_basis"
    )
    observed_at_basis: Literal["source", "read"] = Field(
        default="read",
        description=(
            "'source' when observed_at is the source system's timestamp; "
            "'read' when it is the time MAIW read the data"
        ),
    )
    age_ms: int | None = Field(
        default=None,
        description="Milliseconds between observed_at and snapshot creation; None if unknown",
    )
    stale: bool = Field(
        default=False,
        description="True when age_ms exceeds stale_after_ms",
    )
    stale_after_ms: int = Field(
        default=_DEFAULT_STALE_MS,
        description="Staleness threshold in milliseconds",
    )

    @classmethod
    def now(cls, *, stale_after_ms: int = _DEFAULT_STALE_MS) -> StateFreshness:
        """
        Create a freshness record stamped at the current UTC moment.

        Use this only when the source returns no timestamp of its own; the
        record is marked ``observed_at_basis="read"``.
        """
        return cls(
            observed_at=datetime.now(timezone.utc),
            observed_at_basis="read",
            age_ms=0,
            stale=False,
            stale_after_ms=stale_after_ms,
        )

    @classmethod
    def from_observed_at(
        cls,
        observed_at: datetime,
        *,
        snapshot_at: datetime | None = None,
        stale_after_ms: int = _DEFAULT_STALE_MS,
        observed_at_basis: Literal["source", "read"] = "source",
    ) -> StateFreshness:
        """
        Compute freshness relative to a snapshot timestamp.

        Parameters
        ----------
        observed_at:
            When the data was originally read.
        snapshot_at:
            When the snapshot is being assembled (defaults to now).
        stale_after_ms:
            Staleness threshold.
        observed_at_basis:
            Where *observed_at* came from (default ``"source"``).
        """
        if snapshot_at is None:
            snapshot_at = datetime.now(timezone.utc)

        # Ensure both are tz-aware for comparison
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        if snapshot_at.tzinfo is None:
            snapshot_at = snapshot_at.replace(tzinfo=timezone.utc)

        age_ms = max(0, int((snapshot_at - observed_at).total_seconds() * 1000))
        return cls(
            observed_at=observed_at,
            observed_at_basis=observed_at_basis,
            age_ms=age_ms,
            stale=age_ms > stale_after_ms,
            stale_after_ms=stale_after_ms,
        )

    def as_of(self, at: datetime | None = None) -> StateFreshness:
        """
        Return this record with ``age_ms`` and ``stale`` recomputed at *at*.

        *at* defaults to the current UTC moment.  ``observed_at``, its basis
        and the threshold are kept.
        """
        return StateFreshness.from_observed_at(
            self.observed_at,
            snapshot_at=at,
            stale_after_ms=self.stale_after_ms,
            observed_at_basis=self.observed_at_basis,
        )

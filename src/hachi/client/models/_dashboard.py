"""Cockpit aggregates for the trust bar and the dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.display import EMPTY_VALUE

if TYPE_CHECKING:
    from hachi.client.models._approvals import Approval
    from hachi.client.models._config import ConfigSnapshot
    from hachi.client.models._jobs import TaskRow
    from hachi.client.models._sessions import SessionInfo
    from hachi.client.models._spend import SpendSnapshot


@dataclass(frozen=True, slots=True)
class TrustBarSnapshot:
    """Aggregate for the cockpit trust bar / dashboard header."""

    tier: str
    safety: str
    model: str
    approval_count: int
    active_job_count: int
    total_cost_usd: float
    reconnecting: bool

    @classmethod
    def from_parts(
        cls,
        config: ConfigSnapshot | None,
        approvals: list[Approval],
        jobs: list[TaskRow],
        spend: SpendSnapshot | None,
        reconnecting: bool = False,
    ) -> TrustBarSnapshot:
        return cls(
            tier=config.tier if config else "guided",
            safety=config.safety if config else "standard",
            model=config.model if config else EMPTY_VALUE,
            approval_count=len(approvals),
            active_job_count=len(jobs),
            total_cost_usd=sum(m.cost for m in spend.models) if spend else 0.0,
            reconnecting=reconnecting,
        )


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    """Aggregate for the cockpit home/dashboard view."""

    active_jobs: tuple[TaskRow, ...]
    pending_approvals: tuple[Approval, ...]
    recent_sessions: tuple[SessionInfo, ...]
    trust_bar: TrustBarSnapshot

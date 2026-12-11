"""Per-run site circuit breaker (spec 3.3 / 4.3). State lives only for one run."""

from __future__ import annotations

from dataclasses import dataclass

from .models import CIRCUIT_TRIP_STATUSES, CheckStatus


@dataclass(frozen=True)
class CircuitOpen:
    site_group: str
    trigger_sku: str
    trigger_status: CheckStatus
    reason: str

    def describe(self) -> str:
        return f"circuit open for {self.site_group}: {self.trigger_sku} {self.trigger_status} ({self.reason})"


class CircuitBreaker:
    def __init__(self, network_threshold: int = 3):
        self.network_threshold = network_threshold
        self._open: dict[str, CircuitOpen] = {}
        self._network_streak: dict[str, int] = {}

    def is_open(self, site_group: str) -> bool:
        return site_group in self._open

    def get(self, site_group: str) -> CircuitOpen | None:
        return self._open.get(site_group)

    @property
    def open_sites(self) -> list[str]:
        """Sites in the order their circuits opened."""
        return list(self._open)

    @property
    def open_circuits(self) -> list[CircuitOpen]:
        return list(self._open.values())

    def record(self, site_group: str, sku_id: str, status: CheckStatus, detail: str = "") -> CircuitOpen | None:
        """Record a visited target's outcome. Returns the CircuitOpen if this call tripped it."""
        if status is CheckStatus.SKIPPED_CIRCUIT_OPEN or site_group in self._open:
            return None
        if status in CIRCUIT_TRIP_STATUSES:
            return self._trip(site_group, sku_id, status, detail)
        if status is CheckStatus.NETWORK_ERROR:
            streak = self._network_streak.get(site_group, 0) + 1
            self._network_streak[site_group] = streak
            if streak >= self.network_threshold:
                return self._trip(
                    site_group, sku_id, status, f"{streak} consecutive NETWORK_ERROR targets; last: {detail}"
                )
            return None
        self._network_streak[site_group] = 0
        return None

    def _trip(self, site_group: str, sku_id: str, status: CheckStatus, reason: str) -> CircuitOpen:
        opened = CircuitOpen(site_group, sku_id, status, reason)
        self._open[site_group] = opened
        return opened

"""Lightweight, zero-dependency hot-path latency profiler for the AIS backend."""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any

ROLLING_BUFFER_SIZE = 200
UPDATES_WINDOW_SECONDS = 10.0

STAGES: tuple[str, ...] = (
    "cpa_ms",
    "geofence_eta_ms",
    "broadcast_ms",
    "total_tick_ms",
)


def compute_percentile(sorted_values: list[float], pct: float) -> float:
    """Compute interpolated percentile in ``[0, 100]`` over a sorted list."""
    n = len(sorted_values)
    if n == 0:
        return 0.0
    if n == 1:
        return round(sorted_values[0], 3)

    rank = (pct / 100.0) * (n - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(sorted_values[low], 3)
    frac = rank - low
    interpolated = sorted_values[low] + (sorted_values[high] - sorted_values[low]) * frac
    return round(interpolated, 3)


class LatencyProfiler:
    """Tracks rolling p50/p95/p99 stage latencies, payload size, and update throughput."""

    def __init__(self, buffer_size: int = ROLLING_BUFFER_SIZE) -> None:
        self.buffer_size = buffer_size
        self._samples: dict[str, deque[float]] = {
            stage: deque(maxlen=buffer_size) for stage in STAGES
        }
        self._latest: dict[str, float] = {stage: 0.0 for stage in STAGES}
        self._payload_kb: deque[float] = deque(maxlen=buffer_size)
        self._update_events: deque[tuple[float, int]] = deque()
        self._first_update_ts: float | None = None

    def record_stage(self, stage: str, duration_ms: float) -> None:
        """Record a duration measurement (in milliseconds) for a named pipeline stage."""
        if stage not in self._samples:
            raise KeyError(f"Unknown profiler stage: {stage}")
        val = max(0.0, float(duration_ms))
        self._samples[stage].append(val)
        self._latest[stage] = val

    def latest(self, stage: str) -> float:
        """Return the most recent duration recorded for ``stage`` (or 0.0)."""
        return self._latest.get(stage, 0.0)

    def record_payload_bytes(self, byte_count: int) -> None:
        """Record a serialized WebSocket payload size in bytes."""
        self._payload_kb.append(max(0, byte_count) / 1024.0)

    def record_updates(self, count: int, now: float | None = None) -> None:
        """Record ``count`` processed vessel position updates for throughput tracking."""
        if count <= 0:
            return
        ts = now if now is not None else time.perf_counter()
        if self._first_update_ts is None:
            self._first_update_ts = ts
        self._update_events.append((ts, count))
        self._prune_updates(ts)

    def _prune_updates(self, now: float) -> None:
        cutoff = now - UPDATES_WINDOW_SECONDS
        while self._update_events and self._update_events[0][0] < cutoff:
            self._update_events.popleft()

    def updates_per_sec(self, now: float | None = None) -> float:
        """Return rolling vessel position updates per second over the last 10s."""
        ts = now if now is not None else time.perf_counter()
        self._prune_updates(ts)
        if not self._update_events:
            return 0.0

        total = sum(cnt for _, cnt in self._update_events)
        if self._first_update_ts is None:
            return 0.0
        elapsed = min(ts - self._first_update_ts, UPDATES_WINDOW_SECONDS)
        window = max(elapsed, 1.0)
        return round(total / window, 1)

    def avg_payload_kb(self) -> float:
        """Return average broadcast frame size in KB over the rolling buffer."""
        if not self._payload_kb:
            return 0.0
        return round(sum(self._payload_kb) / len(self._payload_kb), 2)

    def stage_stats(self, stage: str) -> dict[str, Any]:
        """Return p50, p95, p99 (ms) and sample count for ``stage``."""
        buf = self._samples.get(stage)
        if not buf:
            return {"p50": 0.0, "p95": 0.0, "p99": 0.0, "samples": 0}
        ordered = sorted(buf)
        return {
            "p50": compute_percentile(ordered, 50.0),
            "p95": compute_percentile(ordered, 95.0),
            "p99": compute_percentile(ordered, 99.0),
            "samples": len(ordered),
        }

    def snapshot(self, vessel_count: int) -> dict[str, Any]:
        """Build JSON-serializable summary of current hot-path latency metrics."""
        return {
            "vessel_count": vessel_count,
            "updates_per_sec": self.updates_per_sec(),
            "payload_kb": self.avg_payload_kb(),
            "sample_window": self.buffer_size,
            "stages": {stage: self.stage_stats(stage) for stage in STAGES},
        }

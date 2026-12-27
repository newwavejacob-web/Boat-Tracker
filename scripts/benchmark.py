"""Headless stress-test benchmark for the AIS geofence, CPA, and JSON broadcast loop."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import orjson

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["MOCK_MODE"] = "true"

from backend.cpa import compute_cpa_alerts  # noqa: E402
from backend.logistics import PORT_MELBOURNE_BBOX, evaluate_vessel_logistics  # noqa: E402
from backend.main import TrackerState  # noqa: E402
from backend.metrics import LatencyProfiler  # noqa: E402
from backend.mock_ais import create_mock_fleet  # noqa: E402


def run_benchmark(vessel_count: int, ticks: int) -> dict[str, Any]:
    """Run ``ticks`` headless core ticks for ``vessel_count`` vessels and collect metrics."""
    state = TrackerState()
    profiler = LatencyProfiler(buffer_size=max(200, ticks))
    fleet = create_mock_fleet(bbox=PORT_MELBOURNE_BBOX, count=vessel_count, seed=42)

    # Pre-seed 5 trail ticks so trails, manifests, and geofence states reflect steady state
    base_now = time.time()
    for step_idx in range(5):
        step_ts = base_now - (4 - step_idx) * 15.0
        step_iso = datetime.fromtimestamp(step_ts, tz=timezone.utc).isoformat()
        is_final = step_idx == 4
        for vessel in fleet:
            vessel.step(15.0, PORT_MELBOURNE_BBOX)
            state.upsert_vessel(
                vessel.to_position_dict(),
                initial_anchorage_age_s=vessel.initial_anchorage_age_s
                if step_idx == 0
                else 0.0,
                emit_events=is_final,
                evaluate_logistics=is_final,
                now=step_ts,
                now_iso=step_iso,
            )

    # Establish baseline snapshot before timing steady-state delta ticks
    state.build_snapshot(refresh_logistics=False, sync_delta_baseline=True)

    total_loop_ms = 0.0
    for tick_idx in range(ticks):
        tick_ts = base_now + (tick_idx + 1) * 1.5
        tick_iso = datetime.fromtimestamp(tick_ts, tz=timezone.utc).isoformat()

        # Advance mock vessel positions outside the measured core tick
        for vessel in fleet:
            vessel.step(1.5, PORT_MELBOURNE_BBOX)
            state.upsert_vessel(
                vessel.to_position_dict(),
                evaluate_logistics=False,
                now=tick_ts,
                now_iso=tick_iso,
            )

        t_tick_start = time.perf_counter()

        # Stage 1: Geofence point-in-polygon + dwell-time + ETA exceptions
        t0 = time.perf_counter()
        for record in state.vessels.values():
            evaluate_vessel_logistics(
                record,
                now_ts=tick_ts,
                mock_mode=True,
                emit_event=state.emit_event,
            )
        geofence_eta_ms = (time.perf_counter() - t0) * 1000.0

        # Stage 2: Pairwise CPA / TCPA collision checks (H3 Res-6 spatial bucketing)
        t1 = time.perf_counter()
        state.cpa_alerts = compute_cpa_alerts(
            state.vessels, threshold_nm=0.5, horizon_minutes=15.0
        )
        cpa_ms = (time.perf_counter() - t1) * 1000.0

        # Stage 3: Delta frame construction & orjson serialization
        t2 = time.perf_counter()
        payload_bytes = orjson.dumps(state.build_delta(refresh_logistics=False))
        broadcast_ms = (time.perf_counter() - t2) * 1000.0

        total_tick_ms = (time.perf_counter() - t_tick_start) * 1000.0
        total_loop_ms += total_tick_ms

        profiler.record_stage("geofence_eta_ms", geofence_eta_ms)
        profiler.record_stage("cpa_ms", cpa_ms)
        profiler.record_stage("broadcast_ms", broadcast_ms)
        profiler.record_stage("total_tick_ms", total_tick_ms)
        profiler.record_payload_bytes(len(payload_bytes))

    snap = profiler.snapshot(vessel_count=len(state.vessels))
    snap["updates_per_sec"] = (
        round((vessel_count * ticks) / (total_loop_ms / 1000.0), 1)
        if total_loop_ms > 0
        else 0.0
    )
    snap["cpa_alerts"] = len(state.cpa_alerts)
    return snap


def _fmt_p(stats: dict[str, Any]) -> str:
    return f"{stats['p50']:.2f} / {stats['p95']:.2f} / {stats['p99']:.2f}"


def print_markdown_table(results: list[dict[str, Any]], ticks: int) -> None:
    """Print benchmark results as a copy-ready Markdown summary table."""
    print(f"### AIS Backend Headless Benchmark ({ticks} ticks per tier, AU MEL)\n")
    print(
        "| Vessels | Geofence/ETA p50/p95/p99 (ms) | CPA p50/p95/p99 (ms) "
        "| Broadcast p50/p95/p99 (ms) | Total Tick p50/p95/p99 (ms) "
        "| Payload (KB) | Throughput (upd/s) |"
    )
    print("| ---: | :--- | :--- | :--- | :--- | ---: | ---: |")
    for row in results:
        stages = row["stages"]
        print(
            f"| {row['vessel_count']} "
            f"| {_fmt_p(stages['geofence_eta_ms'])} "
            f"| {_fmt_p(stages['cpa_ms'])} "
            f"| {_fmt_p(stages['broadcast_ms'])} "
            f"| {_fmt_p(stages['total_tick_ms'])} "
            f"| {row['payload_kb']:.2f} "
            f"| {row['updates_per_sec']:.1f} |"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark AIS geofence, CPA, and JSON broadcast latencies."
    )
    parser.add_argument(
        "--counts",
        type=int,
        nargs="+",
        default=[100, 1000, 5000],
        help="Vessel counts to benchmark (default: 100 1000 5000).",
    )
    parser.add_argument(
        "--ticks",
        type=int,
        default=20,
        help="Number of headless ticks per vessel tier (default: 20).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON results instead of a Markdown table.",
    )
    args = parser.parse_args()

    results: list[dict[str, Any]] = []
    for count in args.counts:
        print(
            f"Running benchmark for {count} vessels ({args.ticks} ticks)...",
            file=sys.stderr,
        )
        results.append(run_benchmark(vessel_count=count, ticks=args.ticks))

    if args.json:
        print(orjson.dumps(results, option=orjson.OPT_INDENT_2).decode("utf-8"))
    else:
        print_markdown_table(results, ticks=args.ticks)


if __name__ == "__main__":
    main()

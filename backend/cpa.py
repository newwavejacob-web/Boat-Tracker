"""2D Closest Point of Approach (CPA) and Time to CPA (TCPA) calculations with H3 spatial bucketing."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

import h3

NM_PER_DEG_LAT = 60.0
MIN_MOVING_SOG_KNOTS = 0.5
H3_RESOLUTION = 6
H3_DISK_RADIUS = 1


def effective_heading(vessel: dict[str, Any]) -> float | None:
    """Return a valid course/heading in degrees [0, 360), or None if unavailable."""
    for key in ("heading", "cog"):
        val = vessel.get(key)
        if val is None:
            continue
        try:
            angle = float(val)
        except (TypeError, ValueError):
            continue
        if 0.0 <= angle < 360.0:
            return angle
    return None


def compute_cpa_alerts(
    vessels: dict[str, dict[str, Any]],
    threshold_nm: float = 0.5,
    horizon_minutes: float = 15.0,
) -> list[dict[str, Any]]:
    """Compute CPA/TCPA for nearby moving vessels using H3 Res-6 spatial bucketing.

    Maps each moving vessel (>= 0.5 kt with a valid heading/COG) to an H3
    resolution-6 cell and evaluates only candidate pairs within a 1-ring
    ``h3.grid_disk``, deduplicated by ``mmsi_a < mmsi_b``.
    """
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    moving_entries: list[tuple[dict[str, Any], str]] = []

    for vessel in vessels.values():
        sog = vessel.get("sog")
        if sog is None:
            continue
        try:
            sog_val = float(sog)
        except (TypeError, ValueError):
            continue
        if sog_val < MIN_MOVING_SOG_KNOTS:
            continue
        hdg = effective_heading(vessel)
        if hdg is None:
            continue

        lat = float(vessel["lat"])
        lon = float(vessel["lon"])
        rad = math.radians(hdg)
        cell = h3.latlng_to_cell(lat, lon, H3_RESOLUTION)

        entry = {
            "mmsi": str(vessel["mmsi"]),
            "name": vessel.get("name"),
            "lat": lat,
            "lon": lon,
            "vx": sog_val * math.sin(rad),
            "vy": sog_val * math.cos(rad),
        }
        buckets[cell].append(entry)
        moving_entries.append((entry, cell))

    disk_cache: dict[str, Any] = {}
    alerts: list[dict[str, Any]] = []

    for a, cell_a in moving_entries:
        mmsi_a = a["mmsi"]
        lat1 = a["lat"]
        lon1 = a["lon"]
        vx1 = a["vx"]
        vy1 = a["vy"]

        neighbors = disk_cache.get(cell_a)
        if neighbors is None:
            neighbors = h3.grid_disk(cell_a, H3_DISK_RADIUS)
            disk_cache[cell_a] = neighbors

        for neighbor_cell in neighbors:
            bucket = buckets.get(neighbor_cell)
            if not bucket:
                continue

            for b in bucket:
                mmsi_b = b["mmsi"]
                if mmsi_a >= mmsi_b:
                    continue

                lat2 = b["lat"]
                lon2 = b["lon"]
                cos_lat = max(math.cos(math.radians((lat1 + lat2) * 0.5)), 1e-4)
                rx = (lon2 - lon1) * NM_PER_DEG_LAT * cos_lat
                ry = (lat2 - lat1) * NM_PER_DEG_LAT

                vx2 = b["vx"]
                vy2 = b["vy"]
                dvx = vx2 - vx1
                dvy = vy2 - vy1
                dv_sq = dvx * dvx + dvy * dvy

                if dv_sq <= 1e-6:
                    cpa_nm = math.hypot(rx, ry)
                    if cpa_nm > threshold_nm:
                        continue
                    tcpa_hours = 0.0
                    tcpa_minutes = 0.0
                else:
                    tcpa_hours = -(rx * dvx + ry * dvy) / dv_sq
                    tcpa_minutes = tcpa_hours * 60.0
                    if tcpa_minutes < 0.0 or tcpa_minutes > horizon_minutes:
                        continue
                    cpa_x = rx + dvx * tcpa_hours
                    cpa_y = ry + dvy * tcpa_hours
                    cpa_nm = math.hypot(cpa_x, cpa_y)
                    if cpa_nm > threshold_nm:
                        continue

                cpa_lat_a = lat1 + (vy1 * tcpa_hours) / NM_PER_DEG_LAT
                cpa_lon_a = lon1 + (vx1 * tcpa_hours) / (NM_PER_DEG_LAT * cos_lat)
                cpa_lat_b = lat2 + (vy2 * tcpa_hours) / NM_PER_DEG_LAT
                cpa_lon_b = lon2 + (vx2 * tcpa_hours) / (NM_PER_DEG_LAT * cos_lat)

                alerts.append(
                    {
                        "id": f"{mmsi_a}-{mmsi_b}",
                        "mmsi_a": mmsi_a,
                        "mmsi_b": mmsi_b,
                        "name_a": a["name"] or f"MMSI {mmsi_a}",
                        "name_b": b["name"] or f"MMSI {mmsi_b}",
                        "cpa_nm": round(cpa_nm, 3),
                        "tcpa_minutes": round(tcpa_minutes, 2),
                        "lat_a": round(lat1, 6),
                        "lon_a": round(lon1, 6),
                        "lat_b": round(lat2, 6),
                        "lon_b": round(lon2, 6),
                        "cpa_lat_a": round(cpa_lat_a, 6),
                        "cpa_lon_a": round(cpa_lon_a, 6),
                        "cpa_lat_b": round(cpa_lat_b, 6),
                        "cpa_lon_b": round(cpa_lon_b, 6),
                    }
                )

    alerts.sort(key=lambda item: (item["cpa_nm"], item["tcpa_minutes"]))
    return alerts

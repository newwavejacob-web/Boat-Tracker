"""2D Closest Point of Approach (CPA) and Time to CPA (TCPA) calculations."""

from __future__ import annotations

import math
from typing import Any

NM_PER_DEG_LAT = 60.0
MIN_MOVING_SOG_KNOTS = 0.5
# Pre-filter threshold in degrees (~36+ NM, well above max 15-min closing distance)
MAX_PAIR_DELTA_DEG = 0.7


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
    """Compute CPA/TCPA for nearby moving vessels using 2D velocity vectors.

    Flags any vessel pair projected to pass within ``threshold_nm`` nautical miles
    within the next ``horizon_minutes`` minutes.
    """
    moving: list[tuple[dict[str, Any], float, float]] = []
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
        moving.append((vessel, sog_val, hdg))

    alerts: list[dict[str, Any]] = []
    count = len(moving)

    for i in range(count):
        v1, sog1, hdg1 = moving[i]
        lat1 = float(v1["lat"])
        lon1 = float(v1["lon"])
        rad1 = math.radians(hdg1)
        vx1 = sog1 * math.sin(rad1)
        vy1 = sog1 * math.cos(rad1)

        for j in range(i + 1, count):
            v2, sog2, hdg2 = moving[j]
            lat2 = float(v2["lat"])
            lon2 = float(v2["lon"])

            if (
                abs(lat2 - lat1) > MAX_PAIR_DELTA_DEG
                or abs(lon2 - lon1) > MAX_PAIR_DELTA_DEG
            ):
                continue

            cos_lat = max(math.cos(math.radians((lat1 + lat2) * 0.5)), 1e-4)
            rx = (lon2 - lon1) * NM_PER_DEG_LAT * cos_lat
            ry = (lat2 - lat1) * NM_PER_DEG_LAT

            rad2 = math.radians(hdg2)
            vx2 = sog2 * math.sin(rad2)
            vy2 = sog2 * math.cos(rad2)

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

            mmsi_a = str(v1["mmsi"])
            mmsi_b = str(v2["mmsi"])
            pair_id = "-".join(sorted((mmsi_a, mmsi_b)))

            alerts.append(
                {
                    "id": pair_id,
                    "mmsi_a": mmsi_a,
                    "mmsi_b": mmsi_b,
                    "name_a": v1.get("name") or f"MMSI {mmsi_a}",
                    "name_b": v2.get("name") or f"MMSI {mmsi_b}",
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

"""Port of Melbourne (AU MEL) geofencing, dwell-time, manifest, and ETA exception engine."""

from __future__ import annotations

import hashlib
import math
import random
import re
from datetime import datetime, timezone
from typing import Any, Callable

# Default bounding box: Port Phillip Bay / Port of Melbourne (AU MEL)
PORT_MELBOURNE_BBOX: dict[str, float] = {
    "west": 144.3,
    "south": -38.4,
    "east": 145.1,
    "north": -37.8,
}

ANCHORAGE_MAX_SOG_KNOTS = 1.5
DWELL_THRESHOLD_LIVE_MIN = 15.0
DWELL_THRESHOLD_MOCK_MIN = 1.0
ETA_SLIP_THRESHOLD_MIN = 30.0

EARTH_RADIUS_NM = 3440.065

PORT_GEOFENCES: list[dict[str, Any]] = [
    {
        "id": "outer_anchorage",
        "name": "Outer Anchorage Zone",
        "subtitle": "Waiting Area",
        "zone": "ANCHORAGE",
        "style": "amber-dashed",
        "polygon": [
            [-37.890, 144.840],
            [-37.890, 144.935],
            [-37.975, 144.935],
            [-37.975, 144.840],
        ],
    },
    {
        "id": "webb_dock",
        "name": "Webb Dock Terminal",
        "subtitle": "Berth Zone",
        "zone": "BERTH",
        "style": "emerald",
        "polygon": [
            [-37.834, 144.900],
            [-37.834, 144.918],
            [-37.848, 144.918],
            [-37.848, 144.900],
        ],
    },
    {
        "id": "swanson_dock",
        "name": "Swanson & Appleton Docks",
        "subtitle": "Berth Zone",
        "zone": "BERTH",
        "style": "emerald",
        "polygon": [
            [-37.805, 144.908],
            [-37.805, 144.926],
            [-37.822, 144.926],
            [-37.822, 144.908],
        ],
    },
]

BERTH_TARGETS: dict[str, tuple[float, float]] = {
    "Webb Dock East": (-37.841, 144.909),
    "Swanson Dock West": (-37.8135, 144.917),
}

EXTENDED_BERTH_COORDS: tuple[tuple[tuple[str, ...], tuple[float, float]], ...] = (
    (("webb", "wd"), (-37.841, 144.909)),
    (("swanson", "sw"), (-37.8135, 144.917)),
    (("appleton", "app"), (-37.8165, 144.9225)),
    (("victoria", "vic"), (-37.8185, 144.933)),
    (("station", "st pier"), (-37.844, 144.932)),
    (("gellibrand", "gell"), (-37.861, 144.907)),
    (("holden", "yarraville", "maribyrnong"), (-37.818, 144.900)),
)

_AIS_TYPE_LABELS: dict[int, str] = {
    30: "Fishing",
    31: "Towing",
    32: "Towing",
    33: "Dredging",
    34: "Diving Ops",
    35: "Military",
    36: "Sailing",
    37: "Pleasure Craft",
    50: "Pilot Vessel",
    51: "Search & Rescue",
    52: "Tug",
    53: "Port Tender",
    54: "Anti-Pollution",
    55: "Law Enforcement",
    58: "Medical Transport",
    59: "Special Craft",
}

_AIS_MM_DD_RE = re.compile(r"^(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})$")


def map_ais_ship_type(raw_type: Any) -> str | None:
    """Map numeric AIS ship type code (ITU-R M.1371) or label to a readable string."""
    if raw_type is None:
        return None
    if isinstance(raw_type, bool):
        return None

    code: int | None = None
    if isinstance(raw_type, (int, float)):
        code = int(raw_type)
    else:
        text = str(raw_type).strip()
        if not text:
            return None
        if text.isdigit():
            code = int(text)
        else:
            return text

    if code <= 0:
        return None
    if code in _AIS_TYPE_LABELS:
        return _AIS_TYPE_LABELS[code]
    if 40 <= code <= 49:
        return "High Speed Craft"
    if 60 <= code <= 69:
        return "Passenger"
    if 70 <= code <= 79:
        return "Cargo"
    if 80 <= code <= 89:
        return "Tanker"
    if 90 <= code <= 99:
        return "Other"
    return f"Type {code}"


def parse_ais_static_eta(raw_eta: Any, ref_ts: float | None = None) -> float | None:
    """Parse AIS static ETA (``MM-DDTHH:MM`` UTC or ISO-8601) into a UTC Unix epoch."""
    if not raw_eta:
        return None
    text = str(raw_eta).strip()
    if not text:
        return None

    now_dt = datetime.fromtimestamp(
        ref_ts if ref_ts is not None else datetime.now(timezone.utc).timestamp(),
        tz=timezone.utc,
    )

    m = _AIS_MM_DD_RE.match(text)
    if m:
        month, day, hour, minute = (int(g) for g in m.groups())
        if month == 0 or month > 12 or day == 0 or day > 31 or hour >= 24 or minute >= 60:
            return None
        for year_candidate in (now_dt.year, now_dt.year + 1, now_dt.year - 1):
            try:
                dt = datetime(year_candidate, month, day, hour, minute, tzinfo=timezone.utc)
            except ValueError:
                continue
            delta_days = (dt - now_dt).total_seconds() / 86400.0
            if -180.0 <= delta_days <= 185.0:
                return dt.timestamp()
        return None

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def resolve_berth_coordinates(berth_name: str | None) -> tuple[float, float]:
    """Map a berth name (Ports Victoria or internal) to Port of Melbourne coordinates."""
    if berth_name:
        if berth_name in BERTH_TARGETS:
            return BERTH_TARGETS[berth_name]
        lowered = berth_name.lower()
        for keywords, coords in EXTENDED_BERTH_COORDS:
            if any(kw in lowered for kw in keywords):
                return coords
    return BERTH_TARGETS["Swanson Dock West"]

CARGO_CATALOG: list[str] = [
    "4x 40ft Reefer Containers (Dairy & Produce)",
    "12x 20ft General Cargo (Industrial Parts)",
    "Ro/Ro Automotive (180 Vehicles)",
    "24x 40ft High-Cube Consumer Electronics",
    "8x 20ft ISO Tank Containers (Food-Grade Liquid)",
    "16x 40ft Apparel & Retail Freight",
    "6x 40ft Reefer Containers (Cold-Chain Pharma)",
    "Breakbulk Structural Steel (420 MT)",
    "18x 20ft Building Materials & Timber",
    "10x 40ft Agricultural Machinery Parts",
]


def point_in_polygon(lat: float, lon: float, polygon: list[list[float]]) -> bool:
    """Return True if ``(lat, lon)`` is inside ``polygon`` using ray-casting."""
    n = len(polygon)
    if n < 3:
        return False

    inside = False
    j = n - 1
    for i in range(n):
        lat_i, lon_i = polygon[i]
        lat_j, lon_j = polygon[j]
        if ((lat_i > lat) != (lat_j > lat)) and (
            lon < (lon_j - lon_i) * (lat - lat_i) / (lat_j - lat_i) + lon_i
        ):
            inside = not inside
        j = i
    return inside


def classify_zone(lat: float, lon: float) -> tuple[str, str | None]:
    """Classify coordinates against Port of Melbourne geofences."""
    # Check berth terminals first, then outer anchorage
    for fence in PORT_GEOFENCES:
        if fence["zone"] == "BERTH" and point_in_polygon(lat, lon, fence["polygon"]):
            return "BERTH", fence["name"]
    for fence in PORT_GEOFENCES:
        if fence["zone"] == "ANCHORAGE" and point_in_polygon(lat, lon, fence["polygon"]):
            return "ANCHORAGE", fence["name"]
    return "IN_TRANSIT", None


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in nautical miles between two lat/lon points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi * 0.5) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(d_lam * 0.5) ** 2)
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_NM * c


def deterministic_berth_for_mmsi(mmsi: str) -> str:
    """Deterministically assign Webb Dock East or Swanson Dock West from MMSI."""
    digest = hashlib.sha256(mmsi.encode("utf-8")).digest()
    return "Webb Dock East" if (digest[0] % 2 == 0) else "Swanson Dock West"


def generate_manifest(
    mmsi: str,
    first_seen_ts: float,
    lat: float,
    lon: float,
    zone: str,
    geofence_name: str | None,
) -> dict[str, Any]:
    """Deterministically generate a Bill of Lading and shipment manifest from MMSI."""
    digest = hashlib.sha256(mmsi.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:8], "big")
    rng = random.Random(seed)

    bol_num = 10000 + rng.randrange(90000)
    bol_number = f"MEL-BOL-{bol_num}"
    cargo_summary = CARGO_CATALOG[rng.randrange(len(CARGO_CATALOG))]

    if geofence_name == "Webb Dock Terminal":
        target_berth = "Webb Dock East"
    elif geofence_name == "Swanson & Appleton Docks":
        target_berth = "Swanson Dock West"
    else:
        target_berth = deterministic_berth_for_mmsi(mmsi)

    berth_lat, berth_lon = BERTH_TARGETS[target_berth]
    dist_nm = haversine_nm(lat, lon, berth_lat, berth_lon)

    if zone == "BERTH":
        scheduled_eta_ts = first_seen_ts
    else:
        # Nominal arrival assuming steady 12.5 kt channel approach + slot buffer
        nominal_transit_min = (dist_nm / 12.5) * 60.0 + rng.uniform(6.0, 16.0)
        scheduled_eta_ts = first_seen_ts + nominal_transit_min * 60.0

    return {
        "bol_number": bol_number,
        "cargo_summary": cargo_summary,
        "_sim_target_berth": target_berth,
        "_sim_scheduled_eta_ts": scheduled_eta_ts,
        "target_berth": target_berth,
        "_scheduled_eta_ts": scheduled_eta_ts,
        "scheduled_eta": _iso_from_ts(scheduled_eta_ts),
        "schedule_source": "SIMULATED",
    }


def _iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def make_milestone_event(
    event_type: str,
    vessel: dict[str, Any],
    details: str,
    ts: float | None = None,
) -> dict[str, Any]:
    """Create a structured EDI / webhook simulation milestone event."""
    now_ts = ts if ts is not None else datetime.now(timezone.utc).timestamp()
    return {
        "timestamp": _iso_from_ts(now_ts),
        "event_type": event_type,
        "mmsi": str(vessel["mmsi"]),
        "vessel_name": vessel.get("name") or f"VESSEL {vessel['mmsi']}",
        "bol_number": vessel.get("bol_number") or "MEL-BOL-00000",
        "zone": vessel.get("zone") or "IN_TRANSIT",
        "details": details,
        "webhook_status": "DISPATCHED (200 OK)",
    }


def evaluate_vessel_logistics(
    vessel: dict[str, Any],
    now_ts: float,
    mock_mode: bool,
    emit_event: Callable[[dict[str, Any]], None] | None = None,
    ports_vic_entry: dict[str, Any] | None = None,
) -> None:
    """Update geofence zone, dwell time, real/simulated schedule, ETA, and milestone events."""
    lat = float(vessel["lat"])
    lon = float(vessel["lon"])
    sog = float(vessel.get("sog") or 0.0)

    prev_zone = vessel.get("_prev_zone")
    new_zone, geofence_name = classify_zone(lat, lon)
    vessel["zone"] = new_zone
    vessel["geofence_name"] = geofence_name

    # Ensure deterministic base manifest exists
    if "bol_number" not in vessel:
        first_seen_ts = float(vessel.get("_first_seen_ts") or now_ts)
        vessel["_first_seen_ts"] = first_seen_ts
        manifest = generate_manifest(
            mmsi=str(vessel["mmsi"]),
            first_seen_ts=first_seen_ts,
            lat=lat,
            lon=lon,
            zone=new_zone,
            geofence_name=geofence_name,
        )
        vessel.update(manifest)

    # Priority schedule resolution: PORTS_VICTORIA -> AIS_STATIC -> SIMULATED
    prev_schedule_sig = (
        vessel.get("schedule_source"),
        vessel.get("target_berth"),
        vessel.get("scheduled_eta"),
        vessel.get("origin_port"),
        vessel.get("shipping_agent"),
    )

    if ports_vic_entry is not None:
        vessel["schedule_source"] = "PORTS_VICTORIA"
        vessel["target_berth"] = (
            ports_vic_entry.get("target_berth")
            or vessel.get("_sim_target_berth")
            or vessel["target_berth"]
        )
        if ports_vic_entry.get("scheduled_eta_ts") is not None:
            sched_ts = float(ports_vic_entry["scheduled_eta_ts"])
            vessel["_scheduled_eta_ts"] = sched_ts
            vessel["scheduled_eta"] = _iso_from_ts(sched_ts)
        vessel["origin_port"] = ports_vic_entry.get("origin_port")
        vessel["shipping_agent"] = ports_vic_entry.get("shipping_agent")
    elif vessel.get("_ais_eta_ts") is not None:
        vessel["schedule_source"] = "AIS_STATIC"
        sched_ts = float(vessel["_ais_eta_ts"])
        vessel["_scheduled_eta_ts"] = sched_ts
        vessel["scheduled_eta"] = _iso_from_ts(sched_ts)
        if vessel.get("dest"):
            vessel["target_berth"] = str(vessel["dest"])
        else:
            vessel["target_berth"] = vessel.get("_sim_target_berth") or vessel["target_berth"]
        vessel.setdefault("origin_port", None)
        vessel.setdefault("shipping_agent", None)
    else:
        vessel["schedule_source"] = "SIMULATED"
        vessel["target_berth"] = vessel.get("_sim_target_berth") or vessel["target_berth"]
        sim_ts = float(vessel.get("_sim_scheduled_eta_ts") or vessel["_scheduled_eta_ts"])
        vessel["_scheduled_eta_ts"] = sim_ts
        vessel["scheduled_eta"] = _iso_from_ts(sim_ts)
        vessel.setdefault("origin_port", None)
        vessel.setdefault("shipping_agent", None)

    new_schedule_sig = (
        vessel.get("schedule_source"),
        vessel.get("target_berth"),
        vessel.get("scheduled_eta"),
        vessel.get("origin_port"),
        vessel.get("shipping_agent"),
    )
    if new_schedule_sig != prev_schedule_sig:
        vessel["_meta_version"] = int(vessel.get("_meta_version") or 0) + 1

    # Dwell-time tracking in Outer Anchorage
    if new_zone == "ANCHORAGE":
        if vessel.get("_anchorage_entered_ts") is None and sog < ANCHORAGE_MAX_SOG_KNOTS:
            vessel["_anchorage_entered_ts"] = now_ts
        entered_ts = vessel.get("_anchorage_entered_ts")
        if entered_ts is not None:
            dwell_min = max(0.0, (now_ts - float(entered_ts)) / 60.0)
            vessel["anchorage_entered_at"] = _iso_from_ts(float(entered_ts))
            vessel["dwell_minutes"] = round(dwell_min, 1)
        else:
            vessel["anchorage_entered_at"] = None
            vessel["dwell_minutes"] = 0.0
    else:
        vessel["_anchorage_entered_ts"] = None
        vessel["anchorage_entered_at"] = None
        vessel["dwell_minutes"] = 0.0
        vessel["_dwell_event_sent"] = False

    # Distance and dynamic ETA calculation
    target_berth = vessel["target_berth"]
    berth_lat, berth_lon = resolve_berth_coordinates(target_berth)
    dist_nm = haversine_nm(lat, lon, berth_lat, berth_lon)
    vessel["distance_to_berth_nm"] = round(dist_nm, 2)

    scheduled_eta_ts = float(vessel["_scheduled_eta_ts"])
    dwell_threshold = DWELL_THRESHOLD_MOCK_MIN if mock_mode else DWELL_THRESHOLD_LIVE_MIN
    dwell_minutes = float(vessel.get("dwell_minutes") or 0.0)

    if new_zone == "BERTH":
        if prev_zone != "BERTH" and vessel.get("_berthed_at_ts") is None:
            vessel["_berthed_at_ts"] = now_ts
        berthed_ts = float(vessel.get("_berthed_at_ts") or now_ts)
        vessel["predicted_eta"] = _iso_from_ts(berthed_ts)
        vessel["delay_risk"] = False
        vessel["delay_minutes"] = 0
        vessel["delay_reason"] = None
        vessel["_eta_slip_sent"] = False
    else:
        vessel["_berthed_at_ts"] = None
        eff_sog = max(sog, 1.0)
        predicted_eta_ts = now_ts + (dist_nm / eff_sog) * 3600.0
        vessel["predicted_eta"] = _iso_from_ts(predicted_eta_ts)

        eta_slip_minutes = max(0.0, (predicted_eta_ts - scheduled_eta_ts) / 60.0)
        dwell_exceeded = new_zone == "ANCHORAGE" and dwell_minutes > dwell_threshold
        eta_slipped = eta_slip_minutes > ETA_SLIP_THRESHOLD_MIN

        if dwell_exceeded or eta_slipped:
            vessel["delay_risk"] = True
            delay_mins = max(eta_slip_minutes, dwell_minutes if dwell_exceeded else 0.0)
            vessel["delay_minutes"] = max(1, int(round(delay_mins)))
            if dwell_exceeded and eta_slipped:
                vessel["delay_reason"] = (
                    f"Anchorage dwell {dwell_minutes:.1f}m & ETA slip +{int(round(eta_slip_minutes))}m "
                    "— Drayage & customs clearance impacted"
                )
            elif dwell_exceeded:
                vessel["delay_reason"] = (
                    f"Anchorage dwell {dwell_minutes:.1f}m (> {dwell_threshold:.0f}m threshold) "
                    "— Berth slot & drayage impacted"
                )
            else:
                vessel["delay_reason"] = (
                    f"Predicted arrival +{int(round(eta_slip_minutes))}m behind schedule "
                    "— Drayage & customs clearance impacted"
                )
        else:
            vessel["delay_risk"] = False
            vessel["delay_minutes"] = 0
            vessel["delay_reason"] = None
            vessel["_eta_slip_sent"] = False

    # Milestone transition events
    if emit_event is not None:
        if prev_zone != "ANCHORAGE" and new_zone == "ANCHORAGE":
            emit_event(
                make_milestone_event(
                    "VESSEL_ENTERED_ANCHORAGE",
                    vessel,
                    f"Entered Outer Anchorage Zone at {sog:.1f} kt bound for {target_berth}.",
                    ts=now_ts,
                )
            )

        if (
            new_zone == "ANCHORAGE"
            and dwell_minutes > dwell_threshold
            and not vessel.get("_dwell_event_sent")
        ):
            vessel["_dwell_event_sent"] = True
            emit_event(
                make_milestone_event(
                    "DWELL_THRESHOLD_EXCEEDED",
                    vessel,
                    f"Anchorage dwell {dwell_minutes:.1f}m exceeded {dwell_threshold:.0f}m SLA threshold.",
                    ts=now_ts,
                )
            )

        if (
            new_zone != "BERTH"
            and eta_slipped
            and not vessel.get("_eta_slip_sent")
        ):
            vessel["_eta_slip_sent"] = True
            emit_event(
                make_milestone_event(
                    "ETA_SLIP_DETECTED",
                    vessel,
                    f"ETA slipped +{int(round(eta_slip_minutes))}m past schedule for {target_berth}.",
                    ts=now_ts,
                )
            )

        if prev_zone != "BERTH" and new_zone == "BERTH":
            emit_event(
                make_milestone_event(
                    "VESSEL_BERTHED",
                    vessel,
                    f"Berthed at {geofence_name} ({target_berth}); cargo discharge ready.",
                    ts=now_ts,
                )
            )

    vessel["_prev_zone"] = new_zone


def compute_port_congestion(vessels: dict[str, dict[str, Any]] | list[dict[str, Any]]) -> dict[str, Any]:
    """Compute Port of Melbourne congestion KPIs across active or historical vessels."""
    anchored_dwells: list[float] = []
    berthed_count = 0
    in_transit_count = 0
    exception_count = 0

    iterable = vessels.values() if isinstance(vessels, dict) else vessels
    for vessel in iterable:
        zone = vessel.get("zone")
        dwell_val = float(vessel.get("dwell_minutes") or 0.0)
        if zone == "ANCHORAGE" and (
            vessel.get("_anchorage_entered_ts") is not None
            or dwell_val > 0.0
            or float(vessel.get("sog") or 0.0) < ANCHORAGE_MAX_SOG_KNOTS
        ):
            anchored_dwells.append(dwell_val)
        elif zone == "BERTH":
            berthed_count += 1
        else:
            in_transit_count += 1

        if vessel.get("delay_risk"):
            exception_count += 1

    anchored_count = len(anchored_dwells)
    avg_dwell = (
        round(sum(anchored_dwells) / anchored_count, 1) if anchored_count > 0 else 0.0
    )

    if anchored_count < 3:
        congestion_level = "LOW"
    elif anchored_count <= 7:
        congestion_level = "MODERATE"
    else:
        congestion_level = "HIGH"

    return {
        "anchored_count": anchored_count,
        "berthed_count": berthed_count,
        "in_transit_count": in_transit_count,
        "avg_dwell_minutes": avg_dwell,
        "exception_count": exception_count,
        "congestion_level": congestion_level,
    }


def reconstruct_historical_vessel(
    row: dict[str, Any],
    snapshot_ts: float,
    mock_mode: bool,
    metadata_lookup: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Reconstruct full vessel telemetry & manifest from a stored SQLite snapshot row."""
    mmsi = str(row["mmsi"])
    lat = float(row["lat"])
    lon = float(row["lon"])
    sog = float(row.get("sog") or 0.0)
    heading = float(row["heading"]) if row.get("heading") is not None else None
    zone = str(row.get("zone") or "IN_TRANSIT")
    dwell_minutes = float(row.get("dwell_minutes") or 0.0)
    delay_risk = bool(row.get("delay_risk"))

    name = f"VESSEL {mmsi}"
    ship_type = "Vessel"
    if metadata_lookup and mmsi in metadata_lookup:
        name, ship_type = metadata_lookup[mmsi]

    _, geofence_name = classify_zone(lat, lon)
    manifest = generate_manifest(
        mmsi=mmsi,
        first_seen_ts=snapshot_ts,
        lat=lat,
        lon=lon,
        zone=zone,
        geofence_name=geofence_name,
    )
    berth_lat, berth_lon = resolve_berth_coordinates(manifest["target_berth"])
    dist_nm = round(haversine_nm(lat, lon, berth_lat, berth_lon), 2)

    if zone == "BERTH":
        predicted_eta_ts = snapshot_ts
    else:
        predicted_eta_ts = snapshot_ts + (dist_nm / max(sog, 1.0)) * 3600.0

    eta_slip = max(0.0, (predicted_eta_ts - float(manifest["_scheduled_eta_ts"])) / 60.0)
    delay_minutes = (
        max(1, int(round(max(eta_slip, dwell_minutes)))) if delay_risk else 0
    )
    delay_reason = None
    if delay_risk:
        dwell_limit = DWELL_THRESHOLD_MOCK_MIN if mock_mode else DWELL_THRESHOLD_LIVE_MIN
        if zone == "ANCHORAGE" and dwell_minutes > dwell_limit:
            delay_reason = (
                f"Recorded anchorage dwell {dwell_minutes:.1f}m — Berth slot & drayage impacted"
            )
        else:
            delay_reason = (
                f"Recorded ETA slip +{delay_minutes}m — Drayage & customs clearance impacted"
            )

    return {
        "mmsi": mmsi,
        "name": name,
        "ship_type": ship_type,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "sog": round(sog, 2),
        "cog": heading,
        "heading": heading,
        "course": heading,
        "zone": zone,
        "geofence_name": geofence_name,
        "dwell_minutes": round(dwell_minutes, 1),
        "bol_number": manifest["bol_number"],
        "cargo_summary": manifest["cargo_summary"],
        "target_berth": manifest["target_berth"],
        "distance_to_berth_nm": dist_nm,
        "scheduled_eta": manifest["scheduled_eta"],
        "schedule_source": manifest["schedule_source"],
        "predicted_eta": _iso_from_ts(predicted_eta_ts),
        "delay_risk": delay_risk,
        "delay_minutes": delay_minutes,
        "delay_reason": delay_reason,
        "last_updated": _iso_from_ts(snapshot_ts),
        "trail": [],
    }

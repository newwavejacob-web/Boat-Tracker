"""Mock AIS vessel generator for Port of Melbourne (AU MEL) and custom ocean regions."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

from backend.logistics import PORT_MELBOURNE_BBOX, deterministic_berth_for_mmsi

DEFAULT_BBOX: dict[str, float] = dict(PORT_MELBOURNE_BBOX)

MOCK_ATTRIBUTION = "Simulated AIS Feed (MOCK_MODE=true)"

VESSEL_TEMPLATES: list[tuple[str, str, str]] = [
    ("503118420", "ANL BASS STRAIT", "Container"),
    ("563098210", "MAERSK MELBOURNE", "Container"),
    ("636019842", "MSC TASMANIA", "Container"),
    ("228391044", "CMA CGM VICTORIA", "Container"),
    ("538007631", "HAPAG SYDNEY", "Container"),
    ("477291044", "OOCL BRISBANE", "Container"),
    ("413498210", "COSCO PHILLIP", "Container"),
    ("372819044", "ONE OCEANIA", "Container"),
    ("257819200", "HOEGH AUTOLINER", "Ro/Ro Vehicle Carrier"),
    ("503004192", "SPIRIT OF HOBART", "Ro/Ro Passenger"),
    ("353918200", "PACIFIC ENDEAVOUR", "Bulk Carrier"),
    ("564820193", "NYK SOUTHERN CROSS", "Container"),
    ("311048912", "NORDIC HORIZON", "Tanker"),
    ("636092184", "STAR OF YARRA", "Bulk Carrier"),
    ("503440912", "PORT PHILLIP PILOT", "Pilot Vessel"),
    ("503612098", "SVITZER GEELONG", "Tug"),
    ("503318490", "WEBB DOCK EXPRESS", "Container"),
    ("354820193", "EMERALD REEFER", "Reefer"),
    ("311092341", "SOLARIS GAS", "LNG Carrier"),
    ("538004192", "ORION CARRIER", "General Cargo"),
    ("316028491", "CORAL TRADER", "Tanker"),
    ("538009811", "SOUTHERN VANGUARD", "General Cargo"),
    ("503771204", "BELLARINE RUNNER", "Offshore Supply"),
    ("503903411", "MORNINGTON STAR", "Tug"),
    ("503498210", "HOBSONS BAY", "Pilot Vessel"),
]


@dataclass
class MockVessel:
    """Internal state for a simulated AIS vessel."""

    mmsi: str
    name: str
    ship_type: str
    lat: float
    lon: float
    sog: float
    heading: float
    turn_rate: float = 0.0
    initial_anchorage_age_s: float = 0.0
    # Optional scripted arrival behavior for live Port of Melbourne milestone demos
    target_stop_lat: float | None = None
    target_stop_sog: float | None = None
    stay_box: tuple[float, float, float, float] | None = None  # (south, west, north, east)

    def step(self, dt_seconds: float, bbox: dict[str, float]) -> None:
        """Advance vessel position over ``dt_seconds`` and respect bounds."""
        if self.target_stop_lat is not None and self.lat >= self.target_stop_lat:
            self.sog = self.target_stop_sog if self.target_stop_sog is not None else 0.0
            self.turn_rate = 0.0
            self.target_stop_lat = None

        if self.sog <= 0.01:
            return

        dt_hours = dt_seconds / 3600.0
        distance_nm = self.sog * dt_hours

        self.heading = (self.heading + self.turn_rate * dt_seconds) % 360.0
        rad = math.radians(self.heading)
        cos_lat = max(math.cos(math.radians(self.lat)), 0.1)

        dlat = (distance_nm * math.cos(rad)) / 60.0
        dlon = (distance_nm * math.sin(rad)) / (60.0 * cos_lat)

        self.lat += dlat
        self.lon += dlon

        if self.stay_box is not None:
            min_lat, min_lon, max_lat, max_lon = self.stay_box
            height = max(max_lat - min_lat, 0.002)
            width = max(max_lon - min_lon, 0.002)
        else:
            width = max(bbox["east"] - bbox["west"], 0.01)
            height = max(bbox["north"] - bbox["south"], 0.01)
            pad_lon = min(width * 0.04, 0.08)
            pad_lat = min(height * 0.04, 0.06)
            min_lat = bbox["south"] + pad_lat
            max_lat = bbox["north"] - pad_lat
            min_lon = bbox["west"] + pad_lon
            max_lon = bbox["east"] - pad_lon

        if self.lat < min_lat:
            self.lat = min_lat + min(min_lat - self.lat, height * 0.2)
            self.heading = (180.0 - self.heading) % 360.0
        elif self.lat > max_lat:
            self.lat = max_lat - min(self.lat - max_lat, height * 0.2)
            self.heading = (180.0 - self.heading) % 360.0

        if self.lon < min_lon:
            self.lon = min_lon + min(min_lon - self.lon, width * 0.2)
            self.heading = (-self.heading) % 360.0
        elif self.lon > max_lon:
            self.lon = max_lon - min(self.lon - max_lon, width * 0.2)
            self.heading = (-self.heading) % 360.0

    def to_position_dict(self) -> dict[str, Any]:
        """Convert to a Pelyr-compatible position payload."""
        return {
            "mmsi": self.mmsi,
            "name": self.name,
            "ship_type": self.ship_type,
            "lat": round(self.lat, 6),
            "lon": round(self.lon, 6),
            "sog": round(self.sog, 1),
            "cog": round(self.heading, 1),
            "heading": round(self.heading, 1),
        }


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _is_port_melbourne_region(bbox: dict[str, float]) -> bool:
    """Return True when ``bbox`` covers the Port of Melbourne / Port Phillip Bay sector."""
    return (
        bbox["south"] <= -37.90
        and bbox["north"] >= -37.85
        and bbox["west"] <= 144.85
        and bbox["east"] >= 144.95
    )


def _create_melbourne_fleet(seed: int = 42) -> list[MockVessel]:
    """Create a realistic 25-vessel mix across Port Phillip Bay, Anchorage, and Berths."""
    rng = random.Random(seed)
    fleet: list[MockVessel] = []

    # Separate templates by deterministic target berth so berthed ships sit in their assigned terminal
    webb_templates = [
        t for t in VESSEL_TEMPLATES if deterministic_berth_for_mmsi(t[0]) == "Webb Dock East"
    ]
    swanson_templates = [
        t for t in VESSEL_TEMPLATES if deterministic_berth_for_mmsi(t[0]) == "Swanson Dock West"
    ]

    used_mmsis: set[str] = set()

    # 1. Two vessels berthed at Webb Dock Terminal (within [-37.848..-37.834, 144.900..144.918])
    webb_slots = [(-37.839, 144.906), (-37.844, 144.912)]
    for tpl, (lat, lon) in zip(webb_templates[:2], webb_slots):
        used_mmsis.add(tpl[0])
        fleet.append(
            MockVessel(
                mmsi=tpl[0],
                name=tpl[1],
                ship_type=tpl[2],
                lat=lat,
                lon=lon,
                sog=0.0,
                heading=352.0,
            )
        )

    # 2. Two vessels berthed at Swanson & Appleton Docks (within [-37.822..-37.805, 144.908..144.926])
    swanson_slots = [(-37.812, 144.914), (-37.818, 144.920)]
    for tpl, (lat, lon) in zip(swanson_templates[:2], swanson_slots):
        used_mmsis.add(tpl[0])
        fleet.append(
            MockVessel(
                mmsi=tpl[0],
                name=tpl[1],
                ship_type=tpl[2],
                lat=lat,
                lon=lon,
                sog=0.0,
                heading=15.0,
            )
        )

    # 3. One vessel approaching berth just south of its terminal (triggers VESSEL_BERTHED live)
    if len(webb_templates) > 2:
        berthing_tpl = webb_templates[2]
        berthing_start = (-37.8515, 144.909, -37.842)
    else:
        berthing_tpl = swanson_templates[2]
        berthing_start = (-37.8260, 144.917, -37.815)
    used_mmsis.add(berthing_tpl[0])
    fleet.append(
        MockVessel(
            mmsi=berthing_tpl[0],
            name=berthing_tpl[1],
            ship_type=berthing_tpl[2],
            lat=berthing_start[0],
            lon=berthing_start[1],
            sog=5.5,
            heading=0.0,
            target_stop_lat=berthing_start[2],
            target_stop_sog=0.0,
        )
    )

    remaining = [t for t in VESSEL_TEMPLATES if t[0] not in used_mmsis]

    # 4. Five vessels dwelling inside Outer Anchorage ([-37.975..-37.890, 144.840..144.935])
    # Three pre-aged past the 1m mock threshold (immediate exceptions), two about to cross it live
    anchorage_configs = [
        (-37.912, 144.872, 0.2, 15.0, 220.0),
        (-37.930, 144.905, 0.1, 340.0, 165.0),
        (-37.952, 144.862, 0.3, 45.0, 110.0),
        (-37.920, 144.918, 0.2, 195.0, 38.0),
        (-37.958, 144.900, 0.2, 285.0, 28.0),
    ]
    anchorage_box = (-37.968, 144.848, -37.898, 144.928)
    for tpl, (lat, lon, sog, hdg, age_s) in zip(remaining[:5], anchorage_configs):
        used_mmsis.add(tpl[0])
        fleet.append(
            MockVessel(
                mmsi=tpl[0],
                name=tpl[1],
                ship_type=tpl[2],
                lat=lat,
                lon=lon,
                sog=sog,
                heading=hdg,
                turn_rate=0.4,
                initial_anchorage_age_s=age_s,
                stay_box=anchorage_box,
            )
        )

    # 5. One vessel approaching Outer Anchorage from south (triggers VESSEL_ENTERED_ANCHORAGE live)
    approaching_anchor_tpl = remaining[5]
    used_mmsis.add(approaching_anchor_tpl[0])
    fleet.append(
        MockVessel(
            mmsi=approaching_anchor_tpl[0],
            name=approaching_anchor_tpl[1],
            ship_type=approaching_anchor_tpl[2],
            lat=-37.9785,
            lon=144.888,
            sog=7.0,
            heading=358.0,
            target_stop_lat=-37.942,
            target_stop_sog=0.2,
            stay_box=(-37.992, 144.855, -37.905, 144.920),
        )
    )

    channel_remaining = [t for t in VESSEL_TEMPLATES if t[0] not in used_mmsis]

    # 6. Converging CPA pair in Port Phillip central shipping channel
    fleet.append(
        MockVessel(
            mmsi=channel_remaining[0][0],
            name=channel_remaining[0][1],
            ship_type=channel_remaining[0][2],
            lat=-38.120,
            lon=144.715,
            sog=15.0,
            heading=85.0,
        )
    )
    fleet.append(
        MockVessel(
            mmsi=channel_remaining[1][0],
            name=channel_remaining[1][1],
            ship_type=channel_remaining[1][2],
            lat=-38.155,
            lon=144.760,
            sog=16.0,
            heading=5.0,
        )
    )

    # 7. Remaining 12 vessels along Port Phillip Heads, South Channel & Bay approaches
    channel_waypoints = [
        (-38.285, 144.620, 42.0, 14.5),   # Port Phillip Heads inbound
        (-38.250, 144.710, 68.0, 13.0),   # South Channel inbound
        (-38.210, 144.815, 12.0, 15.0),   # Turning north toward Melbourne
        (-38.140, 144.865, 355.0, 13.5),  # Main shipping fairway northbound
        (-38.065, 144.875, 182.0, 14.0),  # Outbound main channel
        (-38.020, 144.810, 165.0, 11.5),  # West bay lane
        (-38.190, 144.650, 35.0, 12.5),   # Geelong / West Channel approach
        (-38.110, 144.540, 250.0, 11.0),  # Corio Bay / Geelong channel
        (-38.260, 144.880, 325.0, 10.5),  # Mornington approach
        (-38.030, 144.930, 200.0, 12.0),  # Brighton coastal transit
        (-38.330, 144.550, 48.0, 16.0),   # Bass Strait approach
        (-38.005, 144.895, 178.0, 9.5),   # Hobsons Bay outbound
    ]

    for tpl, (lat, lon, hdg, sog) in zip(channel_remaining[2:], channel_waypoints):
        fleet.append(
            MockVessel(
                mmsi=tpl[0],
                name=tpl[1],
                ship_type=tpl[2],
                lat=lat + rng.uniform(-0.004, 0.004),
                lon=lon + rng.uniform(-0.005, 0.005),
                sog=sog,
                heading=hdg,
                turn_rate=rng.uniform(-0.12, 0.12),
            )
        )

    return fleet


EXTRA_SHIP_TYPES: tuple[str, ...] = (
    "Container",
    "Tanker",
    "Bulk Carrier",
    "Ro/Ro Vehicle Carrier",
    "General Cargo",
    "Reefer",
    "Tug",
)


def create_mock_fleet(
    bbox: dict[str, float] | None = None,
    count: int = 25,
    seed: int = 42,
) -> list[MockVessel]:
    """Create ``count`` simulated vessels inside ``bbox``."""
    target_count = max(1, int(count))
    box = bbox or DEFAULT_BBOX
    rng = random.Random(seed)

    if _is_port_melbourne_region(box):
        fleet = _create_melbourne_fleet(seed=seed)
        if target_count <= len(fleet):
            return fleet[:target_count]

        anchorage_box = (-37.970, 144.845, -37.895, 144.930)
        for idx in range(len(fleet), target_count):
            mmsi = f"509{idx:06d}"
            ship_type = EXTRA_SHIP_TYPES[idx % len(EXTRA_SHIP_TYPES)]
            name = f"AU MEL {ship_type.split()[0].upper()} {idx}"
            bucket = idx % 20  # 3/20 (15%) anchored, 2/20 (10%) berthed, 15/20 (75%) transit

            if bucket < 3:
                # Dwelling in Outer Anchorage
                fleet.append(
                    MockVessel(
                        mmsi=mmsi,
                        name=name,
                        ship_type=ship_type,
                        lat=rng.uniform(-37.968, -37.898),
                        lon=rng.uniform(144.848, 144.928),
                        sog=rng.uniform(0.0, 0.7),
                        heading=rng.uniform(0.0, 359.9),
                        turn_rate=rng.uniform(-0.3, 0.3),
                        initial_anchorage_age_s=rng.uniform(30.0, 260.0),
                        stay_box=anchorage_box,
                    )
                )
            elif bucket < 5:
                # Berthed at assigned Port of Melbourne terminal
                berth = deterministic_berth_for_mmsi(mmsi)
                if berth == "Webb Dock East":
                    lat = rng.uniform(-37.846, -37.836)
                    lon = rng.uniform(144.902, 144.916)
                else:
                    lat = rng.uniform(-37.820, -37.807)
                    lon = rng.uniform(144.910, 144.924)
                fleet.append(
                    MockVessel(
                        mmsi=mmsi,
                        name=name,
                        ship_type=ship_type,
                        lat=lat,
                        lon=lon,
                        sog=0.0,
                        heading=rng.choice((352.0, 15.0, 172.0)),
                    )
                )
            else:
                # Transiting Port Phillip Bay shipping channels
                fleet.append(
                    MockVessel(
                        mmsi=mmsi,
                        name=name,
                        ship_type=ship_type,
                        lat=rng.uniform(-38.36, -37.86),
                        lon=rng.uniform(144.48, 145.02),
                        sog=rng.uniform(7.5, 20.0),
                        heading=rng.uniform(0.0, 359.9),
                        turn_rate=rng.uniform(-0.18, 0.18),
                    )
                )
        return fleet

    fleet: list[MockVessel] = []

    west = float(box["west"])
    east = float(box["east"])
    south = float(box["south"])
    north = float(box["north"])

    width = max(east - west, 0.02)
    height = max(north - south, 0.02)
    center_lat = (south + north) * 0.5
    center_lon = (west + east) * 0.5
    cos_lat = max(math.cos(math.radians(center_lat)), 0.15)

    pad_lat = min(height * 0.08, 0.08)
    pad_lon = min(width * 0.08, 0.12)
    min_lat, max_lat = south + pad_lat, north - pad_lat
    min_lon, max_lon = west + pad_lon, east - pad_lon

    offset_lat = min(0.045, height * 0.16)
    offset_lon = min(0.045 / cos_lat, width * 0.16)

    # Converging CPA Scenario 1
    c1_lat = _clamp(center_lat + height * 0.06, min_lat + offset_lat, max_lat - offset_lat)
    c1_lon = _clamp(center_lon - width * 0.16, min_lon + offset_lon, max_lon - offset_lon)
    fleet.append(
        MockVessel(
            mmsi=VESSEL_TEMPLATES[0][0],
            name=VESSEL_TEMPLATES[0][1],
            ship_type=VESSEL_TEMPLATES[0][2],
            lat=c1_lat,
            lon=c1_lon - offset_lon,
            sog=15.0,
            heading=90.0,
        )
    )
    fleet.append(
        MockVessel(
            mmsi=VESSEL_TEMPLATES[1][0],
            name=VESSEL_TEMPLATES[1][1],
            ship_type=VESSEL_TEMPLATES[1][2],
            lat=c1_lat - offset_lat,
            lon=c1_lon,
            sog=16.5,
            heading=0.0,
        )
    )

    # Converging CPA Scenario 2
    c2_lat = _clamp(center_lat - height * 0.10, min_lat + offset_lat, max_lat - offset_lat)
    c2_lon = _clamp(center_lon + width * 0.18, min_lon + offset_lon, max_lon - offset_lon)
    fleet.append(
        MockVessel(
            mmsi=VESSEL_TEMPLATES[2][0],
            name=VESSEL_TEMPLATES[2][1],
            ship_type=VESSEL_TEMPLATES[2][2],
            lat=c2_lat - offset_lat * 0.65,
            lon=c2_lon - offset_lon * 0.85,
            sog=15.5,
            heading=60.0,
        )
    )
    fleet.append(
        MockVessel(
            mmsi=VESSEL_TEMPLATES[3][0],
            name=VESSEL_TEMPLATES[3][1],
            ship_type=VESSEL_TEMPLATES[3][2],
            lat=c2_lat + offset_lat * 0.75,
            lon=c2_lon + offset_lon * 0.55,
            sog=14.0,
            heading=215.0,
        )
    )

    sector_offsets = [
        (0.28, -0.32),
        (0.32, -0.05),
        (-0.25, 0.02),
        (0.05, 0.25),
        (-0.22, -0.28),
        (0.22, 0.30),
    ]

    for idx in range(4, min(target_count, len(VESSEL_TEMPLATES))):
        mmsi, name, ship_type = VESSEL_TEMPLATES[idx]
        lat_off, lon_off = sector_offsets[idx % len(sector_offsets)]
        base_lat = center_lat + lat_off * height
        base_lon = center_lon + lon_off * width
        lat = _clamp(base_lat + rng.uniform(-0.18, 0.18) * height, min_lat, max_lat)
        lon = _clamp(base_lon + rng.uniform(-0.18, 0.18) * width, min_lon, max_lon)
        sog = rng.uniform(6.5, 19.5)
        heading = rng.uniform(0.0, 359.9)
        turn_rate = rng.uniform(-0.18, 0.18)
        fleet.append(
            MockVessel(
                mmsi=mmsi,
                name=name,
                ship_type=ship_type,
                lat=lat,
                lon=lon,
                sog=sog,
                heading=heading,
                turn_rate=turn_rate,
            )
        )

    for idx in range(len(fleet), target_count):
        ship_type = EXTRA_SHIP_TYPES[idx % len(EXTRA_SHIP_TYPES)]
        fleet.append(
            MockVessel(
                mmsi=f"509{idx:06d}",
                name=f"VESSEL {idx}",
                ship_type=ship_type,
                lat=rng.uniform(min_lat, max_lat),
                lon=rng.uniform(min_lon, max_lon),
                sog=rng.uniform(6.0, 20.0),
                heading=rng.uniform(0.0, 359.9),
                turn_rate=rng.uniform(-0.18, 0.18),
            )
        )

    return fleet[:target_count]

"""Mock AIS vessel generator for testing any tracked ocean bounding box without a live API key."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

DEFAULT_BBOX: dict[str, float] = {
    "west": -95.5,
    "south": 28.0,
    "east": -89.0,
    "north": 30.0,
}

MOCK_ATTRIBUTION = "Simulated AIS Feed (MOCK_MODE=true)"

VESSEL_TEMPLATES: list[tuple[str, str, str]] = [
    ("367412890", "GULF NAVIGATOR", "Offshore Supply"),
    ("368104520", "BAYOU CHALLENGER", "Tanker"),
    ("311048912", "NORDIC HORIZON", "Tanker"),
    ("538007631", "ATLANTIC TRADER", "Cargo"),
    ("367551204", "GALVESTON BAY", "Tug"),
    ("366984120", "MISSISSIPPI QUEEN", "Cargo"),
    ("636019842", "CRESCENT SPIRIT", "LNG Carrier"),
    ("367820194", "SABINE PIONEER", "Offshore Supply"),
    ("353918200", "PELICAN STAR", "Cargo"),
    ("368440912", "DEEPWATER ENDEAVOR", "Offshore Supply"),
    ("477291044", "PACIFIC VANGUARD", "Bulk Carrier"),
    ("367109284", "LOUISIANA BELLE", "Tug"),
    ("316028491", "CORPUS CHRISTI", "Tanker"),
    ("538004192", "ORION CARRIER", "Cargo"),
    ("367903411", "PORT FOURCHON", "Offshore Supply"),
    ("372819044", "GULF STREAMLINE", "Container"),
    ("368221094", "ATCHAFALAYA", "Fishing"),
    ("636092184", "STAR OF HOUSTON", "Tanker"),
    ("367612098", "BARATARIA RUNNER", "Crew Boat"),
    ("354820193", "EMERALD WAVE", "Bulk Carrier"),
    ("367318490", "CALCASIEU PILOT", "Pilot Vessel"),
    ("311092341", "SOLARIS GAS", "LNG Carrier"),
    ("368771204", "VERMILION RIG", "Offshore Supply"),
    ("538009811", "TEXAS RANGER", "Tanker"),
    ("367498210", "DELTA FORCE", "Tug"),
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

    def step(self, dt_seconds: float, bbox: dict[str, float]) -> None:
        """Advance vessel position over ``dt_seconds`` and keep inside ``bbox``."""
        dt_hours = dt_seconds / 3600.0
        distance_nm = self.sog * dt_hours

        self.heading = (self.heading + self.turn_rate * dt_seconds) % 360.0
        rad = math.radians(self.heading)
        cos_lat = max(math.cos(math.radians(self.lat)), 0.1)

        dlat = (distance_nm * math.cos(rad)) / 60.0
        dlon = (distance_nm * math.sin(rad)) / (60.0 * cos_lat)

        self.lat += dlat
        self.lon += dlon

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


def create_mock_fleet(
    bbox: dict[str, float] | None = None,
    seed: int = 42,
) -> list[MockVessel]:
    """Create 25 simulated vessels inside ``bbox`` with two converging CPA pairs."""
    box = bbox or DEFAULT_BBOX
    rng = random.Random(seed)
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

    # Scale CPA approach distance (~2.5 NM in normal boxes, tighter in tiny harbor boxes)
    offset_lat = min(0.045, height * 0.16)
    offset_lon = min(0.045 / cos_lat, width * 0.16)

    # Scenario 1: Converging eastbound + northbound vessels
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

    # Scenario 2: Converging northeast + southwest-bound vessels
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

    # Remaining 21 vessels distributed across 6 sub-sectors inside the bounding box
    sector_offsets = [
        (0.28, -0.32),
        (0.32, -0.05),
        (-0.25, 0.02),
        (0.05, 0.25),
        (-0.22, -0.28),
        (0.22, 0.30),
    ]

    for idx in range(4, len(VESSEL_TEMPLATES)):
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

    return fleet

"""FastAPI backend for the Port of Melbourne (AU MEL) AIS & Logistics Exception Engine."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import random
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import orjson
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.cpa import compute_cpa_alerts, effective_heading
from backend.db import TrackerDB
from backend.logistics import (
    PORT_GEOFENCES,
    compute_port_congestion,
    evaluate_vessel_logistics,
    map_ais_ship_type,
    parse_ais_static_eta,
    reconstruct_historical_vessel,
)
from backend.metrics import LatencyProfiler
from backend.mock_ais import (
    DEFAULT_BBOX,
    MOCK_ATTRIBUTION,
    VESSEL_TEMPLATES,
    MockVessel,
    create_mock_fleet,
)
from backend.ports_vic import PortsVictoriaSchedule

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ais_tracker")

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"


def _parse_positive_int(value: str | None, default: int) -> int:
    if not value:
        return default
    try:
        parsed = int(value.strip())
        return parsed if parsed >= 1 else default
    except ValueError:
        return default


PELYR_WS_URL = "wss://stream.pelyr.com/v1/stream"
PELYR_REST_VESSELS_URL = "https://api.pelyr.com/v1/vessels"
PELYR_API_KEY = os.getenv("PELYR_API_KEY", "").strip()
CARTO_API_KEY = os.getenv("CARTO_API_KEY", "").strip()
MOCK_MODE = os.getenv("MOCK_MODE", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
MOCK_VESSELS = _parse_positive_int(os.getenv("MOCK_VESSELS"), 25)

SUBSCRIPTION_ID = "au-mel"
EARTH_RADIUS_KM = 6371.0088
# Stay safely below Pelyr's 3,500,000 km² free-tier bounding box limit
MAX_BBOX_AREA_KM2 = 3_200_000.0

CLEAN_EXIT_CLOSE_CODES = {4002, 4010, 4011}
REDEPLOY_CLOSE_CODE = 4012

STALE_VESSEL_SECONDS = 15 * 60  # 15 minutes
MAX_TRAIL_POINTS = 15
MAX_MILESTONE_EVENTS = 50
CPA_INTERVAL_SECONDS = 5.0
BROADCAST_INTERVAL_SECONDS = 2.0
SNAPSHOT_PERSIST_INTERVAL_SECONDS = 5.0 if MOCK_MODE else 30.0
RETENTION_CLEANUP_INTERVAL_SECONDS = 10 * 60.0  # 10 minutes
PORTS_VIC_REFRESH_SECONDS = 30 * 60.0  # 30 minutes


def build_subscribe_payload(bbox: dict[str, float]) -> dict[str, Any]:
    """Build a Pelyr subscribe frame requesting full position and static fields."""
    return {
        "type": "subscribe",
        "id": SUBSCRIPTION_ID,
        "bbox": [bbox],
        "fields": "full",
    }


def compute_bbox_area_km2(bbox: dict[str, float]) -> float:
    """Compute spherical surface area of a lat/lon bounding box in km²."""
    d_lon = math.radians(bbox["east"] - bbox["west"])
    sin_diff = math.sin(math.radians(bbox["north"])) - math.sin(
        math.radians(bbox["south"])
    )
    return (EARTH_RADIUS_KM**2) * d_lon * sin_diff


class BBoxRequest(BaseModel):
    """Bounding box coordinates payload for live region switching."""

    west: float
    south: float
    east: float
    north: float


class TrackerState:
    """Shared in-memory state for tracked vessels, logistics exceptions, and stream status."""

    def __init__(self) -> None:
        self.vessels: dict[str, dict[str, Any]] = {}
        self.cpa_alerts: list[dict[str, Any]] = []
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_MILESTONE_EVENTS)
        self.attribution_by_id: dict[str, str] = {}
        self.active_licenses: set[str] = set()
        self.active_bbox: dict[str, float] = dict(DEFAULT_BBOX)
        self.pelyr_ws: Any = None
        self.mock_fleet: list[MockVessel] = []
        self.profiler = LatencyProfiler()
        self.db: TrackerDB | None = None
        self.ports_vic = PortsVictoriaSchedule()
        self.static_cache: dict[str, dict[str, Any]] = {}
        self.vessel_meta: dict[str, tuple[str, str]] = {
            mmsi: (name, ship_type) for mmsi, name, ship_type in VESSEL_TEMPLATES
        }
        self.pending_db_events: list[dict[str, Any]] = []
        self._event_flush_signal: asyncio.Event | None = None
        self._last_broadcast_state: dict[str, tuple[Any, ...]] = {}
        self._pending_ws_events: list[dict[str, Any]] = []
        self.connection_status: str = "reconnecting"
        self.status_detail: str = "Initializing stream..."
        self.ws_clients: set[WebSocket] = set()

    def emit_event(self, event: dict[str, Any]) -> None:
        """Append a milestone event (newest-first) and queue WS delta & SQLite persistence."""
        self.events.appendleft(event)
        self._pending_ws_events.append(event)
        if len(self._pending_ws_events) > MAX_MILESTONE_EVENTS:
            self._pending_ws_events = self._pending_ws_events[-MAX_MILESTONE_EVENTS:]
        if self.db is not None:
            self.pending_db_events.append(event)
            if self._event_flush_signal is not None:
                self._event_flush_signal.set()

    def reseed_mock_fleet(self, bbox: dict[str, float], count: int = MOCK_VESSELS) -> None:
        """Regenerate ``count`` simulated vessels and initial trails inside ``bbox``."""
        self.mock_fleet = create_mock_fleet(bbox=bbox, count=count)
        now = time.time()
        for step_idx in range(5):
            step_ts = now - (4 - step_idx) * 15.0
            step_iso = datetime.fromtimestamp(step_ts, tz=timezone.utc).isoformat()
            for vessel in self.mock_fleet:
                vessel.step(15.0, bbox)
                self.upsert_vessel(
                    vessel.to_position_dict(),
                    initial_anchorage_age_s=vessel.initial_anchorage_age_s
                    if step_idx == 0
                    else 0.0,
                    emit_events=False,
                    evaluate_logistics=False,
                    now=step_ts,
                    now_iso=step_iso,
                )

        self.refresh_logistics(now_ts=now)

        if count <= 500:
            t_cpa = time.perf_counter()
            self.cpa_alerts = compute_cpa_alerts(
                self.vessels, threshold_nm=0.5, horizon_minutes=15.0
            )
            self.profiler.record_stage("cpa_ms", (time.perf_counter() - t_cpa) * 1000.0)

    def upsert_vessel(
        self,
        data: dict[str, Any],
        initial_anchorage_age_s: float = 0.0,
        emit_events: bool = True,
        evaluate_logistics: bool = True,
        now: float | None = None,
        now_iso: str | None = None,
    ) -> bool:
        """Insert or update an active vessel keyed by MMSI and evaluate port logistics."""
        raw_mmsi = data.get("mmsi")
        lat = data.get("lat")
        lon = data.get("lon")
        if raw_mmsi is None or lat is None or lon is None:
            return False

        try:
            mmsi = str(raw_mmsi).strip()
            lat_f = float(lat)
            lon_f = float(lon)
        except (TypeError, ValueError):
            return False

        if not mmsi:
            return False

        bbox = self.active_bbox
        if not (
            bbox["south"] <= lat_f <= bbox["north"]
            and bbox["west"] <= lon_f <= bbox["east"]
        ):
            return False

        ts_now = now if now is not None else time.time()
        iso_now = now_iso if now_iso is not None else datetime.now(timezone.utc).isoformat()
        existing = self.vessels.get(mmsi)

        sog_val = _parse_float(data.get("sog"))
        cog_val = _parse_angle(data.get("cog"), invalid_sentinels=(360.0,))
        heading_val = _parse_angle(data.get("heading"), invalid_sentinels=(511.0, 360.0))

        # Preserve prior static metadata if omitted in incremental position frames
        static_payload = data.get("static")
        if isinstance(static_payload, dict):
            self.upsert_static_data(mmsi, static_payload, refresh_vessel=False)

        inline_static_keys = ("imo", "callsign", "dest", "draught", "eta", "length", "beam", "dim_a", "dim_b", "dim_c", "dim_d")
        if any(k in data for k in inline_static_keys):
            self.upsert_static_data(mmsi, data, refresh_vessel=False)

        cached_static = self.static_cache.get(mmsi, {})

        raw_name = _clean_text(data.get("name")) or cached_static.get("name")
        name = raw_name or (existing.get("name") if existing else None) or f"VESSEL {mmsi}"

        raw_type = (
            data.get("ship_type")
            if data.get("ship_type") is not None
            else data.get("type")
        )
        mapped_type = map_ais_ship_type(raw_type) or cached_static.get("ship_type")
        ship_type = (
            mapped_type
            or (existing.get("ship_type") if existing else None)
            or "Vessel"
        )

        trail: list[list[float]] = (
            list(existing["trail"]) if existing and existing.get("trail") else []
        )
        point = [round(lat_f, 6), round(lon_f, 6)]
        if not trail or (
            abs(trail[-1][0] - point[0]) > 1e-5 or abs(trail[-1][1] - point[1]) > 1e-5
        ):
            trail.append(point)
            if len(trail) > MAX_TRAIL_POINTS:
                trail = trail[-MAX_TRAIL_POINTS:]

        if existing is not None:
            record = existing
            record.update(
                {
                    "name": name,
                    "lat": point[0],
                    "lon": point[1],
                    "sog": round(sog_val, 2) if sog_val is not None else 0.0,
                    "cog": round(cog_val, 1) if cog_val is not None else None,
                    "heading": round(heading_val, 1) if heading_val is not None else None,
                    "ship_type": ship_type,
                    "last_updated": iso_now,
                    "trail": trail,
                    "_ts": ts_now,
                }
            )
            if initial_anchorage_age_s > 0.0 and record.get("_anchorage_entered_ts") is None:
                record["_anchorage_entered_ts"] = ts_now - initial_anchorage_age_s
        else:
            seeded_start = ts_now - max(0.0, initial_anchorage_age_s)
            record = {
                "mmsi": mmsi,
                "name": name,
                "lat": point[0],
                "lon": point[1],
                "sog": round(sog_val, 2) if sog_val is not None else 0.0,
                "cog": round(cog_val, 1) if cog_val is not None else None,
                "heading": round(heading_val, 1) if heading_val is not None else None,
                "ship_type": ship_type,
                "last_updated": iso_now,
                "trail": trail,
                "_ts": ts_now,
                "_first_seen_ts": seeded_start,
                "_meta_version": 0,
            }
            if initial_anchorage_age_s > 0.0:
                record["_anchorage_entered_ts"] = seeded_start
            self.vessels[mmsi] = record

        if cached_static:
            self._apply_static_fields_to_record(record, cached_static)

        record["course"] = effective_heading(record)
        self.vessel_meta[mmsi] = (name, ship_type)
        if evaluate_logistics:
            t0 = time.perf_counter()
            evaluate_vessel_logistics(
                record,
                now_ts=ts_now,
                mock_mode=MOCK_MODE,
                emit_event=self.emit_event if emit_events else None,
                ports_vic_entry=self.ports_vic.lookup(record.get("name")),
            )
            if not MOCK_MODE:
                self.profiler.record_stage(
                    "geofence_eta_ms", (time.perf_counter() - t0) * 1000.0
                )
        return True

    def _apply_static_fields_to_record(
        self,
        record: dict[str, Any],
        static_fields: dict[str, Any],
    ) -> bool:
        """Apply cached static attributes onto ``record``; return True if anything changed."""
        changed = False
        for key in ("imo", "callsign", "dest", "draught", "length", "beam", "ais_eta"):
            val = static_fields.get(key)
            if val is not None and record.get(key) != val:
                record[key] = val
                changed = True

        if static_fields.get("_ais_eta_ts") is not None:
            if record.get("_ais_eta_ts") != static_fields["_ais_eta_ts"]:
                record["_ais_eta_ts"] = static_fields["_ais_eta_ts"]
                changed = True

        if static_fields.get("name") and record.get("name") != static_fields["name"]:
            record["name"] = static_fields["name"]
            changed = True

        if static_fields.get("ship_type") and record.get("ship_type") != static_fields["ship_type"]:
            record["ship_type"] = static_fields["ship_type"]
            changed = True

        return changed

    def upsert_static_data(
        self,
        raw_mmsi: Any,
        static_data: dict[str, Any],
        refresh_vessel: bool = True,
    ) -> bool:
        """Normalize and store Pelyr AIS static vessel data keyed by MMSI."""
        if raw_mmsi is None or not isinstance(static_data, dict):
            return False
        mmsi = str(raw_mmsi).strip()
        if not mmsi:
            return False

        cached = self.static_cache.setdefault(mmsi, {})

        name = _clean_text(static_data.get("name"))
        if name:
            cached["name"] = name

        raw_type = (
            static_data.get("type")
            if static_data.get("type") is not None
            else static_data.get("ship_type")
        )
        ship_type = map_ais_ship_type(raw_type)
        if ship_type:
            cached["ship_type"] = ship_type

        imo_val = _parse_float(static_data.get("imo"))
        if imo_val is not None and imo_val > 0:
            cached["imo"] = int(imo_val)

        callsign = _clean_text(static_data.get("callsign"))
        if callsign:
            cached["callsign"] = callsign

        dest = _clean_text(static_data.get("dest"))
        if dest:
            cached["dest"] = dest

        draught = _parse_float(static_data.get("draught"))
        if draught is not None and draught > 0.0:
            cached["draught"] = round(draught, 1)

        eta_raw = _clean_text(static_data.get("eta"))
        if eta_raw:
            eta_ts = parse_ais_static_eta(eta_raw)
            cached["ais_eta"] = eta_raw
            if eta_ts is not None:
                cached["_ais_eta_ts"] = eta_ts

        length = _parse_float(static_data.get("length"))
        if length is None or length <= 0:
            dim_a = _parse_float(static_data.get("dim_a"))
            dim_b = _parse_float(static_data.get("dim_b"))
            if dim_a is not None and dim_b is not None and (dim_a + dim_b) > 0:
                length = dim_a + dim_b
        if length is not None and length > 0:
            cached["length"] = round(length, 1)

        beam = _parse_float(static_data.get("beam"))
        if beam is None or beam <= 0:
            dim_c = _parse_float(static_data.get("dim_c"))
            dim_d = _parse_float(static_data.get("dim_d"))
            if dim_c is not None and dim_d is not None and (dim_c + dim_d) > 0:
                beam = dim_c + dim_d
        if beam is not None and beam > 0:
            cached["beam"] = round(beam, 1)

        if refresh_vessel and mmsi in self.vessels:
            record = self.vessels[mmsi]
            if self._apply_static_fields_to_record(record, cached):
                record["_meta_version"] = int(record.get("_meta_version") or 0) + 1
            self.vessel_meta[mmsi] = (
                record.get("name") or f"VESSEL {mmsi}",
                record.get("ship_type") or "Vessel",
            )
            evaluate_vessel_logistics(
                record,
                now_ts=time.time(),
                mock_mode=MOCK_MODE,
                emit_event=self.emit_event,
                ports_vic_entry=self.ports_vic.lookup(record.get("name")),
            )

        return True

    def refresh_logistics(self, now_ts: float | None = None) -> float:
        """Advance live dwell timers, ETA exceptions, and return elapsed ms."""
        t0 = time.perf_counter()
        ts = now_ts if now_ts is not None else time.time()
        ports_vic_lookup = self.ports_vic.lookup
        for vessel in list(self.vessels.values()):
            evaluate_vessel_logistics(
                vessel,
                now_ts=ts,
                mock_mode=MOCK_MODE,
                emit_event=self.emit_event,
                ports_vic_entry=ports_vic_lookup(vessel.get("name")),
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.profiler.record_stage("geofence_eta_ms", elapsed_ms)
        return elapsed_ms

    def prune_stale_vessels(self) -> int:
        """Remove vessels that have not reported in the last 15 minutes."""
        cutoff = time.time() - STALE_VESSEL_SECONDS
        stale_keys = [
            mmsi for mmsi, vessel in self.vessels.items() if vessel["_ts"] < cutoff
        ]
        for mmsi in stale_keys:
            self.vessels.pop(mmsi, None)
        return len(stale_keys)

    def active_attributions(self) -> list[str]:
        """Return deduplicated attribution strings for active sources."""
        if MOCK_MODE:
            return [MOCK_ATTRIBUTION]
        seen: list[str] = []
        for lic_id in sorted(self.active_licenses):
            text = self.attribution_by_id.get(lic_id)
            if text and text not in seen:
                seen.append(text)
        if not seen and self.attribution_by_id:
            for text in self.attribution_by_id.values():
                if text and text not in seen:
                    seen.append(text)
        return seen

    @staticmethod
    def _delta_signature(vessel: dict[str, Any]) -> tuple[Any, ...]:
        return (
            vessel["lat"],
            vessel["lon"],
            vessel["sog"],
            vessel.get("heading"),
            vessel.get("course"),
            vessel.get("zone"),
            vessel.get("dwell_minutes"),
            vessel.get("delay_risk"),
            vessel.get("delay_minutes"),
            vessel.get("predicted_eta"),
            vessel.get("_meta_version", 0),
        )

    @staticmethod
    def _dynamic_vessel_update(vessel: dict[str, Any]) -> dict[str, Any]:
        return {
            "mmsi": vessel["mmsi"],
            "lat": vessel["lat"],
            "lon": vessel["lon"],
            "sog": vessel["sog"],
            "heading": vessel.get("heading"),
            "course": vessel.get("course"),
            "zone": vessel.get("zone"),
            "geofence_name": vessel.get("geofence_name"),
            "distance_to_berth_nm": vessel.get("distance_to_berth_nm"),
            "dwell_minutes": vessel.get("dwell_minutes"),
            "delay_risk": vessel.get("delay_risk"),
            "delay_minutes": vessel.get("delay_minutes"),
            "delay_reason": vessel.get("delay_reason"),
            "predicted_eta": vessel.get("predicted_eta"),
            "last_updated": vessel.get("last_updated"),
        }

    def build_snapshot(
        self,
        refresh_logistics: bool = False,
        sync_delta_baseline: bool = False,
    ) -> dict[str, Any]:
        """Build full JSON-serializable snapshot payload for initial /ws/ships connect."""
        if refresh_logistics:
            self.refresh_logistics()
        vessels_payload = [
            {k: v for k, v in vessel.items() if not k.startswith("_")}
            for vessel in self.vessels.values()
        ]
        if sync_delta_baseline:
            self._last_broadcast_state = {
                mmsi: self._delta_signature(v) for mmsi, v in self.vessels.items()
            }
            self._pending_ws_events.clear()

        return {
            "type": "snapshot",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "connection_status": self.connection_status,
            "status_detail": self.status_detail,
            "mock_mode": MOCK_MODE,
            "bbox": dict(self.active_bbox),
            "geofences": PORT_GEOFENCES,
            "congestion": compute_port_congestion(self.vessels),
            "vessel_count": len(vessels_payload),
            "vessels": vessels_payload,
            "cpa_alerts": self.cpa_alerts,
            "events": list(self.events),
            "attributions": self.active_attributions(),
        }

    def build_delta(self, refresh_logistics: bool = False) -> dict[str, Any]:
        """Build compact delta frame containing only changed vessels, removals, and new events."""
        if refresh_logistics:
            self.refresh_logistics()

        removed = [
            mmsi for mmsi in self._last_broadcast_state if mmsi not in self.vessels
        ]
        for mmsi in removed:
            self._last_broadcast_state.pop(mmsi, None)

        updated: list[dict[str, Any]] = []
        for mmsi, vessel in self.vessels.items():
            sig = self._delta_signature(vessel)
            prev_sig = self._last_broadcast_state.get(mmsi)
            if prev_sig is None:
                # Newly seen vessel: send full payload including trail & static manifest
                updated.append({k: v for k, v in vessel.items() if not k.startswith("_")})
                self._last_broadcast_state[mmsi] = sig
            elif prev_sig[-1] != sig[-1]:
                # Static data or Ports Victoria schedule enriched: send updated metadata (no trail)
                updated.append(
                    {
                        k: v
                        for k, v in vessel.items()
                        if not k.startswith("_") and k != "trail"
                    }
                )
                self._last_broadcast_state[mmsi] = sig
            elif prev_sig != sig:
                # Existing vessel: send only changed dynamic fields (no trail or static manifest)
                updated.append(self._dynamic_vessel_update(vessel))
                self._last_broadcast_state[mmsi] = sig

        new_events = list(reversed(self._pending_ws_events))
        self._pending_ws_events.clear()

        return {
            "type": "delta",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "connection_status": self.connection_status,
            "status_detail": self.status_detail,
            "mock_mode": MOCK_MODE,
            "bbox": dict(self.active_bbox),
            "vessel_count": len(self.vessels),
            "updated": updated,
            "removed": removed,
            "cpa_alerts": self.cpa_alerts,
            "congestion": compute_port_congestion(self.vessels),
            "new_events": new_events,
            "attributions": self.active_attributions(),
        }


state = TrackerState()


def _parse_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_angle(
    value: Any, invalid_sentinels: tuple[float, ...] = ()
) -> float | None:
    angle = _parse_float(value)
    if angle is None:
        return None
    if angle in invalid_sentinels or angle < 0.0 or angle >= 360.0:
        return None
    return angle


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


async def fetch_pelyr_rest_snapshot(bbox: dict[str, float]) -> None:
    """Fetch initial position + static vessel data from Pelyr's REST snapshot API."""
    if MOCK_MODE or not PELYR_API_KEY:
        return

    bbox_param = f"{bbox['west']},{bbox['south']},{bbox['east']},{bbox['north']}"
    headers = {"Authorization": f"Bearer {PELYR_API_KEY}"}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                PELYR_REST_VESSELS_URL,
                params={"bbox": bbox_param, "max": 500},
                headers=headers,
            )
            if resp.status_code != 200:
                logger.info(
                    "Pelyr REST snapshot returned HTTP %s (continuing with WebSocket stream).",
                    resp.status_code,
                )
                return

            payload = resp.json()
            vessels = payload.get("vessels") or []
            ingested = 0
            for item in vessels:
                if not isinstance(item, dict):
                    continue
                mmsi = item.get("mmsi")
                if mmsi is None:
                    continue

                static_obj = item.get("static")
                if isinstance(static_obj, dict):
                    state.upsert_static_data(mmsi, static_obj, refresh_vessel=False)
                    lic = static_obj.get("license")
                    if lic:
                        state.active_licenses.add(str(lic))

                pos_obj = item.get("position")
                if isinstance(pos_obj, dict):
                    pos_with_mmsi = dict(pos_obj)
                    pos_with_mmsi["mmsi"] = mmsi
                    if state.upsert_vessel(pos_with_mmsi):
                        ingested += 1
                    lic = pos_obj.get("license")
                    if lic:
                        state.active_licenses.add(str(lic))

            if ingested:
                state.profiler.record_updates(ingested)
                logger.info(
                    "Ingested %d vessels (with static metadata) from Pelyr REST snapshot.",
                    ingested,
                )
    except Exception as exc:
        logger.debug("Pelyr REST snapshot unavailable (%s); continuing with WS stream.", exc)


async def run_pelyr_stream() -> None:
    """Connect to the Pelyr AIS WebSocket stream and process frames with reconnect logic."""
    if not PELYR_API_KEY:
        state.connection_status = "reconnecting"
        state.status_detail = "Missing PELYR_API_KEY in .env"
        logger.error(
            "PELYR_API_KEY is not set. Add it to .env or run with MOCK_MODE=true."
        )
        return

    headers = {"Authorization": f"Bearer {PELYR_API_KEY}"}

    while True:
        state.connection_status = "reconnecting"
        state.status_detail = "Connecting to Pelyr AIS stream..."
        try:
            async with websockets.connect(
                PELYR_WS_URL,
                additional_headers=headers,
                ping_interval=None,
            ) as ws:
                state.pelyr_ws = ws
                try:
                    logger.info("Connected to Pelyr WebSocket stream; awaiting welcome.")

                    # Step 1: Wait for the "welcome" frame
                    welcome_received = False
                    async for raw_msg in ws:
                        frame = orjson.loads(raw_msg)
                        msg_type = frame.get("type")

                        if msg_type == "welcome":
                            sources = frame.get("sources") or []
                            state.attribution_by_id = {
                                q["id"]: q["attribution"]
                                for q in sources
                                if "id" in q and "attribution" in q
                            }
                            welcome_received = True
                            logger.info(
                                "Received welcome frame (%d sources). Subscribing to active bbox.",
                                len(state.attribution_by_id),
                            )
                            # Step 2: Immediately subscribe to active bounding box (full fields)
                            await ws.send(
                                orjson.dumps(
                                    build_subscribe_payload(state.active_bbox)
                                ).decode("utf-8")
                            )
                            asyncio.create_task(
                                fetch_pelyr_rest_snapshot(dict(state.active_bbox)),
                                name="pelyr_rest_snapshot",
                            )
                            state.connection_status = "connected"
                            state.status_detail = "Live Pelyr AIS Stream"
                            break
                        elif msg_type == "heartbeat":
                            dropped = frame.get("dropped", 0)
                            if dropped:
                                logger.warning(
                                    "Heartbeat before welcome reported %s dropped frames",
                                    dropped,
                                )

                    if not welcome_received:
                        logger.warning("Stream closed before welcome frame was received.")
                        await asyncio.sleep(2.0)
                        continue

                    # Step 3 & 4: Process position, static, and heartbeat frames
                    async for raw_msg in ws:
                        frame = orjson.loads(raw_msg)
                        msg_type = frame.get("type")

                        if msg_type == "position":
                            data = frame.get("data")
                            if isinstance(data, dict):
                                frame_static = frame.get("static")
                                if isinstance(frame_static, dict) and data.get("mmsi") is not None:
                                    state.upsert_static_data(
                                        data.get("mmsi"), frame_static, refresh_vessel=False
                                    )
                                if state.upsert_vessel(data):
                                    state.profiler.record_updates(1)
                                license_id = frame.get("license") or data.get("license")
                                if license_id:
                                    state.active_licenses.add(str(license_id))
                        elif msg_type == "static":
                            data = frame.get("data")
                            if not isinstance(data, dict):
                                data = frame.get("static") if isinstance(frame.get("static"), dict) else frame
                            raw_mmsi = data.get("mmsi") if isinstance(data, dict) else None
                            if raw_mmsi is None:
                                raw_mmsi = frame.get("mmsi")
                            if isinstance(data, dict) and raw_mmsi is not None:
                                state.upsert_static_data(raw_mmsi, data, refresh_vessel=True)
                                license_id = frame.get("license") or data.get("license")
                                if license_id:
                                    state.active_licenses.add(str(license_id))
                        elif msg_type == "heartbeat":
                            dropped = frame.get("dropped", 0)
                            if dropped:
                                logger.warning(
                                    "Pelyr heartbeat reported %s dropped frames", dropped
                                )
                finally:
                    if state.pelyr_ws is ws:
                        state.pelyr_ws = None

        except asyncio.CancelledError:
            raise
        except websockets.ConnectionClosed as exc:
            close_code = exc.rcvd.code if exc.rcvd is not None else None
            if close_code in CLEAN_EXIT_CLOSE_CODES:
                state.connection_status = "reconnecting"
                state.status_detail = f"Stream closed cleanly (code {close_code})"
                logger.info(
                    "Pelyr stream closed with terminal code %s; exiting cleanly.",
                    close_code,
                )
                return
            if close_code == REDEPLOY_CLOSE_CODE:
                delay = random.uniform(5.0, 30.0)
                state.connection_status = "reconnecting"
                state.status_detail = f"Server redeploying (4012); retrying in {delay:.1f}s"
                logger.warning(
                    "Pelyr stream closed with 4012 (redeploy). Sleeping %.1fs before reconnect.",
                    delay,
                )
                await asyncio.sleep(delay)
                continue

            state.connection_status = "reconnecting"
            state.status_detail = f"Disconnected (code {close_code}); reconnecting..."
            logger.warning(
                "Pelyr WebSocket closed (code=%s). Reconnecting in 2.0s.", close_code
            )
            await asyncio.sleep(2.0)
        except Exception as exc:
            state.connection_status = "reconnecting"
            state.status_detail = "Stream error; reconnecting..."
            logger.warning("Pelyr stream error (%s). Reconnecting in 2.0s.", exc)
            await asyncio.sleep(2.0)


async def run_mock_stream() -> None:
    """Simulate ``MOCK_VESSELS`` moving vessels in the active bounding box."""
    state.connection_status = "connected"
    state.status_detail = f"Mock Mode ({MOCK_VESSELS} Simulated Vessels)"
    state.reseed_mock_fleet(state.active_bbox, count=MOCK_VESSELS)
    state.profiler.record_updates(len(state.vessels))

    logger.info(
        "MOCK_MODE active: initialized %d vessels (%d initial CPA alerts).",
        len(state.vessels),
        len(state.cpa_alerts),
    )

    while True:
        await asyncio.sleep(1.5)
        bbox = state.active_bbox
        now = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        processed = 0
        for vessel in list(state.mock_fleet):
            vessel.step(1.5, bbox)
            if state.upsert_vessel(
                vessel.to_position_dict(),
                evaluate_logistics=False,
                now=now,
                now_iso=now_iso,
            ):
                processed += 1
        state.profiler.record_updates(processed)
        state.refresh_logistics(now_ts=now)


async def cpa_and_prune_loop() -> None:
    """Prune stale vessels (>15 min), refresh dwell/ETA timers, and compute CPA alerts every 5s."""
    first_run = True
    while True:
        if first_run:
            first_run = False
            await asyncio.sleep(0.05)
        else:
            await asyncio.sleep(CPA_INTERVAL_SECONDS)

        pruned = state.prune_stale_vessels()
        if pruned:
            logger.info("Pruned %d stale vessels (>15m without update).", pruned)
        if not MOCK_MODE:
            state.refresh_logistics()

        cpa_snapshot = {
            mmsi: {
                "mmsi": v["mmsi"],
                "name": v.get("name"),
                "lat": v["lat"],
                "lon": v["lon"],
                "sog": v.get("sog"),
                "heading": v.get("heading"),
                "cog": v.get("cog"),
            }
            for mmsi, v in list(state.vessels.items())
        }
        t0 = time.perf_counter()
        alerts = await asyncio.to_thread(compute_cpa_alerts, cpa_snapshot, 0.5, 15.0)
        cpa_ms = (time.perf_counter() - t0) * 1000.0
        state.cpa_alerts = alerts
        state.profiler.record_stage("cpa_ms", cpa_ms)
        total_ms = (
            state.profiler.latest("geofence_eta_ms")
            + cpa_ms
            + state.profiler.latest("broadcast_ms")
        )
        state.profiler.record_stage("total_tick_ms", total_ms)


async def broadcast_tick(force_snapshot: bool = False) -> None:
    """Serialize delta (or full snapshot) once with orjson and push to /ws/ships clients."""
    t0 = time.perf_counter()
    frame = (
        state.build_snapshot(refresh_logistics=False, sync_delta_baseline=True)
        if force_snapshot
        else state.build_delta(refresh_logistics=False)
    )
    raw_bytes = orjson.dumps(frame)
    payload_text = raw_bytes.decode("utf-8")

    if state.ws_clients:
        stale_clients: list[WebSocket] = []
        for client in list(state.ws_clients):
            try:
                await client.send_text(payload_text)
            except Exception:
                stale_clients.append(client)

        for client in stale_clients:
            state.ws_clients.discard(client)

    broadcast_ms = (time.perf_counter() - t0) * 1000.0
    state.profiler.record_stage("broadcast_ms", broadcast_ms)
    state.profiler.record_payload_bytes(len(raw_bytes))


async def broadcast_loop() -> None:
    """Push delta updates to /ws/ships clients every 2s."""
    first_run = True
    while True:
        if first_run:
            first_run = False
            await asyncio.sleep(0)
            await broadcast_tick(force_snapshot=True)
        else:
            await asyncio.sleep(BROADCAST_INTERVAL_SECONDS)
            await broadcast_tick(force_snapshot=False)


async def event_persistence_loop() -> None:
    """Persist queued milestone events immediately to SQLite as they fire."""
    while True:
        if state._event_flush_signal is None:
            await asyncio.sleep(0.1)
            continue

        if not state.pending_db_events:
            state._event_flush_signal.clear()
            if not state.pending_db_events:
                await state._event_flush_signal.wait()

        batch = state.pending_db_events[:]
        state.pending_db_events.clear()
        if batch and state.db is not None:
            try:
                await asyncio.to_thread(state.db.insert_milestone_events, batch)
            except Exception as exc:
                logger.warning("Failed to persist %d milestone events: %s", len(batch), exc)


async def snapshot_persistence_loop() -> None:
    """Batch-insert active vessel positions into SQLite once every 30s (5s in MOCK_MODE)."""
    first_run = True
    while True:
        if first_run:
            first_run = False
            await asyncio.sleep(0.4 if MOCK_MODE else 5.0)
        else:
            await asyncio.sleep(SNAPSHOT_PERSIST_INTERVAL_SECONDS)

        if state.db is None or not state.vessels:
            continue

        snap_ts = round(time.time(), 3)
        vessels_copy = [dict(v) for v in list(state.vessels.values())]
        try:
            inserted = await asyncio.to_thread(
                state.db.insert_vessel_snapshots, snap_ts, vessels_copy
            )
            logger.debug("Persisted %d vessel snapshot rows at ts=%.3f", inserted, snap_ts)
        except Exception as exc:
            logger.warning("Failed to persist vessel snapshot batch: %s", exc)


async def retention_cleanup_loop() -> None:
    """Delete persisted rows older than 24 hours every 10 minutes."""
    while True:
        await asyncio.sleep(RETENTION_CLEANUP_INTERVAL_SECONDS)
        if state.db is None:
            continue
        try:
            del_events, del_snaps = await asyncio.to_thread(state.db.cleanup_old_records)
            if del_events or del_snaps:
                logger.info(
                    "SQLite retention cleanup removed %d events and %d snapshot rows (>24h).",
                    del_events,
                    del_snaps,
                )
        except Exception as exc:
            logger.warning("SQLite retention cleanup failed: %s", exc)


def _get_db() -> TrackerDB:
    """Return active TrackerDB, initializing lazily if accessed outside lifespan."""
    if state.db is None:
        db = TrackerDB()
        db.init()
        state.db = db
    return state.db


async def ports_vic_refresh_loop() -> None:
    """Fetch Ports Victoria ship movements on startup and refresh every 30 minutes."""
    while True:
        updated = await state.ports_vic.refresh()
        if updated and state.vessels:
            state.refresh_logistics()
        await asyncio.sleep(PORTS_VIC_REFRESH_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize SQLite WAL DB, hydrate events, and manage background tasks."""
    db = TrackerDB()
    db.init()
    db.cleanup_old_records()
    state.db = db
    state._event_flush_signal = asyncio.Event()

    persisted_events = db.get_recent_events(limit=MAX_MILESTONE_EVENTS)
    if persisted_events:
        state.events.clear()
        state.events.extend(persisted_events)
        logger.info("Hydrated %d milestone events from SQLite.", len(persisted_events))

    stream_coro = run_mock_stream() if MOCK_MODE else run_pelyr_stream()
    tasks = [
        asyncio.create_task(ports_vic_refresh_loop(), name="ports_vic_refresh"),
        asyncio.create_task(event_persistence_loop(), name="db_event_writer"),
        asyncio.create_task(stream_coro, name="ais_stream"),
        asyncio.create_task(cpa_and_prune_loop(), name="cpa_prune"),
        asyncio.create_task(broadcast_loop(), name="ws_broadcast"),
        asyncio.create_task(snapshot_persistence_loop(), name="db_snapshot_writer"),
        asyncio.create_task(retention_cleanup_loop(), name="db_retention"),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        if state.pending_db_events and state.db is not None:
            with suppress(Exception):
                state.db.insert_milestone_events(state.pending_db_events)
            state.pending_db_events.clear()
        db.close()
        state.db = None


app = FastAPI(
    title="Port of Melbourne (AU MEL) AIS & Logistics Exception Engine",
    version="2.0.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    """Serve the single-page radar map application."""
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/api/config")
async def client_config() -> dict[str, Any]:
    """Return optional basemap configuration and port geofences for the frontend."""
    return {
        "carto_api_key": CARTO_API_KEY,
        "geofences": PORT_GEOFENCES,
        "default_bbox": DEFAULT_BBOX,
    }


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Return service health and current telemetry summary."""
    return {
        "ok": True,
        "mock_mode": MOCK_MODE,
        "mock_vessels": MOCK_VESSELS if MOCK_MODE else None,
        "connection_status": state.connection_status,
        "status_detail": state.status_detail,
        "bbox": dict(state.active_bbox),
        "congestion": compute_port_congestion(state.vessels),
        "ports_vic_entries": len(state.ports_vic.schedules),
        "vessels": len(state.vessels),
        "cpa_alerts": len(state.cpa_alerts),
        "events": len(state.events),
    }


@app.get("/api/metrics")
async def get_metrics() -> dict[str, Any]:
    """Return rolling hot-path latency percentiles, payload size, and update throughput."""
    return state.profiler.snapshot(vessel_count=len(state.vessels))


@app.get("/api/history/range")
async def history_range() -> dict[str, Any]:
    """Return min/max persisted snapshot timestamps and snapshot count."""
    db = _get_db()
    return await asyncio.to_thread(db.get_history_range)


@app.get("/api/history/snapshot")
async def history_snapshot(ts: float | None = None) -> dict[str, Any]:
    """Return all vessels and reconstructed port congestion at the snapshot nearest ``ts``."""
    db = _get_db()
    result = await asyncio.to_thread(db.get_nearest_snapshot, ts)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail="No historical vessel snapshots recorded yet.",
        )

    snap_ts = float(result["ts"])
    meta_copy = dict(state.vessel_meta)
    vessels = [
        reconstruct_historical_vessel(
            row=row,
            snapshot_ts=snap_ts,
            mock_mode=MOCK_MODE,
            metadata_lookup=meta_copy,
        )
        for row in result["rows"]
    ]
    return {
        "ts": snap_ts,
        "requested_ts": ts if ts is not None else snap_ts,
        "vessel_count": len(vessels),
        "congestion": compute_port_congestion(vessels),
        "vessels": vessels,
    }


@app.get("/api/events")
async def list_events(limit: int = 50) -> dict[str, Any]:
    """Return recent persisted milestone events from SQLite."""
    db = _get_db()
    capped = max(1, min(limit, 200))
    events = await asyncio.to_thread(db.get_recent_events, capped)
    return {
        "count": len(events),
        "events": events,
    }


@app.post("/api/bbox")
async def update_bbox(req: BBoxRequest) -> dict[str, Any]:
    """Validate and apply a new AIS subscription bounding box at runtime."""
    coords = (req.west, req.south, req.east, req.north)
    if not all(math.isfinite(val) for val in coords):
        raise HTTPException(status_code=400, detail="Bounding box coordinates must be finite numbers.")

    if not (-90.0 <= req.south < req.north <= 90.0):
        raise HTTPException(
            status_code=400,
            detail="Latitude bounds must satisfy -90 <= south < north <= 90.",
        )

    if not (-180.0 <= req.west < req.east <= 180.0):
        raise HTTPException(
            status_code=400,
            detail="Longitude bounds must satisfy -180 <= west < east <= 180.",
        )

    new_bbox = {
        "west": round(req.west, 5),
        "south": round(req.south, 5),
        "east": round(req.east, 5),
        "north": round(req.north, 5),
    }

    area_km2 = compute_bbox_area_km2(new_bbox)
    if area_km2 > MAX_BBOX_AREA_KM2:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Region area ({area_km2:,.0f} km²) exceeds safe limit under Pelyr's "
                "3,500,000 km² cap. Zoom in closer."
            ),
        )

    state.active_bbox = new_bbox
    state.vessels.clear()
    state.cpa_alerts.clear()
    state.events.clear()
    state._last_broadcast_state.clear()
    state._pending_ws_events.clear()
    state.active_licenses.clear()

    if MOCK_MODE:
        state.reseed_mock_fleet(new_bbox, count=MOCK_VESSELS)
        logger.info("MOCK_MODE re-seeded %d vessels in new bbox: %s", MOCK_VESSELS, new_bbox)
    elif state.pelyr_ws is not None:
        try:
            await state.pelyr_ws.send(
                orjson.dumps(build_subscribe_payload(new_bbox)).decode("utf-8")
            )
            logger.info("Sent updated Pelyr subscribe frame (id=%s): %s", SUBSCRIPTION_ID, new_bbox)
            asyncio.create_task(
                fetch_pelyr_rest_snapshot(dict(new_bbox)),
                name="pelyr_rest_snapshot_bbox",
            )
        except Exception as exc:
            logger.warning("Failed to send live bbox update on Pelyr WS (%s); will apply on reconnect.", exc)

    await broadcast_tick(force_snapshot=True)

    return {
        "ok": True,
        "bbox": new_bbox,
        "area_km2": round(area_km2, 1),
        "vessel_count": len(state.vessels),
    }


@app.websocket("/ws/ships")
async def ships_websocket(websocket: WebSocket) -> None:
    """Stream initial full snapshot then periodic delta updates to connected browsers."""
    await websocket.accept()
    state.ws_clients.add(websocket)
    try:
        initial_payload = orjson.dumps(state.build_snapshot()).decode("utf-8")
        await websocket.send_text(initial_payload)
        while True:
            # Keep socket open and detect client disconnect cleanly
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        state.ws_clients.discard(websocket)

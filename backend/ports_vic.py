"""Ports Victoria live ship movements scraper and schedule cache."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger("ais_tracker.ports_vic")

PORTS_VIC_URLS: tuple[str, ...] = (
    "https://ports.vic.gov.au/marine-operations/ship-movements/",
    "https://ports.vic.gov.au/operations/ship-movements/",
)
MELBOURNE_TZ = ZoneInfo("Australia/Melbourne")
FAWKNER_BEACON_TO_BERTH_SECONDS = 3600.0  # ~1 hour transit from Fawkner Beacon to berth

_TRAILING_TAG_RE = re.compile(r"(?:\s*\([A-Z0-9/\-]{1,6}\))+\s*$")
_MULTI_SPACE_RE = re.compile(r"\s+")

_TIME_FORMATS: tuple[str, ...] = (
    "%b %d %Y %I:%M%p",
    "%b %d %Y %I:%M %p",
    "%d %b %Y %I:%M%p",
    "%d %b %Y %I:%M %p",
    "%d %b %Y %H:%M",
    "%b %d %Y %H:%M",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %I:%M%p",
    "%d/%m/%Y %I:%M %p",
    "%Y-%m-%d %H:%M",
)


def normalize_ship_name(raw_name: str | None) -> str:
    """Normalize a vessel name for matching across AIS and Ports Victoria schedules.

    Uppercases, collapses whitespace, and strips trailing status/flag tags such
    as ``(T)``, ``(SC)``, or ``(P)``.
    """
    if not raw_name:
        return ""
    cleaned = _MULTI_SPACE_RE.sub(" ", str(raw_name).strip().upper())
    cleaned = _TRAILING_TAG_RE.sub("", cleaned).strip()
    return cleaned


def parse_ports_vic_datetime(
    raw_value: str | None,
    add_fawkner_offset: bool = False,
) -> float | None:
    """Parse a Melbourne local timestamp string into a UTC Unix epoch float."""
    if not raw_value:
        return None
    text = _MULTI_SPACE_RE.sub(" ", str(raw_value).strip())
    # Normalize lowercase am/pm and strip stray commas
    text = text.replace(",", "").strip()
    if not text:
        return None

    # Normalize am/pm casing for strptime %p
    text_norm = re.sub(
        r"(\d{1,2}:\d{2})\s*([ap]m)\b",
        lambda m: f"{m.group(1)}{m.group(2).upper()}",
        text,
        flags=re.IGNORECASE,
    )

    for fmt in _TIME_FORMATS:
        try:
            naive = datetime.strptime(text_norm, fmt)
            local_dt = naive.replace(tzinfo=MELBOURNE_TZ)
            if add_fawkner_offset:
                local_dt = local_dt + timedelta(seconds=FAWKNER_BEACON_TO_BERTH_SECONDS)
            return local_dt.timestamp()
        except ValueError:
            continue
    return None


def _identify_table_kind(table_tag: Any) -> str:
    """Classify a Ports Victoria HTML table as expected_arrival, actual_arrival, or other."""
    hints: list[str] = []
    caption = table_tag.find("caption")
    if caption:
        hints.append(caption.get_text(" ", strip=True))
    prev_heading = table_tag.find_previous(["h1", "h2", "h3", "h4", "h5", "strong"])
    if prev_heading:
        hints.append(prev_heading.get_text(" ", strip=True))

    combined = " ".join(hints).lower()
    if "departure" in combined or "expected departure" in combined:
        return "departure"
    if "actual arrival" in combined or "arrived" in combined:
        return "actual_arrival"
    if "expected arrival" in combined or "arrivals" in combined:
        return "expected_arrival"
    return "expected_arrival"


def _map_header_indices(headers: list[str]) -> dict[str, int]:
    """Map column header strings to field keys."""
    mapping: dict[str, int] = {}
    for idx, raw in enumerate(headers):
        col = raw.strip().lower()
        if ("ship" in col or "vessel" in col) and "agent" not in col:
            mapping.setdefault("ship", idx)
        elif "date" in col or "time" in col or "eta" in col or "arrival" in col:
            mapping.setdefault("time", idx)
        elif "from" in col or "origin" in col or "last" in col:
            mapping.setdefault("origin", idx)
        elif "to" in col or "berth" in col or "dest" in col:
            mapping.setdefault("berth", idx)
        elif "agent" in col:
            mapping.setdefault("agent", idx)
    return mapping


def parse_ports_vic_html(html: str) -> dict[str, dict[str, Any]]:
    """Parse Expected & Actual Arrivals tables into a dict keyed by normalized ship name."""
    soup = BeautifulSoup(html, "html.parser")
    entries: dict[str, dict[str, Any]] = {}

    for table in soup.find_all("table"):
        kind = _identify_table_kind(table)
        if kind == "departure":
            continue

        rows = table.find_all("tr")
        if not rows:
            continue

        header_cells = rows[0].find_all(["th", "td"])
        headers = [c.get_text(" ", strip=True) for c in header_cells]
        col_map = _map_header_indices(headers)

        has_header_row = bool(rows[0].find("th")) or ("ship" in col_map)
        data_rows = rows[1:] if has_header_row else rows

        if "ship" not in col_map:
            # Default 5-column layout: Ship | Date & Time | From | To | Agent
            col_map = {"ship": 0, "time": 1, "origin": 2, "berth": 3, "agent": 4}

        is_expected = kind == "expected_arrival"
        for tr in data_rows:
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) < 2:
                continue

            ship_idx = col_map.get("ship", 0)
            if ship_idx >= len(cells):
                continue
            raw_ship = cells[ship_idx]
            norm_name = normalize_ship_name(raw_ship)
            if not norm_name:
                continue

            time_idx = col_map.get("time", 1)
            raw_time = cells[time_idx] if time_idx < len(cells) else ""
            origin_idx = col_map.get("origin", 2)
            origin_port = cells[origin_idx].strip() if origin_idx < len(cells) else ""
            berth_idx = col_map.get("berth", 3)
            target_berth = cells[berth_idx].strip() if berth_idx < len(cells) else ""
            agent_idx = col_map.get("agent", 4)
            shipping_agent = cells[agent_idx].strip() if agent_idx < len(cells) else ""

            scheduled_ts = parse_ports_vic_datetime(
                raw_time, add_fawkner_offset=is_expected
            )
            fawkner_ts = (
                parse_ports_vic_datetime(raw_time, add_fawkner_offset=False)
                if is_expected
                else None
            )

            record = {
                "ship_name": raw_ship.strip(),
                "normalized_name": norm_name,
                "movement_type": kind,
                "scheduled_time_raw": raw_time,
                "scheduled_eta_ts": scheduled_ts,
                "scheduled_eta": (
                    datetime.fromtimestamp(scheduled_ts, tz=timezone.utc).isoformat()
                    if scheduled_ts is not None
                    else None
                ),
                "fawkner_beacon_eta": (
                    datetime.fromtimestamp(fawkner_ts, tz=timezone.utc).isoformat()
                    if fawkner_ts is not None
                    else None
                ),
                "origin_port": origin_port or None,
                "target_berth": target_berth or None,
                "shipping_agent": shipping_agent or None,
            }

            # Prefer expected_arrival with a valid berth/ETA over an older actual_arrival
            existing = entries.get(norm_name)
            if existing is None or (
                existing["movement_type"] != "expected_arrival"
                and kind == "expected_arrival"
            ):
                entries[norm_name] = record

    return entries


class PortsVictoriaSchedule:
    """Thread-safe / async-friendly cache of Ports Victoria ship movement schedules."""

    def __init__(self) -> None:
        self.schedules: dict[str, dict[str, Any]] = {}
        self.last_updated_ts: float | None = None
        self.last_error: str | None = None

    def lookup(self, ship_name: str | None) -> dict[str, Any] | None:
        """Look up a vessel's Ports Victoria schedule by normalized ship name."""
        norm = normalize_ship_name(ship_name)
        if not norm:
            return None
        return self.schedules.get(norm)

    async def refresh(self) -> bool:
        """Fetch and parse Ports Victoria ship movements, keeping cached data on failure."""
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; PortMelbourneAISBot/1.0; +https://ports.vic.gov.au)"
            ),
            "Accept": "text/html,application/xhtml+xml",
        }
        last_exc: Exception | None = None

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=6.0),
            follow_redirects=True,
            headers=headers,
        ) as client:
            for url in PORTS_VIC_URLS:
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        last_exc = RuntimeError(f"HTTP {resp.status_code} from {url}")
                        continue
                    parsed = parse_ports_vic_html(resp.text)
                    if parsed:
                        self.schedules = parsed
                        self.last_updated_ts = time.time()
                        self.last_error = None
                        logger.info(
                            "Loaded %d vessel schedules from Ports Victoria (%s).",
                            len(parsed),
                            url,
                        )
                        return True
                    last_exc = RuntimeError(f"No movement rows found at {url}")
                except Exception as exc:
                    last_exc = exc

        if last_exc is not None:
            self.last_error = str(last_exc)
            logger.warning(
                "Ports Victoria schedule refresh failed (%s); retaining %d cached entries.",
                last_exc,
                len(self.schedules),
            )
        return False

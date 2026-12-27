# Port of Melbourne (AU MEL) AIS & Logistics Exception Engine

A live, dark-mode maritime radar and supply-chain exception dashboard centered on **Port Phillip Bay / Port of Melbourne (`AU MEL`)**. Built with **FastAPI** and **WebSockets** on the backend, and a zero-build-step **Leaflet.js** radar interface on the frontend (using keyless **Esri World Dark Gray** tiles by default, or **CartoDB Dark Matter** if `CARTO_API_KEY` is provided).

## Features

- **Port of Melbourne Geofences (`backend/logistics.py`):** Ray-casting point-in-polygon detection for the **Outer Anchorage Zone** (Waiting Area), **Webb Dock Terminal** (Berth Zone), and **Swanson & Appleton Docks** (Berth Zone), rendered as labeled semi-transparent overlays on the map.
- **Dwell-Time & Port Congestion Index:** Tracks live `anchorage_entered_at` and `dwell_minutes` when vessels sit inside the Outer Anchorage below `1.5` knots, computing live `anchored_count`, `berthed_count`, `avg_dwell_minutes`, and `congestion_level` (`LOW` / `MODERATE` / `HIGH`).
- **Bill of Lading & Dynamic ETA Exception Engine:** Enriches live AIS vessels with real **Ports Victoria** Expected & Actual Arrival schedules (`ports.vic.gov.au`, adjusted +1h from Fawkner Beacon to berth) and Pelyr AIS `static` data (`imo`, `callsign`, `length × beam`, `draught`, `eta`), falling back to deterministic `MEL-BOL-*` manifests when unavailable. Flags `delay_risk` exceptions when anchorage dwell exceeds `15 min` (`1 min` in `MOCK_MODE`) or ETA slips more than `30 min`.
- **Live EDI / Webhook Event Stream:** Emits structured JSON milestone events (`VESSEL_ENTERED_ANCHORAGE`, `DWELL_THRESHOLD_EXCEEDED`, `ETA_SLIP_DETECTED`, `VESSEL_BERTHED`) into a 50-event ring buffer pushed over `/ws/ships` and displayed in a collapsible bottom drawer.
- **Live Pelyr AIS Stream & Dynamic Region Switching:** Connects to `wss://stream.pelyr.com/v1/stream` (`fields: "full"`) plus initial `api.pelyr.com/v1/vessels` REST snapshots, supports live region switching via `POST /api/bbox` (preset ocean regions + **"Track This Area"** viewport control with area-cap protection), H3 Resolution 6 spatially-bucketed 2D CPA/TCPA proximity alerts (`<= 0.5 NM` within `15 min`), and 15-minute stale vessel pruning.
- **Delta WebSocket Broadcasting (`orjson`):** Sends a full initial `snapshot` on `/ws/ships` connect followed by compact `delta` frames serialized once per tick with `orjson` (omitting unchanged vessels, trails, and static manifest fields).
- **Offline Mock Mode & Stress-Test Scaling (`MOCK_MODE=true`, `MOCK_VESSELS`):** Simulates configurable vessel counts (default `25`, up to `5000+`) in Port Phillip Bay across shipping channels, anchorage dwell/exception scenarios, and berth terminals.
- **Hot-Path Latency Profiler (`backend/metrics.py` & `GET /api/metrics`):** Tracks rolling 200-sample `p50`/`p95`/`p99` latencies for `cpa_ms`, `geofence_eta_ms`, `broadcast_ms`, and `total_tick_ms`, along with `updates_per_sec` and average `payload_kb`.
- **SQLite WAL Persistence & Live/Replay Time Scrubber (`backend/db.py`):** Persists milestone events immediately and vessel position snapshots every `30s` (`5s` in `MOCK_MODE`) to `data/tracker.db` in WAL mode with 24-hour automatic retention, hydrating the event drawer on restart and powering historical replay via `/api/history/range`, `/api/history/snapshot`, `/api/events`, and the bottom **LIVE / REPLAY** time scrubber.

## Project Structure

```text
boat-tracker/
├── backend/
│   ├── __init__.py
│   ├── cpa.py          # H3 Res-6 spatially bucketed 2D CPA / TCPA proximity math
│   ├── db.py           # SQLite (WAL) persistence for events & vessel snapshots
│   ├── logistics.py    # Geofences, ray-casting, dwell, BOL manifest, ETA & events
│   ├── main.py         # FastAPI app, Pelyr AIS client, /api/*, /ws/ships
│   ├── metrics.py      # Rolling p50/p95/p99 hot-path latency profiler
│   ├── mock_ais.py     # Configurable AU MEL & multi-region simulator (MOCK_MODE=true)
│   └── ports_vic.py    # Live Ports Victoria ship movements scraper & schedule cache
├── frontend/
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── scripts/
│   └── benchmark.py    # Headless CLI benchmark across 100, 1000, and 5000 vessels
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## Setup

1. **Create and activate a Python 3.11+ virtual environment:**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies:**

   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**

   ```bash
   cp .env.example .env
   ```

   Edit `.env` and add your Pelyr API key:

   ```env
   PELYR_API_KEY=your_actual_pelyr_api_key
   MOCK_MODE=false
   ```

## Running the App

### Live AIS Mode (with `PELYR_API_KEY` in `.env`)

```bash
uvicorn backend.main:app --reload
```

### Mock Mode & Stress Testing

```bash
MOCK_MODE=true uvicorn backend.main:app --reload
```

Stress-test with 5,000 simulated vessels and inspect live profiler metrics at `/api/metrics`:

```bash
MOCK_MODE=true MOCK_VESSELS=5000 uvicorn backend.main:app --reload
curl http://127.0.0.1:8000/api/metrics
```

### Headless Benchmark (`scripts/benchmark.py`)

Run 20 core ticks across `100`, `1000`, and `5000` vessels and print a Markdown table:

```bash
python scripts/benchmark.py
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

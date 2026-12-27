# Port of Melbourne (AU MEL) AIS & Logistics Exception Engine

A live, dark-mode maritime radar and supply-chain exception dashboard centered on **Port Phillip Bay / Port of Melbourne (`AU MEL`)**. Built with **FastAPI** and **WebSockets** on the backend, and a zero-build-step **Leaflet.js** radar interface on the frontend (using keyless **Esri World Dark Gray** tiles by default, or **CartoDB Dark Matter** if `CARTO_API_KEY` is provided).

## Features

- **Port of Melbourne Geofences (`backend/logistics.py`):** Ray-casting point-in-polygon detection for the **Outer Anchorage Zone** (Waiting Area), **Webb Dock Terminal** (Berth Zone), and **Swanson & Appleton Docks** (Berth Zone), rendered as labeled semi-transparent overlays on the map.
- **Dwell-Time & Port Congestion Index:** Tracks live `anchorage_entered_at` and `dwell_minutes` when vessels sit inside the Outer Anchorage below `1.5` knots, computing live `anchored_count`, `berthed_count`, `avg_dwell_minutes`, and `congestion_level` (`LOW` / `MODERATE` / `HIGH`).
- **Bill of Lading & Dynamic ETA Exception Engine:** Deterministically binds a mock Bill of Lading (`MEL-BOL-*`), cargo manifest, `target_berth`, and `scheduled_eta` per MMSI, calculates Haversine distance and `predicted_eta`, and flags `delay_risk` exceptions when anchorage dwell exceeds `15 min` (`1 min` in `MOCK_MODE`) or ETA slips more than `30 min`.
- **Live EDI / Webhook Event Stream:** Emits structured JSON milestone events (`VESSEL_ENTERED_ANCHORAGE`, `DWELL_THRESHOLD_EXCEEDED`, `ETA_SLIP_DETECTED`, `VESSEL_BERTHED`) into a 50-event ring buffer pushed over `/ws/ships` and displayed in a collapsible bottom drawer.
- **Live Pelyr AIS Stream & Dynamic Region Switching:** Connects to `wss://stream.pelyr.com/v1/stream`, supports live region switching via `POST /api/bbox` (preset ocean regions + **"Track This Area"** viewport control with area-cap protection), 2D CPA/TCPA proximity alerts (`<= 0.5 NM` within `15 min`), and 15-minute stale vessel pruning.
- **Offline Mock Mode (`MOCK_MODE=true`):** Simulates 25 vessels in Port Phillip Bay across shipping channels, anchorage dwell/exception scenarios, and berth terminals.

## Project Structure

```text
boat-tracker/
├── backend/
│   ├── __init__.py
│   ├── cpa.py          # 2D CPA / TCPA proximity math
│   ├── logistics.py    # Geofences, ray-casting, dwell, BOL manifest, ETA & events
│   ├── main.py         # FastAPI app, Pelyr AIS client, /api/bbox, /ws/ships
│   └── mock_ais.py     # 25-vessel AU MEL & multi-region simulator (MOCK_MODE=true)
├── frontend/
│   ├── index.html
│   ├── styles.css
│   └── app.js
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

### Mock Mode (test UI with 25 simulated AU MEL vessels)

```bash
MOCK_MODE=true uvicorn backend.main:app --reload
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

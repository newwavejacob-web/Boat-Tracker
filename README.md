# Gulf of Mexico Live AIS Ship Tracker

A lightweight, dark-mode maritime radar web application tracking live vessel traffic across the Northern Gulf of Mexico (`28.0°N–30.0°N`, `95.5°W–89.0°W`). Built with **FastAPI** and **WebSockets** on the backend, and a zero-build-step **Leaflet.js** dark-radar interface on the frontend (uses keyless **Esri World Dark Gray** tiles by default, or **CartoDB Dark Matter** if `CARTO_API_KEY` is provided).

## Features

- **Live Pelyr AIS Stream Integration:** Connects to `wss://stream.pelyr.com/v1/stream`, parses source attributions from the `welcome` frame, subscribes to the Northern Gulf of Mexico bounding box, tracks license attributions, monitors `heartbeat` dropped-frame counts, and handles Pelyr close codes (`4002`, `4010`, `4011` clean exit; `4012` jittered redeploy backoff; `2.0s` standard reconnect).
- **2D CPA / TCPA Proximity Engine:** Runs every 5 seconds to compute Closest Point of Approach (`CPA`) and Time to CPA (`TCPA`) for nearby moving vessels using 2D velocity vectors, flagging pairs projected to pass within `0.5 NM` in the next `15 minutes`.
- **Automatic Stale Pruning:** Evicts vessels that have not reported a position update within 15 minutes and retains a 15-point breadcrumb trail per MMSI.
- **Dark Radar UI:** Smooth in-place MMSI marker updates with directional SVG vessel icons rotated by heading, pulsing amber/red proximity alert rings, toggleable CPA projection lines, an interactive telemetry side panel with breadcrumb trails, and a live HUD.
- **Offline Mock Mode (`MOCK_MODE=true`):** Simulates 25 moving vessels in the Gulf (including converging CPA scenarios) for testing without an API key.

## Project Structure

```text
boat-tracker/
├── backend/
│   ├── __init__.py
│   ├── cpa.py          # 2D CPA / TCPA proximity math
│   ├── main.py         # FastAPI app, Pelyr AIS client, /ws/ships endpoint
│   └── mock_ais.py     # 25-vessel Gulf of Mexico simulator (MOCK_MODE=true)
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

### Mock Mode (test UI with 25 simulated Gulf vessels)

```bash
MOCK_MODE=true uvicorn backend.main:app --reload
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

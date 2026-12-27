(() => {
  "use strict";

  // Preset ocean regions (Port of Melbourne AU MEL default)
  const PRESET_REGIONS = {
    "port-phillip": {
      label: "Port of Melbourne (AU MEL)",
      bbox: { west: 144.3, south: -38.4, east: 145.1, north: -37.8 },
      center: [-37.9, 144.89],
      zoom: 11,
    },
    gulf: {
      label: "Gulf of Mexico",
      bbox: { west: -95.5, south: 28.0, east: -89.0, north: 30.0 },
      center: [29.1, -93.5],
      zoom: 7,
    },
    "english-channel": {
      label: "English Channel",
      bbox: { west: -5.2, south: 49.0, east: 2.2, north: 51.3 },
    },
    "singapore-strait": {
      label: "Singapore Strait",
      bbox: { west: 103.5, south: 1.05, east: 104.35, north: 1.45 },
    },
  };

  const MAX_TRACK_AREA_KM2 = 3_200_000;
  const MIN_TRACK_ZOOM = 6;

  // Center on Port of Melbourne (AU MEL) terminals & anchorage
  const MAP_CENTER = [-37.9, 144.89];
  const MAP_ZOOM = 11;

  const map = L.map("map", {
    center: MAP_CENTER,
    zoom: MAP_ZOOM,
    zoomControl: false,
    preferCanvas: true,
  });

  L.control.zoom({ position: "bottomright" }).addTo(map);

  const tileAttributionEl = document.getElementById("tile-attribution");

  function attachKeylessDarkBasemap() {
    L.tileLayer(
      "https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
      { maxZoom: 16 }
    ).addTo(map);
    L.tileLayer(
      "https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}",
      { maxZoom: 16 }
    ).addTo(map);
    if (tileAttributionEl) {
      tileAttributionEl.innerHTML = "Tiles: &copy; Esri World Dark Gray";
    }
  }

  // Layer groups
  const geofenceLayerGroup = L.layerGroup().addTo(map);
  const cpaLayerGroup = L.layerGroup().addTo(map);
  const trailLayerGroup = L.layerGroup().addTo(map);
  let geofencesRendered = false;

  function renderGeofences(geofences) {
    if (geofencesRendered || !Array.isArray(geofences) || geofences.length === 0) {
      return;
    }
    geofenceLayerGroup.clearLayers();

    for (const fence of geofences) {
      const isAnchorage = fence.style === "amber-dashed" || fence.zone === "ANCHORAGE";
      const color = isAnchorage ? "#f59e0b" : "#10b981";
      const polygon = L.polygon(fence.polygon, {
        color,
        weight: 1.6,
        opacity: 0.85,
        dashArray: isAnchorage ? "6 5" : null,
        fillColor: color,
        fillOpacity: isAnchorage ? 0.08 : 0.12,
        interactive: false,
      }).addTo(geofenceLayerGroup);

      const center = polygon.getBounds().getCenter();
      const labelText = fence.subtitle
        ? `${fence.name} · ${fence.subtitle}`
        : fence.name;

      L.tooltip({
        permanent: true,
        direction: "center",
        interactive: false,
        className: `geofence-label ${isAnchorage ? "geofence-anchorage" : "geofence-berth"}`,
      })
        .setLatLng(center)
        .setContent(labelText)
        .addTo(geofenceLayerGroup);
    }

    geofencesRendered = true;
  }

  async function initBasemapAndConfig() {
    try {
      const resp = await fetch("/api/config");
      if (resp.ok) {
        const cfg = await resp.json();
        if (Array.isArray(cfg.geofences)) {
          renderGeofences(cfg.geofences);
        }
        if (cfg.carto_api_key) {
          L.tileLayer(
            `https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png?key=${encodeURIComponent(cfg.carto_api_key)}`,
            { subdomains: "abcd", maxZoom: 19 }
          ).addTo(map);
          if (tileAttributionEl) {
            tileAttributionEl.innerHTML =
              "Tiles: &copy; OpenStreetMap &copy; CARTO Dark Matter";
          }
          return;
        }
      }
    } catch (err) {
      console.warn("Falling back to keyless Esri Dark Gray basemap:", err);
    }
    attachKeylessDarkBasemap();
  }

  initBasemapAndConfig();

  // Dashed cyan indicator showing the currently tracked AIS bounding box
  const activeBoundsRect = L.rectangle(
    [
      [-38.4, 144.3],
      [-37.8, 145.1],
    ],
    {
      color: "#22d3ee",
      weight: 1.25,
      opacity: 0.35,
      dashArray: "6 6",
      fill: false,
      interactive: false,
    }
  ).addTo(map);

  // DOM references — HUD
  const regionSubtitleEl = document.getElementById("region-subtitle");
  const regionPresetEl = document.getElementById("region-preset");
  const trackAreaWrap = document.getElementById("track-area-wrap");
  const trackAreaBtn = document.getElementById("track-area-btn");
  const trackAreaLabel = document.getElementById("track-area-label");
  const connectionPill = document.getElementById("connection-pill");
  const connectionText = document.getElementById("connection-text");
  const congestionPillEl = document.getElementById("congestion-pill");
  const anchoredCountEl = document.getElementById("anchored-count");
  const berthedCountEl = document.getElementById("berthed-count");
  const avgDwellEl = document.getElementById("avg-dwell");
  const exceptionCountEl = document.getElementById("exception-count");
  const statusDetailEl = document.getElementById("status-detail");
  const modeBadgeEl = document.getElementById("mode-badge");
  const vesselCountEl = document.getElementById("vessel-count");
  const alertCountEl = document.getElementById("alert-count");
  const toggleCpaEl = document.getElementById("toggle-cpa-lines");
  const aisAttributionEl = document.getElementById("ais-attribution");

  // DOM references — Telemetry & Manifest Side Panel
  const telemetryPanel = document.getElementById("telemetry-panel");
  const closePanelBtn = document.getElementById("close-panel-btn");
  const vesselTypeBadge = document.getElementById("vessel-type-badge");
  const vesselZoneBadge = document.getElementById("vessel-zone-badge");
  const vesselNameEl = document.getElementById("vessel-name");
  const vesselExceptionBanner = document.getElementById("vessel-exception-banner");
  const exceptionHeadlineEl = document.getElementById("exception-headline");
  const exceptionReasonEl = document.getElementById("exception-reason");
  const vesselBolEl = document.getElementById("vessel-bol");
  const vesselCargoEl = document.getElementById("vessel-cargo");
  const vesselOriginRow = document.getElementById("vessel-origin-row");
  const vesselOriginEl = document.getElementById("vessel-origin");
  const vesselTargetBerthEl = document.getElementById("vessel-target-berth");
  const vesselAgentRow = document.getElementById("vessel-agent-row");
  const vesselAgentEl = document.getElementById("vessel-agent");
  const vesselZoneDetailEl = document.getElementById("vessel-zone-detail");
  const vesselDwellRow = document.getElementById("vessel-dwell-row");
  const vesselDwellEl = document.getElementById("vessel-dwell");
  const vesselScheduleBadge = document.getElementById("vessel-schedule-badge");
  const vesselScheduledEtaEl = document.getElementById("vessel-scheduled-eta");
  const vesselPredictedEtaEl = document.getElementById("vessel-predicted-eta");
  const vesselParticularsEl = document.getElementById("vessel-particulars");
  const vesselImoEl = document.getElementById("vessel-imo");
  const vesselCallsignEl = document.getElementById("vessel-callsign");
  const vesselDimensionsEl = document.getElementById("vessel-dimensions");
  const vesselDraughtEl = document.getElementById("vessel-draught");
  const vesselMmsiEl = document.getElementById("vessel-mmsi");
  const vesselSogEl = document.getElementById("vessel-sog");
  const vesselHeadingEl = document.getElementById("vessel-heading");
  const vesselCogEl = document.getElementById("vessel-cog");
  const vesselCoordsEl = document.getElementById("vessel-coords");
  const vesselUpdatedEl = document.getElementById("vessel-updated");
  const vesselCpaBox = document.getElementById("vessel-cpa-box");
  const vesselCpaList = document.getElementById("vessel-cpa-list");

  // DOM references — Collapsible Milestone Event Drawer & Replay Scrubber
  const replayBar = document.getElementById("replay-bar");
  const modeLiveBtn = document.getElementById("mode-live-btn");
  const modeReplayBtn = document.getElementById("mode-replay-btn");
  const replayPlayBtn = document.getElementById("replay-play-btn");
  const replaySlider = document.getElementById("replay-slider");
  const replayTimeLabel = document.getElementById("replay-time-label");
  const eventDrawer = document.getElementById("event-drawer");
  const drawerToggleBar = document.getElementById("drawer-toggle-bar");
  const eventCountBadgeEl = document.getElementById("event-count-badge");
  const eventListEl = document.getElementById("event-list");

  // Application state keyed by MMSI (no full-map redraws)
  const MAX_TRAIL_POINTS = 15;
  const vesselMarkers = new Map();
  const liveVesselsByMmsi = new Map();
  let liveAlerts = [];
  let liveEvents = [];
  let liveMeta = null;
  let prevCpaMmsiSet = new Set();

  let latestVesselsByMmsi = new Map();
  let latestAlerts = [];
  let selectedMmsi = null;
  let localSocketConnected = false;
  let backendStatus = "reconnecting";
  let backendStatusDetail = "Connecting to server...";
  let isProgrammaticMove = false;
  let isUpdatingBbox = false;
  let hasSyncedInitialBbox = false;
  let lastRenderedEventsSignature = "";

  // Replay scrubber state
  let isReplayMode = false;
  let isReplayPlaying = false;
  let replayPlayTimer = null;
  let replayDebounceTimer = null;
  let replayRequestSeq = 0;
  let historyRange = { min_ts: 0, max_ts: 0, snapshot_count: 0 };
  let currentReplayTs = 0;

  function markerStateClasses(vessel, isCpaAlert, isSelected) {
    const isException = Boolean(vessel.delay_risk);
    const isAlert = isCpaAlert || isException;
    const isBerthed = vessel.zone === "BERTH" && !isAlert;
    const isAnchored = vessel.zone === "ANCHORAGE" && !isAlert;
    return { isAlert, isBerthed, isAnchored, isSelected };
  }

  function buildVesselIcon(vessel, isCpaAlert, isSelected) {
    const angle = resolveRotation(vessel);
    const flags = markerStateClasses(vessel, isCpaAlert, isSelected);
    const classes = [
      "vessel-marker-wrap",
      flags.isAlert ? "is-alert" : "",
      flags.isBerthed ? "is-berthed" : "",
      flags.isAnchored ? "is-anchored" : "",
      flags.isSelected ? "is-selected" : "",
    ]
      .filter(Boolean)
      .join(" ");

    const html = `
      <div class="${classes}">
        <span class="vessel-alert-ring"></span>
        <span class="vessel-selected-ring"></span>
        <svg class="vessel-glyph" viewBox="0 0 24 24" style="transform: rotate(${angle}deg);">
          <path d="M12 2L18.5 19.5L12 15.8L5.5 19.5L12 2Z" />
        </svg>
      </div>
    `;

    return L.divIcon({
      className: "vessel-marker-root",
      html,
      iconSize: [28, 28],
      iconAnchor: [14, 14],
    });
  }

  function resolveRotation(vessel) {
    if (typeof vessel.course === "number") return vessel.course;
    if (typeof vessel.heading === "number") return vessel.heading;
    if (typeof vessel.cog === "number") return vessel.cog;
    return 0;
  }

  function formatCoords(lat, lon) {
    const latDir = lat >= 0 ? "N" : "S";
    const lonDir = lon >= 0 ? "E" : "W";
    return `${Math.abs(lat).toFixed(4)}° ${latDir}, ${Math.abs(lon).toFixed(4)}° ${lonDir}`;
  }

  function formatTimestamp(isoString) {
    if (!isoString) return "—";
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) return "—";
    const diffSec = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
    const utc = date.toISOString().slice(11, 19) + " UTC";
    return `${diffSec}s ago (${utc})`;
  }

  function formatEtaClock(isoString) {
    if (!isoString) return "—";
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function updateConnectionHud() {
    const isConnected = localSocketConnected && backendStatus === "connected";
    connectionPill.classList.toggle("status-connected", isConnected);
    connectionPill.classList.toggle("status-reconnecting", !isConnected);
    connectionText.textContent = isConnected ? "Connected" : "Reconnecting";

    if (!localSocketConnected) {
      statusDetailEl.textContent = "Reconnecting to local telemetry socket...";
    } else {
      statusDetailEl.textContent = backendStatusDetail || "Streaming AIS telemetry";
    }
  }

  function updateCongestionHud(congestion) {
    if (!congestion) return;
    const level = congestion.congestion_level || "LOW";
    congestionPillEl.textContent = level;
    congestionPillEl.classList.remove(
      "congestion-low",
      "congestion-moderate",
      "congestion-high"
    );
    if (level === "HIGH") {
      congestionPillEl.classList.add("congestion-high");
    } else if (level === "MODERATE") {
      congestionPillEl.classList.add("congestion-moderate");
    } else {
      congestionPillEl.classList.add("congestion-low");
    }

    anchoredCountEl.textContent = String(congestion.anchored_count ?? 0);
    berthedCountEl.textContent = String(congestion.berthed_count ?? 0);
    const avgDwell =
      typeof congestion.avg_dwell_minutes === "number"
        ? congestion.avg_dwell_minutes.toFixed(1)
        : "0.0";
    avgDwellEl.textContent = `${avgDwell}m`;

    const exCount = congestion.exception_count ?? 0;
    exceptionCountEl.textContent = String(exCount);
    exceptionCountEl.classList.toggle("alert-active", exCount > 0);
    exceptionCountEl.classList.toggle("alert-zero", exCount === 0);
  }

  function upsertVesselMarker(vessel, isCpaAlert) {
    const mmsi = vessel.mmsi;
    const isSelected = mmsi === selectedMmsi;
    const rotation = resolveRotation(vessel);
    const flags = markerStateClasses(vessel, isCpaAlert, isSelected);
    const sogNum = typeof vessel.sog === "number" ? vessel.sog : 0;
    const tooltipText = vessel.bol_number
      ? `${vessel.name || mmsi} · ${vessel.bol_number} (${sogNum.toFixed(1)} kt)`
      : `${vessel.name || mmsi} (${sogNum.toFixed(1)} kt)`;

    let marker = vesselMarkers.get(mmsi);
    if (!marker) {
      marker = L.marker([vessel.lat, vessel.lon], {
        icon: buildVesselIcon(vessel, isCpaAlert, isSelected),
        riseOnHover: true,
      });

      marker.bindTooltip(tooltipText, {
        direction: "top",
        offset: [0, -10],
        className: "vessel-tooltip",
      });

      marker.on("click", (ev) => {
        L.DomEvent.stopPropagation(ev);
        selectVessel(mmsi);
      });

      marker.addTo(map);
      vesselMarkers.set(mmsi, marker);
    } else {
      marker.setLatLng([vessel.lat, vessel.lon]);
      marker.setTooltipContent(tooltipText);

      const el = marker.getElement();
      if (el) {
        const wrap = el.querySelector(".vessel-marker-wrap");
        const glyph = el.querySelector(".vessel-glyph");
        if (wrap) {
          wrap.classList.toggle("is-alert", flags.isAlert);
          wrap.classList.toggle("is-berthed", flags.isBerthed);
          wrap.classList.toggle("is-anchored", flags.isAnchored);
          wrap.classList.toggle("is-selected", flags.isSelected);
        }
        if (glyph) {
          glyph.style.transform = `rotate(${rotation}deg)`;
        }
      }
    }

    marker.setZIndexOffset(isSelected ? 1000 : flags.isAlert ? 500 : 0);
  }

  function removeVesselMarker(mmsi) {
    const marker = vesselMarkers.get(mmsi);
    if (!marker) return;
    map.removeLayer(marker);
    vesselMarkers.delete(mmsi);
    if (selectedMmsi === mmsi) {
      closeTelemetryPanel();
    }
  }

  function syncVesselMarkers(vessels, cpaMmsiSet) {
    const activeMmsis = new Set();

    for (const vessel of vessels) {
      activeMmsis.add(vessel.mmsi);
      upsertVesselMarker(vessel, cpaMmsiSet.has(vessel.mmsi));
    }

    for (const mmsi of Array.from(vesselMarkers.keys())) {
      if (!activeMmsis.has(mmsi)) {
        removeVesselMarker(mmsi);
      }
    }
    prevCpaMmsiSet = new Set(cpaMmsiSet);
  }

  function applyDeltaMarkers(updatedMmsis, removedMmsis, cpaMmsiSet) {
    for (const mmsi of removedMmsis) {
      removeVesselMarker(mmsi);
    }

    const touched = new Set(updatedMmsis);
    for (const mmsi of prevCpaMmsiSet) {
      if (!cpaMmsiSet.has(mmsi)) touched.add(mmsi);
    }
    for (const mmsi of cpaMmsiSet) {
      if (!prevCpaMmsiSet.has(mmsi)) touched.add(mmsi);
    }

    for (const mmsi of touched) {
      const vessel = liveVesselsByMmsi.get(mmsi);
      if (vessel) {
        upsertVesselMarker(vessel, cpaMmsiSet.has(mmsi));
      }
    }
    prevCpaMmsiSet = new Set(cpaMmsiSet);
  }

  function renderCpaLines(alerts) {
    cpaLayerGroup.clearLayers();
    if (!toggleCpaEl.checked || !alerts.length) {
      return;
    }

    for (const alert of alerts) {
      L.polyline(
        [
          [alert.lat_a, alert.lon_a],
          [alert.lat_b, alert.lon_b],
        ],
        {
          color: "#ef4444",
          weight: 1.8,
          opacity: 0.85,
          dashArray: "5 5",
        }
      )
        .bindTooltip(
          `CPA ${alert.cpa_nm.toFixed(2)} NM · TCPA ${alert.tcpa_minutes.toFixed(1)}m`,
          { sticky: true, className: "vessel-tooltip" }
        )
        .addTo(cpaLayerGroup);

      L.polyline(
        [
          [alert.lat_a, alert.lon_a],
          [alert.cpa_lat_a, alert.cpa_lon_a],
        ],
        { color: "#f59e0b", weight: 1.2, opacity: 0.55, dashArray: "2 4" }
      ).addTo(cpaLayerGroup);

      L.polyline(
        [
          [alert.lat_b, alert.lon_b],
          [alert.cpa_lat_b, alert.cpa_lon_b],
        ],
        { color: "#f59e0b", weight: 1.2, opacity: 0.55, dashArray: "2 4" }
      ).addTo(cpaLayerGroup);

      const midLat = (alert.cpa_lat_a + alert.cpa_lat_b) * 0.5;
      const midLon = (alert.cpa_lon_a + alert.cpa_lon_b) * 0.5;
      L.circleMarker([midLat, midLon], {
        radius: 5,
        color: "#ef4444",
        weight: 1.5,
        fillColor: "#f59e0b",
        fillOpacity: 0.7,
      }).addTo(cpaLayerGroup);
    }
  }

  function renderSelectedTrail(vessel) {
    trailLayerGroup.clearLayers();
    if (!vessel || !Array.isArray(vessel.trail) || vessel.trail.length < 2) {
      return;
    }

    L.polyline(vessel.trail, {
      color: "#22d3ee",
      weight: 2.2,
      opacity: 0.8,
    }).addTo(trailLayerGroup);

    for (let i = 0; i < vessel.trail.length - 1; i += 1) {
      const pt = vessel.trail[i];
      const opacity = 0.25 + (i / vessel.trail.length) * 0.65;
      L.circleMarker(pt, {
        radius: 2.5,
        color: "#22d3ee",
        weight: 1,
        fillColor: "#22d3ee",
        fillOpacity: opacity,
        opacity,
        interactive: false,
      }).addTo(trailLayerGroup);
    }
  }

  function renderTelemetryPanel(vessel) {
    if (!vessel) {
      telemetryPanel.classList.add("hidden");
      return;
    }

    telemetryPanel.classList.remove("hidden");
    vesselTypeBadge.textContent = vessel.ship_type || "Vessel";
    vesselNameEl.textContent = vessel.name || `VESSEL ${vessel.mmsi}`;

    const zone = vessel.zone || "IN_TRANSIT";
    vesselZoneBadge.textContent = zone;
    vesselZoneBadge.classList.remove("zone-anchorage", "zone-berth", "zone-in-transit");
    if (zone === "ANCHORAGE") {
      vesselZoneBadge.classList.add("zone-anchorage");
    } else if (zone === "BERTH") {
      vesselZoneBadge.classList.add("zone-berth");
    } else {
      vesselZoneBadge.classList.add("zone-in-transit");
    }

    // Exception Banner
    if (vessel.delay_risk) {
      vesselExceptionBanner.classList.remove("hidden");
      const delayMins = vessel.delay_minutes ? `+${vessel.delay_minutes}m` : "ACTIVE";
      exceptionHeadlineEl.textContent = `DELAY RISK: ${delayMins} — EXCEPTION FLAGGED`;
      exceptionReasonEl.textContent =
        vessel.delay_reason || "Drayage & customs clearance impacted";
    } else {
      vesselExceptionBanner.classList.add("hidden");
    }

    // Manifest & ETA fields
    vesselBolEl.textContent = vessel.bol_number || "—";
    vesselCargoEl.textContent = vessel.cargo_summary || "—";
    if (vessel.origin_port) {
      vesselOriginRow.classList.remove("hidden");
      vesselOriginEl.textContent = vessel.origin_port;
    } else {
      vesselOriginRow.classList.add("hidden");
    }

    vesselTargetBerthEl.textContent = vessel.target_berth || "—";

    if (vessel.shipping_agent) {
      vesselAgentRow.classList.remove("hidden");
      vesselAgentEl.textContent = vessel.shipping_agent;
    } else {
      vesselAgentRow.classList.add("hidden");
    }

    const distNm =
      typeof vessel.distance_to_berth_nm === "number"
        ? `${vessel.distance_to_berth_nm.toFixed(2)} NM`
        : "—";
    vesselZoneDetailEl.textContent = vessel.geofence_name
      ? `${vessel.geofence_name} (${distNm})`
      : `${zone} (${distNm} to berth)`;

    if (zone === "ANCHORAGE" || (vessel.dwell_minutes && vessel.dwell_minutes > 0)) {
      vesselDwellRow.classList.remove("hidden");
      const dwellVal = Number(vessel.dwell_minutes || 0).toFixed(1);
      vesselDwellEl.textContent = `${dwellVal} min`;
    } else {
      vesselDwellRow.classList.add("hidden");
    }

    const schedSource = vessel.schedule_source || "SIMULATED";
    vesselScheduleBadge.classList.remove(
      "schedule-live",
      "schedule-ais",
      "schedule-simulated"
    );
    if (schedSource === "PORTS_VICTORIA") {
      vesselScheduleBadge.textContent = "LIVE SCHEDULE";
      vesselScheduleBadge.classList.add("schedule-live");
    } else if (schedSource === "AIS_STATIC") {
      vesselScheduleBadge.textContent = "AIS STATIC";
      vesselScheduleBadge.classList.add("schedule-ais");
    } else {
      vesselScheduleBadge.textContent = "SIMULATED";
      vesselScheduleBadge.classList.add("schedule-simulated");
    }

    vesselScheduledEtaEl.textContent = formatEtaClock(vessel.scheduled_eta);
    const predText =
      zone === "BERTH"
        ? `Arrived (${formatEtaClock(vessel.predicted_eta)})`
        : formatEtaClock(vessel.predicted_eta);
    vesselPredictedEtaEl.textContent = vessel.delay_risk && vessel.delay_minutes
      ? `${predText} (+${vessel.delay_minutes}m)`
      : predText;
    vesselPredictedEtaEl.classList.toggle("eta-delayed", Boolean(vessel.delay_risk));
    vesselPredictedEtaEl.classList.toggle("eta-ontime", !vessel.delay_risk);

    // Real AIS static particulars
    const hasLength = typeof vessel.length === "number" && vessel.length > 0;
    const hasBeam = typeof vessel.beam === "number" && vessel.beam > 0;
    const hasParticulars =
      Boolean(vessel.imo) ||
      Boolean(vessel.callsign) ||
      hasLength ||
      hasBeam ||
      (typeof vessel.draught === "number" && vessel.draught > 0);

    if (hasParticulars) {
      vesselParticularsEl.classList.remove("hidden");
      vesselImoEl.textContent = vessel.imo ? String(vessel.imo) : "—";
      vesselCallsignEl.textContent = vessel.callsign || "—";
      vesselDimensionsEl.textContent =
        hasLength && hasBeam
          ? `${vessel.length}m × ${vessel.beam}m`
          : hasLength
            ? `${vessel.length}m L`
            : hasBeam
              ? `${vessel.beam}m B`
              : "—";
      vesselDraughtEl.textContent =
        typeof vessel.draught === "number" && vessel.draught > 0
          ? `${vessel.draught.toFixed(1)} m`
          : "—";
    } else {
      vesselParticularsEl.classList.add("hidden");
    }

    // Core AIS fields
    vesselMmsiEl.textContent = vessel.mmsi;
    vesselSogEl.textContent =
      typeof vessel.sog === "number" ? `${vessel.sog.toFixed(1)} kt` : "—";
    vesselHeadingEl.textContent =
      typeof vessel.heading === "number"
        ? `${vessel.heading.toFixed(1)}°`
        : typeof vessel.course === "number"
          ? `${vessel.course.toFixed(1)}° (COG)`
          : "—";
    vesselCogEl.textContent =
      typeof vessel.cog === "number" ? `${vessel.cog.toFixed(1)}°` : "—";
    vesselCoordsEl.textContent = formatCoords(vessel.lat, vessel.lon);
    vesselUpdatedEl.textContent = formatTimestamp(vessel.last_updated);

    const vesselAlerts = latestAlerts.filter(
      (a) => a.mmsi_a === vessel.mmsi || a.mmsi_b === vessel.mmsi
    );

    if (vesselAlerts.length > 0) {
      vesselCpaBox.classList.remove("hidden");
      vesselCpaList.innerHTML = "";
      for (const alert of vesselAlerts) {
        const otherName =
          alert.mmsi_a === vessel.mmsi ? alert.name_b : alert.name_a;
        const otherMmsi =
          alert.mmsi_a === vessel.mmsi ? alert.mmsi_b : alert.mmsi_a;
        const item = document.createElement("div");
        item.className = "cpa-item";
        item.innerHTML = `
          <div class="cpa-item-target">With ${escapeHtml(otherName)} (${escapeHtml(otherMmsi)})</div>
          <div class="cpa-item-meta mono">CPA: ${alert.cpa_nm.toFixed(2)} NM · TCPA: ${alert.tcpa_minutes.toFixed(1)} min</div>
        `;
        vesselCpaList.appendChild(item);
      }
    } else {
      vesselCpaBox.classList.add("hidden");
      vesselCpaList.innerHTML = "";
    }

    renderSelectedTrail(vessel);
  }

  function eventTagClass(eventType) {
    if (eventType === "VESSEL_BERTHED") return "ev-berthed";
    if (eventType === "VESSEL_ENTERED_ANCHORAGE") return "ev-anchorage";
    if (eventType === "DWELL_THRESHOLD_EXCEEDED") return "ev-dwell";
    return "ev-slip";
  }

  function renderMilestoneEvents(events) {
    const list = Array.isArray(events) ? events : [];
    eventCountBadgeEl.textContent = String(list.length);

    const sig =
      list.length > 0
        ? `${list.length}:${list[0].timestamp}:${list[0].event_type}:${list[0].mmsi}`
        : "empty";
    if (sig === lastRenderedEventsSignature) {
      return;
    }
    lastRenderedEventsSignature = sig;

    if (list.length === 0) {
      eventListEl.innerHTML =
        '<div class="event-empty">Awaiting vessel geofence or ETA milestone events...</div>';
      return;
    }

    eventListEl.innerHTML = "";
    for (const ev of list) {
      const row = document.createElement("div");
      row.className = "event-row";
      const timeStr = ev.timestamp ? ev.timestamp.slice(11, 19) + "Z" : "—";
      const jsonPayload = JSON.stringify({
        timestamp: ev.timestamp,
        event_type: ev.event_type,
        mmsi: ev.mmsi,
        bol_number: ev.bol_number,
        zone: ev.zone,
        details: ev.details,
        webhook_status: ev.webhook_status,
      });

      row.innerHTML = `
        <div class="event-row-top">
          <div class="event-row-badges">
            <span class="event-type-tag ${eventTagClass(ev.event_type)}">${escapeHtml(ev.event_type)}</span>
            <span class="event-meta-text mono">${escapeHtml(ev.bol_number)} · MMSI ${escapeHtml(ev.mmsi)}</span>
          </div>
          <span class="event-time mono">${escapeHtml(timeStr)} · ${escapeHtml(ev.webhook_status)}</span>
        </div>
        <div class="event-json-line mono">${escapeHtml(jsonPayload)}</div>
      `;

      row.addEventListener("click", () => {
        if (latestVesselsByMmsi.has(ev.mmsi)) {
          const vessel = latestVesselsByMmsi.get(ev.mmsi);
          selectVessel(ev.mmsi);
          isProgrammaticMove = true;
          map.panTo([vessel.lat, vessel.lon], { animate: true });
          setTimeout(() => {
            isProgrammaticMove = false;
          }, 350);
        }
      });

      eventListEl.appendChild(row);
    }
  }

  function toggleEventDrawer() {
    const collapsed = eventDrawer.classList.toggle("is-collapsed");
    drawerToggleBar.setAttribute("aria-expanded", String(!collapsed));
  }

  drawerToggleBar.addEventListener("click", toggleEventDrawer);
  drawerToggleBar.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      toggleEventDrawer();
    }
  });

  function selectVessel(mmsi) {
    const previousMmsi = selectedMmsi;
    selectedMmsi = mmsi;

    if (previousMmsi && vesselMarkers.has(previousMmsi)) {
      const prevEl = vesselMarkers.get(previousMmsi).getElement();
      prevEl?.querySelector(".vessel-marker-wrap")?.classList.remove("is-selected");
    }

    if (vesselMarkers.has(mmsi)) {
      const curMarker = vesselMarkers.get(mmsi);
      curMarker.getElement()?.querySelector(".vessel-marker-wrap")?.classList.add("is-selected");
      curMarker.setZIndexOffset(1000);
    }

    renderTelemetryPanel(latestVesselsByMmsi.get(mmsi) || null);
  }

  function closeTelemetryPanel() {
    if (selectedMmsi && vesselMarkers.has(selectedMmsi)) {
      const el = vesselMarkers.get(selectedMmsi).getElement();
      el?.querySelector(".vessel-marker-wrap")?.classList.remove("is-selected");
    }
    selectedMmsi = null;
    trailLayerGroup.clearLayers();
    telemetryPanel.classList.add("hidden");
  }

  closePanelBtn.addEventListener("click", closeTelemetryPanel);
  map.on("click", closeTelemetryPanel);
  toggleCpaEl.addEventListener("change", () => renderCpaLines(latestAlerts));

  function formatLatSpan(bbox) {
    const fmtLat = (val) => `${Math.abs(val).toFixed(1)}°${val >= 0 ? "N" : "S"}`;
    return `${fmtLat(bbox.south)}–${fmtLat(bbox.north)}`;
  }

  function matchPresetKey(bbox) {
    for (const [key, preset] of Object.entries(PRESET_REGIONS)) {
      const b = preset.bbox;
      if (
        Math.abs(b.west - bbox.west) < 0.01 &&
        Math.abs(b.south - bbox.south) < 0.01 &&
        Math.abs(b.east - bbox.east) < 0.01 &&
        Math.abs(b.north - bbox.north) < 0.01
      ) {
        return key;
      }
    }
    return "custom";
  }

  function syncActiveBboxUI(bbox) {
    if (!bbox) return;
    activeBoundsRect.setBounds([
      [bbox.south, bbox.west],
      [bbox.north, bbox.east],
    ]);

    const presetKey = matchPresetKey(bbox);
    if (regionPresetEl) {
      regionPresetEl.value = presetKey;
    }
    const label =
      presetKey !== "custom" ? PRESET_REGIONS[presetKey].label : "Custom Sector";
    if (regionSubtitleEl) {
      regionSubtitleEl.textContent = `${label} · ${formatLatSpan(bbox)}`;
    }
  }

  function clearAllVesselsUI() {
    for (const marker of vesselMarkers.values()) {
      map.removeLayer(marker);
    }
    vesselMarkers.clear();
    liveVesselsByMmsi.clear();
    liveAlerts = [];
    liveEvents = [];
    liveMeta = null;
    prevCpaMmsiSet.clear();
    latestVesselsByMmsi = new Map();
    latestAlerts = [];
    cpaLayerGroup.clearLayers();
    closeTelemetryPanel();
    vesselCountEl.textContent = "0";
    alertCountEl.textContent = "0";
    alertCountEl.classList.remove("alert-active");
    alertCountEl.classList.add("alert-zero");
    lastRenderedEventsSignature = "";
    renderMilestoneEvents([]);
  }

  function normalizeViewportBounds(bounds) {
    const south = Math.max(-90, Math.min(90, bounds.getSouth()));
    const north = Math.max(-90, Math.min(90, bounds.getNorth()));
    let west = bounds.getWest();
    let east = bounds.getEast();
    if (east - west >= 360) {
      west = -180;
      east = 180;
    } else {
      west = Math.max(-180, Math.min(180, west));
      east = Math.max(-180, Math.min(180, east));
    }
    return {
      west: Number(west.toFixed(5)),
      south: Number(south.toFixed(5)),
      east: Number(east.toFixed(5)),
      north: Number(north.toFixed(5)),
    };
  }

  function estimateAreaKm2(bbox) {
    const R = 6371.0088;
    const dLon = ((bbox.east - bbox.west) * Math.PI) / 180;
    const sinDiff =
      Math.sin((bbox.north * Math.PI) / 180) -
      Math.sin((bbox.south * Math.PI) / 180);
    return Math.max(0, R * R * dLon * sinDiff);
  }

  function hideTrackAreaButton() {
    trackAreaWrap.classList.add("hidden");
    trackAreaWrap.classList.remove("is-zoom-blocked");
  }

  function updateTrackAreaState() {
    const zoom = map.getZoom();
    const bounds = normalizeViewportBounds(map.getBounds());
    const areaKm2 = estimateAreaKm2(bounds);
    const blocked =
      zoom < MIN_TRACK_ZOOM ||
      areaKm2 > MAX_TRACK_AREA_KM2 ||
      bounds.east <= bounds.west;

    trackAreaWrap.classList.remove("hidden");
    trackAreaWrap.classList.toggle("is-zoom-blocked", blocked);
    trackAreaBtn.classList.toggle("is-disabled", blocked);
    trackAreaBtn.setAttribute("aria-disabled", String(blocked));
    trackAreaBtn.title = blocked ? "Zoom in closer to track this area" : "";
  }

  async function applyBoundingBox(bbox) {
    if (isUpdatingBbox) return false;
    isUpdatingBbox = true;
    trackAreaLabel.textContent = "Updating...";
    try {
      const resp = await fetch("/api/bbox", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bbox),
      });
      const data = await resp.json();
      if (!resp.ok) {
        statusDetailEl.textContent = data.detail || "Region too large; zoom in closer.";
        return false;
      }
      if (isReplayMode) {
        stopReplayPlayback();
        isReplayMode = false;
        updateReplayControlsUI();
      }
      clearAllVesselsUI();
      syncActiveBboxUI(data.bbox || bbox);
      hideTrackAreaButton();
      return true;
    } catch (err) {
      console.error("Failed to update bounding box:", err);
      statusDetailEl.textContent = "Failed to update tracked region.";
      return false;
    } finally {
      isUpdatingBbox = false;
      trackAreaLabel.textContent = "Track This Area";
    }
  }

  function fitMapToRegion(bbox, preset) {
    isProgrammaticMove = true;
    if (preset && preset.center && typeof preset.zoom === "number") {
      map.setView(preset.center, preset.zoom, { animate: false });
    } else {
      map.fitBounds(
        [
          [bbox.south, bbox.west],
          [bbox.north, bbox.east],
        ],
        { padding: [28, 28], animate: false }
      );
    }
    queueMicrotask(() => {
      isProgrammaticMove = false;
    });
    hideTrackAreaButton();
  }

  function jumpToPreset(presetKey) {
    const preset = PRESET_REGIONS[presetKey];
    if (!preset) return;

    fitMapToRegion(preset.bbox, preset);
    applyBoundingBox(preset.bbox);
  }

  regionPresetEl.addEventListener("change", (ev) => {
    const key = ev.target.value;
    if (key in PRESET_REGIONS) {
      jumpToPreset(key);
    }
  });

  map.on("moveend", () => {
    if (isProgrammaticMove) {
      isProgrammaticMove = false;
      return;
    }
    updateTrackAreaState();
  });

  trackAreaBtn.addEventListener("click", () => {
    if (trackAreaBtn.getAttribute("aria-disabled") === "true" || isUpdatingBbox) {
      return;
    }
    const bbox = normalizeViewportBounds(map.getBounds());
    applyBoundingBox(bbox);
  });

  function formatMelbourneTime(unixSeconds) {
    if (!unixSeconds || Number.isNaN(unixSeconds)) return "--:--:-- AEDT";
    const date = new Date(unixSeconds * 1000);
    return date.toLocaleTimeString("en-AU", {
      timeZone: "Australia/Melbourne",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
      timeZoneName: "short",
    });
  }

  function sliderValueToTs(sliderVal) {
    if (!historyRange.snapshot_count || historyRange.max_ts <= historyRange.min_ts) {
      return historyRange.max_ts || 0;
    }
    const frac = Math.max(0, Math.min(1, Number(sliderVal) / 1000));
    return historyRange.min_ts + frac * (historyRange.max_ts - historyRange.min_ts);
  }

  function tsToSliderValue(ts) {
    if (!historyRange.snapshot_count || historyRange.max_ts <= historyRange.min_ts) {
      return 1000;
    }
    const frac = (ts - historyRange.min_ts) / (historyRange.max_ts - historyRange.min_ts);
    return Math.round(Math.max(0, Math.min(1, frac)) * 1000);
  }

  function updateReplayControlsUI() {
    modeLiveBtn.classList.toggle("active", !isReplayMode);
    modeReplayBtn.classList.toggle("active", isReplayMode);
    replayBar.classList.toggle("in-replay", isReplayMode);
    replayPlayBtn.innerHTML = isReplayPlaying ? "&#10074;&#10074;" : "&#9654;";
    replayPlayBtn.setAttribute(
      "aria-label",
      isReplayPlaying ? "Pause historical replay" : "Play historical replay"
    );

    const hasHistory = historyRange.snapshot_count > 0 && historyRange.max_ts > 0;
    replaySlider.disabled = !hasHistory;
    replayPlayBtn.disabled = !hasHistory;
    modeReplayBtn.disabled = !hasHistory;

    if (isReplayMode) {
      replayTimeLabel.textContent = formatMelbourneTime(currentReplayTs);
    } else if (hasHistory) {
      replaySlider.value = "1000";
      replayTimeLabel.textContent = formatMelbourneTime(Date.now() / 1000);
    } else {
      replayTimeLabel.textContent = "Buffering...";
    }
  }

  async function refreshHistoryRange() {
    try {
      const resp = await fetch("/api/history/range");
      if (!resp.ok) return;
      const data = await resp.json();
      historyRange = {
        min_ts: Number(data.min_ts || 0),
        max_ts: Number(data.max_ts || 0),
        snapshot_count: Number(data.snapshot_count || 0),
      };
      if (!isReplayMode) {
        currentReplayTs = historyRange.max_ts;
      } else if (currentReplayTs < historyRange.min_ts) {
        currentReplayTs = historyRange.min_ts;
      }
      updateReplayControlsUI();
    } catch (err) {
      console.warn("Failed to refresh history range:", err);
    }
  }

  function applyHistoricalSnapshot(data) {
    const vessels = Array.isArray(data.vessels) ? data.vessels : [];
    latestVesselsByMmsi = new Map(vessels.map((v) => [v.mmsi, v]));
    latestAlerts = [];

    if (data.congestion) {
      updateCongestionHud(data.congestion);
    }
    vesselCountEl.textContent = String(data.vessel_count ?? vessels.length);
    alertCountEl.textContent = "0";
    alertCountEl.classList.remove("alert-active");
    alertCountEl.classList.add("alert-zero");

    syncVesselMarkers(vessels, new Set());
    renderCpaLines([]);
    statusDetailEl.textContent = `Replay · ${formatMelbourneTime(data.ts)}`;

    if (selectedMmsi) {
      renderTelemetryPanel(latestVesselsByMmsi.get(selectedMmsi) || null);
    }
  }

  async function fetchHistoricalSnapshot(targetTs) {
    const reqId = ++replayRequestSeq;
    try {
      const resp = await fetch(
        `/api/history/snapshot?ts=${encodeURIComponent(targetTs.toFixed(3))}`
      );
      if (!resp.ok || reqId !== replayRequestSeq || !isReplayMode) {
        return;
      }
      const data = await resp.json();
      if (reqId !== replayRequestSeq || !isReplayMode) {
        return;
      }
      applyHistoricalSnapshot(data);
    } catch (err) {
      console.warn("Failed to fetch historical snapshot:", err);
    }
  }

  function stopReplayPlayback() {
    isReplayPlaying = false;
    if (replayPlayTimer !== null) {
      clearInterval(replayPlayTimer);
      replayPlayTimer = null;
    }
    updateReplayControlsUI();
  }

  function enterReplayMode(targetTs) {
    if (!historyRange.snapshot_count) return;
    isReplayMode = true;
    currentReplayTs = Math.max(
      historyRange.min_ts,
      Math.min(historyRange.max_ts, targetTs ?? historyRange.max_ts)
    );
    replaySlider.value = String(tsToSliderValue(currentReplayTs));
    updateReplayControlsUI();
    fetchHistoricalSnapshot(currentReplayTs);
  }

  function exitReplayMode() {
    stopReplayPlayback();
    if (replayDebounceTimer !== null) {
      clearTimeout(replayDebounceTimer);
      replayDebounceTimer = null;
    }
    replayRequestSeq += 1;
    isReplayMode = false;
    updateReplayControlsUI();
    if (liveMeta) {
      renderFullLiveState();
    }
  }

  function startReplayPlayback() {
    if (!historyRange.snapshot_count) return;
    if (!isReplayMode) {
      const startAt =
        historyRange.max_ts > historyRange.min_ts
          ? historyRange.min_ts
          : historyRange.max_ts;
      enterReplayMode(startAt);
    } else if (currentReplayTs >= historyRange.max_ts) {
      currentReplayTs = historyRange.min_ts;
      replaySlider.value = "0";
    }

    stopReplayPlayback();
    isReplayPlaying = true;
    updateReplayControlsUI();

    const span = Math.max(1, historyRange.max_ts - historyRange.min_ts);
    const stepSeconds = Math.max(2, span / 40);

    replayPlayTimer = setInterval(() => {
      if (!isReplayMode || !isReplayPlaying) return;
      currentReplayTs = Math.min(historyRange.max_ts, currentReplayTs + stepSeconds);
      replaySlider.value = String(tsToSliderValue(currentReplayTs));
      updateReplayControlsUI();
      fetchHistoricalSnapshot(currentReplayTs);

      if (currentReplayTs >= historyRange.max_ts) {
        stopReplayPlayback();
      }
    }, 500);
  }

  modeLiveBtn.addEventListener("click", () => {
    if (isReplayMode) {
      exitReplayMode();
    }
  });

  modeReplayBtn.addEventListener("click", async () => {
    await refreshHistoryRange();
    if (!isReplayMode && historyRange.snapshot_count > 0) {
      enterReplayMode(historyRange.max_ts);
    }
  });

  replayPlayBtn.addEventListener("click", () => {
    if (isReplayPlaying) {
      stopReplayPlayback();
    } else {
      startReplayPlayback();
    }
  });

  replaySlider.addEventListener("input", () => {
    if (!historyRange.snapshot_count) return;
    if (isReplayPlaying) {
      stopReplayPlayback();
    }
    const targetTs = sliderValueToTs(replaySlider.value);
    isReplayMode = true;
    currentReplayTs = targetTs;
    updateReplayControlsUI();

    if (replayDebounceTimer !== null) {
      clearTimeout(replayDebounceTimer);
    }
    replayDebounceTimer = setTimeout(() => {
      fetchHistoricalSnapshot(currentReplayTs);
    }, 150);
  });

  refreshHistoryRange();
  setInterval(refreshHistoryRange, 10000);

  function buildCpaMmsiSet(alerts) {
    const set = new Set();
    for (const alert of alerts) {
      set.add(alert.mmsi_a);
      set.add(alert.mmsi_b);
    }
    return set;
  }

  function applyLiveMetaToHud(meta, alerts) {
    if (!meta) return;

    backendStatus = meta.connection_status || "reconnecting";
    backendStatusDetail = meta.status_detail || "";
    updateConnectionHud();

    if (Array.isArray(meta.geofences)) {
      renderGeofences(meta.geofences);
    }

    if (meta.congestion) {
      updateCongestionHud(meta.congestion);
    }

    if (meta.bbox) {
      syncActiveBboxUI(meta.bbox);
      if (!hasSyncedInitialBbox) {
        hasSyncedInitialBbox = true;
        const presetKey = matchPresetKey(meta.bbox);
        if (presetKey !== "port-phillip") {
          fitMapToRegion(meta.bbox, PRESET_REGIONS[presetKey]);
        }
      }
    }

    modeBadgeEl.classList.toggle("hidden", !meta.mock_mode);
    vesselCountEl.textContent = String(meta.vessel_count ?? liveVesselsByMmsi.size);

    alertCountEl.textContent = String(alerts.length);
    alertCountEl.classList.toggle("alert-active", alerts.length > 0);
    alertCountEl.classList.toggle("alert-zero", alerts.length === 0);

    const attributions = Array.isArray(meta.attributions) ? meta.attributions : [];
    if (attributions.length > 0) {
      aisAttributionEl.textContent = `AIS Source: ${attributions.join(" | ")}`;
    } else if (meta.mock_mode) {
      aisAttributionEl.textContent = "AIS Source: Simulated AU MEL Feed (MOCK_MODE=true)";
    }
  }

  function renderFullLiveState() {
    latestVesselsByMmsi = liveVesselsByMmsi;
    latestAlerts = liveAlerts;

    applyLiveMetaToHud(liveMeta, liveAlerts);
    const cpaMmsiSet = buildCpaMmsiSet(liveAlerts);
    syncVesselMarkers(liveVesselsByMmsi.values(), cpaMmsiSet);
    renderCpaLines(liveAlerts);
    renderMilestoneEvents(liveEvents);
    updateReplayControlsUI();

    if (selectedMmsi) {
      renderTelemetryPanel(latestVesselsByMmsi.get(selectedMmsi) || null);
    }
  }

  function handleSnapshot(snapshot) {
    const vessels = Array.isArray(snapshot.vessels) ? snapshot.vessels : [];
    liveVesselsByMmsi.clear();
    for (const v of vessels) {
      liveVesselsByMmsi.set(v.mmsi, v);
    }
    liveAlerts = Array.isArray(snapshot.cpa_alerts)
      ? snapshot.cpa_alerts
      : Array.isArray(snapshot.alerts)
        ? snapshot.alerts
        : [];
    liveEvents = Array.isArray(snapshot.events) ? [...snapshot.events] : [];
    liveMeta = { ...snapshot };

    if (!isReplayMode) {
      renderFullLiveState();
    }
  }

  function handleDelta(delta) {
    const updated = Array.isArray(delta.updated) ? delta.updated : [];
    const removed = Array.isArray(delta.removed) ? delta.removed : [];
    const updatedMmsis = [];

    for (const v of updated) {
      const mmsi = v.mmsi;
      if (!mmsi) continue;
      updatedMmsis.push(mmsi);
      const existing = liveVesselsByMmsi.get(mmsi);
      if (!existing) {
        if (!Array.isArray(v.trail) && typeof v.lat === "number" && typeof v.lon === "number") {
          v.trail = [[v.lat, v.lon]];
        }
        liveVesselsByMmsi.set(mmsi, v);
      } else {
        Object.assign(existing, v);
        if (typeof v.lat === "number" && typeof v.lon === "number") {
          const trail = Array.isArray(existing.trail) ? existing.trail : [];
          const lastPt = trail[trail.length - 1];
          if (
            !lastPt ||
            Math.abs(lastPt[0] - v.lat) > 1e-5 ||
            Math.abs(lastPt[1] - v.lon) > 1e-5
          ) {
            trail.push([v.lat, v.lon]);
            if (trail.length > MAX_TRAIL_POINTS) {
              trail.splice(0, trail.length - MAX_TRAIL_POINTS);
            }
          }
          existing.trail = trail;
        }
      }
    }

    for (const mmsi of removed) {
      liveVesselsByMmsi.delete(mmsi);
    }

    liveAlerts = Array.isArray(delta.cpa_alerts)
      ? delta.cpa_alerts
      : Array.isArray(delta.alerts)
        ? delta.alerts
        : [];

    if (Array.isArray(delta.new_events) && delta.new_events.length > 0) {
      liveEvents = [...delta.new_events, ...liveEvents].slice(0, 50);
    }

    liveMeta = {
      ...(liveMeta || {}),
      ...delta,
    };

    if (isReplayMode) {
      return;
    }

    latestVesselsByMmsi = liveVesselsByMmsi;
    latestAlerts = liveAlerts;

    applyLiveMetaToHud(liveMeta, liveAlerts);
    const cpaMmsiSet = buildCpaMmsiSet(liveAlerts);
    applyDeltaMarkers(updatedMmsis, removed, cpaMmsiSet);
    renderCpaLines(liveAlerts);
    renderMilestoneEvents(liveEvents);
    updateReplayControlsUI();

    if (selectedMmsi) {
      renderTelemetryPanel(latestVesselsByMmsi.get(selectedMmsi) || null);
    }
  }

  function connectWebSocket() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/ships`;
    const ws = new WebSocket(wsUrl);

    ws.addEventListener("open", () => {
      localSocketConnected = true;
      updateConnectionHud();
    });

    ws.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === "snapshot") {
          handleSnapshot(payload);
        } else if (payload.type === "delta") {
          handleDelta(payload);
        }
      } catch (err) {
        console.error("Failed to parse AIS frame:", err);
      }
    });

    ws.addEventListener("close", () => {
      localSocketConnected = false;
      updateConnectionHud();
      setTimeout(connectWebSocket, 2000);
    });

    ws.addEventListener("error", () => {
      ws.close();
    });
  }

  connectWebSocket();
})();

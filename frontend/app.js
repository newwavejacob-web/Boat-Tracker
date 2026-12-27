(() => {
  "use strict";

  // Preset ocean regions
  const PRESET_REGIONS = {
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
    "port-phillip": {
      label: "Port Phillip Bay (Melbourne)",
      bbox: { west: 144.35, south: -38.35, east: 145.2, north: -37.8 },
    },
  };

  const MAX_TRACK_AREA_KM2 = 3_200_000;
  const MIN_TRACK_ZOOM = 6;

  // Center on Northern Gulf of Mexico
  const MAP_CENTER = [29.1, -93.5];
  const MAP_ZOOM = 7;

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

  async function initBasemap() {
    try {
      const resp = await fetch("/api/config");
      if (resp.ok) {
        const cfg = await resp.json();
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

  initBasemap();

  // Dashed cyan indicator showing the currently tracked AIS bounding box
  const activeBoundsRect = L.rectangle(
    [
      [28.0, -95.5],
      [30.0, -89.0],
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

  const cpaLayerGroup = L.layerGroup().addTo(map);
  const trailLayerGroup = L.layerGroup().addTo(map);

  // DOM references
  const regionSubtitleEl = document.getElementById("region-subtitle");
  const regionPresetEl = document.getElementById("region-preset");
  const trackAreaWrap = document.getElementById("track-area-wrap");
  const trackAreaBtn = document.getElementById("track-area-btn");
  const trackAreaLabel = document.getElementById("track-area-label");
  const connectionPill = document.getElementById("connection-pill");
  const connectionText = document.getElementById("connection-text");
  const statusDetailEl = document.getElementById("status-detail");
  const modeBadgeEl = document.getElementById("mode-badge");
  const vesselCountEl = document.getElementById("vessel-count");
  const alertCountEl = document.getElementById("alert-count");
  const toggleCpaEl = document.getElementById("toggle-cpa-lines");
  const aisAttributionEl = document.getElementById("ais-attribution");

  const telemetryPanel = document.getElementById("telemetry-panel");
  const closePanelBtn = document.getElementById("close-panel-btn");
  const vesselTypeBadge = document.getElementById("vessel-type-badge");
  const vesselNameEl = document.getElementById("vessel-name");
  const vesselMmsiEl = document.getElementById("vessel-mmsi");
  const vesselSogEl = document.getElementById("vessel-sog");
  const vesselHeadingEl = document.getElementById("vessel-heading");
  const vesselCogEl = document.getElementById("vessel-cog");
  const vesselCoordsEl = document.getElementById("vessel-coords");
  const vesselUpdatedEl = document.getElementById("vessel-updated");
  const vesselCpaBox = document.getElementById("vessel-cpa-box");
  const vesselCpaList = document.getElementById("vessel-cpa-list");

  // Application state keyed by MMSI (no full-map redraws)
  const vesselMarkers = new Map();
  let latestVesselsByMmsi = new Map();
  let latestAlerts = [];
  let selectedMmsi = null;
  let localSocketConnected = false;
  let backendStatus = "reconnecting";
  let backendStatusDetail = "Connecting to server...";
  let isProgrammaticMove = false;
  let isUpdatingBbox = false;
  let hasSyncedInitialBbox = false;

  function buildVesselIcon(vessel, isAlert, isSelected) {
    const angle = resolveRotation(vessel);
    const alertClass = isAlert ? "is-alert" : "";
    const selectedClass = isSelected ? "is-selected" : "";

    const html = `
      <div class="vessel-marker-wrap ${alertClass} ${selectedClass}">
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

  function syncVesselMarkers(vessels, alertMmsiSet) {
    const activeMmsis = new Set();

    for (const vessel of vessels) {
      const mmsi = vessel.mmsi;
      activeMmsis.add(mmsi);
      const isAlert = alertMmsiSet.has(mmsi);
      const isSelected = mmsi === selectedMmsi;
      const rotation = resolveRotation(vessel);

      let marker = vesselMarkers.get(mmsi);
      if (!marker) {
        marker = L.marker([vessel.lat, vessel.lon], {
          icon: buildVesselIcon(vessel, isAlert, isSelected),
          riseOnHover: true,
        });

        marker.bindTooltip(`${vessel.name} (${vessel.sog.toFixed(1)} kt)`, {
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
        marker.setTooltipContent(`${vessel.name} (${vessel.sog.toFixed(1)} kt)`);

        const el = marker.getElement();
        if (el) {
          const wrap = el.querySelector(".vessel-marker-wrap");
          const glyph = el.querySelector(".vessel-glyph");
          if (wrap) {
            wrap.classList.toggle("is-alert", isAlert);
            wrap.classList.toggle("is-selected", isSelected);
          }
          if (glyph) {
            glyph.style.transform = `rotate(${rotation}deg)`;
          }
        }
      }

      marker.setZIndexOffset(isSelected ? 1000 : isAlert ? 500 : 0);
    }

    // Remove pruned/stale markers
    for (const [mmsi, marker] of vesselMarkers.entries()) {
      if (!activeMmsis.has(mmsi)) {
        map.removeLayer(marker);
        vesselMarkers.delete(mmsi);
        if (selectedMmsi === mmsi) {
          closeTelemetryPanel();
        }
      }
    }
  }

  function renderCpaLines(alerts) {
    cpaLayerGroup.clearLayers();
    if (!toggleCpaEl.checked || !alerts.length) {
      return;
    }

    for (const alert of alerts) {
      // Dashed amber-red line linking the converging pair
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

      // Projected tracks to CPA point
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

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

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
    latestVesselsByMmsi.clear();
    latestAlerts = [];
    cpaLayerGroup.clearLayers();
    closeTelemetryPanel();
    vesselCountEl.textContent = "0";
    alertCountEl.textContent = "0";
    alertCountEl.classList.remove("alert-active");
    alertCountEl.classList.add("alert-zero");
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

  function handleSnapshot(snapshot) {
    const vessels = Array.isArray(snapshot.vessels) ? snapshot.vessels : [];
    const alerts = Array.isArray(snapshot.alerts) ? snapshot.alerts : [];

    backendStatus = snapshot.connection_status || "reconnecting";
    backendStatusDetail = snapshot.status_detail || "";
    updateConnectionHud();

    if (snapshot.bbox) {
      syncActiveBboxUI(snapshot.bbox);
      if (!hasSyncedInitialBbox) {
        hasSyncedInitialBbox = true;
        const presetKey = matchPresetKey(snapshot.bbox);
        if (presetKey !== "gulf") {
          fitMapToRegion(snapshot.bbox, PRESET_REGIONS[presetKey]);
        }
      }
    }

    modeBadgeEl.classList.toggle("hidden", !snapshot.mock_mode);
    vesselCountEl.textContent = String(snapshot.vessel_count ?? vessels.length);

    alertCountEl.textContent = String(alerts.length);
    alertCountEl.classList.toggle("alert-active", alerts.length > 0);
    alertCountEl.classList.toggle("alert-zero", alerts.length === 0);

    const attributions = Array.isArray(snapshot.attributions)
      ? snapshot.attributions
      : [];
    if (attributions.length > 0) {
      aisAttributionEl.textContent = `AIS Source: ${attributions.join(" | ")}`;
    } else if (snapshot.mock_mode) {
      aisAttributionEl.textContent = "AIS Source: Simulated Gulf AIS Feed (MOCK_MODE=true)";
    }

    latestVesselsByMmsi = new Map(vessels.map((v) => [v.mmsi, v]));
    latestAlerts = alerts;

    const alertMmsiSet = new Set();
    for (const alert of alerts) {
      alertMmsiSet.add(alert.mmsi_a);
      alertMmsiSet.add(alert.mmsi_b);
    }

    syncVesselMarkers(vessels, alertMmsiSet);
    renderCpaLines(alerts);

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
        }
      } catch (err) {
        console.error("Failed to parse AIS snapshot:", err);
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

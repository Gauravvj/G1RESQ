import React, { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import {
  bookDispatch,
  fetchAmbulances,
  fetchDispatches,
  fetchHospitals,
  fetchRoads,
  isUnreachable,
  listReports,
  overrideTriage,
  stepDispatch,
  suggestDispatch,
} from "./api";
import { onLiveEvent } from "./live";

const URGENCY_COLOR = {
  critical: "#dc2626",
  high: "#ea580c",
  medium: "#ca8a04",
  low: "#16a34a",
};

const DEFAULT_CENTER = [28.6139, 77.209];

const ROAD_WEIGHT = [4, 3.5, 3, 2, 1.2];

// Report text comes from strangers: never let it become HTML.
function esc(value) {
  const el = document.createElement("span");
  el.textContent = value ?? "";
  return el.innerHTML;
}

function tag(html, background, radius) {
  return L.divIcon({
    className: "map-tag",
    iconSize: null,
    html: `<div style="background:${background};border-radius:${radius}">${html}</div>`,
  });
}

function hasLocation(r) {
  return r?.latitude != null && r?.longitude != null;
}

function routeLabel(type) {
  return type === "road" ? "by road" : "straight-line estimate, not a road route";
}

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export default function LiveMapView({ user, wsStatus }) {
  const mapEl = useRef(null);
  const mapRef = useRef(null);
  const layerRef = useRef(null);

  const [hospitals, setHospitals] = useState([]);
  const [ambulances, setAmbulances] = useState([]);
  const [dispatches, setDispatches] = useState([]);
  const [reports, setReports] = useState([]);

  const [selectedReportId, setSelectedReportId] = useState("");
  const [suggestion, setSuggestion] = useState(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [tileOffline, setTileOffline] = useState(!navigator.onLine);
  const [picking, setPicking] = useState(false);
  const roadsRef = useRef(null);

  const isStaff = user && (user.role === "responder" || user.role === "coordinator");

  async function refreshAll() {
    try {
      const [hData, aData, dData] = await Promise.all([
        fetchHospitals(),
        fetchAmbulances(),
        isStaff ? fetchDispatches() : { dispatches: [] },
      ]);
      const hList = hData.hospitals || [];
      const aList = aData.ambulances || [];
      setHospitals(hList);
      setAmbulances(aList);
      setDispatches(dData.dispatches || []);
      localStorage.setItem("g1resq_cached_hospitals", JSON.stringify(hList));
      localStorage.setItem("g1resq_cached_ambulances", JSON.stringify(aList));
      if (isStaff) {
        const rData = await listReports();
        setReports(rData);
        if (!selectedReportId && rData.length > 0) {
          const active = rData.find((r) => r.status !== "resolved" && r.status !== "dispatched") || rData[0];
          setSelectedReportId(active.id);
        }
      }
    } catch (err) {
      // Offline fallback: load last cached simulated hospitals & ambulances
      try {
        const ch = JSON.parse(localStorage.getItem("g1resq_cached_hospitals") || "[]");
        const ca = JSON.parse(localStorage.getItem("g1resq_cached_ambulances") || "[]");
        if (ch.length) setHospitals(ch);
        if (ca.length) setAmbulances(ca);
      } catch {
        // ignore cache parse errors
      }
      setStatusMsg(
        isUnreachable(err)
          ? "The server cannot be reached. Showing the last saved simulated ambulances and hospitals."
          : `Error: ${err.message}`
      );
    }
  }

  const refreshRef = useRef(refreshAll);
  refreshRef.current = refreshAll;

  useEffect(() => {
    refreshAll();
  }, [isStaff, wsStatus === "connected"]);

  useEffect(() => {
    let timer = null;   // several events in a row need only one refresh
    const off = onLiveEvent((msg) => {
      if (msg.event === "ready") return;
      clearTimeout(timer);
      timer = setTimeout(() => refreshRef.current(), 150);
    });
    return () => {
      off();
      clearTimeout(timer);
    };
  }, []);

  // Initialize Leaflet map once (with offline grid layer underneath OSM tiles)
  useEffect(() => {
    if (!mapEl.current || mapRef.current) return;
    // Leaflet crashes if the page is left during an animated zoom
    const map = L.map(mapEl.current, { zoomAnimation: false }).setView(DEFAULT_CENTER, 12);

    const OfflineGrid = L.GridLayer.extend({
      createTile() {
        const tile = document.createElement("canvas");
        const size = this.getTileSize();
        tile.width = size.x;
        tile.height = size.y;
        const ctx = tile.getContext("2d");
        ctx.fillStyle = "#e2e8f0";
        ctx.fillRect(0, 0, size.x, size.y);
        ctx.strokeStyle = "#cbd5e1";
        ctx.strokeRect(0, 0, size.x, size.y);
        return tile;
      },
    });
    new OfflineGrid().addTo(map);

    const tiles = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 18,
      crossOrigin: true,   // otherwise the service worker cannot store the tiles
    });
    tiles.on("tileerror", () => setTileOffline(true));
    tiles.on("tileload", () => setTileOffline(false));
    tiles.addTo(map);
    layerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Without map tiles, draw the main roads stored on our own server
  useEffect(() => {
    if (!tileOffline || roadsRef.current) return;
    roadsRef.current = "loading";
    fetchRoads()
      .then((data) => {
        if (!mapRef.current) return;
        const renderer = L.canvas({ pane: "tilePane" });
        const byClass = data.classes.map(() => []);
        data.edges.forEach(([, , cls, , flat]) => {
          const pts = [];
          for (let i = 0; i < flat.length; i += 2) pts.push([flat[i], flat[i + 1]]);
          byClass[cls].push(pts);
        });
        const group = L.layerGroup();
        byClass.forEach((lines, cls) =>
          L.polyline(lines, {
            renderer, color: cls < 3 ? "#f59e0b" : "#94a3b8", weight: ROAD_WEIGHT[cls], interactive: false,
          }).addTo(group)
        );
        roadsRef.current = group;
        group.addTo(mapRef.current);
        mapRef.current.attributionControl.addAttribution("Roads &copy; OpenStreetMap contributors");
      })
      .catch(() => {
        roadsRef.current = null;
      });
  }, [tileOffline]);

  // Let staff place a report that arrived without a location
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !picking) return;
    const onClick = async (e) => {
      setPicking(false);
      try {
        await overrideTriage(selectedReportId, {
          latitude: Number(e.latlng.lat.toFixed(6)),
          longitude: Number(e.latlng.lng.toFixed(6)),
        });
        setStatusMsg("Location saved.");
        await refreshAll();
      } catch (err) {
        setStatusMsg(`Error: ${err.message}`);
      }
    };
    map.getContainer().style.cursor = "crosshair";
    map.on("click", onClick);
    return () => {
      map.getContainer().style.cursor = "";
      map.off("click", onClick);
    };
  }, [picking, selectedReportId]);

  // Re-draw markers and routes whenever data changes
  useEffect(() => {
    const group = layerRef.current;
    if (!group) return;
    group.clearLayers();

    // 1. Hospitals (SIMULATED)
    hospitals.forEach((h) => {
      const icon = tag(`H ${Number(h.available_beds)} beds`, "#0f766e", "4px");
      L.marker([h.latitude, h.longitude], { icon })
        .bindPopup(
          `<strong>${esc(h.name)}</strong><br/><em>SIMULATED DATA</em><br/>Beds: ${h.available_beds}/${h.total_beds} (ICU: ${h.icu_available})<br/>${esc(h.trauma_level)}`
        )
        .addTo(group);
    });

    // 2. Ambulances (SIMULATED)
    ambulances.forEach((a) => {
      const bg = a.status === "available" ? "#0284c7" : "#7c3aed";
      const icon = tag(esc(a.callsign), bg, "999px");
      L.marker([a.latitude, a.longitude], { icon })
        .bindPopup(
          `<strong>${esc(a.callsign)}</strong><br/><em>SIMULATED TELEMETRY</em><br/>Status: ${esc(a.status)}`
        )
        .addTo(group);
    });

    // 3. Incidents
    reports.filter(hasLocation).filter((r) => r.status !== "resolved").forEach((r) => {
      L.circleMarker([r.latitude, r.longitude], {
        radius: 9,
        color: "#ffffff",
        weight: 2,
        fillColor: URGENCY_COLOR[r.urgency] || "#64748b",
        fillOpacity: 0.9,
      })
        .bindPopup(
          `<strong>${esc(r.id)}</strong> (${esc(r.urgency || "pending")})<br/>${esc(r.text.slice(0, 90))}<br/>Status: ${esc(r.status)}`
        )
        .addTo(group);
    });

    // 4. Suggested route preview (dashed)
    if (suggestion?.route?.length) {
      L.polyline(suggestion.route, {
        color: "#0284c7",
        weight: 4,
        dashArray: "6, 6",
      }).addTo(group);
    }

    // 5. Active dispatches (solid purple)
    dispatches
      .filter((d) => d.status !== "arrived_hospital")
      .forEach((d) => {
        if (d.route?.length) {
          L.polyline(d.route, { color: "#7c3aed", weight: 4 }).addTo(group);
        }
      });
  }, [hospitals, ambulances, reports, dispatches, suggestion]);

  async function handleSuggest() {
    if (!selectedReportId) return;
    setStatusMsg("");
    try {
      const res = await suggestDispatch(selectedReportId);
      setSuggestion(res);
      setStatusMsg(
        `Suggested: ${res.ambulance.callsign} → ${res.hospital.name} (${res.distance_km} km ${routeLabel(res.route_type)}, at the scene in ~${res.eta_incident_min} min, hospital ~${res.eta_min} min)`
      );
      mapRef.current?.fitBounds(L.latLngBounds(res.route), { padding: [40, 40] });
    } catch (err) {
      if (!isUnreachable(err)) {
        setStatusMsg(`Error: ${err.message}`);
        return;
      }
      // Offline client-side straight-line fallback using cached simulated resources
      const rep = reports.find((r) => r.id === selectedReportId);
      const availAmb = ambulances.filter((a) => a.status === "available");
      const availHosp = hospitals.filter((h) => h.available_beds > 0);
      if (hasLocation(rep) && availAmb.length && availHosp.length) {
        const iLat = rep.latitude;
        const iLng = rep.longitude;
        const nearAmb = availAmb.reduce((best, a) =>
          haversineKm(a.latitude, a.longitude, iLat, iLng) <
          haversineKm(best.latitude, best.longitude, iLat, iLng)
            ? a
            : best
        );
        const nearHosp = availHosp.reduce((best, h) =>
          haversineKm(iLat, iLng, h.latitude, h.longitude) <
          haversineKm(iLat, iLng, best.latitude, best.longitude)
            ? h
            : best
        );
        const km = Number(
          (
            haversineKm(nearAmb.latitude, nearAmb.longitude, iLat, iLng) +
            haversineKm(iLat, iLng, nearHosp.latitude, nearHosp.longitude)
          ).toFixed(2)
        );
        const eta = Math.max(2, Math.round((km / 25) * 60));
        setSuggestion({
          simulated: true,
          ambulance: nearAmb,
          hospital: nearHosp,
          distance_km: km,
          eta_min: eta,
          route: [
            [nearAmb.latitude, nearAmb.longitude],
            [iLat, iLng],
            [nearHosp.latitude, nearHosp.longitude],
          ],
        });
        setStatusMsg(
          `OFFLINE ESTIMATE (straight-line, cached simulated units): ${nearAmb.callsign} → ${nearHosp.name} (${km} km, ~${eta} min)`
        );
      } else {
        setStatusMsg(`Error: ${err.message}`);
      }
    }
  }

  async function handleBook() {
    if (!selectedReportId) return;
    setStatusMsg("");
    try {
      const res = await bookDispatch({
        report_id: selectedReportId,
        ambulance_id: suggestion?.ambulance?.id || null,
        hospital_id: suggestion?.hospital?.id || null,
      });
      setSuggestion(null);
      setStatusMsg(
        `Booked ${res.dispatch.ambulance_id} (SIMULATED) for ${selectedReportId} · at the scene in ~${res.dispatch.eta_incident_min} min (${routeLabel(res.dispatch.route_type)})`
      );
      await refreshAll();
    } catch (err) {
      setStatusMsg(`Error: ${err.message}`);
    }
  }

  async function handleStep(d) {
    try {
      const res = await stepDispatch(d.id, Math.ceil(d.route.length / 10));
      setStatusMsg(
        `${res.ambulance.callsign} moved to (${res.ambulance.latitude}, ${res.ambulance.longitude}) · ${res.dispatch.status}`
      );
      await refreshAll();
    } catch (err) {
      setStatusMsg(`Error: ${err.message}`);
    }
  }

  const selected = reports.find((r) => r.id === selectedReportId);
  const canBook =
    hasLocation(selected) &&
    selected.status !== "resolved" &&
    !dispatches.some((d) => d.report_id === selectedReportId && d.status !== "arrived_hospital");
  const activeDispatches = dispatches.filter((d) => d.status !== "arrived_hospital");

  return (
    <div className="staff-wrap">
      <div className="sim-banner">
        <strong>SIMULATED RESOURCE DATA:</strong> Ambulance locations, live
        tracking, route ETAs, and hospital bed availability are{" "}
        <strong>simulated</strong> for local demonstration and planning.
      </div>

      {tileOffline && (
        <div className="notice" style={{ marginBottom: "0.85rem" }}>
          Map tiles are unavailable. Showing main roads stored on this system (central Delhi only).
        </div>
      )}

      <div className="map-grid">
        <section className="card" style={{ padding: "0.75rem" }}>
          <div ref={mapEl} className="leaflet-box" />
        </section>

        <section className="card">
          <h2>Dispatch & Route Suggestion</h2>
          {!isStaff ? (
            <p className="meta">
              Sign in on the <strong>Staff Dashboard</strong> tab as{" "}
              <code>responder1</code> or <code>coordinator1</code> to suggest
              routes and book simulated ambulances.
            </p>
          ) : (
            <>
              <label>Select Incident</label>
              <select
                value={selectedReportId}
                onChange={(e) => {
                  setSelectedReportId(e.target.value);
                  setSuggestion(null);
                }}
              >
                <option value="">-- Choose a report --</option>
                {reports.map((r) => (
                  <option key={r.id} value={r.id}>
                    [{r.urgency || "pending"}] {r.id} — {r.text.slice(0, 42)}
                  </option>
                ))}
              </select>

              <div className="row" style={{ marginTop: "0.75rem" }}>
                <button
                  className="btn btn-secondary btn-sm"
                  onClick={handleSuggest}
                  disabled={!canBook}
                >
                  Suggest Route
                </button>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={handleBook}
                  disabled={!canBook}
                >
                  Book Ambulance (Simulated)
                </button>
              </div>

              {selected && !hasLocation(selected) && (
                <div className="error">
                  This report has no location{selected.location_text ? ` (citizen wrote: "${selected.location_text}")` : ""}.
                  Set it before booking.{" "}
                  <button className="btn btn-secondary btn-sm" onClick={() => setPicking(true)}>
                    {picking ? "Click the place on the map" : "Set location on map"}
                  </button>
                </div>
              )}

              {statusMsg && (
                <div className="meta" style={{ marginTop: "0.6rem", color: "#0f172a" }}>
                  {statusMsg}
                </div>
              )}

              {activeDispatches.length > 0 && (
                <div style={{ marginTop: "1rem" }}>
                  <h3 style={{ fontSize: "0.95rem", margin: "0 0 0.4rem" }}>
                    Active Simulated Dispatches
                  </h3>
                  {activeDispatches.map((d) => (
                    <div className="report-item" key={d.id}>
                      <div className="row" style={{ justifyContent: "space-between" }}>
                        <strong>{d.ambulance_id}</strong>
                        <span className="pill-override">SIMULATED · {d.status}</span>
                      </div>
                      <div className="meta">
                        Report: {d.report_id} → {d.hospital_id} ({d.distance_km} km, {routeLabel(d.route_type)}, ~{d.eta_min} min total)
                      </div>
                      <button
                        className="btn btn-secondary btn-sm"
                        style={{ marginTop: "0.4rem" }}
                        onClick={() => handleStep(d)}
                      >
                        Skip ahead (simulation)
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          <h3 style={{ fontSize: "0.95rem", margin: "1.1rem 0 0.4rem" }}>
            Hospitals & Bed Availability (Simulated)
          </h3>
          <div className="table-scroll">
            <table className="hosp-table">
              <thead>
                <tr>
                  <th>Hospital (SIM)</th>
                  <th>Beds</th>
                  <th>ICU</th>
                  <th>Trauma</th>
                </tr>
              </thead>
              <tbody>
                {hospitals.map((h) => (
                  <tr key={h.id}>
                    <td>{h.name}</td>
                    <td>
                      <strong>{h.available_beds}</strong>/{h.total_beds}
                    </td>
                    <td>{h.icu_available}</td>
                    <td>{h.trauma_level}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}

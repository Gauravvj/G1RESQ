import React, { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import {
  bookDispatch,
  fetchAmbulances,
  fetchDispatches,
  fetchHospitals,
  listReports,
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
          const active = rData.find((r) => r.status !== "resolved") || rData[0];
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
      setStatusMsg(`Offline cache active (${err.message})`);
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
    const map = L.map(mapEl.current).setView(DEFAULT_CENTER, 12);

    const OfflineGrid = L.GridLayer.extend({
      createTile(coords) {
        const tile = document.createElement("canvas");
        const size = this.getTileSize();
        tile.width = size.x;
        tile.height = size.y;
        const ctx = tile.getContext("2d");
        ctx.fillStyle = "#e2e8f0";
        ctx.fillRect(0, 0, size.x, size.y);
        ctx.strokeStyle = "#cbd5e1";
        ctx.strokeRect(0, 0, size.x, size.y);
        ctx.fillStyle = "#64748b";
        ctx.font = "10px monospace";
        ctx.fillText(`z${coords.z} (${coords.x},${coords.y})`, 8, 18);
        return tile;
      },
    });
    new OfflineGrid().addTo(map);

    const tiles = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 18,
    });
    tiles.on("tileerror", () => setTileOffline(true));
    tiles.on("load", () => setTileOffline(false));
    tiles.addTo(map);
    layerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Re-draw markers and routes whenever data changes
  useEffect(() => {
    const group = layerRef.current;
    if (!group) return;
    group.clearLayers();

    // 1. Hospitals (SIMULATED)
    hospitals.forEach((h) => {
      const icon = L.divIcon({
        className: "sim-marker-hosp",
        html: `<div style="background:#0f766e;color:#fff;padding:2px 6px;border-radius:4px;font-size:11px;font-weight:700;white-space:nowrap;border:1px solid #fff;">H ${h.available_beds} beds</div>`,
      });
      L.marker([h.latitude, h.longitude], { icon })
        .bindPopup(
          `<strong>${h.name}</strong><br/><em>SIMULATED DATA</em><br/>Beds: ${h.available_beds}/${h.total_beds} (ICU: ${h.icu_available})<br/>${h.trauma_level}`
        )
        .addTo(group);
    });

    // 2. Ambulances (SIMULATED)
    ambulances.forEach((a) => {
      const bg = a.status === "available" ? "#0284c7" : "#7c3aed";
      const icon = L.divIcon({
        className: "sim-marker-amb",
        html: `<div style="background:${bg};color:#fff;padding:2px 6px;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap;border:2px solid #fff;">${a.callsign}</div>`,
      });
      L.marker([a.latitude, a.longitude], { icon })
        .bindPopup(
          `<strong>${a.callsign}</strong><br/><em>SIMULATED TELEMETRY</em><br/>Status: ${a.status}`
        )
        .addTo(group);
    });

    // 3. Incidents
    reports.forEach((r) => {
      const lat = r.latitude ?? DEFAULT_CENTER[0];
      const lng = r.longitude ?? DEFAULT_CENTER[1];
      const color = URGENCY_COLOR[r.urgency] || "#64748b";
      L.circleMarker([lat, lng], {
        radius: 9,
        color: "#ffffff",
        weight: 2,
        fillColor: color,
        fillOpacity: 0.9,
      })
        .bindPopup(
          `<strong>${r.id}</strong> (${r.urgency || "pending"})<br/>${r.text.slice(0, 90)}<br/>Status: ${r.status}${r.latitude == null ? "<br/><em>Approx. default pin (no GPS)</em>" : ""}`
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
        `Suggested: ${res.ambulance.callsign} → ${res.hospital.name} (${res.distance_km} km, ~${res.eta_min} min)`
      );
    } catch (err) {
      // Offline client-side straight-line fallback using cached simulated resources
      const rep = reports.find((r) => r.id === selectedReportId);
      const availAmb = ambulances.filter((a) => a.status === "available");
      const availHosp = hospitals.filter((h) => h.available_beds > 0);
      if (rep && availAmb.length && availHosp.length) {
        const iLat = rep.latitude ?? DEFAULT_CENTER[0];
        const iLng = rep.longitude ?? DEFAULT_CENTER[1];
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
        const eta = Math.max(2, Math.round((km / 35) * 60));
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
        `Booked ${res.dispatch.ambulance_id} (SIMULATED) for ${selectedReportId} · ETA ~${res.dispatch.eta_min} min`
      );
      await refreshAll();
    } catch (err) {
      setStatusMsg(`Error: ${err.message}`);
    }
  }

  async function handleStep(dispatchId) {
    try {
      const res = await stepDispatch(dispatchId);
      setStatusMsg(
        `${res.ambulance.callsign} moved to (${res.ambulance.latitude}, ${res.ambulance.longitude}) · ${res.dispatch.status}`
      );
      await refreshAll();
    } catch (err) {
      setStatusMsg(`Error: ${err.message}`);
    }
  }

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
          Map tiles unavailable offline — pins, simulated units, and routes remain visible on the local canvas.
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
                  disabled={!selectedReportId}
                >
                  Suggest Route
                </button>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={handleBook}
                  disabled={!selectedReportId}
                >
                  Book Ambulance (Simulated)
                </button>
              </div>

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
                        Report: {d.report_id} → {d.hospital_id} ({d.distance_km} km, ~{d.eta_min} min)
                      </div>
                      <button
                        className="btn btn-secondary btn-sm"
                        style={{ marginTop: "0.4rem" }}
                        onClick={() => handleStep(d.id)}
                      >
                        Step Ambulance Tracking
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

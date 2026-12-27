import React, { useEffect, useRef, useState } from "react";
import {
  fetchMe,
  fetchReport,
  getStoredToken,
  isUnreachable,
  login,
  setStoredToken,
  STAFF_CACHE_KEY,
  submitReport,
  uploadAudioTranscribe,
  uploadPhoto,
} from "./api";
import { onLiveEvent, startLive, subscribe } from "./live";
import StaffDashboard from "./StaffDashboard";
import LiveMapView from "./LiveMapView";
import {
  listOfflineReports,
  removeOfflineReport,
  saveOfflineReport,
  syncOutbox,
} from "./offlineQueue";

const TRACKED_KEY = "g1resq_tracked_ids";
const USER_KEY = "g1resq_user";
const REPORTS_KEY = "g1resq_tracked_reports";
const MAX_MEDIA = 5;

function readJson(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    return fallback;
  }
}

// Phone photos can be over 10 MB; 1600 px is plenty for staff and for the AI.
async function shrinkPhoto(file) {
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bmp.width * scale);
    canvas.height = Math.round(bmp.height * scale);
    canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((ok) => canvas.toBlob(ok, "image/jpeg", 0.85));
    if (blob) return { blob, name: "photo.jpg" };
  } catch {
    // Unknown format: send the original and let the server decide
  }
  return { blob: file, name: file.name };
}

const STATUS_TEXT = {
  pending_ai: "Received, waiting for assessment",
  triaged: "Assessed, waiting for a responder",
  in_progress: "A responder is handling it",
  dispatched: "Ambulance assigned",
  resolved: "Closed",
};

const AI_TEXT = {
  queued: "waiting",
  processing: "working",
  done: "done",
  failed: "unavailable, a person will review this",
};

function newClientId() {
  // randomUUID only exists on HTTPS or localhost
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
}

function loadTrackedIds() {
  try {
    return JSON.parse(localStorage.getItem(TRACKED_KEY) || "[]");
  } catch {
    return [];
  }
}

function saveTrackedIds(ids) {
  localStorage.setItem(TRACKED_KEY, JSON.stringify(ids.slice(0, 20)));
}

export default function App() {
  const [text, setText] = useState("");
  const [reporterName, setReporterName] = useState("");
  const [locationText, setLocationText] = useState("");
  const [coords, setCoords] = useState(null);
  const [gpsStatus, setGpsStatus] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [attachments, setAttachments] = useState([]);
  const [mediaStatus, setMediaStatus] = useState("");
  const [recording, setRecording] = useState(false);
  const mediaRecorderRef = useRef(null);
  const audioChunksRef = useRef([]);
  const attachmentsRef = useRef([]);

  const [trackedIds, setTrackedIds] = useState(loadTrackedIds);
  const [reports, setReports] = useState(() => readJson(REPORTS_KEY, {}));
  const trackedRef = useRef(trackedIds);
  trackedRef.current = trackedIds;
  const [lookupId, setLookupId] = useState("");
  const [lookupError, setLookupError] = useState("");

  const [wsStatus, setWsStatus] = useState("connecting");
  const [isOnline, setIsOnline] = useState(navigator.onLine);
  const [offlineOutbox, setOfflineOutbox] = useState([]);
  const [syncMsg, setSyncMsg] = useState("");
  const [view, setView] = useState("citizen"); // "citizen" | "staff" | "map"
  const [user, setUser] = useState(null);
  const [showLogin, setShowLogin] = useState(false);
  const [loginUser, setLoginUser] = useState("citizen1");
  const [loginPass, setLoginPass] = useState("citizen123");
  const [loginError, setLoginError] = useState("");

  function changeUser(u) {
    setUser(u);
    if (u) localStorage.setItem(USER_KEY, JSON.stringify(u));
    else {
      localStorage.removeItem(USER_KEY);
      localStorage.removeItem(STAFF_CACHE_KEY);   // other people's reports leave with the login
    }
  }

  // Restore session. Offline we keep the last known user; the server still checks every request.
  useEffect(() => {
    if (!getStoredToken()) return;
    fetchMe()
      .then(changeUser)
      .catch((err) => {
        if (isUnreachable(err)) {
          setUser(readJson(USER_KEY, null));
        } else {
          setStoredToken("");
          changeUser(null);
        }
      });
  }, []);

  function refreshTracked() {
    trackedRef.current.forEach((id) => {
      fetchReport(id)
        .then((rep) => setReports((prev) => ({ ...prev, [rep.id]: rep })))
        .catch(() => {});
    });
  }

  // Load initial tracked reports + offline outbox
  useEffect(() => {
    listOfflineReports().then(setOfflineOutbox).catch(() => {});
    refreshTracked();
  }, []);

  async function runSync() {
    let result;
    try {
      result = await syncOutbox({
        uploadAudio: uploadAudioTranscribe, uploadPhoto, submitReport, isUnreachable,
      });
    } finally {
      setOfflineOutbox(await listOfflineReports());
    }
    const { synced } = result;
    if (synced.length > 0) {
      const newIds = synced.map((r) => r.id);
      setTrackedIds((prev) => {
        const merged = [...newIds, ...prev.filter((id) => !newIds.includes(id))];
        saveTrackedIds(merged);
        return merged;
      });
      setReports((prev) => ({ ...prev, ...Object.fromEntries(synced.map((r) => [r.id, r])) }));
      setSyncMsg(synced.length === 1 ? "Report sent." : `${synced.length} saved reports sent.`);
    }
    return result;
  }
  const syncRef = useRef(runSync);
  syncRef.current = runSync;

  // Saved reports are retried when the app opens, on reconnect, and every 15 s
  useEffect(() => {
    const go = () => syncRef.current().catch(() => {});
    go();
    const t = setInterval(async () => {
      if ((await listOfflineReports().catch(() => [])).length) go();
    }, 15000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    const keep = trackedIds.slice(0, 20).filter((id) => reports[id]).map((id) => [id, reports[id]]);
    localStorage.setItem(REPORTS_KEY, JSON.stringify(Object.fromEntries(keep)));
  }, [reports, trackedIds]);

  // Online / offline detection + auto-sync on reconnect
  useEffect(() => {
    const onOnline = () => {
      setIsOnline(true);
      syncRef.current().catch(() => {});
    };
    const onOffline = () => setIsOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  // Live updates, reconnecting by itself. After a gap, fetch what was missed.
  useEffect(
    () =>
      startLive((status) => {
        setWsStatus(status);
        if (status === "connected") {
          refreshTracked();
          syncRef.current().catch(() => {});
        }
      }),
    []
  );

  useEffect(
    () =>
      onLiveEvent((msg) => {
        if (msg.event !== "report.updated") return;
        const rep = msg.data;
        if (!trackedRef.current.includes(rep.id)) return;
        // Updates carry no attachments, so keep the ones we have
        setReports((prev) => ({ ...prev, [rep.id]: { ...prev[rep.id], ...rep } }));
      }),
    []
  );

  useEffect(() => {
    subscribe(getStoredToken(), trackedIds);
  }, [trackedIds, user]);

  // Safety net while live updates are down
  useEffect(() => {
    if (wsStatus === "connected") return;
    const t = setInterval(refreshTracked, 10000);
    return () => clearInterval(t);
  }, [wsStatus]);

  function handleCaptureGPS() {
    if (!navigator.geolocation) {
      setGpsStatus("Geolocation is not supported by this browser.");
      return;
    }
    setGpsStatus("Locating...");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setCoords({
          lat: Number(pos.coords.latitude.toFixed(6)),
          lng: Number(pos.coords.longitude.toFixed(6)),
          accuracy: Math.round(pos.coords.accuracy),
        });
        setGpsStatus(`Captured (±${Math.round(pos.coords.accuracy)} m)`);
      },
      (err) => {
        setGpsStatus(`GPS unavailable (${err.message}). Enter location manually.`);
      },
      { enableHighAccuracy: true, timeout: 8000 }
    );
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitError("");
    if (!text.trim() && attachments.length === 0) {
      setSubmitError("Please describe the emergency, or add a voice message or photo.");
      return;
    }
    setSubmitting(true);
    setSyncMsg("");
    const item = {
      client_id: newClientId(),
      text: text.trim(),
      reporter_name: reporterName.trim() || null,
      location_text: locationText.trim() || null,
      latitude: coords?.lat ?? null,
      longitude: coords?.lng ?? null,
      media: attachments.map(({ url, ...m }) => m),
      created_at: new Date().toISOString(),
    };
    try {
      // Save on the device first, then send: closing the page cannot lose it
      await saveOfflineReport(item);
      attachmentsRef.current = [];
      attachments.forEach((a) => URL.revokeObjectURL(a.url));
      setText("");
      setLocationText("");
      setAttachments([]);
      setMediaStatus("");
      await runSync();
      // A sync that was already running may have missed the new report
      if ((await listOfflineReports()).some((i) => i.client_id === item.client_id && !i.error)) await runSync();
      if ((await listOfflineReports()).some((i) => i.client_id === item.client_id && !i.error)) {
        setSyncMsg(
          "The server cannot be reached. Your report is saved on this device and will be sent automatically. If life is at risk, also call your local emergency number."
        );
      }
    } catch (err) {
      setSubmitError(`Could not save or send the report: ${err.message}. Please call your local emergency number.`);
    } finally {
      setSubmitting(false);
    }
  }

  async function resolveFailed(item, retry) {
    if (retry) await saveOfflineReport({ ...item, error: undefined });
    else await removeOfflineReport(item.client_id);
    await runSync();
  }

  function addAttachment(kind, blob, name) {
    const att = { key: newClientId(), kind, blob, name, url: URL.createObjectURL(blob) };
    attachmentsRef.current = [...attachmentsRef.current, att];
    setAttachments(attachmentsRef.current);
    return att.key;
  }

  function removeAttachment(key) {
    attachmentsRef.current = attachmentsRef.current.filter((a) => a.key !== key);
    setAttachments(attachmentsRef.current);
  }

  async function handleToggleRecording() {
    if (recording) {
      mediaRecorderRef.current?.stop();
      setRecording(false);
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setMediaStatus("Microphone recording is unavailable in this browser. Upload an audio file instead.");
      return;
    }
    setMediaStatus("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      audioChunksRef.current = [];
      recorder.ondataavailable = (evt) => {
        if (evt.data.size > 0) audioChunksRef.current.push(evt.data);
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        // Safari records mp4, Chrome and Firefox webm or ogg
        const type = (recorder.mimeType || "audio/webm").split(";")[0];
        const ext = { "audio/mp4": "m4a", "audio/ogg": "ogg" }[type] || "webm";
        const blob = new Blob(audioChunksRef.current, { type });
        await handleAudioFile(new File([blob], `voice_${Date.now()}.${ext}`, { type }));
      };
      mediaRecorderRef.current = recorder;
      recorder.start();
      setRecording(true);
      setMediaStatus("Recording... click 'Stop Recording' when done.");
    } catch (err) {
      setMediaStatus(`Microphone error: ${err.message}`);
    }
  }

  async function handleAudioFile(file) {
    if (!file) return;
    if (attachmentsRef.current.length >= MAX_MEDIA) {
      setMediaStatus(`At most ${MAX_MEDIA} attachments.`);
      return;
    }
    const key = addAttachment("audio", file, file.name);
    setMediaStatus("Voice attached. Writing down the words... you can already submit.");
    try {
      const res = await uploadAudioTranscribe(file);
      // Submitted or removed in the meantime: leave the new form alone
      if (!attachmentsRef.current.some((a) => a.key === key)) return;
      attachmentsRef.current = attachmentsRef.current.map((a) =>
        a.key === key
          ? { ...a, attachment_id: res.attachment_id, transcript: res.transcript, in_text: Boolean(res.transcript) }
          : a
      );
      setAttachments(attachmentsRef.current);
      if (res.transcript) {
        setText((prev) => `${prev.trim()} ${res.transcript}`.trim());
        setMediaStatus(`Transcribed (${res.language}). Please check the text above, it can contain mistakes.`);
      } else {
        setMediaStatus(
          res.transcribe_error
            ? "Voice attached. Automatic transcription is unavailable, staff will listen to it."
            : "Voice attached. No speech was recognised."
        );
      }
    } catch (err) {
      if (!attachmentsRef.current.some((a) => a.key === key)) return;
      if (isUnreachable(err)) {
        setMediaStatus("Voice saved on this device. It will be sent and transcribed when the server is reachable.");
      } else {
        removeAttachment(key);
        setMediaStatus(`Voice error: ${err.message}`);
      }
    }
  }

  async function handlePhotoFile(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (attachmentsRef.current.length >= MAX_MEDIA) {
      setMediaStatus(`At most ${MAX_MEDIA} attachments.`);
      return;
    }
    const { blob, name } = await shrinkPhoto(file);
    addAttachment("image", blob, name);
    setMediaStatus("Photo attached. The AI describes it for staff after you submit.");
  }

  async function handleLookup(e) {
    e.preventDefault();
    setLookupError("");
    const id = lookupId.trim();
    if (!id) return;
    try {
      const rep = await fetchReport(id);
      const nextIds = [rep.id, ...trackedIds.filter((x) => x !== rep.id)];
      setTrackedIds(nextIds);
      saveTrackedIds(nextIds);
      setReports((prev) => ({ ...prev, [rep.id]: rep }));
      setLookupId("");
    } catch (err) {
      setLookupError(err.message);
    }
  }

  async function handleLogin(e) {
    e.preventDefault();
    setLoginError("");
    try {
      const data = await login(loginUser, loginPass);
      setStoredToken(data.access_token);
      changeUser(data.user);
      setShowLogin(false);
    } catch (err) {
      setLoginError(err.message);
    }
  }

  function handleLogout() {
    setStoredToken("");
    changeUser(null);
  }

  const orderedReports = trackedIds
    .map((id) => reports[id])
    .filter(Boolean);

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <span className="brand-badge">G1RESQ</span>
          <span>Offline-First Disaster Response</span>
        </div>
        <div className="nav-tabs">
          <button
            className={`nav-tab ${view === "citizen" ? "active" : ""}`}
            onClick={() => setView("citizen")}
          >
            Citizen Report
          </button>
          <button
            className={`nav-tab ${view === "staff" ? "active" : ""}`}
            onClick={() => setView("staff")}
          >
            Staff Dashboard
          </button>
          <button
            className={`nav-tab ${view === "map" ? "active" : ""}`}
            onClick={() => setView("map")}
          >
            Live Map & Dispatch
          </button>
        </div>
        <div className="row">
          <span className="status-pill">
            <span className={`dot ${!isOnline ? "warn" : wsStatus === "connected" ? "ok" : "warn"}`} />
            {!isOnline
              ? "Offline Mode"
              : wsStatus === "connected"
              ? "Live Connected"
              : "Server unreachable, retrying..."}
          </span>
          {offlineOutbox.length > 0 && isOnline && (
            <button className="btn btn-secondary btn-sm" onClick={() => runSync().catch(() => {})}>
              Sync {offlineOutbox.length} queued
            </button>
          )}
          {user ? (
            <button className="btn btn-secondary btn-sm" onClick={handleLogout}>
              {user.username} ({user.role}) · Sign out
            </button>
          ) : (
            <button
              className="btn btn-secondary btn-sm"
              onClick={() => setShowLogin((s) => !s)}
            >
              Sign in
            </button>
          )}
        </div>
      </header>

      {showLogin && (
        <div className="container" style={{ gridTemplateColumns: "1fr", marginBottom: 0 }}>
          <form className="card" onSubmit={handleLogin}>
            <h2>Sign in (optional for citizens)</h2>
            <div className="row">
              <div style={{ flex: 1, minWidth: 160 }}>
                <label>Username</label>
                <input
                  value={loginUser}
                  onChange={(e) => setLoginUser(e.target.value)}
                  placeholder="citizen1"
                />
              </div>
              <div style={{ flex: 1, minWidth: 160 }}>
                <label>Password</label>
                <input
                  type="password"
                  value={loginPass}
                  onChange={(e) => setLoginPass(e.target.value)}
                />
              </div>
              <div style={{ alignSelf: "flex-end" }}>
                <button className="btn btn-primary" type="submit">
                  Sign in
                </button>
              </div>
            </div>
            {loginError && <div className="error">{loginError}</div>}
          </form>
        </div>
      )}

      {view === "map" ? (
        <LiveMapView user={user} wsStatus={wsStatus} />
      ) : view === "staff" ? (
        <StaffDashboard user={user} onUserChange={changeUser} wsStatus={wsStatus} />
      ) : (
      <main className="container">
        <section className="card">
          <h2>Report an Emergency</h2>
          <div className="notice">
            AI triage provides decision support only. A human responder reviews
            every critical/high report and makes all dispatch decisions.
          </div>

          <form onSubmit={handleSubmit}>
            <label htmlFor="report-text">What is happening?</label>
            <textarea
              id="report-text"
              value={text}
              maxLength={3000}
              onChange={(e) => setText(e.target.value)}
              placeholder="Describe the emergency, number of people affected, injuries, and landmarks (English, Hinglish, or Hindi)..."
            />

            <label htmlFor="location-text">Location / Landmark (optional)</label>
            <input
              id="location-text"
              value={locationText}
              onChange={(e) => setLocationText(e.target.value)}
              placeholder="e.g. 12 Park Street, near old bus stand"
            />

            <div style={{ marginTop: "0.75rem" }} className="row">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleCaptureGPS}
              >
                Use My GPS
              </button>
              <button
                type="button"
                className={`btn btn-sm ${recording ? "btn-primary" : "btn-secondary"}`}
                onClick={handleToggleRecording}
              >
                {recording ? "Stop Recording" : "Record Voice"}
              </button>
              <label className="btn btn-secondary btn-sm file-btn" style={{ margin: 0 }}>
                Upload Audio
                <input
                  type="file"
                  accept="audio/*"
                  hidden
                  onChange={(e) => {
                    handleAudioFile(e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />
              </label>
              <label className="btn btn-secondary btn-sm file-btn" style={{ margin: 0 }}>
                Add Photo
                <input
                  type="file"
                  accept="image/*"
                  capture="environment"
                  hidden
                  onChange={handlePhotoFile}
                />
              </label>
            </div>
            {(coords || gpsStatus) && (
              <div className="meta" style={{ marginTop: "0.35rem" }}>
                {coords ? `GPS: ${coords.lat}, ${coords.lng}` : gpsStatus}
              </div>
            )}
            {mediaStatus && (
              <div className="meta" style={{ marginTop: "0.35rem", color: "#0369a1" }}>
                {mediaStatus}
              </div>
            )}
            {attachments.length > 0 && (
              <div className="att-list">
                {attachments.map((att) => (
                  <div className="att-item" key={att.key}>
                    {att.kind === "image" ? (
                      <img src={att.url} alt="Attached photo" className="att-thumb" />
                    ) : (
                      <audio controls src={att.url} style={{ height: 32, maxWidth: 220 }} />
                    )}
                    <div className="meta">
                      <strong>{att.kind === "image" ? "Photo" : "Voice"}</strong> {att.transcript || ""}
                    </div>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => removeAttachment(att.key)}>
                      Remove
                    </button>
                  </div>
                ))}
              </div>
            )}

            <label htmlFor="reporter-name">Your Name (optional)</label>
            <input
              id="reporter-name"
              value={reporterName}
              onChange={(e) => setReporterName(e.target.value)}
              placeholder="Anonymous if left blank"
            />

            {submitError && <div className="error">{submitError}</div>}
            {syncMsg && <div className="meta" style={{ marginTop: "0.5rem", color: "#0369a1" }}>{syncMsg}</div>}

            <div style={{ marginTop: "1rem" }}>
              <button
                className="btn btn-primary"
                type="submit"
                disabled={submitting}
              >
                {submitting ? "Submitting..." : "Submit Emergency Report"}
              </button>
            </div>
          </form>
        </section>

        <section className="card">
          <h2>Track Report Status</h2>
          <form className="row" onSubmit={handleLookup}>
            <input
              value={lookupId}
              onChange={(e) => setLookupId(e.target.value)}
              placeholder="Enter Report ID (e.g. rep_...)"
              style={{ flex: 1 }}
            />
            <button className="btn btn-secondary" type="submit">
              Track
            </button>
          </form>
          {lookupError && <div className="error">{lookupError}</div>}

          {offlineOutbox.map((item) => (
            <div className="report-item" key={item.client_id} style={{ borderColor: "#f59e0b" }}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>Offline Draft</strong>
                <span className="urgency-badge urgency-pending">{item.error ? "Not sent" : "Pending Sync"}</span>
              </div>
              <p style={{ margin: "0.4rem 0" }}>{item.text || "(voice or photo only)"}{item.media?.length ? ` + ${item.media.length} attachment(s)` : ""}</p>
              {item.error ? (
                <div className="error">
                  The server refused this report: {item.error}{" "}
                  <button className="btn btn-secondary btn-sm" onClick={() => resolveFailed(item, true)}>Try again</button>{" "}
                  <button className="btn btn-secondary btn-sm" onClick={() => resolveFailed(item, false)}>Discard</button>
                </div>
              ) : (
                <div className="meta">Saved on this device · Will be sent automatically</div>
              )}
            </div>
          ))}

          {orderedReports.length === 0 && offlineOutbox.length === 0 ? (
            <p className="meta" style={{ marginTop: "1rem" }}>
              No tracked reports yet. Submit a report or enter a Report ID to
              follow live AI triage and responder status.
            </p>
          ) : (
            orderedReports.map((r) => (
              <div className="report-item" key={r.id}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong>{r.id}</strong>
                  <span
                    className={`urgency-badge urgency-${r.urgency || "pending"}`}
                  >
                    {r.urgency ? r.urgency : r.ai_status}
                  </span>
                </div>
                <p style={{ margin: "0.4rem 0" }}>{r.text}</p>
                <div className="meta">
                  Status: <strong>{STATUS_TEXT[r.status] || r.status}</strong> · AI:{" "}
                  <strong>{AI_TEXT[r.ai_status] || r.ai_status}</strong>
                  {r.incident_type ? ` · Type: ${r.incident_type}` : ""}
                  {r.human_overridden ? " · Reviewed by staff" : ""}
                </div>
                {r.summary && (
                  <div className="meta" style={{ marginTop: "0.3rem" }}>
                    {r.summary}
                  </div>
                )}
                {r.dispatch && (
                  <div className="notice" style={{ marginTop: "0.35rem" }}>
                    <strong>{r.dispatch.ambulance}</strong>{" "}
                    {r.dispatch.status === "en_route"
                      ? `is on the way, about ${Math.max(1, r.dispatch.eta_min)} min`
                      : r.dispatch.status === "transporting"
                      ? "has reached the scene and is going to hospital"
                      : "has arrived at the hospital"}
                    {r.dispatch.simulated ? " (SIMULATED, not a real ambulance)" : ""}
                  </div>
                )}
                {r.red_flags && r.red_flags.length > 0 && (
                  <div style={{ marginTop: "0.35rem" }}>
                    {r.red_flags.map((f, idx) => (
                      <span className="flag-chip" key={idx}>
                        {f}
                      </span>
                    ))}
                  </div>
                )}
                {r.latitude != null && r.longitude != null && (
                  <div className="meta" style={{ marginTop: "0.25rem" }}>
                    GPS: {r.latitude}, {r.longitude}
                  </div>
                )}
              </div>
            ))
          )}
        </section>
      </main>
      )}
    </>
  );
}

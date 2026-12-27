const DB_NAME = "g1resq-offline";
const STORE_OUTBOX = "outbox";
const DB_VERSION = 1;

function openDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_OUTBOX)) {
        db.createObjectStore(STORE_OUTBOX, { keyPath: "client_id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function saveOfflineReport(item) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_OUTBOX, "readwrite");
    tx.objectStore(STORE_OUTBOX).put(item);
    tx.oncomplete = () => resolve(item);
    tx.onerror = () => reject(tx.error);
  });
}

export async function listOfflineReports() {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_OUTBOX, "readonly");
    const req = tx.objectStore(STORE_OUTBOX).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}

export async function removeOfflineReport(clientId) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_OUTBOX, "readwrite");
    tx.objectStore(STORE_OUTBOX).delete(clientId);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

let running = null;

// Sends every saved report, one at a time. Only one run happens at once.
export function syncOutbox(api) {
  running ??= sendAll(api).finally(() => {
    running = null;
  });
  return running;
}

async function sendAll({ uploadAudio, uploadPhoto, submitReport, isUnreachable }) {
  const synced = [];
  let unreachable = false;
  for (const item of await listOfflineReports()) {
    if (item.error) continue;   // refused by the server: waits for the user
    try {
      let text = item.text || "";
      for (const m of item.media || []) {
        if (!m.attachment_id) {
          const file = new File([m.blob], m.name, { type: m.blob.type });
          const res = await (m.kind === "audio" ? uploadAudio(file) : uploadPhoto(file));
          m.attachment_id = res.attachment_id;
          m.transcript = res.transcript || "";
          await saveOfflineReport(item);   // a retry will not upload it again
        }
        if (m.kind === "audio" && m.transcript && !m.in_text) text = `${text} ${m.transcript}`.trim();
      }
      if (!text) {
        text = (item.media || []).some((m) => m.kind === "audio")
          ? "Voice message without recognised speech. Please listen to the recording."
          : "Photo report without a description. Please look at the photo.";
      }
      const report = await submitReport({
        text: text.slice(0, 4000),
        reporter_name: item.reporter_name,
        location_text: item.location_text,
        latitude: item.latitude,
        longitude: item.longitude,
        client_id: item.client_id,
        attachment_ids: (item.media || []).map((m) => m.attachment_id),
      });
      await removeOfflineReport(item.client_id);
      synced.push(report);
    } catch (err) {
      if (isUnreachable(err)) {
        unreachable = true;
        break;
      }
      await saveOfflineReport({ ...item, error: err.message });
    }
  }
  return { synced, unreachable };
}

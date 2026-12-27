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

export async function syncOfflineOutbox(submitFn) {
  const pending = await listOfflineReports();
  const synced = [];
  const failed = [];
  for (const item of pending) {
    try {
      const created = await submitFn({
        text: item.text,
        reporter_name: item.reporter_name,
        location_text: item.location_text,
        latitude: item.latitude,
        longitude: item.longitude,
        client_id: item.client_id,
      });
      await removeOfflineReport(item.client_id);
      synced.push({ client_id: item.client_id, report: created });
    } catch (err) {
      failed.push({ client_id: item.client_id, error: err.message });
    }
  }
  return { synced, failed };
}

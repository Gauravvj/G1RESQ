// One WebSocket for the whole app. It reconnects by itself and passes every
// event to all listeners (React state would drop events that arrive together).
const listeners = new Set();
let ws = null;
let retry = 0;
let timer = null;
let stopped = true;
let subscription = { token: "", watch: [] };
let onStatus = () => {};

export function onLiveEvent(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function sendSubscription() {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(subscription));
}

export function subscribe(token, watch) {
  subscription = { token: token || "", watch: watch.slice(0, 50) };
  sendSubscription();
}

function open() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const sock = new WebSocket(`${proto}//${window.location.host}/ws/reports`);
  ws = sock;
  sock.onopen = () => {
    retry = 0;
    sendSubscription();
    onStatus("connected");
  };
  sock.onmessage = (evt) => {
    let msg;
    try {
      msg = JSON.parse(evt.data);
    } catch {
      return;
    }
    listeners.forEach((fn) => fn(msg));
  };
  sock.onclose = () => {
    if (stopped || ws !== sock) return;
    onStatus("disconnected");
    const delay = Math.min(1000 * 2 ** retry++, 15000);
    timer = setTimeout(open, delay);
  };
}

export function startLive(statusCallback) {
  onStatus = statusCallback;
  stopped = false;
  retry = 0;
  open();
  const now = () => {
    if (stopped || ws?.readyState === WebSocket.OPEN || ws?.readyState === WebSocket.CONNECTING) return;
    clearTimeout(timer);
    open();
  };
  window.addEventListener("online", now);
  return () => {
    stopped = true;
    clearTimeout(timer);
    window.removeEventListener("online", now);
    ws?.close();
  };
}

// Talking to /api/video/ (relative, so it works standalone and framed in harbor at /video).

// In a host with accounts (harbor), an expired session answers 401: go to its sign-in page.
function signedOut(r) {
  if (r.status !== 401) return false;
  (window.top || window).location.href = "/login";
  return true;
}

export async function get(path) {
  const r = await fetch(path, { credentials: "same-origin" });
  if (signedOut(r)) throw new Error("sign in first");
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error || `${r.status} ${r.statusText}`);
  return body;
}

export async function post(action, body = {}, opts = {}) {
  const r = await fetch(`api/video/${action}`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    keepalive: !!opts.keepalive, // progress sent as the page closes
  });
  if (!opts.keepalive && signedOut(r)) throw new Error("sign in first");
  const answer = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(answer.error || `${r.status} ${r.statusText}`);
  return answer;
}

export const video = (action, q = {}) => get(`api/video/${action}?${new URLSearchParams(q)}`);
// The whole address, for a worker: a relative one would be looked up from the worker's own.
export const url = (action, q) => new URL(`api/video/${action}?${new URLSearchParams(q)}`, document.baseURI).href;
// poster_v changes with the picture, so a new one isn't hidden by the browser's copy of the old.
export const posterUrl = (s) => `api/video/poster?id=${s.id}${s.poster_v ? `&v=${encodeURIComponent(s.poster_v)}` : ""}`;
export const state = () => get("api/state");

export function epNumber(e) {
  if (e.season !== null && e.episode !== null) {
    const end = e.episode_end ? `–E${String(e.episode_end).padStart(2, "0")}` : "";
    return `S${String(e.season).padStart(2, "0")}E${String(e.episode).padStart(2, "0")}${end}`;
  }
  if (e.episode !== null) return `Episode ${e.episode}`;
  return e.air_date || "";
}

export function seasonName(n) {
  if (n === null) return "Episodes";
  return n === 0 ? "Specials" : `Season ${n}`;
}

export function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

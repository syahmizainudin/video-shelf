// Where the pictures of a season stand, from what the server says about each episode (convert-many).
// eps: the season's episodes whose picture this device can't decode; states: { id: { state, ... } }.
export function summary(eps, states) {
  const out = { total: eps.length, ready: 0, queued: 0, mine: 0, failed: 0, missing: 0, now: null, left: null, error: "" };
  let speed = 0, todo = 0, unknown = false;
  for (const e of eps) {
    const s = states[e.id] || { state: "none" };
    if (s.state === "ready") out.ready++;
    else if (s.state === "failed") {
      out.failed++;
      out.error ||= s.error || "";
    } else if (s.state === "running" || s.state === "waiting") {
      out.queued++;
      if (s.mine) out.mine++;
      if (!e.duration) unknown = true;
      todo += (e.duration || 0) * (1 - (s.progress || 0));
      if (s.state === "running") {
        out.now = { ep: e, progress: s.progress };
        if (s.left && e.duration) speed = (e.duration * (1 - s.progress)) / s.left; // seconds of video a second
      } else out.error ||= s.note || "";
    } else out.missing++;
  }
  if (speed && !unknown) out.left = Math.round(todo / speed);
  return out;
}

export function about(seconds) {
  const m = Math.round(seconds / 60);
  if (m < 2) return "about a minute";
  if (m < 90) return `about ${m} minutes`;
  const h = Math.round(m / 30) / 2;
  return `about ${h} hours`;
}

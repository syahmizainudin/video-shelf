<script>
  // Library folders (video.manage): add, remove, rescan, and the scan's progress.
  import { post, video, state as getState } from "./api.js";

  let { onchange } = $props();
  let dlg;
  let roots = $state([]);
  let scan = $state(null);
  let path = $state("");
  let msg = $state("");
  let err = $state(false);
  let poll = null;

  export function open() {
    refresh();
    dlg.showModal();
  }

  async function refresh() {
    try {
      const [s, r] = await Promise.all([getState(), video("roots")]);
      roots = r.roots;
      scan = s.video_scan;
      clearTimeout(poll);
      if (scan && scan.running && dlg.open) poll = setTimeout(refresh, 1000);
    } catch (e) {
      say(e.message, true);
    }
  }

  function say(text, isErr = false) {
    msg = text;
    err = isErr;
  }

  async function add(ev) {
    ev.preventDefault();
    try {
      const r = await post("add-root", { path });
      say(`Added ${r.path}. Scanning it now; new series appear as they are found.`);
      path = "";
      refresh();
    } catch (e) {
      say(e.message, true);
    }
  }

  async function remove(r) {
    if (!confirm(`Remove the folder “${r.path}”? Its series leave the library; progress is kept and comes back if you add it again. No files are deleted.`)) return;
    try {
      await post("remove-root", { id: r.id });
      say(`Removed ${r.path}.`);
      refresh();
    } catch (e) {
      say(e.message, true);
    }
  }

  async function rescan() {
    try {
      const r = await post("scan");
      say(r.scan ? "Scanning every folder." : "A scan is already running.");
      refresh();
    } catch (e) {
      say(e.message, true);
    }
  }
</script>

<dialog bind:this={dlg} onclose={() => onchange?.()}>
  <div class="dlg-head"><strong>Library folders</strong><button class="link" onclick={() => dlg.close()}>Close</button></div>
  <div class="dlg-body">
    <p class="note">Each folder holds series, one folder per series (Season folders inside are fine). Files are only read.</p>
    <ul class="roots">
      {#each roots as r (r.id)}
        <li>
          <span class="mono">{r.path}</span>
          <span class="note">{r.series} series · {r.episodes} episodes</span>
          <button class="small" onclick={() => remove(r)}>Remove</button>
        </li>
      {:else}
        <li class="note">No folders yet.</li>
      {/each}
    </ul>
    <form onsubmit={add} class="field">
      <input bind:value={path} placeholder="/path/to/Series" aria-label="Folder path" required />
      <button class="primary">Add folder</button>
    </form>
    <p class="msg" class:err>{msg}</p>
  </div>
  <div class="dlg-foot">
    <span class="note">
      {#if scan && scan.running}Scanning: {scan.done} of {scan.total} files…
      {:else if scan && scan.last && scan.last.error}Last scan failed: {scan.last.error}
      {:else if scan && scan.last}Last scan: {scan.last.added} added, {scan.last.updated} updated, {scan.last.missing} missing{scan.last.unreadable ? `, ${scan.last.unreadable} unreadable` : ""}.
      {/if}
    </span>
    <button onclick={rescan} disabled={scan && scan.running}>Rescan all</button>
  </div>
</dialog>

<style>
  dialog { width: min(620px, calc(100vw - 32px)); }
  .roots { list-style: none; padding: 0; margin: 0 0 12px; }
  .roots li { display: flex; gap: 10px; align-items: center; padding: 6px 0; border-top: 1px solid var(--line); flex-wrap: wrap; }
  .roots .mono { flex: 1; word-break: break-all; }
  .field { display: flex; gap: 8px; }
  .field input { flex: 1; }
</style>

<script>
  // The online lookup for one series (video.manage): how it went, and picking the right match. The server
  // asks AniList or TMDB; this page never does, so results have no pictures.
  import { post } from "./api.js";

  let { series, on = [], onchange } = $props();
  let dlg;
  let q = $state("");
  let provider = $state("");
  let results = $state(null);
  let busy = $state(false);
  let error = $state("");

  const names = { anilist: "AniList", tmdb: "TMDB" };
  const look = $derived(series.lookup);
  const status = $derived(
    {
      matched: `Matched${look.picked ? " by hand" : ""}: ${look.title}.`,
      unsure: "Needs a match: no series fits clearly.",
      none: "No match found online.",
      error: `The last lookup failed: ${look.note}.`,
      off: "Not looked up online.",
    }[look.status] || "Not looked up yet.",
  );

  export function open() {
    q = series.title;
    results = null;
    error = "";
    dlg.showModal();
    search();
  }

  async function run(fn) {
    if (busy) return;
    busy = true;
    error = "";
    try {
      await fn();
    } catch (e) {
      error = e.message;
    }
    busy = false;
  }

  function search(ev) {
    ev?.preventDefault();
    run(async () => {
      const r = await post("lookup-search", { id: series.id, q, provider });
      provider = r.provider;
      results = r.results;
    });
  }
  const done = (action, more = {}) =>
    run(async () => {
      await post(action, { id: series.id, ...more });
      dlg.close();
      onchange?.();
    });
</script>

<button onclick={open}>{["unsure", "none"].includes(look.status) ? "Find a match" : "Online details"}</button>

<dialog bind:this={dlg}>
  <div class="dlg-head"><strong>Online details for “{series.title}”</strong><button class="link" onclick={() => dlg.close()}>Close</button></div>
  <div class="dlg-body">
    <p>{status}</p>
    <form onsubmit={search}>
      <input type="search" bind:value={q} aria-label="Title to search for" required />
      {#if on.length > 1}
        <select bind:value={provider} onchange={() => search()} aria-label="Where to search">
          {#each on as p}<option value={p}>{names[p]}</option>{/each}
        </select>
      {/if}
      <button class="primary" disabled={busy}>Search</button>
    </form>
    <p class="msg" class:err={error}>{error || (busy ? "Asking…" : "")}</p>
    {#if results}
      <ul>
        {#each results as r (r.ref)}
          <li>
            <span class="what">
              <a href={r.url} target="_blank" rel="noopener noreferrer">{r.title}</a>{r.year ? ` (${r.year})` : ""}
              <span class="note">
                {[r.original !== r.title ? r.original : "", r.format, r.episodes ? `${r.episodes} episodes` : ""].filter(Boolean).join(" · ")}
              </span>
            </span>
            <button class="small" disabled={busy} onclick={() => done("lookup-set", { provider: r.provider, ref: r.ref })}>Use this</button>
          </li>
        {:else}
          <li class="note">Nothing found. Try another spelling.</li>
        {/each}
      </ul>
    {/if}
  </div>
  <div class="dlg-foot">
    <button disabled={busy || look.status === "off"} onclick={() => done("lookup-clear")}>Don't look this up</button>
    <button disabled={busy} onclick={() => done("lookup-refresh")}>{look.status === "off" ? "Look it up again" : "Refresh"}</button>
  </div>
</dialog>

<style>
  dialog { width: min(620px, calc(100vw - 32px)); }
  form { display: flex; gap: 8px; }
  form input { flex: 1; min-width: 0; }
  ul { list-style: none; padding: 0; margin: 0; max-height: 50vh; overflow: auto; }
  li { display: flex; gap: 10px; align-items: center; padding: 8px 0; border-top: 1px solid var(--line); }
  .what { flex: 1; min-width: 0; }
  .what .note { display: block; }
</style>

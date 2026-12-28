<script>
  // Continue watching, then every series as a grid of posters, with search and a Favourites filter.
  import { onMount } from "svelte";
  import { video, epNumber, posterUrl } from "./api.js";
  import Credit from "./Credit.svelte";

  let { manage = false, guest = false, lookup = null, onFolders } = $props();
  let series = $state([]);
  let cont = $state([]);
  let q = $state(localStorage.getItem("videoshelf.q") || "");
  let favOnly = $state(localStorage.getItem("videoshelf.fav") === "1");
  let sort = $state(localStorage.getItem("videoshelf.sort") || "title");
  let needsOnly = $state(false);
  let loaded = $state(false);
  let error = $state("");

  // Only managers get `lookup` with a series.
  const unmatched = (s) => ["unsure", "none"].includes(s.lookup?.status);
  const needs = $derived(lookup && lookup.on.length ? series.filter(unmatched).length : 0);
  const credits = $derived([...new Set(series.map((s) => s.credit?.provider).filter(Boolean))].sort());
  const shown = $derived.by(() => {
    const needle = q.trim().toLowerCase();
    let list = series.filter((s) => (guest || !favOnly || s.favourite) && (!needle || s.title.toLowerCase().includes(needle) || s.original.toLowerCase().includes(needle)) && (!needsOnly || unmatched(s)));
    if (sort === "added") list = [...list].sort((a, b) => (b.last_added || 0) - (a.last_added || 0));
    return list;
  });

  $effect(() => {
    localStorage.setItem("videoshelf.q", q);
    localStorage.setItem("videoshelf.fav", favOnly ? "1" : "0");
    localStorage.setItem("videoshelf.sort", sort);
  });

  onMount(() => {
    video("series")
      .then((d) => {
        series = d.series;
        cont = d.continue;
        loaded = true;
      })
      .catch((e) => (error = e.message));
  });
</script>

{#if error}<p class="msg err">{error}</p>{/if}

{#if cont.length}
  <h2>Continue watching</h2>
  <div class="row">
    {#each cont as c (c.series_id)}
      <a class="cont" href={`#/play/${c.episode.id}`}>
        <img src={`api/video/thumb?id=${c.episode.id}`} alt="" loading="lazy" />
        <span class="t">{c.series_title}</span>
        <span class="note">{epNumber(c.episode)}{c.episode.title ? ` · ${c.episode.title}` : ""}</span>
        {#if c.episode.position && c.episode.duration}
          <span class="bar"><i style={`width:${(100 * c.episode.position) / c.episode.duration}%`}></i></span>
        {/if}
      </a>
    {/each}
  </div>
{/if}

<div class="tools">
  <input type="search" placeholder="Search series" bind:value={q} aria-label="Search series" />
  {#if !guest}<label class="check"><input type="checkbox" bind:checked={favOnly} /> ★ Favourites</label>{/if}
  <select bind:value={sort} aria-label="Sort">
    <option value="title">Title</option>
    <option value="added">Recently added</option>
  </select>
  {#if needs}<label class="check"><input type="checkbox" bind:checked={needsOnly} /> Needs a match ({needs})</label>{/if}
</div>

{#if loaded && !series.length}
  <div class="panel">
    <p>No series yet.</p>
    {#if manage}
      <p class="note">Add a folder that holds your series, one folder per series.</p>
      <button class="primary" onclick={onFolders}>Add a folder</button>
    {:else}
      <p class="note">Someone who manages this library has to add a folder first.</p>
    {/if}
  </div>
{:else if loaded && !shown.length}
  <p class="note">No series match.</p>
{/if}

<div class="grid">
  {#each shown as s (s.id)}
    <a class="card" href={`#/series/${s.id}`}>
      <span class="poster"><img src={posterUrl(s)} alt="" loading="lazy" /></span>
      <span class="t">{s.favourite ? "★ " : ""}{s.title}</span>
      <span class="note">
        {s.episodes} episode{s.episodes === 1 ? "" : "s"}{s.watched ? ` · ${s.watched} watched` : ""}{s.year ? ` · ${s.year}` : ""}
      </span>
    </a>
  {/each}
</div>
{#if lookup && lookup.problems.length}<p class="note">Online lookup: {lookup.problems.join("; ")}. It tries again later.</p>
{:else if lookup && lookup.running}<p class="note">Looking series up online: {lookup.left} left.</p>{/if}
<Credit providers={credits} />

<style>
  .tools { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 18px 0 14px; }
  .tools input[type="search"] { flex: 1 1 220px; }
  .check { display: flex; align-items: center; gap: 6px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 16px; }
  .card, .cont { color: inherit; text-decoration: none; display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .poster { aspect-ratio: 2 / 3; background: var(--chip); border-radius: 10px; overflow: hidden; display: block; }
  .poster img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .t { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 4px; }
  .row { display: flex; gap: 14px; overflow-x: auto; padding-bottom: 6px; }
  .cont { flex: 0 0 220px; }
  .cont img { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 10px; background: var(--chip); }
  .bar { height: 4px; background: var(--bar); border-radius: 2px; overflow: hidden; }
  .bar i { display: block; height: 100%; background: var(--accent); }
  .card:hover .t, .cont:hover .t { color: var(--accent); }
</style>

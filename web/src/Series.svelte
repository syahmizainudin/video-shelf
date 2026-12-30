<script>
  // One series: its details, a Play/Continue button, and its episodes by season with progress.
  import { onMount } from "svelte";
  import { video, post, epNumber, seasonName, clock, posterUrl } from "./api.js";
  import { playable } from "./playable.js";
  import Credit from "./Credit.svelte";
  import SeasonConvert from "./SeasonConvert.svelte";
  import Match from "./Match.svelte";

  let { id, guest = false, lookup = null } = $props(); // lookup: managers, with the online lookup on; a guest's favourites and watched marks aren't kept
  let s = $state(null);
  let error = $state("");
  let open = $state(null); // the season shown

  const probeEl = document.createElement("video");
  const verdict = (e) => playable(e, probeEl);

  async function load() {
    try {
      s = await video("show", { id });
      if (open === null || !s.seasons.some((x) => x.season === open)) {
        const nextSeason = s.seasons.find((x) => x.episodes.some((e) => e.id === s.next));
        open = (nextSeason || s.seasons[0])?.season ?? null;
      }
    } catch (e) {
      error = e.message;
    }
  }
  onMount(load);

  const season = $derived(s ? s.seasons.find((x) => x.season === open) : null);
  const nextEp = $derived(s ? s.seasons.flatMap((x) => x.episodes).find((e) => e.id === s.next) : null);

  // The episodes of this season whose picture this device can't decode, and how their copies are going.
  const pictures = $derived(guest || !season ? [] : season.episodes.filter((e) => verdict(e).video));
  let copies = $state({});
  function hint(e, v) {
    if (v.kind !== "convert") return "";
    if (!v.video) return ", so it's converted first";
    const c = copies[e.id];
    if (c?.state === "ready") return "; a converted copy is ready";
    if (c?.state === "running") return `; converting, ${Math.round(c.progress * 100)}%`;
    if (c?.state === "waiting") return "; waiting to be converted";
    return ", so it has to be converted";
  }

  async function act(fn) {
    error = "";
    try {
      await fn();
      await load();
    } catch (e) {
      error = e.message;
    }
  }
  const toggleFav = () => act(() => post("favourite", { id: s.id, on: !s.favourite }));
  const markSeason = (on) => act(() => post("watched", { ids: season.episodes.map((e) => e.id), on }));
  const markOne = (e) => act(() => post("watched", { ids: [e.id], on: !e.watched }));
</script>

<p><a href="#/">← All series</a></p>
{#if error}<p class="msg err">{error}</p>{/if}
{#if s}
  <section class="head">
    <img class="poster" src={posterUrl(s)} alt="" />
    <div>
      <h2>{s.title}{s.year ? ` (${s.year})` : ""}</h2>
      {#if s.original && s.original !== s.title}<p class="note original">{s.original}</p>{/if}
      {#if s.genres.length}<p>{#each s.genres as g}<span class="chip">{g}</span>{" "}{/each}</p>{/if}
      {#if s.plot}<p class="plot">{s.plot}</p>{/if}
      <div class="actions">
        {#if nextEp}
          <a class="btn primary" href={`#/play/${nextEp.id}`}>
            {nextEp.position ? "Continue" : "Play"} {epNumber(nextEp)}
          </a>
        {:else}
          <span class="note">All watched.</span>
        {/if}
        {#if !guest}<button onclick={toggleFav}>{s.favourite ? "★ Favourite" : "☆ Add to favourites"}</button>{/if}
        {#if lookup && lookup.on.length && s.lookup}<Match series={s} on={lookup.on} onchange={load} />{/if}
      </div>
    </div>
  </section>

  {#if s.seasons.length > 1}
    <div class="subtabs" role="tablist">
      {#each s.seasons as x (x.season)}
        <button role="tab" aria-selected={x.season === open} onclick={() => (open = x.season)}>{seasonName(x.season)}</button>
      {/each}
    </div>
  {/if}

  {#if season}
    <div class="seasonbar">
      <strong>{seasonName(season.season)}</strong>
      <span hidden={guest}>
        <button class="small" onclick={() => markSeason(true)}>Mark season watched</button>
        <button class="small" onclick={() => markSeason(false)}>Mark unwatched</button>
      </span>
    </div>
    {#if pictures.length}
      {#key pictures.map((e) => e.id).join()}<SeasonConvert {id} eps={pictures} onstates={(x) => (copies = x)} />{/key}
    {/if}
    <ul class="eps">
      {#each season.episodes as e (e.id)}
        {@const v = verdict(e)}
        <li class:watched={e.watched}>
          <a class="thumb" href={`#/play/${e.id}`}><img src={`api/video/thumb?id=${e.id}`} alt="" loading="lazy" /></a>
          <div class="info">
            <a href={`#/play/${e.id}`} class="t">{epNumber(e)}{e.title ? ` · ${e.title}` : ""}</a>
            <span class="note">
              {clock(e.duration)}{e.watched ? " · watched" : e.position ? ` · ${clock(e.position)} in` : ""}
              {#if v.kind !== "direct"}{" "}· <span class={v.kind === "no" ? "bad" : "warn"}>{v.reason}{hint(e, v)}</span>{/if}
            </span>
            {#if e.plot}<span class="note plot">{e.plot}</span>{/if}
            {#if e.position && e.duration && !e.watched}
              <span class="bar"><i style={`width:${(100 * e.position) / e.duration}%`}></i></span>
            {/if}
          </div>
          <button class="small" hidden={guest} onclick={() => markOne(e)} title="Watched or not">{e.watched ? "✓" : "○"}</button>
        </li>
      {/each}
    </ul>
  {/if}
  {#if s.credit}<Credit providers={[s.credit.provider]} url={s.credit.url} />{/if}
{/if}

<style>
  .head { display: flex; gap: 18px; align-items: flex-start; flex-wrap: wrap; margin-bottom: 16px; }
  .head h2 { margin-top: 0; font-size: 20px; }
  .poster { width: 160px; aspect-ratio: 2 / 3; object-fit: cover; border-radius: 10px; background: var(--chip); }
  .head > div { flex: 1 1 280px; }
  .original { margin: 0; }
  .plot { white-space: pre-line; }
  .actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .btn { display: inline-block; text-decoration: none; border-radius: 8px; padding: 7px 14px; }
  .btn.primary { background: var(--accent); color: var(--accent-text); font-weight: 600; }
  .subtabs { display: flex; flex-wrap: wrap; gap: 4px; border-bottom: 1px solid var(--line); margin-bottom: 12px; }
  .subtabs button { border: none; border-bottom: 2px solid transparent; border-radius: 0; background: none; color: var(--muted); }
  .subtabs button[aria-selected="true"] { color: var(--text); border-bottom-color: var(--accent); font-weight: 600; }
  .seasonbar { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
  .eps { list-style: none; padding: 0; margin: 0; }
  .eps li { display: flex; gap: 12px; align-items: center; padding: 10px 0; border-top: 1px solid var(--line); }
  .thumb img { width: 160px; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 8px; background: var(--chip); display: block; }
  .info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
  .info .plot { display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .t { color: inherit; font-weight: 600; text-decoration: none; }
  .t:hover { color: var(--accent); }
  .watched .t { color: var(--muted); }
  .bad { color: var(--bad); }
  .warn { color: var(--warn); }
  .bar { height: 4px; background: var(--bar); border-radius: 2px; overflow: hidden; max-width: 240px; }
  .bar i { display: block; height: 100%; background: var(--accent); }
  @media (max-width: 560px) {
    .thumb img { width: 110px; }
    .poster { width: 110px; }
  }
</style>

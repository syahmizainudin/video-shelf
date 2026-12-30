<script>
  // The page: the series grid (#/), a series (#/series/<id>) and the player (#/play/<id>;
  // a negative id is a video that is still arriving, which a host started).
  import { onMount, untrack } from "svelte";
  import { state as getState } from "./api.js";
  import Home from "./Home.svelte";
  import Series from "./Series.svelte";
  import Player from "./Player.svelte";
  import Folders from "./Folders.svelte";

  let route = $state(parse(location.hash));
  let can = $state({ watch: false, manage: false, guest: false });
  let lookup = $state(null); // the online lookup, for managers
  let loaded = $state(false);
  let error = $state("");
  let folders = $state();
  let homeKey = $state(0); // bumped when the folders dialog closes, so the grid reloads

  // While series are being looked up: keep the count moving, and show what was found when it's done.
  $effect(() => {
    if (!lookup?.running || route.view !== "home") return;
    const t = setTimeout(async () => {
      const s = await getState().catch(() => null);
      if (!s) return;
      lookup = s.video_lookup || null;
      if (!lookup?.running) untrack(() => homeKey++);
    }, 3000);
    return () => clearTimeout(t);
  });

  function parse(hash) {
    const m = hash.match(/^#\/(series|play)\/(-?\d+)/);
    return m ? { view: m[1], id: Number(m[2]) } : { view: "home" };
  }

  onMount(() => {
    const onHash = () => (route = parse(location.hash));
    addEventListener("hashchange", onHash);
    getState()
      .then((s) => {
        can = s.video_can || can;
        lookup = s.video_lookup || null;
        loaded = true;
      })
      .catch((e) => (error = e.message));
    return () => removeEventListener("hashchange", onHash);
  });
</script>

{#if error}
  <div class="pane-inner"><p class="msg err">{error}</p></div>
{:else if loaded && !can.watch}
  <div class="pane-inner"><p class="note">You don't have permission to watch videos here.</p></div>
{:else if loaded}
  {#if route.view === "play"}
    {#key route.id}<Player id={route.id} />{/key}
  {:else}
    <div class="pane-inner">
      <header>
        <h1><a href="#/">Video</a></h1>
        {#if can.manage}<button onclick={() => folders.open()}>Folders</button>{/if}
      </header>
      {#if route.view === "series"}
        {#key route.id}<Series id={route.id} guest={can.guest} {lookup} />{/key}
      {:else}
        {#key homeKey}<Home manage={can.manage} guest={can.guest} {lookup} onFolders={() => folders.open()} />{/key}
      {/if}
    </div>
  {/if}
  {#if can.manage}<Folders bind:this={folders} onchange={() => homeKey++} />{/if}
{/if}

<style>
  header { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }
  h1 a { color: inherit; text-decoration: none; }
</style>

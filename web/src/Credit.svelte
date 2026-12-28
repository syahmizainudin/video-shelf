<script>
  // Where looked-up details come from. TMDB's terms ask for its logo and this notice wherever they are used.
  let { providers = [], url = "" } = $props();
  const names = { anilist: "AniList", tmdb: "TMDB" };
  const logo = document.getElementById("tmdb")?.innerHTML || ""; // the page's own file, never something fetched
</script>

{#if providers.length}
  <div class="credit note">
    <span>
      Details from
      {#each providers as p, i}{i ? " and " : " "}{#if url}<a href={url} target="_blank" rel="noopener noreferrer">{names[p]}</a>{:else}{names[p]}{/if}{/each}.
    </span>
    {#if providers.includes("tmdb")}
      <a class="logo" href="https://www.themoviedb.org" target="_blank" rel="noopener noreferrer" aria-label="TMDB">{@html logo}</a>
      <span>This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.</span>
    {/if}
  </div>
{/if}

<style>
  .credit { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: center; margin-top: 18px; padding-top: 10px; border-top: 1px solid var(--line); }
  .credit a { color: inherit; }
  .logo :global(svg) { height: 10px; width: auto; display: block; }
</style>

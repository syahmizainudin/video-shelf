<script>
  // Converts the pictures of a season this device can't decode, one after another on the server. Shown only
  // where there are such episodes, and to someone signed in. What is queued goes on when the page is left.
  import { post, epNumber } from "./api.js";
  import { summary, about } from "./season.js";

  let { id, eps, onstates } = $props(); // the series' id; the episodes to convert; told each episode's state
  let answer = $state(null);
  let error = $state("");
  let busy = $state(false);
  let timer;
  let turn = 0; // an answer that comes after a newer question is dropped

  const now = $derived(answer && summary(eps, answer.episodes));

  async function ask(what = "look") {
    clearTimeout(timer);
    const mine = ++turn;
    if (what !== "look") busy = true;
    try {
      const got = await post("convert-many", { id, ids: eps.map((e) => e.id), do: what });
      if (mine !== turn) return;
      answer = got;
      error = "";
      onstates(got.episodes);
    } catch (e) {
      if (mine !== turn) return;
      error = e.message;
    }
    busy = false;
    if (!answer || error || summary(eps, answer.episodes).queued) timer = setTimeout(ask, 4000);
  }

  $effect(() => {
    ask();
    return () => {
      turn++;
      clearTimeout(timer);
    };
  });
</script>

{#if error}<p class="msg err">{error}</p>{/if}
{#if now && (answer.on || now.queued)}
  <div class="convert">
    <div class="text" aria-live="polite">
      {#if now.queued}
        <span>
          {now.ready} of {now.total} converted.
          {#if now.now}{epNumber(now.now.ep)} is at {Math.round(now.now.progress * 100)}%{now.left ? `, ${about(now.left)} left for all` : ""}.{:else}Waiting{now.error ? `: ${now.error}` : " for the server"}.{/if}
        </span>
        <span class="note">It goes on when you leave this page.</span>
      {:else if now.ready === now.total}
        <span>Every episode this device can't play as it is has a converted copy.</span>
      {:else}
        <span>This device can't play the picture of {now.total === 1 ? "one episode" : `${now.total} episodes`}{now.ready ? `; ${now.ready} converted already` : ""}.</span>
        <span class="note">Converting takes minutes an episode, or hours for a film in 4K, one at a time. It goes on when you leave this page.</span>
      {/if}
      {#if now.failed}<span class="bad">{now.failed} couldn't be converted: {now.error}.</span>{/if}
    </div>
    {#if answer.on && now.missing + now.failed}
      <button class="small" disabled={busy} onclick={() => ask("start")}>{now.queued ? "Convert the rest" : now.missing ? "Convert season" : "Try again"}</button>
    {/if}
    {#if now.mine}<button class="small" disabled={busy} onclick={() => ask("stop")}>Stop</button>{/if}
  </div>
{/if}

<style>
  .convert { display: flex; gap: 12px; align-items: center; justify-content: space-between; flex-wrap: wrap; padding: 10px 12px; margin-bottom: 8px; border: 1px solid var(--line); border-radius: 8px; }
  .text { flex: 1 1 260px; display: flex; flex-direction: column; gap: 2px; }
  .bad { color: var(--bad); }
</style>

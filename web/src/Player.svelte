<script>
  // The player: asks the browser first (playable.js), resumes where you stopped, reports progress every
  // 10 seconds, on pause and as the page closes, offers subtitles as WebVTT, and the next episode at the end.
  import { onMount } from "svelte";
  import { video, post, epNumber, clock } from "./api.js";
  import { playable } from "./playable.js";

  let { id } = $props();
  let ep = $state(null);
  let error = $state("");
  let verdict = $state(null);
  let silentOk = $state(false); // "Play without sound" chosen
  let resumedFrom = $state(0);
  let countdown = $state(0);
  let saveNote = $state("");
  let el = $state();
  let timer = null;
  let lastSent = 0;

  const SUBLANG = "videoshelf.sublang";
  const textSubs = $derived(ep ? ep.subs.filter((t) => t.text) : []);
  const pictureSubs = $derived(ep ? ep.subs.filter((t) => !t.text) : []);
  let subChoice = $state("off");

  onMount(() => {
    video("episode", { id })
      .then((e) => {
        ep = e;
        verdict = playable(e);
        const want = localStorage.getItem(SUBLANG);
        const pick =
          textSubs.find((t) => want && want !== "off" && t.lang === want) ||
          (want === "off" ? null : textSubs.find((t) => t.forced) || textSubs.find((t) => t.default));
        subChoice = pick ? pick.track : "off";
        document.title = `${e.series_title} · ${epNumber(e)}`;
      })
      .catch((e) => (error = e.message));
    const onHide = () => document.visibilityState === "hidden" && send(true);
    document.addEventListener("visibilitychange", onHide);
    addEventListener("pagehide", onHide);
    return () => {
      send(true);
      clearInterval(timer);
      cancelNext();
      document.removeEventListener("visibilitychange", onHide);
      removeEventListener("pagehide", onHide);
      document.title = "Video";
    };
  });

  // Subtitle choice → which <track> shows. Tracks are added by the markup below.
  $effect(() => {
    if (!el) return;
    const choice = subChoice;
    for (const t of el.textTracks) t.mode = t.id === choice ? "showing" : "disabled";
  });

  function chooseSubs(track) {
    subChoice = track;
    const t = textSubs.find((x) => x.track === track);
    localStorage.setItem(SUBLANG, t ? t.lang || t.track : "off");
  }

  function send(closing = false) {
    if (!el || !ep || !el.currentTime) return;
    const position = el.currentTime;
    if (!closing && Math.abs(position - lastSent) < 2) return;
    lastSent = position;
    post("progress", { id: ep.id, position, duration: el.duration || ep.duration }, { keepalive: closing })
      .then((r) => (saveNote = r.saved === false ? "Sign in to keep your place." : ""))
      .catch((e) => (saveNote = `Progress not saved: ${e.message}`));
  }

  function onLoaded() {
    if (ep.position > 10 && !ep.watched && ep.position < (el.duration || ep.duration) - 5) {
      el.currentTime = ep.position;
      resumedFrom = ep.position;
    }
    el.play().catch(() => {}); // a browser that blocks autoplay leaves the play button
  }

  function onPlay() {
    cancelNext();
    clearInterval(timer);
    timer = setInterval(() => send(), 10000);
  }

  function onPause() {
    clearInterval(timer);
    send(true);
  }

  function onEnded() {
    clearInterval(timer);
    send(true);
    if (!ep.next_id) return;
    cancelNext();
    countdown = 10;
    const tick = setInterval(() => {
      countdown -= 1;
      if (countdown <= 0) {
        clearInterval(tick);
        if (countdown === 0) location.hash = `#/play/${ep.next_id}`;
        cancelNext = () => {};
      }
    }, 1000);
    cancelNext = () => {
      clearInterval(tick);
      countdown = -1;
    };
  }
  let cancelNext = () => {};

  function startOver() {
    el.currentTime = 0;
    resumedFrom = 0;
  }
</script>

<div class="player">
  <div class="top">
    {#if ep}
      <a href={`#/series/${ep.series_id}`}>← {ep.series_title}</a>
      <span class="t">{epNumber(ep)}{ep.title ? ` · ${ep.title}` : ""}</span>
    {:else}
      <a href="#/">← All series</a>
    {/if}
  </div>

  {#if error}
    <p class="msg err center">{error}</p>
  {:else if ep && verdict}
    {#if verdict.kind === "no"}
      <div class="center">
        <p>Can't play this in this browser yet: {verdict.reason}.</p>
        <p class="note">Converting files is planned. Another browser or device may play it.</p>
      </div>
    {:else if verdict.kind === "no-sound" && !silentOk}
      <div class="center">
        <p>The picture will play, but {verdict.reason}.</p>
        <p class="note">Converting the sound is planned.</p>
        <button class="primary" onclick={() => (silentOk = true)}>Play without sound</button>
      </div>
    {:else}
      <!-- svelte-ignore a11y_media_has_caption -->
      <video
        bind:this={el}
        src={`api/video/stream?id=${ep.id}`}
        controls
        playsinline
        preload="metadata"
        onloadedmetadata={onLoaded}
        onplay={onPlay}
        onpause={onPause}
        onended={onEnded}
        onseeking={() => cancelNext()}
      >
        {#each textSubs as t (t.track)}
          <track id={t.track} kind="subtitles" label={t.title || t.lang || t.track} srclang={t.lang || undefined}
                 src={`api/video/subs?id=${ep.id}&track=${t.track}`} />
        {/each}
      </video>
      <div class="bar">
        <label>
          Subtitles
          <select value={subChoice} onchange={(e) => chooseSubs(e.currentTarget.value)}>
            <option value="off">Off</option>
            {#each textSubs as t (t.track)}
              <option value={t.track}>{[t.lang, t.title, t.forced ? "forced" : ""].filter(Boolean).join(" · ") || t.track}</option>
            {/each}
          </select>
        </label>
        {#if pictureSubs.length}<span class="note">{pictureSubs.length} picture subtitle track(s) need converting (planned).</span>{/if}
        {#if resumedFrom}
          <span class="note">Resumed at {clock(resumedFrom)}.</span>
          <button class="small" onclick={startOver}>Start over</button>
        {/if}
        {#if saveNote}<span class="note">{saveNote}</span>{/if}
        <span class="grow"></span>
        {#if ep.prev_id}<a href={`#/play/${ep.prev_id}`}>‹ Previous</a>{/if}
        {#if ep.next_id}<a href={`#/play/${ep.next_id}`}>Next ›</a>{/if}
      </div>
      {#if countdown > 0}
        <div class="next">
          Next episode in {countdown}…
          <a class="go" href={`#/play/${ep.next_id}`}>Play now</a>
          <button class="small" onclick={() => cancelNext()}>Cancel</button>
        </div>
      {/if}
    {/if}
  {/if}
</div>

<style>
  .player { min-height: 100vh; background: var(--player); color: #fff; display: flex; flex-direction: column; }
  .top, .bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding: 10px 16px; }
  .top a, .bar a { color: #cfd8ff; }
  .t { font-weight: 600; }
  video { width: 100%; max-height: calc(100vh - 110px); background: #000; display: block; }
  .bar select { margin-left: 6px; }
  .note { color: #b8c0cc; }
  .grow { flex: 1; }
  .center { margin: auto; text-align: center; padding: 24px; max-width: 520px; }
  .next { position: fixed; right: 20px; bottom: 80px; background: var(--panel); color: var(--text); border-radius: 10px;
          padding: 12px 14px; box-shadow: var(--shadow); display: flex; gap: 10px; align-items: center; }
  .next .go { color: var(--accent); font-weight: 600; }
</style>

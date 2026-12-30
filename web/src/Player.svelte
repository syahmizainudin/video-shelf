<script>
  // The player: asks the browser first (playable.js), resumes where you stopped, reports progress every
  // 10 seconds, on pause and as the page closes, offers subtitles (styled ones drawn by
  // styled.js, picture ones by pictures.js, the rest as WebVTT), and the next episode at the end.
  // A file this browser can't play as it is waits here for the server's converted copy; asking for it
  // again and again is also what keeps the server working on it, and what keeps the copy while it plays.
  // Converting the picture takes many minutes, so that starts only with a click, and goes on by itself.
  // A video that is still arriving (ep.live, remote.py) plays all the same; its subtitles, and any converting,
  // wait until the server has the whole file.
  // While an episode plays, the next one is converted if it needs it; its picture only after a converted one.
  import { onMount } from "svelte";
  import { video, post, epNumber, clock } from "./api.js";
  import { playable } from "./playable.js";
  import { drawPictures } from "./pictures.js";
  import { canStyle, drawStyled } from "./styled.js";

  let { id } = $props();
  let ep = $state(null);
  let error = $state("");
  let verdict = $state(null);
  let silentOk = $state(false); // "Play without sound" chosen
  let conv = $state(null); // the server's answer about the copy: { state, progress, error, note }
  let converted = $state(""); // the copy's address once it's ready
  let startAt = 0; // where to carry on when the copy had to be made again
  let convTimer = null;
  let nextTimer = null;
  let gone = false; // the player was left
  let resumedFrom = $state(0);
  let countdown = $state(0);
  let saveNote = $state("");
  let el = $state();
  let timer = null;
  let lastSent = 0;

  const SUBLANG = "videoshelf.sublang";
  const here = $derived(!ep?.live || ep.live.whole); // the whole file is on the server
  const textSubs = $derived(ep && here ? ep.subs.filter((t) => t.text) : []);
  const subs = $derived(ep && here ? [...textSubs, ...ep.subs.filter((t) => t.picture)] : []); // text first: it's picked first
  const unshown = $derived(ep && here ? ep.subs.length - subs.length : 0);
  let subChoice = $state("off");

  onMount(() => {
    load();
    const onHide = () => document.visibilityState === "hidden" && send(true);
    document.addEventListener("visibilitychange", onHide);
    addEventListener("pagehide", onHide);
    return () => {
      gone = true;
      clearTimeout(convTimer);
      clearTimeout(nextTimer);
      clearTimeout(liveTimer);
      send(true);
      clearInterval(timer);
      cancelNext();
      document.removeEventListener("visibilitychange", onHide);
      removeEventListener("pagehide", onHide);
      document.title = "Video";
    };
  });

  async function load() {
    try {
      const e = await video("episode", { id });
      if (gone) return;
      ep = e;
      if (e.live && !e.live.whole && e.live.state !== "failed") liveTimer = setTimeout(watchArrival, 1500);
      if (e.live && e.live.state !== "playable") return;
      begin();
    } catch (e) {
      error = e.message;
    }
  }

  function begin() {
    verdict = playable(ep);
    if (verdict.kind === "convert") askCopy(false, !verdict.video);
    pickSubs();
    document.title = [ep.series_title, epNumber(ep) || ep.title].join(" · ");
  }

  function pickSubs() {
    const want = localStorage.getItem(SUBLANG);
    const pick =
      subs.find((t) => want && want !== "off" && t.lang === want) ||
      (want === "off" ? null : subs.find((t) => t.forced) || subs.find((t) => t.default));
    subChoice = pick ? pick.track : "off";
  }

  // Asks how a video still arriving is doing, until all of it is there. Only then do its subtitles show.
  let liveTimer = null;
  async function watchArrival() {
    try {
      const e = await video("episode", { id });
      if (gone) return;
      if (!verdict && e.live.state === "playable") {
        ep = e;
        begin();
      } else ep.live = e.live;
      if (e.live.state === "failed") return;
      if (e.live.whole) return pickSubs();
    } catch (e) {
      if (gone) return;
      saveNote = e.message; // removed, or the server is away: asked again
    }
    liveTimer = setTimeout(watchArrival, verdict ? 3000 : 1000);
  }
  const share = $derived(ep?.live?.size ? ep.live.arrived / ep.live.size : 0);

  const kindOf = (v) => ({ audio: v.audio, video: v.video || "copy" });

  // start: false only asks how it's going, and the answer can be that there is no copy ("none").
  async function askCopy(retry = false, start = true) {
    clearTimeout(convTimer);
    let wait = 1500;
    try {
      const r = await post("convert", { id: ep.id, ...kindOf(verdict), retry, start });
      if (gone || silentOk) return;
      conv = r;
      if (r.state === "ready") {
        converted ||= `api/video/converted?id=${ep.id}&${new URLSearchParams(kindOf(verdict))}&t=${Date.now()}`;
        wait = 60000; // still watching: the copy stays
      } else {
        if (["failed", "off", "none"].includes(r.state)) return;
      }
    } catch (e) {
      if (gone) return;
      if (!converted) conv = { state: conv?.state || "waiting", progress: conv?.progress || 0, note: `${e.message}; trying again` };
      wait = 5000;
    }
    convTimer = setTimeout(() => askCopy(false, start), wait);
  }

  function playSilent() {
    silentOk = true;
    clearTimeout(convTimer); // the server stops when nobody asks any more
  }

  // The copy can be removed during a long pause: ask for it again and carry on from there. An error
  // while the server still has it is a real one.
  let askedAgain = false;
  function onError() {
    if (!converted && !here) {
      // The bytes didn't come in time: carry on from there. The server goes on fetching.
      startAt = el?.currentTime || startAt;
      if (ep.live.state !== "failed") setTimeout(() => !gone && el?.load(), 2000);
      return;
    }
    if (!converted) return;
    const message = el?.error?.message;
    if (askedAgain) {
      error = `The converted file won't play: ${message || "the browser gave no reason"}.`;
      return;
    }
    askedAgain = true;
    startAt = el?.currentTime || startAt;
    converted = "";
    conv = null;
    askCopy(false, !verdict.video);
  }

  // The next episode, converted while this one plays. Asked about every 20 seconds until it's done.
  async function prepareNext() {
    clearTimeout(nextTimer);
    if (!ep.next_id || gone) return;
    try {
      const v = playable(await video("episode", { id: ep.next_id }));
      if (v.kind !== "convert" || (v.video && !converted.includes("video=h264"))) return;
      const ask = async () => {
        const r = await post("convert", { id: ep.next_id, ...kindOf(v), ahead: true }).catch(() => ({ state: "waiting" }));
        if (!gone && (r.state === "waiting" || r.state === "running")) nextTimer = setTimeout(ask, 20000);
      };
      if (!gone) await ask();
    } catch {
      // it's asked again when the next episode is opened
    }
  }

  // A styled or picture track is drawn over the video. The browser's own full screen shows the video element alone,
  // without the drawing: while a track is drawn, our button makes the box around both full screen instead.
  // Where only the video can be (iPhone, or Firefox's own button), the plain text shows meanwhile (pictures have none).
  const chosen = $derived(subs.find((t) => t.track === subChoice));
  const pictured = $derived(Boolean(chosen?.picture));
  const drawn = $derived(pictured || (chosen?.styled && canStyle()) ? subChoice : undefined);
  let drawing = $state("starting"); // starting, on or failed
  let videoAlone = $state(false);
  let screen = $state();
  const ownFull = $derived(Boolean(drawn) && drawing !== "failed" && document.fullscreenEnabled);

  $effect(() => {
    if (!el || !drawn) return;
    let left = false;
    let stop = () => {};
    drawing = "starting";
    (pictured ? drawPictures(el, ep.id, drawn, () => left) : drawStyled(el, ep.id, drawn, () => left, () => (drawing = "failed")))
      .then((remove) => {
        if (left) return remove();
        stop = remove;
        drawing = "on";
      })
      .catch((e) => {
        if (left) return;
        console.warn("subtitles:", e);
        drawing = "failed";
      });
    return () => {
      left = true;
      stop();
    };
  });

  $effect(() => {
    if (!el) return;
    const video = el;
    const look = () => (videoAlone = document.fullscreenElement === video);
    const alone = () => (videoAlone = true);
    const back = () => (videoAlone = false);
    document.addEventListener("fullscreenchange", look);
    video.addEventListener("webkitbeginfullscreen", alone);
    video.addEventListener("webkitendfullscreen", back);
    return () => {
      back();
      document.removeEventListener("fullscreenchange", look);
      video.removeEventListener("webkitbeginfullscreen", alone);
      video.removeEventListener("webkitendfullscreen", back);
    };
  });

  function toggleFull() {
    if (document.fullscreenElement) document.exitFullscreen();
    else screen.requestFullscreen().catch((e) => (saveNote = `Full screen didn't open: ${e.message}`));
  }

  // Subtitle choice → which <track> shows. Tracks are added by the markup below.
  $effect(() => {
    if (!el) return;
    const choice = !drawn || drawing === "failed" || videoAlone ? subChoice : "off";
    for (const t of el.textTracks) t.mode = t.id === choice ? "showing" : "disabled";
  });

  function chooseSubs(track) {
    subChoice = track;
    const t = subs.find((x) => x.track === track);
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
    if (startAt) {
      el.currentTime = startAt;
      startAt = 0;
    } else if (ep.position > 10 && !ep.watched && ep.position < (el.duration || ep.duration) - 5) {
      el.currentTime = ep.position;
      resumedFrom = ep.position;
    }
    el.play().catch(() => {}); // a browser that blocks autoplay leaves the play button
  }

  let nextAsked = false;
  function onPlay() {
    if (!nextAsked) prepareNext();
    nextAsked = true;
    cancelNext();
    clearInterval(timer);
    timer = setInterval(() => {
      askedAgain = false; // it has played for a while since the last time
      send();
    }, 10000);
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
      <a href={ep.live ? "#/" : `#/series/${ep.series_id}`}>← {ep.live ? "All series" : ep.series_title}</a>
      <span class="t">{[epNumber(ep), ep.title].filter(Boolean).join(" · ")}</span>
    {:else}
      <a href="#/">← All series</a>
    {/if}
  </div>

  {#if error}
    <p class="msg err center">{error}</p>
  {:else if ep?.live?.state === "failed"}
    <p class="msg err center">This can't be watched: {ep.live.message}.</p>
  {:else if ep && !verdict}
    <div class="center" aria-live="polite">
      <p>Getting the start of the video…</p>
      {#if ep.live.message}<p class="note">{ep.live.message}.</p>{/if}
    </div>
  {:else if ep && verdict}
    {#if verdict.kind === "no"}
      <div class="center">
        <p>Can't play this in this browser yet: {verdict.reason}.</p>
        <p class="note">A converted copy wouldn't play here either. Another browser or device may play it.</p>
      </div>
    {:else if verdict.kind === "convert" && !converted && !silentOk}
      <div class="center" aria-live="polite">
        {#if conv && (conv.state === "failed" || conv.state === "off")}
          <p>Can't play this as it is: {verdict.reason}. It couldn't be converted: {conv.error}.</p>
          {#if conv.state === "failed"}<button class="primary" onclick={() => ((conv = null), askCopy(true))}>Try again</button>{/if}
        {:else if conv?.state === "arriving"}
          <p>Can't play this as it is: {verdict.reason}. It can be converted once all of it has arrived.</p>
          <progress max="1" value={share} aria-label="Arrived"></progress>
          <p class="note">{Math.floor(share * 100)}% arrived.{ep.live.message ? ` ${ep.live.message}.` : ""}</p>
        {:else if verdict.video && (!conv || conv.state === "none")}
          <p>Can't play this as it is: {verdict.reason}.</p>
          {#if conv}
            <button class="primary" onclick={() => ((conv = { state: "waiting", progress: 0 }), askCopy())}>Convert it</button>
            <p class="note">The server makes a copy that plays here. That takes minutes for an episode, and can take hours for a film in 4K. You can leave and come back.</p>
          {/if}
        {:else}
          <p>{conv?.state === "running" ? "Converting" : "Waiting to convert"}: {verdict.reason}.</p>
          <progress max="1" value={conv?.state === "running" ? conv.progress : 0} aria-label="Converted"></progress>
          <p class="note">
            {#if conv?.note}{conv.note}.
            {:else if conv?.state === "running"}{Math.round(conv.progress * 100)}%{conv.left ? `, ${conv.left < 90 ? "about a minute" : `about ${Math.round(conv.left / 60)} minutes`} left` : ""}. It starts playing when it's done.{verdict.video ? " You can leave: it goes on." : ""}
            {:else}It starts when the server is free.{/if}
          </p>
        {/if}
        {#if verdict.silent}<button onclick={playSilent}>Play without sound now</button>{/if}
      </div>
    {:else}
      <!-- svelte-ignore a11y_media_has_caption -->
      <div class="screen" bind:this={screen}>
      <video
        bind:this={el}
        src={converted || `api/video/stream?id=${ep.id}`}
        controls
        controlslist={ownFull ? "nofullscreen" : undefined}
        ondblclick={() => ownFull && toggleFull()}
        playsinline
        preload="metadata"
        onloadedmetadata={onLoaded}
        onplay={onPlay}
        onpause={onPause}
        onended={onEnded}
        onerror={onError}
        onseeking={() => cancelNext()}
      >
        {#each textSubs as t (t.track)}
          <track id={t.track} kind="subtitles" label={t.title || t.lang || t.track} srclang={t.lang || undefined}
                 src={`api/video/subs?id=${ep.id}&track=${t.track}`} />
        {/each}
      </video>
      {#if ownFull}<button class="full small" onclick={toggleFull}>Full screen</button>{/if}
      </div>
      <div class="bar">
        <label>
          Subtitles
          <select value={subChoice} onchange={(e) => chooseSubs(e.currentTarget.value)}>
            <option value="off">Off</option>
            {#each subs as t (t.track)}
              <option value={t.track}>{[t.lang, t.title, t.forced ? "forced" : "", t.picture ? "pictures" : ""].filter(Boolean).join(" · ") || t.track}</option>
            {/each}
          </select>
        </label>
        {#if drawn && drawing === "starting"}<span class="note">Loading subtitles…</span>{/if}
        {#if drawn && drawing === "failed"}<span class="note">{pictured ? "These subtitles couldn't be drawn." : "Their styles couldn't be drawn; showing plain text."}</span>{/if}
        {#if !here}<span class="note">{Math.floor(share * 100)}% arrived{ep.live.message ? ` (${ep.live.message})` : ""}.{ep.subs.length ? " Subtitles come when all of it is here." : ""}</span>{/if}
        {#if unshown}<span class="note">{unshown} subtitle track(s) can't be shown.</span>{/if}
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
  .screen { position: relative; }
  .screen:fullscreen video { height: 100%; max-height: none; }
  .full { position: absolute; top: 10px; right: 10px; opacity: 0; transition: opacity 0.15s; }
  .screen:hover .full, .full:focus-visible { opacity: 1; }
  @media (hover: none) { .full { opacity: 0.8; } }
  .bar select { margin-left: 6px; }
  .note { color: #b8c0cc; }
  .grow { flex: 1; }
  .center { margin: auto; text-align: center; padding: 24px; max-width: 520px; }
  .center progress { width: 100%; accent-color: var(--accent); }
  .next { position: fixed; right: 20px; bottom: 80px; background: var(--panel); color: var(--text); border-radius: 10px;
          padding: 12px 14px; box-shadow: var(--shadow); display: flex; gap: 10px; align-items: center; }
  .next .go { color: var(--accent); font-weight: 600; }
</style>

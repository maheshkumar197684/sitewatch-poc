// Live video: per-site tiles that play the operator-only MP4 relay (/api/v1/video/...).
// Security: server values are placed with textContent / attributes only (no markup).
// The page never keeps video. At most MAX_PLAYING videos run at once; leaving the page or
// switching site empties every <video> so no stream keeps running in the background.
// The page opens no SSE stream: the ALERT highlight comes from the 2 s camera list poll.
"use strict";

(function () {
  const API = "/api/v1";
  const LIST_MS = 2000;
  const LIST_TIMEOUT_MS = 5000;
  const MAX_PLAYING = 4;
  const RETRY_MS = 30000; // a stream that failed is not asked for again before this
  const CONNECT_TIMEOUT_MS = 15000; // no first picture by then counts as a failure
  const STALL_MS = 10000; // a stalled stream that does not advance within this counts as ended
  const QUIET_MIN_MS = 30000; // only a stream that ran this long is reconnected at once
  const PIC_MS = 2000;
  const PIC_TIMEOUT_MS = 6000;
  const TICK_MS = 500;

  const $ = (id) => document.getElementById(id);

  const state = {
    enabled: null, // null until /video/config has answered
    data: null, // last camera list
    site: "",
    tiles: new Map(), // camera -> tile (current site only)
    order: [], // tiles connecting or playing, oldest first
    large: null, // the tile shown enlarged
    listBusy: false,
    picBusy: false,
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function videoUrl(tile) {
    return API + "/video/" + encodeURIComponent(tile.site) + "/" + encodeURIComponent(tile.camera) + ".mp4";
  }

  function pictureUrl(tile) {
    return (
      API + "/live/" + encodeURIComponent(tile.site) + "/" + encodeURIComponent(tile.camera) +
      ".jpg?t=" + Date.now()
    );
  }

  function setEmpty(text) {
    const empty = $("video-empty");
    empty.hidden = text === null;
    if (text !== null) empty.textContent = text;
  }

  // ---------- playing ---------------------------------------------------------------------

  function playingCount() {
    return state.order.length;
  }

  function clearTimers(tile) {
    clearTimeout(tile.connectTimer);
    clearTimeout(tile.stallTimer);
    tile.connectTimer = null;
    tile.stallTimer = null;
  }

  // Empty the <video> so the browser closes the stream.
  function stopVideo(tile) {
    clearTimers(tile);
    const i = state.order.indexOf(tile);
    if (i >= 0) state.order.splice(i, 1);
    tile.video.removeAttribute("src");
    tile.video.load();
    tile.video.hidden = true;
  }

  function stopPicture(tile) {
    if (tile.picPending) state.picBusy = false;
    tile.picPending = false;
    tile.img.removeAttribute("src");
    tile.img.hidden = true;
  }

  function startVideo(tile) {
    stopPicture(tile);
    clearTimers(tile);
    tile.mode = "connecting";
    tile.startedAt = Date.now();
    tile.playedAt = 0;
    if (state.order.indexOf(tile) < 0) state.order.push(tile);
    tile.video.hidden = false;
    tile.video.src = videoUrl(tile);
    const p = tile.video.play();
    if (p && typeof p.catch === "function") p.catch(() => {});
    tile.connectTimer = setTimeout(() => {
      if (tile.mode === "connecting") fail(tile);
    }, CONNECT_TIMEOUT_MS);
    paint(tile);
  }

  // The stream did not work: show the live picture and ask again after RETRY_MS.
  function fail(tile) {
    stopVideo(tile);
    tile.mode = "fallback";
    tile.retryAt = Date.now() + RETRY_MS;
    tile.notBefore = tile.retryAt; // survives an offline/online flap of the camera
    tile.lastPic = 0;
    tile.img.hidden = false;
    paint(tile);
  }

  // The stream ended or stalled. The server ends every stream after 10 minutes, which can
  // look like an error: a stream that ran for a while is reconnected quietly, once. Anything
  // that failed fast is a failure, so there is never a tight reconnect loop.
  function ended(tile) {
    if (tile.mode !== "playing" && tile.mode !== "connecting") return;
    const ranLong = tile.playedAt > 0 && Date.now() - tile.startedAt >= QUIET_MIN_MS;
    if (ranLong) {
      stopVideo(tile);
      startVideo(tile);
    } else {
      fail(tile);
    }
  }

  function pressPlay(tile) {
    if (tile.status === "offline") return;
    while (playingCount() >= MAX_PLAYING) {
      const oldest = state.order[0];
      stopVideo(oldest);
      oldest.mode = "idle";
      oldest.auto = false;
      paint(oldest);
    }
    tile.auto = true;
    startVideo(tile);
  }

  function wireVideo(tile) {
    const v = tile.video;
    v.addEventListener("playing", () => {
      if (!v.hasAttribute("src")) return;
      clearTimeout(tile.connectTimer);
      clearTimeout(tile.stallTimer);
      if (tile.mode === "connecting") tile.playedAt = Date.now();
      tile.mode = "playing";
      paint(tile);
    });
    v.addEventListener("error", () => {
      if (v.hasAttribute("src")) ended(tile);
    });
    v.addEventListener("ended", () => {
      if (v.hasAttribute("src")) ended(tile);
    });
    v.addEventListener("stalled", () => {
      if (!v.hasAttribute("src") || tile.mode !== "playing") return;
      const at = v.currentTime;
      clearTimeout(tile.stallTimer);
      tile.stallTimer = setTimeout(() => {
        if (v.hasAttribute("src") && v.currentTime === at) ended(tile);
      }, STALL_MS);
    });
    tile.img.addEventListener("load", () => {
      if (tile.picPending) state.picBusy = false;
      tile.picPending = false;
    });
    tile.img.addEventListener("error", () => {
      if (tile.picPending) state.picBusy = false;
      tile.picPending = false;
    });
  }

  // ---------- tiles -----------------------------------------------------------------------

  function buildTile(site, siteName, camera) {
    const root = el("div", "live-tile video-tile");
    root.tabIndex = 0;
    root.setAttribute("role", "button");
    root.setAttribute("aria-label", camera + ", " + siteName + ". Press Enter to enlarge.");
    root.dataset.testid = "video-tile";
    root.dataset.site = site;
    root.dataset.camera = camera;
    const frame = el("div", "live-frame");
    const video = el("video", "live-img video-el");
    video.muted = true;
    video.autoplay = true;
    video.playsInline = true;
    video.hidden = true;
    const img = el("img", "live-img");
    img.alt = "Live picture from " + camera;
    img.hidden = true;
    const play = el("button", "btn btn-sm video-play", "Play");
    play.type = "button";
    play.hidden = true;
    const badge = el("div", "live-badge");
    badge.hidden = true;
    const close = el("button", "btn btn-ghost btn-sm video-close", "Close");
    close.type = "button";
    close.hidden = true;
    frame.append(video, img, play, badge, close);
    const foot = el("div", "live-foot");
    const names = el("div", "live-names");
    names.append(el("span", "live-camera", camera), el("span", "live-site muted", siteName));
    const status = el("p", "live-status");
    status.dataset.testid = "video-status";
    foot.append(names, status);
    root.append(frame, foot);
    const tile = {
      root, frame, video, img, play, badge, close, statusEl: status,
      site, siteName, camera,
      status: "unknown", verdict: null, incidentId: null,
      mode: "idle", auto: true, retryAt: 0, notBefore: 0, lastPic: 0, picPending: false, picTimer: null,
      startedAt: 0, playedAt: 0, connectTimer: null, stallTimer: null,
    };
    wireVideo(tile);
    play.addEventListener("click", (ev) => {
      ev.stopPropagation();
      pressPlay(tile);
    });
    close.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeLarge();
    });
    root.addEventListener("click", (ev) => {
      if (ev.target.closest("a, button")) return;
      openLarge(tile);
    });
    root.addEventListener("keydown", (ev) => {
      if (ev.target !== root) return;
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        openLarge(tile);
      }
    });
    return tile;
  }

  function paintBadge(tile) {
    const b = tile.badge;
    b.replaceChildren();
    const v = tile.verdict;
    tile.root.classList.toggle("is-alert", v === "ALERT");
    tile.root.classList.toggle("is-review", v === "REVIEW");
    if (v !== "ALERT" && v !== "REVIEW") {
      b.hidden = true;
      return;
    }
    const a = el("a", "vchip vchip-sm " + (v === "ALERT" ? "vchip-alert" : "vchip-review"), v);
    a.href = "/#incident=" + encodeURIComponent(tile.incidentId || "");
    a.title = "Open this " + v + " in the console";
    b.append(a);
    b.hidden = false;
  }

  function paint(tile) {
    let text;
    if (tile.status === "offline") text = "Camera offline";
    else if (tile.mode === "connecting") text = "Connecting\u2026";
    else if (tile.mode === "playing") text = "Live video";
    else if (tile.mode === "fallback") text = "Video unavailable \u2014 showing live picture";
    else text = "Not playing";
    tile.statusEl.textContent = text;
    // An empty frame says why, centered (CSS draws data-state; no second text node).
    if (tile.status === "offline" || tile.mode === "connecting") tile.frame.dataset.state = text;
    else delete tile.frame.dataset.state;
    tile.root.classList.toggle("is-offline", tile.status === "offline");
    tile.root.classList.toggle("is-stale", tile.status === "offline" || tile.mode === "fallback");
    tile.play.hidden = !(tile.mode === "idle" && tile.status !== "offline");
  }

  // Start tiles that have never been stopped by the user while there is room.
  function autoFill() {
    for (const tile of state.tiles.values()) {
      if (playingCount() >= MAX_PLAYING) return;
      if (tile.mode === "idle" && tile.auto && tile.status !== "offline") startVideo(tile);
    }
  }

  function applyStatus(tile, c) {
    const wasOffline = tile.status === "offline";
    tile.status = c.status;
    tile.verdict = c.verdict;
    tile.incidentId = c.incident_id;
    paintBadge(tile);
    if (tile.status === "offline") {
      if (tile.mode !== "idle") {
        stopVideo(tile);
        stopPicture(tile);
        tile.mode = "idle";
      }
    } else if (wasOffline) {
      if (Date.now() < tile.notBefore) {
        // The relay failed a moment ago: keep the 30 s gate, show the live picture meanwhile.
        tile.mode = "fallback";
        tile.retryAt = tile.notBefore;
        tile.lastPic = 0;
        tile.img.hidden = false;
      } else {
        tile.mode = "idle";
      }
    }
    paint(tile);
  }

  function removeTile(tile) {
    if (state.large === tile) closeLarge();
    stopVideo(tile);
    stopPicture(tile);
    tile.root.remove();
    state.tiles.delete(tile.camera);
  }

  function clearTiles() {
    for (const tile of Array.from(state.tiles.values())) removeTile(tile);
  }

  function stopAll() {
    for (const tile of state.tiles.values()) {
      stopVideo(tile);
      stopPicture(tile);
      if (tile.mode !== "idle") tile.mode = "idle";
      paint(tile);
    }
  }

  // ---------- site picker and list --------------------------------------------------------

  function hashSite() {
    const m = /^#site=(.*)$/.exec(window.location.hash);
    if (!m) return "";
    try {
      return decodeURIComponent(m[1]);
    } catch (e) {
      return "";
    }
  }

  function renderSites(sites) {
    const select = $("video-site");
    const ids = sites.map((s) => s.site_id);
    const have = Array.from(select.options).map((o) => o.value);
    if (ids.join("\n") !== have.join("\n")) {
      select.replaceChildren();
      for (const s of sites) {
        const o = el("option", null, s.name);
        o.value = s.site_id;
        select.append(o);
      }
    }
    if (ids.indexOf(state.site) < 0) {
      const wanted = hashSite();
      // Without a usable #site=..., start on the first site that has cameras.
      const first = sites.find((s) => s.cameras.length > 0) || sites[0];
      state.site = ids.indexOf(wanted) >= 0 ? wanted : first ? first.site_id : "";
    }
    select.value = state.site;
  }

  function render() {
    const data = state.data;
    if (!data) return;
    renderSites(data.sites);
    const site = data.sites.find((s) => s.site_id === state.site);
    const grid = $("video-grid");
    const seen = new Set();
    if (site) {
      for (const c of site.cameras) {
        seen.add(c.camera);
        let tile = state.tiles.get(c.camera);
        if (!tile) {
          tile = buildTile(site.site_id, site.name, c.camera);
          state.tiles.set(c.camera, tile);
          grid.append(tile.root);
        }
        applyStatus(tile, c);
      }
    }
    for (const tile of Array.from(state.tiles.values())) {
      if (!seen.has(tile.camera)) removeTile(tile);
    }
    setEmpty(seen.size === 0 ? "No cameras reported for this site." : null);
    autoFill();
  }

  function setSite(id) {
    stopAll();
    closeLarge();
    clearTiles();
    state.site = id;
    window.history.replaceState(null, "", "#site=" + encodeURIComponent(id));
    render();
  }

  async function getJson(path) {
    // A hung request (console restarting) must not stop polling: abort it after a timeout.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), LIST_TIMEOUT_MS);
    try {
      const r = await fetch(API + path, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: ctl.signal,
      });
      if (r.status === 401) {
        stopAll(); // signed out: no stream may keep running
        window.location.assign("/login");
        return null;
      }
      if (!r.ok) throw new Error(path + " " + r.status);
      return await r.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async function poll() {
    if (state.listBusy || state.enabled === false) return;
    state.listBusy = true;
    try {
      if (state.enabled === null) {
        const cfg = await getJson("/video/config");
        if (cfg === null) return;
        state.enabled = cfg.enabled === true;
        if (!state.enabled) {
          $("video-tools").hidden = true;
          setEmpty("Live video is not configured");
          return;
        }
      }
      const data = await getJson("/live/cameras");
      if (data === null) return;
      state.data = data;
      render();
    } catch (e) {
      if (state.data === null) setEmpty("Cannot reach the console, retrying\u2026");
    } finally {
      state.listBusy = false;
    }
  }

  // ---------- enlarged view ---------------------------------------------------------------

  function openLarge(tile) {
    if (state.large) closeLarge();
    state.large = tile;
    tile.root.classList.add("is-large");
    tile.close.hidden = false;
    $("video-backdrop").hidden = false;
    tile.close.focus();
  }

  function closeLarge() {
    const tile = state.large;
    if (!tile) return;
    state.large = null;
    tile.root.classList.remove("is-large");
    tile.close.hidden = true;
    $("video-backdrop").hidden = true;
    if (tile.root.isConnected) tile.root.focus();
  }

  // ---------- ticks -----------------------------------------------------------------------

  function tick() {
    if (state.enabled !== true) return;
    const now = Date.now();
    let next = null;
    for (const tile of state.tiles.values()) {
      if (tile.mode !== "fallback") continue;
      if (now >= tile.retryAt) {
        if (playingCount() >= MAX_PLAYING) {
          tile.mode = "idle";
          tile.auto = false;
          stopPicture(tile);
          paint(tile);
        } else {
          startVideo(tile);
        }
        continue;
      }
      if (!tile.picPending && now - tile.lastPic >= PIC_MS && (!next || tile.lastPic < next.lastPic)) {
        next = tile;
      }
    }
    // One fallback picture at a time keeps the page inside the browser connection budget.
    if (next && !state.picBusy) {
      state.picBusy = true;
      next.picPending = true;
      next.lastPic = now;
      next.img.hidden = false;
      next.img.src = pictureUrl(next);
      const t = next;
      clearTimeout(t.picTimer);
      t.picTimer = setTimeout(() => {
        if (t.picPending) {
          t.picPending = false;
          state.picBusy = false;
        }
      }, PIC_TIMEOUT_MS);
    }
  }

  // ---------- start -----------------------------------------------------------------------

  document.addEventListener("DOMContentLoaded", () => {
    $("video-site").addEventListener("change", (ev) => setSite(ev.target.value));
    $("video-backdrop").addEventListener("click", closeLarge);
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && state.large) {
        ev.preventDefault();
        closeLarge();
      } else if (ev.key === "Tab" && state.large) {
        ev.preventDefault(); // the only control inside the enlarged view is Close
        state.large.close.focus();
      }
    });
    window.addEventListener("pagehide", stopAll);
    window.addEventListener("pageshow", (ev) => {
      if (ev.persisted) window.location.reload();
    });
    poll();
    setInterval(poll, LIST_MS);
    setInterval(tick, TICK_MS);
  });
})();

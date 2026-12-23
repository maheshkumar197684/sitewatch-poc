// Live cameras: a grid of pictures refreshed about every 2 s, only for tiles on screen.
// Security: server values are placed with textContent / attributes only (no markup).
// The page never keeps video; each picture is the newest frame the site box pushed.
"use strict";

(function () {
  const API = "/api/v1";
  const REFRESH_MS = 2000;
  const LIST_MS = 2000;
  const LIST_TIMEOUT_MS = 5000;
  const STALE_S = 10;
  // With the SSE stream and the list poll this stays under the browser limit of 6 per host.
  const MAX_IN_FLIGHT = 3;
  const SLOT_TIMEOUT_MS = 6000;
  const TICK_MS = 250;

  const $ = (id) => document.getElementById(id);

  const state = {
    tiles: new Map(), // "site/camera" -> tile
    visible: new Set(), // tiles currently on screen
    inFlight: 0,
    listAt: 0, // browser time the camera list was read
    filter: "",
    large: null, // { tile, entry, opener }
    source: null,
    listBusy: false,
    loaded: false, // the camera list has been read at least once
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  // ---------- state text ----------------------------------------------------------------

  function ageNow(tile) {
    if (tile.age === null) return null;
    return tile.age + (Date.now() - state.listAt) / 1000;
  }

  // `failed`: the last picture request for this image did not give a picture.
  function describe(tile, failed) {
    if (tile.status === "offline") return { text: "Camera offline", stale: true };
    const age = ageNow(tile);
    if (age === null) return { text: "No live picture yet", stale: true };
    if (failed) return { text: "Picture unavailable", stale: true };
    if (age > STALE_S) return { text: "No recent picture", stale: true };
    return { text: "updated " + Math.max(0, Math.round(age)) + " s ago", stale: false };
  }

  // ---------- pictures --------------------------------------------------------------------

  // `entry` is {img, lastStart, busy, slotTimer}: a tile picture or the enlarged picture.
  function newEntry(img) {
    return { img, lastStart: 0, busy: false, slotTimer: null, tile: null, failed: false };
  }

  function release(entry) {
    if (!entry.busy) return;
    entry.busy = false;
    clearTimeout(entry.slotTimer);
    if (state.inFlight > 0) state.inFlight -= 1;
  }

  function wantsPicture(tile) {
    // An offline camera with no picture has nothing to ask for.
    return !(tile.status === "offline" && tile.age === null);
  }

  function start(entry, tile) {
    entry.busy = true;
    entry.lastStart = Date.now();
    state.inFlight += 1;
    entry.slotTimer = setTimeout(() => release(entry), SLOT_TIMEOUT_MS);
    const url =
      API + "/live/" + encodeURIComponent(tile.site) + "/" + encodeURIComponent(tile.camera) +
      ".jpg?t=" + Date.now();
    entry.img.src = url;
  }

  function wireImage(entry) {
    entry.img.addEventListener("load", () => {
      release(entry);
      entry.failed = false;
      entry.img.classList.remove("is-broken");
      repaint(entry);
    });
    entry.img.addEventListener("error", () => {
      release(entry);
      entry.failed = true;
      entry.img.classList.add("is-broken");
      repaint(entry);
    });
  }

  function repaint(entry) {
    const tile = entry.tile || (state.large && state.large.entry === entry ? state.large.tile : null);
    if (tile) paintStatus(tile);
  }

  function due(entry, now) {
    return !entry.busy && now - entry.lastStart >= REFRESH_MS;
  }

  function schedule() {
    const now = Date.now();
    if (document.hidden) return;
    const todo = [];
    if (state.large && due(state.large.entry, now)) todo.push([state.large.entry, state.large.tile]);
    for (const tile of state.visible) {
      if (tile.hidden || !wantsPicture(tile)) continue;
      if (due(tile.entry, now)) todo.push([tile.entry, tile]);
    }
    todo.sort((a, b) => a[0].lastStart - b[0].lastStart); // longest waiting first
    for (const [entry, tile] of todo) {
      if (state.inFlight >= MAX_IN_FLIGHT) break;
      start(entry, tile);
    }
  }

  // ---------- tiles -----------------------------------------------------------------------

  function key(site, camera) {
    return site + "/" + camera;
  }

  function buildTile(site, siteName, camera) {
    const root = el("div", "live-tile");
    root.tabIndex = 0;
    root.setAttribute("role", "button");
    root.setAttribute("aria-label", camera + ", " + siteName + ". Press Enter to enlarge.");
    root.dataset.testid = "live-tile";
    root.dataset.site = site;
    root.dataset.camera = camera;
    const frame = el("div", "live-frame");
    const img = el("img", "live-img is-broken");
    img.alt = "Live picture from " + camera;
    frame.append(img);
    const badge = el("div", "live-badge");
    badge.hidden = true;
    frame.append(badge);
    const foot = el("div", "live-foot");
    const names = el("div", "live-names");
    names.append(el("span", "live-camera", camera), el("span", "live-site muted", siteName));
    const status = el("p", "live-status");
    status.dataset.testid = "live-status";
    foot.append(names, status);
    root.append(frame, foot);
    const tile = {
      root, frame, img, badge, statusEl: status,
      site, siteName, camera,
      status: "unknown", age: null, verdict: null, incidentId: null,
      hidden: false, entry: newEntry(img),
    };
    tile.entry.tile = tile;
    wireImage(tile.entry);
    root.addEventListener("click", (ev) => {
      if (ev.target.closest("a")) return;
      openLarge(tile, root);
    });
    root.addEventListener("keydown", (ev) => {
      if (ev.target !== root) return;
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        openLarge(tile, root);
      }
    });
    observer.observe(root);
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

  function paintStatus(tile) {
    const d = describe(tile, tile.entry.failed);
    tile.root.classList.toggle("is-stale", d.stale);
    tile.root.classList.toggle("is-offline", tile.status === "offline");
    tile.statusEl.textContent = d.text;
    // Without any picture there is nothing to show; the status text says why, and the empty
    // frame repeats it, centered (drawn by CSS from data-state, so it is not a second text node).
    tile.root.classList.toggle("has-picture", tile.age !== null);
    if (tile.age === null) tile.frame.dataset.state = d.text;
    else delete tile.frame.dataset.state;
    if (state.large && state.large.tile === tile) {
      $("live-large-status").textContent = describe(tile, state.large.entry.failed).text;
    }
  }

  function applyFilter() {
    let shown = 0;
    for (const tile of state.tiles.values()) {
      tile.hidden = state.filter !== "" && tile.site !== state.filter;
      tile.root.hidden = tile.hidden;
      if (!tile.hidden) shown += 1;
    }
    const empty = $("live-empty");
    empty.hidden = shown > 0;
    if (shown === 0 && state.loaded) {
      empty.textContent =
        state.filter !== "" ? "No cameras reported for this site." : "No cameras reported yet.";
    }
  }

  function render(data) {
    const grid = $("live-grid");
    const select = $("live-site");
    const seen = new Set();
    const known = new Set(Array.from(select.options).map((o) => o.value));
    for (const site of data.sites) {
      if (!known.has(site.site_id)) {
        const o = el("option", null, site.name);
        o.value = site.site_id;
        select.append(o);
      }
      for (const c of site.cameras) {
        const k = key(site.site_id, c.camera);
        seen.add(k);
        let tile = state.tiles.get(k);
        if (!tile) {
          tile = buildTile(site.site_id, site.name, c.camera);
          state.tiles.set(k, tile);
          grid.append(tile.root);
        }
        tile.status = c.status;
        tile.age = typeof c.age_s === "number" ? c.age_s : null;
        tile.verdict = c.verdict;
        tile.incidentId = c.incident_id;
        paintBadge(tile);
      }
    }
    for (const [k, tile] of state.tiles) {
      if (seen.has(k)) continue;
      observer.unobserve(tile.root);
      state.visible.delete(tile);
      release(tile.entry);
      tile.root.remove();
      state.tiles.delete(k);
    }
    state.listAt = Date.now();
    state.loaded = true;
    for (const tile of state.tiles.values()) paintStatus(tile);
    applyFilter();
    if (state.large && !state.tiles.has(key(state.large.tile.site, state.large.tile.camera))) {
      closeLarge();
    }
  }

  // ---------- camera list -----------------------------------------------------------------

  async function loadList() {
    if (state.listBusy) return;
    state.listBusy = true;
    // A hung request (console restarting) must not stop polling: abort it after LIST_TIMEOUT_MS.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), LIST_TIMEOUT_MS);
    try {
      const r = await fetch(API + "/live/cameras", {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: ctl.signal,
      });
      if (r.status === 401) {
        window.location.assign("/login");
        return;
      }
      if (!r.ok) throw new Error("camera list " + r.status);
      render(await r.json());
    } catch (e) {
      // Console unreachable (restarting?): keep what is shown and retry. Before the first
      // answer, say so instead of leaving "Loading cameras" on screen.
      if (!state.loaded) {
        const empty = $("live-empty");
        empty.textContent = "Cannot reach the console, retrying\u2026";
        empty.hidden = false;
      }
    } finally {
      clearTimeout(timer);
      state.listBusy = false;
    }
  }

  function connect() {
    if (state.source) state.source.close();
    const es = new EventSource(API + "/stream");
    state.source = es;
    es.addEventListener("open", loadList);
    // Incident events only mean "the camera list may have changed": fetch it again.
    es.addEventListener("incident", loadList);
    es.addEventListener("site", loadList);
    es.addEventListener("error", () => {
      if (es.readyState === EventSource.CLOSED) setTimeout(connect, 3000);
    });
  }

  // ---------- enlarged view ---------------------------------------------------------------

  function openLarge(tile, opener) {
    const box = $("live-large");
    const img = $("live-large-img");
    if (!state.large) {
      const entry = newEntry(img);
      wireImage(entry);
      state.large = { tile, entry, opener };
    } else {
      state.large.tile = tile;
      state.large.opener = opener;
    }
    $("live-large-title").textContent = tile.camera + " · " + tile.siteName;
    img.removeAttribute("src");
    img.classList.add("is-broken");
    state.large.entry.lastStart = 0;
    state.large.entry.failed = false;
    box.hidden = false;
    paintStatus(tile);
    $("live-large-close").focus();
    schedule();
  }

  function closeLarge() {
    if (!state.large) return;
    const { opener, entry } = state.large;
    release(entry);
    state.large = null;
    $("live-large").hidden = true;
    $("live-large-img").removeAttribute("src");
    if (opener && opener.isConnected) opener.focus();
  }

  // ---------- visibility ------------------------------------------------------------------

  const observer = new IntersectionObserver(
    (entries) => {
      for (const e of entries) {
        const tile = Array.from(state.tiles.values()).find((t) => t.root === e.target);
        if (!tile) continue;
        if (e.isIntersecting) state.visible.add(tile);
        else state.visible.delete(tile);
      }
      schedule();
    },
    { rootMargin: "0px" }
  );

  // ---------- start -----------------------------------------------------------------------

  document.addEventListener("DOMContentLoaded", () => {
    $("live-site").addEventListener("change", (ev) => {
      state.filter = ev.target.value;
      applyFilter();
    });
    $("live-large-close").addEventListener("click", closeLarge);
    $("live-large").addEventListener("click", (ev) => {
      if (ev.target === $("live-large")) closeLarge();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && state.large) {
        ev.preventDefault();
        closeLarge();
      } else if (ev.key === "Tab" && state.large) {
        ev.preventDefault(); // the only control inside the dialog is Close
        $("live-large-close").focus();
      }
    });
    loadList();
    connect();
    setInterval(loadList, LIST_MS);
    setInterval(schedule, TICK_MS);
    setInterval(() => {
      for (const tile of state.tiles.values()) paintStatus(tile);
    }, 1000);
  });
})();

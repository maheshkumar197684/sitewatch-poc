// Guard console: live sites, queue and incident detail over the operator API + SSE.
// Security: every value from the server is placed with textContent / attributes only
// (never as HTML markup). Requests are same-origin; the session cookie is SameSite=Strict.
"use strict";

(function () {
  const API = "/api/v1";
  const SITES_POLL_MS = 20000;
  const RETRY_MS = 3000;
  const AGO_TICK_MS = 30000;
  const FLASH_MS = 1800; // must match .qrow.is-new animation (0.6 s x 3)

  const STATUS_LABEL = {
    open: "Open",
    acknowledged: "Acknowledged",
    escalated: "Escalated",
    false_alarm: "False alarm",
    auto_closed: "Auto-closed",
  };
  // Handled by a guard: the detail shows no action buttons (also when archived).
  const HANDLED = new Set(["acknowledged", "false_alarm"]);

  const state = {
    sites: new Map(),
    queue: [],
    selected: null, // incident id
    incident: null, // full incident JSON for the selected id
    mediaTab: "snapshot",
    queueAlertIds: null, // Set of ALERT ids in the last rendered queue (null before first load)
    flashUntil: new Map(), // incident id -> epoch ms when its new-ALERT flash ends
    escalated: [],
    handled: [], // "Recently handled": acknowledged / false alarm, not yet archived
    clockOffset: 0, // server clock - browser clock (ms); the console may run on a demo clock
    muted: false,
    audio: null,
    source: null,
    busy: false,
    formVerdict: null, // R47: verdict shown when the open action form was opened
    formIncident: null, // R47: the incident id that verdict belongs to
  };

  // ---------- DOM helpers -------------------------------------------------------------

  const $ = (id) => document.getElementById(id);

  function el(tag, opts, children) {
    const node = document.createElement(tag);
    if (opts) {
      if (opts.cls) node.className = opts.cls;
      if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
      if (opts.attrs) {
        for (const [k, v] of Object.entries(opts.attrs)) {
          if (v !== undefined && v !== null && v !== false) node.setAttribute(k, String(v));
        }
      }
      if (opts.data) {
        for (const [k, v] of Object.entries(opts.data)) node.dataset[k] = String(v);
      }
    }
    for (const c of children || []) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  function icon(kind) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "vicon");
    const p = document.createElementNS(SVG_NS, "path");
    if (kind === "ALERT") {
      // warning triangle with exclamation mark
      p.setAttribute("d", "M8 1.2 15.3 14H.7zM7.1 5.6v4.3h1.8V5.6zm0 5.4v1.8h1.8V11z");
      p.setAttribute("fill-rule", "evenodd");
    } else {
      // eye: "have a look"
      p.setAttribute(
        "d",
        "M8 3.5C4.4 3.5 1.6 6 .6 8c1 2 3.8 4.5 7.4 4.5s6.4-2.5 7.4-4.5c-1-2-3.8-4.5-7.4-4.5zm0 7.2A2.7 2.7 0 1 1 8 5.3a2.7 2.7 0 0 1 0 5.4z"
      );
    }
    p.setAttribute("fill", "currentColor");
    svg.append(p);
    return svg;
  }

  function verdictChip(verdict, small) {
    const v = verdict === "ALERT" ? "alert" : verdict === "REVIEW" ? "review" : "dismissed";
    return el("span", { cls: "vchip vchip-" + v + (small ? " vchip-sm" : "") }, [
      verdict === "DISMISSED" ? null : icon(verdict),
      verdict,
    ]);
  }

  // ---------- time ----------------------------------------------------------------------

  // Site-local time (US format, Wardline.time in common.js) when the site has a zone,
  // otherwise UTC labelled as such.
  function siteTime(iso, siteId, seconds) {
    const site = state.sites.get(siteId);
    const t = window.Wardline.time.parts(iso, site && site.timezone, seconds);
    return t || { time: "–", zone: "" };
  }

  function timeNode(iso, siteId, seconds, cls) {
    const t = siteTime(iso, siteId, seconds);
    return el("span", { cls: cls || "time" }, [t.time, " ", el("small", { cls: "tz", text: t.zone })]);
  }

  function durationText(inc) {
    const start = Date.parse(inc.started_at);
    const end = Date.parse(inc.ended_at || inc.updated_at);
    if (!isFinite(start) || !isFinite(end) || end < start) return null;
    const s = Math.round((end - start) / 1000);
    if (s < 60) return s + " s";
    return Math.floor(s / 60) + " min " + (s % 60) + " s";
  }

  function serverNow() {
    return Date.now() + state.clockOffset;
  }

  // "just now", "4 min ago", "2 h 5 min ago": queue rows mix site time zones, so this is the
  // comparable figure.
  function agoText(iso) {
    const t = Date.parse(iso);
    if (!isFinite(t)) return "";
    const min = Math.floor((serverNow() - t) / 60000);
    if (min < 1) return "just now";
    if (min < 60) return min + " min ago";
    const h = Math.floor(min / 60);
    if (h < 48) return h + " h " + (min % 60) + " min ago";
    return Math.floor(h / 24) + " days ago";
  }

  function whenNode(inc) {
    return el("span", { cls: "qrow-when" }, [
      timeNode(inc.started_at, inc.site_id, false, "qrow-time"),
      el("span", { cls: "qrow-ago", data: { ago: inc.started_at }, text: agoText(inc.started_at) }),
    ]);
  }

  function refreshAgo() {
    document.querySelectorAll("[data-ago]").forEach((n) => {
      n.textContent = agoText(n.dataset.ago);
    });
  }

  function siteName(siteId) {
    const s = state.sites.get(siteId);
    return s ? s.name : siteId;
  }

  function summary(inc) {
    const bits = [];
    bits.push(inc.reasons && inc.reasons.length ? inc.reasons[0] : (inc.labels || []).join(", "));
    const dur = durationText(inc);
    if (dur) bits.push(dur);
    bits.push(Number(inc.top_score).toFixed(2));
    return bits.filter(Boolean).join(" · ");
  }

  // ---------- API -------------------------------------------------------------------------

  async function api(path, init) {
    const res = await fetch(API + path, Object.assign({ credentials: "same-origin" }, init || {}));
    if (res.status === 401) {
      window.location.assign("/login");
      throw new Error("signed out");
    }
    return res;
  }

  async function getJSON(path) {
    const res = await api(path);
    if (!res.ok) throw new Error(path + " -> HTTP " + res.status);
    return res.json();
  }

  // ---------- sites -----------------------------------------------------------------------

  async function loadSites() {
    const sites = await getJSON("/sites");
    state.sites = new Map(sites.map((s) => [s.site_id, s]));
    renderSites();
  }

  // A site's config error: the enricher's rules error and a wrong package or live_window_hours
  // in sites.yaml, shown together.
  function configError(s) {
    return [s.config_error, s.window_error].filter(Boolean).join("; ");
  }

  function skewText(seconds) {
    const min = Math.round(Math.abs(seconds) / 60);
    const amount = min >= 120 ? Math.round(min / 60) + " h" : min + " min";
    return "site clock " + amount + (seconds > 0 ? " ahead" : " behind");
  }

  function skewChip() {
    return el("span", {
      cls: "badge badge-skew badge-xs",
      data: { testid: "clock-skew" },
      text: "Clock skew — times approximate",
      attrs: { title: "The site's clock was implausible; times were replaced by the console's receive time" },
    });
  }

  function renderSites() {
    const list = $("sites");
    const items = [];
    for (const s of state.sites.values()) {
      const cams = Object.values(s.cameras || {});
      const camsOff = cams.filter((c) => c !== "online").length;
      const online = !!s.online;
      const row = el("li", { cls: "site" + (online ? "" : " is-offline"), data: { testid: "site-row" } }, [
        el("span", { cls: "dot " + (online ? (camsOff ? "dot-warn" : "dot-on") : "dot-off"), attrs: { "aria-hidden": "true" } }),
        el("span", { cls: "site-main" }, [
          el("span", { cls: "site-name", text: s.name }),
          el("span", { cls: "site-status" }, [
            // Green "Online" only when every camera is up; otherwise a neutral "Partly online".
            online
              ? camsOff
                ? el("span", { cls: "partial", text: "Partly online" })
                : el("span", { cls: "ok", text: "Online" })
              : el("span", { cls: "offline", text: "OFFLINE" }),
            online && cams.length
              ? el("span", {
                  cls: camsOff ? "warn" : "muted",
                  text: camsOff
                    ? camsOff + " of " + cams.length + (cams.length === 1 ? " camera" : " cameras") + " offline"
                    : cams.length + (cams.length === 1 ? " camera" : " cameras"),
                })
              : null,
          ]),
          s.clock_skew
            ? el("span", { cls: "config-error", data: { testid: "site-clock-skew" } }, [
                el("span", { cls: "badge badge-error", text: "Clock skew" }),
                el("span", { cls: "config-error-text", text: skewText(s.clock_skew_s) }),
              ])
            : null,
          configError(s)
            ? el("span", { cls: "config-error", attrs: { title: configError(s) } }, [
                el("span", { cls: "badge badge-error", text: "Config error" }),
                el("span", { cls: "config-error-text", text: configError(s) }),
              ])
            : null,
        ]),
        el("span", {
          cls: "open-count" + (s.open_incidents ? " has-open" : ""),
          text: s.open_incidents,
          attrs: { title: "Open incidents", "aria-label": s.open_incidents + " open incidents" },
        }),
      ]);
      items.push(row);
    }
    if (!items.length) items.push(el("li", { cls: "placeholder muted", text: "No sites configured." }));
    list.replaceChildren(...items);
  }

  // ---------- queue -----------------------------------------------------------------------

  async function loadQueue() {
    const items = await getJSON("/incidents?status=open&verdict=ALERT,REVIEW&limit=200");
    const prev = state.queueAlertIds;
    const alerts = new Set(items.filter((i) => i.verdict === "ALERT").map((i) => i.incident_id));
    const fresh = prev === null ? [] : [...alerts].filter((id) => !prev.has(id));
    const now = Date.now();
    for (const id of fresh) state.flashUntil.set(id, now + FLASH_MS);
    state.queueAlertIds = alerts;
    state.queue = items;
    if (items.some((i) => i.demo_time)) $("demo-time").hidden = false;
    renderQueue();
    if (fresh.length) playTone();
    if (state.selected === null && prev === null) {
      const linked = linkedIncident();
      if (linked) select(linked);
      else if (items.length) select(items[0].incident_id);
    }
  }

  // A phone push's click link opens the console at /#incident=<id> (CONSOLE_PUBLIC_URL).
  function linkedIncident() {
    const m = /^#incident=([A-Za-z0-9._-]+)$/.exec(window.location.hash);
    return m ? m[1] : null;
  }

  // Keeps a new-ALERT flash running for its full duration even when rows are rebuilt:
  // the rebuilt row resumes the animation where the old one was (negative delay).
  function applyFlash(row, id) {
    const until = state.flashUntil.get(id);
    if (until === undefined) return;
    const left = until - Date.now();
    if (left <= 0) {
      state.flashUntil.delete(id);
      return;
    }
    row.classList.add("is-new");
    row.style.animationDelay = "-" + (FLASH_MS - left) + "ms"; // CSSOM, allowed by the CSP
  }

  function renderQueue() {
    const box = $("queue");
    $("queue-count").textContent = String(state.queue.length);
    if (!state.queue.length) {
      box.replaceChildren(
        el("div", { cls: "queue-empty" }, [
          el("p", { text: "All clear — no open incidents." }),
          el("p", { cls: "muted small", text: "New ALERTs appear here with a tone." }),
        ])
      );
      return;
    }
    const rows = state.queue.map((inc) => {
      const v = inc.verdict === "ALERT" ? "alert" : "review";
      const selected = inc.incident_id === state.selected;
      const row = el(
        "button",
        {
          cls: "qrow qrow-" + v + (selected ? " is-selected" : ""),
          attrs: { type: "button", "aria-pressed": selected ? "true" : "false" },
          data: { testid: "queue-row", id: inc.incident_id },
        },
        [
          el("span", { cls: "qrow-top" }, [
            verdictChip(inc.verdict),
            el("span", { cls: "qrow-where" }, [
              el("span", { cls: "qrow-site", text: siteName(inc.site_id) }),
              el("span", { cls: "sep", text: " · " }),
              el("span", { cls: "qrow-cam", text: inc.camera }),
            ]),
            whenNode(inc),
          ]),
          el("span", { cls: "qrow-sub" }, [inc.clock_skew ? skewChip() : null, summary(inc)]),
        ]
      );
      applyFlash(row, inc.incident_id);
      row.addEventListener("click", () => select(inc.incident_id));
      return row;
    });
    box.replaceChildren(...rows);
  }

  // ---------- escalated / in progress -----------------------------------------------------

  // Escalated incidents always show until they are handled, however old they are: every page
  // of them is fetched, with no cap on the list.
  const ESCALATED_PAGE = 100;
  async function loadEscalated() {
    const all = [];
    const seen = new Set();
    for (let offset = 0; ; offset += ESCALATED_PAGE) {
      const page = await getJSON(
        "/incidents?status=escalated&limit=" + ESCALATED_PAGE + "&offset=" + offset
      );
      for (const inc of page) {
        if (!seen.has(inc.incident_id)) {
          seen.add(inc.incident_id);
          all.push(inc);
        }
      }
      if (page.length < ESCALATED_PAGE) break;
    }
    state.escalated = all;
    renderEscalated();
  }

  function renderEscalated() {
    const box = $("escalated");
    $("escalated-count").textContent = String(state.escalated.length);
    if (!state.escalated.length) {
      box.replaceChildren(el("p", { cls: "muted small escalated-none", text: "No escalated incidents." }));
      return;
    }
    const rows = state.escalated.map((inc) => {
      const selected = inc.incident_id === state.selected;
      const row = el(
        "button",
        {
          cls: "erow" + (selected ? " is-selected" : ""),
          attrs: { type: "button", "aria-pressed": selected ? "true" : "false" },
          data: { testid: "escalated-row", id: inc.incident_id },
        },
        [
          verdictChip(inc.verdict, true),
          el("span", { cls: "erow-where" }, [
            el("span", { cls: "qrow-site", text: siteName(inc.site_id) }),
            el("span", { cls: "sep", text: " · " }),
            el("span", { cls: "qrow-cam", text: inc.camera }),
          ]),
          whenNode(inc),
        ]
      );
      row.addEventListener("click", () => select(inc.incident_id));
      return row;
    });
    box.replaceChildren(...rows);
  }

  // ---------- recently handled ------------------------------------------------------------

  // Each row stays until its site's window has passed and the incident moves to the Archive.
  async function loadHandled() {
    const data = await getJSON("/handled?limit=100");
    state.handled = data.items || [];
    renderHandled();
  }

  function handledHow(item) {
    if (item.status === "false_alarm") return "False alarm" + (item.reason ? ": " + item.reason : "");
    return STATUS_LABEL[item.status] || item.status;
  }

  function renderHandled() {
    const box = $("handled");
    $("handled-count").textContent = String(state.handled.length);
    if (!state.handled.length) {
      box.replaceChildren(
        el("p", { cls: "muted small handled-none", data: { testid: "handled-empty" }, text: "Nothing handled in this window." })
      );
      return;
    }
    const rows = state.handled.map((item) => {
      const selected = item.incident_id === state.selected;
      const site = state.sites.has(item.site_id) ? siteName(item.site_id) : item.site_name;
      // A link, not a button: these rows open an incident to read, they take no action.
      const row = el(
        "a",
        {
          cls: "hrow" + (selected ? " is-selected" : ""),
          attrs: { href: "#incident=" + encodeURIComponent(item.incident_id), "aria-current": selected ? "true" : null },
          data: { testid: "handled-row", id: item.incident_id },
        },
        [
          el("span", { cls: "hrow-top" }, [
            verdictChip(item.verdict, true),
            el("span", { cls: "erow-where" }, [
              el("span", { cls: "qrow-site", text: site }),
              el("span", { cls: "sep", text: " · " }),
              el("span", { cls: "qrow-cam", text: item.camera }),
            ]),
          ]),
          el("span", { cls: "hrow-sub" }, [
            el("span", { cls: "hrow-how", text: handledHow(item) }),
            item.handled_by ? " by " : null,
            item.handled_by ? el("span", { cls: "hrow-who", text: item.handled_by }) : null,
            item.handled_at ? " · " : null,
            item.handled_at ? timeNode(item.handled_at, item.site_id, false, "hrow-time") : null,
          ]),
        ]
      );
      row.addEventListener("click", (ev) => {
        ev.preventDefault();
        select(item.incident_id);
      });
      return row;
    });
    box.replaceChildren(...rows);
  }

  function moveSelection(delta) {
    if (!state.queue.length) return;
    let idx = state.queue.findIndex((i) => i.incident_id === state.selected);
    idx = idx < 0 ? 0 : Math.min(state.queue.length - 1, Math.max(0, idx + delta));
    select(state.queue[idx].incident_id);
    const btn = document.querySelector('.qrow[data-id="' + CSS.escape(state.queue[idx].incident_id) + '"]');
    if (btn) btn.focus();
  }

  // ---------- detail ----------------------------------------------------------------------

  async function select(id) {
    if (state.selected !== id) {
      state.mediaTab = "snapshot";
      setFeedback("", "");
      closeForms();
      // R47: until this incident's detail has loaded, nothing on screen describes it, so no
      // action may be taken (it would carry the previous incident's verdict).
      state.incident = null;
      $("actions").hidden = true;
    }
    state.selected = id;
    document.querySelectorAll(".qrow, .erow, .hrow").forEach((r) => {
      const on = r.dataset.id === id;
      r.classList.toggle("is-selected", on);
      if (r.classList.contains("hrow")) {
        if (on) r.setAttribute("aria-current", "true");
        else r.removeAttribute("aria-current");
      } else {
        r.setAttribute("aria-pressed", on ? "true" : "false");
      }
    });
    await loadDetail();
  }

  async function loadDetail() {
    const id = state.selected;
    if (id === null) return;
    const res = await api("/incidents/" + encodeURIComponent(id));
    if (id !== state.selected) return;
    if (!res.ok) {
      state.incident = null;
      $("detail-body").replaceChildren(el("p", { cls: "muted", text: "This incident is no longer available." }));
      $("actions").hidden = true;
      return;
    }
    state.incident = await res.json();
    renderDetail();
  }

  function mediaBox(inc) {
    const id = encodeURIComponent(inc.incident_id);
    const stamp = encodeURIComponent(inc.updated_at || "");
    const tabs = el("div", { cls: "tabs", attrs: { role: "tablist", "aria-label": "Media" } });
    const panel = el("div", { cls: "media", attrs: { role: "tabpanel" } });
    for (const [key, label] of [["snapshot", "Snapshot"], ["clip", "Clip"]]) {
      const b = el("button", {
        cls: "tab",
        text: label,
        attrs: { type: "button", role: "tab", "aria-selected": state.mediaTab === key ? "true" : "false" },
      });
      b.addEventListener("click", () => {
        state.mediaTab = key;
        renderDetail();
      });
      tabs.append(b);
    }
    if (state.mediaTab === "snapshot") {
      if (inc.has_snapshot) {
        const img = el("img", {
          attrs: {
            src: API + "/incidents/" + id + "/snapshot?v=" + stamp,
            alt: "Snapshot from " + siteName(inc.site_id) + ", " + inc.camera,
          },
          data: { fallback: "Snapshot could not be displayed" },
        });
        panel.append(img);
      } else {
        panel.append(el("span", { cls: "media-empty", text: "No snapshot yet" }));
      }
    } else if (inc.has_clip) {
      const video = el("video", {
        attrs: { src: API + "/incidents/" + id + "/clip?v=" + stamp, controls: "", preload: "metadata", playsinline: "" },
      });
      panel.append(video);
    } else {
      panel.append(
        el("span", { cls: "media-empty" }, [
          el("span", { text: "Clip pending" }),
          el("small", { cls: "muted", text: "The site uploads the clip after the event ends." }),
        ])
      );
    }
    const caption = el("p", {
      cls: "media-caption muted small",
      text: state.mediaTab === "snapshot" ? "Bounding box drawn by the detector." : "Short clip around the event.",
    });
    return el("div", { cls: "media-wrap" }, [tabs, panel, caption]);
  }

  function renderDetail() {
    const inc = state.incident;
    if (!inc) return;
    $("detail-empty").hidden = true;
    const body = $("detail-body");
    const dur = durationText(inc);
    const meta = el("p", { cls: "detail-meta" }, [
      "Started ",
      timeNode(inc.started_at, inc.site_id, true),
      dur ? " · " + dur : "",
      " · score " + Number(inc.top_score).toFixed(2),
    ]);
    const head = el("div", { cls: "detail-head" }, [
      el("div", { cls: "detail-title-row" }, [
        verdictChip(inc.verdict),
        el("h3", { cls: "detail-title" }, [
          el("span", { text: siteName(inc.site_id) }),
          el("span", { cls: "sep", text: " · " }),
          el("span", { text: inc.camera }),
        ]),
        el("span", { cls: "status status-" + inc.status, text: STATUS_LABEL[inc.status] || inc.status }),
        inc.demo_time ? el("span", { cls: "badge badge-demo badge-xs", text: "DEMO TIME" }) : null,
        inc.clock_skew ? skewChip() : null,
      ]),
      meta,
    ]);

    const rules = (inc.rule_ids || []).length
      ? el("span", { cls: "chips" }, inc.rule_ids.map((r) => el("span", { cls: "chip mono", text: r })))
      : el("span", { cls: "muted", text: "No specific rule — safety bias (person during monitored hours)" });
    const reasons = (inc.reasons || []).length
      ? el("ul", { cls: "reasons" }, inc.reasons.map((r) => el("li", { text: r })))
      : el("span", { cls: "muted", text: "None recorded" });
    const why = el("section", { cls: "why" }, [
      el("h4", { text: "Why" }),
      el("dl", { cls: "why-list" }, [
        el("div", {}, [el("dt", { text: "Rule" }), el("dd", {}, [rules])]),
        el("div", {}, [el("dt", { text: "Reasons" }), el("dd", {}, [reasons])]),
        el("div", {}, [
          el("dt", { text: "Objects" }),
          el("dd", { text: (inc.labels || []).join(", ") || "–" }),
        ]),
        el("div", {}, [el("dt", { text: "Incident" }), el("dd", { cls: "mono small", text: inc.incident_id })]),
      ]),
    ]);
    const ai = inc.description
      ? el("section", { cls: "ai" }, [
          el("h4", { text: "AI description — verify visually" }),
          el("p", { text: inc.description }),
        ])
      : null;
    // An incident that moved while selected stays on screen, with a way to find it again.
    const moved = inc.archived
      ? el("p", { cls: "archived-note", data: { testid: "archived-note" }, attrs: { role: "status" } }, [
          el("span", { text: "Moved to the Archive." }),
          " ",
          el("a", { attrs: { href: archiveHref(inc) }, text: "Open it in the Archive" }),
        ])
      : null;
    const tools = el("div", { cls: "detail-tools", data: { testid: "evidence-slot" } }, evidenceLink(inc));
    body.replaceChildren(head, moved || "", mediaBox(inc), why, ai || "", tools);
    body.hidden = false;
    const actions = $("actions");
    actions.hidden = false;
    // Already handled (or archived, which is view-only): the detail is for reading only.
    const readOnly = !!inc.archived || HANDLED.has(inc.status);
    actions.querySelector(".action-buttons").hidden = readOnly;
    if (readOnly) closeForms();
    const closed = inc.status === "auto_closed";
    for (const b of actions.querySelectorAll(".action-buttons button")) b.disabled = closed || readOnly || state.busy;
    if (closed && !readOnly) setFeedback(conflictText(inc), "error");
  }

  // Evidence zip (A5): a plain link, so the browser saves it and the page stays.
  function evidenceLink(inc) {
    return [
      el("a", {
        cls: "btn btn-ghost btn-sm",
        attrs: { href: API + "/incidents/" + encodeURIComponent(inc.incident_id) + "/evidence.zip", download: "" },
        text: "Download evidence",
      }),
      el("span", { cls: "muted small", text: "A zip with a details sheet, plus the photo and clip when saved. Each download is audited." }),
    ];
  }

  // The Archive page opens the incident's day (site-local) for its site, with it selected.
  function archiveHref(inc) {
    return (
      "/archive?day=" + encodeURIComponent(inc.local_day || "") +
      "&site=" + encodeURIComponent(inc.site_id) +
      "&incident=" + encodeURIComponent(inc.incident_id)
    );
  }

  // ---------- actions ---------------------------------------------------------------------

  // R27: the API answers 409 both for incidents the site dismissed and for auto-closed ones,
  // and for incidents that have moved to the Archive (view-only).
  function conflictText(inc) {
    if (inc && inc.archived) return "This incident has moved to the Archive and cannot be actioned.";
    if (inc && inc.verdict === "DISMISSED") {
      return "Already dismissed by the site — nothing to action. It is listed under Noise vs alerts.";
    }
    return "This incident was auto-closed by the site and cannot be actioned.";
  }

  function setFeedback(text, kind) {
    const f = $("action-feedback");
    f.textContent = text;
    f.className = "feedback" + (kind ? " feedback-" + kind : "");
  }

  // R47: the loaded detail is the incident the guard selected (not a previous one).
  function detailMatches(id) {
    return id !== null && state.incident !== null && state.incident.incident_id === id;
  }

  function closeForms() {
    state.formVerdict = null;
    state.formIncident = null;
    for (const [btn, form] of [["btn-escalate", "form-escalate"], ["btn-false", "form-false"]]) {
      $(form).hidden = true;
      $(btn).setAttribute("aria-expanded", "false");
    }
  }

  function openForm(btnId, formId, focusId) {
    const wasOpen = !$(formId).hidden;
    closeForms();
    if (wasOpen || !detailMatches(state.selected)) return;
    $(formId).hidden = false;
    $(btnId).setAttribute("aria-expanded", "true");
    // R47: the verdict on screen when the guard started this decision. A live raise while the
    // form is open re-renders the chip, but the guard may not look up from the form.
    state.formVerdict = state.incident.verdict;
    state.formIncident = state.incident.incident_id;
    $(focusId).focus();
  }

  async function act(body, successText) {
    const id = state.selected;
    if (state.busy || !detailMatches(id)) return;
    // R47: tell the console which verdict the guard was looking at (when the form was opened,
    // or now for one-click Acknowledge), so an action can never land on a raise (e.g.
    // REVIEW -> ALERT) the guard did not see. The console answers 409 verdict_changed. The
    // verdict is always that of the incident being POSTed, and the id is sent with it.
    if (state.formVerdict !== null && state.formIncident !== id) {
      closeForms();
      setFeedback("The selected incident changed — review it and try again.", "error");
      return;
    }
    const seen = state.formVerdict !== null ? state.formVerdict : state.incident.verdict;
    body = Object.assign({}, body, { seen_verdict: seen, seen_incident_id: id });
    state.busy = true;
    const buttons = document.querySelectorAll("#actions button");
    buttons.forEach((b) => (b.disabled = true));
    setFeedback("Saving…", "");
    try {
      const res = await api("/incidents/" + encodeURIComponent(id) + "/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      // The guard may have selected another incident while this request was in flight: only
      // touch the detail, forms and feedback if this incident is still the selected one.
      const still = () => id === state.selected;
      if (res.ok) {
        const updated = await res.json();
        if (still()) {
          closeForms();
          $("escalate-note").value = "";
          $("false-note").value = "";
          $("false-reason").selectedIndex = 0;
          setFeedback(successText, "ok");
          state.incident = updated;
        }
      } else if (!still()) {
        /* result for an incident no longer on screen; the queue refresh shows its state */
      } else if (res.status === 409) {
        let detail = null;
        try {
          detail = (await res.json()).detail;
        } catch (e) {
          /* no JSON body */
        }
        let current = state.incident;
        try {
          const r = await api("/incidents/" + encodeURIComponent(id));
          if (r.ok) current = await r.json();
        } catch (e) {
          /* keep what we have */
        }
        if (!still()) {
          /* the guard moved on while we re-fetched */
        } else if (detail && detail.code === "verdict_changed") {
          // Nothing was saved; the incident stays in the queue. Show the new verdict and make
          // the guard look again before choosing (the form inputs are kept).
          closeForms();
          state.incident = current;
          setFeedback(detail.message || "Verdict changed — review again.", "error");
        } else {
          setFeedback(conflictText(current), "error");
        }
      } else if (res.status === 404) {
        setFeedback("This incident no longer exists.", "error");
      } else if (res.status === 422) {
        setFeedback("Check the form and try again.", "error");
      } else if (res.status === 403) {
        setFeedback("The console refused the request. Reload the page and try again.", "error");
      } else {
        setFeedback("Action failed (HTTP " + res.status + "). Try again.", "error");
      }
    } catch (e) {
      if (id === state.selected) setFeedback("Cannot reach the console. Try again.", "error");
    } finally {
      state.busy = false;
      buttons.forEach((b) => (b.disabled = false));
      if (detailMatches(state.selected)) renderDetail();
      refreshSoon({ queue: true, sites: true });
    }
  }

  function wireActions() {
    $("btn-ack").addEventListener("click", () => act({ action: "acknowledge" }, "Acknowledged."));
    $("btn-escalate").addEventListener("click", () => openForm("btn-escalate", "form-escalate", "escalate-note"));
    $("btn-false").addEventListener("click", () => openForm("btn-false", "form-false", "false-reason"));
    $("form-escalate").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const note = $("escalate-note").value.trim();
      if (!note) {
        setFeedback("Add a note: who you called or what you saw.", "error");
        $("escalate-note").focus();
        return;
      }
      act({ action: "escalate", note: note }, "Escalated. Note saved to the audit trail.");
    });
    $("form-false").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const reason = $("false-reason").value;
      if (!reason) {
        setFeedback("Choose a reason.", "error");
        $("false-reason").focus();
        return;
      }
      act(
        { action: "false_alarm", reason: reason, note: $("false-note").value.trim() },
        "False alarm recorded: " + reason + "."
      );
    });
    document.querySelectorAll("#actions [data-cancel]").forEach((b) =>
      b.addEventListener("click", () => {
        closeForms();
        setFeedback("", "");
      })
    );
  }

  // ---------- header metrics ------------------------------------------------------------

  async function loadHeader() {
    // Each site is counted over its own live window (12 or 24 h, from its package).
    const m = await getJSON("/metrics/noise?window=site");
    const box = $("noise-header");
    const set = (k, v) => {
      const n = box.querySelector('[data-k="' + k + '"]');
      if (n) n.textContent = String(v);
    };
    set("motion", m.motion_triggers);
    set("motion-word", m.motion_triggers === 1 ? "motion trigger" : "motion triggers");
    set("alerts", m.alerts);
    set("alerts-word", m.alerts === 1 ? "alert" : "alerts");
    set("reviews", m.reviews);
    set("reviews-word", m.reviews === 1 ? "review" : "reviews");
    // A zero is not an ALERT or REVIEW: only non-zero counts carry the verdict color.
    const tint = (k, cls, on) => {
      const n = box.querySelector('[data-k="' + k + '"]');
      if (n) n.classList.toggle(cls, on);
    };
    tint("alerts", "t-alert", m.alerts > 0);
    tint("reviews", "t-review", m.reviews > 0);
  }

  // ---------- sound -----------------------------------------------------------------------

  function audioReady() {
    return !!state.audio && state.audio.state === "running";
  }

  // Create/resume the AudioContext. Must run inside a user gesture (click, tap, key).
  // Returns a promise that settles once the context is running (or failed to start).
  function unlockAudio() {
    if (state.muted) return Promise.resolve();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return Promise.resolve();
    let p = Promise.resolve();
    try {
      if (!state.audio) state.audio = new Ctx();
      if (state.audio.state === "suspended") p = state.audio.resume();
    } catch (e) {
      state.audio = null;
    }
    return p.then(renderSound, renderSound);
  }

  function beep(notes, level) {
    const ctx = state.audio;
    if (state.muted || !ctx || ctx.state !== "running") return; // browsers block audio until a gesture
    const t = ctx.currentTime + 0.01;
    notes.forEach(([dt, freq]) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t + dt);
      gain.gain.exponentialRampToValueAtTime(level, t + dt + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + dt + 0.16);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t + dt);
      osc.stop(t + dt + 0.18);
    });
  }

  function playTone() {
    beep(
      [
        [0, 880],
        [0.2, 660],
      ],
      0.22
    );
  }

  function playBlip() {
    beep([[0, 990]], 0.08); // short, quiet confirmation that sound works
  }

  function renderSound() {
    const btn = $("sound-toggle");
    const label = $("sound-label");
    const ready = audioReady();
    btn.setAttribute("aria-pressed", state.muted ? "false" : "true");
    btn.classList.toggle("is-muted", state.muted);
    btn.classList.toggle("is-pending", !state.muted && !ready);
    label.textContent = state.muted ? "Muted" : ready ? "Sound on" : "Click to enable sound";
    btn.title = state.muted ? "Unmute the ALERT tone" : ready ? "Mute the ALERT tone" : "Enable the ALERT tone";
  }

  function persistMuted(muted) {
    try {
      window.localStorage.setItem("sitewatch.muted", muted ? "1" : "0");
    } catch (e) {
      /* private mode: keep the in-memory value */
    }
  }

  function wireSound() {
    try {
      state.muted = window.localStorage.getItem("sitewatch.muted") === "1";
    } catch (e) {
      state.muted = false;
    }
    const toggle = $("sound-toggle");
    toggle.addEventListener("click", () => {
      if (state.muted) {
        // Explicit unmute.
        state.muted = false;
        persistMuted(false);
        unlockAudio().then(playBlip);
      } else if (!audioReady()) {
        // Sound is on but the browser has not allowed it yet: this click only unlocks it.
        unlockAudio().then(playBlip);
      } else {
        // Explicit mute: the only path that stores "muted".
        state.muted = true;
        persistMuted(true);
      }
      renderSound();
    });
    // Any other gesture on the page also unlocks audio (taps count via click/touchend).
    const unlock = (ev) => {
      if (ev.target instanceof Element && ev.target.closest("#sound-toggle")) return;
      if (!audioReady()) unlockAudio();
    };
    for (const type of ["pointerdown", "click", "touchend", "keydown"]) {
      document.addEventListener(type, unlock, { passive: true, capture: true });
    }
    renderSound();
  }

  // ---------- live stream -----------------------------------------------------------------

  function setLive(kind) {
    const ind = $("live-indicator");
    ind.dataset.state = kind;
    ind.textContent = kind === "live" ? "LIVE" : kind === "connecting" ? "CONNECTING" : "RECONNECTING";
  }

  const pending = { queue: false, sites: false, header: false, detail: false };
  let timer = null;
  function refreshSoon(what) {
    for (const k of Object.keys(what)) if (what[k]) pending[k] = true;
    if (timer !== null) return;
    timer = setTimeout(async () => {
      timer = null;
      const todo = Object.assign({}, pending);
      for (const k of Object.keys(pending)) pending[k] = false;
      try {
        if (todo.sites) await loadSites();
        const jobs = [];
        if (todo.queue) jobs.push(loadQueue(), loadEscalated(), loadHandled());
        if (todo.header) jobs.push(loadHeader());
        if (todo.detail) jobs.push(loadDetail());
        await Promise.all(jobs);
      } catch (e) {
        /* transient; the next event or poll retries */
      }
    }, 120);
  }

  function connect() {
    if (state.source) state.source.close();
    setLive(state.source ? "reconnecting" : "connecting");
    const es = new EventSource(API + "/stream");
    state.source = es;
    es.addEventListener("open", () => {
      setLive("live");
      // Anything that happened while disconnected is picked up by a full refresh.
      refreshSoon({ queue: true, sites: true, header: true, detail: true });
    });
    es.addEventListener("incident", (ev) => {
      let d = {};
      try {
        d = JSON.parse(ev.data);
      } catch (e) {
        /* ignore malformed */
      }
      refreshSoon({ queue: true, sites: true, header: true, detail: d.incident_id === state.selected });
    });
    es.addEventListener("media", (ev) => {
      let d = {};
      try {
        d = JSON.parse(ev.data);
      } catch (e) {
        /* ignore malformed */
      }
      if (d.incident_id === state.selected) refreshSoon({ detail: true });
    });
    // The archive mover moves handled incidents out of the live lists (or a late raise brings
    // one back): refresh the lists, and the detail when it shows one of them.
    es.addEventListener("audit", (ev) => {
      let d = {};
      try {
        d = JSON.parse(ev.data);
      } catch (e) {
        /* ignore malformed */
      }
      if (d.action !== "archive moved" && d.action !== "archive returned") return;
      const ids = (d.detail && d.detail.incident_ids) || [];
      const mine = state.selected !== null && (d.incident_id === state.selected || ids.includes(state.selected));
      refreshSoon({ queue: true, sites: true, detail: mine });
    });
    es.addEventListener("site", () => refreshSoon({ sites: true }));
    es.addEventListener("metrics", () => refreshSoon({ header: true }));
    es.addEventListener("error", async () => {
      setLive("reconnecting");
      if (es.readyState !== EventSource.CLOSED) return; // the browser retries by itself
      try {
        await api("/sites"); // redirects to /login if the session ended
      } catch (e) {
        /* offline: retry below */
      }
      setTimeout(connect, RETRY_MS);
    });
  }

  // ---------- start -----------------------------------------------------------------------

  document.addEventListener("DOMContentLoaded", async () => {
    const root = document.querySelector("main.console");
    const serverAt = root ? Date.parse(root.dataset.serverNow || "") : NaN;
    if (isFinite(serverAt)) state.clockOffset = serverAt - Date.now();
    wireActions();
    wireSound();
    $("queue").addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown" || ev.key === "j") {
        ev.preventDefault();
        moveSelection(1);
      } else if (ev.key === "ArrowUp" || ev.key === "k") {
        ev.preventDefault();
        moveSelection(-1);
      }
    });
    try {
      await loadSites();
      await Promise.all([loadQueue(), loadEscalated(), loadHandled(), loadHeader()]);
    } catch (e) {
      /* the stream's open event refreshes again */
    }
    connect();
    window.addEventListener("hashchange", () => {
      const linked = linkedIncident();
      if (linked) select(linked);
    });
    setInterval(() => refreshSoon({ sites: true }), SITES_POLL_MS);
    setInterval(refreshAgo, AGO_TICK_MS);
  });
})();

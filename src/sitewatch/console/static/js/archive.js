// Archive page: a calendar (week, month, year) of archived incidents, a day list and a
// read-only incident detail. Reads ?day=YYYY-MM-DD&site=<id>&incident=<id>&view=week|month|year.
// Security: every server value is placed with textContent / attributes only (never markup).
"use strict";

(function () {
  const API = "/api/v1";
  const DAY_MS = 86400000;
  const VIEWS = ["week", "month", "year"];
  const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

  const STATUS_LABEL = {
    open: "Open",
    acknowledged: "Acknowledged",
    escalated: "Escalated",
    false_alarm: "False alarm",
    auto_closed: "Auto-closed",
  };
  const ACTION_LABEL = {
    acknowledge: "Acknowledged",
    escalate: "Escalated",
    false_alarm: "Marked false alarm",
    "incident created": "Incident created",
    "verdict raised": "Verdict raised",
    "incident reopened": "Incident reopened",
    "archive returned": "Returned from the Archive",
    "ai description added": "AI description added",
  };

  const state = {
    view: "month",
    site: "",
    sites: new Map(),
    today: null, // "YYYY-MM-DD", from the server
    oldest: null,
    cursor: null, // a day inside the period on screen
    counts: new Map(), // day -> {alert, review, dismissed}
    selectedDay: null,
    selectedIncident: null,
    incident: null, // detail JSON of the open incident
    history: [],
    mediaTab: "snapshot",
    showDismissed: false,
    renderSeq: 0,
    daySeq: 0,
    detailSeq: 0,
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
      p.setAttribute("d", "M8 1.2 15.3 14H.7zM7.1 5.6v4.3h1.8V5.6zm0 5.4v1.8h1.8V11z");
      p.setAttribute("fill-rule", "evenodd");
    } else {
      p.setAttribute(
        "d",
        "M8 3.5C4.4 3.5 1.6 6 .6 8c1 2 3.8 4.5 7.4 4.5s6.4-2.5 7.4-4.5c-1-2-3.8-4.5-7.4-4.5zm0 7.2A2.7 2.7 0 1 1 8 5.3a2.7 2.7 0 0 1 0 5.4z"
      );
    }
    p.setAttribute("fill", "currentColor");
    svg.append(p);
    return svg;
  }

  function verdictChip(verdict, small, count) {
    const v = verdict === "ALERT" ? "alert" : verdict === "REVIEW" ? "review" : "dismissed";
    const text = count === undefined ? verdict : count + " " + verdict;
    return el("span", { cls: "vchip vchip-" + v + (small ? " vchip-sm" : "") }, [
      verdict === "DISMISSED" ? null : icon(verdict),
      text,
    ]);
  }

  // ---------- dates (calendar days are plain dates: computed in UTC, shown in US format) ----

  function toDate(day) {
    const [y, m, d] = day.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d));
  }
  function toDay(date) {
    return date.toISOString().slice(0, 10);
  }
  function addDays(day, n) {
    return toDay(new Date(toDate(day).getTime() + n * DAY_MS));
  }
  function validDay(day) {
    return DAY_RE.test(day || "") && toDay(toDate(day)) === day;
  }
  function clampDay(day) {
    if (day < state.oldest) return state.oldest;
    if (day > state.today) return state.today;
    return day;
  }

  const fmt = (opts) => new Intl.DateTimeFormat("en-US", Object.assign({ timeZone: "UTC" }, opts));
  const F_MONTH_YEAR = fmt({ month: "long", year: "numeric" }); // December 2026
  const F_MONTH = fmt({ month: "long" }); // December
  const F_DAY = fmt({ weekday: "short", month: "short", day: "numeric" }); // Tue, Dec 2
  const F_DAY_YEAR = fmt({ weekday: "short", month: "short", day: "numeric", year: "numeric" });
  const F_SHORT = fmt({ month: "short", day: "numeric" }); // Dec 2
  const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  const dayLabel = (day) => F_DAY.format(toDate(day));

  function weekStart(day) {
    return addDays(day, -toDate(day).getUTCDay());
  }
  function monthStart(day) {
    return day.slice(0, 8) + "01";
  }
  function monthEnd(day) {
    const d = toDate(monthStart(day));
    return toDay(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)));
  }
  function shiftMonths(day, n) {
    const d = toDate(day);
    const first = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + n, 1));
    const last = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate();
    first.setUTCDate(Math.min(d.getUTCDate(), last));
    return toDay(first);
  }

  // The period on screen: [start, end] for the view around the cursor.
  function period() {
    const c = state.cursor;
    if (state.view === "week") {
      const s = weekStart(c);
      return [s, addDays(s, 6)];
    }
    if (state.view === "year") return [c.slice(0, 4) + "-01-01", c.slice(0, 4) + "-12-31"];
    return [monthStart(c), monthEnd(c)];
  }

  function periodTitle(start, end) {
    if (state.view === "year") return start.slice(0, 4);
    if (state.view === "month") return F_MONTH_YEAR.format(toDate(start));
    const a = toDate(start);
    const b = toDate(end);
    const year = b.getUTCFullYear();
    if (a.getUTCFullYear() !== year) {
      return F_SHORT.format(a) + ", " + a.getUTCFullYear() + " – " + F_SHORT.format(b) + ", " + year;
    }
    if (a.getUTCMonth() === b.getUTCMonth()) {
      return F_SHORT.format(a) + " – " + b.getUTCDate() + ", " + year;
    }
    return F_SHORT.format(a) + " – " + F_SHORT.format(b) + ", " + year;
  }

  // ---------- formats -----------------------------------------------------------------

  // "1.2 GB": decimal units, as disks are sold; US number format.
  function sizeText(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1000) return n + (n === 1 ? " byte" : " bytes");
    const units = ["KB", "MB", "GB", "TB", "PB"];
    let v = n;
    let i = -1;
    while (v >= 1000 && i < units.length - 1) {
      v /= 1000;
      i++;
    }
    const digits = v < 100 ? 1 : 0;
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: digits }).format(v) + " " + units[i];
  }

  function plural(n, word) {
    return n + " " + word + (n === 1 ? "" : "s");
  }

  function siteName(siteId) {
    const s = state.sites.get(siteId);
    return s ? s.name : siteId;
  }

  function siteTime(iso, siteId, seconds) {
    const site = state.sites.get(siteId);
    return window.Wardline.time.parts(iso, site && site.timezone, seconds) || { time: "–", zone: "", date: "–" };
  }

  function countsText(c) {
    const bits = [];
    if (c && c.alert) bits.push(c.alert + " ALERT");
    if (c && c.review) bits.push(c.review + " REVIEW");
    if (c && c.dismissed && state.showDismissed) bits.push(c.dismissed + " dismissed");
    return bits.length ? bits.join(", ") : "no incidents";
  }

  // ---------- API -----------------------------------------------------------------------

  async function api(path) {
    const res = await fetch(API + path, { credentials: "same-origin" });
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

  function siteQuery(prefix) {
    return state.site ? prefix + "site=" + encodeURIComponent(state.site) : "";
  }

  async function loadDayItems(day) {
    let q = "?dismissed=" + (state.showDismissed ? "1" : "0") + siteQuery("&");
    const j = await getJSON("/archive/day/" + day + q);
    return j.items || [];
  }

  // ---------- URL ---------------------------------------------------------------------------

  function syncUrl() {
    const p = new URLSearchParams();
    if (state.selectedDay) p.set("day", state.selectedDay);
    if (state.site) p.set("site", state.site);
    if (state.selectedIncident) p.set("incident", state.selectedIncident);
    if (state.view !== "month") p.set("view", state.view);
    const q = p.toString();
    window.history.replaceState(null, "", "/archive" + (q ? "?" + q : ""));
  }

  function incidentHref(item) {
    const p = new URLSearchParams();
    p.set("day", item.local_day);
    if (state.site) p.set("site", state.site);
    p.set("incident", item.incident_id);
    return "/archive?" + p.toString();
  }

  // ---------- status: banner, space used, kept range --------------------------------------

  function renderStatus(st) {
    const banner = $("archive-banner");
    if (st.last_error) {
      banner.textContent = "Archive moves are failing: " + st.last_error;
      banner.hidden = false;
    } else {
      banner.textContent = "";
      banner.hidden = true;
    }
    const used = $("space-used");
    used.textContent = "Space used: " + sizeText(st.bytes_used);
    if (st.last_pass_at) used.title = "Measured " + window.Wardline.time.format(st.last_pass_at, null);
    $("kept-range").textContent = "Kept from " + F_DAY_YEAR.format(toDate(st.oldest_day));
  }

  // ---------- calendar ------------------------------------------------------------------------

  async function render() {
    const seq = ++state.renderSeq;
    const [start, end] = period();
    const unit = state.view === "week" ? "week" : state.view === "year" ? "year" : "month";
    $("cal-title").textContent = periodTitle(start, end);
    $("cal-prev").disabled = start <= state.oldest;
    $("cal-next").disabled = end >= state.today;
    $("cal-prev").setAttribute("aria-label", "Previous " + unit);
    $("cal-next").setAttribute("aria-label", "Next " + unit);
    for (const b of document.querySelectorAll(".seg-btn")) {
      b.setAttribute("aria-pressed", b.dataset.view === state.view ? "true" : "false");
    }
    renderLegend();
    $("day-card").hidden = state.view === "week";

    // The grid never sits under another period's title: until this period's counts arrive it
    // shows "Loading…", and a failed load shows an error with Retry (never the old counts).
    const cal = $("calendar");
    const key = [state.view, start, state.site, state.showDismissed].join("|");
    if (cal.dataset.period !== key) {
      cal.dataset.period = key;
      state.counts = new Map();
      cal.replaceChildren(el("p", { cls: "muted cal-loading", text: "Loading…" }));
    }
    cal.setAttribute("aria-busy", "true");
    const from = start < state.oldest ? state.oldest : start;
    const to = end > state.today ? state.today : end;
    let rows = [];
    try {
      if (from <= to) {
        const j = await getJSON("/archive/days?from=" + from + "&to=" + to + siteQuery("&"));
        rows = j.days || [];
      }
    } catch (e) {
      if (seq !== state.renderSeq) return;
      state.counts = new Map();
      cal.dataset.period = ""; // nothing of this period is on screen
      cal.removeAttribute("aria-busy");
      cal.replaceChildren(loadError("Couldn't load this period.", "calendar-error", () => render()));
      return;
    }
    if (seq !== state.renderSeq) return;
    cal.removeAttribute("aria-busy");
    state.counts = new Map(rows.map((r) => [r.day, r]));
    cal.dataset.view = state.view;
    if (state.view === "month") cal.replaceChildren(monthGrid(start, end));
    else if (state.view === "year") cal.replaceChildren(yearGrid(start.slice(0, 4)));
    else cal.replaceChildren(await weekColumns(start, seq));
  }

  // An error state with a Retry button (text only; existing tokens).
  function loadError(text, testid, retry) {
    const btn = el("button", { cls: "btn btn-sm", text: "Retry", attrs: { type: "button" } });
    btn.addEventListener("click", () => {
      Promise.resolve(retry()).catch(() => {});
    });
    return el("div", { cls: "load-error", attrs: { role: "alert" }, data: { testid: testid } }, [
      el("p", { text: text }),
      btn,
    ]);
  }

  function renderLegend() {
    const legend = $("cal-legend");
    if (state.view === "year") {
      legend.replaceChildren(
        "ALERT + REVIEW per day: ",
        el("span", { cls: "ylegend lvl-1", text: "1–2" }),
        " ",
        el("span", { cls: "ylegend lvl-2", text: "3–5" }),
        " ",
        el("span", { cls: "ylegend lvl-3", text: "6 or more" })
      );
    } else {
      legend.replaceChildren(
        verdictChip("ALERT", true),
        " and ",
        verdictChip("REVIEW", true),
        " counts per day"
      );
    }
  }

  function inRange(day) {
    return day >= state.oldest && day <= state.today;
  }

  function dayButton(day, cls, children) {
    const c = state.counts.get(day);
    const selected = day === state.selectedDay;
    const b = el(
      "button",
      {
        cls: cls + (selected ? " is-selected" : ""),
        attrs: {
          type: "button",
          "aria-pressed": selected ? "true" : "false",
          "aria-label": dayLabel(day) + ": " + countsText(c) + (day === state.today ? " (today)" : ""),
          "aria-current": day === state.today ? "date" : null,
          disabled: inRange(day) ? null : "",
        },
        data: { day: day },
      },
      children
    );
    b.addEventListener("click", () => selectDay(day));
    return b;
  }

  function monthGrid(start, end) {
    const grid = el("div", { cls: "cal-grid", attrs: { role: "group", "aria-label": F_MONTH_YEAR.format(toDate(start)) } });
    for (const w of WEEKDAYS) grid.append(el("span", { cls: "cal-wd", text: w, attrs: { "aria-hidden": "true" } }));
    const lead = toDate(start).getUTCDay();
    for (let i = 0; i < lead; i++) grid.append(el("span", { cls: "cal-pad" }));
    for (let day = start; day <= end; day = addDays(day, 1)) {
      const c = state.counts.get(day);
      const badges = el("span", { cls: "cal-badges" });
      if (c && c.alert) badges.append(verdictChip("ALERT", true, c.alert));
      if (c && c.review) badges.append(verdictChip("REVIEW", true, c.review));
      if (c && c.dismissed && state.showDismissed) {
        badges.append(el("span", { cls: "cal-dismissed muted", text: c.dismissed + " dismissed" }));
      }
      grid.append(
        dayButton(day, "cal-day", [
          el("span", { cls: "cal-num" }, [
            String(toDate(day).getUTCDate()),
            day === state.today ? el("span", { cls: "cal-today", text: "Today" }) : null,
          ]),
          badges,
        ])
      );
    }
    return grid;
  }

  function level(c) {
    const n = c ? c.alert + c.review : 0;
    if (n <= 0) return 0;
    if (n <= 2) return 1;
    if (n <= 5) return 2;
    return 3;
  }

  function yearGrid(year) {
    const wrap = el("div", { cls: "year-grid" });
    for (let m = 1; m <= 12; m++) {
      const first = year + "-" + String(m).padStart(2, "0") + "-01";
      const last = monthEnd(first);
      const name = F_MONTH.format(toDate(first));
      const grid = el("div", { cls: "mini-grid", attrs: { role: "group", "aria-label": name + " " + year } });
      for (const w of WEEKDAYS) grid.append(el("span", { cls: "mini-wd", text: w[0], attrs: { "aria-hidden": "true" } }));
      for (let i = 0; i < toDate(first).getUTCDay(); i++) grid.append(el("span", { cls: "cal-pad" }));
      for (let day = first; day <= last; day = addDays(day, 1)) {
        const lvl = level(state.counts.get(day));
        grid.append(dayButton(day, "mini-day" + (lvl ? " lvl-" + lvl : ""), [String(toDate(day).getUTCDate())]));
      }
      wrap.append(el("section", { cls: "mini" }, [el("h3", { text: name }), grid]));
    }
    return wrap;
  }

  async function weekColumns(start, seq) {
    const wrap = el("div", { cls: "week-grid" });
    const jobs = [];
    for (let i = 0; i < 7; i++) {
      const day = addDays(start, i);
      const c = state.counts.get(day);
      const list = el("div", { cls: "week-list" });
      const head = dayButton(day, "week-head", [
        el("span", { cls: "week-label", text: dayLabel(day) }),
        el("span", { cls: "cal-badges" }, [
          c && c.alert ? verdictChip("ALERT", true, c.alert) : null,
          c && c.review ? verdictChip("REVIEW", true, c.review) : null,
        ]),
      ]);
      wrap.append(el("section", { cls: "week-day", data: { day: day } }, [head, list]));
      const has = c && (c.alert + c.review > 0 || (state.showDismissed && c.dismissed > 0));
      if (!inRange(day)) {
        list.append(el("p", { cls: "muted small", text: day > state.today ? "Not yet" : "Not kept" }));
      } else if (!has) {
        list.append(el("p", { cls: "muted small", text: "No incidents" }));
      } else {
        jobs.push(fillWeekDay(list, day, seq));
      }
    }
    await Promise.all(jobs);
    return wrap;
  }

  // One Week-view day: its incidents, or its own error state (the rest of the week stays).
  async function fillWeekDay(list, day, seq) {
    list.replaceChildren(el("p", { cls: "muted small", text: "Loading…" }));
    let items;
    try {
      items = await loadDayItems(day);
    } catch (e) {
      if (seq !== state.renderSeq) return;
      list.replaceChildren(loadError("Couldn't load this day.", "day-error", () => fillWeekDay(list, day, seq)));
      return;
    }
    if (seq !== state.renderSeq) return;
    list.replaceChildren(...items.map((it) => dayRow(it, true)));
    if (!items.length) list.append(el("p", { cls: "muted small", text: "No incidents" }));
  }

  // ---------- day list ----------------------------------------------------------------------

  function finalStatus(item) {
    if (item.status === "acknowledged") return "Acknowledged" + (item.handled_by ? " by " + item.handled_by : "");
    if (item.status === "false_alarm") {
      return "False alarm" + (item.reason ? ": " + item.reason : "") + (item.handled_by ? " · by " + item.handled_by : "");
    }
    if (item.status === "auto_closed") return "Auto-closed by the site";
    return STATUS_LABEL[item.status] || item.status;
  }

  function dayRow(item, compact) {
    const t = siteTime(item.first_received_at, item.site_id, false);
    const what = item.description || (item.reasons && item.reasons[0]) || "";
    const selected = item.incident_id === state.selectedIncident;
    const row = el(
      "a",
      {
        cls: "drow" + (compact ? " drow-compact" : "") + (selected ? " is-selected" : ""),
        attrs: { href: incidentHref(item), "aria-current": selected ? "true" : null },
        data: { id: item.incident_id, testid: "day-row" },
      },
      [
        el("span", { cls: "drow-top" }, [
          el("span", { cls: "drow-time" }, [t.time, " ", el("small", { cls: "tz", text: t.zone })]),
          verdictChip(item.verdict, true),
          el("span", { cls: "drow-where", text: siteName(item.site_id) + " · " + item.camera }),
        ]),
        what ? el("span", { cls: "drow-what", text: what }) : null,
        el("span", { cls: "drow-how", text: finalStatus(item) }),
      ]
    );
    row.addEventListener("click", (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button !== 0) return; // new tab: let it be
      ev.preventDefault();
      openIncident(item.incident_id);
    });
    return row;
  }

  async function renderDay() {
    const day = state.selectedDay;
    const seq = ++state.daySeq;
    const list = $("day-list");
    if (!day) {
      $("day-title").textContent = "Choose a day";
      list.replaceChildren(el("p", { cls: "muted", text: "Choose a day in the calendar to list its incidents." }));
      return;
    }
    $("day-title").textContent = dayLabel(day) + " · " + (state.site ? siteName(state.site) : "All sites");
    list.replaceChildren(el("p", { cls: "muted", text: "Loading…" }));
    let items = [];
    try {
      items = await loadDayItems(day);
    } catch (e) {
      if (seq === state.daySeq) list.replaceChildren(loadError("Couldn't load this day.", "day-error", () => renderDay()));
      return;
    }
    if (seq !== state.daySeq) return;
    $("day-title").textContent =
      dayLabel(day) + " · " + (state.site ? siteName(state.site) : "All sites") + " · " + plural(items.length, "incident");
    if (!items.length) {
      list.replaceChildren(
        el("p", {
          cls: "muted",
          text: state.showDismissed ? "No archived incidents on this day." : "No ALERT or REVIEW incidents on this day.",
        })
      );
      return;
    }
    list.replaceChildren(...items.map((it) => dayRow(it, false)));
  }

  function markSelectedRows() {
    document.querySelectorAll(".drow").forEach((r) => {
      const on = r.dataset.id === state.selectedIncident;
      r.classList.toggle("is-selected", on);
      if (on) r.setAttribute("aria-current", "true");
      else r.removeAttribute("aria-current");
    });
  }

  async function selectDay(day) {
    if (!inRange(day)) return;
    state.selectedDay = day;
    state.cursor = day; // switching views keeps the chosen day on screen
    document.querySelectorAll("#calendar [data-day]").forEach((b) => {
      if (b.tagName !== "BUTTON") return;
      const on = b.dataset.day === day;
      b.classList.toggle("is-selected", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    syncUrl();
    if (state.view !== "week") await renderDay();
  }

  // ---------- read-only incident detail -----------------------------------------------------

  async function openIncident(id) {
    const seq = ++state.detailSeq;
    state.selectedIncident = id;
    state.mediaTab = "snapshot";
    markSelectedRows();
    syncUrl();
    $("adetail-empty").hidden = true;
    const body = $("adetail-body");
    body.hidden = false;
    body.replaceChildren(el("p", { cls: "muted", text: "Loading…" }));
    // The console audits this view of an archived incident itself (one row per 10 minutes).
    const res = await api("/incidents/" + encodeURIComponent(id));
    if (seq !== state.detailSeq) return;
    if (!res.ok) {
      state.incident = null;
      body.replaceChildren(el("p", { cls: "muted", text: "This incident is no longer available." }));
      return;
    }
    const inc = await res.json();
    let history = [];
    try {
      history = (await getJSON("/incidents/" + encodeURIComponent(id) + "/history")).items || [];
    } catch (e) {
      history = [];
    }
    if (seq !== state.detailSeq) return;
    state.incident = inc;
    state.history = history;
    renderDetail();
  }

  function mediaBox(inc) {
    const id = encodeURIComponent(inc.incident_id);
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
        renderDetail(); // from the loaded data: no new request, so no new view row
      });
      tabs.append(b);
    }
    if (state.mediaTab === "snapshot") {
      if (inc.has_snapshot) {
        panel.append(
          el("img", {
            attrs: {
              src: API + "/incidents/" + id + "/snapshot",
              alt: "Snapshot from " + siteName(inc.site_id) + ", " + inc.camera,
            },
            data: { fallback: "Snapshot could not be displayed" },
          })
        );
      } else {
        panel.append(el("span", { cls: "media-empty", text: "No snapshot was saved for this incident." }));
      }
    } else if (inc.has_clip) {
      panel.append(
        el("video", { attrs: { src: API + "/incidents/" + id + "/clip", controls: "", preload: "metadata", playsinline: "" } })
      );
    } else {
      panel.append(el("span", { cls: "media-empty", text: "No clip was saved for this incident." }));
    }
    return el("div", { cls: "media-wrap" }, [tabs, panel]);
  }

  function actionText(entry) {
    const a = String(entry.action || "");
    const label = ACTION_LABEL[a] || a.charAt(0).toUpperCase() + a.slice(1).replace(/_/g, " ");
    const d = entry.detail || {};
    const bits = [];
    if (typeof d.reason === "string" && d.reason) bits.push(d.reason);
    if (typeof d.note === "string" && d.note) bits.push("“" + d.note + "”");
    if (d.from && d.to) bits.push(d.from + " → " + d.to);
    return bits.length ? label + ": " + bits.join(" · ") : label;
  }

  function historyList(inc) {
    if (!state.history.length) return el("p", { cls: "muted", text: "No actions recorded." });
    return el(
      "ol",
      { cls: "history", data: { testid: "history" } },
      state.history.map((h) => {
        const t = siteTime(h.at, inc.site_id, false);
        return el("li", { cls: "history-row" }, [
          el("span", { cls: "history-when" }, [t.date + " " + t.time, " ", el("small", { cls: "tz", text: t.zone })]),
          el("span", { cls: "history-what", text: actionText(h) }),
          el("span", { cls: "history-who mono", text: h.actor }),
        ]);
      })
    );
  }

  // A plain link: the browser saves the zip under the server's file name, and the page stays.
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

  function renderDetail() {
    const inc = state.incident;
    const body = $("adetail-body");
    if (!inc) return;
    const t = siteTime(inc.first_received_at, inc.site_id, true);
    const head = el("div", { cls: "detail-head" }, [
      el("div", { cls: "detail-title-row" }, [
        verdictChip(inc.verdict),
        el("h3", { cls: "detail-title" }, [
          el("span", { text: siteName(inc.site_id) }),
          el("span", { cls: "sep", text: " · " }),
          el("span", { text: inc.camera }),
        ]),
        el("span", { cls: "status status-" + inc.status, text: STATUS_LABEL[inc.status] || inc.status }),
        inc.archived
          ? el("span", { cls: "badge badge-xs", text: "Archived", data: { testid: "archived-badge" } })
          : null,
      ]),
      el("p", { cls: "detail-meta" }, [
        "Received " + (inc.local_day ? dayLabel(inc.local_day) + ", " : ""),
        el("span", { cls: "time" }, [t.time, " ", el("small", { cls: "tz", text: t.zone })]),
        " · score " + Number(inc.top_score).toFixed(2),
      ]),
    ]);
    const notArchived = inc.archived
      ? null
      : el("p", { cls: "archived-note", attrs: { role: "status" } }, [
          el("span", { text: "This incident is not in the Archive." }),
          " ",
          el("a", { attrs: { href: "/#incident=" + encodeURIComponent(inc.incident_id) }, text: "Open it on the Alerts page" }),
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
        el("div", {}, [el("dt", { text: "Objects" }), el("dd", { text: (inc.labels || []).join(", ") || "–" })]),
        el("div", {}, [el("dt", { text: "Incident" }), el("dd", { cls: "mono small", text: inc.incident_id })]),
      ]),
    ]);
    const ai = inc.description
      ? el("section", { cls: "ai" }, [el("h4", { text: "AI description — verify visually" }), el("p", { text: inc.description })])
      : null;
    const hist = el("section", { cls: "why" }, [el("h4", { text: "History" }), historyList(inc)]);
    // View only: no action buttons on this page, just the evidence download (A5).
    const tools = el("div", { cls: "detail-tools", data: { testid: "evidence-slot" } }, evidenceLink(inc));
    body.replaceChildren(head, notArchived || "", mediaBox(inc), why, ai || "", hist, tools);
    body.hidden = false;
    $("adetail-empty").hidden = true;
  }

  // ---------- wiring ----------------------------------------------------------------------

  function step(dir) {
    let c = state.cursor;
    if (state.view === "week") c = addDays(c, 7 * dir);
    else if (state.view === "year") c = shiftMonths(c, 12 * dir);
    else c = shiftMonths(c, dir);
    state.cursor = clampDay(c);
    render().catch(() => {});
  }

  function setView(view) {
    if (!VIEWS.includes(view) || view === state.view) return;
    state.view = view;
    syncUrl();
    render()
      .then(() => (view !== "week" ? renderDay() : null))
      .catch(() => {});
  }

  async function loadSites() {
    const sites = await getJSON("/sites");
    state.sites = new Map(sites.map((s) => [s.site_id, s]));
    const select = $("archive-site");
    const keep = select.querySelector('option[value=""]');
    select.replaceChildren(keep, ...sites.map((s) => el("option", { attrs: { value: s.site_id }, text: s.name })));
  }

  document.addEventListener("DOMContentLoaded", async () => {
    const params = new URLSearchParams(window.location.search);
    const view = params.get("view");
    if (view && VIEWS.includes(view)) state.view = view;
    state.showDismissed = $("show-dismissed").checked;
    try {
      await loadSites();
      const st = await getJSON("/archive/status");
      state.today = st.today;
      state.oldest = st.oldest_day;
      renderStatus(st);
    } catch (e) {
      $("cal-title").textContent = "The Archive could not be loaded. Reload the page.";
      return;
    }
    const site = params.get("site") || "";
    if (site && state.sites.has(site)) state.site = site;
    $("archive-site").value = state.site;
    const day = params.get("day");
    if (validDay(day) && inRange(day)) state.selectedDay = day;
    state.cursor = clampDay(state.selectedDay || state.today);

    $("cal-prev").addEventListener("click", () => step(-1));
    $("cal-next").addEventListener("click", () => step(1));
    for (const b of document.querySelectorAll(".seg-btn")) b.addEventListener("click", () => setView(b.dataset.view));
    $("archive-site").addEventListener("change", (ev) => {
      state.site = ev.target.value;
      syncUrl();
      render().catch(() => {});
      if (state.view !== "week") renderDay();
    });
    $("show-dismissed").addEventListener("change", (ev) => {
      state.showDismissed = ev.target.checked;
      render().catch(() => {});
      if (state.view !== "week") renderDay();
    });

    try {
      await render();
    } catch (e) {
      /* the calendar shows its title; a reload retries */
    }
    if (state.selectedDay && state.view !== "week") await renderDay();
    const incident = params.get("incident");
    if (incident) await openIncident(incident);
    else syncUrl();
  });
})();

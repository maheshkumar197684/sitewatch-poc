// Next-phase mockup: admin and setup screens. Nothing is sent anywhere or saved; the only
// request is a read-only GET of the real site configuration. Rendered with DOM APIs only.
"use strict";

(function () {
  const TABS = ["Login", "Users", "Sites", "Zones", "Rules", "Alert routing"];
  const ROLES = ["Admin", "Supervisor", "Guard"];
  const ROLE_ACCESS = {
    Admin: TABS.slice(),
    Supervisor: ["Login", "Sites", "Rules", "Alert routing"],
    Guard: ["Login"],
  };
  const DENIED = {
    Supervisor: "Admins only",
    Guard: "Guards use the live console only",
  };
  const UNAVAILABLE = "Site configuration not available";

  const state = {
    role: "Admin",
    tab: "Login",
    seed: null,
    users: [
      { name: "Alex Admin", email: "alex.admin@example.com", role: "Admin", sites: ["All sites"] },
      { name: "Sam Supervisor", email: "sam.supervisor@example.com", role: "Supervisor", sites: ["All sites"] },
      { name: "Gita Guard", email: "gita.guard@example.com", role: "Guard", sites: ["All sites"] },
    ],
    drawings: {},
    // Editable copy of seed.sites, made when the seed arrives; every tab reads this, never
    // the seed. routes: sites is a list of site ids or "all"; people are user names.
    sites: null,
    routes: [
      { id: "route-1", sites: "all", verdict: "ALERT", channels: ["Console", "Phone push", "Sound"], people: ["Gita Guard"], escalate_min: 5 },
      { id: "route-2", sites: "all", verdict: "REVIEW", channels: ["Console"], people: ["Gita Guard"], escalate_min: 5 },
    ],
    routeSeq: 2,
  };

  const renderers = {};
  // Panels are built once and kept, so focus, typed input and status messages survive tab
  // switches, role changes and the seed arriving. A renderer may return a function that
  // refreshes only its seed-dependent part.
  const built = {};
  const seedTabs = {};

  function canUse(role, tab) {
    return (ROLE_ACCESS[role] || []).indexOf(tab) !== -1;
  }

  // usesSeed: true asks for a rebuild when the seed arrives after the panel was built; a
  // renderer may instead return a function that refreshes only its seed-dependent part.
  function registerTab(name, render, opts) {
    renderers[name] = render;
    seedTabs[name] = !!(opts && opts.usesSeed);
  }

  function el(tag, props, children) {
    const node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        if (k === "text") node.textContent = props[k];
        else if (k === "class") node.className = props[k];
        else node.setAttribute(k, props[k]);
      });
    }
    (children || []).forEach(function (c) {
      if (c) node.appendChild(c);
    });
    return node;
  }

  function field(id, labelText, input) {
    return el("div", { class: "field" }, [el("label", { for: id, text: labelText }), input]);
  }

  function seedNote(seed) {
    if (!seed || !seed.error) return null;
    return el("p", { class: "mock-note", role: "note", text: seed.error });
  }

  function tabId(name) {
    return "tab-" + name.toLowerCase().replace(/ /g, "-");
  }

  function panelEl(name) {
    return document.getElementById("panel-" + name.toLowerCase().replace(/ /g, "-"));
  }

  // --- shell ------------------------------------------------------------------------------

  function tabButtons() {
    return Array.prototype.slice.call(document.querySelectorAll("#mock-tabs [role=tab]"));
  }

  function render() {
    tabButtons().forEach(function (btn) {
      const name = btn.dataset.tab;
      const allowed = canUse(state.role, name);
      const selected = name === state.tab;
      btn.setAttribute("aria-selected", selected ? "true" : "false");
      btn.tabIndex = selected ? 0 : -1;
      const old = btn.querySelector(".tab-reason");
      if (old) btn.removeChild(old);
      if (allowed) {
        btn.removeAttribute("aria-disabled");
      } else {
        btn.setAttribute("aria-disabled", "true");
        btn.appendChild(el("span", { class: "tab-reason", text: DENIED[state.role] }));
      }
    });
    const note = document.getElementById("mock-access-note");
    note.hidden = state.role !== "Guard";
    note.textContent = state.role === "Guard" ? DENIED.Guard : "";
    TABS.forEach(function (name) {
      const panel = panelEl(name);
      const active = name === state.tab;
      panel.hidden = !active;
      if (active && !built[name]) buildPanel(name, panel);
      if (active) panel.dispatchEvent(new CustomEvent("mockshow"));
    });
    applyRole();
  }

  // Create, edit and delete controls are hidden (not just disabled) unless the role is Admin.
  function adminOnly(node) {
    node.classList.add("admin-only");
    node.hidden = state.role !== "Admin";
    return node;
  }

  function applyRole() {
    document.querySelectorAll(".admin-only").forEach(function (n) {
      n.hidden = state.role !== "Admin";
    });
  }

  // Forget the built panels so they are rebuilt from state the next time they are shown.
  // The panel node is replaced so listeners from the old build go with it.
  function invalidate() {
    Array.prototype.slice.call(arguments).forEach(function (name) {
      if (!built[name]) return;
      const old = panelEl(name);
      old.replaceWith(old.cloneNode(false));
      delete built[name];
    });
  }

  function buildPanel(name, panel) {
    const fn = renderers[name];
    const info = { seeded: state.seed !== null, refresh: null };
    built[name] = info;
    if (fn) {
      const r = fn(panel, state);
      if (typeof r === "function") info.refresh = r;
    } else {
      panel.appendChild(el("section", { class: "card" }, [el("p", { class: "muted", text: "This screen is not built yet." })]));
    }
  }

  function seedArrived() {
    state.sites = JSON.parse(JSON.stringify((state.seed && state.seed.sites) || []));
    TABS.forEach(function (name) {
      const info = built[name];
      if (!info) return;
      if (info.refresh) {
        info.refresh();
      } else if (seedTabs[name] && !info.seeded) {
        const panel = panelEl(name);
        panel.replaceChildren();
        buildPanel(name, panel);
      }
    });
  }

  function activate(name, focus) {
    if (!canUse(state.role, name)) return;
    state.tab = name;
    render();
    if (focus) document.getElementById(tabId(name)).focus();
  }

  function setRole(role) {
    if (ROLES.indexOf(role) === -1) return;
    state.role = role;
    if (!canUse(role, state.tab)) {
      const next = TABS.filter(function (t) {
        return t !== "Login" && canUse(role, t);
      })[0];
      state.tab = next || "Login";
    }
    render();
  }

  function onTabKey(ev) {
    const keys = { ArrowRight: 1, ArrowLeft: -1, Home: "first", End: "last" };
    if (!(ev.key in keys)) return;
    const buttons = tabButtons();
    const enabled = buttons.filter(function (b) {
      return canUse(state.role, b.dataset.tab);
    });
    if (!enabled.length) return;
    ev.preventDefault();
    let target;
    const step = keys[ev.key];
    if (step === "first") target = enabled[0];
    else if (step === "last") target = enabled[enabled.length - 1];
    else {
      const current = buttons.indexOf(document.activeElement);
      for (let i = 1; i <= buttons.length; i++) {
        const cand = buttons[(current + step * i + buttons.length * i) % buttons.length];
        if (canUse(state.role, cand.dataset.tab)) {
          target = cand;
          break;
        }
      }
    }
    if (target) activate(target.dataset.tab, true);
  }

  // --- shared helpers used by the per-tab files ---------------------------------------------

  // "1 camera", "0 cameras", "3 cameras". Only regular plurals are used in the mockup.
  function plural(n, word) {
    return n + " " + (n === 1 ? word : word + "s");
  }

  // "Showing 2 of 3 cameras" while filtering, "0 cameras" when there are none.
  function showing(shown, total, word) {
    return total ? "Showing " + shown + " of " + plural(total, word) : plural(0, word);
  }

  const ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

  // Schedules arrive as "18:00" wall-clock times (site local); shown US style, "6:00 PM – 6:00 AM".
  function dayName(d) {
    return d.charAt(0).toUpperCase() + d.slice(1);
  }

  function hours(schedule) {
    if (!schedule || !schedule.length) return "Always monitored";
    const clock = window.Wardline.time.clock;
    return schedule
      .map(function (w) {
        const span = clock(w.start) + " – " + clock(w.end);
        const days = w.days || [];
        return days.length && days.length < ALL_DAYS.length ? span + " (" + days.map(dayName).join(", ") + ")" : span;
      })
      .join("; ");
  }

  const FIXED_SENTENCE = "Anything that might be a person is never silently dropped: if a rule cannot decide, it goes to REVIEW.";
  const FRAME_W = 1600;
  const FRAME_H = 900;
  const SVG_NS = "http://www.w3.org/2000/svg";

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs || {}).forEach(function (k) {
      node.setAttribute(k, attrs[k]);
    });
    return node;
  }

  function seedSites(st) {
    return st.sites || [];
  }

  function selectOf(id, options) {
    return el("select", { id: id }, options.map(function (o) {
      return el("option", { value: o.value, text: o.label });
    }));
  }

  // Shows the seed note and a waiting/empty message; true when there are sites to build on.
  function waiting(panel, st) {
    panel.replaceChildren();
    const note = seedNote(st.seed);
    if (note) panel.appendChild(note);
    if (!st.seed) panel.appendChild(el("p", { class: "muted", text: "Loading sites…" }));
    else if (!seedSites(st).length) panel.appendChild(el("p", { class: "muted", text: "No sites to show." }));
    return seedSites(st).length > 0;
  }

  function siteOptions(sites) {
    return sites.map(function (s, i) {
      return { value: String(i), label: s.name };
    });
  }

  function sensitivityOf(minScore) {
    const n = Math.round((1 - (minScore || 0.5)) * 10);
    return Math.min(10, Math.max(1, n));
  }

  function whereOf(rule) {
    const parts = [];
    if (rule.zones && rule.zones.length) parts.push(rule.zones.join(", "));
    if (rule.cameras && rule.cameras.length) parts.push("cameras: " + rule.cameras.join(", "));
    return parts.length ? parts.join("; ") : "Any zone";
  }

  function rangeField(id, label, value, hideLabel) {
    const out = el("output", { class: "range-out", for: id, text: String(value) });
    const input = el("input", { id: id, type: "range", min: "1", max: "10", step: "1", value: String(value) });
    input.addEventListener("input", function () {
      out.textContent = input.value;
    });
    return {
      input: input,
      node: el("div", { class: "field" }, [
        el("label", { for: id, class: hideLabel ? "sr-only" : "", text: label }),
        el("div", { class: "range-row" }, [input, out]),
      ]),
    };
  }

  const CHANNELS = ["Console", "Phone push", "Sound"];

  function ticked(box) {
    return Array.prototype.slice.call(box.querySelectorAll("input:checked")).map(function (c) {
      return c.value;
    });
  }

  // In-page delete confirmation: "Delete?" then Yes and Cancel, inside container. Focus goes to
  // Cancel; Escape or Cancel closes it and returns focus to the control that opened it.
  function confirmDelete(container, label, onYes, warning) {
    const prior = container.querySelector(".mock-confirm");
    if (prior) prior.remove();
    const opener = document.activeElement;
    const yes = el("button", { type: "button", class: "btn btn-danger btn-sm", text: "Yes" });
    const cancel = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Cancel" });
    const box = adminOnly(el("div", { class: "mock-confirm", role: "group", "aria-label": "Confirm delete " + label }, [
      warning ? el("p", { class: "mock-warning", text: warning }) : null,
      el("div", { class: "mock-confirm-row" }, [el("span", { class: "mock-confirm-q", text: "Delete?" }), yes, cancel]),
    ]));
    function close(restore) {
      box.remove();
      if (restore && opener && document.contains(opener)) opener.focus();
    }
    cancel.addEventListener("click", function () {
      close(true);
    });
    yes.addEventListener("click", function () {
      close(false);
      onYes();
    });
    box.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        close(true);
      }
    });
    container.appendChild(box);
    cancel.focus();
  }

  // A table row of labelled inputs for editing one record in place. spec: {title, fields:
  // [{key, label, type: text|email|number|select|checks, options, required}], values,
  // onSave(values), onCancel()}. The first cell is the row header.
  function editRow(spec) {
    const getters = [];
    const cells = spec.fields.map(function (f, i) {
      const aria = f.label + " for " + spec.title;
      const cur = spec.values[f.key];
      let control;
      if (f.type === "select") {
        control = el("select", { "aria-label": aria }, f.options.map(function (o) {
          return el("option", { value: o, text: o });
        }));
        control.value = cur;
        getters.push(function () { return [f.key, control.value]; });
      } else if (f.type === "checks") {
        control = el("fieldset", { class: "mock-sites", "aria-label": aria });
        f.options.forEach(function (o) {
          const cb = el("input", { type: "checkbox", value: o });
          cb.checked = cur.indexOf(o) !== -1;
          control.appendChild(el("label", { class: "day" }, [cb, el("span", { text: o })]));
        });
        getters.push(function () { return [f.key, ticked(control)]; });
      } else {
        control = el("input", { type: f.type || "text", "aria-label": aria, autocomplete: "off" });
        control.value = cur;
        if (f.required) control.required = true;
        getters.push(function () { return [f.key, control.value.trim()]; });
      }
      return i === 0 ? el("th", { scope: "row" }, [control]) : el("td", null, [control]);
    });
    const save = el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Save" });
    const cancel = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Cancel" });
    const row = adminOnly(el("tr", { class: "mock-edit-row" }, cells.concat([el("td", null, [save, cancel])])));
    save.addEventListener("click", function () {
      const bad = Array.prototype.slice.call(row.querySelectorAll("input, select")).filter(function (c) {
        return !c.checkValidity();
      })[0];
      if (bad) {
        bad.reportValidity();
        return;
      }
      const out = {};
      getters.forEach(function (g) {
        const kv = g();
        out[kv[0]] = kv[1];
      });
      spec.onSave(out);
    });
    cancel.addEventListener("click", spec.onCancel);
    row.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        spec.onCancel();
      }
    });
    return row;
  }

  window.SiteWatchMockup = {
    confirmDelete: confirmDelete, editRow: editRow, adminOnly: adminOnly, invalidate: invalidate,
    state: state, registerTab: registerTab, ROLE_ACCESS: ROLE_ACCESS, canUse: canUse, render: render,
    el: el, field: field, seedNote: seedNote, hours: hours, svgEl: svgEl, seedSites: seedSites,
    selectOf: selectOf, waiting: waiting, siteOptions: siteOptions, sensitivityOf: sensitivityOf,
    whereOf: whereOf, rangeField: rangeField, ticked: ticked, ROLES: ROLES, CHANNELS: CHANNELS,
    FIXED_SENTENCE: FIXED_SENTENCE, FRAME_W: FRAME_W, FRAME_H: FRAME_H, plural: plural, showing: showing,
  };

  document.addEventListener("DOMContentLoaded", function () {
    const tablist = document.getElementById("mock-tabs");
    if (!tablist) return;
    tablist.addEventListener("keydown", onTabKey);
    tabButtons().forEach(function (btn) {
      btn.addEventListener("click", function () {
        activate(btn.dataset.tab, false);
      });
    });
    const roleSel = document.getElementById("mock-role");
    roleSel.addEventListener("change", function () {
      setRole(roleSel.value);
    });
    render();
    fetch("/api/v1/mockup/setup", { credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error("status " + r.status);
        return r.json();
      })
      .catch(function () {
        return { sites: [], error: UNAVAILABLE };
      })
      .then(function (seed) {
        state.seed = seed;
        seedArrived();
      });
  });
})();

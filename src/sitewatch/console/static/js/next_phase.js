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
    routing: {},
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

  const ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

  function hours(schedule) {
    if (!schedule || !schedule.length) return "Always monitored";
    return schedule
      .map(function (w) {
        const span = w.start + "–" + w.end;
        const days = w.days || [];
        return days.length && days.length < ALL_DAYS.length ? span + " (" + days.join(", ") + ")" : span;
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
    return st.seed && st.seed.sites ? st.seed.sites : [];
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

  window.SiteWatchMockup = {
    state: state, registerTab: registerTab, ROLE_ACCESS: ROLE_ACCESS, canUse: canUse, render: render,
    el: el, field: field, seedNote: seedNote, hours: hours, svgEl: svgEl, seedSites: seedSites,
    selectOf: selectOf, waiting: waiting, siteOptions: siteOptions, sensitivityOf: sensitivityOf,
    whereOf: whereOf, rangeField: rangeField, ticked: ticked, ROLES: ROLES, CHANNELS: CHANNELS,
    FIXED_SENTENCE: FIXED_SENTENCE, FRAME_W: FRAME_W, FRAME_H: FRAME_H,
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

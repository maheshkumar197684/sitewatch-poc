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

  // --- Login ------------------------------------------------------------------------------

  registerTab("Login", function (panel, st) {
    const status = el("p", { class: "mock-status", role: "status", "aria-live": "polite" });
    const form = el("form", { class: "mock-form", autocomplete: "off" }, [
      field("mock-login-user", "User", el("input", { id: "mock-login-user", type: "text", autocomplete: "off" })),
      field("mock-login-pass", "Password", el("input", { id: "mock-login-pass", type: "password", autocomplete: "off" })),
      field("mock-login-code", "2-step code (optional)", el("input", { id: "mock-login-code", type: "text", inputmode: "numeric", autocomplete: "off" })),
      el("div", { class: "mock-actions" }, [
        el("button", { type: "submit", class: "btn btn-primary", text: "Sign in" }),
        el("button", { type: "button", class: "btn btn-ghost", id: "mock-forgot", text: "Forgot password" }),
      ]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      status.textContent = "Signed in as " + st.role + " (mockup)";
    });
    form.querySelector("#mock-forgot").addEventListener("click", function () {
      status.textContent = "Reset link sent (mockup)";
    });
    panel.appendChild(
      el("section", { class: "card mock-card-narrow" }, [
        el("h2", { text: "Sign in" }),
        el("p", { class: "muted", text: "Mockup: any input works" }),
        form,
        status,
      ])
    );
  });

  // --- Users ------------------------------------------------------------------------------

  registerTab("Users", function (panel, st) {
    const body = el("tbody");
    function fillRows() {
      body.replaceChildren();
      st.users.forEach(function (u) {
      const msg = el("span", { class: "mock-status", role: "status", "aria-live": "polite" });
      const reset = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Reset password" });
      reset.setAttribute("aria-label", "Reset password for " + u.name);
      reset.addEventListener("click", function () {
        msg.textContent = "Temporary password sent (mockup)";
      });
      body.appendChild(
        el("tr", null, [
          el("th", { scope: "row", text: u.name }),
          el("td", { text: u.email }),
          el("td", { text: u.role }),
          el("td", { text: u.sites.join(", ") }),
          el("td", null, [reset, msg]),
        ])
      );
      });
    }
    fillRows();
    const table = el("table", { class: "table" }, [
      el("thead", null, [
        el("tr", null, ["Name", "Email", "Role", "Sites", "Actions"].map(function (h) {
          return el("th", { scope: "col", text: h });
        })),
      ]),
      body,
    ]);

    const roleSel = el("select", { id: "mock-user-role" }, ROLES.map(function (r) {
      return el("option", { text: r });
    }));
    const sitesBox = el("fieldset", { class: "mock-sites" }, [el("legend", { text: "Sites" })]);
    const noteBox = el("div");
    function fillSeed() {
      const siteNames = st.seed && st.seed.sites ? st.seed.sites.map(function (s) { return s.name; }) : [];
      const ticked = {};
      sitesBox.querySelectorAll("input:checked").forEach(function (i) { ticked[i.value] = true; });
      sitesBox.replaceChildren(el("legend", { text: "Sites" }));
      noteBox.replaceChildren();
      const note = seedNote(st.seed);
      if (note) noteBox.appendChild(note);
      if (siteNames.length) {
        siteNames.forEach(function (n, i) {
          const id = "mock-user-site-" + i;
          const box = el("input", { type: "checkbox", id: id, value: n });
          box.checked = !!ticked[n];
          sitesBox.appendChild(el("label", { class: "day", for: id }, [box, el("span", { text: n })]));
        });
      } else {
        sitesBox.appendChild(el("p", { class: "muted", text: st.seed ? "No sites to choose from." : "Loading sites…" }));
      }
    }
    const nameIn = el("input", { id: "mock-user-name", type: "text", required: "" });
    const emailIn = el("input", { id: "mock-user-email", type: "email", required: "" });
    const passIn = el("input", { id: "mock-user-pass", type: "password", autocomplete: "new-password" });
    const form = el("form", { class: "mock-form" }, [
      el("div", { class: "grid-2" }, [field("mock-user-name", "Name", nameIn), field("mock-user-email", "Email", emailIn)]),
      el("div", { class: "grid-2" }, [field("mock-user-role", "Role", roleSel), field("mock-user-pass", "Temporary password", passIn)]),
      sitesBox,
      el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add user" })]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const picked = Array.prototype.slice
        .call(sitesBox.querySelectorAll("input:checked"))
        .map(function (i) { return i.value; });
      st.users.push({
        name: nameIn.value.trim() || "New user",
        email: emailIn.value.trim() || "new.user@example.com",
        role: roleSel.value,
        sites: picked.length ? picked : ["No sites yet"],
      });
      fillRows();
      form.reset();
      nameIn.focus();
    });

    panel.appendChild(noteBox);
    panel.appendChild(el("section", { class: "card" }, [el("h2", { text: "Users" }), el("div", { class: "table-scroll" }, [table])]));
    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Add user" }),
      el("p", { class: "muted small", text: "Mockup: the password is not stored or sent anywhere." }),
      form,
    ]));
    fillSeed();
    return fillSeed;
  });

  // --- Sites ------------------------------------------------------------------------------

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

  registerTab("Sites", function (panel, st) {
    function fill() {
    panel.replaceChildren();
    if (!st.seed) {
      panel.appendChild(el("p", { class: "muted", text: "Loading sites…" }));
      return;
    }
    const note = seedNote(st.seed);
    if (note) panel.appendChild(note);
    st.seed.sites.forEach(function (site) {
      const camRows = el("tbody");
      site.cameras.forEach(function (c) {
        camRows.appendChild(
          el("tr", null, [el("th", { scope: "row", text: c.name }), el("td", { text: c.zones.join(", ") })])
        );
      });
      const camTable = el("table", { class: "table" }, [
        el("thead", null, [el("tr", null, [el("th", { scope: "col", text: "Camera" }), el("th", { scope: "col", text: "Zones" })])]),
        camRows,
      ]);
      const facts = el("dl", { class: "kv" }, [
        el("div", null, [el("dt", { text: "Type" }), el("dd", { text: site.site_type })]),
        el("div", null, [el("dt", { text: "Time zone" }), el("dd", { text: site.timezone })]),
        el("div", null, [el("dt", { text: "Monitored" }), el("dd", { text: hours(site.schedule) })]),
        el("div", null, [el("dt", { text: "Rules" }), el("dd", { text: String(site.rules.length) })]),
      ]);
      const card = el("section", { class: "card", "data-testid": "mock-site" }, [
        el("h2", { text: site.name }),
        facts,
        el("div", { class: "table-scroll" }, [camTable]),
      ]);
      panel.appendChild(card);
    });
    }
    fill();
    return fill;
  });

  // --- shared helpers for the setup tabs -------------------------------------------------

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

  // --- Zones ------------------------------------------------------------------------------

  registerTab("Zones", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    const siteSel = selectOf("mock-zone-site", siteOptions(sites));
    const camSel = selectOf("mock-zone-camera", []);
    const nameIn = el("input", { id: "mock-zone-name", type: "text", autocomplete: "off" });
    const frame = el("div", { class: "zone-frame", "data-testid": "zone-frame" });
    const svg = svgEl("svg", { class: "zone-overlay", viewBox: "0 0 " + FRAME_W + " " + FRAME_H, preserveAspectRatio: "none", "aria-label": "Zone drawing area" });
    const status = el("p", { class: "mock-status", role: "status", "aria-live": "polite" });
    const savedList = el("ul", { class: "zone-list", "data-testid": "zone-list" });
    const existing = el("p", { class: "muted small" });
    const count = el("p", { class: "muted small" });

    function site() {
      return sites[Number(siteSel.value)];
    }
    function camera() {
      return site().cameras.filter(function (c) {
        return c.name === camSel.value;
      })[0];
    }
    function bucket() {
      const key = site().site_id + "/" + camSel.value;
      if (!st.drawings[key]) st.drawings[key] = { saved: [], draft: [] };
      return st.drawings[key];
    }
    function pts(list) {
      return list
        .map(function (p) {
          return (p[0] * FRAME_W).toFixed(1) + "," + (p[1] * FRAME_H).toFixed(1);
        })
        .join(" ");
    }

    function drawFrame() {
      frame.replaceChildren();
      const cam = camera();
      const base = el("div", { class: "zone-base" });
      if (cam && cam.snapshot_incident_id) {
        const img = el("img", {
          class: "zone-img",
          alt: "Latest snapshot from " + cam.name,
          src: "/api/v1/incidents/" + encodeURIComponent(cam.snapshot_incident_id) + "/snapshot",
        });
        img.addEventListener("error", function () {
          img.replaceWith(el("span", { class: "zone-placeholder", text: "No snapshot yet — placeholder" }));
        });
        base.appendChild(img);
      } else {
        base.appendChild(el("span", { class: "zone-placeholder", text: "No snapshot yet — placeholder" }));
      }
      frame.appendChild(base);
      frame.appendChild(svg);
    }

    function drawShapes() {
      svg.replaceChildren();
      const b = bucket();
      b.saved.forEach(function (z) {
        svg.appendChild(svgEl("polygon", { class: "zone-shape", points: pts(z.points) }));
      });
      if (b.draft.length) {
        svg.appendChild(svgEl("polyline", { class: "zone-draft", points: pts(b.draft) }));
        b.draft.forEach(function (p) {
          svg.appendChild(svgEl("circle", { class: "zone-dot", cx: p[0] * FRAME_W, cy: p[1] * FRAME_H, r: 7 }));
        });
      }
      savedList.replaceChildren();
      b.saved.forEach(function (z) {
        savedList.appendChild(el("li", { text: z.name + " (" + z.points.length + " points)" }));
      });
      count.textContent = b.draft.length
        ? b.draft.length + (b.draft.length === 1 ? " point" : " points") + " placed"
        : "Click the frame to place points.";
    }

    function fillCameras() {
      camSel.replaceChildren();
      site().cameras.forEach(function (c) {
        camSel.appendChild(el("option", { value: c.name, text: c.name }));
      });
    }
    function showCamera() {
      const cam = camera();
      existing.textContent = cam
        ? "Zones in the current configuration: " + (cam.zones.length ? cam.zones.join(", ") : "none")
        : "This site has no cameras.";
      status.textContent = "";
      drawFrame();
      drawShapes();
    }

    siteSel.addEventListener("change", function () {
      fillCameras();
      showCamera();
    });
    camSel.addEventListener("change", showCamera);
    svg.addEventListener("click", function (ev) {
      if (!camera()) return;
      const r = svg.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const x = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
      const y = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
      bucket().draft.push([Number(x.toFixed(3)), Number(y.toFixed(3))]);
      status.textContent = "";
      drawShapes();
    });
    const undo = el("button", { type: "button", class: "btn btn-ghost", text: "Undo point" });
    undo.addEventListener("click", function () {
      bucket().draft.pop();
      drawShapes();
    });
    const clear = el("button", { type: "button", class: "btn btn-ghost", text: "Clear points" });
    clear.addEventListener("click", function () {
      bucket().draft.length = 0;
      drawShapes();
    });
    const save = el("button", { type: "button", class: "btn btn-primary", text: "Save zone (mockup)" });
    save.addEventListener("click", function () {
      const b = bucket();
      if (b.draft.length < 3) {
        status.textContent = "Place at least 3 points to close a zone.";
        return;
      }
      b.saved.push({ name: nameIn.value.trim() || "zone " + (b.saved.length + 1), points: b.draft.slice() });
      b.draft.length = 0;
      nameIn.value = "";
      drawShapes();
      status.textContent = "Zone kept on this page only (mockup)";
    });

    fillCameras();
    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Draw a zone" }),
      el("p", { class: "muted small", text: "Mockup: zones are kept on this page only. Points are stored as fractions of the frame (0 to 1)." }),
      el("div", { class: "grid-2" }, [field("mock-zone-site", "Site", siteSel), field("mock-zone-camera", "Camera", camSel)]),
      existing,
      frame,
      count,
      el("div", { class: "mock-form" }, [
        field("mock-zone-name", "Zone name", nameIn),
        el("div", { class: "mock-actions" }, [undo, clear, save]),
        status,
      ]),
    ]));
    panel.appendChild(el("section", { class: "card" }, [el("h2", { text: "Zones drawn here" }), savedList]));
    showCamera();
  }, { usesSeed: true });

  // --- Rules ------------------------------------------------------------------------------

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

  registerTab("Rules", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    st.newRules = st.newRules || {};
    const siteSel = selectOf("mock-rule-site", siteOptions(sites));
    const body = el("tbody");
    const table = el("table", { class: "table", "data-testid": "rules-table" }, [
      el("thead", null, [el("tr", null, ["Rule", "Who", "Where", "How long", "When", "Result", "Sensitivity"].map(function (h) {
        return el("th", { scope: "col", text: h });
      }))]),
      body,
    ]);
    let rowSeq = 0;
    function row(r, isNew) {
      rowSeq += 1;
      const hoursIn = el("input", { id: "mock-rule-hours-" + rowSeq, type: "text", "aria-label": "Hours for " + r.id, value: r.hours });
      const sens = rangeField("mock-rule-sens-" + rowSeq, "Sensitivity for " + r.id, r.sensitivity, true);
      const rule = el("th", { scope: "row" }, [el("span", { text: r.id })]);
      if (r.description) rule.appendChild(el("div", { class: "muted small", text: r.description }));
      if (isNew) rule.appendChild(el("span", { class: "chip", text: "new (mockup)" }));
      return el("tr", null, [
        rule,
        el("td", { text: r.who }),
        el("td", { text: r.where }),
        el("td", { text: r.how_long }),
        el("td", null, [hoursIn]),
        el("td", null, [el("span", { class: "vchip vchip-sm vchip-" + r.result.toLowerCase(), text: r.result })]),
        el("td", null, [sens.node]),
      ]);
    }
    function site() {
      return sites[Number(siteSel.value)];
    }
    const where = selectOf("mock-rule-where", []);
    function refreshWhere() {
      where.replaceChildren(el("option", { value: "Any zone", text: "Any zone" }));
      const zones = {};
      site().cameras.forEach(function (c) {
        c.zones.forEach(function (z) {
          zones[z] = true;
        });
      });
      Object.keys(zones).forEach(function (z) {
        where.appendChild(el("option", { value: z, text: z }));
      });
    }
    function fillRows() {
      body.replaceChildren();
      site().rules.forEach(function (r) {
        body.appendChild(row({
          id: r.id,
          description: r.description,
          who: r.objects.join(", ") || "Any object",
          where: whereOf(r),
          how_long: r.min_duration_s + " s",
          hours: r.schedule ? hours(r.schedule) : "Site hours",
          result: r.verdict_on_match,
          sensitivity: sensitivityOf(r.min_score),
        }, false));
      });
      (st.newRules[site().site_id] || []).forEach(function (r) {
        body.appendChild(row(r, true));
      });
      if (!body.children.length) {
        body.appendChild(el("tr", null, [el("td", { colspan: "7", class: "muted", text: "This site has no rules." })]));
      }
      refreshWhere();
    }

    const who = selectOf("mock-rule-who", [
      { value: "person", label: "Person" },
      { value: "car, truck", label: "Vehicle" },
      { value: "person, car, truck", label: "Person or vehicle" },
    ]);
    const howLong = el("input", { id: "mock-rule-how", type: "number", min: "1", value: "5" });
    const whenIn = el("input", { id: "mock-rule-when", type: "text", value: "Site hours" });
    const result = selectOf("mock-rule-result", [{ value: "ALERT", label: "ALERT" }, { value: "REVIEW", label: "REVIEW" }]);
    const sens = rangeField("mock-rule-sens", "Sensitivity", 5, false);
    const form = el("form", { class: "mock-form" }, [
      el("div", { class: "grid-2" }, [field("mock-rule-who", "Who", who), field("mock-rule-where", "Where", where)]),
      el("div", { class: "grid-2" }, [field("mock-rule-how", "How long (seconds)", howLong), field("mock-rule-when", "When", whenIn)]),
      el("div", { class: "grid-2" }, [field("mock-rule-result", "Result", result), sens.node]),
      el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add rule (mockup)" })]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const id = site().site_id;
      const list = (st.newRules[id] = st.newRules[id] || []);
      list.push({
        id: "NEW-" + String(list.length + 1).padStart(2, "0"),
        description: "",
        who: who.selectedOptions[0].text,
        where: where.value,
        how_long: (howLong.value || "5") + " s",
        hours: whenIn.value.trim() || "Site hours",
        result: result.value,
        sensitivity: Number(sens.input.value),
      });
      fillRows();
    });
    const addCard = el("section", { class: "card", id: "mock-rule-add" }, [
      el("h2", { text: "Add rule" }),
      el("p", { class: "muted small", text: "Mockup: new rules appear in the table and are not saved." }),
      form,
    ]);
    siteSel.addEventListener("change", fillRows);
    panel.addEventListener("mockshow", function () {
      addCard.hidden = st.role !== "Admin";
    });

    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Rules" }),
      el("p", { class: "mock-fixed", text: FIXED_SENTENCE }),
      field("mock-rule-site", "Site", siteSel),
      el("p", { class: "muted small", text: "Supervisors can change hours and sensitivity. Only admins can add rules." }),
      el("div", { class: "table-scroll" }, [table]),
    ]));
    panel.appendChild(addCard);
    fillRows();
    addCard.hidden = st.role !== "Admin";
  }, { usesSeed: true });

  // --- Alert routing ----------------------------------------------------------------------

  const CHANNELS = ["Console", "Phone push", "Sound"];

  function ticked(box) {
    return Array.prototype.slice.call(box.querySelectorAll("input:checked")).map(function (c) {
      return c.value;
    });
  }

  registerTab("Alert routing", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    const fixed = [];
    const refreshers = [];
    const readOnly = el("p", { class: "muted small", text: "Read only for supervisors." });
    sites.forEach(function (site, i) {
      const prefix = "mock-route-" + i;
      const summary = el("p", { class: "route-summary", "data-testid": "route-summary" });
      const detail = el("p", { class: "muted small" });
      const guardBox = el("fieldset", { class: "mock-sites" }, [el("legend", { text: "Who is messaged" })]);
      function update() {
        const names = ticked(guardBox);
        summary.textContent = "ALERTs at " + site.name + " go to: " + (names.length ? names.join(", ") : "nobody yet");
        detail.textContent =
          "ALERT by " + (ticked(alertSet).join(", ") || "no channel") +
          ". REVIEW by " + (ticked(reviewSet).join(", ") || "no channel") +
          ". Escalate to supervisor after " + (esc.value || "5") + " minutes without acknowledgement.";
        st.routing[site.site_id] = {
          guards: names,
          alert: ticked(alertSet),
          review: ticked(reviewSet),
          escalate_min: Number(esc.value) || 5,
        };
      }
      function channelSet(kind, defaults) {
        const box = el("fieldset", { class: "mock-sites" }, [el("legend", { text: kind + " goes to" })]);
        CHANNELS.forEach(function (c, j) {
          const id = prefix + "-" + kind.toLowerCase() + "-" + j;
          const cb = el("input", { type: "checkbox", id: id, value: c });
          cb.checked = defaults.indexOf(c) !== -1;
          cb.addEventListener("change", update);
          fixed.push(cb);
          box.appendChild(el("label", { class: "day", for: id }, [cb, el("span", { text: c })]));
        });
        return box;
      }
      const alertSet = channelSet("ALERT", ["Console", "Phone push", "Sound"]);
      const reviewSet = channelSet("REVIEW", ["Console"]);
      const esc = el("input", { id: prefix + "-esc", type: "number", min: "1", value: "5" });
      esc.addEventListener("input", update);
      fixed.push(esc);

      function fillGuards() {
        const first = !guardBox.querySelector("input");
        const keep = {};
        ticked(guardBox).forEach(function (n) {
          keep[n] = true;
        });
        guardBox.replaceChildren(el("legend", { text: "Who is messaged" }));
        st.users.forEach(function (u, j) {
          const id = prefix + "-who-" + j;
          const cb = el("input", { type: "checkbox", id: id, value: u.name });
          cb.checked = first ? u.role === "Guard" : !!keep[u.name];
          cb.disabled = st.role !== "Admin";
          cb.addEventListener("change", update);
          guardBox.appendChild(el("label", { class: "day", for: id }, [cb, el("span", { text: u.name })]));
        });
        update();
      }
      refreshers.push(fillGuards);
      fillGuards();
      panel.appendChild(el("section", { class: "card", "data-testid": "mock-route" }, [
        el("h2", { text: site.name }),
        summary,
        detail,
        guardBox,
        el("div", { class: "grid-2" }, [alertSet, reviewSet]),
        el("div", { class: "field" }, [
          el("label", { for: prefix + "-esc", text: "Escalate to supervisor if not acknowledged in" }),
          el("div", { class: "range-row" }, [esc, el("span", { text: "minutes" })]),
        ]),
      ]));
    });
    panel.appendChild(readOnly);
    panel.addEventListener("mockshow", function () {
      refreshers.forEach(function (f) {
        f();
      });
      const ro = st.role !== "Admin";
      fixed.forEach(function (c) {
        c.disabled = ro;
      });
      readOnly.hidden = !ro;
    });
  }, { usesSeed: true });

  // --- start ------------------------------------------------------------------------------

  window.SiteWatchMockup = { state: state, registerTab: registerTab, ROLE_ACCESS: ROLE_ACCESS, canUse: canUse, render: render };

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

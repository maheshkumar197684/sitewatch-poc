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

// Next-phase mockup: Sites tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, seedNote, hours, selectOf, adminOnly, confirmDelete, invalidate } = M;
  const registerTab = M.registerTab;
  const SITE_TYPES = ["warehouse", "construction", "retail", "care"];
  // Same values as PACKAGE_WINDOWS in settings.py: the package sets the window, an admin can override it.
  const PACKAGES = [
    { value: "", label: "Not set" },
    { value: "alert", label: "Alert" },
    { value: "pro", label: "Pro" },
    { value: "guarded", label: "Guarded" },
  ];
  const PACKAGE_WINDOWS = { alert: 12, pro: 24, guarded: 24 };
  const DEFAULT_WINDOW_HOURS = 24;

  function packageLabel(v) {
    const hit = PACKAGES.filter(function (o) { return o.value === v; })[0];
    return hit && hit.value ? hit.label : "Not set";
  }

  // Package and Console window selects. Picking a package sets the window; it can then be changed by hand.
  function packageFields(p, site) {
    const pkg = selectOf(p + "-package", PACKAGES);
    const win = selectOf(p + "-window", [{ value: "12", label: "12 hours" }, { value: "24", label: "24 hours" }]);
    pkg.value = (site && site.package) || "";
    win.value = String((site && site.live_window_hours) || DEFAULT_WINDOW_HOURS);
    pkg.addEventListener("change", function () {
      win.value = String(Object.prototype.hasOwnProperty.call(PACKAGE_WINDOWS, pkg.value) ? PACKAGE_WINDOWS[pkg.value] : DEFAULT_WINDOW_HOURS);
    });
    return {
      node: el("div", { class: "grid-2" }, [field(p + "-package", "Package", pkg), field(p + "-window", "Console window", win)]),
      apply: function (target) {
        target.package = pkg.value || null;
        target.live_window_hours = Number(win.value);
      },
    };
  }

  function typeLabel(t) {
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
  }

  function slug(name) {
    return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "site";
  }

  // Case-insensitive match for the Search cameras filters.
  function matches(name, q) {
    return name.toLowerCase().indexOf(q.trim().toLowerCase()) !== -1;
  }

  // Shared camera-name rules (camera list and Find cameras): "" when fine, else a problem code.
  // others are the names already taken; compared exactly, like the saved names.
  const NAME_RE = /^[A-Za-z0-9_-]{1,64}$/;
  function nameProblem(name, others) {
    if (!name) return "empty";
    if (!NAME_RE.test(name)) return "format";
    if (others.indexOf(name) !== -1) return "duplicate";
    return "";
  }
  const NAME_FORMAT_MSG = "Use letters, numbers, - and _ only, up to 64 characters.";
  M.nameProblem = nameProblem;
  M.nameFormatMsg = NAME_FORMAT_MSG;

  // Camera list for the site forms. Works on a draft; nothing touches the site until apply().
  // Each row is {cam, input, li}: cam is the existing camera object, or null for a new one.
  function cameraEditor(p, site, st) {
    const rows = [];
    const removed = [];
    const msg = el("p", { class: "mock-note", role: "alert", hidden: "" });
    const count = el("p", { class: "muted small", role: "status", "aria-live": "polite" });
    const list = el("ul", { class: "cam-list" });
    const box = el("div", { class: "cam-box" }, [list]);
    const searchIn = el("input", { id: p + "-cam-search", type: "search", autocomplete: "off" });
    const addIn = el("input", { id: p + "-cam-add", type: "text", autocomplete: "off" });
    const addBtn = el("button", { type: "button", class: "btn btn-ghost", text: "Add camera" });

    function say(text) {
      msg.textContent = text;
      msg.hidden = !text;
    }
    function names(except) {
      return rows.filter(function (r) { return r !== except; }).map(function (r) { return r.input.value.trim(); });
    }
    function refresh() {
      const q = searchIn.value;
      let shown = 0;
      rows.forEach(function (r) {
        const ok = !q.trim() || matches(r.input.value, q);
        r.li.hidden = !ok;
        if (ok) shown += 1;
      });
      count.textContent = M.showing(shown, rows.length, "camera");
    }
    function removeWarning(row) {
      const gone = removed.map(function (r) { return r.cam.name; }).concat(row.cam ? [row.cam.name] : []);
      const zones = row.cam ? row.cam.zones.length : 0;
      let text = "Removing " + (row.input.value.trim() || "this camera") + " also removes its " + M.plural(zones, "zone") + " from this view.";
      const orphans = ((site && site.rules) || []).filter(function (r) {
        return r.cameras && r.cameras.length > 0 && r.cameras.every(function (n) { return gone.indexOf(n) !== -1; });
      }).map(function (r) { return r.rule_id; });
      if (orphans.length) {
        text += " Rules left with no camera would then cover every camera: " + orphans.join(", ") + ".";
      }
      return text;
    }
    function addRow(cam, name) {
      const input = el("input", { type: "text", value: name, autocomplete: "off", "aria-label": "Camera name " + name });
      const rm = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Remove", "aria-label": "Remove camera " + name });
      const li = el("li", { class: "cam-row" }, [input, rm]);
      const row = { cam: cam, input: input, li: li };
      input.addEventListener("input", function () {
        input.setAttribute("aria-label", "Camera name " + input.value);
        rm.setAttribute("aria-label", "Remove camera " + input.value);
        say("");
        refresh();
      });
      rm.addEventListener("click", function () {
        confirmDelete(li, input.value, function () {
          rows.splice(rows.indexOf(row), 1);
          if (cam) removed.push(row);
          li.remove();
          say("");
          refresh();
          addIn.focus();
        }, removeWarning(row));
      });
      rows.push(row);
      list.appendChild(li);
    }
    (site ? site.cameras : []).forEach(function (c) { addRow(c, c.name); });

    function add() {
      const name = addIn.value.trim();
      const bad = nameProblem(name, names());
      if (bad) {
        say(bad === "empty" ? "Enter a camera name to add." : bad === "format" ? NAME_FORMAT_MSG : "A camera named " + name + " is already in this list.");
        addIn.focus();
        return;
      }
      say("");
      addRow(null, name);
      addIn.value = "";
      refresh();
      addIn.focus();
    }
    addBtn.addEventListener("click", add);
    addIn.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        add();
      }
    });
    searchIn.addEventListener("input", refresh);
    searchIn.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") ev.preventDefault();
    });
    refresh();

    const node = el("fieldset", { class: "cam-editor" }, [
      el("legend", { text: "Cameras" }),
      el("div", { class: "mock-search" }, [field(p + "-cam-search", "Search cameras", searchIn), count]),
      box,
      el("div", { class: "cam-add" }, [field(p + "-cam-add", "Add camera", addIn), addBtn]),
      msg,
    ]);

    return {
      node: node,
      // False, with a message, when any name is empty or repeated.
      validate: function () {
        const all = names();
        if (all.some(function (n) { return !n; })) {
          say("Every camera needs a name.");
          return false;
        }
        const badFmt = all.filter(function (n) { return nameProblem(n, []) === "format"; })[0];
        if (badFmt) {
          say(badFmt + ": " + NAME_FORMAT_MSG);
          return false;
        }
        const dup = all.filter(function (n, i) { return all.indexOf(n) !== i; })[0];
        if (dup) {
          say("Two cameras are named " + dup + ". Camera names must be different.");
          return false;
        }
        say("");
        return true;
      },
      // Writes the draft to the site: renames follow into rules and drawings, removals drop out.
      apply: function (target) {
        const rename = {};
        const keptNames = [];
        const cams = rows.map(function (r) {
          const n = r.input.value.trim();
          keptNames.push(n);
          if (r.cam) {
            if (r.cam.name !== n) rename[r.cam.name] = n;
            r.cam.name = n;
            return r.cam;
          }
          return { name: n, zones: [], snapshot_incident_id: null };
        });
        const gone = removed.map(function (r) { return r.cam.name; }).filter(function (n) { return keptNames.indexOf(n) === -1; });
        const moved = {};
        Object.keys(rename).forEach(function (o) {
          const k = target.site_id + "/" + o;
          if (st.drawings[k]) moved[target.site_id + "/" + rename[o]] = st.drawings[k];
          delete st.drawings[k];
        });
        gone.forEach(function (n) { delete st.drawings[target.site_id + "/" + n]; });
        Object.keys(moved).forEach(function (k) { st.drawings[k] = moved[k]; });
        (target.rules || []).forEach(function (r) {
          if (!r.cameras) return;
          r.cameras = r.cameras
            .map(function (n) { return Object.prototype.hasOwnProperty.call(rename, n) ? rename[n] : n; })
            .filter(function (n) { return gone.indexOf(n) === -1; });
        });
        target.cameras = cams;
      },
    };
  }

  function zoneCount(site) {
    return site.cameras.reduce(function (n, c) { return n + c.zones.length; }, 0);
  }

  registerTab("Sites", function (panel, st) {
    let seq = 0;
    const live = el("p", { class: "mock-status", role: "status", "aria-live": "polite", tabindex: "-1" });

    // Everything that reads the site list elsewhere is rebuilt from state when next shown.
    function changed() {
      st.usersStale = true;
      invalidate("Zones", "Rules", "Alert routing");
      fill();
    }

    function hoursFields(prefix, window0) {
      const start = el("input", { id: prefix + "-start", type: "time", value: window0 ? window0.start : "" });
      const end = el("input", { id: prefix + "-end", type: "time", value: window0 ? window0.end : "" });
      return { start: start, end: end, nodes: [field(prefix + "-start", "Hours start", start), field(prefix + "-end", "Hours end", end)] };
    }

    const HOURS_MSG = "Fill in both hours, or leave both empty for always monitored.";

    // Both or neither. The first window keeps its days when only start and end change.
    function applySchedule(site, startV, endV) {
      const old = site.schedule || [];
      const rest = old.slice(1);
      site.schedule = startV && endV ? [{ start: startV, end: endV, days: old[0] && old[0].days ? old[0].days : [] }].concat(rest) : rest;
    }
    function hoursOk(hf, msg) {
      const bad = !hf.start.value !== !hf.end.value;
      msg.textContent = bad ? HOURS_MSG : "";
      return !bad;
    }

    function siteCard(site) {
      const camRows = el("tbody");
      site.cameras.forEach(function (c) {
        camRows.appendChild(el("tr", null, [el("th", { scope: "row", text: c.name }), el("td", { text: c.zones.join(", ") })]));
      });
      const camSearch = el("input", { id: "mock-cardsearch-" + site.site_id, type: "search", autocomplete: "off" });
      const camCount = el("p", { class: "muted small", role: "status", "aria-live": "polite" });
      function filterCams() {
        let shown = 0;
        Array.prototype.forEach.call(camRows.children, function (tr, i) {
          const ok = !camSearch.value.trim() || matches(site.cameras[i].name, camSearch.value);
          tr.hidden = !ok;
          if (ok) shown += 1;
        });
        camCount.textContent = M.showing(shown, site.cameras.length, "camera");
      }
      camSearch.addEventListener("input", filterCams);
      const camTable = el("table", { class: "table" }, [
        el("thead", null, [el("tr", null, [el("th", { scope: "col", text: "Camera" }), el("th", { scope: "col", text: "Zones" })])]),
        camRows,
      ]);
      const facts = el("dl", { class: "kv mock-facts" }, [
        el("div", null, [el("dt", { text: "Type" }), el("dd", { text: typeLabel(site.site_type) })]),
        el("div", null, [el("dt", { text: "Time zone" }), el("dd", { text: site.timezone })]),
        el("div", null, [el("dt", { text: "Monitored" }), el("dd", { text: hours(site.schedule) })]),
        el("div", null, [el("dt", { text: "Package" }), el("dd", { text: packageLabel(site.package) })]),
        el("div", null, [el("dt", { text: "Console window" }), el("dd", { text: (site.live_window_hours || DEFAULT_WINDOW_HOURS) + " hours" })]),
        el("div", null, [el("dt", { text: "Rules" }), el("dd", { text: String(site.rules.length) })]),
      ]);
      const edit = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Edit", "aria-label": "Edit " + site.name }));
      const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + site.name }));
      const find = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Find cameras", "aria-label": "Find cameras on " + site.name }));
      const head = el("div", { class: "mock-card-head" }, [el("h2", { text: site.name }), el("div", { class: "mock-actions" }, [find, edit, del])]);
      const body = el("div", null, [
        facts,
        el("div", { class: "mock-search" }, [field("mock-cardsearch-" + site.site_id, "Search cameras", camSearch), camCount]),
        el("div", { class: "table-scroll cam-scroll" }, [camTable]),
      ]);
      filterCams();
      const card = el("section", { class: "card", "data-testid": "mock-site" }, [head, body]);

      find.addEventListener("click", function () {
        M.findCameras(site, st, card, function (n) {
          live.textContent = M.plural(n, "camera") + " added";
          st.usersStale = true;
          invalidate("Zones", "Rules", "Alert routing");
          fill();
          focusCard(site, "Find cameras");
        });
      });

      edit.addEventListener("click", function () {
        seq += 1;
        const p = "mock-site-edit-" + seq;
        const nameIn = el("input", { id: p + "-name", type: "text", required: "", value: site.name });
        const typeSel = selectOf(p + "-type", SITE_TYPES.map(function (t) { return { value: t, label: typeLabel(t) }; }));
        typeSel.value = site.site_type;
        const tzIn = el("input", { id: p + "-tz", type: "text", required: "", value: site.timezone });
        const hf = hoursFields(p, (site.schedule || [])[0]);
        const pf = packageFields(p, site);
        const cams = cameraEditor(p, site, st);
        const hoursMsg = el("p", { class: "mock-note", role: "alert" });
        const save = el("button", { type: "submit", class: "btn btn-primary", text: "Save" });
        const cancel = el("button", { type: "button", class: "btn btn-ghost", text: "Cancel" });
        const form = el("form", { class: "mock-form" }, [
          el("div", { class: "grid-2" }, [field(p + "-name", "Site name", nameIn), field(p + "-type", "Type", typeSel)]),
          el("div", { class: "grid-2" }, [field(p + "-tz", "Time zone", tzIn)]),
          el("div", { class: "grid-2" }, hf.nodes),
          hoursMsg,
          pf.node,
          cams.node,
          el("div", { class: "mock-actions" }, [save, cancel]),
        ]);
        adminOnly(form);
        cancel.addEventListener("click", function () {
          fill();
          focusCard(site, "Edit");
        });
        form.addEventListener("keydown", function (ev) {
          if (ev.key === "Escape") cancel.click();
        });
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          const hoursGood = hoursOk(hf, hoursMsg);
          if (!cams.validate() || !hoursGood) return;
          const old = site.name;
          site.name = nameIn.value.trim();
          site.site_type = typeSel.value;
          site.timezone = tzIn.value.trim();
          applySchedule(site, hf.start.value, hf.end.value);
          pf.apply(site);
          cams.apply(site);
          if (old !== site.name) {
            st.users.forEach(function (u) {
              u.sites = u.sites.map(function (n) { return n === old ? site.name : n; });
            });
          }
          live.textContent = "Saved " + site.name;
          changed();
          focusCard(site, "Edit");
        });
        body.replaceChildren(form);
        nameIn.focus();
      });

      del.addEventListener("click", function () {
        const routes = st.routes.filter(function (r) { return r.sites !== "all" && r.sites.indexOf(site.site_id) !== -1; }).length;
        const warning =
          "Deleting " + site.name + " also removes its " + M.plural(zoneCount(site), "zone") + ", " +
          M.plural(site.rules.length, "rule") + " and " + M.plural(routes, "alert route") + " from this view.";
        confirmDelete(card, site.name, function () {
          st.sites.splice(st.sites.indexOf(site), 1);
          // A route for all sites stays; a route that only named this site goes with it.
          st.routes = st.routes.filter(function (r) {
            if (r.sites === "all") return true;
            r.sites = r.sites.filter(function (id) { return id !== site.site_id; });
            return r.sites.length > 0;
          });
          Object.keys(st.drawings).forEach(function (k) {
            if (k.indexOf(site.site_id + "/") === 0) delete st.drawings[k];
          });
          st.users.forEach(function (u) {
            const left = u.sites.filter(function (n) { return n !== site.name; });
            u.sites = left.length ? left : ["No sites yet"];
          });
          live.textContent = "Deleted " + site.name + " and its zones, rules and routes";
          changed();
          live.focus();
        }, warning);
      });
      return card;
    }

    function focusCard(site, label) {
      const i = st.sites.indexOf(site);
      const card = panel.querySelectorAll("[data-testid=mock-site]")[i];
      const b = card && Array.prototype.slice.call(card.querySelectorAll("button")).filter(function (x) { return x.textContent === label; })[0];
      if (b) b.focus();
    }

    function addCard() {
      const p = "mock-site-add-f";
      const nameIn = el("input", { id: p + "-name", type: "text", required: "", autocomplete: "off" });
      const typeSel = selectOf(p + "-type", SITE_TYPES.map(function (t) { return { value: t, label: typeLabel(t) }; }));
      const tzIn = el("input", { id: p + "-tz", type: "text", required: "", autocomplete: "off", value: "UTC" });
      const hf = hoursFields(p, null);
      const pf = packageFields(p, null);
      const cams = cameraEditor(p, null, st);
      const hoursMsg = el("p", { class: "mock-note", role: "alert" });
      const form = el("form", { class: "mock-form" }, [
        el("div", { class: "grid-2" }, [field(p + "-name", "Site name", nameIn), field(p + "-type", "Type", typeSel)]),
        el("div", { class: "grid-2" }, [field(p + "-tz", "Time zone", tzIn)]),
        el("div", { class: "grid-2" }, hf.nodes),
        hoursMsg,
        el("p", { class: "muted small", text: "Leave both hours empty for always monitored." }),
        pf.node,
        cams.node,
        el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add site" })]),
      ]);
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        const hoursGood = hoursOk(hf, hoursMsg);
        if (!cams.validate() || !hoursGood) return;
        const name = nameIn.value.trim();
        let id = slug(name);
        while (st.sites.some(function (s) { return s.site_id === id; })) id += "-2";
        const site = {
          site_id: id,
          name: name,
          site_type: typeSel.value,
          timezone: tzIn.value.trim(),
          schedule: [],
          cameras: [],
          rules: [],
        };
        pf.apply(site);
        cams.apply(site);
        applySchedule(site, hf.start.value, hf.end.value);
        st.sites.push(site);
        live.textContent = "Added " + site.name;
        changed();
        const add = panel.querySelector("#mock-site-add input");
        if (add) add.focus();
      });
      return adminOnly(el("section", { class: "card", id: "mock-site-add" }, [
        el("h2", { text: "Add site" }),
        el("p", { class: "muted small", text: "The site is kept on this page only." }),
        form,
      ]));
    }

    function fill() {
      panel.replaceChildren();
      if (!st.seed) {
        panel.appendChild(el("p", { class: "muted", text: "Loading sites…" }));
        return;
      }
      const note = seedNote(st.seed);
      if (note) panel.appendChild(note);
      panel.appendChild(live);
      st.sites.forEach(function (site) {
        panel.appendChild(siteCard(site));
      });
      panel.appendChild(addCard());
    }
    fill();
    return fill;
  });
})();

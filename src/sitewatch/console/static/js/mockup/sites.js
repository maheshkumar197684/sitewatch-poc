// Next-phase mockup: Sites tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, seedNote, hours, selectOf, adminOnly, confirmDelete, invalidate } = M;
  const registerTab = M.registerTab;
  const SITE_TYPES = ["warehouse", "construction", "retail", "care"];

  function slug(name) {
    return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "site";
  }

  function cameraNames(text) {
    return text
      .split(",")
      .map(function (t) { return t.trim(); })
      .filter(function (t, i, all) { return t && all.indexOf(t) === i; });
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
      const edit = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Edit", "aria-label": "Edit " + site.name }));
      const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + site.name }));
      const head = el("div", { class: "mock-card-head" }, [el("h2", { text: site.name }), el("div", { class: "mock-actions" }, [edit, del])]);
      const body = el("div", null, [facts, el("div", { class: "table-scroll" }, [camTable])]);
      const card = el("section", { class: "card", "data-testid": "mock-site" }, [head, body]);

      edit.addEventListener("click", function () {
        seq += 1;
        const p = "mock-site-edit-" + seq;
        const nameIn = el("input", { id: p + "-name", type: "text", required: "", value: site.name });
        const typeSel = selectOf(p + "-type", SITE_TYPES.map(function (t) { return { value: t, label: t }; }));
        typeSel.value = site.site_type;
        const tzIn = el("input", { id: p + "-tz", type: "text", required: "", value: site.timezone });
        const hf = hoursFields(p, (site.schedule || [])[0]);
        const camIn = el("input", { id: p + "-cams", type: "text", value: site.cameras.map(function (c) { return c.name; }).join(", ") });
        const hoursMsg = el("p", { class: "mock-note", role: "alert" });
        const save = el("button", { type: "submit", class: "btn btn-primary", text: "Save" });
        const cancel = el("button", { type: "button", class: "btn btn-ghost", text: "Cancel" });
        const form = el("form", { class: "mock-form" }, [
          el("div", { class: "grid-2" }, [field(p + "-name", "Site name", nameIn), field(p + "-type", "Type", typeSel)]),
          el("div", { class: "grid-2" }, [field(p + "-tz", "Time zone", tzIn), field(p + "-cams", "Cameras (comma separated)", camIn)]),
          el("div", { class: "grid-2" }, hf.nodes),
          hoursMsg,
          el("p", { class: "muted small", text: "Removing a camera name here removes that camera and its zones from the view." }),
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
          if (!hoursOk(hf, hoursMsg)) return;
          const old = site.name;
          site.name = nameIn.value.trim();
          site.site_type = typeSel.value;
          site.timezone = tzIn.value.trim();
          applySchedule(site, hf.start.value, hf.end.value);
          const wanted = cameraNames(camIn.value);
          site.cameras = wanted.map(function (n) {
            return site.cameras.filter(function (c) { return c.name === n; })[0] || { name: n, zones: [], snapshot_incident_id: null };
          });
          if (old !== site.name) {
            st.users.forEach(function (u) {
              u.sites = u.sites.map(function (n) { return n === old ? site.name : n; });
            });
          }
          live.textContent = "Saved " + site.name + " (mockup)";
          changed();
          focusCard(site, "Edit");
        });
        body.replaceChildren(form);
        nameIn.focus();
      });

      del.addEventListener("click", function () {
        const routes = st.routes.filter(function (r) { return r.sites !== "all" && r.sites.indexOf(site.site_id) !== -1; }).length;
        const warning =
          "Deleting " + site.name + " also removes its " + zoneCount(site) + " zones, " + site.rules.length +
          " rules and " + routes + " alert routes from this view.";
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
          live.textContent = "Deleted " + site.name + " and its zones, rules and routes (mockup)";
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
      const typeSel = selectOf(p + "-type", SITE_TYPES.map(function (t) { return { value: t, label: t }; }));
      const tzIn = el("input", { id: p + "-tz", type: "text", required: "", autocomplete: "off", value: "UTC" });
      const hf = hoursFields(p, null);
      const camIn = el("input", { id: p + "-cams", type: "text", autocomplete: "off" });
      const hoursMsg = el("p", { class: "mock-note", role: "alert" });
      const form = el("form", { class: "mock-form" }, [
        el("div", { class: "grid-2" }, [field(p + "-name", "Site name", nameIn), field(p + "-type", "Type", typeSel)]),
        el("div", { class: "grid-2" }, [field(p + "-tz", "Time zone", tzIn), field(p + "-cams", "Cameras (comma separated)", camIn)]),
        el("div", { class: "grid-2" }, hf.nodes),
        hoursMsg,
        el("p", { class: "muted small", text: "Leave both hours empty for always monitored." }),
        el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add site" })]),
      ]);
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (!hoursOk(hf, hoursMsg)) return;
        const name = nameIn.value.trim();
        let id = slug(name);
        while (st.sites.some(function (s) { return s.site_id === id; })) id += "-2";
        const site = {
          site_id: id,
          name: name,
          site_type: typeSel.value,
          timezone: tzIn.value.trim(),
          schedule: [],
          cameras: cameraNames(camIn.value).map(function (n) { return { name: n, zones: [], snapshot_incident_id: null }; }),
          rules: [],
        };
        applySchedule(site, hf.start.value, hf.end.value);
        st.sites.push(site);
        live.textContent = "Added " + site.name + " (mockup)";
        changed();
        const add = panel.querySelector("#mock-site-add input");
        if (add) add.focus();
      });
      return adminOnly(el("section", { class: "card", id: "mock-site-add" }, [
        el("h2", { text: "Add site" }),
        el("p", { class: "muted small", text: "Mockup: the site is kept on this page only." }),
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

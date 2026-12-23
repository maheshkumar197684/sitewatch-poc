// Next-phase mockup: Alert routing tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, waiting, ticked, CHANNELS, adminOnly, confirmDelete, editRow } = M;
  const registerTab = M.registerTab;
  const ALL = "All sites";
  const VERDICTS = ["ALERT", "REVIEW"];

  registerTab("Alert routing", function (panel, st) {
    if (!waiting(panel, st)) return;
    const live = el("p", { class: "mock-status", role: "status", "aria-live": "polite", tabindex: "-1" });
    const body = el("tbody");
    let lastSig = "";

    function siteNames() {
      return [ALL].concat(st.sites.map(function (s) { return s.name; }));
    }
    function userNames(extra) {
      const names = st.users.map(function (u) { return u.name; });
      (extra || []).forEach(function (n) {
        if (names.indexOf(n) === -1) names.push(n);
      });
      return names;
    }
    // Ticked site names back to the route shape: "all" or a list of site ids.
    function toSites(picked) {
      if (picked.indexOf(ALL) !== -1) return "all";
      return st.sites
        .filter(function (s) { return picked.indexOf(s.name) !== -1; })
        .map(function (s) { return s.site_id; });
    }
    function sitesText(r) {
      if (r.sites === "all") return ALL;
      const names = r.sites.map(function (id) {
        const s = st.sites.filter(function (x) { return x.site_id === id; })[0];
        return s ? s.name : id;
      });
      return names.join(", ") || "No sites";
    }
    function pickedNames(r) {
      return r.sites === "all"
        ? [ALL]
        : r.sites.map(function (id) {
            const s = st.sites.filter(function (x) { return x.site_id === id; })[0];
            return s ? s.name : id;
          });
    }
    // "All sites" is exclusive: ticking it clears the specific sites, and ticking a site clears it.
    function exclusive(box) {
      box.addEventListener("change", function (ev) {
        const t = ev.target;
        if (!t || t.type !== "checkbox" || !t.checked) return;
        box.querySelectorAll("input").forEach(function (c) {
          if (c !== t && (t.value === ALL || c.value === ALL)) c.checked = false;
        });
      });
    }
    function otherWith(verdict, except) {
      return st.routes.some(function (o) { return o !== except && o.verdict === verdict; });
    }
    function noRouteText(verdict) {
      return "No other route sends " + verdict + "s. " + verdict + "s would reach nobody.";
    }
    function problem(sitesV, channelsV, minutes, peopleV) {
      if (!sitesV.length) return "Pick at least one site.";
      if (!channelsV.length) return "Pick at least one channel.";
      if (!peopleV.length) return "Pick at least one person to message.";
      if (!(minutes >= 1)) return "Escalation must be at least 1 minute.";
      return "";
    }
    function signature() {
      return JSON.stringify([st.routes, st.sites.map(function (s) { return s.name; }), userNames()]);
    }
    function focusButton(id, label) {
      body.querySelectorAll("button[data-route]").forEach(function (b) {
        if (b.dataset.route === id && b.textContent === label) b.focus();
      });
    }

    function fillRows() {
      lastSig = signature();
      body.replaceChildren();
      st.routes.forEach(function (r, i) {
        const n = i + 1;
        const title = "route " + n;
        const edit = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Edit", "aria-label": "Edit " + title, "data-route": r.id }));
        const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + title, "data-route": r.id }));
        const actions = adminOnly(el("td", null, [edit, del]));
        const row = el("tr", { "data-testid": "mock-route" }, [
          el("th", { scope: "row" }, [el("span", { class: "vchip vchip-sm vchip-" + r.verdict.toLowerCase(), text: r.verdict })]),
          el("td", { text: sitesText(r) }),
          el("td", { text: r.channels.join(", ") }),
          el("td", { text: r.people.join(", ") || "Nobody yet" }),
          el("td", { text: r.escalate_min + " min" }),
          actions,
        ]);
        edit.addEventListener("click", function () {
          const editor = editRow({
            title: title,
            values: { verdict: r.verdict, sites: pickedNames(r), channels: r.channels, people: r.people, escalate_min: String(r.escalate_min) },
            fields: [
              { key: "verdict", label: "Result", type: "select", options: VERDICTS },
              { key: "sites", label: "Sites", type: "checks", options: siteNames() },
              { key: "channels", label: "Channels", type: "checks", options: CHANNELS },
              { key: "people", label: "People", type: "checks", options: userNames(r.people) },
              { key: "escalate_min", label: "Escalation (minutes)", type: "number", required: true },
            ],
            onSave: function (v) {
              const sitesV = toSites(v.sites);
              const minutes = Number(v.escalate_min);
              let bad = problem(sitesV, v.channels, minutes, v.people);
              if (!bad && v.verdict !== r.verdict && !otherWith(r.verdict, r)) {
                bad = noRouteText(r.verdict) + " Add another " + r.verdict + " route first.";
              }
              if (bad) {
                live.textContent = bad;
                return;
              }
              r.verdict = v.verdict;
              r.sites = sitesV;
              r.channels = v.channels;
              r.people = v.people;
              r.escalate_min = minutes;
              fillRows();
              live.textContent = "Saved " + title + " (mockup)";
              focusButton(r.id, "Edit");
            },
            onCancel: function () {
              fillRows();
              focusButton(r.id, "Edit");
            },
          });
          row.replaceWith(editor);
          const sitesSet = editor.querySelector("fieldset[aria-label^='Sites for']");
          if (sitesSet) exclusive(sitesSet);
          editor.querySelector("select").focus();
        });
        del.addEventListener("click", function () {
          confirmDelete(actions, title, function () {
            st.routes.splice(st.routes.indexOf(r), 1);
            fillRows();
            live.textContent = "Deleted " + title + " (mockup)";
            live.focus();
          }, otherWith(r.verdict, r) ? undefined : noRouteText(r.verdict));
        });
        body.appendChild(row);
      });
      if (!st.routes.length) {
        body.appendChild(el("tr", null, [el("td", { colspan: "6", class: "muted", text: "No alert routes. Nobody would be messaged." })]));
      }
    }

    const table = el("table", { class: "table", "data-testid": "routes-table" }, [
      el("thead", null, [el("tr", null, [
        el("th", { scope: "col", text: "Result" }),
        el("th", { scope: "col", text: "Sites" }),
        el("th", { scope: "col", text: "Channels" }),
        el("th", { scope: "col", text: "People" }),
        el("th", { scope: "col", text: "Escalate after" }),
        adminOnly(el("th", { scope: "col", text: "Actions" })),
      ])]),
      body,
    ]);

    // Add route form.
    const verdictSel = el("select", { id: "mock-route-verdict" }, VERDICTS.map(function (v) {
      return el("option", { value: v, text: v });
    }));
    const sitesBox = el("fieldset", { class: "mock-sites" });
    const channelsBox = el("fieldset", { class: "mock-sites" }, [el("legend", { text: "Channels" })]);
    const peopleBox = el("fieldset", { class: "mock-sites" });
    const escIn = el("input", { id: "mock-route-esc", type: "number", min: "1", value: "5", required: "" });
    const msg = el("p", { class: "mock-note", role: "alert" });
    CHANNELS.forEach(function (c, j) {
      const id = "mock-route-channel-" + j;
      const cb = el("input", { type: "checkbox", id: id, value: c });
      channelsBox.appendChild(el("label", { class: "day", for: id }, [cb, el("span", { text: c })]));
    });
    function fillChoices() {
      const keep = {};
      [sitesBox, peopleBox].forEach(function (box) {
        ticked(box).forEach(function (n) { keep[box === sitesBox ? "s:" + n : "p:" + n] = true; });
      });
      sitesBox.replaceChildren(el("legend", { text: "Sites" }));
      siteNames().forEach(function (n, i) {
        const id = "mock-route-site-" + i;
        const cb = el("input", { type: "checkbox", id: id, value: n });
        cb.checked = !!keep["s:" + n];
        sitesBox.appendChild(el("label", { class: "day", for: id }, [cb, el("span", { text: n })]));
      });
      peopleBox.replaceChildren(el("legend", { text: "People" }));
      userNames().forEach(function (n, i) {
        const id = "mock-route-person-" + i;
        const cb = el("input", { type: "checkbox", id: id, value: n });
        cb.checked = !!keep["p:" + n];
        peopleBox.appendChild(el("label", { class: "day", for: id }, [cb, el("span", { text: n })]));
      });
    }
    exclusive(sitesBox);
    const form = el("form", { class: "mock-form" }, [
      el("div", { class: "grid-2" }, [field("mock-route-verdict", "Result", verdictSel), field("mock-route-esc", "Escalate after (minutes)", escIn)]),
      sitesBox,
      channelsBox,
      peopleBox,
      msg,
      el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add route" })]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const sitesV = toSites(ticked(sitesBox));
      const channelsV = ticked(channelsBox);
      const minutes = Number(escIn.value);
      const bad = problem(sitesV, channelsV, minutes, ticked(peopleBox));
      msg.textContent = bad;
      if (bad) return;
      st.routeSeq += 1;
      st.routes.push({ id: "route-" + st.routeSeq, sites: sitesV, verdict: verdictSel.value, channels: channelsV, people: ticked(peopleBox), escalate_min: minutes });
      fillRows();
      form.reset();
      fillChoices();
      live.textContent = "Added route " + st.routes.length + " (mockup)";
      verdictSel.focus();
    });
    const addCard = adminOnly(el("section", { class: "card", id: "mock-route-add" }, [
      el("h2", { text: "Add route" }),
      el("p", { class: "muted small", text: "Mockup: routes are kept on this page only. Who is messaged is example data." }),
      form,
    ]));
    const readOnly = el("p", { class: "muted small", text: "Read only for supervisors." });

    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Alert routes" }),
      el("p", { class: "muted small", text: "Each route says where an ALERT or REVIEW goes, who is messaged, and when it escalates to a supervisor." }),
      live,
      el("div", { class: "table-scroll" }, [table]),
      readOnly,
    ]));
    panel.appendChild(addCard);
    fillChoices();
    fillRows();
    // Users may have been added, renamed or deleted since this tab was last shown.
    panel.addEventListener("mockshow", function () {
      readOnly.hidden = st.role === "Admin";
      fillChoices();
      if (signature() !== lastSig) fillRows();
    });
    readOnly.hidden = st.role === "Admin";
  }, { usesSeed: true });
})();

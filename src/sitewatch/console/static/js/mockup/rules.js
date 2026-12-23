// Next-phase mockup: Rules tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, hours, seedSites, selectOf, waiting, siteOptions, sensitivityOf, whereOf, rangeField, FIXED_SENTENCE, adminOnly, confirmDelete, editRow, invalidate } = M;
  const registerTab = M.registerTab;

  function minScoreOf(sensitivity) {
    return Math.round((1 - sensitivity / 10) * 100) / 100;
  }
  function split(text) {
    return text
      .split(",")
      .map(function (t) { return t.trim(); })
      .filter(function (t, i, all) { return t && all.indexOf(t) === i; });
  }
  function siteZones(site, extra) {
    const names = [];
    site.cameras.forEach(function (c) {
      c.zones.forEach(function (z) {
        if (names.indexOf(z) === -1) names.push(z);
      });
    });
    (extra || []).forEach(function (z) {
      if (names.indexOf(z) === -1) names.push(z);
    });
    return names;
  }

  registerTab("Rules", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    const siteSel = selectOf("mock-rule-site", siteOptions(sites));
    const live = el("p", { class: "mock-status", role: "status", "aria-live": "polite", tabindex: "-1" });
    const body = el("tbody");
    const table = el("table", { class: "table", "data-testid": "rules-table" }, [
      el("thead", null, [el("tr", null, ["Rule", "Who", "Where", "How long", "When", "Result", "Sensitivity"].map(function (h) {
        return el("th", { scope: "col", text: h });
      }).concat([adminOnly(el("th", { scope: "col", text: "Actions" }))]))]),
      body,
    ]);
    let rowSeq = 0;
    function site() {
      return sites[Number(siteSel.value)];
    }
    function hoursOf(r) {
      return r.hoursText !== undefined ? r.hoursText : r.schedule ? hours(r.schedule) : "Site hours";
    }
    function sensOf(r) {
      return r.sens !== undefined ? r.sens : sensitivityOf(r.min_score);
    }
    function focusButton(id, label) {
      body.querySelectorAll("button[data-rule]").forEach(function (b) {
        if (b.dataset.rule === id && b.textContent === label) b.focus();
      });
    }

    function row(r) {
      rowSeq += 1;
      const hoursIn = el("input", { id: "mock-rule-hours-" + rowSeq, type: "text", "aria-label": "Hours for " + r.id, value: hoursOf(r) });
      hoursIn.addEventListener("input", function () {
        r.hoursText = hoursIn.value;
      });
      const sens = rangeField("mock-rule-sens-" + rowSeq, "Sensitivity for " + r.id, sensOf(r), true);
      sens.input.addEventListener("input", function () {
        r.sens = Number(sens.input.value);
      });
      const rule = el("th", { scope: "row" }, [el("span", { class: "mono rule-id", text: r.id })]);
      if (r.description) rule.appendChild(el("div", { class: "muted small", text: r.description }));
      rule.appendChild(el("div", { class: "muted small", text: "kind " + (r.kind || "alert") + ", priority " + (r.priority || "high") }));
      if (r.mock === "new") rule.appendChild(el("span", { class: "chip", text: "new (mockup)" }));
      else if (r.mock === "edited") rule.appendChild(el("span", { class: "chip", text: "edited (mockup)" }));
      const edit = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Edit", "aria-label": "Edit " + r.id, "data-rule": r.id }));
      const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + r.id, "data-rule": r.id }));
      const actions = adminOnly(el("td", null, [edit, del]));
      const tr = el("tr", null, [
        rule,
        el("td", { text: r.objects.join(", ") || "Any object" }),
        el("td", { text: whereOf(r) }),
        el("td", { text: r.min_duration_s + " s" }),
        el("td", null, [hoursIn]),
        el("td", null, [el("span", { class: "vchip vchip-sm vchip-" + r.verdict_on_match.toLowerCase(), text: r.verdict_on_match })]),
        el("td", null, [sens.node]),
        actions,
      ]);
      edit.addEventListener("click", function () {
        const s = site();
        const editor = editRow({
          title: r.id,
          values: {
            id: r.id,
            who: r.objects.join(", "),
            zones: r.zones || [],
            min_duration_s: String(r.min_duration_s),
            hours: hoursOf(r),
            verdict: r.verdict_on_match,
            sens: String(sensOf(r)),
            description: r.description || "",
            cameras: r.cameras || [],
            kind: r.kind || "alert",
            priority: r.priority || "high",
          },
          fields: [
            { key: "id", label: "Rule id", required: true },
            { key: "who", label: "Who (objects, comma separated)" },
            { key: "zones", label: "Where (zones)", type: "checks", options: siteZones(s, r.zones || []) },
            { key: "min_duration_s", label: "How long (seconds)", type: "number", required: true },
            { key: "hours", label: "When (display only)" },
            { key: "verdict", label: "Result", type: "select", options: ["ALERT", "REVIEW"] },
            { key: "sens", label: "Sensitivity (1 to 10)", type: "number", required: true },
            { key: "description", label: "Description" },
            { key: "kind", label: "Kind", type: "select", options: ["alert", "allow"] },
            { key: "priority", label: "Priority", type: "select", options: ["low", "medium", "high"] },
            { key: "cameras", label: "Cameras", type: "checks", options: s.cameras.map(function (c) { return c.name; }).concat((r.cameras || []).filter(function (n) {
              return !s.cameras.some(function (c) { return c.name === n; });
            })) },
          ],
          onSave: function (v) {
            const secs = Number(v.min_duration_s);
            const sensV = Number(v.sens);
            if (!(secs >= 0) || !(sensV >= 1 && sensV <= 10)) {
              live.textContent = "How long must be 0 or more seconds, and sensitivity 1 to 10.";
              return;
            }
            if (s.rules.some(function (o) { return o !== r && o.id === v.id; })) {
              live.textContent = "Another rule at this site already uses the id " + v.id + ".";
              return;
            }
            r.id = v.id;
            r.objects = split(v.who);
            r.zones = v.zones;
            r.cameras = v.cameras;
            r.min_duration_s = secs;
            r.hoursText = v.hours || "Site hours";
            r.verdict_on_match = v.verdict;
            r.sens = Math.round(sensV);
            r.min_score = minScoreOf(r.sens);
            r.description = v.description;
            r.kind = v.kind;
            r.priority = v.priority;
            if (r.mock !== "new") r.mock = "edited";
            fillRows();
            live.textContent = "Saved " + r.id + " (mockup)";
            focusButton(r.id, "Edit");
          },
          onCancel: function () {
            fillRows();
            focusButton(r.id, "Edit");
          },
        });
        tr.replaceWith(editor);
        editor.querySelector("input").focus();
      });
      del.addEventListener("click", function () {
        confirmDelete(actions, r.id, function () {
          const s = site();
          s.rules.splice(s.rules.indexOf(r), 1);
          fillRows();
          invalidate("Sites");
          live.textContent = "Deleted " + r.id + " (mockup)";
          live.focus();
        });
      });
      return tr;
    }

    const where = selectOf("mock-rule-where", []);
    function refreshWhere() {
      where.replaceChildren(el("option", { value: "Any zone", text: "Any zone" }));
      siteZones(site()).forEach(function (z) {
        where.appendChild(el("option", { value: z, text: z }));
      });
    }
    function fillRows() {
      body.replaceChildren();
      site().rules.forEach(function (r) {
        body.appendChild(row(r));
      });
      if (!body.children.length) {
        body.appendChild(el("tr", null, [el("td", { colspan: "8", class: "muted", text: "This site has no rules." })]));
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
      el("div", { class: "grid-2" }, [field("mock-rule-how", "How long (seconds)", howLong), field("mock-rule-when", "When (display only)", whenIn)]),
      el("div", { class: "grid-2" }, [field("mock-rule-result", "Result", result), sens.node]),
      el("div", { class: "mock-actions" }, [el("button", { type: "submit", class: "btn btn-primary", text: "Add rule (mockup)" })]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const s = site();
      let n = s.rules.filter(function (r) { return r.mock === "new"; }).length + 1;
      const taken = function (id) {
        return s.rules.some(function (r) { return r.id === id; });
      };
      while (taken("NEW-" + String(n).padStart(2, "0"))) n += 1;
      const level = Number(sens.input.value);
      s.rules.push({
        id: "NEW-" + String(n).padStart(2, "0"),
        description: "",
        objects: split(who.value),
        zones: where.value === "Any zone" ? [] : [where.value],
        cameras: [],
        min_duration_s: Number(howLong.value) || 5,
        min_score: minScoreOf(level),
        sens: level,
        verdict_on_match: result.value,
        schedule: null,
        hoursText: whenIn.value.trim() || "Site hours",
        mock: "new",
      });
      fillRows();
      invalidate("Sites");
    });
    const addCard = adminOnly(el("section", { class: "card", id: "mock-rule-add" }, [
      el("h2", { text: "Add rule" }),
      el("p", { class: "muted small", text: "Mockup: new rules appear in the table and are not saved." }),
      form,
    ]));
    siteSel.addEventListener("change", fillRows);

    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Rules" }),
      el("p", { class: "mock-fixed", text: FIXED_SENTENCE }),
      field("mock-rule-site", "Site", siteSel),
      el("p", { class: "muted small", text: "Supervisors can change hours and sensitivity. Only admins can add, edit or delete rules." }),
      live,
      el("div", { class: "table-scroll" }, [table]),
    ]));
    panel.appendChild(addCard);
    fillRows();
  }, { usesSeed: true });
})();

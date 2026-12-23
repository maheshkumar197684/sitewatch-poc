// Next-phase mockup: Rules tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, hours, seedSites, selectOf, waiting, siteOptions, sensitivityOf, whereOf, rangeField, FIXED_SENTENCE } = M;
  const registerTab = M.registerTab;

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
})();

// Next-phase mockup: Sites tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, seedNote, hours } = M;
  const registerTab = M.registerTab;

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
})();

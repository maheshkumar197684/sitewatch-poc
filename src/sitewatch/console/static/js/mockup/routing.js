// Next-phase mockup: Alert routing tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, seedSites, waiting, ticked, CHANNELS } = M;
  const registerTab = M.registerTab;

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
})();

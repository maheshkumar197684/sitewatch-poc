// Next-phase mockup: "Find cameras" on a site card. Demo only: no network scan happens and
// nothing is saved. The camera password is read once, never kept, and its field is cleared.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, adminOnly } = M;
  const SCAN_MS = 1500;

  // Fictional devices. No real brand names. The one marked fails the login test. The first
  // stands for the camera the site already has, so it carries that camera's name.
  const DEVICES = [
    { address: "192.168.10.11", type: "IP camera (bullet)", name: "camera_1", existing: true },
    { address: "192.168.10.12", type: "IP camera (bullet)", name: "dock_door_2" },
    { address: "192.168.10.13", type: "IP camera (dome)", name: "aisle_dome_1" },
    { address: "192.168.10.14", type: "IP camera (dome)", name: "office_dome", fails: true },
    { address: "192.168.10.15", type: "Recorder, 16 channels", name: "recorder_1" },
    { address: "192.168.10.16", type: "IP camera (bullet)", name: "yard_east" },
  ];

  // Builds the panel inside card. onAdded(n) runs after n cameras were put on the site.
  M.findCameras = function (site, st, card, onAdded) {
    const old = card.querySelector(".find-panel");
    if (old) old.remove();

    const panel = adminOnly(el("div", { class: "find-panel", role: "region", "aria-label": "Find cameras" }));
    card.appendChild(panel);
    panel.appendChild(el("p", { class: "mock-note", text: "No network scan runs: the devices below are examples." }));
    panel.appendChild(el("p", { class: "mock-status", role: "status", "aria-live": "polite", text: "Scanning the site network…" }));
    const closeBtn = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Close" });
    panel.appendChild(el("div", { class: "mock-actions" }, [closeBtn]));
    closeBtn.addEventListener("click", function () {
      clearTimeout(timer);
      panel.remove();
      const b = card.querySelector(".mock-card-head button");
      if (b) b.focus();
    });
    panel.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeBtn.click();
    });

    const timer = setTimeout(showResults, SCAN_MS);

    function showResults() {
      panel.replaceChildren();
      const taken = site.cameras.map(function (c) { return c.name; });
      const devices = DEVICES.map(function (d) {
        return d.existing && taken.length ? Object.assign({}, d, { name: taken[0] }) : d;
      });
      // Per device: {d, tick, name, status, nameMsg, state: "new" | "ok" | "failed"}
      const rows = [];
      const tbody = el("tbody");
      devices.forEach(function (d) {
        const known = taken.indexOf(d.name) !== -1;
        const tr = el("tr");
        if (known) {
          tr.appendChild(el("td"));
          tr.appendChild(el("th", { scope: "row", class: "mono", text: d.address }));
          tr.appendChild(el("td", { text: d.type }));
          tr.appendChild(el("td", { text: d.name }));
          tr.appendChild(el("td", { class: "muted", text: "Already added" }));
          tbody.appendChild(tr);
          return;
        }
        const tick = el("input", { type: "checkbox", "aria-label": "Select " + d.address });
        const name = el("input", { type: "text", value: d.name, autocomplete: "off", "aria-label": "Name for " + d.address });
        const status = el("span", { class: "find-status", text: "Not tested" });
        const nameMsg = el("span", { class: "mock-note", role: "alert", hidden: "" });
        const row = { d: d, tick: tick, name: name, status: status, nameMsg: nameMsg, state: "new" };
        tick.addEventListener("change", function () {
          // A fresh tick must be tested again.
          row.state = "new";
          status.textContent = "Not tested";
          status.className = "find-status";
        });
        name.addEventListener("input", function () {
          nameMsg.hidden = true;
          nameMsg.textContent = "";
        });
        tr.appendChild(el("td", null, [tick]));
        tr.appendChild(el("th", { scope: "row", class: "mono", text: d.address }));
        tr.appendChild(el("td", { text: d.type }));
        tr.appendChild(el("td", null, [name, nameMsg]));
        tr.appendChild(el("td", null, [status]));
        tbody.appendChild(tr);
        rows.push(row);
      });
      const table = el("table", { class: "table", "aria-label": "Devices found" }, [
        el("thead", null, [
          el("tr", null, [
            el("th", { scope: "col", text: "Add" }),
            el("th", { scope: "col", text: "Address" }),
            el("th", { scope: "col", text: "Device type" }),
            el("th", { scope: "col", text: "Camera name" }),
            el("th", { scope: "col", text: "Login test" }),
          ]),
        ]),
        tbody,
      ]);

      const userIn = el("input", { id: "find-user-" + site.site_id, type: "text", autocomplete: "off" });
      const passIn = el("input", { id: "find-pass-" + site.site_id, type: "password", autocomplete: "off" });
      const testBtn = el("button", { type: "button", class: "btn btn-ghost", text: "Test login" });
      const addBtn = el("button", { type: "button", class: "btn btn-primary", text: "Add selected" });
      const msg = el("p", { class: "mock-note", role: "alert", hidden: "" });
      function say(text) {
        msg.textContent = text;
        msg.hidden = !text;
      }

      testBtn.addEventListener("click", function () {
        const ticked = rows.filter(function (r) { return r.tick.checked; });
        if (!ticked.length) {
          say("Tick at least one device first.");
          return;
        }
        if (!userIn.value.trim() || !passIn.value) {
          say("Enter the camera login (user and password) first.");
          return;
        }
        // The password is only checked for being present; it is cleared straight away.
        passIn.value = "";
        say("");
        ticked.forEach(function (r) {
          r.state = r.d.fails ? "failed" : "ok";
          r.status.textContent = r.d.fails ? "Login failed" : "Reachable — 2 streams found";
          r.status.className = "find-status " + (r.d.fails ? "is-failed" : "is-ok");
        });
      });

      addBtn.addEventListener("click", function () {
        const ticked = rows.filter(function (r) { return r.tick.checked; });
        const good = ticked.filter(function (r) { return r.state === "ok"; });
        if (!good.length) {
          say(ticked.length ? "No reachable cameras selected. Test login first; a failed login cannot be added." : "Tick at least one device first.");
          return;
        }
        // Same name rules as the camera list, checked together with the other new names.
        let bad = false;
        const used = taken.slice();
        good.forEach(function (r) {
          const n = r.name.value.trim();
          const problem = M.nameProblem(n, used);
          r.nameMsg.hidden = !problem;
          r.nameMsg.textContent =
            problem === "empty" ? "Enter a camera name." : problem === "format" ? M.nameFormatMsg : problem === "duplicate" ? "A camera named " + n + " is already used on this site." : "";
          if (problem) bad = true;
          else used.push(n);
        });
        if (bad) {
          say("Fix the camera names marked below.");
          return;
        }
        good.forEach(function (r) {
          site.cameras.push({ name: r.name.value.trim(), zones: [], snapshot_incident_id: null });
        });
        onAdded(good.length);
      });

      panel.appendChild(el("p", { class: "mock-note", text: "No network scan runs: the devices below are examples." }));
      panel.appendChild(el("p", { class: "mock-status", role: "status", "aria-live": "polite", text: "Found " + M.plural(DEVICES.length, "device") }));
      panel.appendChild(el("div", { class: "table-scroll find-scroll" }, [table]));
      panel.appendChild(
        el("p", { class: "muted small", text: "Some cameras do not answer a scan (older models, or the standard switched off). Add those by hand in the camera list." })
      );
      panel.appendChild(
        el("div", { class: "grid-2" }, [
          field(userIn.id, "Camera login user", userIn),
          field(passIn.id, "Camera login password", passIn),
        ])
      );
      panel.appendChild(msg);
      const close = el("button", { type: "button", class: "btn btn-ghost", text: "Close" });
      close.addEventListener("click", function () { closeBtn.click(); });
      panel.appendChild(el("div", { class: "mock-actions" }, [testBtn, addBtn, close]));
      const first = rows[0] && rows[0].tick;
      if (first) first.focus();
    }
  };
})();

// Next-phase mockup: Users tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, seedNote, ticked, ROLES } = M;
  const registerTab = M.registerTab;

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
})();

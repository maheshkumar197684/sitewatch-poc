// Next-phase mockup: Users tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, seedNote, seedSites, ticked, ROLES, adminOnly, confirmDelete, editRow } = M;
  const registerTab = M.registerTab;

  registerTab("Users", function (panel, st) {
    const body = el("tbody");
    const live = el("p", { class: "mock-status", role: "status", "aria-live": "polite", tabindex: "-1" });
    function siteChoices(current) {
      const names = ["All sites"].concat(seedSites(st).map(function (s) { return s.name; }));
      current.forEach(function (n) {
        if (names.indexOf(n) === -1) names.push(n);
      });
      return names;
    }
    function focusEdit(name) {
      body.querySelectorAll("button[data-user]").forEach(function (b) {
        if (b.dataset.user === name) b.focus();
      });
    }
    function fillRows() {
      st.usersStale = false;
      body.replaceChildren();
      st.users.forEach(function (u) {
        const msg = el("span", { class: "mock-status", role: "status", "aria-live": "polite" });
        const reset = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Reset password" });
        reset.setAttribute("aria-label", "Reset password for " + u.name);
        reset.addEventListener("click", function () {
          msg.textContent = "Temporary password sent (mockup)";
        });
        const edit = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Edit", "aria-label": "Edit " + u.name }));
        const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + u.name }));
        const actions = el("td", null, [edit, del, reset, msg]);
        const row = el("tr", null, [
          el("th", { scope: "row", text: u.name }),
          el("td", { text: u.email }),
          el("td", { text: u.role }),
          el("td", { text: u.sites.join(", ") }),
          actions,
        ]);
        edit.addEventListener("click", function () {
          const editor = editRow({
            title: u.name,
            values: u,
            fields: [
              { key: "name", label: "Name", required: true },
              { key: "email", label: "Email", type: "email", required: true },
              { key: "role", label: "Role", type: "select", options: ROLES },
              { key: "sites", label: "Sites", type: "checks", options: siteChoices(u.sites) },
            ],
            onSave: function (v) {
              const old = u.name;
              u.name = v.name;
              u.email = v.email;
              u.role = v.role;
              u.sites = v.sites.length ? v.sites : ["No sites yet"];
              if (old !== u.name) {
                st.routes.forEach(function (r) {
                  r.people = r.people.map(function (n) { return n === old ? u.name : n; });
                });
              }
              fillRows();
              live.textContent = "Saved " + u.name + " (mockup)";
              focusEdit(u.name);
            },
            onCancel: function () {
              fillRows();
              focusEdit(u.name);
            },
          });
          row.replaceWith(editor);
          editor.querySelector("input").focus();
        });
        del.addEventListener("click", function () {
          confirmDelete(actions, u.name, function () {
            st.users.splice(st.users.indexOf(u), 1);
            st.routes.forEach(function (r) {
              r.people = r.people.filter(function (n) { return n !== u.name; });
            });
            fillRows();
            live.textContent = "Deleted " + u.name + " and removed them from alert routes (mockup)";
            live.focus();
          });
        });
        edit.dataset.user = u.name;
        body.appendChild(row);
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
      const siteNames = seedSites(st).map(function (s) { return s.name; });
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
    panel.appendChild(el("section", { class: "card" }, [el("h2", { text: "Users" }), live, el("div", { class: "table-scroll" }, [table])]));
    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Add user" }),
      el("p", { class: "muted small", text: "Mockup: the password is not stored or sent anywhere." }),
      form,
    ]));
    fillSeed();
    // Sites may have been added, renamed or deleted since this tab was last shown.
    panel.addEventListener("mockshow", function () {
      fillSeed();
      if (st.usersStale) fillRows();
    });
    return fillSeed;
  });
})();

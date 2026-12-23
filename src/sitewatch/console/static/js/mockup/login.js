// Next-phase mockup: Login tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field } = M;
  const registerTab = M.registerTab;

  registerTab("Login", function (panel, st) {
    const status = el("p", { class: "mock-status", role: "status", "aria-live": "polite" });
    const form = el("form", { class: "mock-form", autocomplete: "off" }, [
      field("mock-login-user", "Username", el("input", { id: "mock-login-user", type: "text", autocomplete: "off" })),
      field("mock-login-pass", "Password", el("input", { id: "mock-login-pass", type: "password", autocomplete: "off" })),
      field("mock-login-code", "2-step code (optional)", el("input", { id: "mock-login-code", type: "text", inputmode: "numeric", autocomplete: "off" })),
      el("div", { class: "mock-actions" }, [
        el("button", { type: "submit", class: "btn btn-primary", text: "Sign in" }),
        el("button", { type: "button", class: "btn btn-ghost", id: "mock-forgot", text: "Forgot password" }),
      ]),
    ]);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      status.textContent = "Signed in as " + st.role;
    });
    form.querySelector("#mock-forgot").addEventListener("click", function () {
      status.textContent = "Reset link sent";
    });
    panel.appendChild(
      el("section", { class: "card mock-card-narrow" }, [
        el("h2", { text: "Sign in" }),
        el("p", { class: "muted small", text: "Any username and password works in this preview." }),
        form,
        status,
      ])
    );
  });
})();

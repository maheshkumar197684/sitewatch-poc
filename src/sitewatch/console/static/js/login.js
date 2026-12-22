// Progressive enhancement for the sign-in form: show errors in place instead of a JSON page.
// Without JavaScript the form still posts to /login natively.
"use strict";

document.addEventListener("DOMContentLoaded", function () {
  const form = document.getElementById("login-form");
  const error = document.getElementById("login-error");
  if (!form || !error) return;

  function show(message) {
    error.textContent = message;
    error.hidden = false;
  }

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    const button = form.querySelector("button[type=submit]");
    const user = form.elements.namedItem("user").value;
    const password = form.elements.namedItem("password").value;
    if (!user || !password) {
      show("Enter your user name and password.");
      return;
    }
    error.hidden = true;
    button.disabled = true;
    try {
      const res = await fetch("/login", {
        method: "POST",
        body: new URLSearchParams({ user: user, password: password }),
        redirect: "manual",
        credentials: "same-origin",
      });
      // Success is a 303 to "/", which fetch reports as an opaque redirect.
      if (res.type === "opaqueredirect" || res.ok) {
        window.location.assign("/");
        return;
      }
      if (res.status === 401) show("Wrong user name or password.");
      else if (res.status === 429) show("Too many failed attempts. Wait a minute and try again.");
      else show("Sign-in failed (HTTP " + res.status + "). Try again.");
    } catch (e) {
      show("Cannot reach the console. Check the connection and try again.");
    } finally {
      button.disabled = false;
    }
  });
});

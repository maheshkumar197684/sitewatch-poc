// Shared page behaviour. No inline scripts are allowed (CSP default-src 'self').
"use strict";

(function () {
  // Replace a broken image (e.g. a snapshot that failed to decode) with a text placeholder.
  function fallback(img) {
    if (!img.dataset || !img.dataset.fallback || img.dataset.failed) return;
    img.dataset.failed = "1";
    const box = document.createElement("span");
    box.className = "thumb-empty";
    box.textContent = img.dataset.fallback;
    img.replaceWith(box);
  }

  document.addEventListener(
    "error",
    function (ev) {
      const t = ev.target;
      if (t instanceof HTMLImageElement) fallback(t);
    },
    true
  );

  // Look switch in the side menu: a two-state button, label names the look in use.
  var LOOK_NAMES = { navy: "Navy frame", "control-room": "Control room" };

  function wireLookSwitch() {
    const btn = document.getElementById("look-switch");
    const look = window.Wardline && window.Wardline.look;
    if (!btn || !look) return;
    const label = document.getElementById("look-switch-value");
    function paint(v) {
      btn.setAttribute("aria-pressed", v === "control-room" ? "true" : "false");
      if (label) label.textContent = LOOK_NAMES[v];
    }
    paint(look.get());
    look.onChange(paint);
    btn.addEventListener("click", function () {
      look.set(look.get() === "control-room" ? "navy" : "control-room");
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("img[data-fallback]").forEach(function (img) {
      if (img.complete && img.naturalWidth === 0) fallback(img);
    });
    wireLookSwitch();
  });
})();

// Next-phase mockup: makes the site-setup screen clickable. Nothing is sent anywhere.
"use strict";

document.addEventListener("DOMContentLoaded", function () {
  const form = document.getElementById("setup-form");
  if (!form) return;
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
  });

  function showRules() {
    const checked = form.querySelector("input[name=site_type]:checked");
    const type = checked ? checked.value : "warehouse";
    document.querySelectorAll("ul.rules").forEach(function (ul) {
      ul.hidden = ul.dataset.type !== type;
    });
  }
  form.querySelectorAll("input[name=site_type]").forEach(function (r) {
    r.addEventListener("change", showRules);
  });
  showRules();

  const LEVELS = {
    1: "Fewest alerts: person score ≥ 0.85, present ≥ 10 s",
    2: "Calm: person score ≥ 0.80, present ≥ 8 s",
    3: "Balanced: person score ≥ 0.75, present ≥ 5 s",
    4: "Watchful: person score ≥ 0.65, present ≥ 3 s",
    5: "Catch most: person score ≥ 0.55, present ≥ 2 s",
  };
  const slider = document.getElementById("np-sensitivity");
  const out = document.getElementById("np-sensitivity-out");
  if (slider && out) {
    const update = function () {
      out.textContent = LEVELS[slider.value] || "";
    };
    slider.addEventListener("input", update);
    update();
  }
});

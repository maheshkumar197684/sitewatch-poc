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

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("img[data-fallback]").forEach(function (img) {
      if (img.complete && img.naturalWidth === 0) fallback(img);
    });
  });
})();

// Next-phase mockup: Zones tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, svgEl, seedSites, selectOf, waiting, siteOptions, FRAME_W, FRAME_H } = M;
  const registerTab = M.registerTab;

  registerTab("Zones", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    const siteSel = selectOf("mock-zone-site", siteOptions(sites));
    const camSel = selectOf("mock-zone-camera", []);
    const nameIn = el("input", { id: "mock-zone-name", type: "text", autocomplete: "off" });
    const frame = el("div", { class: "zone-frame", "data-testid": "zone-frame" });
    const svg = svgEl("svg", { class: "zone-overlay", viewBox: "0 0 " + FRAME_W + " " + FRAME_H, preserveAspectRatio: "none", "aria-label": "Zone drawing area" });
    const status = el("p", { class: "mock-status", role: "status", "aria-live": "polite" });
    const savedList = el("ul", { class: "zone-list", "data-testid": "zone-list" });
    const existing = el("p", { class: "muted small" });
    const count = el("p", { class: "muted small" });

    function site() {
      return sites[Number(siteSel.value)];
    }
    function camera() {
      return site().cameras.filter(function (c) {
        return c.name === camSel.value;
      })[0];
    }
    function bucket() {
      const key = site().site_id + "/" + camSel.value;
      if (!st.drawings[key]) st.drawings[key] = { saved: [], draft: [] };
      return st.drawings[key];
    }
    function pts(list) {
      return list
        .map(function (p) {
          return (p[0] * FRAME_W).toFixed(1) + "," + (p[1] * FRAME_H).toFixed(1);
        })
        .join(" ");
    }

    function drawFrame() {
      frame.replaceChildren();
      const cam = camera();
      const base = el("div", { class: "zone-base" });
      if (cam && cam.snapshot_incident_id) {
        const img = el("img", {
          class: "zone-img",
          alt: "Latest snapshot from " + cam.name,
          src: "/api/v1/incidents/" + encodeURIComponent(cam.snapshot_incident_id) + "/snapshot",
        });
        img.addEventListener("error", function () {
          img.replaceWith(el("span", { class: "zone-placeholder", text: "No snapshot yet — placeholder" }));
        });
        base.appendChild(img);
      } else {
        base.appendChild(el("span", { class: "zone-placeholder", text: "No snapshot yet — placeholder" }));
      }
      frame.appendChild(base);
      frame.appendChild(svg);
    }

    function drawShapes() {
      svg.replaceChildren();
      const b = bucket();
      b.saved.forEach(function (z) {
        svg.appendChild(svgEl("polygon", { class: "zone-shape", points: pts(z.points) }));
      });
      if (b.draft.length) {
        svg.appendChild(svgEl("polyline", { class: "zone-draft", points: pts(b.draft) }));
        b.draft.forEach(function (p) {
          svg.appendChild(svgEl("circle", { class: "zone-dot", cx: p[0] * FRAME_W, cy: p[1] * FRAME_H, r: 7 }));
        });
      }
      savedList.replaceChildren();
      b.saved.forEach(function (z) {
        savedList.appendChild(el("li", { text: z.name + " (" + z.points.length + " points)" }));
      });
      count.textContent = b.draft.length
        ? b.draft.length + (b.draft.length === 1 ? " point" : " points") + " placed"
        : "Click the frame to place points.";
    }

    function fillCameras() {
      camSel.replaceChildren();
      site().cameras.forEach(function (c) {
        camSel.appendChild(el("option", { value: c.name, text: c.name }));
      });
    }
    function showCamera() {
      const cam = camera();
      existing.textContent = cam
        ? "Zones in the current configuration: " + (cam.zones.length ? cam.zones.join(", ") : "none")
        : "This site has no cameras.";
      status.textContent = "";
      drawFrame();
      drawShapes();
    }

    siteSel.addEventListener("change", function () {
      fillCameras();
      showCamera();
    });
    camSel.addEventListener("change", showCamera);
    svg.addEventListener("click", function (ev) {
      if (!camera()) return;
      const r = svg.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const x = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
      const y = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
      bucket().draft.push([Number(x.toFixed(3)), Number(y.toFixed(3))]);
      status.textContent = "";
      drawShapes();
    });
    const undo = el("button", { type: "button", class: "btn btn-ghost", text: "Undo point" });
    undo.addEventListener("click", function () {
      bucket().draft.pop();
      drawShapes();
    });
    const clear = el("button", { type: "button", class: "btn btn-ghost", text: "Clear points" });
    clear.addEventListener("click", function () {
      bucket().draft.length = 0;
      drawShapes();
    });
    const save = el("button", { type: "button", class: "btn btn-primary", text: "Save zone (mockup)" });
    save.addEventListener("click", function () {
      const b = bucket();
      if (b.draft.length < 3) {
        status.textContent = "Place at least 3 points to close a zone.";
        return;
      }
      b.saved.push({ name: nameIn.value.trim() || "zone " + (b.saved.length + 1), points: b.draft.slice() });
      b.draft.length = 0;
      nameIn.value = "";
      drawShapes();
      status.textContent = "Zone kept on this page only (mockup)";
    });

    fillCameras();
    panel.appendChild(el("section", { class: "card" }, [
      el("h2", { text: "Draw a zone" }),
      el("p", { class: "muted small", text: "Mockup: zones are kept on this page only. Points are stored as fractions of the frame (0 to 1)." }),
      el("div", { class: "grid-2" }, [field("mock-zone-site", "Site", siteSel), field("mock-zone-camera", "Camera", camSel)]),
      existing,
      frame,
      count,
      el("div", { class: "mock-form" }, [
        field("mock-zone-name", "Zone name", nameIn),
        el("div", { class: "mock-actions" }, [undo, clear, save]),
        status,
      ]),
    ]));
    panel.appendChild(el("section", { class: "card" }, [el("h2", { text: "Zones drawn here" }), savedList]));
    showCamera();
  }, { usesSeed: true });
})();

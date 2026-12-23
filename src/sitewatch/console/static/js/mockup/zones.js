// Next-phase mockup: Zones tab. Nothing is saved; see next_phase.js for the shell.
"use strict";

(function () {
  const M = window.SiteWatchMockup;
  const { el, field, svgEl, seedSites, selectOf, waiting, siteOptions, FRAME_W, FRAME_H, adminOnly, confirmDelete, invalidate } = M;
  const registerTab = M.registerTab;

  registerTab("Zones", function (panel, st) {
    if (!waiting(panel, st)) return;
    const sites = seedSites(st);
    const siteSel = selectOf("mock-zone-site", siteOptions(sites));
    const camSel = selectOf("mock-zone-camera", []);
    const nameIn = el("input", { id: "mock-zone-name", type: "text", autocomplete: "off" });
    const frame = el("div", { class: "zone-frame", "data-testid": "zone-frame" });
    const svg = svgEl("svg", { class: "zone-overlay", viewBox: "0 0 " + FRAME_W + " " + FRAME_H, preserveAspectRatio: "none", "aria-label": "Zone drawing area" });
    const status = el("p", { class: "mock-status", role: "status", "aria-live": "polite", tabindex: "-1" });
    const savedList = el("ul", { class: "zone-list", "data-testid": "zone-list" });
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
      if (!st.drawings[key]) st.drawings[key] = { saved: [], draft: [], redraw: null };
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
      fillList();
      const placed = b.draft.length
        ? b.draft.length + (b.draft.length === 1 ? " point" : " points") + " placed"
        : "Click the frame to place points.";
      count.textContent = b.redraw ? "Redrawing " + b.redraw + ". " + placed : placed;
    }

    function shapeOf(name) {
      return bucket().saved.filter(function (z) {
        return z.name === name;
      })[0];
    }
    // Rules at this site that name the zone, unless another camera keeps a zone of that name.
    function rulesUsing(name) {
      const cam = camera();
      const keptElsewhere = site().cameras.some(function (c) {
        return c !== cam && c.zones.indexOf(name) !== -1;
      });
      if (keptElsewhere) return [];
      return site().rules.filter(function (r) {
        return (r.zones || []).indexOf(name) !== -1;
      });
    }
    function changed() {
      invalidate("Rules", "Sites");
    }

    function fillList() {
      savedList.replaceChildren();
      const cam = camera();
      if (!cam) return;
      cam.zones.slice().forEach(function (name) {
        const shape = shapeOf(name);
        const detail = shape ? shape.points.length + " points" : "existing configuration";
        const label = el("span", { class: "zone-name", text: name + " (" + detail + ")" });
        const rename = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Rename", "aria-label": "Rename " + name }));
        const redraw = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Redraw", "aria-label": "Redraw " + name }));
        const del = adminOnly(el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Delete", "aria-label": "Delete " + name }));
        const actions = el("span", { class: "zone-actions" }, [rename, redraw, del]);
        const item = el("li", null, [label, actions]);
        rename.addEventListener("click", function () {
          const input = el("input", { type: "text", "aria-label": "New name for " + name, autocomplete: "off", value: name });
          const save = el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Save", "aria-label": "Save name for " + name });
          const cancel = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Cancel", "aria-label": "Cancel rename of " + name });
          const editor = adminOnly(el("span", { class: "zone-actions" }, [input, save, cancel]));
          function back() {
            fillList();
            focusButton(name, "Rename");
          }
          save.addEventListener("click", function () {
            const next = input.value.trim();
            if (!next) {
              status.textContent = "A zone needs a name.";
              return;
            }
            if (next !== name && cam.zones.indexOf(next) !== -1) {
              status.textContent = "A zone called " + next + " already exists on this camera.";
              return;
            }
            if (next !== name) {
              const used = rulesUsing(name);
              cam.zones[cam.zones.indexOf(name)] = next;
              const sh = shapeOf(name);
              if (sh) sh.name = next;
              if (bucket().redraw === name) bucket().redraw = next;
              used.forEach(function (r) {
                r.zones = r.zones.map(function (z) { return z === name ? next : z; });
              });
              changed();
            }
            status.textContent = "Renamed " + name + " to " + next + " (mockup)";
            drawShapes();
            focusButton(next, "Rename");
          });
          cancel.addEventListener("click", back);
          editor.addEventListener("keydown", function (ev) {
            if (ev.key === "Escape") {
              ev.preventDefault();
              back();
            }
          });
          actions.replaceWith(editor);
          input.focus();
          input.select();
        });
        redraw.addEventListener("click", function () {
          const b = bucket();
          b.redraw = name;
          b.draft.length = 0;
          status.textContent = "Redrawing " + name + ": place at least 3 points, then Save zone.";
          drawShapes();
          status.focus();
        });
        del.addEventListener("click", function () {
          const used = rulesUsing(name);
          const warning = used.length
            ? "Rules using this zone: " + used.map(function (r) { return r.id; }).join(", ") +
              ". They lose this zone (a rule with no zone left applies to any zone)."
            : "No rules use this zone.";
          confirmDelete(item, name, function () {
            cam.zones.splice(cam.zones.indexOf(name), 1);
            const b = bucket();
            b.saved = b.saved.filter(function (z) { return z.name !== name; });
            if (b.redraw === name) b.redraw = null;
            used.forEach(function (r) {
              r.zones = r.zones.filter(function (z) { return z !== name; });
            });
            changed();
            status.textContent = "Deleted " + name + " (mockup)";
            drawShapes();
            status.focus();
          }, warning);
        });
        savedList.appendChild(item);
      });
      if (!cam.zones.length) savedList.appendChild(el("li", { class: "muted", text: "This camera has no zones." }));
    }
    function focusButton(name, label) {
      savedList.querySelectorAll("button").forEach(function (b) {
        if (b.getAttribute("aria-label") === label + " " + name) b.focus();
      });
    }

    function fillCameras() {
      camSel.replaceChildren();
      site().cameras.forEach(function (c) {
        camSel.appendChild(el("option", { value: c.name, text: c.name }));
      });
    }
    function showCamera() {
      status.textContent = camera() ? "" : "This site has no cameras.";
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
      bucket().redraw = null;
      drawShapes();
    });
    const save = adminOnly(el("button", { type: "button", class: "btn btn-primary", text: "Save zone (mockup)" }));
    save.addEventListener("click", function () {
      const b = bucket();
      if (b.draft.length < 3) {
        status.textContent = "Place at least 3 points to close a zone.";
        return;
      }
      const cam = camera();
      if (b.redraw) {
        const target = shapeOf(b.redraw);
        if (target) target.points = b.draft.slice();
        else b.saved.push({ name: b.redraw, points: b.draft.slice() });
        status.textContent = "Redrew " + b.redraw + ", kept on this page only (mockup)";
        b.redraw = null;
      } else {
        const name = nameIn.value.trim() || "zone " + (cam.zones.length + 1);
        if (cam.zones.indexOf(name) !== -1) {
          status.textContent = "A zone called " + name + " already exists on this camera.";
          return;
        }
        b.saved.push({ name: name, points: b.draft.slice() });
        cam.zones.push(name);
        nameIn.value = "";
        status.textContent = "Zone kept on this page only (mockup)";
      }
      b.draft.length = 0;
      drawShapes();
      changed();
    });

    fillCameras();
    // Picture on the left, everything you do with it on the right.
    panel.appendChild(el("section", { class: "card zone-card" }, [
      el("h2", { text: "Draw a zone" }),
      el("p", { class: "muted small", text: "Mockup: zones are kept on this page only. Admins can rename, redraw or delete any zone. Points are stored as fractions of the frame (0 to 1)." }),
      el("div", { class: "mock-row" }, [field("mock-zone-site", "Site", siteSel), field("mock-zone-camera", "Camera", camSel)]),
      el("div", { class: "zone-work" }, [
        el("div", { class: "zone-stage" }, [frame, count]),
        el("div", { class: "zone-tools" }, [
          el("div", { class: "mock-form" }, [
            field("mock-zone-name", "Zone name", nameIn),
            el("div", { class: "mock-actions" }, [undo, clear, save]),
            status,
          ]),
          el("h3", { class: "mock-subhead", text: "Zones on this camera" }),
          savedList,
        ]),
      ]),
    ]));
    showCamera();
  }, { usesSeed: true });
})();

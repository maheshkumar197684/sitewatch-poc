// Shared page behaviour. No inline scripts are allowed (CSP default-src 'self').
"use strict";

(function () {
  var W = (window.Wardline = window.Wardline || {});

  // US display format for every time and date the console shows (twin of timefmt.py):
  // "11:02 PM CST", with seconds "11:02:05 PM CST", dates "12/23/2026". Converted to the
  // site's zone; no zone or an unknown one shows UTC labelled "UTC". Display only.
  var fmtCache = {};
  function formatter(tz, seconds) {
    var key = tz + "|" + (seconds ? "s" : "m");
    if (!Object.prototype.hasOwnProperty.call(fmtCache, key)) {
      var f = null;
      try {
        f = new Intl.DateTimeFormat("en-US", {
          timeZone: tz,
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
          hour: "numeric",
          minute: "2-digit",
          second: seconds ? "2-digit" : undefined,
          hourCycle: "h12",
          timeZoneName: "short",
        });
      } catch (e) {
        f = null; // unknown zone name
      }
      fmtCache[key] = f;
    }
    return fmtCache[key];
  }

  function parts(iso, tz, seconds) {
    if (!iso) return null;
    var d = new Date(iso);
    if (isNaN(d.getTime())) return null;
    var f = formatter(tz || "UTC", !!seconds) || formatter("UTC", !!seconds);
    var p = {};
    f.formatToParts(d).forEach(function (x) {
      p[x.type] = x.value;
    });
    var clock = p.hour + ":" + p.minute + (seconds ? ":" + p.second : "");
    return {
      time: clock + " " + String(p.dayPeriod || "").toUpperCase(),
      zone: p.timeZoneName || "UTC",
      date: p.month + "/" + p.day + "/" + p.year,
    };
  }

  W.time = {
    // {time: "11:02 PM", zone: "CST", date: "12/23/2026"} or null for a missing/bad value
    parts: parts,
    format: function (iso, tz, seconds) {
      var t = parts(iso, tz, seconds);
      return t ? t.time + " " + t.zone : "–";
    },
    date: function (iso, tz) {
      var t = parts(iso, tz, false);
      return t ? t.date : "–";
    },
    // A wall-clock time of day with no date or zone ("18:00" from a schedule) as "6:00 PM".
    clock: function (hhmm) {
      var m = /^([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$/.exec(String(hhmm || ""));
      if (!m) return "–";
      var h = Number(m[1]);
      return (h % 12 || 12) + ":" + m[2] + " " + (h < 12 ? "AM" : "PM");
    },
  };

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

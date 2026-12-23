// Console look (Navy frame or Control room), applied before the stylesheet paints.
// Loaded in <head> without defer on every page, ahead of app.css, so a wall screen set to
// Control room never flashes the light look. External file: CSP allows no inline script.
"use strict";

(function () {
  var KEY = "wardline.look";
  var LOOKS = ["navy", "control-room"];
  var root = document.documentElement;
  var current = "navy";

  function valid(v) {
    return LOOKS.indexOf(v) !== -1 ? v : "navy";
  }

  function apply(v) {
    current = valid(v);
    if (current === "navy") root.removeAttribute("data-look");
    else root.setAttribute("data-look", current);
  }

  function read() {
    try {
      return window.localStorage.getItem(KEY);
    } catch (e) {
      return null; // storage blocked (private mode, policy): Navy frame for this page view
    }
  }

  function store(v) {
    try {
      window.localStorage.setItem(KEY, v);
    } catch (e) {
      /* storage blocked: the look still changes for this page view */
    }
  }

  var listeners = [];
  var W = (window.Wardline = window.Wardline || {});
  W.look = {
    get: function () {
      return current;
    },
    set: function (v) {
      apply(v);
      store(current);
      listeners.forEach(function (fn) {
        fn(current);
      });
    },
    onChange: function (fn) {
      listeners.push(fn);
    },
  };

  apply(read());
})();

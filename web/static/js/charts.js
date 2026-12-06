/* AgentGate dashboards: the charts' hover/keyboard readout, and the setup checklist's refresh.
   Both only add to the page: every value the readout shows is in a table on the same page, and
   without JavaScript the checklist is current as of the page load.
   Text from uploads goes in with textContent only, never as HTML. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function chart(wrap) {
    var svg = wrap.querySelector("svg");
    var tip = wrap.querySelector(".chart-tip");
    var line = svg && svg.querySelector(".crosshair");
    if (!svg || !tip || !line) return;
    var points;
    try {
      points = JSON.parse(svg.getAttribute("data-points") || "[]");
    } catch (e) {
      return;
    }
    if (!points.length) return;
    var vb = svg.viewBox.baseVal;
    var current = -1;

    function show(i) {
      current = i;
      var p = points[i];
      line.setAttribute("x1", p.x);
      line.setAttribute("x2", p.x);
      line.setAttribute("visibility", "visible");
      tip.textContent = "";
      tip.appendChild(el("p", "tip-title", p.title));
      p.rows.forEach(function (r) {
        var row = el("p", "tip-row");
        if (r[2]) row.appendChild(el("span", "key " + (r[2].indexOf("k-") === 0 ? "key-line " : "key-dot ") + r[2]));
        row.appendChild(el("strong", "", r[1]));
        if (r[0]) row.appendChild(el("span", "tip-name", r[0]));
        tip.appendChild(row);
      });
      tip.hidden = false;
      var box = svg.getBoundingClientRect();
      var px = ((p.x - vb.x) / vb.width) * box.width;
      var left = px + 14;
      if (left + tip.offsetWidth > box.width) left = Math.max(0, px - 14 - tip.offsetWidth);
      tip.style.left = left + "px";
    }

    function hide() {
      current = -1;
      line.setAttribute("visibility", "hidden");
      tip.hidden = true;
    }

    function nearest(clientX) {
      var box = svg.getBoundingClientRect();
      var x = vb.x + ((clientX - box.left) / box.width) * vb.width;
      var best = 0;
      for (var i = 1; i < points.length; i++) {
        if (Math.abs(points[i].x - x) < Math.abs(points[best].x - x)) best = i;
      }
      return best;
    }

    svg.addEventListener("pointermove", function (e) { show(nearest(e.clientX)); });
    svg.addEventListener("pointerleave", function () { if (document.activeElement !== svg) hide(); });
    svg.addEventListener("focus", function () { show(current >= 0 ? current : points.length - 1); });
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", function (e) {
      var i = current < 0 ? points.length - 1 : current;
      if (e.key === "ArrowLeft") i = Math.max(0, i - 1);
      else if (e.key === "ArrowRight") i = Math.min(points.length - 1, i + 1);
      else if (e.key === "Home") i = 0;
      else if (e.key === "End") i = points.length - 1;
      else if (e.key === "Escape") { hide(); return; }
      else return;
      e.preventDefault();
      show(i);
    });
  }

  /* The setup checklist asks the server again every 10 s until every step is done, pausing
     while the tab is hidden, and stops at the first error (signed out, offline). */
  function checklist() {
    var box = document.getElementById("setup-live");
    if (!box || !window.fetch || !window.DOMParser) return;
    var url = box.getAttribute("data-poll");
    function complete() {
      var list = box.querySelector("#setup-steps");
      return !list || list.getAttribute("data-complete") === "true";
    }
    function tick() {
      if (complete()) return;
      if (document.hidden) { setTimeout(tick, 10000); return; }
      fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } })
        .then(function (r) {
          if (!r.ok) throw new Error(String(r.status));
          return r.text();
        })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var fresh = doc.getElementById("setup-steps");
          var old = box.querySelector("#setup-steps");
          if (!fresh) return;
          if (!old || old.outerHTML !== fresh.outerHTML) {
            box.textContent = "";
            Array.prototype.slice.call(doc.body.childNodes).forEach(function (n) {
              box.appendChild(document.adoptNode(n));
            });
          }
          setTimeout(tick, 10000);
        })
        .catch(function () {});
    }
    setTimeout(tick, 10000);
  }

  function start() {
    Array.prototype.slice.call(document.querySelectorAll("[data-chart]")).forEach(chart);
    checklist();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

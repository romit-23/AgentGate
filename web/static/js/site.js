/* AgentGate website: copy buttons. The homepage's only motion is CSS (the route drawing in
   site.css), so with JavaScript off the page is complete; the buttons stay hidden. */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("[data-copy]"), function (btn) {
    var target = document.querySelector(btn.getAttribute("data-copy"));
    if (!target || !navigator.clipboard) return;
    var label = btn.textContent;
    btn.hidden = false;
    btn.addEventListener("click", function () {
      var text = target.textContent.replace(/\s+$/, "");
      if (target.tagName === "PRE") text += "\n";
      navigator.clipboard.writeText(text).then(
        function () { btn.textContent = "Copied"; },
        function () { btn.textContent = "Press Ctrl+C"; }
      );
      setTimeout(function () { btn.textContent = label; }, 1800);
    });
  });
})();

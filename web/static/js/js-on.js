/* Runs before first paint (a tiny blocking script, since the CSP allows no inline script).
   Marks the page as animated unless the visitor asked for reduced motion. site.js adds
   .ready once the start states are set; if it never does (GSAP failed to load), .js is removed
   after 3 s so nothing stays hidden. */
(function () {
  var d = document.documentElement;
  try {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  } catch (e) { /* old browser: animate */ }
  d.classList.add("js");
  setTimeout(function () {
    if (!d.classList.contains("ready")) d.classList.remove("js");
  }, 3000);
})();

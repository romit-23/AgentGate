/* AgentGate website: copy buttons, and the homepage motion (GSAP 3 + ScrollTrigger).
   No build step. Every animated element's final state is its plain HTML/CSS state, so with
   JavaScript off, GSAP missing or reduced motion asked for, the page is complete and static. */
(function () {
  "use strict";
  var root = document.documentElement;

  function all(sel, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(sel));
  }
  function one(sel) {
    return document.querySelector(sel);
  }

  function copyButtons() {
    all("[data-copy]").forEach(function (btn) {
      var target = one(btn.getAttribute("data-copy"));
      if (!target || !navigator.clipboard) return;
      var label = btn.textContent;
      btn.hidden = false;
      btn.addEventListener("click", function () {
        var text = (target.getAttribute("data-full") || target.textContent).replace(/\s+$/, "");
        if (target.tagName === "PRE") text += "\n";
        navigator.clipboard.writeText(text).then(
          function () { btn.textContent = "Copied"; },
          function () { btn.textContent = "Press Ctrl+C"; }
        );
        setTimeout(function () { btn.textContent = label; }, 1800);
      });
    });
  }

  function motion() {
    var g = window.gsap;
    var ST = window.ScrollTrigger;
    if (!g || !ST || !root.classList.contains("js") || !one("[data-card]")) return;
    g.registerPlugin(ST);

    var css = getComputedStyle(root);
    function token(name) { return css.getPropertyValue(name).trim(); }
    var RED = token("--red"), GREEN = token("--green"), TXT = token("--text"),
      MUT = token("--muted"), LINE2 = token("--line-2"), RED_BG = token("--red-bg"),
      BLUE = token("--blue"), GLOW = token("--glow");
    var MINUS = "−";
    function fmt(v) {
      var r = Math.round(v * 100) / 100;
      return r === 0 ? "0.00" : (r < 0 ? MINUS : "+") + Math.abs(r).toFixed(2);
    }
    function counter(el, from, to, dur, f) {
      var o = { v: from };
      return g.to(o, { v: to, duration: dur, ease: "power2.out", onUpdate: function () { el.textContent = f(o.v); } });
    }
    function trigger(el, start) {
      return { trigger: el, start: start || "top 85%", once: true };
    }

    var mm = g.matchMedia();
    mm.add("(prefers-reduced-motion: no-preference)", function () {
      var val = one("[data-tsa-v]"), verdict = one("[data-tsa-verdict]"), row = one("[data-tsa]");
      var runs = all("[data-runs]"), cmd = one("[data-cmd]"), plN = one("[data-n-pl]");
      var texts = {
        val: val.textContent, verdict: verdict.textContent, cmd: cmd.textContent,
        pl: plN.textContent, runs: runs.map(function (r) { return r.textContent; })
      };
      cmd.setAttribute("data-full", texts.cmd);

      // 1. Hero entrance: the light rises, the headline lifts word by word.
      g.from("[data-intro='nav']", { y: -16, opacity: 0, duration: 0.8, ease: "power2.out" });
      g.timeline({ defaults: { ease: "power3.out" } })
        .from("[data-intro='light']", { opacity: 0, scale: 0.6, duration: 2.6, ease: "sine.out" }, 0)
        .from("[data-intro='grid']", { opacity: 0, duration: 1.8 }, 0)
        .from("[data-intro='word']", { yPercent: 115, duration: 1.05, stagger: 0.075 }, 0.1)
        .from("[data-intro='rise']", { y: 18, opacity: 0, duration: 0.9, stagger: 0.1 }, 0.5)
        .from("[data-intro='card']", { y: 36, opacity: 0, duration: 1.1 }, 0.4);

      // 2. The check card plays PR #7: both versions scored, the regressed metric counts down,
      //    BLOCKED lands with a red bloom (the one sharp beat on the page), then the fix.
      function reset() {
        g.set("[data-pill='run']", { opacity: 1, scale: 1 });
        g.set("[data-pill='block'], [data-pill='pass']", { opacity: 0, scale: 0.6 });
        g.set("[data-foot]", { opacity: 0 });
        g.set("[data-bar]", { scaleX: 0 });
        g.set("[data-mrow]", { opacity: 0, x: -8 });
        g.set(row, { backgroundColor: "rgba(0,0,0,0)" });
        g.set(val, { color: TXT });
        g.set(verdict, { color: MUT });
        val.textContent = "0.00";
        verdict.textContent = "…";
        runs.forEach(function (r) { r.textContent = "0 runs"; });
      }
      reset();
      var tl = g.timeline({ delay: 1.3 });
      tl.call(reset)
        .to("[data-bar]", { scaleX: 1, duration: 1.6, ease: "power1.inOut", stagger: 0.18 });
      runs.forEach(function (r, i) {
        tl.add(counter(r, 0, 150, 1.6, function (v) { return Math.round(v) + " runs"; }), i * 0.18 + 0.01);
      });
      tl.to("[data-mrow]", { opacity: 1, x: 0, duration: 0.45, stagger: 0.14, ease: "power2.out" }, "-=0.2")
        .add(counter(val, 0, -0.19, 1, fmt), "-=0.15")
        .addLabel("drop")
        .to("[data-pill='run']", { opacity: 0, scale: 0.8, duration: 0.15 }, "drop")
        .to("[data-pill='block']", { opacity: 1, scale: 1, duration: 0.55, ease: "back.out(3.2)" }, "drop")
        .fromTo("[data-bloom]", { opacity: 1, scale: 0.3 }, { opacity: 0, scale: 2.4, duration: 1, ease: "power2.out" }, "drop")
        .to(row, { backgroundColor: RED_BG, duration: 0.25 }, "drop")
        .to([val, verdict], { color: RED, duration: 0.25 }, "drop")
        .call(function () { verdict.textContent = "block"; }, null, "drop")
        .to("[data-foot='1']", { opacity: 1, duration: 0.5 }, "drop+=0.25")
        .addLabel("fix", "+=2.4")
        .to("[data-foot='1']", { opacity: 0, duration: 0.3 }, "fix")
        .to("[data-pill='block']", { opacity: 0, scale: 0.85, duration: 0.3 }, "fix")
        .add(counter(val, -0.19, -0.01, 0.9, fmt), "fix+=0.1")
        .to(row, { backgroundColor: "rgba(0,0,0,0)", duration: 0.7 }, "fix+=0.1")
        .to(val, { color: TXT, duration: 0.7 }, "fix+=0.1")
        .call(function () { verdict.textContent = "pass"; }, null, "fix+=0.55")
        .to(verdict, { color: GREEN, duration: 0.3 }, "fix+=0.55")
        .to("[data-pill='pass']", { opacity: 1, scale: 1, duration: 0.55, ease: "back.out(2.4)" }, "fix+=0.65")
        .to("[data-foot='2']", { opacity: 1, duration: 0.5 }, "fix+=0.8");
      var replay = one("[data-replay]");
      function onReplay() { tl.restart(); }
      replay.hidden = false;
      replay.addEventListener("click", onReplay);

      // 3. Scroll reveals.
      all("[data-rise]").forEach(function (el) {
        g.from(el, { y: 30, opacity: 0, duration: 1.1, ease: "power3.out", scrollTrigger: trigger(el, "top 88%") });
      });

      var video = one("[data-video]");
      g.fromTo(video, { scale: 0.9, opacity: 0.4 }, {
        scale: 1, opacity: 1, ease: "none",
        scrollTrigger: { trigger: video, start: "top 98%", end: "top 35%", scrub: 0.8 }
      });

      // 4. The steps: a line draws through them as the page scrolls.
      var steps = all("[data-step]");
      var st = g.timeline({ scrollTrigger: { trigger: one("[data-steps]"), start: "top 78%", end: "bottom 60%", scrub: 0.7 } });
      st.fromTo("[data-line]", { scaleX: 0 }, { scaleX: 1, ease: "none", duration: 1 }, 0);
      steps.forEach(function (s, i) {
        // Only position and the node change: the text stays readable at every scroll point.
        st.fromTo(s, { y: 14 }, { y: 0, duration: 0.3 }, i * 0.45);
        st.fromTo(s.querySelector("[data-node]"),
          { borderColor: LINE2, color: MUT, boxShadow: "0 0 0 0 rgba(0,0,0,0)" },
          { borderColor: BLUE, color: TXT, boxShadow: "0 0 28px 2px " + GLOW, duration: 0.2 }, i * 0.45);
      });

      // 5. PR #7: the intervals draw in grey; only the regressed row turns red.
      var hot = one("[data-hot]");
      var hotText = all("[data-hot-text]", hot), hotWh = hot.querySelector(".ci-wh"), hotDot = hot.querySelector(".ci-dot");
      g.set(hot, { backgroundColor: "rgba(0,0,0,0)" });
      g.set(hotText, { color: TXT });
      g.set(hotWh, { fill: MUT });
      g.set(hotDot, { fill: TXT });
      g.timeline({ scrollTrigger: trigger(one("[data-ci]"), "top 72%") })
        .from("[data-cirow]", { opacity: 0, y: 12, duration: 0.5, stagger: 0.1, ease: "power2.out" })
        .from(".ci-wh", { scaleX: 0, transformOrigin: "50% 50%", duration: 0.8, stagger: 0.1, ease: "power3.out" }, "-=0.25")
        .from(".ci-dot", { scale: 0, transformOrigin: "50% 50%", duration: 0.4, stagger: 0.1, ease: "back.out(3)" }, "-=0.7")
        .addLabel("pop", "+=0.35")
        .to(hot, { backgroundColor: RED_BG, duration: 0.35 }, "pop")
        .to(hotText, { color: RED, duration: 0.3 }, "pop")
        .to([hotWh, hotDot], { fill: RED, duration: 0.3 }, "pop")
        .to(hotDot, { scale: 1.5, duration: 0.22, yoyo: true, repeat: 1, ease: "power2.out" }, "pop");

      // 6. Proof: ten passing trials fill green, five planted breaks turn red one by one.
      g.set("[data-sq='aa']", { backgroundColor: "rgba(0,0,0,0)", borderColor: LINE2 });
      g.set("[data-sq='pl']", { backgroundColor: "rgba(0,0,0,0)", borderColor: LINE2 });
      plN.textContent = "0";
      g.timeline({ scrollTrigger: trigger(one("[data-proof]"), "top 62%") })
        .to("[data-sq='aa']", { backgroundColor: GREEN, borderColor: GREEN, duration: 0.2, stagger: 0.11 }, 0.2)
        .to("[data-sq='pl']", { backgroundColor: RED, borderColor: RED, duration: 0.3, stagger: 0.22, ease: "back.out(3)" }, 0.35)
        .add(counter(plN, 0, 5, 1.1, function (v) { return String(Math.round(v)); }), 0.35)
        .from("[data-cost]", { scaleX: 0, duration: 1.2, ease: "power3.out" }, 0.5);

      // 7. The terminal types the demo command, then the five verdicts print.
      cmd.textContent = "";
      g.set("[data-out]", { opacity: 0, y: 6 });
      var typed = { n: 0 };
      g.timeline({ scrollTrigger: trigger(one("[data-term]"), "top 75%") })
        .to(typed, { n: texts.cmd.length, duration: 1.3, ease: "none", onUpdate: function () { cmd.textContent = texts.cmd.slice(0, Math.round(typed.n)); } })
        .to("[data-out]", { opacity: 1, y: 0, duration: 0.3, stagger: 0.2, ease: "power2.out" }, "+=0.35");

      g.from("[data-yl]", { opacity: 0, x: -8, duration: 0.4, stagger: 0.035, ease: "power2.out", scrollTrigger: trigger(one("[data-yl]"), "top 82%") });

      g.fromTo("[data-final-light]", { opacity: 0, scale: 0.7, y: 80 }, {
        opacity: 1, scale: 1, y: 0, ease: "none",
        scrollTrigger: { trigger: one("[data-final]"), start: "top 90%", end: "center 50%", scrub: 1 }
      });

      if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { ST.refresh(); });

      return function () {
        val.textContent = texts.val; verdict.textContent = texts.verdict; cmd.textContent = texts.cmd;
        plN.textContent = texts.pl;
        runs.forEach(function (r, i) { r.textContent = texts.runs[i]; });
        replay.hidden = true;
        replay.removeEventListener("click", onReplay);
      };
    });
  }

  copyButtons();
  try {
    motion();
  } finally {
    root.classList.add("ready");
  }
})();

/* ReelForge HTML render engine.
 *
 * Python sends a "composition" (scenes, timings, visuals, captions, style pack, motion plan)
 * to prepare() and build(). Every animation is placed on ONE paused GSAP timeline at an
 * absolute time. Python then calls seek(t) for each frame and screenshots the page, so the
 * output is frame-exact and the same input always gives the same video.
 */
"use strict";
const W0 = 1080, H0 = 1920;
let TL = null, COMP = null;
const UPDATERS = [];   // per-frame work outside GSAP (captions, progress, video frames, Lottie)

// Deterministic "randomness": plugins such as ScrambleText call Math.random while animating.
(function () {
  let s = 0x2f6e2b1;
  Math.random = function () { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
})();

/* ---------------- helpers ---------------- */
function el(tag, cls, parent, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (parent) parent.appendChild(n);
  return n;
}
function svg(tag, attrs, parent) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const k in attrs || {}) n.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(n);
  return n;
}
function rng(seed) {             // small deterministic random generator
  let s = (seed >>> 0) || 1;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296);
}
const HAS_INDIC = t => /[\u0900-\u097F]/.test(String(t || ""));
// Words whose small letters carry meaning: "TVs", "GPUs", "LLMs" (plural acronyms) and
// "iPhone", "macOS", "eBay". Uppercase packs turned "TVs" into "TVS" (a brand) in run 16.
const KEEP_CASE = w => { const c = w.replace(/[^A-Za-z0-9]/g, ""); return /^[A-Z0-9]{2,}s$/.test(c) || /^[a-z]+[A-Z]/.test(c); };
function words(parent, text) {   // one span per word so titles can animate word by word
  return String(text || "").split(/\s+/).filter(Boolean)
    .map(w => el("span", KEEP_CASE(w) ? "w keep" : "w", parent, w));
}
function chars(wordSpans) {      // split words into letters (not for Hindi: matras must stay joined)
  const out = [];
  wordSpans.forEach(w => {
    const t = w.textContent; w.textContent = "";
    for (const ch of t) { const c = el("span", "ch", w, ch); c.style.display = "inline-block"; out.push(c); }
  });
  return out;
}
function fit(node, maxH, minPx) { // shrink text until it fits its box
  let size = parseFloat(getComputedStyle(node).fontSize);
  let guard = 40;
  while (node.scrollHeight > maxH && size > minPx && guard--) {
    size -= 4; node.style.fontSize = size + "px";
  }
  return node.offsetHeight;
}
function fmt(raw) {               // keep the source's decimals and thousands separators
  const s = String(raw), dec = (s.split(".")[1] || "").replace(/\D/g, "").length;
  return v => s.includes(",")
    ? v.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec })
    : v.toFixed(dec);
}
function source(card, entry) {
  if (entry.source_title) el("div", "src", card, "Source: " + entry.source_title);
}
function icon(parent, cls, inner) {  // inner SVG comes only from the local icon library
  if (!inner) return null;
  const s = svg("svg", { viewBox: "0 0 24 24", class: "ic " + (cls || "") }, parent);
  s.innerHTML = inner;
  return s;
}
const D = x => Math.max(x, 0.001);
const ACC = () => (COMP && COMP.style && COMP.style.vars["--accent"]) || "#ffd60a";
const INK = () => (COMP && COMP.style && COMP.style.vars["--ink"]) || "#ffffff";
const has = name => typeof window[name] !== "undefined";
function sketch(card, seed) {     // hand-drawn border (Paper Tutorial pack), drawn on with DrawSVG
  if (!(COMP.style.sketch && has("rough"))) return null;
  const box = svg("svg", { class: "sketch", viewBox: "0 0 980 690" }, card);
  const rc = rough.svg(box);
  const g = rc.rectangle(10, 10, 960, 670, { seed: seed || 7, roughness: 1.7, bowing: 1.4, stroke: INK(), strokeWidth: 3.2 });
  box.appendChild(g);
  return g;
}
function drawOn(g, at, dur) {     // animate every stroke of an SVG group as if drawn by pen
  if (!g) return;
  const paths = g.querySelectorAll ? g.querySelectorAll("path") : [];
  if (has("DrawSVGPlugin") && paths.length)
    TL.fromTo(paths, { drawSVG: "0%" }, { drawSVG: "100%", duration: dur || 0.7, ease: "power1.inOut", immediateRender: false }, at);
}

/* ---------------- motion library ---------------- */
// Title entrances (names come from reelforge/styles.py MOTION["enter"]).
function enterTitle(name, box, ws, at) {
  const indic = HAS_INDIC(box.textContent);
  if (indic && ["split-chars", "scramble", "typewriter"].includes(name)) name = "rise";
  const o = { immediateRender: false };
  switch (name) {
    case "rise":
      TL.fromTo(ws, { y: 80, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.5, ease: "power3.out", stagger: 0.06, ...o }, at); break;
    case "slam":
      TL.fromTo(box, { scale: 2.3, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.32, ease: "power4.in", ...o }, at);
      TL.to(box, { x: 10, duration: 0.05, repeat: 3, yoyo: true, ease: "none" }, at + 0.32); break;
    case "split-chars": {
      const cs = chars(ws);
      TL.fromTo(cs, { yPercent: 120, rotation: 10, autoAlpha: 0 }, { yPercent: 0, rotation: 0, autoAlpha: 1, duration: 0.42, ease: "back.out(2)", stagger: 0.022, ...o }, at); break;
    }
    case "scramble":
      if (has("ScrambleTextPlugin")) {
        ws.forEach((w, i) => {
          const text = w.textContent;
          TL.set(w, { autoAlpha: 0 }, 0);
          TL.set(w, { autoAlpha: 1 }, at + i * 0.08);
          TL.to(w, { duration: 0.7, scrambleText: { text, chars: "upperCase", speed: 0.6, revealDelay: 0.15 }, ease: "none" }, at + i * 0.08);
        });
        break;
      }
      return enterTitle("rise", box, ws, at);
    case "mask-reveal":
      TL.fromTo(box, { clipPath: "inset(0% 100% 0% 0%)" }, { clipPath: "inset(0% 0% 0% 0%)", duration: 0.65, ease: "power2.inOut", ...o }, at); break;
    case "wipe-up":
      TL.fromTo(ws, { clipPath: "inset(100% 0% 0% 0%)", y: 30 }, { clipPath: "inset(0% 0% 0% 0%)", y: 0, duration: 0.5, ease: "power3.out", stagger: 0.07, ...o }, at); break;
    case "typewriter": {
      const cs = chars(ws);
      TL.set(cs, { autoAlpha: 0 }, 0);
      TL.to(cs, { autoAlpha: 1, duration: 0.01, stagger: Math.min(0.05, 1.1 / Math.max(1, cs.length)) }, at); break;
    }
    case "draw": {
      const line = svg("svg", { class: "uline", viewBox: "0 0 800 30", preserveAspectRatio: "none" }, box);
      let g;
      if (COMP.style.sketch && has("rough")) { g = rough.svg(line).line(10, 18, 790, 12, { seed: 11, roughness: 2.2, stroke: ACC(), strokeWidth: 8 }); line.appendChild(g); }
      else { g = svg("g", {}, line); svg("path", { d: "M10 18 Q400 4 790 14", stroke: ACC(), "stroke-width": 9, fill: "none", "stroke-linecap": "round" }, g); }
      drawOn(g, at, 0.5);
      TL.fromTo(ws, { y: 40, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.4, ease: "power2.out", stagger: 0.06, ...o }, at + 0.15); break;
    }
    case "flip":
      box.style.perspective = "900px";
      TL.fromTo(ws, { rotationX: -95, transformOrigin: "50% 0%", autoAlpha: 0 }, { rotationX: 0, autoAlpha: 1, duration: 0.55, ease: "back.out(1.6)", stagger: 0.08, ...o }, at); break;
    default: // "pop"
      TL.fromTo(ws, { y: 50, scale: 0.6, autoAlpha: 0 }, { y: 0, scale: 1, autoAlpha: 1, duration: 0.42, ease: "back.out(2.2)", stagger: 0.07, ...o }, at);
  }
}

// Scene transitions: how a scene arrives over the previous one. Returns its duration.
const TRANSITION_SECONDS = { cut: 0, crossfade: null, zoom: 0.35, "slide-up": 0.4, wipe: 0.45, whip: 0.28, flash: 0.25 };
function transitionSeconds(name, XF) {
  if (String(name || "").startsWith("gl:")) return (COMP && COMP.gl && COMP.gl.seconds) || 0.7;
  const s = TRANSITION_SECONDS[name];
  return s === null || s === undefined ? XF : s;
}
function enterScene(name, root, s, dur, stage) {
  const o = { immediateRender: false };
  // GPU transitions: the scene simply appears; Python blends both scenes' pictures with the shader.
  if (String(name || "").startsWith("gl:")) { TL.set(root, { autoAlpha: 1 }, s); return; }
  switch (name) {
    case "cut": TL.set(root, { autoAlpha: 1 }, s); break;
    case "zoom": TL.fromTo(root, { autoAlpha: 0, scale: 1.18 }, { autoAlpha: 1, scale: 1, duration: D(dur), ease: "power2.out", ...o }, s); break;
    case "slide-up": TL.fromTo(root, { autoAlpha: 1, yPercent: 100 }, { yPercent: 0, duration: D(dur), ease: "power3.out", ...o }, s); break;
    case "wipe": TL.fromTo(root, { autoAlpha: 1, clipPath: "polygon(0% 100%, 0% 100%, 0% 100%, 0% 100%)" },
      { clipPath: "polygon(0% 100%, 100% 100%, 100% -60%, 0% 0%)", duration: D(dur), ease: "power2.inOut", ...o }, s);
      TL.set(root, { clipPath: "none" }, s + D(dur)); break;
    case "whip": TL.fromTo(root, { autoAlpha: 1, xPercent: 100, skewX: -10 }, { xPercent: 0, skewX: 0, duration: D(dur), ease: "power4.out", ...o }, s); break;
    case "flash": {
      TL.set(root, { autoAlpha: 1 }, s);
      const f = el("div", "flash", stage);
      TL.fromTo(f, { opacity: 0.85 }, { opacity: 0, duration: D(dur), ease: "power2.out", ...o }, s);
      break;
    }
    default: TL.fromTo(root, { autoAlpha: 0 }, { autoAlpha: 1, duration: D(dur), ease: "none", ...o }, s);
  }
}

// Emphasis: one move in the middle of a scene so a long shot still changes.
function emphasize(name, at, card, titleBox) {
  if (!card && !titleBox) return;
  switch (name) {
    case "glow":
      if (card) TL.to(card, { boxShadow: `0 0 90px 12px ${ACC()}`, duration: 0.3, yoyo: true, repeat: 1, ease: "power1.inOut" }, at); break;
    case "underline":
      if (titleBox) enterTitleUnderline(titleBox, at); else if (card) TL.to(card, { scale: 1.035, duration: 0.18, yoyo: true, repeat: 1 }, at); break;
    case "highlight":
      if (titleBox) { const m = el("div", "mark", titleBox); TL.fromTo(m, { scaleX: 0 }, { scaleX: 1, duration: 0.45, ease: "power2.out", immediateRender: false }, at); }
      else if (card) TL.to(card, { scale: 1.035, duration: 0.18, yoyo: true, repeat: 1 }, at); break;
    case "wiggle":
      if (card) {
        if (has("CustomWiggle")) TL.to(card, { rotation: 2.4, duration: 0.7, ease: "rfWiggle" }, at);
        else TL.to(card, { rotation: 2, duration: 0.08, repeat: 5, yoyo: true }, at);
      } break;
    default: // pulse
      if (card) TL.to(card, { scale: 1.04, duration: 0.18, yoyo: true, repeat: 1, ease: "power1.inOut" }, at);
  }
}
function enterTitleUnderline(box, at) {
  const line = svg("svg", { class: "uline", viewBox: "0 0 800 30", preserveAspectRatio: "none" }, box);
  const g = svg("g", {}, line);
  svg("path", { d: "M10 18 Q400 4 790 14", stroke: ACC(), "stroke-width": 9, fill: "none", "stroke-linecap": "round" }, g);
  drawOn(g, at, 0.45);
}

/* ---------------- backgrounds ---------------- */
function blobsBg(bg, spec, s, len) {
  const r = rng(spec.seed || 7), cols = spec.colors && spec.colors.length ? spec.colors : ["#7c3aed", "#ec4899", "#0ea5e9"];
  cols.slice(0, 3).forEach((c, i) => {
    const b = el("div", "blob", bg);
    b.style.background = `radial-gradient(circle, ${c} 0%, ${c}99 26%, transparent 68%)`;
    b.style.left = (-420 + r() * 700) + "px"; b.style.top = (-300 + i * 620 + r() * 220) + "px";
    TL.fromTo(b, { x: 0, y: 0 }, { x: (r() - 0.5) * 520, y: (r() - 0.5) * 420, duration: D(len), ease: "none", immediateRender: false }, s);
  });
  for (let i = 0; i < 7; i++) {     // drifting bokeh orbs for depth
    const o = el("div", "orb", bg), size = 50 + r() * 110;
    o.style.width = o.style.height = size + "px";
    o.style.left = (r() * 1000) + "px"; o.style.top = (300 + r() * 1500) + "px";
    TL.fromTo(o, { y: 0, opacity: 0.25 + r() * 0.5 }, { y: -(120 + r() * 260), duration: D(len), ease: "none", immediateRender: false }, s);
  }
}
function packBg(bg, kind, sc, i, s, len) {
  const o = { duration: D(len), ease: "none", immediateRender: false };
  bg.classList.add(kind);
  if (kind === "editorial") {
    el("div", "band", bg);
    const top = el("div", "rule", bg); top.style.top = "120px";
    const bottom = el("div", "rule", bg); bottom.style.bottom = "120px";
    const big = el("div", "big", bg, String(i + 1).padStart(2, "0"));
    TL.fromTo(big, { y: 40 }, { y: -40, ...o }, s);
  } else if (kind === "paper") {
    el("div", "margin", bg);
    const holes = el("div", "holes", bg);
    [300, 960, 1620].forEach(y => { const h = el("i", "", holes); h.style.top = y + "px"; });
    TL.fromTo(bg, { backgroundPositionY: "0px" }, { backgroundPositionY: "-64px", ...o }, s);
  } else if (kind === "kinetic") {
    const st = el("div", "stripes", bg);
    TL.fromTo(st, { x: 0 }, { x: -220, ...o }, s);
    const w = el("div", "word", bg, String(sc.title || "").split(/\s+/)[0] || "");
    TL.fromTo(w, { x: 200 }, { x: -700, ...o }, s);
  } else if (kind === "warm") {
    const m = el("div", "mandala", bg);
    TL.fromTo(m, { rotation: 0 }, { rotation: 40, ...o }, s);
    [700, 1100].forEach((d, k) => {
      const r = el("div", "ring", bg);
      r.style.width = r.style.height = d + "px"; r.style.margin = `-${d / 2}px 0 0 -${d / 2}px`;
      TL.fromTo(r, { scale: 0.9 }, { scale: 1.08, duration: D(len), ease: "sine.inOut", immediateRender: false }, s + k * 0.2);
    });
  } else {
    blobsBg(bg, sc.bg || {}, s, len);
  }
}
function photoBg(bg, spec, s, len) {
  const img = el("img", "", bg);
  img.src = spec.src;
  const a = spec.zoom_in ? 1.0 : 1.12, b = spec.zoom_in ? 1.12 : 1.0;
  TL.fromTo(img, { scale: a, x: -(spec.dx || 0) * 30, y: -(spec.dy || 0) * 30 },
    { scale: b, x: (spec.dx || 0) * 30, y: (spec.dy || 0) * 30, duration: D(len), ease: "none", immediateRender: false }, s);
  if (COMP.style.light) { const v = el("div", "tint", bg); v.style.background = "#fff"; v.style.opacity = "0.78"; v.style.mixBlendMode = "normal"; }
}
function framesBg(bg, spec, s, e) {
  const img = el("img", "", bg);
  let shown = -1;
  UPDATERS.push(t => {
    if (t < s - 0.5 || t > e + 0.5) return null;
    const idx = Math.max(0, Math.min(spec.count - 1, Math.floor((t - s) * spec.fps)));
    if (idx === shown) return null;
    shown = idx;
    img.src = spec.prefix + String(idx + 1).padStart(5, "0") + ".jpg";
    return img.decode().catch(() => null);
  });
}

/* ---------------- visual components ---------------- */
// Each returns {node, enter(at)}: enter() puts the component's own entrance on the timeline.
const C = {};

C.number_card = (entry) => {
  const d = entry.data || {}, card = el("div", "card num");
  const pct = (d.unit === "%" || /percent/i.test(d.unit || "")) && parseFloat(d.value) <= 100;
  let ring = null, arc = null;
  if (pct) {
    ring = svg("svg", { viewBox: "0 0 400 400", style: "position:absolute;left:50%;top:50%;width:620px;height:620px;margin:-310px 0 0 -310px;transform:rotate(-90deg)" }, card);
    svg("circle", { cx: 200, cy: 200, r: 180, fill: "none", stroke: "rgba(127,127,127,.18)", "stroke-width": 16 }, ring);
    arc = svg("circle", { cx: 200, cy: 200, r: 180, fill: "none", stroke: ACC(), "stroke-width": 16, "stroke-linecap": "round" }, ring);
  } else el("div", "ring", card);
  el("div", "chip", card, "KEY NUMBER");
  const v = el("div", "value", card);
  if (d.currency) el("span", "cur", v, d.currency);
  const n = el("span", "n", v, "0");
  if (d.unit) el("span", "unit", v, d.unit);
  el("div", "label", card, d.label || "");
  source(card, entry);
  const target = parseFloat(String(d.value).replace(/,/g, "")) || 0, f = fmt(d.value);
  const sk = sketch(card, 3);
  return { node: card, enter(at) {
    const o = { v: 0 };
    drawOn(sk, at - 0.1, 0.6);
    TL.fromTo(v, { scale: 0.7, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.45, ease: "back.out(2)", immediateRender: false }, at);
    TL.to(o, { v: target, duration: 1.1, ease: "power2.out", onUpdate: () => { n.textContent = f(o.v); } }, at);
    if (arc && has("DrawSVGPlugin")) TL.fromTo(arc, { drawSVG: "0%" }, { drawSVG: `${Math.max(1, target)}%`, duration: 1.1, ease: "power2.out", immediateRender: false }, at);
    else if (!pct) TL.fromTo(card.querySelector(".ring"), { scale: 0.6, autoAlpha: 0 }, { scale: 1, autoAlpha: 0.18, duration: 0.9, ease: "power2.out", immediateRender: false }, at);
    TL.fromTo(card.querySelector(".label"), { y: 30, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.4, immediateRender: false }, at + 0.35);
  } };
};

function points(entry) { return ((entry.data || {}).points || []).slice(0, 5); }
C.bar_chart = (entry) => {
  const card = el("div", "card bars"), pts = points(entry), vars = COMP.style.vars;
  const cols = [vars["--c1"], vars["--c2"], vars["--c3"]];
  el("div", "ctitle", card, (entry.data || {}).title || "Comparison");
  const max = Math.max(...pts.map(p => parseFloat(p.value) || 0), 1);
  const fills = pts.map((p, i) => {
    const row = el("div", "row", card), lbl = el("div", "lbl", row);
    el("span", "", lbl, p.label);
    el("b", "", lbl, `${p.value}${p.unit ? " " + p.unit : ""}`);
    const fill = el("div", "fill", el("div", "track", row));
    fill.style.width = (100 * (parseFloat(p.value) || 0) / max) + "%";
    fill.style.background = `linear-gradient(90deg, ${cols[i % cols.length]}, var(--accent))`;
    return [row, fill];
  });
  source(card, entry);
  const sk = sketch(card, 5);
  return { node: card, enter(at) {
    drawOn(sk, at - 0.1, 0.6);
    fills.forEach(([row, fill], i) => {
      TL.fromTo(row, { autoAlpha: 0, y: 24 }, { autoAlpha: 1, y: 0, duration: 0.3, immediateRender: false }, at + i * 0.12);
      TL.fromTo(fill, { scaleX: 0 }, { scaleX: 1, duration: 0.7, ease: "power3.out", immediateRender: false }, at + 0.1 + i * 0.12);
    });
  } };
};

C.line_chart = (entry) => {
  const card = el("div", "card line"), pts = points(entry);
  el("div", "ctitle", card, (entry.data || {}).title || "Trend");
  const box = svg("svg", { viewBox: "0 0 880 430" }, card);
  const vals = pts.map(p => parseFloat(p.value) || 0), max = Math.max(...vals, 1);
  const xy = vals.map((v, i) => [40 + 800 * i / Math.max(1, vals.length - 1), 360 - 300 * v / max]);
  const line = svg("polyline", { points: xy.map(p => p.join(",")).join(" "), fill: "none", stroke: ACC(),
    "stroke-width": 9, "stroke-linecap": "round", "stroke-linejoin": "round" }, box);
  const dots = xy.map(([x, y], i) => {
    const g = svg("g", {}, box);
    svg("circle", { cx: x, cy: y, r: 14, fill: ACC() }, g);
    const t = svg("text", { x: x, y: 410, "text-anchor": "middle", fill: "currentColor", "font-size": 26, "font-weight": 700 }, g);
    t.textContent = pts[i].label.slice(0, 16);
    const v = svg("text", { x: x, y: y - 28, "text-anchor": "middle", fill: "currentColor", "font-size": 28, "font-weight": 900 }, g);
    v.textContent = pts[i].value + (pts[i].unit ? " " + pts[i].unit : "");
    return g;
  });
  source(card, entry);
  return { node: card, enter(at) {
    if (has("DrawSVGPlugin")) TL.fromTo(line, { drawSVG: "0%" }, { drawSVG: "100%", duration: 1.0, ease: "power2.inOut", immediateRender: false }, at);
    dots.forEach((g, i) => TL.fromTo(g, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.25, immediateRender: false }, at + 0.2 + i * 0.18));
  } };
};

C.table = (entry) => {
  const card = el("div", "card table"), pts = points(entry);
  el("div", "ctitle", card, (entry.data || {}).title || "Comparison");
  const max = Math.max(...pts.map(p => parseFloat(p.value) || 0));
  const rows = pts.map(p => {
    const r = el("div", "tr" + ((parseFloat(p.value) || 0) === max ? " top" : ""), card);
    el("span", "", r, p.label);
    el("b", "", r, `${p.value}${p.unit ? " " + p.unit : ""}`);
    return r;
  });
  source(card, entry);
  const sk = sketch(card, 9);
  return { node: card, enter(at) {
    drawOn(sk, at - 0.1, 0.6);
    rows.forEach((r, i) => TL.fromTo(r, { x: -80, autoAlpha: 0 }, { x: 0, autoAlpha: 1, duration: 0.35, ease: "power2.out", immediateRender: false }, at + i * 0.13));
  } };
};

C.timeline = (entry) => {
  const card = el("div", "card tl"), evs = ((entry.data || {}).events || []).slice(0, 5);
  el("div", "ctitle", card, "TIMELINE");
  const axis = el("div", "axis", card);
  const step = (690 - 240) / Math.max(1, evs.length);
  const items = evs.map((e, i) => {
    const it = el("div", "ev", card);
    it.style.top = (150 + i * step) + "px";
    el("div", "dot", it); el("div", "yr", it, e.year); el("div", "tx", it, e.event);
    return it;
  });
  source(card, entry);
  return { node: card, enter(at) {
    TL.fromTo(axis, { scaleY: 0 }, { scaleY: 1, duration: 0.9, ease: "power2.inOut", immediateRender: false }, at);
    items.forEach((it, i) => TL.fromTo(it, { x: 40, autoAlpha: 0 }, { x: 0, autoAlpha: 1, duration: 0.35, immediateRender: false }, at + 0.2 + i * 0.22));
  } };
};

C.process = (entry) => {
  const card = el("div", "card proc"), steps = ((entry.data || {}).steps || []).slice(0, 4);
  el("div", "ctitle", card, (entry.data || {}).title || "HOW IT WORKS");
  const rows = steps.map((s, i) => {
    const r = el("div", "step", card);
    el("div", "no", r, i + 1); el("div", "tx", r, s);
    return r;
  });
  source(card, entry);
  const sk = sketch(card, 13);
  return { node: card, enter(at) {
    rows.forEach(r => fit(r.querySelector(".tx"), 120, 24));
    drawOn(sk, at - 0.1, 0.6);
    rows.forEach((r, i) => TL.fromTo(r, { y: 40, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.35, ease: "back.out(1.6)", immediateRender: false }, at + i * 0.28));
  } };
};

C.terminal = (entry) => {
  const card = el("div", "card term"), bar = el("div", "bar", card);
  ["#ff5f56", "#ffbd2e", "#27c93f"].forEach(c => { el("i", "", bar).style.background = c; });
  const pre = el("pre", "", card), out = el("span", "", pre); el("span", "caret", pre);
  const full = ((entry.data || {}).lines || []).slice(0, 5).map(l => "$ " + l).join("\n");
  source(card, entry);
  return { node: card, enter(at) {
    const o = { n: 0 };
    TL.to(o, { n: full.length, duration: Math.min(2.2, 0.03 * full.length + 0.3), ease: "none",
      onUpdate: () => { out.textContent = full.slice(0, Math.round(o.n)); } }, at);
  } };
};

function robot(parent, accent, cls) {
  const s = svg("svg", { viewBox: "0 0 100 130", class: cls || "robot" }, parent);
  svg("line", { x1: 50, y1: 4, x2: 50, y2: 20, stroke: accent, "stroke-width": 4 }, s);
  svg("circle", { cx: 50, cy: 6, r: 6, fill: accent }, s);
  svg("rect", { x: 6, y: 20, width: 88, height: 66, rx: 18, fill: "#16203a", stroke: accent, "stroke-width": 3 }, s);
  svg("circle", { cx: 32, cy: 50, r: 7, fill: "#fff" }, s);
  svg("circle", { cx: 68, cy: 50, r: 7, fill: "#fff" }, s);
  svg("path", { d: "M34 66 Q50 78 66 66", fill: "none", stroke: accent, "stroke-width": 4, "stroke-linecap": "round" }, s);
  svg("rect", { x: 24, y: 92, width: 52, height: 36, rx: 10, fill: "#16203a", stroke: accent, "stroke-width": 3 }, s);
  return s;
}

C.dialogue = (entry) => {
  const d = entry.data || {}, card = el("div", "card dlg");
  const mk = (side, name, line, color) => {
    const col = el("div", "side " + side, card);
    if (COMP.show.robot) robot(col, color, "avatar").setAttribute("width", "120");
    el("div", "who", col, String(name || "").toUpperCase()).style.color = color;
    return el("div", "bub", col, line || "");
  };
  const l = mk("l", d.left, d.left_line, COMP.style.vars["--c1"]);
  const r = mk("r", d.right, d.right_line, ACC());
  source(card, entry);
  return { node: card, enter(at) {
    TL.fromTo(l, { scale: 0.6, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.35, ease: "back.out(2)", immediateRender: false }, at);
    TL.fromTo(r, { scale: 0.6, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.35, ease: "back.out(2)", immediateRender: false }, at + 0.6);
  } };
};

// Versus: two sides of a contrast the scene states ("Lab mein ..." vs "real life mein ..."),
// stacked for a vertical screen with a VS badge between them. No numbers needed.
C.versus = (entry) => {
  const d = entry.data || {}, card = el("div", "card versus");
  const mk = (side, cls) => {
    const box = el("div", "vside " + cls, card);
    const head = el("div", "vhead", box);
    words(head, (d[side] || {}).title || "");
    el("div", "vtext", box, (d[side] || {}).text || "");
    return box;
  };
  const a = mk("left", "a"), badge = el("div", "vsb", card, "VS"), b = mk("right", "b");
  source(card, entry);
  const sk = sketch(card, 29);
  return { node: card, enter(at) {
    [a, b].forEach(s => fit(s.querySelector(".vtext"), 150, 26));
    drawOn(sk, at - 0.1, 0.6);
    TL.fromTo(a, { xPercent: -110, autoAlpha: 0 }, { xPercent: 0, autoAlpha: 1, duration: 0.45, ease: "power3.out", immediateRender: false }, at);
    TL.fromTo(badge, { scale: 0, rotation: -40 }, { scale: 1, rotation: 0, duration: 0.4, ease: "back.out(2.6)", immediateRender: false }, at + 0.45);
    TL.fromTo(b, { xPercent: 110, autoAlpha: 0 }, { xPercent: 0, autoAlpha: 1, duration: 0.45, ease: "power3.out", immediateRender: false }, at + 0.75);
  } };
};

C.concept = (entry) => {
  const d = entry.data || {}, card = el("div", "card concept");
  const links = svg("svg", { viewBox: "0 0 980 690", class: "links" }, card);
  const core = el("div", "core", card);
  if (d.core_icon) icon(core, "cic", d.core_icon);
  el("div", "", core, d.topic || entry.label || "");
  const spots = [[60, 60], [650, 60], [355, 500]];
  const icons = d.icons || [];
  const kws = (d.keywords || []).slice(0, 3).map((k, i) => {
    const n = el("div", "kw", card);
    if (icons[i]) icon(n, "kic", icons[i]);
    el("div", "", n, k);
    n.style.left = spots[i][0] + "px"; n.style.top = spots[i][1] + "px";
    const g = svg("g", {}, links);
    if (COMP.style.sketch && has("rough"))
      g.appendChild(rough.svg(links).line(490, 345, spots[i][0] + 135, spots[i][1] + 60, { seed: 21 + i, roughness: 1.4, stroke: ACC(), strokeWidth: 4 }));
    else svg("path", { d: `M490 345 L${spots[i][0] + 135} ${spots[i][1] + 60}`, stroke: ACC(), "stroke-opacity": 0.7, "stroke-width": 4, fill: "none" }, g);
    return [n, g];
  });
  source(card, entry);
  const sk = sketch(card, 17);
  return { node: card, robot: true, enter(at) {
    fit(core, 300, 26);
    drawOn(sk, at - 0.1, 0.6);
    TL.fromTo(core, { scale: 0.5, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.45, ease: "back.out(1.8)", immediateRender: false }, at);
    kws.forEach(([n, g], i) => {
      drawOn(g, at + 0.3 + i * 0.2, 0.4);
      TL.fromTo(n, { scale: 0.4, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.35, ease: "back.out(2)", immediateRender: false }, at + 0.45 + i * 0.2);
    });
  } };
};

C.headline = (entry) => {
  const d = entry.data || {}, card = el("div", "card headline");
  const ic = d.icon ? icon(card, "hic", d.icon) : null;
  const ht = el("div", "ht", card);
  const ws = words(ht, d.text || entry.label || "");
  let mark = null;
  const kw = String(d.keyword || "").toLowerCase();
  ws.forEach(w => {
    if (!mark && kw && w.textContent.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "") === kw) {
      w.classList.add("hl"); mark = el("i", "", w);
    }
  });
  const sub = d.sub ? el("div", "sub", card, d.sub) : null;
  source(card, entry);
  const sk = sketch(card, 23);
  return { node: card, enter(at) {
    fit(ht, sub ? 360 : 460, 56);
    drawOn(sk, at - 0.1, 0.6);
    if (ic) TL.fromTo(ic, { scale: 0, rotation: -25 }, { scale: 1, rotation: 0, duration: 0.5, ease: "back.out(2.2)", immediateRender: false }, at);
    TL.fromTo(ws, { y: 60, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.45, ease: "power3.out", stagger: 0.07, immediateRender: false }, at + 0.1);
    if (mark) {
      // The key word keeps the normal ink colour until the marker sweeps under it, then turns
      // dark for contrast on the accent colour (dark-on-dark would hide it before the sweep).
      const hl = mark.parentNode, markAt = at + 0.25 + 0.07 * ws.length;
      const ink = getComputedStyle(ht).color, chip = getComputedStyle(hl).getPropertyValue("--chip-ink").trim() || "#111111";
      TL.set(hl, { color: ink }, 0);
      TL.fromTo(mark, { scaleX: 0 }, { scaleX: 1, duration: 0.4, ease: "power2.out", immediateRender: false }, markAt);
      TL.to(hl, { color: chip, duration: 0.15, ease: "none" }, markAt + 0.12);
    }
    if (sub) TL.fromTo(sub, { autoAlpha: 0, y: 20 }, { autoAlpha: 1, y: 0, duration: 0.4, immediateRender: false }, at + 0.5 + 0.07 * ws.length);
  } };
};

C.source_page = (entry) => {
  const d = entry.data || {}, card = el("div", "card srcpage");
  const chrome = el("div", "chrome", card);
  ["#ff5f56", "#ffbd2e", "#27c93f"].forEach(c => { el("i", "", chrome).style.background = c; });
  el("div", "url", chrome, d.url || "");
  const view = el("div", "view", card), img = el("img", "", view);
  img.src = d.src || "";
  const shown = (d.height || 1600) * 980 / (d.width || 1080);
  const travel = Math.max(0, Math.min(1500, shown - 616));
  return { node: card, enter(at) {
    TL.fromTo(card, { y: 60, rotationX: 14, autoAlpha: 0 }, { y: 0, rotationX: 0, autoAlpha: 1, duration: 0.55, ease: "power3.out", immediateRender: false }, at);
    if (travel > 0) TL.fromTo(img, { y: 0 }, { y: -travel, duration: Math.max(1, (d.scroll_seconds || 4)), ease: "power1.inOut", immediateRender: false }, at + 0.8);
  } };
};

C.map = (entry) => {
  const d = entry.data || {}, card = el("div", "card map");
  el("div", "chip", card, "WHERE");
  const box = svg("svg", { viewBox: "0 0 920 520" }, card);
  const g = svg("g", {}, box);
  let target = null, pin = null, pulse = null, centre = [460, 260], zoom = 1;
  if (COMP.map && has("topojson") && has("d3")) {
    const world = COMP.map, obj = world.objects.countries || Object.values(world.objects)[0];
    const feats = topojson.feature(world, obj).features;
    const proj = d3.geoNaturalEarth1().fitSize([920, 520], { type: "FeatureCollection", features: feats });
    const path = d3.geoPath(proj);
    feats.forEach(f => {
      const hit = (f.properties && f.properties.name) === d.country;
      const p = svg("path", { d: path(f) || "", class: hit ? "land hit" : "land" }, g);
      if (hit) target = { el: p, f };
    });
    if (target) {
      centre = proj(d3.geoCentroid(target.f)) || centre;
      const b = path.bounds(target.f), size = Math.max(b[1][0] - b[0][0], b[1][1] - b[0][1], 1);
      zoom = Math.max(1, Math.min(3.2, 260 / size));
      pulse = svg("circle", { cx: centre[0], cy: centre[1], r: 26, class: "pulse" }, g);
      pin = svg("circle", { cx: centre[0], cy: centre[1], r: 13, class: "pin" }, g);
    }
  }
  el("div", "place", card, d.label || d.country || "");
  source(card, entry);
  return { node: card, enter(at) {
    TL.fromTo(g, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.4, immediateRender: false }, at);
    if (target) {
      TL.fromTo(target.el, { fillOpacity: 0 }, { fillOpacity: 1, duration: 0.5, immediateRender: false }, at + 0.3);
      TL.fromTo(g, { scale: 1 }, { scale: zoom, svgOrigin: `${centre[0]} ${centre[1]}`, duration: 1.4, ease: "power2.inOut", immediateRender: false }, at + 0.5);
      TL.fromTo(pin, { y: -160, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.6, ease: has("CustomBounce") ? "rfBounce" : "bounce.out", immediateRender: false }, at + 1.2);
      TL.fromTo(pulse, { scale: 0.6, autoAlpha: 0.9, svgOrigin: `${centre[0]} ${centre[1]}` }, { scale: 3, autoAlpha: 0, duration: 1.1, repeat: 2, ease: "power1.out", immediateRender: false }, at + 1.7);
    }
  } };
};

// A free photo in a frame: dark packs get a glass frame with a light sweep, light packs a taped
// polaroid. The photo opens like a shutter, then drifts (Ken Burns) for as long as it is shown.
C.photo = (entry) => {
  const d = entry.data || {}, card = el("div", "card photo");
  const frame = el("div", "pf", card), ph = el("div", "ph", frame), img = el("img", "", ph);
  img.src = d.src || "";
  const sweep = el("div", "sweep", ph);
  if (COMP.style.light) { el("i", "tape t1", frame); el("i", "tape t2", frame); }
  if (d.credit) el("div", "credit", frame, d.credit);
  const r = rng(String(d.src || "").length * 7 + 3), dir = r() < 0.5 ? -1 : 1;
  return { node: card, enter(at) {
    TL.fromTo(frame, { y: 70, rotation: dir * 4, autoAlpha: 0 },
      { y: 0, rotation: COMP.style.light ? dir * -1.6 : 0, autoAlpha: 1, duration: 0.5, ease: "back.out(1.5)", immediateRender: false }, at);
    TL.fromTo(ph, { clipPath: "inset(0% 50% 0% 50%)" }, { clipPath: "inset(0% 0% 0% 0%)", duration: 0.55, ease: "power3.inOut", immediateRender: false }, at + 0.05);
    TL.fromTo(img, { scale: 1.22, xPercent: dir * 3 }, { scale: 1.06, xPercent: -dir * 2, duration: 5, ease: "none", immediateRender: false }, at);
    TL.fromTo(sweep, { xPercent: -160 }, { xPercent: 160, duration: 0.9, ease: "power2.inOut", immediateRender: false }, at + 0.45);
  } };
};

// The ending card: a recap (ticks), the ask in big type, its question, and the action buttons.
C.cta = (entry) => {
  const d = entry.data || {}, ic = d.icons || {}, card = el("div", "card cta");
  const rows = [];
  if ((d.recap || []).length) {
    el("div", "chip", card, "RECAP");
    const list = el("div", "recap", card);
    d.recap.slice(0, 3).forEach(t => {
      const row = el("div", "rr", list);
      const tick = icon(row, "rt", ic.tick);
      el("span", "", row, t);
      rows.push([row, tick]);
    });
  }
  const ask = el("div", "ask", card);
  const ws = words(ask, d.text || "");
  const q = d.question ? el("div", "q", card, d.question) : null;
  const bar = el("div", "acts", card);
  const btn = {};
  ["like", "comment", "share", "save"].forEach(k => {
    const b = el("div", "act a-" + k, bar);
    if (ic[k]) icon(b, "", ic[k]);
    if (k === "comment") el("i", "ripple", b);
    btn[k] = b;
  });
  const hold = Math.max(1.5, d.seconds || 4);
  return { node: card, enter(at) {
    fit(ask, rows.length ? 190 : 300, 46);
    rows.forEach(([row, tick], i) => {
      TL.fromTo(row, { x: -90, autoAlpha: 0 }, { x: 0, autoAlpha: 1, duration: 0.35, ease: "power3.out", immediateRender: false }, at + 0.1 + i * 0.22);
      if (tick) TL.fromTo(tick, { scale: 0, rotation: -60 }, { scale: 1, rotation: 0, duration: 0.4, ease: "back.out(2.6)", immediateRender: false }, at + 0.25 + i * 0.22);
    });
    const t1 = at + 0.2 + rows.length * 0.22;
    TL.fromTo(ws, { y: 50, autoAlpha: 0 }, { y: 0, autoAlpha: 1, duration: 0.4, ease: "back.out(1.8)", stagger: 0.06, immediateRender: false }, t1);
    if (q) TL.fromTo(q, { autoAlpha: 0, y: 16 }, { autoAlpha: 1, y: 0, duration: 0.35, immediateRender: false }, t1 + 0.35);
    const t2 = t1 + 0.5;
    TL.fromTo(Object.values(btn), { scale: 0, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.35, ease: "back.out(2.4)", stagger: 0.09, immediateRender: false }, t2);
    // the like turns red with a pop, then the comment button pulses until the scene ends
    TL.to(btn.like, { scale: 1.25, duration: 0.14, yoyo: true, repeat: 1, ease: "power2.out" }, t2 + 0.55);
    TL.to(btn.like, { color: "#ff3355", duration: 0.1 }, t2 + 0.55);
    const ripple = btn.comment.querySelector(".ripple");
    const pulses = Math.max(1, Math.floor((at + hold - (t2 + 0.9)) / 0.9));
    TL.fromTo(ripple, { scale: 0.6, autoAlpha: 0.8 }, { scale: 1.9, autoAlpha: 0, duration: 0.9, repeat: pulses - 1, ease: "power1.out", immediateRender: false }, t2 + 0.9);
    TL.to(btn.comment, { scale: 1.12, duration: 0.45, yoyo: true, repeat: pulses * 2 - 1, ease: "sine.inOut" }, t2 + 0.9);
  } };
};

C.local_asset = (entry) => {
  const card = el("div", "card asset"), img = el("img", "", card);
  img.src = entry.asset_src || "";
  source(card, entry);
  return { node: card, enter(at) {
    TL.fromTo(img, { scale: 0.85, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.5, ease: "power2.out", immediateRender: false }, at);
  } };
};

function component(entry) {
  const make = C[entry.kind] || C.concept;
  try { return make(entry); }
  catch (err) {                 // never lose the scene: fall back to the concept diagram
    console.warn("component " + entry.kind + " failed: " + err);
    return C.concept({ ...entry, kind: "concept", data: { topic: entry.label || "", keywords: [] } });
  }
}

/* ---------------- scenes ---------------- */
function buildScene(stage, sc, i, comp, nextTransition) {
  const s = sc.start, e = sc.end, XF = D(comp.transition);
  const motion = sc.motion || {};
  const tIn = i === 0 ? 0 : transitionSeconds(motion.transition || "crossfade", XF);
  const tOut = transitionSeconds(nextTransition || "crossfade", XF);
  const len = e - s + tOut + 0.5;
  const root = el("div", "scene k-" + sc.kind, stage);
  root.style.zIndex = String(10 + i);
  if (typeof SCENE_ROOTS !== "undefined") { SCENE_ROOTS[i] = root; CURRENT_SCENE = { s, e }; }
  const bgz = el("div", "bgz", root), bg = el("div", "bg", bgz);
  const spec = sc.bg || { type: "gradient" };
  if (spec.type === "photo" && spec.depth && typeof depthBg === "function" && depthBg(bg, spec, s, len)) { /* 2.5D */ }
  else if (spec.type === "photo") photoBg(bg, spec, s, len);
  else if (spec.type === "frames") framesBg(bg, spec, s, e + tOut);
  else packBg(bg, comp.style.bg || "blobs", sc, i, s, len);
  el("div", "shade", root);

  // visibility: arrive with this scene's transition, hide once the next scene has arrived
  if (i === 0) TL.set(root, { autoAlpha: 1 }, 0);
  else enterScene(motion.transition || "crossfade", root, s, tIn, stage);
  if (i < comp.scenes.length - 1) TL.set(root, { autoAlpha: 0 }, e + Math.max(tOut, 0.001) + 0.02);

  const card = sc.kind === "hook" || sc.kind === "loop";
  const beats = (sc.beats && sc.beats.length ? sc.beats : [[s, e]]);
  const titleInVisual = sc.visual && (sc.visual.kind === "headline" || sc.visual.kind === "cta") && !card;
  let titleBox = null;
  if (comp.show.titles && sc.title && !titleInVisual) {
    titleBox = el("div", "title", root);
    const ws = words(titleBox, sc.title);
    const cy = card ? H0 * 0.36 : H0 * 0.22;
    const h = fit(titleBox, card ? 460 : 230, card ? 60 : 44);
    titleBox.style.top = (cy - h / 2) + "px";
    enterTitle(motion.enter || "pop", titleBox, ws, s + 0.03);
    if (comp.show.emoji && (sc.emoji || sc.emoji_lottie)) {
      const top = (cy - h / 2 - (card ? 215 : 185));
      if (sc.emoji_lottie && has("lottie")) {
        const box = el("div", "emoji lottie", root);
        box.style.top = (top - 20) + "px";
        const anim = lottie.loadAnimation({ container: box, renderer: "svg", loop: false, autoplay: false, animationData: sc.emoji_lottie });
        const total = Math.max(1, (anim.totalFrames || 60) - 1), fr = anim.frameRate || 30;
        UPDATERS.push(t => { if (t >= s - 0.1 && t <= e + 0.5) anim.goToAndStop(((Math.max(0, t - s) * fr) % total), true); return null; });
        TL.fromTo(box, { scale: 0 }, { scale: 1, duration: 0.45, ease: "back.out(2.4)", immediateRender: false }, s);
      } else {
        const em = el("div", "emoji", root, sc.emoji);
        em.style.top = top + "px";
        if (!card) em.style.fontSize = "130px";
        TL.fromTo(em, { scale: 0, rotation: -20 }, { scale: 1, rotation: 0, duration: 0.45, ease: "back.out(2.4)", immediateRender: false }, s);
        if (!card && sc.kind !== "cta" && beats.length > 1) TL.to(em, { autoAlpha: 0, duration: 0.2 }, beats[1][0]);
      }
    }
    // Scene titles show on the first beat only (the CTA keeps its message).
    if (!card && sc.kind !== "cta" && beats.length > 1)
      TL.to(titleBox, { autoAlpha: 0, y: -40, duration: 0.22, ease: "power1.in" }, beats[1][0]);
  }

  if (typeof sticker === "function") sticker(root, sc, s, e);   // a Lottie animation from assets/lottie

  let mainCard = null;
  if (sc.visual) {
    const vis = el("div", "vis", root), vf = el("div", "vf", vis), vz = el("div", "vz", vf);
    const parts = [sc.visual].concat(sc.visual.alts || []).map(component);
    const items = parts.map(p => { const it = el("div", "item", vz); it.appendChild(p.node); return it; });
    mainCard = parts[0].node;
    parts.forEach((p, k) => { if (k > 0) TL.set(items[k], { autoAlpha: 0 }, 0); });
    if (comp.show.robot && parts[0].robot && !comp.presenter) {   // the host robot stands below the card
      const bot = robot(vis, ACC());
      const swings = Math.max(0, Math.floor((e - s) / 0.9) - 1);
      TL.fromTo(bot, { y: 0 }, { y: -14, duration: 0.9, ease: "sine.inOut", repeat: swings, yoyo: true, immediateRender: false }, s);
    }
    TL.fromTo(vis, { autoAlpha: 0, y: 50 }, { autoAlpha: 1, y: 0, duration: 0.35, ease: "power2.out", immediateRender: false }, s + 0.05);
    TL.fromTo(vf, { y: 0 }, { y: -10, duration: D(e - s), ease: "sine.inOut", immediateRender: false }, s);
    parts[0].enter(s + 0.15);
    const entered = new Set([0]);
    beats.slice(1).forEach(([b], k0) => {
      const k = k0 + 1;
      if (parts.length > 1) {
        // More beats than pictures: the last picture stays (with a jump-zoom) instead of the
        // first one coming back (run 24 showed the same photo on beats 1 and 3).
        const prev = Math.min(k - 1, parts.length - 1), cur = Math.min(k, parts.length - 1);
        if (prev === cur) {
          TL.to(vz, { scale: k % 2 ? 1.07 : 1, duration: 0.14, ease: "power2.out" }, b);
        } else {
          // Out, then in: the old card leaves before the new one arrives, so two cards' words
          // never overlap (runs 22-23 cross-faded them into one unreadable frame). The side
          // alternates, so beats feel like a swipe through cards.
          const dir = k % 2 ? 1 : -1;
          TL.to(items[prev], { autoAlpha: 0, x: -dir * 110, scale: 0.95, duration: 0.16, ease: "power2.in" }, b - 0.06);
          TL.fromTo(items[cur], { autoAlpha: 0, x: dir * 140, scale: 0.97 },
            { autoAlpha: 1, x: 0, scale: 1, duration: 0.34, ease: "power3.out", immediateRender: false }, b + 0.08);
          if (!entered.has(cur)) { parts[cur].enter(b + 0.12); entered.add(cur); }
        }
      } else {
        TL.to(vz, { scale: k % 2 ? 1.07 : 1, duration: 0.14, ease: "power2.out" }, b);  // jump-zoom
      }
    });
    // Once the scene title has gone (beat 2), the picture moves up into its space and grows:
    // the top third was empty for the rest of the scene.
    if (titleBox && !card && sc.kind !== "cta" && beats.length > 1)
      TL.to(vis, { y: -100, scale: 1.09, duration: 0.45, ease: "power2.inOut" }, beats[1][0]);
  } else if (!card) {
    beats.slice(1).forEach(([b], k0) => TL.to(bgz, { scale: (k0 + 1) % 2 ? 1.08 : 1, duration: 0.14, ease: "power2.out" }, b));
  }
  // Emphasis: one move partway through, so a long shot still changes.
  if (motion.emphasis && !card && (e - s) > 1.6) {
    const at = beats.length > 1 ? beats[0][0] + Math.min(1.3, (beats[0][1] - beats[0][0]) * 0.55) : s + Math.min(1.8, (e - s) * 0.5);
    emphasize(motion.emphasis, at, mainCard, titleBox);
  }
  // The scene's words and cards leave just before the next scene arrives, so the transition
  // blends backgrounds, not two titles (run 22's hook title showed through scene 1's title).
  if (i < comp.scenes.length - 1 && e - s > 0.6) {
    const fg = [root.querySelector(".vis"), titleBox].concat(Array.from(root.querySelectorAll(".emoji, .sticker"))).filter(Boolean);
    if (fg.length) TL.to(fg, { autoAlpha: 0, duration: 0.12, ease: "power1.in" }, e - 0.1);
  }
}

/* ---------------- captions and progress ---------------- */
function buildCaptions(stage, comp) {
  const cap = comp.captions || {};
  if (cap.mode === "phrase") {
    const box = el("div", "", stage); box.id = "cap";
    const spans = cap.spans || [];
    let cur = -1;
    UPDATERS.push(t => {
      let idx = -1;
      for (let i = 0; i < spans.length; i++) if (spans[i][0] <= t && t <= spans[i][1] + 0.25) { idx = i; break; }
      if (idx !== cur) {
        cur = idx; box.style.fontSize = ""; box.textContent = idx >= 0 ? spans[idx][2] : "";
        if (idx >= 0) fit(box, 260, 34);
      }
      if (idx < 0) { box.style.opacity = 0; return null; }
      const [a, b] = spans[idx];
      box.style.opacity = Math.max(0, Math.min(1, (t - a) / 0.15, (b + 0.25 - t) / 0.15));
      return null;
    });
  } else if (cap.mode === "karaoke") {
    const box = el("div", "", stage); box.id = "kara";
    const ws = cap.words || [], chunks = cap.chunks || [];
    const chunkOf = {}; chunks.forEach((ch, ci) => ch.forEach(w => { chunkOf[w] = ci; }));
    let shownChunk = -1, spans = [];
    UPDATERS.push(t => {
      let wi = -1;
      for (let i = 0; i < ws.length; i++) if (ws[i][1] <= t && t < ws[i][2] + 0.08) { wi = i; break; }
      if (wi < 0 || t > ws[ws.length - 1][2] + 0.4) { box.style.visibility = "hidden"; return null; }
      box.style.visibility = "visible";
      const ci = chunkOf[wi];
      if (ci !== shownChunk) {
        shownChunk = ci; box.textContent = "";
        spans = chunks[ci].map(w => el("span", "", box, ws[w][0]));
      }
      chunks[ci].forEach((w, k) => spans[k].classList.toggle("on", w === wi));
      return null;
    });
  }
}

function buildProgress(stage, comp) {
  if (!comp.show.progress) return;
  const bar = el("div", "", stage), fill = el("div", "", bar);
  bar.id = "prog";
  UPDATERS.push(t => { fill.style.width = (100 * Math.min(1, t / comp.duration)) + "%"; return null; });
}

/* ---------------- entry points called from Python ---------------- */
function defaultStyle(comp) {
  const c = (comp.theme && comp.theme.colors) || [];
  return { pack: "neon-data", bg: "blobs", sketch: false, light: false, families: [],
           vars: { "--c1": c[0] || "#7c3aed", "--c2": c[1] || "#ec4899", "--c3": c[2] || "#0ea5e9",
                   "--accent": (comp.theme && comp.theme.accent) || "#ffd60a" } };
}

window.prepare = async function (comp) {
  // Load the free font library and wait until every font the pack uses is ready, so the
  // first frame already has the right letters (text is measured to fit its box).
  const style = comp.style || defaultStyle(comp);
  if (comp.fonts_css) {
    await new Promise(resolve => {
      const link = document.createElement("link");
      link.rel = "stylesheet"; link.href = comp.fonts_css;
      link.onload = resolve; link.onerror = resolve;
      document.head.appendChild(link);
    });
  }
  const loaded = {};
  for (const fam of style.families || []) {
    for (const w of [400, 700, 800, 900]) {
      try { await document.fonts.load(`${w} 80px "${fam}"`, "Aa1"); } catch (e) { /* missing weight: browser falls back */ }
    }
    try { await document.fonts.load(`700 80px "${fam}"`, "\u0915"); } catch (e) { /* no Devanagari in this font */ }
    loaded[fam] = document.fonts.check(`400 80px "${fam}"`) || document.fonts.check(`700 80px "${fam}"`);
  }
  await document.fonts.ready;
  // 3D models and 2.5D photos load before the first frame, so frame 0 already shows them.
  if (typeof preloadAssets === "function") loaded.__models__ = await preloadAssets(comp);
  return loaded;
};

window.build = function (comp) {
  COMP = comp;
  if (!COMP.style) COMP.style = defaultStyle(comp);
  const plugins = ["DrawSVGPlugin", "ScrambleTextPlugin", "TextPlugin", "CustomEase", "CustomWiggle",
                   "CustomBounce", "MotionPathPlugin", "MorphSVGPlugin", "Physics2DPlugin"].filter(has).map(n => window[n]);
  if (plugins.length) gsap.registerPlugin(...plugins);
  if (has("CustomWiggle")) CustomWiggle.create("rfWiggle", { wiggles: 6, type: "easeOut" });
  if (has("CustomBounce")) CustomBounce.create("rfBounce", { strength: 0.45 });
  const stage = document.getElementById("stage");
  stage.style.transform = `scale(${comp.width / W0}, ${comp.height / H0})`;
  stage.className = "pack-" + (COMP.style.pack || "neon-data");
  for (const [k, v] of Object.entries(COMP.style.vars || {})) stage.style.setProperty(k, v);
  TL = gsap.timeline({ paused: true });
  comp.scenes.forEach((sc, i) => {
    const next = comp.scenes[i + 1];
    buildScene(stage, sc, i, comp, next && next.motion ? next.motion.transition : "crossfade");
  });
  buildCaptions(stage, comp);
  buildProgress(stage, comp);
  if (typeof buildFx === "function") buildFx(stage, comp);              // grain, light leaks, vignette
  if (typeof buildPresenter === "function") buildPresenter(stage, comp); // Open Peeps host
  if (typeof glSetup === "function") glSetup(stage, comp);              // GPU transitions
  TL.time(0);
  let webgl = "";
  try { const g = document.createElement("canvas").getContext("webgl"), i = g && g.getExtension("WEBGL_debug_renderer_info");
        webgl = g ? (i ? g.getParameter(i.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER)) : ""; } catch (err) { webgl = ""; }
  return { scenes: comp.scenes.length, timeline: TL.duration(), pack: COMP.style.pack,
           plugins: plugins.length, lottie: has("lottie"), rough: has("rough"), d3: has("d3"),
           three: has("THREE"), webgl: String(webgl).slice(0, 90) };
};

window.seek = async function (t) {
  TL.time(Math.min(t, TL.duration()));
  const waits = [];
  for (const u of UPDATERS) { const p = u(t); if (p) waits.push(p); }
  if (waits.length) await Promise.all(waits);
  return true;
};

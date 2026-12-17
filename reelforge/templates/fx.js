/* ReelForge after-effects, presenter, 2.5D photos and 3D.
 *
 * Loaded after reel.js and shares its globals (TL, COMP, UPDATERS, C, el, svg, rng, ...).
 * The same rule as reel.js applies to everything here: nothing runs on a clock. Every picture
 * is computed from the time t that Python asks for, so each render is identical.
 *
 *   buildFx        film grain, light leaks, vignette            (CSS, no assets)
 *   glSetup/glShow GPU transitions from gl-transitions (MIT)     (WebGL, two scene pictures)
 *   depthBg        2.5D photo: parallax from a depth map         (WebGL)
 *   C.model3d      a CC0 3D model turning on a card             (Three.js, MIT)
 *   buildPresenter Open Peeps host (CC0) with lip-sync           (SVG)
 *   sticker        a Lottie animation from assets/lottie          (lottie-web)
 */
"use strict";
const SCENE_ROOTS = [];
let CURRENT_SCENE = { s: 0, e: 0 };
const MODELS = {}, IMAGES = {};

function loadImg(src) {
  return new Promise((resolve, reject) => {
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = () => reject(new Error("image failed: " + String(src).slice(0, 80)));
    im.src = src;
  });
}

/* ---------------- preload (called from prepare) ---------------- */
async function preloadAssets(comp) {
  const urls = new Set(), pics = new Set();
  (comp.scenes || []).forEach(sc => {
    const vis = sc.visual ? [sc.visual].concat(sc.visual.alts || []) : [];
    vis.forEach(v => { if (v.kind === "model3d" && v.data && v.data.url) urls.add(v.data.url); });
    if (sc.bg && sc.bg.depth) { pics.add(sc.bg.src); pics.add(sc.bg.depth); }
  });
  let models = 0;
  if (urls.size && has("THREE") && has("GLTFLoader")) {
    const loader = new GLTFLoader();
    for (const u of urls) {
      try { MODELS[u] = await loader.loadAsync(u); models++; }
      catch (err) { console.warn("3D model failed: " + err); }
    }
  }
  for (const p of pics) {
    try { IMAGES[p] = await loadImg(p); } catch (err) { console.warn(String(err)); }
  }
  return models;
}

/* ---------------- shared WebGL helpers ---------------- */
const QUAD_VS = "attribute vec2 p; varying vec2 _uv; void main(){ _uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }";
function glProgram(gl, fs) {
  const mk = (type, src) => {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || "shader error");
    return s;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, mk(gl.VERTEX_SHADER, QUAD_VS));
  gl.attachShader(prog, mk(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "link error");
  return prog;
}
function glQuad(gl) {
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  return buf;
}
function glTexture(gl, unit, image) {
  const t = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0 + unit);
  gl.bindTexture(gl.TEXTURE_2D, t);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  if (image) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  return t;
}
function glDraw(gl, prog, buf) {
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  const loc = gl.getAttribLocation(prog, "p");
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
}

/* ---------------- film grain, light leaks, vignette ---------------- */
function noiseTile(seed) {
  const c = document.createElement("canvas"); c.width = c.height = 256;
  const g = c.getContext("2d"), img = g.createImageData(256, 256), r = rng(seed);
  for (let k = 0; k < img.data.length; k += 4) {
    const v = Math.floor(r() * 255);
    img.data[k] = img.data[k + 1] = img.data[k + 2] = v; img.data[k + 3] = 255;
  }
  g.putImageData(img, 0, 0);
  return c.toDataURL("image/png");
}
function buildFx(stage, comp) {
  const fx = (COMP.style && COMP.style.fx) || {};
  if (fx.vignette > 0) {
    const v = el("div", "fxo vig", stage);
    v.style.background = `radial-gradient(ellipse 75% 62% at 50% 46%, rgba(0,0,0,0) 58%, rgba(0,0,0,${fx.vignette}) 100%)`;
  }
  const leaks = fx.leaks || [];
  if (leaks.length >= 2) {
    // A warm or neon glow that sweeps across the frame at every scene change, like film light leaks.
    const leak = el("div", "fxo leak", stage);
    leak.style.background = `radial-gradient(520px 900px at 32% 42%, ${leaks[0]}cc 0%, ${leaks[0]}00 70%),` +
                            `radial-gradient(440px 760px at 70% 60%, ${leaks[1]}aa 0%, ${leaks[1]}00 70%)`;
    TL.set(leak, { autoAlpha: 0 }, 0);
    const times = [0.15].concat(comp.scenes.slice(1).map(sc => sc.start));
    times.forEach((t, k) => {
      const dir = k % 2 ? 1 : -1;
      TL.fromTo(leak, { autoAlpha: 0, xPercent: 35 * dir, rotation: 7 * dir },
        { autoAlpha: 0.6, xPercent: 0, rotation: 0, duration: 0.4, ease: "power2.out", immediateRender: false }, Math.max(0, t - 0.2));
      TL.to(leak, { autoAlpha: 0, xPercent: -35 * dir, duration: 0.75, ease: "power1.in" }, Math.max(0.2, t + 0.2));
    });
  }
  if (fx.grain > 0) {
    // Film grain: one fixed noise picture, moved to a new position every few frames.
    // Grain is the hardest thing to compress: 1-pixel grain that changed every 2nd frame made a
    // 55 s reel 173 MB. Bigger grains (grain_px) that hold for grain_hold frames cost far less.
    const px = Math.max(1, fx.grain_px || 4), hold = Math.max(1, fx.grain_hold || 6), size = 256 * px;
    const gr = el("div", "fxo grain", stage);
    gr.style.backgroundImage = `url(${noiseTile(97)})`;
    gr.style.backgroundSize = `${size}px ${size}px`;
    if (px > 1 && fx.grain_soft === false) gr.style.imageRendering = "pixelated";  // soft (smooth) by default
    gr.style.opacity = String(Math.min(0.6, fx.grain * 2.4));
    UPDATERS.push(t => {
      const f = Math.floor(Math.round(t * (comp.fps || 30)) / hold), r = (f * 7919) % 997;
      gr.style.backgroundPosition = `${((r * 37) % 256) * px}px ${((r * 91) % 256) * px}px`;
      return null;
    });
  }
}

/* ---------------- GPU transitions (gl-transitions, MIT) ---------------- */
const GLX = { canvas: null, gl: null, progs: {}, meta: {}, buf: null, tex: [] };
function glSetup(stage, comp) {
  const shaders = (comp.gl && comp.gl.shaders) || {};
  if (!Object.keys(shaders).length) return;
  const c = el("canvas", "glc", stage); c.width = W0; c.height = H0;
  const gl = c.getContext("webgl", { preserveDrawingBuffer: true, premultipliedAlpha: false, antialias: false });
  if (!gl) { console.warn("GPU transitions: no WebGL"); return; }
  GLX.canvas = c; GLX.gl = gl; GLX.buf = glQuad(gl);
  GLX.tex = [glTexture(gl, 0, null), glTexture(gl, 1, null)];
  for (const [name, t] of Object.entries(shaders)) {
    const fs = "precision highp float;\nvarying vec2 _uv;\nuniform sampler2D _from, _to;\nuniform float progress, ratio;\n" +
      "vec4 getFromColor(vec2 uv){ return texture2D(_from, uv); }\nvec4 getToColor(vec2 uv){ return texture2D(_to, uv); }\n" +
      t.glsl + "\nvoid main(){ gl_FragColor = transition(_uv); }";
    try { GLX.progs[name] = glProgram(gl, fs); GLX.meta[name] = t; }
    catch (err) { console.warn("GPU transition " + name + " failed to compile: " + String(err).slice(0, 160)); }
  }
}
function glUniform(gl, prog, name, type, value) {
  const loc = gl.getUniformLocation(prog, name);
  if (loc === null || value === undefined || value === null) return;
  const v = Array.isArray(value) ? value : [value];
  switch (type) {
    case "float": gl.uniform1f(loc, +v[0]); break;
    case "int": case "bool": gl.uniform1i(loc, v[0] === true ? 1 : v[0] === false ? 0 : (v[0] | 0)); break;
    case "vec2": gl.uniform2fv(loc, v.map(Number)); break;
    case "vec3": gl.uniform3fv(loc, v.map(Number)); break;
    case "vec4": gl.uniform4fv(loc, v.map(Number)); break;
    case "ivec2": gl.uniform2iv(loc, v.map(x => x | 0)); break;
    case "ivec3": gl.uniform3iv(loc, v.map(x => x | 0)); break;
    case "ivec4": gl.uniform4iv(loc, v.map(x => x | 0)); break;
  }
}
// Python takes the two pictures: glLayers('from') hides the arriving scene, glLayers('to') shows it.
// Captions, the presenter and the after-effects are hidden for both, and drawn on top of the blend.
window.glLayers = function (mode, i) {
  const stage = document.getElementById("stage");
  stage.classList.add("cap-off");
  const root = SCENE_ROOTS[i];
  if (root) root.classList.toggle("glhide", mode === "from");
  return true;
};
window.glShow = async function (a) {
  const gl = GLX.gl, prog = GLX.progs[a.name], meta = GLX.meta[a.name];
  const stage = document.getElementById("stage");
  if (!gl || !prog) { stage.classList.remove("cap-off"); return false; }
  try {
    const [fromImg, toImg] = await Promise.all([loadImg("data:image/jpeg;base64," + a.from),
                                                loadImg("data:image/jpeg;base64," + a.to)]);
    gl.viewport(0, 0, W0, H0);
    gl.useProgram(prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, GLX.tex[0]);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, fromImg);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, GLX.tex[1]);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, toImg);
    gl.uniform1i(gl.getUniformLocation(prog, "_from"), 0);
    gl.uniform1i(gl.getUniformLocation(prog, "_to"), 1);
    const p = Math.max(0, Math.min(1, a.progress)), eased = 0.5 - 0.5 * Math.cos(Math.PI * p);
    gl.uniform1f(gl.getUniformLocation(prog, "progress"), eased);
    gl.uniform1f(gl.getUniformLocation(prog, "ratio"), W0 / H0);
    for (const [name, type] of Object.entries(meta.types || {})) glUniform(gl, prog, name, type, (meta.defaults || {})[name]);
    glDraw(gl, prog, GLX.buf);
    if (gl.getError() !== gl.NO_ERROR) throw new Error("draw error");
  } catch (err) {
    console.warn("GPU transition " + a.name + ": " + err);
    stage.classList.remove("cap-off");
    return false;
  }
  GLX.canvas.style.display = "block";
  SCENE_ROOTS.forEach(r => r && r.classList.remove("glhide"));
  stage.classList.remove("cap-off");
  return true;
};
window.glHide = function () {
  if (GLX.canvas) GLX.canvas.style.display = "none";
  SCENE_ROOTS.forEach(r => r && r.classList.remove("glhide"));
  document.getElementById("stage").classList.remove("cap-off");
  return true;
};

/* ---------------- 2.5D photo (depth parallax) ---------------- */
const DEPTH_FS = `precision highp float;
varying vec2 _uv;
uniform sampler2D img, dep;
uniform vec2 off, cover;
uniform float zoom, focus;
vec2 imgUV(vec2 p) { return clamp(0.5 + (p - 0.5) * cover, 0.001, 0.999); }
void main() {
  vec2 c = (_uv - 0.5) / zoom + 0.5;
  vec2 p = c;
  for (int k = 0; k < 4; k++) { float d = texture2D(dep, imgUV(p)).r; p = c + off * (d - focus); }
  gl_FragColor = vec4(texture2D(img, imgUV(p)).rgb, 1.0);
}`;
function depthBg(bg, spec, s, len) {
  const im = IMAGES[spec.src], dm = IMAGES[spec.depth];
  const cv = el("canvas", "depthc", bg); cv.width = W0; cv.height = H0;   // full size: sharp photos stay sharp
  const gl = (im && dm) ? cv.getContext("webgl", { preserveDrawingBuffer: true, antialias: false }) : null;
  if (!gl) { cv.remove(); return false; }
  let prog;
  try { prog = glProgram(gl, DEPTH_FS); } catch (err) { console.warn("depth photo: " + err); cv.remove(); return false; }
  const buf = glQuad(gl);
  glTexture(gl, 0, im); glTexture(gl, 1, dm);
  gl.useProgram(prog);
  gl.uniform1i(gl.getUniformLocation(prog, "img"), 0);
  gl.uniform1i(gl.getUniformLocation(prog, "dep"), 1);
  const screen = W0 / H0, aspect = im.naturalWidth / Math.max(1, im.naturalHeight);
  const cover = aspect > screen ? [screen / aspect, 1] : [1, aspect / screen];
  gl.uniform2fv(gl.getUniformLocation(prog, "cover"), cover);
  gl.uniform1f(gl.getUniformLocation(prog, "focus"), 0.5);
  const zIn = spec.zoom_in !== false, dx = spec.dx || 0.6, dy = spec.dy || 0.3;
  const uZoom = gl.getUniformLocation(prog, "zoom"), uOff = gl.getUniformLocation(prog, "off");
  UPDATERS.push(t => {
    if (t < s - 0.6 || t > s + len + 0.1) return null;
    const q = Math.max(0, Math.min(1, (t - s) / Math.max(0.5, len)));
    const ease = q * q * (3 - 2 * q);
    gl.viewport(0, 0, cv.width, cv.height);
    gl.useProgram(prog);
    gl.uniform1f(uZoom, zIn ? 1.04 + 0.10 * ease : 1.14 - 0.10 * ease);
    // The camera drifts sideways and a little up: near things (white in the depth map) move more.
    gl.uniform2fv(uOff, [0.045 * Math.sign(dx || 1) * (ease - 0.5) * 2, 0.025 * (dy >= 0 ? 1 : -1) * (ease - 0.5) * 2]);
    glDraw(gl, prog, buf);
    return null;
  });
  if (COMP.style.light) { const v = el("div", "tint", bg); v.style.background = "#fff"; v.style.opacity = "0.78"; }
  return true;
}

/* ---------------- 3D model card (Three.js, CC0 models) ---------------- */
C.model3d = (entry) => {
  const d = entry.data || {}, gltf = MODELS[d.url];
  if (!gltf || !has("THREE")) throw new Error("3D model not loaded");
  const card = el("div", "card m3d");
  el("div", "chip", card, d.chip || "IN 3D");
  const cv = el("canvas", "m3dc", card); cv.width = 880; cv.height = 470;
  el("div", "m3dt", card, d.label || "");
  source(card, entry);
  const renderer = new THREE.WebGLRenderer({ canvas: cv, alpha: true, antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(1); renderer.setSize(880, 470, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  const rim = new THREE.DirectionalLight(new THREE.Color(ACC()), 2.2); rim.position.set(-3, 2, -2); scene.add(rim);
  const key = new THREE.DirectionalLight(0xffffff, 1.6); key.position.set(3, 4, 5); scene.add(key);
  const model = gltf.scene.clone(true);
  const box = new THREE.Box3().setFromObject(model), size = new THREE.Vector3(), centre = new THREE.Vector3();
  box.getSize(size); box.getCenter(centre);
  const scale = 2.3 / Math.max(size.x, size.y, size.z, 1e-6);
  model.position.sub(centre.multiplyScalar(scale)); model.scale.setScalar(scale);
  const pivot = new THREE.Group(); pivot.add(model); scene.add(pivot);
  const camera = new THREE.PerspectiveCamera(30, 880 / 470, 0.1, 100);
  camera.position.set(0, 0.9, 5.6); camera.lookAt(0, 0, 0);
  const mixer = (gltf.animations || []).length ? new THREE.AnimationMixer(model) : null;
  if (mixer) mixer.clipAction(gltf.animations[0]).play();
  const win = { s: CURRENT_SCENE.s, e: CURRENT_SCENE.e };
  return { node: card, enter(at) {
    TL.fromTo(cv, { scale: 0.55, autoAlpha: 0 }, { scale: 1, autoAlpha: 1, duration: 0.6, ease: "back.out(1.6)", immediateRender: false }, at);
    UPDATERS.push(t => {
      if (t < win.s - 0.3 || t > win.e + 1.0) return null;   // only while the scene can be seen
      const k = Math.max(0, t - at);
      pivot.rotation.y = -0.7 + 0.5 * k + 0.25 * Math.sin(k * 0.8);  // a slow turn with a little sway
      pivot.rotation.x = 0.12 * Math.sin(k * 0.6);
      pivot.position.y = 0.06 * Math.sin(k * 1.7);
      if (mixer) mixer.setTime(k);
      renderer.render(scene, camera);
      return null;
    });
  } };
};

/* ---------------- presenter (Open Peeps, CC0) with lip-sync ---------------- */
function buildPresenter(stage, comp) {
  const p = comp.presenter;
  if (!p || !p.faces) return null;
  const box = el("div", "presenter", stage);
  const art = svg("svg", { viewBox: p.viewBox || "0 0 704 704", class: "peep" }, box);
  art.innerHTML = p.body + '<g class="faces">' +
    Object.entries(p.faces).map(([k, v]) => `<g data-face="${k}" style="display:none">${v}</g>`).join("") +
    "</g>" + (p.accessory || "");
  const faces = {};
  art.querySelectorAll("[data-face]").forEach(g => { faces[g.dataset.face] = g; });
  const blinks = new Set(p.blinks || []), mouth = String(p.mouth || ""), fps = p.fps || comp.fps || 30;
  let shown = null;
  UPDATERS.push(t => {
    const f = Math.round(t * fps), open = mouth[f] === "1";
    const face = open ? "open" : (blinks.has(f) && faces.blink ? "blink" : "closed");
    if (face !== shown) {
      if (shown && faces[shown]) faces[shown].style.display = "none";
      if (faces[face]) faces[face].style.display = "";
      shown = face;
    }
    // breathing bob and a small nod while speaking
    art.style.transform = `translateY(${(Math.sin(t * 2.1) * 6 - (open ? 3 : 0)).toFixed(1)}px) rotate(${(Math.sin(t * 1.25) * 1.6).toFixed(2)}deg)`;
    return null;
  });
  // Big and centred on the hook and the ending card, small in the corner while a card is shown.
  TL.fromTo(box, { yPercent: 115 }, { yPercent: 0, duration: 0.6, ease: "back.out(1.4)", immediateRender: false }, 0.35);
  // The phrase caption moves right while the host is small, so it no longer covers her body
  // (runs 22-23: only her head showed beside the caption box).
  const cap = document.getElementById("cap");
  comp.scenes.forEach((sc, i) => {
    const big = sc.kind === "hook" || sc.kind === "loop" || !sc.visual;
    const at = Math.max(0, sc.start - (i ? 0.1 : 0));
    // small: 30 px lower so the head clears the card's bottom edge and stays above the caption
    const to = { x: big ? 270 : 0, y: big ? 0 : 30, scale: big ? 1 : 0.46 };
    const capTo = { left: big ? 60 : 262 };
    if (i === 0) { TL.set(box, to, 0); if (cap) TL.set(cap, capTo, 0); }
    else {
      TL.to(box, { ...to, duration: 0.45, ease: "power3.inOut" }, at);
      if (cap) TL.to(cap, { ...capTo, duration: 0.45, ease: "power3.inOut" }, at);
    }
  });
  return box;
}

/* ---------------- Lottie sticker from assets/lottie ---------------- */
function sticker(root, sc, s, e) {
  if (!sc.sticker || !has("lottie")) return;
  const box = el("div", "sticker", root);
  const anim = lottie.loadAnimation({ container: box, renderer: "svg", loop: true, autoplay: false, animationData: sc.sticker });
  const total = Math.max(1, (anim.totalFrames || 60) - 1), fr = anim.frameRate || 30;
  UPDATERS.push(t => { if (t >= s - 0.1 && t <= e + 0.5) anim.goToAndStop((Math.max(0, t - s) * fr) % total, true); return null; });
  TL.fromTo(box, { scale: 0, rotation: -15 }, { scale: 1, rotation: 0, duration: 0.5, ease: "back.out(2.2)", immediateRender: false }, s + 0.2);
}

# Bundled browser libraries

These files are loaded by `reelforge/templates/reel.html` when the HTML render engine draws
a reel in headless Chromium. They are stored here so rendering works offline. Every one of
them is free, including for commercial use, and none needs a credit in the video.

| File | Library | Version | Licence |
|---|---|---|---|
| `gsap.min.js` and the plugin files (`SplitText`, `DrawSVGPlugin`, `MorphSVGPlugin`, `MotionPathPlugin`, `ScrambleTextPlugin`, `TextPlugin`, `CustomEase`, `CustomWiggle`, `CustomBounce`, `Physics2DPlugin`) | [GSAP](https://gsap.com) by Webflow | 3.15.1 (npm `gsap@3.15.1`, `dist/`) | GSAP Standard "no charge" license, free including commercial use: https://gsap.com/standard-license |
| `lottie_svg.min.js` | [lottie-web](https://github.com/airbnb/lottie-web) | 5.13.0 (`build/player/lottie_svg.min.js`) | MIT |
| `rough.js` | [Rough.js](https://roughjs.com) | 4.6.6 (`bundled/rough.js`) | MIT |
| `d3.min.js` | [D3](https://d3js.org) | 7.9.2 (`dist/d3.min.js`) | ISC |
| `topojson-client.min.js` | [topojson-client](https://github.com/topojson/topojson-client) | 3.1.0 (`dist/`) | ISC |

Fonts, icons, map data and sound effects are not stored here; `python -m reelforge.library fetch`
downloads them into `assets/library/` (see `reelforge/library.py`).

To update a library: `npm pack <name>@<version>`, extract, copy the file listed above, and
update the version here.

## Phase 4 additions

| File | Library | Version | Licence |
|---|---|---|---|
| `three.bundle.js` | Three.js + GLTFLoader + RoomEnvironment, bundled with esbuild (IIFE, sets `window.THREE`) | 0.187.0 | MIT |

GPU transitions (gl-transitions 3.7.0, MIT; InvertedPageCurl BSD-3), Open Peeps parts (CC0) and the
3D models (Poly Haven, CC0) are downloaded into `assets/library/` by `python -m reelforge.library extras`.

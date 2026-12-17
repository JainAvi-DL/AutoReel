# Your 3D models

Put `.glb` (or `.gltf` with its files) here and list each one in `manifest.json`:

```json
{"models": [
  {"file": "rocket.glb", "tags": ["rocket", "launch", "isro"],
   "license": "CC0", "source": "https://polyhaven.com/a/..."}
]}
```

A scene can show the model turning on a card when its words match the tags (once per reel).
Use CC0 models (Poly Haven, Kenney, Quaternius) so no credit is needed. Keep files small
(under ~10 MB, textures 1k-2k): every frame of the card draws the model. Files without a
licence and a source are ignored.

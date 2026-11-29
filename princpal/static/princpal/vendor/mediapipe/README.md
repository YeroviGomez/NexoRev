# MediaPipe Pose Landmarker assets

Fecha de descarga: 2026-11-28.

## Origen y licencia

- `vision_bundle.mjs`, `wasm/vision_wasm_internal.js`, `wasm/vision_wasm_internal.wasm` y `package.json`: paquete `@mediapipe/tasks-vision` versión `1.2.3`, extraídos del tarball `https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-1.2.3.tgz`. La integridad del tarball se verificó contra `dist.integrity` y `shasum` publicados por el registro npm.
- `dist.integrity` publicado y calculado: `sha512-sxJyfhbN+EamexhaaCmUlw7v8vWWMum7VDsORe6d4c8Dk/xlI4qiIgoSw9cE9hpvYhVRRVLIA8y605FbqWkNeQ==`; ambos coinciden. El SHA-1 publicado y calculado también coincide: `269f616515f3e244c9812e7738aa71551cbd9822`.
- El tarball verificado no incluye un archivo `LICENSE`. El `package.json` incluido declara `Apache-2.0`. Texto de la licencia: https://www.apache.org/licenses/LICENSE-2.0. Queda pendiente añadir una copia del texto de la licencia si el equipo lo decide; requeriría una descarga que debe autorizarse por separado.
- `pose_landmarker_lite.task`: modelo Pose Landmarker Lite, `float16/1`, descargado de `https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task`. Licencia: **SUPUESTO** Apache-2.0 por el origen, sin archivo que lo confirme.

## Archivos y SHA-256

| Archivo | Bytes | SHA-256 |
|---|---:|---|
| `vision_bundle.mjs` | 155990 | `fb0c02c296f44ce0cc324ba16bd646d8773eb4a7847db4019cc4d0430db7a9b5` |
| `wasm/vision_wasm_internal.js` | 336624 | `2aa5fd3fdd3d8208cd7587df0bb19fb6925c4ea16a76dd025aedc1f64d6a6309` |
| `wasm/vision_wasm_internal.wasm` | 14665716 | `225bc06c0f51a9cf31fea0e9e0b0243e9e01fb5ef332cc1a7fa6656dbdfdaabf` |
| `pose_landmarker_lite.task` | 5777746 | `59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a` |
| `package.json` | 1026 | `03da833503d1240a22cc1ef117979c9e8cd714d292a12213dbfe682b2a441b26` |

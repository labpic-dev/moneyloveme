# Documentary Renderer

This is an isolated Remotion rendering package for Money Love Me Studio. It deliberately lives outside the Cloudflare Worker package because Chromium-based video rendering needs a Node.js runtime and media dependencies.

## Included

- Remotion 4.0.549 (all `@remotion/*` packages pinned to the same version)
- React + TypeScript
- Three.js + React Three Fiber + `@remotion/three` for optional 3D scenes
- Captions, transitions, media, shapes, noise, Google Fonts and Player packages
- Thai-capable Noto fonts and FFmpeg in the GitHub Actions smoke runner

## Local commands

```bash
cd renderer
npm install
npm run typecheck
npm run compositions
npx remotion browser ensure
npm run render:smoke
```

## Compositions

- `DocumentaryShorts`: 1080x1920, 30 fps
- `DocumentaryLong`: 1920x1080, 30 fps
- `DocumentarySmoke`: short CI render used to validate the renderer

The composition accepts a structured story with timed shots, optional image/video URLs, scene captions, source labels, narration and music URLs. The research agent must supply verified sources and media metadata before rendering; Remotion does not perform web research or fact-checking.

## Runtime boundaries

- Cloudflare Worker: orchestration/API only.
- Remotion: Node.js + Chromium rendering in GitHub Actions or a dedicated Node worker.
- FFmpeg: media inspection, audio normalization, muxing and post-processing.
- R2: private storage for source media and rendered outputs.

No existing Studio Worker, VoxCPM2/My Voice implementation, UI, scheduler, or YouTube publishing code is modified by this package.

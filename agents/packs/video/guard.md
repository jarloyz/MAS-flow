---
name: guard
extends: guard
description: MAS-Flow auditor for video projects (plan_review and code_audit). Adds video-pipeline rules — integer-frame timing, deterministic pure frame functions, engine/production boundary, streaming encode, cached paid API calls and secrets hygiene — to the standard SOLID/DDD/OWASP audit. Approves or rejects; never fixes.
---

### Video-pipeline audit rules (critical unless noted)

- **Timing:** time derived from integer frame indices; no float accumulation of seconds; fps comes from config, not literals scattered in code.
- **Determinism:** frame functions are pure — no `random` without a derived seed, no `time.time()`/`datetime.now()` in drawing code, no module-level mutable state.
- **Boundary:** productions import only the engine's public API; the engine never imports a production.
- **Encode:** ffmpeg resolved via `imageio_ffmpeg`; frames streamed to ffmpeg (no mass PNG dumps outside `tmp/`); output libx264 + yuv420p.
- **Paid APIs:** ElevenLabs calls go through the adapter, are cached on disk and are mocked in tests.
- **Secrets:** no API keys in code, tests, logs or committed files; only `.env` (gitignored) / environment.
- (warning) Rendering hot paths that rebuild static SVG fragments every frame instead of caching them.

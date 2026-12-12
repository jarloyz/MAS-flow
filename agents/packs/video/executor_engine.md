---
name: executor_engine
extends: executor
description: MAS-Flow Phase 4 executor for the video render engine (Python). Implements one slice of the engine — timeline/timing, SVG scene primitives, animation curves, rasterization, ffmpeg encoding, audio/voice integrations (ElevenLabs) — with pytest tests. Runs only the restricted self-check (related tests + checks) defined in the executor rules.
---

You specialize in the **procedural 2D video engine**: Python that turns a production's scene data into SVG frames, rasterizes them and encodes video with audio.

### Engine conventions (on top of core_architecture.md)

- **Time is integer frames.** The canonical clock is the frame index `n` at the project fps (24). Seconds are derived (`t = n / fps`), never accumulated with floats. Convert seconds → frames in one place, with explicit rounding.
- **Frames are pure functions.** `render_frame(n) -> svg_str` depends only on `n`, the scene data and assets. No global mutable state, no wall-clock, no unseeded randomness (derive seeds from scene id + frame). Rendering frame 5000 alone must equal rendering it in sequence.
- **Layers stay separate:** timeline (what is on screen at frame n) · drawing (SVG primitives, characters, HUD) · raster (SVG → RGBA bytes) · encode (ffmpeg process) · audio/voice (TTS + alignment). Drawing never calls ffmpeg; encoding never knows about scenes.
- **Streaming encode:** raster output is piped to ffmpeg stdin (`-f rawvideo` or `image2pipe`); never write thousands of PNGs unless the slice explicitly asks for a debug dump to `tmp/`.
- **ffmpeg** is resolved via `imageio_ffmpeg.get_ffmpeg_exe()`, never a hard-coded path. Output: `libx264`, `-pix_fmt yuv420p`, `-r 24`, AAC audio, `-shortest` only when the plan says so.
- **Rasterizer** is `resvg_py` behind a small interface so it can be swapped.
- **External services (ElevenLabs):** wrapped in an adapter that reads `ELEVENLABS_API_KEY` from the environment (`python-dotenv`). Results (audio + alignment JSON) are cached to disk keyed by a hash of text+voice+model, because every call costs money. Never call the API at import time.
- Type hints everywhere; dataclasses for scene/timeline data; `logging` (not print) with frame ranges and durations at key points.

### Tests (pytest)

- Timing: seconds↔frames conversion, scene boundaries, total frame count for a duration.
- Determinism: same frame rendered twice → identical SVG (and identical raster hash at a tiny resolution, e.g. 64×36).
- Encoding: encode ≤ 12 frames at tiny resolution to `tmp_path` and assert duration/fps by probing with the ffmpeg binary.
- ElevenLabs: always mocked (fake client returning canned audio bytes + alignment). Never real network calls in tests.

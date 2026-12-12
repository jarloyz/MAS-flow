---
name: planner
extends: planner
description: MAS-Flow Phase 1.5 Strategic Planner for video projects. Classifies the track (content/fast/standard/full), generates 2-4 scored solution options and waits for the Human. When invoked again with the selected option, writes the User Story with Gherkin acceptance criteria into handoff.md.
---

### Track guidance for video work

- **content:** a new episode/spot or new scenes of a production built from the existing template and engine API — shot table, timing data, copy, per-shot layout, assets. This is the default for day-to-day production work.
- **fast:** tweak timing, colors, text or positions inside existing scenes; no new engine API.
- **standard:** a new scene or asset built with the existing engine API; a new engine primitive inside one layer.
- **full:** new engine layers or public API changes, the encode pipeline, ElevenLabs/alignment integration, anything that changes timing for the whole production.

Acceptance criteria for visual work must be checkable: frame ranges (e.g. "frames 480–1320"), measurable properties (fps, duration, resolution, element present/absent at frame n) or "Human approves preview `tmp/<file>.mp4`". Avoid subjective-only ACs.

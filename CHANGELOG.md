# Changelog

## Unreleased

- METHOD-10b: the architect reads only the areas of a split map that its task needs: `context_areas` is built by the orchestrator from `masflow.py context --files` (shared rule (f)), a refusal means every area with a log-safe line, and the executor, the fixer and the guard ignore a passed key.
- METHOD-RELEASE-1: `masflow.py release status [--json]` reports each project's release commit (states, pace per track, late cards, verdict `arrives` / `at risk` / `does not arrive: drop <IDs>`); new optional per-project `release` config block, validated by `masflow.py check`; design in `docs/releases.md`.
- METHOD-MAP-SPLIT: `masflow.py map-split <document> [--level N] [--plan FILE] [--apply]` prints a draft plan, dry-runs a plan and applies it archive-first for the product, functional and repository maps; the template denies agent edits of `areas_archive/*.original-*.md`; existing workspaces get the two deny entries only when the Human adds them to their own `masflow.config.json`.

## 0.9.0

EPIC-EVIDENCE: MAS-Flow decisions follow evidence (see `docs/evidence.md`).

- METHOD-4: `standard` is the default track; `threat_model` also runs on `standard` stories that touch a security surface; Manifesto principle 8.
- METHOD-4b: the `threat_model` trigger and the Security slice rule use one shared list of security surfaces.
- METHOD-5: architect specs are contracts plus tests, and the total plan budget is stated in KB.
- METHOD-6: `docs/evidence.md`, Manifesto principles 9 and 10, `VERSION` and this changelog.
- METHOD-7: product-workspace evidence (mudrais, estudio_video) in `docs/evidence.md`, `code_audit` erratum reconciled, mutation reading withdrawn, Manifesto principle 10 reworded.
- Full suite per slice, opt-in (`tests.full_per_slice`, default false).

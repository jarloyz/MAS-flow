# Changelog

## 0.9.0

EPIC-EVIDENCE: MAS-Flow decisions follow evidence (see `docs/evidence.md`).

- METHOD-4: `standard` is the default track; `threat_model` also runs on `standard` stories that touch a security surface; Manifesto principle 8.
- METHOD-4b: the `threat_model` trigger and the Security slice rule use one shared list of security surfaces.
- METHOD-5: architect specs are contracts plus tests, and the total plan budget is stated in KB.
- METHOD-6: `docs/evidence.md`, Manifesto principles 9 and 10, `VERSION` and this changelog.
- METHOD-7: product-workspace evidence (mudrais, estudio_video) in `docs/evidence.md`, `code_audit` erratum reconciled, mutation reading withdrawn, Manifesto principle 10 reworded.
- Full suite per slice, opt-in (`tests.full_per_slice`, default false).

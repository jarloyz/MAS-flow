# Classifier — design

Status: draft design, not built, not committed. Written 2026-12-12 from a Bajo los Titanes session. It will be added as a note to `MASFLOW-CARD-LIFECYCLE` (mudrais board) once `MASFLOW-PLAN-PROMOTE` closes; review this draft against how PLAN-PROMOTE ended before that.

Related cards (mudrais board): `MASFLOW-CARD-LIFECYCLE` covers the same problem from the closing side (one `<STORY>-FOLLOWUPS` card per story, `closes:` list, `/masflow triage`, planner backlog linking in its item 6); this design adds sizing that decides whether the architect runs, dependency ordering, footprints from the maps and batch runs. `MASFLOW-PLAN-LANES` computes a conflict graph between prepared plans (writes ∩ writes, writes ∩ reads); the footprint overlap of §6 should share that code.

## 1. Problem

Every story pays a fixed cost whatever its size: planner (two runs, opus), researcher, the story-close gates (security, guard, tester) and the documenter; `full` stories add the architect (the most expensive agent: 28% of agent time, ~46k output tokens per run in `masflow.py stats`, 2026-12-12) and both plan reviews.

Meanwhile every story leaves remnants: gate findings, residual risks and ideas become one card each. On 2026-12-12 the Bajo los Titanes Inbox held 28 cards, about 15 of them remnants, several touching the same files (for example `PlayerTuning` and the camera in BLT-13 and BLT-25; the titan and sky tests in BLT-28, BLT-29 and BLT-31). Run one by one, each pays the full fixed cost; run apart, the architect designs a change that the next card will redo.

Running planning in parallel (the planning lane) saves wall-clock time, not quota, and its plans go stale when the live story changes the code they read. The lever is fewer, larger, coherent stories.

## 2. Goals and non-goals

Goals:

- Every idea and remnant is grouped with what it couples to before it costs a model run.
- The order of work is known before any planner or architect runs, and it never puts a card before one it depends on.
- The size of a group decides how much design it gets: small groups skip the architect and the planner's options.

Non-goals: ordering slices inside a story (the architect's job); estimating time; replacing the Human's decision on priorities (the classifier proposes, the Human approves).

## 3. Concepts

**Entrada.** A new board section above Inbox for raw, unclassified text. Writing there costs nothing. Ideas from the Human, remnants from the documenter at story close and findings from gates land there.

**Footprint (huella).** What a card would touch: its capability (`cap:`) and the files or functions (`files:`). Derived from `repository_map.md`, `functional_map.md` and `product_map.md`, never from searching code.

**Group (grupo).** Cards whose footprints overlap, or that only make sense together. A group becomes one story. One slice may close several cards when they touch the same 3-4 files.

**Two scores, never mixed:**

| Score | Question | Decides |
|---|---|---|
| Size (`tamaño: S/M/L`) | How much design does the group need? | track, architect or not, epic split |
| Priority (`prio: 1..n`) | What goes first among the unblocked groups? | board order |

**Dependencies are a constraint, not a score.** `after:` and `bloquea:` build a graph; the order is a topological sort of it, and priority only breaks ties among groups that are free to start. A cycle is an error for the Human.

Card fields added (existing `cap:`, `track:`, `after:` stay):

```
· grupo: <name> · tamaño: S|M|L · prio: <n> · bloquea: <IDs> · files: <paths or globs> · clasificado: <YYYY-MM-DD>
```

The card ID is a stable name; it never implies order. The board order is the order.

## 4. Size rubric

| Size | Criteria (of the whole group) | Track | Plan |
|---|---|---|---|
| S | Tests, copy, config or a local fix; no new class or contract; ≤ 4 files | `fast` | no planner; the orchestrator writes `slice-1.md` from the footprint and the cards' text |
| M | One bounded context, ≤ 2 domain files, pattern exists in the code | `standard` | planner Step 2 directly (no options); researcher starts from the footprint; 1 slice |
| L | New contracts, cross-context, security surface, or needs design | `full` | planner with options → researcher → architect → guard ∥ security, ≤ 6 slices |
| > L | More than 6 slices | epic | the classifier splits it into ordered stories |

## 5. Priority rubric

Applied only among unblocked groups, in this order: number of cards it unblocks (transitively); project phase (foundations before cut before polish); Human-pinned cards; value named in the card; age. Every group carries a one-line reason.

## 6. Components

**`masflow.py intake`** (script, no model). Reads `board.md`; returns JSON: the cards of Entrada and the open columns, the dependency graph, cycles, footprint overlaps between cards that have `files:`, and the cards without `clasificado:`.

**`classifier` agent** (sonnet; tools: Read). Input: the intake JSON plus the three maps and `lessons.md`. It never searches code. Output in `data`: per card its footprint, group, size, dependencies it infers (with the text that implies them), priority and reason; merges (card absorbed into another, as a `· absorbe <ID>` note); remnants that should not be cards (see §8). Returns `needs_info` with the area names when a footprint cannot be derived from the maps; the orchestrator then runs `researcher` mode `survey` for those areas only and calls the classifier again.

**`masflow.py intake --apply <proposal.json>`** (script). Validates the proposal (no cycle, no card before what blocks it, no card text lost: full text archived in `board_archive/` before any card is shortened or merged), shows the new order, and only after the Human's approval rewrites Ready and Inbox.

## 7. Command and triggers

`/masflow classify` runs: `intake` → `classifier` → one Human question (approve | adjust | pin a card) → `intake --apply`.

Triggers:

- After `archive-story`, when Entrada is not empty: the orchestrator proposes it (one line), since this is where remnants are born.
- `/masflow <card>` on a card without `clasificado:` refuses to start and runs `classify` first.
- Whenever the Human asks, e.g. after a batch of ideas.

Cost: one sonnet call per batch, plus a survey only for unmapped areas.

## 8. Changes to existing roles

- **Planner:** stops assigning the track and splitting epics (the classifier did). Writes options only for size L; for M it writes the story and criteria directly.
- **Documenter:** at story close writes remnants to Entrada, not as Inbox cards.
- **Guard and security:** findings marked optional or low go to a per-capability debt list (`product_map.md`, under the capability) instead of a card. The classifier pulls debt into a group only when the group touches those files.
- **Researcher (story):** starts from the group's footprint. When the real footprint differs (a file outside it, a missing dependency), it returns `needs_human` naming the gap: the group goes back to `classify` instead of growing silently.
- **Orchestrator:** new `classify` command and the triggers above; the `fast` track's slice spec is copied from the footprint.
- **Board header and `hygiene`:** the Entrada section, the new fields, and a rule that an open card in Ready has `clasificado:`.

## 9. Relation to the planning lane

With groups sized and ordered, planning ahead matters only for L groups: S and M groups start without the architect. The planning lane (`MASFLOW-PLAN-AHEAD`, `MASFLOW-PLAN-PROMOTE`) is the path for an L group whose footprint does not overlap the live story; the classifier's order says which group that is.

## 10. Acceptance

The first run classifies the current Bajo los Titanes Inbox. Expected result (from a manual pass on 2026-12-12), roughly 10 groups from 28 cards: player (BLT-13, BLT-25, BLT-11), composition root (BLT-3c, BLT-14, BLT-30), titan and sky tests (BLT-28, BLT-29, BLT-31), test pipeline (BLT-15, BLT-16, BLT-18), data tests (BLT-21, BLT-23), git remote (BLT-19, BLT-34, CHECK-1), Human play session (BLT-20, BLT-33, BLT-4); only 2-3 groups of size L.

## 11. Open questions

- How it splits with `MASFLOW-CARD-LIFECYCLE`: one epic with both, or the classifier as a later story of that epic.

- Where the debt list lives if a capability is not mapped yet (`NEW-...`).
- Whether `intake --apply` may reorder a pinned card's dependencies (proposal: no; it reports the conflict).
- Whether the classifier's size can be overridden by the planner when the story turns out bigger (proposal: only by sending it back to `classify`).

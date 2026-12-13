# Classifier — design

Status: draft design, not built. Written 2026-12-12 from a Bajo los Titanes session (PR #9), revised the same day after two trial runs (§10), with a card storage and index proposal (§11) and with enrichment by cheap agents before classifying (§6). It will be added as a note to `MASFLOW-CARD-LIFECYCLE` (mudrais board) once `MASFLOW-PLAN-PROMOTE` closes; review this draft against how PLAN-PROMOTE ended before that.

Related cards (mudrais board): `MASFLOW-CARD-LIFECYCLE` covers the same problem from the closing side (one `<STORY>-FOLLOWUPS` card per story, `closes:` list, `/masflow triage`, planner backlog linking in its item 6); this design adds sizing that decides whether the architect runs, dependency ordering, footprints from the maps and batch runs. `MASFLOW-PLAN-LANES` computes a conflict graph between prepared plans (writes ∩ writes, writes ∩ reads); the footprint overlap of §6 should share that code.

## 1. Problem

Every story pays a fixed cost whatever its size: planner (two runs, opus), researcher, the story-close gates (security, guard, tester) and the documenter; `full` stories add the architect (the most expensive agent: 28% of agent time, ~46k output tokens per run in `masflow.py stats`, 2026-12-12) and both plan reviews.

Meanwhile every story leaves remnants: gate findings, residual risks and ideas become one card each. On 2026-12-12 the Bajo los Titanes board held 32 open cards, about 15 of them remnants, several touching the same files (for example `PlayerTuning` and the camera in BLT-13 and BLT-25; the titan and sky tests in BLT-28, BLT-29 and BLT-31). Run one by one, each pays the full fixed cost; run apart, the architect designs a change that the next card will redo.

Running planning in parallel (the planning lane) saves wall-clock time, not quota, and its plans go stale when the live story changes the code they read. The lever is fewer, larger, coherent stories.

## 2. Goals and non-goals

Goals:

- Every idea and remnant is grouped with what it couples to before it costs a model run.
- The order of work is known before any planner or architect runs, and it never puts a card before one it depends on.
- The size of a group decides how much design it gets: small groups skip the architect and the planner's options.

Non-goals: ordering slices inside a story (the architect's job); estimating time; replacing the Human's decision on priorities (the classifier proposes, the Human approves).

## 3. Concepts

**Entrada.** A new board section above Inbox for raw, unclassified text. Writing there costs nothing. Ideas from the Human, remnants from the documenter at story close and findings from gates land there.

**Footprint (huella).** What a card would touch: its capability (`cap:`) and the files or functions (`files:`), with the commit it was read at (`huella: <sha>`). Cheap agents fill it before the classifier runs (§6, Enrichment): the documenter for the remnants it writes, the researcher in one batch call for the rest. The classifier itself never searches code; it reads the footprints. A card without `cap:` gets one from the classifier.

**Phase (fase).** The project's stage a card belongs to (e.g. foundations, cut, polish). The classifier assigns it when the card has none. A card without a phase that blocks nothing goes after the foundations.

**Group (grupo).** Cards whose footprints overlap **within the same phase**, or that only make sense together. A group becomes one story. One slice may close several cards when they touch the same 3-4 files. Cards that share files across phases are not grouped: the dependency order sequences them instead (trial: BLT-13 foundations, BLT-25 scale and BLT-11 polish share the player files, and together would exceed 6 slices).

**Human session.** Cards an agent cannot do (`owner: Humano`: a play session, a remote to configure, assets to bring) are grouped as Human sessions, never as stories, and listed apart from the story order.

**Card states the classifier recognises:**

| State | Meaning | Classifier output |
|---|---|---|
| open | ready to be grouped | group, size, priority |
| `espera: humano` | the agent part needs input from the Human first (e.g. notes after a play session) | split: a Human session, then the agent card `after:` it |
| `espera: <condition>` | only exists if a condition holds (e.g. "if the bug persists after BLT-35") | kept out of the order until the condition is resolved |
| done, not closed | the card says the work is done (a commit, "falta mover a Done") | proposed for closing with the quoted evidence |
| debt | optional or low finding (§8) | moved to the capability's debt list |

**Two scores, never mixed:**

| Score | Question | Decides |
|---|---|---|
| Size (`tamaño: S/M/L`) | How much design does the group need? | track, architect or not, epic split |
| Priority (`prio: 1..n`) | What goes first among the unblocked groups? | board order |

**Dependencies are a constraint, not a score.** `after:` and `bloquea:` build a graph; the order is a topological sort of it, and priority only breaks ties among groups that are free to start. A cycle is an error for the Human. Inferred dependencies carry the quoted card text that implies them. With WIP 1, a footprint overlap between two groups does not force an order by itself; it matters for the planning lane.

Card fields added (existing `cap:`, `track:`, `after:`, `fase:` stay):

```
· grupo: <name> · tamaño: S|M|L · prio: <n> · bloquea: <IDs> · files: <paths or globs> · huella: <short sha> · espera: humano|<condition> · toca: config · clasificado: <YYYY-MM-DD>
```

`toca: config` marks a card that edits a file only the Human may approve (e.g. `masflow.config.json`), so the orchestrator asks before the story starts, not during execution.

The card ID is a stable name; it never implies order. The board order is the order.

## 4. Size rubric

| Size | Criteria (of the whole group) | Track | Plan |
|---|---|---|---|
| S | Tests, copy, config or a local fix; no new class or contract; ≤ 4 files | `fast` | no planner; the orchestrator writes `slice-1.md` from the footprint and the cards' text |
| M | One bounded context with an existing pattern, **or** several contexts touched only through data or numbers (defs, `.tres`, tuning values) with no new contract | `standard` | planner Step 2 directly (no options); researcher starts from the footprint; 1 slice |
| L | A new contract or interface, a new capability, a security surface, or a design choice between real alternatives | `full` | planner with options → researcher → architect → guard ∥ security, ≤ 6 slices |
| > L | More than 6 slices | epic | the classifier splits it into ordered stories |

Crossing bounded contexts is not by itself a reason for L (trial: BLT-25 adjusts numbers in three contexts and came out L under the first rubric).

## 5. Priority rubric

Applied only among unblocked groups, in this order:

1. Number of cards it unblocks (transitively).
2. Rework avoided: a group that changes values or contracts other open groups depend on goes before them, even without a declared `after:` (trial: world scale before the phase-1 content whose numbers it changes).
3. Project phase (foundations before cut before polish).
4. Human-pinned cards.
5. Value named in the card.
6. Age.

Every group carries a one-line reason naming the rule that placed it.

## 6. Components

**`masflow.py intake`** (script, no model). Reads `board.md`; returns JSON: the cards of Entrada and the open columns, the dependency graph, cycles, footprint overlaps between cards that have `files:`, the cards without `clasificado:`, cards whose text matches a done marker ("falta mover a Done", a commit sha with "hecho"), and for each card the path of its `board_archive/<ID>.md` when one exists, linked or not.

**Enrichment (cheap agents fill the footprint first).** Grouping is only as good as the footprints: the prototype (§11) groups well on `files:` and poorly on prose, worst across languages. So the expensive steps read footprints that cheap agents wrote:

| When | Agent | What it writes | Extra cost |
|---|---|---|---|
| Story close (Phase 6) | documenter (sonnet) | every remnant card it writes to Entrada carries `cap:`, `files:` and `huella:`, taken from the story diff it already holds | near zero |
| An idea arrives | nobody | the raw text, in Entrada | zero |
| `/masflow classify`, before the classifier | researcher (haiku), mode `footprint` | one call for **all** cards that lack `files:` or whose `huella:` is older than the files they name changed: 2-5 paths or functions per card, from the maps first, grep only for what the maps miss | one cheap call per batch |
| Phase 2 of the story | researcher (story) | starts from the group's footprints and refreshes them (`git diff <huella>..HEAD` on those files) instead of searching from scratch | lower than today |

Rules:

- Batch, never per idea: an agent call has a fixed start-up cost, so ten cards cost about what one does, and many ideas are merged or dropped before anyone works on them.
- The researcher returns data only; `intake --apply` writes the fields, so the board keeps one writer path. Mode `footprint` returns `{card, cap, files, confidence, why}` per card and `unknown` instead of guessing; an `unknown` card stays in Entrada for the Human.
- A footprint is a hint, never a plan: the story researcher revalidates it against `huella:` and returns `needs_human` when the real footprint differs (§8).

**`classifier` agent** (sonnet; tools: Read). Input: the intake JSON (with the enriched footprints) plus the three maps and `lessons.md`. It never searches code. Output in `data`: Human sessions; per card its footprint, phase, capability when missing, group, size, state, dependencies it infers (with the text that implies them), priority and reason; merges (card absorbed into another, as a `· absorbe <ID>` note); cards to close with evidence; cards to move to debt. Returns `needs_info` with the area names when a footprint is still `unknown` after enrichment and the maps do not cover it; the orchestrator then runs `researcher` mode `survey` for those areas only and calls the classifier again.

**`masflow.py intake --apply <proposal.json>`** (script). Validates the proposal (no cycle, no card before what blocks it, no card text lost: full text archived in `board_archive/` before any card is shortened or merged), shows the new order, and only after the Human's approval rewrites Ready and Inbox.

## 7. Command and triggers

`/masflow classify` runs: `intake` → `researcher` mode `footprint` (only if some card lacks a fresh footprint) → `classifier` → one Human question (approve | adjust | pin a card) → `intake --apply`.

Triggers:

- After `archive-story`, when Entrada is not empty: the orchestrator proposes it (one line), since this is where remnants are born.
- `/masflow <card>` on a card without `clasificado:` refuses to start and runs `classify` first.
- Whenever the Human asks, e.g. after a batch of ideas.

Cost: at most one haiku call (enrichment) and one sonnet call per batch, plus a survey only for areas still unknown (trial: ~66k tokens, 6 tool calls, under 2 minutes for 32 cards).

## 8. Changes to existing roles

- **Planner:** stops assigning the track and splitting epics (the classifier did). Writes options only for size L; for M it writes the story and criteria directly.
- **Documenter:** at story close writes remnants to Entrada, not as Inbox cards, each with `cap:`, `files:` and `huella:` from the story diff (§6, Enrichment).
- **Guard and security:** each finding they want tracked carries an explicit severity; findings marked `optional` or `low` are written as `· deuda: <CAP-ID>` and go to a per-capability debt list (`product_map.md`, under the capability) instead of a card. The classifier never guesses "optional" from prose; it pulls debt into a group only when the group touches those files.
- **Researcher (mode `footprint`, new):** batch footprints for cards without one (§6). Read-only, haiku, maps first.
- **Researcher (story):** starts from the group's footprint and refreshes it from `huella:` to HEAD. When the real footprint differs (a file outside it, a missing dependency), it returns `needs_human` naming the gap: the group goes back to `classify` instead of growing silently.
- **Orchestrator:** new `classify` command and the triggers above; the `fast` track's slice spec is copied from the footprint; asks the Human before starting a card marked `toca: config`.
- **Board header and `hygiene`:** the Entrada section, the new fields and states, and a rule that an open card in Ready has `clasificado:`.
- **Maps (documenter, mode `map`):** must cover tooling and engine configuration too (scripts, config files, engine settings, camera and render pipeline), or every card touching them triggers a survey (trial: the camera, Jolt settings, render/LOD and `masflow.py` were not derivable).

## 9. Relation to the planning lane

With groups sized and ordered, planning ahead matters only for L groups: S and M groups start without the architect. The planning lane (`MASFLOW-PLAN-AHEAD`, `MASFLOW-PLAN-PROMOTE`) is the path for an L group whose footprint does not overlap the live story; the classifier's order says which group that is.

## 10. Trial run (2026-12-12, Bajo los Titanes)

A sonnet agent followed the first version of this design, read-only, over the board and maps of Bajo los Titanes.

Result: 32 open cards → 15 agent groups + 4 Human sessions, 1 card to close (done, not moved), 2 to debt, 3 merges already written in the cards. Five groups came out L plus one epic; the manual pass had expected about 10 groups and 2-3 L.

Why fewer merges than expected: the trial kept phases apart (now the rule in §3). Why more L groups: the first rubric sent every cross-context change to L (fixed in §4). The 13 design gaps it reported are folded into §3-§8; the rest are open questions in §11.

A second run with the revised design (same day) confirmed both fixes: no group spans two phases, BLT-25 came out M (architect runs in the foundations phase: 3 → 2). It also showed that the first run's debt list was a guess from prose: under §8, BLT-17 ("cuando existan presets") is `espera: <condition>`, and BLT-23 ("opcional") is debt pulled into the data-tests group. Some sizes changed between runs without a rule change (BLT-5 M → L, BLT-6 L → M): model variance, which is why §6 keeps every mechanical decision in the script.

Acceptance for the built version: on the same board, the Human sessions, the close of BLT-32, the merges (BLT-14 and BLT-30 into BLT-3c, BLT-34 into BLT-19), the conditional cards (BLT-17, IDEA-36) and the debt (BLT-31; BLT-23 pulled into BLT-21) match; no group spans two phases; data-only cross-context groups come out M; two runs give the same groups and order.

## 11. Card storage (prerequisite)

The classifier needs fields, not prose, and the single `board.md` does not scale: in mudrais it is 218 KB (about 600 cards) plus 710 files in `board_archive/`; every agent that reads it pays that size, a text edit can lose content (hence the snapshot and the `board_text_loss` hygiene rule), and two sessions that write it at once overwrite each other.

Proposal:

- **One file per card:** `.masflow/cards/<name>.md` (done cards in `cards/archive/`), where `<name>` is the card id when it is plain and a sanitised prefix plus a digest otherwise (`scripts/cardstore.py`). Front matter holds `id`, `title`, `status` (`inbox | ready | in_progress | blocked | done`) and the English fields `cap`, `track`, `epic`, `after`, `owner`, `next`, `review`; the classifier fields (`phase`, `group`, `size`, `prio`, `blocks`, `files`, `wait`, `sev`, `touches`, `classified`) are added in CARDS-3. Unknown keys and comments are kept byte for byte. The body holds the description and dated notes (`  - <day> <text>`), append-only. One lock per store root serialises every write, which is atomic and refuses symlinks; migrate is check-only. `masflow.py board` is the only writer of `.masflow/cards/`, inactive until CARDS-2 (`board.md` stays the source of truth).
- **Agents never edit card text.** Every change goes through `masflow.py board add | note | move | close | set | query`. Text cannot be lost by construction; archiving is moving the file to `cards/archive/`; `closes:` and the story close become `board close <ID> --evidence`.
- **`board.md` becomes a generated view** (`masflow.py board render`) for the Human, committed so it reads well on GitHub. Agents query only what they need (`board query --cap CAP-WORLD-01 --estado open --fields id,title,files`) instead of loading the whole board.
- **Migration:** a one-time `board migrate` splits `board.md` and folds each `board_archive/<ID>.md` into the card's history; `hygiene` checks that every old line is contained in some card.

Alternatives considered:

| Option | Why not as the source of truth |
|---|---|
| SQLite | binary in git: no readable diff, no merge between sessions. Used instead as the rebuildable index below, never committed. |
| One JSON/JSONL file | one large file again; concurrent sessions still collide. |
| An MCP server | another process to run, and only runtimes with MCP could use it; `masflow.py` already is the API. An MCP wrapper over the same commands can be added later. |
| A web tracker (GitHub Projects, Linear, Jira) | network and credentials inside every agent call, rate limits, slower than a file read; some projects run their pipeline without network. Acceptable as a one-way mirror for the Human's view (e.g. `board render` → GitHub Project), never as the source of truth. |

Prior art: Backlog.md (github.com/MrLesk/Backlog.md) uses the same model (one Markdown file per task in the repo, a CLI for agents, an optional MCP server and a web view); git-bug stores issues as git objects with bridges to GitHub, GitLab and Jira. Building it into `masflow.py` keeps MAS-Flow's own fields and gates and adds no npm dependency; whether Backlog.md's file format can be reused as-is is an open question.

### Index: reading stays small as the board grows

One file per card fixes writing, not reading: to group, the classifier would still read every open card, and that grows with the project. The rule is that **no agent reads the whole board**; it reads the new cards and, for each, a bounded set of related candidates.

```
.masflow/cards/<ID>.md      ← source of truth (git, readable, no collisions)
        │  masflow.py board index   (rebuilt from the files; gitignored)
        ▼
.masflow/index.sqlite
  cards   (id, estado, cap, fase, track, tamaño, prio, grupo, …)
  files   (card → file or glob)                          footprints
  edges   (card → card: after, bloquea, absorbe, miembro_de)   graph
  groups  (group or epic as a node of its own, with a summary)
  fts     (FTS5 full-text index of title, body and notes)
```

- **SQLite ships with Python**: no new dependency. The index is rebuilt from the card files (on demand, or when a file is newer than the index), so it never needs a merge; deleting it loses nothing.
- **The graph is the `edges` table.** Recursive SQL queries give the dependency order, cycles and how many cards each card unblocks transitively; no graph database is needed.
- **Groups are nodes.** Once a group exists, a new card is attached to it (`miembro_de`) instead of regrouping everything. The board is read as groups (tens), not cards (hundreds); a group's summary is what the classifier sees, not its members' text.

`masflow.py board candidates <ID> [--limit 10]` returns, as JSON, the cards and groups most related to a card, scored by: same capability, overlapping files (glob match), graph neighbours, and FTS5 relevance (BM25) of its text. The classifier then works in two modes:

1. **Incremental (default):** input = the new cards of Entrada + for each its candidates + the summaries of the groups those candidates belong to. Cost grows with the number of **new** cards, not the board size (mudrais: from 218 KB per read to a few KB per run).
2. **Full re-classification (rare, e.g. a backlog cleanup):** one classifier call per capability, in parallel, each seeing only that capability's open cards and groups.

Everything mechanical (footprint overlap, graph, cycles, done-not-closed detection, candidate scoring) stays in the script, which also reduces the run-to-run variance seen in §10.

Access: the CLI (`board query | candidates | group`, JSON output) works in every runtime; a thin MCP wrapper over the same commands is optional. Semantic search with embeddings is deferred: it needs a model or an API, and FTS5 plus footprints may be enough.

### Prototype results (2026-12-12)

A throwaway prototype (`experiments/cardproto/cards.py`, standard library only) migrated two real boards, read-only, built the index and answered `candidates`:

| | Bajo los Titanes | mudrais |
|---|---|---|
| cards migrated / board lines lost | 34 / 0 | 191 / 0 |
| open cards | 26 | 49 |
| index size, build time | 88 KB, instant | 736 KB, 0.02 s |
| one `candidates` query | 1 ms | 2 ms |

Findings:

1. **Structured cards give good candidates; prose-only cards do not.** With `after:`, `cap:` or a file in the text, the top results were right (BLT-25 → BLT-27, BLT-13; a new camera idea → BLT-25, BLT-13, BLT-4; a test file → BLT-28; `MASFLOW-CARD-LIFECYCLE` → the hygiene follow-ups, the gates epic, `MASFLOW-PLAN-PROMOTE`). Without them only weak signals remain. So the classifier's **first** step on a new card is to assign `cap` and `files` from the maps, and only then ask for candidates.
2. **A shared capability is a weak signal** when a capability holds many cards (9 of 26 in CAP-WORLD-01); it must weigh less than files and graph edges.
3. **Full-text search does not cross languages.** A Spanish idea against English mudrais cards ranked the two relevant cards 3rd and 4th, behind unrelated ones. Each workspace needs one card language, or embeddings later.
4. **The size problem is card length as much as card count.** mudrais has 191 cards (not ~600 any more, after the backlog cleanup) at ~1.1 KB each. Cards need a short title plus fields; history goes in dated notes that queries skip unless asked.
5. **Footprints need normalising:** test file ↔ code file (`sky_system_test` ↔ `sky_system`) and class name ↔ file (`PlayerTuning` ↔ `player_tuning.gd`); the prototype does both.

Order: card storage and index first, then the classifier on top of their fields and queries; all belong with `MASFLOW-CARD-LIFECYCLE`.

## 12. Open questions

- How it splits with `MASFLOW-CARD-LIFECYCLE`: one epic with both, or the classifier as a later story of that epic.
- Where the debt list lives if a capability is not mapped yet (`NEW-...`).
- Whether `intake --apply` may reorder a pinned card's dependencies (proposal: no; it reports the conflict).
- Whether the classifier's size can be overridden by the planner when the story turns out bigger (proposal: only by sending it back to `classify`).
- When to merge two adjacent S groups of different capabilities into one `fast` story (the trial kept them apart; a rule such as "same phase, ≤ 4 files together" would merge them).

Found in the second run, to settle when it is built:

- **Phase list as input.** Phases exist only in card text ("fase: 0 cimientos"). Each project needs a declared, ordered phase list (config or `product_map.md`) that the classifier reads.
- **Process cost in priority.** A card that removes recurring friction from the pipeline (CHECK-1: about 3 Human interruptions per story) ranks last under §5. Either add a rule "removes recurring pipeline cost" after rule 1, or rely on rule 4 (Human pin).
- **Severity field and migration.** §8 forbids guessing severity, but existing cards say "opcional" or "residual" in prose. Add `sev: low|med|high` to cards and a one-time migration that maps the old prose, reviewed by the Human.
- **Provisional size.** The agent part of an `espera: humano` card cannot be sized before the Human's input (BLT-4, BLT-12): allow `tamaño: ?` that blocks the start until classified again.
- **Enrichment threshold.** When the batch is large (e.g. a first run over 200 cards), split the `footprint` call per capability so each call reads one map area; and whether a footprint older than N stories is refreshed even if its files did not change.
- Minor: whether `after: <story>` of an epic means the closed story or the whole epic; whether two same-phase cards where one is `after` the other may be grouped; whether migrating existing behaviour to an existing pattern counts as a "new capability"; which files besides `masflow.config.json` count for `toca: config` (engine project file, MAS-Flow scripts).

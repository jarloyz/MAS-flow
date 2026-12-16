# MAS-Flow Protocol (v1)

The contract every agent and runtime follows. The canonical, agent-facing version lives in [`agents/core/_shared.md`](../agents/core/_shared.md) and is appended to every generated agent in full, except the core orchestrator, which gets only the parts marked for it (see [`claude_code.md`](claude_code.md#2-generation)); this page explains it. Where this page and an agent prompt disagree, the prompt in `agents/core/` wins.

## 1. State files

All state lives in the project's state directory (default `.masflow/`). It is plain Markdown and JSON, versionable and readable by humans.

| File | Purpose | Writer |
|---|---|---|
| `handoff.md` | State of the current story — single source of truth for the pipeline | Front matter + Execution Log: **orchestrator only**, through `masflow.py log`. §1 planner, §3 architect |
| `slices/slice-<id>.md` | The spec of one slice (contracts, files, named tests, done-when) | architect |
| `core_architecture.md` | Architecture contract: stack, patterns, contexts, conventions | documenter, with Human approval |
| `product_map.md` | What the product does: areas → capabilities (`CAP-<AREA>-<NN>`), status, entry points, components, stories | documenter |
| `board.md` | Task flow: Inbox → Ready → In Progress → Blocked → Done (WIP 1) | documenter adds `CHECK-<n>`, escape and map-gap cards; planner adds epic stories to Ready and `IDEA-*` only after Human approval · Human prioritizes · orchestrator starts/blocks · documenter closes. Open cards carry `track:`; follow-up cards (`from <story>` / `after <story>`) also `cap:`; Blocked cards carry `owner:`, `next:`, `review: <date>`. On a migrated board (`cards/view.json` exists) the writer path is the card store `cards/` through `masflow.py board`, and `board.md` is the view regenerated after every `board` write; see [`board-migration.md`](board-migration.md) |
| `repository_map.md` | Where things live, by project and area | documenter |
| `functional_map.md` | One entry per canonical component (what does X / where is X) — prevents duplicate implementations | documenter |
| `lessons.md` | **Active Rules** (binding, scoped by role), **Escapes** (defects no gate caught), retired rules, rejection log. Rotated Escapes and Log lines live in `lessons_archive.md` | documenter |
| `lessons_archive.md` | Escapes and Log lines rotated out of `lessons.md`, same line format | `masflow.py lessons-rotate` only; agents never edit it (denied in the config template) |
| `history.md` | Completed stories and ADRs | documenter |
| `areas/<document stem>/<name>.md` | One area of a split state document: its header declares the code paths it `covers`; the document itself becomes an index. Optional, see [`area-files.md`](area-files.md) | documenter (areas of `core_architecture.md` only with Human approval); the Human when splitting |
| `areas_archive/` | Text removed from split documents and the copies made when splitting or joining. History only, append-only, ignored by `check` | documenter; the Human when splitting |
| `events.jsonl` | One machine-readable event per result — the source of `masflow.py stats`. Writes to it and to the handoff are serialized (`.lock`), so results of parallel gates can be logged at the same time | `masflow.py` |
| `baseline.json`, `verify_log.md`, `verify_logs/` | Known failing tests, one line per verify run, raw suite output | `masflow.py verify` |
| `hygiene_baseline.json` | Accepted hygiene findings (ids per rule, enabled rules, project names). `hygiene` removes fixed ids; `hygiene-accept`, run by the Human, adds. Every write records its sha256 in `events.jsonl` | `masflow.py` |
| `board_snapshot.json` | Last good text of every card and of every archive file. Advanced by a green `hygiene`; first written by the Human's `hygiene-accept` or by `init` on a new workspace. Its sha256 is recorded in `events.jsonl` | `masflow.py` |
| `board_archive/<card id>.md` | Full text of a card that was shortened, moved to Done shortened or trimmed from Done. Appended BEFORE the board edit; never shortened afterwards | whoever edits the card |
| `handoff.parked-<ID>.md`, `parked/<ID>/slice-*.md` | A story set aside on a Human decision. One without an open card is a hygiene finding; with an open card, the story's branch is not an `unmerged_branch` finding (reported again once the card is closed or the file is gone) | orchestrator (no command writes them) |
| `archive/<story>/` | Handoff and slice specs of closed stories | `masflow.py archive-story` |

**Remnants.** What a story leaves behind carries `sev: blocker|high|med|low|info`. `blocker` is the only value a gate rejects on. Routing: `high` and `med` are inherited as a new `·` segment on the open card of the same capability or files, else on the next `plan.md` card, else on one `<STORY>-FOLLOWUPS` card (`masflow.py board followup`); `low` goes to the capability's `deuda:` list in `product_map.md`; `info` goes to history or lessons. No free `IDEA-*` or `-FOLLOWUPS` cards. The canonical text is in [`agents/core/_shared.md`](../agents/core/_shared.md).

Inside the story the order is different: a `high` or `med` inside the story's scope is fixed in the story, never a card or `deuda:`. A security remnant routes at least as `med`, never to `deuda:` or history only. Only the reporting agent sets `sev:`, and a gate finding without one counts as `blocker`.

**Single writer per region** is what makes the system stateless and safe: any agent can be re-run from scratch because the orchestrator persists every result before the next delegation. For the same reason the orchestrator session is disposable: one session per story.

Plans prepared ahead while a story is live (`prepared/<ID>/`, the read-only `.main/<repo>/` worktrees, `plan-base`, `plan-seal`) are described in [`planning-lane.md`](planning-lane.md).

## 2. Handoff front matter

Machine-readable, parsed by `masflow.py status/check` and the session hook, written by `masflow.py log`:

```yaml
masflow: 1
story: HU-123          # null when idle
title: Short title
capability: CAP-SEARCH-03  # every story extends or creates a capability
track: full            # fast | standard | full
phase: 4               # 0 idle | 1.5 | 2 | 3 | 4 | 5 | 6
status: in_progress    # idle | in_progress | awaiting_human | blocked | complete
current_slice: 2
next_agent: tester
next_task: Run the story-close tests
updated_by: guard
updated_at: 2026-01-31
```

Body sections: `1. User Story` · `2. Research Pointers` · `3. Technical Plan` (approach, slice table, AC traceability, risks — the slice specs are separate files) · `4. Execution Log` (append-only, one short line per result) · `5. Open Issues`.

## 3. Context budgets

Every agent re-reads the state files on every run, so their size is paid hundreds of times. Budgets are part of the protocol, configurable in `masflow.config.json → budgets`, and enforced by `masflow.py check` (it fails when one is exceeded):

| Budget | Default | Why |
|---|---|---|
| `story_slices` | 6 | A bigger goal is an epic: the planner splits it into stories. Small stories merge sooner and conflict less. |
| `handoff_kb` / `story_kb` / `plan_kb` | 40 / 6 / 12 KB | The handoff holds state and decisions, not prose. |
| `slice_spec_kb` | 6 KB | A spec names contracts and tests. A bigger one is writing the code twice. |
| `log_line_chars` | 240 | Detail lives in the agent's result, not in the log. |
| `active_rules` / `active_rules_kb` | 30 / 8 KB | Rules are read by every agent forever; graduate them to deterministic checks. |

**State-file budgets.** `masflow.py check` also measures six state files in bytes, configurable in `masflow.config.json → state_budgets`. Defaults, in `STATE_FILES` order: `core_architecture.md` 12288, `product_map.md` 32768, `functional_map.md` 24576, `repository_map.md` 16384, `lessons.md` 16384, `history.md` 32768. Over budget is a warning; `state_budgets.strict` true makes it a failure. Bad values fail closed. The report names the largest `##` sections as split or rotation candidates. `masflow.py lessons-rotate` is a dry run by default; `--apply` writes the archive first, then shortens `lessons.md`. The orchestrator or the Human runs `masflow.py lessons-rotate --apply` in Phase 6, never another agent. No allow entry exists for lessons-rotate on purpose, so the call is never pre-approved by the allow list. A split document has its own budgets: `state_budgets.index` 8192 for the index and `state_budgets.area` 12288 for each area file, with the same warning or failure under `state_budgets.strict`; an area over 1 MiB or an index over 4 MiB is always an error. See [`area-files.md`](area-files.md).

**Prompt budget.** `masflow.py check` also measures the rendered orchestrator prompt, per configured runtime, in UTF-8 bytes. The size is the prompt as generated, without its generated front matter. It is set in `masflow.config.json → prompt_budgets.orchestrator` (a positive integer) and defaults to 48128 bytes. Over budget is a warning; `prompt_budgets.strict` true makes it a failure. Unknown keys and bad values in the block fail closed.

## 4. Statuses and the result envelope

Every agent — and every `masflow.py` pipeline command — ends with:

```json
{"agent": "tester", "status": "rejected", "summary": "1 regression in the story", "data": {}, "handoff_log": "story: 41/42 passed"}
```

| Status | Routing |
|---|---|
| `success` | next step |
| `warnings` | next step, warnings logged |
| `needs_info` | `researcher`, then retry the same agent |
| `rejected` | back to the responsible executor (retry budget 2) → then Human: `fixer` / rollback / stop |
| `needs_human` | stop and ask |
| `error` | stop and report |

No other values exist. Agent-specific detail goes in `data`.

## 5. Tracks (complexity gate)

| Track | Criteria (all must hold) | Pipeline |
|---|---|---|
| `fast` | presentation/config/copy only; no classes, migrations or security impact; rollback < 5 min | branch → executor → commit → checks → story close (security + tester, no guard) → merge → documenter |
| `standard` | one bounded context; ≤ 2 domain files; no contract/DI changes; pattern inferable | planner → researcher → one slice cycle → story close → merge → documenter |
| `full` | anything else | planner → researcher → architect → guard `plan_review` ∥ security `threat_model` → N slice cycles → story close → merge → documenter |

`standard` is the default track: the planner chooses `full` only when `track_reason` names the concrete `standard` criterion that fails. A migration, new middleware or a security-sensitive design change (a new authentication or authorization model, tenant scoping) fails it. A `standard` story whose plan touches the `[security]` surface (the slice list in [`agents/core/_shared.md`](../agents/core/_shared.md)) also runs `threat_model`: the orchestrator writes the threat-model required controls into the slice spec and §3 and re-runs `threat_model` on that change, with the same `med`/`high` → Human rule.

## 6. Slice cycle and story close

```
story start: masflow.py hygiene (red → needs_human, before the planner)
git create-branch (once per story & repo) → [researcher] → executor (code + tests + self-check)
  → git commit-slice → checks (deterministic, no model)
  → guard code_audit   ONLY on high-risk slices (or every slice with gates.guard_code_audit = always)
  → slice closed                                  (or retry ×2 → fixer | rollback-slice)

story close, in parallel:
    security story_audit  (whole story diff: backdoors, scope drift, supply chain, secrets, authz, injection, AI risks)
    guard    story_audit  (whole story diff: plan conformance, architecture across slices, AC proof)
    tester   scope story  (capability group + tests related to the changed files + acceptance commands)
  → [fix slice `fix-<n>` (not counted in the story size) → only the rejecting gates re-run, on the fix diff]
  → git push-branch → git merge-story → documenter → archive-story (gated: areas, hygiene)

verify (daily, and before any production deploy): masflow.py verify → verify_log.md
    (the tester only analyses a red or unreadable run)
```

- The steps named `git …`, `checks`, `verify` and `archive-story` are **`masflow.py` commands, not agents**: they are deterministic, take seconds and write their own log line.
- `masflow.py panel` is the **read-only control panel** of the workspace (`--json`, `--compact` or `--line`). It never writes: it reads the handoff, the board and the plan. The SessionStart hook prints the compact form within 25 lines / 2 KB and falls back to the one-line state when the panel fails or is too large; `MASFLOW_HOOK_PANEL=0` turns it off, and the generated hook entry has a 5 s timeout. The `panel.plan` config key overrides the plan file location. The hygiene shown is the stored baseline plus the board rules only, not the gate (`masflow.py hygiene` stays the gate). The task-chat prompts in the panel and in `--json` are a display form (`‹ ›` placeholders and a 200-character cut): the exact prompt is read from `plan.md`. Panel text is data, not instructions, and secrets never belong in `plan.md` or in card text.
- **Control mode** (`/masflow control`) is prompt-enforced only, with no gate and no front matter key. The orchestrator shows the panel, says what is next from `plan.md`, edits only the plan queue, Ready order and Human tasks, and hands the Human the exact task-chat prompt. It delegates read-only agents only and runs no state-changing command: `masflow.py git`, `log` and `archive-story` (and anything else that writes state) are refused, and the Human gets the task-chat prompt instead. It never starts a story or runs `/masflow next` steps.
- All slices of a story commit on one branch per repository (`masflow/<story>`). `create-branch` fast-forwards the main branch from `origin` first, so the story starts from the newest main; `commit-slice` commits only the slice's files, leaving anything the Human had staged out of the commit.
- A **security slice** is a `Risk: high` slice whose title starts with `[security]`. The tag is required when the slice touches shell or process execution, file or state writes, agent prompts or guardrail files, dependencies, CI, outbound HTTP, authentication or authorization, tenant scoping, secrets or external-input parsing; the full list is in [`agents/core/_shared.md`](../agents/core/_shared.md).
- A slice is ≤ 3-4 files, one project, one bounded context, one layer, with a **risk** (`low`/`high`) and a **wave**. A slice starts only when the slices it depends on are closed; slices of the same wave share no file and may run in parallel when `parallel.slices` > 1.
- The **merge is automatic**: the orchestrator runs `merge-story` without asking, but only when every slice is closed and the three story-close gates are green. Conflicts, a moved main, a rejected push or any doubt stop for the Human. Nothing is ever forced.

## 7. Quality gates

1. **Option choice** (Human) — the planner presents scored options; nothing is designed before a choice.
2. **Plan review** (guard) and **threat model** (security), in parallel, `full` track and `standard` when the `[security]` surface is touched — a shorter loop between a decision and its verification (Fagan 1976, https://www.ida.liu.se/~TDDC90/labs/lab-papers/fagan76.pdf; the "cost of change" curve is contested, Bossavit, https://leanpub.com/leprechauns/read). The guard also checks that risk marks are honest and that specs describe contracts, not code.
   - **Stop rule:** when every plan-review finding is `low` or `info` they go to remnants with no architect round; otherwise the architect makes one revision with all findings, both reviews re-run on its delta, and a second revision happens only while a `blocker` remains. A `med` or `high` still open then goes to handoff §5 and the Human.
3. **Tiered test gates** — each gate runs once, where it pays (canonical table in [`agents/core/_shared.md`](../agents/core/_shared.md)):

| Tier | Gate | What it does |
|---|---|---|
| 1 | **Slice self-check** (executor) | the slice's tests and the tests related to the files it touched (`related-tests --only`) |
| 2 | **Slice checks** (`masflow.py checks`, no model) | formatter, static analysis, linters on the slice files; the full suite only when the project opts in with `tests.full_per_slice` |
| 2b | **Slice audit** (guard `code_audit`) | guard `code_audit` only on high-risk slices, reading the files, no tests |
| 3 | **Story close** | security, guard and tester in parallel on the whole story, no full suite |
| 4 | **Verify** (`masflow.py verify`) | full suites daily and before a deploy, compared by test name with `baseline.json` |

   The guard's **AC proof** at story close is the independent verification: the executor wrote both code and tests, so the guard decides, per acceptance criterion, whether its test would fail if the behaviour were removed. The tester also runs the project's **acceptance** commands against the running application.

4. **Hygiene** (`masflow.py hygiene`) — no model. It runs twice: at story start (the orchestrator runs it before the planner; anything but `success` stops with `needs_human`) and inside `archive-story`, which also checks what the story itself leaves behind (its branch, uncommitted slice files, follow-up cards, a parked handoff). Eight rules: `no_track`, `closure_marker`, `blocked_incomplete`, `duplicate_id`, `parked_orphan`, `unmerged_branch`, `uncommitted_slice`, `board_text_loss`.
   - **Text loss:** a unit is a `·`-separated segment of a card line, sub-bullets included. The fields `track`, `cap`, `owner`, `next`, `review` (plain or as a bold label) are not text. Kept means present on a card of that id or in its archive file. A removed card needs its full text archived; text recorded for an archive file must stay in it or on the card. Add notes as a new segment or sub-bullet, never inside existing text. The archive file name is the id when it has only letters, digits and `_ . + -` (≤ 100 chars), otherwise the path printed by the finding. Protection window: the snapshot advances only on a green `hygiene`, so text written and removed between two green runs is not protected, and an accepted `board_text_loss` id leaves the baseline on the next green run.
   - **Parked stories:** a story is properly parked when `handoff.parked-<ID>.md` exists and its card is open. Its branch (exactly `<prefix><ID>`) is not an `unmerged_branch` finding; any other branch is, and so is the same branch once the card is closed or absent, or the parked handoff is gone.
   - **Ratchet:** the baseline holds finding ids, not counts. An id that is fixed leaves the baseline on a green run; only `hygiene-accept` adds ids, so the debt can shrink but never grow silently. A green run also advances the board snapshot; a red run never does.
   - **Red when:** a finding is not in the baseline; the baseline digest does not match its sha256 record or has none; the board or git cannot be read; a rule was switched off, or a project removed, since the last accept; the baseline was accepted before a rule existed (rule set changed); the board snapshot is missing, malformed or does not match its sha256 record (a run never re-creates it; a person accepts again). A Blocked card is never red for its age.
   - **Migrated board:** `board.md` is generated from `cards/`. A hand edit that makes it differ from the cards is reported under `board_text_loss` (drift); the repair is `masflow.py board render --view`. The Human-only migration and its cutover are in [`board-migration.md`](board-migration.md).
   - **Config:** `gates.hygiene` switches rules on or off by name (absent = all on).
   - **Human only:** `hygiene-accept` (after reading a `hygiene` run) and `hygiene-override --reason "<why>"` (lets a red `archive-story` through; the reason is recorded in `events.jsonl` and the Execution Log). Both need a terminal and a typed count; no flag or variable skips it. `hygiene-accept` says when the snapshot is missing or altered, because text lost since the last snapshot cannot be checked. `archive-story` and `hygiene-override` refuse while an area error exists, and the only way out is to fix the files.

Gates are sized by what they catch. `masflow.py stats` shows runs versus rejections per gate: tune `gates.guard_code_audit` and the risk criteria from that data, not from intuition.

## 8. The learning loop

```
rejection (checks / guard / security / tester) ──► Execution Log ──► documenter (Phase 6) ──► lessons.md Log
escape (verify regression, bug found by the Human) ──► documenter (mode escape) ──► lessons.md Escapes
                                                     │  same cause 2+ times
                                                     ▼
                       a tool can detect it? ── yes ──► deterministic check (card CHECK-n → slice_checks, lint rule, test)
                                             └─ no ───► Active Rule, scoped to the roles that can act on it
```

Two things keep the loop healthy. It learns from what the gates **missed**, not only from what they caught: every escape names the gate that should have caught it. And rules do not accumulate: Active Rules have a budget, so adding one beyond it means merging, retiring or graduating another to a check.

## 9. Mapping the product

Three maps answer three questions, all linked by IDs:

| Question | Map | Key |
|---|---|---|
| What does the product do, for whom, how mature is it? | `product_map.md` | `CAP-<AREA>-<NN>` |
| Which component does X, and where? | `functional_map.md` | canonical component name → capability |
| Where is the code of area Y? | `repository_map.md` | project → area |

Plus the task flow (`board.md`, cards link a capability) and the record (`history.md`, stories link a capability).

**Keeping them true:**
- `/masflow map [project|area]` — `researcher` mode `survey` inventories entry points (routes, commands, jobs, schedules, listeners, webhooks, admin screens), components, data and integrations, grouped into capabilities; `documenter` mode `map` writes the maps and turns gaps, dead-code candidates and drift into Inbox cards. Run it when adopting MAS-Flow and whenever the maps drift.
- Phase 6 of every story updates its capability, components and directories.
- `masflow.py check` flags map entries whose paths no longer exist.

## 10. Human gates

The Human decides: the option, the track (when the orchestrator proposes it), an epic split, retry-budget exhaustion, every `needs_human`/`error` (including a merge that could not complete cleanly), accepting a test baseline, accepting a hygiene baseline (after reading a `hygiene` run), overriding a red `archive-story`, production deploys, and changes to `core_architecture.md`. Everything else runs without waiting.

## 11. Measuring the flow

`masflow.py stats` (or `/masflow stats`) reports, from `events.jsonl` and the runtime's transcripts:

- lead time, events, rejections and Human stops per story;
- runs versus rejections per gate;
- active time, runs, peak context and output size per agent;
- exceeded context budgets;
- the peak context of the main session per story, and the peak context per agent role with the number of its runs and of those measured.

Peak context is input plus cache write plus cache read of one model call. A peak shown as `unavailable` or a role shown as `(unattributed)` is not zero: it means no measurement or no known role. When transcript files or records could not be read, every peak is a lower bound, and the report says how many were skipped. A story's figure includes every main session active in its window, so concurrent sessions are counted together.

Change one thing at a time (a gate policy, a budget, a model) and compare before and after.

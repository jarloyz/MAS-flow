# Board migration: `board.md` to the `cards/` store

Guide for a consuming workspace that moves its task board from a hand-edited `board.md` to the card store (`.masflow/cards/`). After the migration `cards/` is the only writer path of the board and `board.md` is a view that `masflow.py board` regenerates after every write.

The migration is **Human-only**: an agent never runs it.

## 1. Preconditions

- MAS-Flow is updated in the workspace and the handoff is idle (no story in progress).
- `masflow.py hygiene` is green, so the board snapshot is verified. A red hygiene means the text of the board cannot be trusted: fix that first.
- The store is empty or holds only follow-up cards.
- The check-only run is green: `masflow.py board migrate` (without `--apply`) reports no problem.

## 2. The step

At a terminal, not from an agent session, run `masflow.py board migrate --apply`. It prints what it will move and asks you to type `MIGRATE <N>`, where `<N>` is the number of cards it counted. Anything else cancels the run; no flag or variable skips the question.

## 3. What is proven and what is written

Before the question, the command proves containment: every card of `board.md` is in the new store text, and nothing of the old text is lost. After you answer, and under the store lock, it checks again that `board.md` did not change while the question was open. A mismatch refuses the run.

It then writes the cards, `cards/view.json` (the marker of a migrated board), the regenerated `board.md`, a backup `board.pre-cards-<ts>.md`, the new board snapshot and one `board_migrate` event in `events.jsonl`.

## 4. Rollback (Human-only)

1. Delete `.masflow/cards/view.json`. The board is no longer migrated.
2. Restore `board.md` from `board.pre-cards-<ts>.md`.

The cards stay on disk and are inert without `view.json`. An agent never deletes `view.json`.

## 5. Leftovers of a refused or rolled-back apply

A refused apply (or one that rolled back) lists what it left in `data.leftovers`: an empty `cards/`, `.lock`, the backup and, after a crash, a `cards/<name>.tmp`. All of them are inert. Remove a stray `*.tmp`: it blocks the next apply. The backup and an empty `cards/` can be removed as well, but nothing needs them.

## 6. Cutover (Human-only, on `main` after the merge)

The deny rules exist only in the template until a person copies them. On `main`, after the MAS-Flow merge:

1. Add to the workspace config deny list:
   - `Bash(*masflow*board*migrate*--apply*)`
   - `Edit` and `Write` on `.masflow/cards/**`
   - `Edit` and `Write` on `.masflow/events.jsonl`
   - for migrated workspaces only: `Edit` and `Write` on `.masflow/board.md`
2. Run `masflow.py sync`.
3. Try the denied command once from an agent session and see it refused.

Do not edit the workspace config from an agent session.

## 7. Drift

If `board.md` differs from what `cards/` renders (a hand edit), `hygiene` reports it under `board_text_loss`. The repair command is `masflow.py board render --view`, which regenerates the view from the cards.

## 8. Residual risks

- An agent can still self-approve by bypassing the deny glob (quoting, variables, a pseudo-terminal, a direct `boardmigrate.apply` call). It is detected only after the fact: the `board_migrate` event and the tampering clause make it visible at `story_audit`.
- The deny rules protect nothing before the cutover.
- `events.jsonl` can be hard-linked: a deny rule on its path does not cover another name for the same file.
- A declined or missing confirmation writes no event, so a refused attempt leaves no trace.
- Regenerating the view compares the file and then replaces it; the window between the two is part of the CARDS-3 TOCTOU note.

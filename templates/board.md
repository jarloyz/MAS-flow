# Board

> The task flow of the workspace. Each card: `- [<ID>] <title> · cap: <CAP-ID> · track: <fast|standard|full|?> · <link to plan/doc>`.
> Cards move: Inbox → Ready → In Progress → Done (or Blocked). **WIP limit: 1 in progress** (the story in `handoff.md`).
> Who moves cards: the documenter adds `CHECK-<n>`, escape and map-gap cards to Inbox; the planner adds epic stories to Ready and `IDEA-*` cards only after Human approval; the Human prioritizes Inbox → Ready; the orchestrator moves Ready/Inbox → In Progress when a story starts and → Blocked when stuck; the documenter moves to Done in Phase 6.
> A goal too big for one story is an epic: the planner writes the first story and adds the rest to Ready with `· epic: <name>`.
> Every open card sets `track:` (a tentative `full?` is accepted, a bare `?` is not). A follow-up card (`from <story>` / `after <story>`) also sets `cap:`.
> Blocked cards carry `· owner: <who> · next: <action> · review: <YYYY-MM-DD>` (a past date is not an error).
> Story remnants carry `sev: blocker|high|med|low|info`; `high` and `med` are inherited as a new `·` segment on the open card of the same capability or files, else the next `plan.md` card, else one `<STORY>-FOLLOWUPS` card (`masflow.py board followup`); `low` goes to the capability's `deuda:` list, `info` to history/lessons.
> Start a card with `/masflow <ID or title>`.
> Card text is never dropped: add notes as a new `·` segment or sub-bullet, never inside existing text; before you shorten a card, move it to Done shortened or trim it from Done, append its full text to `board_archive/<card id>.md` (`masflow.py hygiene` rule `board_text_loss` goes red otherwise).

## In Progress

## Blocked

## Ready

## Inbox

## Done
_Most recent first; keep the last 20: archive a card's full text in board_archive/<card id>.md before trimming it (full record in history.md)._

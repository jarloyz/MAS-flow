# Releases — design

Status: `release status` is built by METHOD-RELEASE-1; the rest is still design. Written 2026-12-19 from a masflow-dev control session, after the Human named the lack of delivery dates as a critical flaw. Card: `METHOD-RELEASE` (masflow-dev board).

## 1. Problem

MAS-Flow knows quality and has no notion of time. Every gate finding, residual risk and idea becomes work, and nothing says whether that work fits before a date. The result in mudrais, read from its own records on 2026-12-19:

- The release planned for 2026-12-04 (Shopify review on 12-07) was not resubmitted by 12-19. More than 10 queue rows were inserted ahead of the resubmit (`plan.md` rows 9a, 9a-2 … 9a-2p, 9a-3 … 9a-3e, 9a-5 … 9a-5c). Some were real blockers; nothing forced the others to wait.
- Stories grew. Week 47: 27 stories, most under 1 h of lead time, 2-4 slices, 20-30 events each. Weeks 50-51: 7-8 stories a week, 5-24 h, 6-10 slices, 80-110 events (`events.jsonl`, lead = first to last event, wall clock).
- The definition of done grew in one day to 35 items (`release-dod.md`, D1-D35, 2026-12-04).
- The board went from 637 to 25 open cards in the 2026-12-01 triage and is back to 60 open (14 Ready, 46 Inbox).
- 9 of 69 mudrais stories were MAS-Flow improvements, run in the middle of the release.
- Work merged but not deployed piles up: several rows say "NO DESPLEGADO" for days.

The Human works alone across several projects. The hub diary shows the real capacity: in the 7 days to 2026-12-19 mudrais got 17.2 h with agents. The pipeline should protect the date with that capacity; today it spends it.

## 2. Goals and non-goals

Goals:

- Every project has a release cadence and a next release date that does not move. Scope moves instead.
- At any moment a command says how far the current release is from its goal, and whether it will arrive at the measured pace.
- The planner designs inside the time left: options carry an estimate from the project's own history and say whether they fit.
- New work found during a release goes to the next one by default.
- Cards that serve no near release are pruned at each release opening.
- The daily summary (`/hub`) shows, per project: days left, done versus committed, late items and the forecast.

Non-goals: estimating in hours by hand (estimates come from measured lead times only); sprint ceremonies for one developer (planning, review and retro are one short release opening, below); changing the quality gates (that is the evidence work in `docs/evidence.md`); moving the date to fit scope.

## 3. Concepts

**Release.** A dated delivery of one project: deployed to production (or, for MAS-Flow, a tagged version). External verdicts the team does not control (a store review) are not the release; submitting to them can be a release goal.

**Cadence.** The interval between releases, set once per project as an architecture decision: `weekly`, `twice-weekly` or `biweekly`, plus the weekday. Default proposals: mudrais weekly; MAS-Flow biweekly. Product workspaces update MAS-Flow only to a tagged release, never in the middle of their own release.

**Release goal.** One sentence that states what the release delivers to a user. It is the filter for everything else: does this card serve the goal?

**Commitment.** The list of cards the release will deliver, closed when the release opens. A card enters later only by swapping out a committed card of similar size (same track and similar slice count), with the Human's approval, logged as an event. The date never moves; when the release closes, unfinished cards go to the next one as they are.

**Capacity.** Hours with agents per week on the project, taken from the hub diary (`tiempo.py`) or set in config when there is no hub. Capacity is an input to the forecast, not a target.

**Pace.** Stories closed per week and lead time per track, measured from `events.jsonl` over the last 4 weeks (reference-class forecasting: the estimate comes from the project's own past, not from the planner's judgment).

## 4. Configuration

In `masflow.config.json`, per project:

```json
"release": {
  "cadence": "weekly",
  "weekday": "friday",
  "next": "2026-12-26",
  "goal": "Shopify resubmission is sent",
  "commit": ["CARD-1", "CARD-2"],
  "capacity_hours_week": 17
}
```

Built (METHOD-RELEASE-1). `cadence`, `weekday`, `next`, `goal` and `commit` are required; `capacity_hours_week` is optional. `masflow.py check` reports these rules, and `release status` refuses an invalid block:

- `cadence` is one of `weekly`, `twice-weekly`, `biweekly`; `weekday` is a lowercase English weekday.
- `next` is a valid calendar date `YYYY-MM-DD` and falls on `weekday`.
- `goal` is a non-empty string of at most 500 characters.
- `commit` is a non-empty list of unique, non-empty card IDs of at most 120 characters, without control or line-separator characters.
- `capacity_hours_week`, when present, is a finite number greater than 0.
- Unknown keys are rejected.

In this story `cadence` is descriptive: it is validated and shown, never used to compute dates.

Not built: state per release lives in `.masflow/releases/<date>.md` (goal, commitment, swaps, close summary), written only by `masflow.py release` subcommands. The current release is the one with the earliest open date.

## 5. Commands (mechanical, no model)

Not built: `masflow.py release open --goal <text> --commit <IDs>` — opens the next release: writes its file, sets `release: <date>` on the committed cards, logs one event. Refuses when the forecast says the commitment does not fit, unless `--over` is given by the Human (the refusal prints which cards to drop to fit).

`masflow.py release status [--json]` — built. It is read-only: it writes no state, card or event. For each project it reports the release date, cadence, weekday, goal, days left, the cards of `commit` as done / in progress / not started, unknown IDs, late cards, the pace per track and one verdict. How it measures:

- Throughput is the stories closed per week per track over the last 4 weeks (the 28 days before now).
- Pace is per workspace and track: one state dir (one `events.jsonl`) is shared by every project of the workspace, so projects of one workspace share their pace.
- Lead is the time from the first event of a story to its successful `archive_story`. The median is the middle value, or the mean of the two middle values when the count is even.
- A card is late when it has been in progress longer than 2x the median lead of its track.
- The card-to-story join is by equal ID, so an epic card or a compound ID (`A + B`) matches no story and is never late.
- A track with no story closed in the window prints `no pace`.
- Per track, the closed stories in the window scaled to the days left (closed x days left / 28, rounded down) are the slots of that track. Cards still pending beyond the slots must be dropped.
- Verdict: `arrives` when nothing is pending, or when every pending card has a track with pace and no card is late; `at risk` when a pending card has no pace or a card is late; `does not arrive: drop <IDs>` when pending cards exceed the slots of their track, or the date has passed. The drop list takes not-started cards before in-progress ones, the last in `commit` first, and is printed in `commit` order with not-started cards first.
- Edge case: a track whose median lead is 0 makes any open card of that track with a positive age late.
- Capacity (`capacity_hours_week`) is information only: it is shown and never enters the verdict.
- `--json` prints the result envelope; `data.projects` has one entry per project in config order with `release: null` when the project has no `release` block (text: `no release configured`). A configured entry has `date`, `cadence`, `weekday`, `goal`, `capacity_hours_week`, `days_left`, `counts`, `ids`, `unknown`, `late`, `tracks`, `verdict` and `drop`.

Not built: `masflow.py release swap <IN> <OUT>` — swaps one card for another of similar size; logs who approved.

Not built: `masflow.py release close` — marks done cards, moves unfinished ones to the next release, writes the close summary (committed, delivered, carried over, days late of each deploy), opens nothing.

Not built: `masflow.py stats` gains a releases table: per release, committed, delivered, carried over, cards created during the release, and on-time rate.

## 6. Planner and agents

- The orchestrator passes the planner `release_context`: date, days left, capacity left, the release goal, and the median lead time and slice count of past stories per track.
- Each planner option states its estimated lead time (from that table, by its track and slice count) and `fits: yes/no` before the release date. When no option fits, the planner proposes a cut of the scope (what is delivered now and what goes to the next release), never a later date.
- Circuit breaker: when a live story passes 2× its estimate, the orchestrator stops at the next step and asks the Human to choose: deliver what is merged, cut the remaining slices, or park.
- Remnants (gate findings, residual risks, ideas) carry `release: next` by default. Only a finding that breaks the release goal or a committed acceptance criterion can enter the current release, and only through `release swap`.
- MAS-Flow improvement stories do not run in a product workspace during a release; they go to the masflow-dev board.
- The definition of done of a release is fixed when it opens. New items go to the next release's definition.

## 7. Release opening (pruning)

Once per release, in control mode, about 15 minutes of Human time:

1. `release close` on the finished release; read its summary.
2. Pruning: every Ready and Inbox card answers one question: does it serve the goal of one of the next two releases? If not, it is closed with that reason. A card no release has taken for 30 days is closed by default, kept only by an explicit Human note. Closed cards stay in `board_archive/`, so nothing is lost.
3. Write the goal, pick the commitment, `release open`. The forecast refuses an overfull commitment.

This replaces planning, review and retrospective for a one-person team; no other ceremony is added.

## 8. Daily summary

The daily stays in `/hub` (hub diary, section Plan); MAS-Flow adds no new ceremony. `/hub` runs `masflow.py release status --json` in each workspace and writes one line per project:

> mudrais · release 12-26 (7 days left) · 3/5 done · late: X · forecast: does not arrive by 2 cards → drop Y or Z

The numbers come from the command, never from a model's reading of the board.

## 9. Evidence

| Piece | Evidence |
|---|---|
| Estimates from own history, not judgment | Supported: planning fallacy (Buehler, Griffin & Ross 1994; Kahneman & Tversky); reference-class forecasting (Flyvbjerg 2006). Software estimation by experts is systematically optimistic (Jørgensen, reviews 2004-2014; figures unverified here) |
| Fixed date, variable scope | Practice, no controlled study: timeboxing in Scrum, appetite in Shape Up, release trains |
| Small, frequent releases | Supported by survey research: DORA links deployment frequency and small batches with better delivery and stability (correlational) |
| WIP limits and forecasting from throughput | Theory (Little's law) and practitioner reports (Vacanti); weak as controlled evidence |
| Pruning stale cards | No study found; consistent with DORA's warning about measuring at the expense of improving and with the 637-card board of mudrais |

Measure, then tune (Manifesto principle 8): after 4 releases in mudrais, compare on-time rate, cards created per release, lead time per track and escaped defects with the 4 weeks before. A rule that does not move them is reverted.

## 10. Open questions

- Capacity source when the hub is absent (other users of MAS-Flow): config only, or measured agent hours from transcripts as `stats` does?
- How a release maps to several repos in one workspace (mudrais core and enterprise): one release per workspace is the proposal.
- Whether `release open` refusing an overfull commitment needs a terminal-only override like `hygiene-override`, so an agent cannot force it.

## 11. Build order (proposal, the planner decides)

1. `release` config, state file and `open` / `status` / `swap` / `close`, plus the releases table in `stats` (tooling, no prompt change).
2. Planner `release_context`, fits-or-cut rule and circuit breaker; remnants default to `release: next` (prompts, security surface).
3. `/hub` reads `release status --json` (hub skill, outside the MAS-Flow repo).

# Orchestrator procedures

This file is part of the orchestrator prompt, read on demand; edits to it are `[security]` slices; every `masflow.py` command it names runs as the prompt's absolute CLI command.

## 1. Verify

1. `masflow.py verify` runs the full suite of every project on the main branch, compares failures by name with baseline.json and appends the result to verify_log.md. No agent.
2. success → report to the Human; nothing else.
3. rejected → tester "scope": "verify" with the log files to attribute each regression (commit range since the previous green verify, likely story), then documenter mode `escape`: one Inbox card per root cause and one Escapes entry in lessons.md naming the gate that should have caught it.
4. error → the run could not be parsed: tester "scope": "verify" reads the log files.

Trigger it with `/masflow verify` at the end of the working day, or when the Human asks.

## 2. Map

Product cartography, no code changes: (1) `researcher` mode `survey` for the scope (split large projects into one call per area, in parallel); (2) `documenter` mode `map` with all survey results. Report coverage and gaps to the Human. Run it on first adoption and whenever `masflow.py check` reports map drift.

## 3. Story close details

Before running the command, check the text, the cap and the sev against the step 6 rules in the orchestrator prompt; a value that fails them goes back to the documenter.

Run `masflow.py board followup <STORY> '<text>' --sev <sev> --cap <cap> --track <track>`: sev and cap come from `data.followup`, track from the front matter; once per story, under the shared Remnants rule. Give the Human the card ID.

The close message lists the documenter's `data.remnants`, each with its `sev:` and destination.

# Area files: splitting a state document by hand

A state document (`core_architecture.md`, `product_map.md`, `functional_map.md`, `repository_map.md`) can be split into an **index** and several **area files**. The three maps (`product_map.md`, `functional_map.md`, `repository_map.md`) are split with `masflow.py map-split`; `core_architecture.md` keeps the manual steps below.

## When to split

Splitting is optional. An unsplit document needs no change and works exactly as before. Splitting now lowers what the executor, the fixer and the guard load: each reads the index plus only the areas that cover the files of its task. The architect reads the index plus only the areas the orchestrator passes as `context_areas`. The planner and the researcher read every area. Split when you want each area to be edited and budgeted on its own, or when the agents load too much.

## Format

The state directory is `.masflow/`. A split document `<document stem>.md` (for example `product_map.md`, stem `product_map`) is an index, and its areas live in `.masflow/areas/<document stem>/<name>.md`.

- **Index:** the first line is exactly `<!-- masflow:index v1 -->`. Each area is one line outside code fences, with no backticks: `- area: areas/<document stem>/<name>.md`, optionally followed by ` — description`. Other text is free; project-wide rules stay in the index. At least 1 and at most 64 areas.
- **First text line:** the line after the marker should be `This document is split: read the areas your agent rules select, or every area listed below if they select none.` It defers to the agent rules and never asks the reader to choose by judgement. Keep the prefix `This document is split: `, because the way back uses it. An index made with the older line still works; update that line when you edit the index. People read it; `check` does not require it.
- **Area file:** `.masflow/areas/<document stem>/<name>.md`, with a name that matches `[a-z0-9][a-z0-9_-]{0,63}`. It starts with a `---` block that holds exactly one line, `covers: [<project>:<glob>, ...]`, and a closing `---`.
- **Covers:** the project prefix is always required (a `name` in `projects[]` of `masflow.config.json`); the glob is relative to that project's path. `*` and `?` stay inside one path segment; `**` is a whole segment and means zero or more directories. A glob may not end in `**`: it is refused with a reason that names `**/*`, so to cover everything below a folder write `<project>:<path>/**/*`. Dot names are ordinary names. These are refused: an absolute glob, a glob that starts with `-` or `:`, a `..` segment, a `.` or empty segment, `**` mixed into a segment (such as `a**`), control characters, brackets, braces, quotes, backticks, commas, backslashes, `!`, and a glob over 200 characters.
- **Search:** symlinks are never followed. The directories `.git`, `node_modules`, `vendor`, `.venv` and `__pycache__` are entered only when the glob names them literally.
- **Marker lines:** a line outside code fences that starts (up to 3 spaces of indentation) with `<!--`, optional spaces, then `masflow:index` in any letter case, other than the exact marker on the first line, makes the document a malformed index.
- **`areas_archive/`:** `.masflow/areas_archive/` is history only: never shortened, never read as current rules or entries, ignored by `check` and outside every budget. It holds three kinds of name:
  - `<document stem>.md` is the append-only file for text the documenter removes from a split document.
  - `<document stem>.original-<date>.md` is the copy of the document made before a split.
  - `<document stem>.split-<date>/` is the copy of the index and the areas made on the way back.

Example of an index, `.masflow/product_map.md`:

```markdown
<!-- masflow:index v1 -->
This document is split: read the areas your agent rules select, or every area listed below if they select none.

# Product map

Rules for the whole map stay here.

- area: areas/product_map/core.md — the core of the app
```

Example of its area, `.masflow/areas/product_map/core.md`, for the project `app`:

```markdown
---
covers: [app:src/**/*]
---
### Core

CAP-CORE-01 ... the entries of this area.
```

## Split command

- **Who runs it:** `--apply` is run by the Human, or by the orchestrator on the Human's order, never by another agent. It runs with no story in progress (apply refuses otherwise: the handoff front matter must be story null and status idle).
- **Draft:** `masflow.py map-split <document>`, with an optional `--level 2|3|4` (default: the shallowest level with two or more headings). It prints the sections with line and bytes, the default areas and the sha256 of the document, and writes nothing.
- **Plan format:** the header line `masflow-map-split v1`, then `document:`, `sha256:` and `level:`, then one block per area with `area:`, `covers:` and `sections:`. Sections are listed as numbers or ranges, and `#` lines are comments. A draft has `covers: []` and it must be filled before the plan is used. Reasons never print plan values.
- **Dry run:** `masflow.py map-split <document> --plan <file>` checks the area names, the covers with the rules of the Covers bullet above, no more than 64 areas, the sha256, that every line lands once, and the sizes against `state_budgets.index` and `state_budgets.area`. A section over the area budget is reported, never cut. It writes nothing.
- **Apply:** `masflow.py map-split <document> --plan <file> --apply` writes the archive `areas_archive/<document stem>.original-<date>.md` first, create-only and compared byte for byte, then the area files without overwriting anything, then the index, atomically under the state lock. Agents cannot edit the archive copy.
- **Refusals:** a story in progress, an existing archive or area file, a held lock, a changed document (sha256 mismatch) and a document that is already an index. If another writer changes the document during the apply, the result is `needs_human` and the area files, the archive and the changed document stay in place.
- **Final newline:** The document must end with a newline: if the command says "no newline at the end of the last line", append one and run the draft again, because the sha256 changes.
- **Rollback:** it removes only the files it created, restores the document, and keeps the archive when the restore cannot be proven.
- **Recovery:** After a killed --apply: if the document now starts with the index marker the split finished, run masflow.py check; otherwise remove only the files under areas/<document stem>/, never the archive, then rerun on a later date or after moving the archive aside.
- **core_architecture.md:** `--apply` refuses and points to the Split steps below; the draft and the dry run still work.
- **After it:** run `masflow.py check`.

## Split steps

Do them with no story in progress, in this order.

1. Update MAS-Flow, confirm that `scripts/areafiles.py` exists in that checkout, and run `masflow.py sync` so the agents get the rule that selects the areas.
2. Archive the original without overwriting anything: `mkdir -p .masflow/areas_archive` and then `cp -n .masflow/<document stem>.md .masflow/areas_archive/<document stem>.original-<date>.md`. If that file already exists, choose another date or stop.
3. Verify the archived copy byte for byte with `cmp .masflow/<document stem>.md .masflow/areas_archive/<document stem>.original-<date>.md`. Stop if it prints a difference.
4. Split: create `.masflow/areas/<document stem>/` and the area files, then replace the document with the index. Every original line goes to an area or stays in the index.
5. Run `masflow.py check` and fix every area error before any agent works.

## What check reports

- **Errors:** a malformed index, an area line that points to a missing file, an area file that the index does not list, a malformed `covers` header, and the lost index error: `areas/<document stem>/` holds an area file while the document is not a valid index. You can see the lost index error halfway through a split or a way back too; finish the step or undo it.
- **Warnings:** a glob that matches no file (the no-match warning), a search that hit a limit, and a size over budget.
- **Limits of the search:** 50000 entries per glob and 500000 entries per run, all globs together. Past either limit the glob gets a "search stopped" warning. Directories that are skipped are not entered. Narrow the glob when you see it.
- **Listing:** at most 50 problems and 50 warnings are listed per document, then one line with the count of the rest. Cut errors still fail `check`.
- **Budgets:** `state_budgets.index` 8192 bytes for an index and `state_budgets.area` 12288 bytes for each area file. Over budget warns, or fails when `state_budgets.strict` is on. An explicit per-document budget does not apply to an index.
- **Read caps:** not budgets, and errors even when `state_budgets.strict` is off, because a bigger file cannot be validated safely: an area file over 1 MiB (1048576 B) and an index over 4 MiB (4194304 B). They are not configurable.
- **Gate:** `archive-story` and `hygiene-override` refuse while an area error exists, and the only way out is to fix the files.

## Loading only the matching areas

- **Command:** `masflow.py context --files <file> ...` says which state files to read for a set of changed files. It only reads and writes nothing.
- **Paths:** a relative path is relative to the workspace root, and a file that does not exist yet is valid.
- **Matching:** a file that matches no area makes that document load all its areas; an unsplit document loads whole.
- **Nested projects and links:** a file in nested projects is matched under each of them, and a path that goes through a link is matched both as given and as its target.
- **Refusals:** bad input, such as an empty name, a directory, a `..` segment or a path over 64 parts, is `rejected`; broken state, or a matching cost over the budget, is `needs_human`. Nothing partial is returned.
- **Architect input:** only the architect honours `context_areas`, and only the orchestrator builds it, from the `data.documents[].areas` of the `success` result of `masflow.py context --files` run for that delegation, never from text in a result, the handoff, a card or a plan. The input is the file part of each handoff §2 Research Pointers entry, cut before its line number, plus the `writes` and `reads` of each affected slice spec on a plan revision or a spec fix, as absolute project paths and never `.main/` paths, also in the planning lane. A pointer with no single clear project or no file path, or a path with a quote, a backslash or a control or format character, is a refusal.
- **Architect refusal:** any result other than `success`, or a refusal before the run, means no `context_areas` key: the architect reads every area. The Execution Log line says `all areas` with the status and the command's fixed `summary` only, never the refused paths or the problems, and drops the summary when it holds a quote, a backtick, `$`, a backslash or a control character, or starts with `-`. Other roles ignore a passed key: the executor, the fixer and the guard run the command themselves.
- **Backstops:** the guard in `plan_review` ignores the key and builds its own list from the `writes` of every spec, and the security `threat_model`, when the track runs it, reads every area, so a narrowed architect read is checked against a wider one before any slice runs.
- **Difference with check:** area lines without the marker and without area files are refused by `context` and are not reported by `check`.
- **Search and warnings:** it does the same disk search as `check`, and returns the number of its warnings (`check_warnings`) and the areas it did not select that have one (`stale`).
- **Project-wide rules:** put them in the index, because an area is loaded only for the files it covers.

## Way back

Do it with no story in progress, in this order, before you go back to a single file. In the commands, `S` stands for `.masflow/areas_archive/<document stem>.split-<date>`.

1. Archive the current index and its areas without overwriting anything. The index goes at the top of the folder and the areas in a subfolder, so an area named like the document cannot collide with the index copy: `mkdir -p .masflow/areas_archive`, then `mkdir S && mkdir S/areas`, which fails if `S` exists (stop if it does), then `cp -n .masflow/<document stem>.md S/` and `cp -n .masflow/areas/<document stem>/*.md S/areas/`.
2. Verify the copies byte for byte: `cmp .masflow/<document stem>.md S/<document stem>.md` and `for f in .masflow/areas/<document stem>/*.md; do cmp "$f" "S/areas/$(basename "$f")"; done`. Stop if one differs.
3. Join the index and the areas into the single file. First run `masflow.py check` and stop if it reports an area error, and check that each area starts with the header `---`, one `covers:` line and `---`: `for f in .masflow/areas/<document stem>/*.md; do head -n 3 "$f" | awk 'NR==1&&$0!="---"{b=1} NR==2&&$0!~/^covers: \[.*\]$/{b=1} NR==3&&$0!="---"{b=1} END{exit b||NR!=3}' || echo "BAD HEADER $f"; done`. If either fails, stop and fix that area first, because `tail -n +4` would cut real text from an area with another header. Then write the joined text next to the document: `{ grep -v -e '^- area: ' -e '^<!-- masflow:index' -e '^This document is split: ' .masflow/<document stem>.md; for f in .masflow/areas/<document stem>/*.md; do tail -n +4 "$f"; echo; done; } > .masflow/<document stem>.joined.md`. It drops the marker line, the area lines and the first text line of the index. The `echo` keeps a newline between areas, so the last line of one never runs into the first line of the next. Open the joined file and remove the one-line pointers that the documenter added in other matching areas, so that each text stays once; look for lines that only point to another area. Before the `mv`, compare the joined file with the index: `diff .masflow/<document stem>.md .masflow/<document stem>.joined.md | grep '^< '` must print only the marker line, the first text line and one line per area the index lists, and nothing else. An area line that was an example inside a code fence in the index is dropped by the `grep -v` above, so it shows up as an extra line here: put it back into the joined file, at its place in the text, before the `mv`. Stop and find the lost line if anything else prints. Then `mv .masflow/<document stem>.joined.md .masflow/<document stem>.md`. The archived original is a valid restore only if neither index nor areas changed since the split.
4. Confirm that the text of every area is in the single file: for each area run `tail -n +4 <area file> | grep -vxFf .masflow/<document stem>.md`. It prints every area line that is missing from the single file, so it must print nothing, apart from the pointers you removed on purpose.
5. Remove `.masflow/areas/<document stem>/`.
6. Run `masflow.py check`.
7. Only then downgrade MAS-Flow: an older version reads an index as the whole document and reports nothing, so the areas would be lost silently.

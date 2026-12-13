"""
MAS-Flow deterministic runs: slice checks and the daily verify.

These steps need no model: run the configured commands, compare the outcome, report. An agent is
only needed afterwards, when something failed and has to be understood.
"""
from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

# Failing test names in the text output of common runners (used when no JUnit report is configured).
FAILURE_PATTERNS = [
    re.compile(r"^\s*\d+\)\s+([\w\\]+::\w+)(?: with data set .*)?\s*$"),   # PHPUnit: "1) Tests\FooTest::test_x"
    re.compile(r"^\s*FAILED\s+(\S+ > .+?)(?:\s{2,}\S+)?\s*$"),            # Laravel/Pest printer: "FAILED  Tests\Foo > name   Exception"
    re.compile(r"^(?:FAILED|ERROR)\s+(\S+::\S+)"),                         # pytest: "FAILED tests/test_x.py::test_y - ..."
    re.compile(r"^\s*●\s+(.+ › .+?)\s*$"),                                 # Jest: "● suite › test name"
]

# Laravel/Pest output once the width-limited printer truncated the name: the `FAILED <Class>…` line has no " > ".
TRUNCATED_FAILED = re.compile(r"^\s*FAILED\s+([\w\\]+)…")
CLASS_HEADER = re.compile(r"^\s*FAIL\s+(\S+)\s*$")                             # "FAIL  Tests\Unit\FooTest"
OTHER_HEADER = re.compile(r"^\s*(?:PASS|WARN|DEPR|INFO|FAILED)\s")
FAILED_CASE = re.compile(r"^\s*⨯\s+(.+?)(?:\s{2,}\d+(?:\.\d+)?m?s)?\s*$")        # "⨯ description   0.04s"
SUMMARY_LINE = re.compile(r"^\s*Tests:\s+(.*)$")
SUMMARY_FAILED = re.compile(r"(\d+)\s+failed\b")
MAX_LINE = 2000  # longer lines are never a failure or a summary line; skipping them keeps the regexes linear

Shell = Callable[[str, int], tuple[int, str]]
TIMEOUT_CODE = 124


def shell(command: str, timeout: int) -> tuple[int, str]:
    # own process group: on timeout the whole tree is killed, not only the shell (test runners spawn children)
    proc = subprocess.Popen(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            errors="replace", stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        output, _ = proc.communicate()
        return TIMEOUT_CODE, f"{output or ''}\n[masflow] timed out after {timeout}s"
    return proc.returncode, output or ""


# --------------------------------------------------------------------------- slice checks

def matching_files(check, files: list[str]) -> list[str]:
    if isinstance(check, str):
        return files
    extensions = check.get("ext")
    under = check.get("under")
    return [f for f in files
            if (not extensions or any(f.endswith(e) for e in extensions))
            and (not under or any(f.startswith(u) for u in under))]


def run_checks(project: dict, expand: Callable[[str], str], files: list[str], run: Shell = shell) -> dict:
    """Run projects[].slice_checks on the slice files. Each check is a command with `{files}`, or
    {"run": "...{files}", "ext": [".php"], "under": ["app/"]} to restrict which files it receives."""
    checks = project.get("slice_checks") or []
    tests = project.get("tests") or {}
    full_suite = tests.get("full_per_slice") is True
    if not checks and not full_suite:
        return {"status": "warnings", "summary": f"no slice_checks configured for project {project.get('name')}",
                "data": {"not_configured": True, "checks": [], "manual_checks": [expand(c) for c in project.get("checks", [])]}}
    results = []
    for check in checks:
        selected = matching_files(check, files)
        template = check if isinstance(check, str) else check.get("run", "")
        if not selected:
            results.append({"command": expand(template), "result": "skipped", "output": "no matching files"})
            continue
        command = expand(template).replace("{files}", " ".join(shlex.quote(f) for f in selected))
        code, output = run(command, int(project.get("check_timeout", 600)))
        results.append({"command": command, "result": "pass" if code == 0 else "fail",
                        "output": "" if code == 0 else ANSI.sub("", output).strip()[-2500:]})
    if full_suite:
        # the full suite runs whatever the slice touched; no file name is ever substituted into this command
        full_command = expand(tests.get("full") or "")
        if not full_command.strip():
            results.append({"command": "", "result": "fail", "output": "tests.full_per_slice is on but no tests.full command is configured",
                            "full_suite": True})
        else:
            code, output = run(full_command, min(max(int(tests.get("full_timeout", 540)), 1), 3600))
            results.append({"command": full_command, "result": "pass" if code == 0 else "fail",
                            "output": "" if code == 0 else ANSI.sub("", output).strip()[-2500:], "full_suite": True})
    failed = [r for r in results if r["result"] == "fail"]
    return {"status": "rejected" if failed else "success",
            "summary": f"{len(failed)} of {len(results)} slice checks failed" if failed else f"{len(results)} slice checks passed",
            "data": {"checks": results}}


def config_problems(project: dict) -> list[str]:
    """Validation of the per-slice full suite switch and its timeout (`masflow.py check`)."""
    tests = project.get("tests") or {}
    name = project.get("name")
    problems = []
    if "full_per_slice" in tests and type(tests["full_per_slice"]) is not bool:
        problems.append(f"project {name}: tests.full_per_slice must be true or false")
    if "full_timeout" in tests:
        value = tests["full_timeout"]
        if type(value) is not int or not 1 <= value <= 3600:
            problems.append(f"project {name}: tests.full_timeout must be an integer from 1 to 3600")
    return problems


# --------------------------------------------------------------------------- verify

def extract_failures(output: str, patterns: list[re.Pattern] | None = None) -> list[str]:
    found: set[str] = set()
    lines = ANSI.sub("", output).splitlines()
    for line in lines:
        if len(line) > MAX_LINE:
            continue
        for pattern in patterns or FAILURE_PATTERNS:
            match = pattern.match(line)
            if match:
                found.add(" ".join(match.group(1).split()))
                break
    if patterns is None:
        found.update(attribute_truncated(lines, found))
    return sorted(found)


def attribute_truncated(lines: list[str], named: set[str]) -> set[str]:
    """Names for truncated `FAILED <Class prefix>…` lines, built as `<Class> > <description>` from the `FAIL <Class>`
    header and its `⨯` lines. Only for a class no ` > ` FAILED line already named, and only when the prefix matches
    exactly one such class; anything else stays unattributed (it is still counted through the summary line)."""
    already_named = {name.split(" > ", 1)[0] for name in named if " > " in name}
    classes: dict[str, list[str]] = {}
    current: str | None = None
    prefixes: list[str] = []
    for line in lines:
        if len(line) > MAX_LINE:
            continue
        header = CLASS_HEADER.match(line)
        if header:
            current = header.group(1)
            classes.setdefault(current, [])
            continue
        if OTHER_HEADER.match(line):
            current = None
            truncated = TRUNCATED_FAILED.match(line)
            if truncated and truncated.group(1) not in prefixes:
                prefixes.append(truncated.group(1))
            continue
        case = FAILED_CASE.match(line)
        if case and current:
            classes[current].append(" ".join(case.group(1).split()))
    attributed: set[str] = set()
    for prefix in prefixes:
        candidates = [c for c, cases in classes.items() if c.startswith(prefix) and c not in already_named and cases]
        if len(candidates) == 1:
            attributed.update(f"{candidates[0]} > {case}" for case in classes[candidates[0]])
    return attributed


def parse_summary(output: str) -> tuple[bool, int | None]:
    """(a `Tests:` summary line exists, the largest `N failed` count over all `Tests:` lines or None). The count may sit
    anywhere in the list; a later line without a count never hides an earlier one."""
    found, failed = False, None
    for line in ANSI.sub("", output).splitlines():
        if len(line) > MAX_LINE:
            continue
        match = SUMMARY_LINE.match(line)
        if match:
            found = True
            count = SUMMARY_FAILED.search(match.group(1))
            if count:
                failed = max(failed or 0, int(count.group(1)))
    return found, failed


def junit_failures(path: Path) -> list[str] | None:
    """Failed/errored test names from a JUnit XML report, or None when it cannot be read."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    found = set()
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            owner = case.get("classname") or case.get("class") or ""
            found.add(f"{owner}::{case.get('name')}" if owner else str(case.get("name")))
    return sorted(found)


def verify_project(project: dict, expand: Callable[[str], str], baseline: list[str], log_file: Path,
                   run: Shell = shell) -> dict:
    tests = project.get("tests", {})
    command = tests.get("verify") or tests.get("full")
    if not command:
        return {"project": project.get("name"), "result": "error", "error": "no tests.full command"}
    junit = Path(expand(tests["junit"])) if tests.get("junit") else None
    if junit is not None and junit.exists():
        junit.unlink()  # a report left by an earlier run must not be read as this run's result
    started = time.monotonic()
    code, output = run(expand(command), int(tests.get("verify_timeout", 3600)))
    duration = round(time.monotonic() - started)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(output, encoding="utf-8")

    failures = junit_failures(junit) if junit is not None else None
    if failures is None:
        custom = [re.compile(p) for p in tests.get("failure_patterns", [])] or None
        failures = extract_failures(output, custom)
    has_summary, summary_failed = parse_summary(output)
    unattributed = max(0, (summary_failed or 0) - len(failures))
    result = {
        "project": project.get("name"), "command": expand(command), "exit_code": code, "duration_s": duration,
        "log": str(log_file), "failed": failures,
        "regressions": sorted(set(failures) - set(baseline)),
        "baseline_fixed": sorted(set(baseline) - set(failures)),
        "summary_failed": summary_failed, "unattributed": unattributed,
    }
    if code == TIMEOUT_CODE and "[masflow] timed out" in output:
        result["result"] = "error"
        result["error"] = "the suite timed out (tests.verify_timeout): the failures seen so far are not the whole result"
    elif code != 0 and not failures and not has_summary:
        result["result"] = "error"
        result["error"] = "the suite exited non-zero and printed no `Tests:` summary nor any parsable failing test name"
    elif result["regressions"]:
        result["result"] = "red"
    elif summary_failed and not failures:
        result["result"] = "red"  # the suite reports failures but no name was parsed: the parser is blind, never green
    elif unattributed and (summary_failed or 0) > len(baseline):
        result["result"] = "red"
    elif code != 0 and not failures and not summary_failed:
        result["result"] = "red"  # a non-zero exit that nothing parsed explains is never green
    else:
        result["result"] = "green"
    return result

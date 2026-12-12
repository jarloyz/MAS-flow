"""
MAS-Flow plan check: is a sealed plan still true against the origin of its repositories?

Pure: no lock, no network, no write. Git is read only through `planseal.blob_sha256` and `planbase.origin_sha`.
`classify` never raises; every piece of untrusted text it returns goes through `plansealed.echo` (RC21).
The events it reads are untrusted too: `last_check` and `recorded_review` only trust what they filter on.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

import planbase
import planseal
import plansealed

AGENT = "masflow"
MODE = "plan_check"
REVIEWER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")
echo = plansealed.echo


def valid_reviewer(name: object) -> bool:
    """`--by`: a short plain name. `fullmatch`, so a trailing newline is refused."""
    return isinstance(name, str) and REVIEWER.fullmatch(name) is not None


def _result(result: str, reasons: list[str], bases: dict | None = None, changed: dict | None = None,
            slices: list[str] | None = None) -> dict:
    return {"result": result, "reasons": reasons, "bases": bases or {}, "changed_files": changed or {},
            "slices": slices or []}


def _valid_max_age(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _split(key: str) -> tuple[str, str]:
    project, _, path = key.partition(":")
    return project, path


def _stale_reasons(fingerprint: dict, changed: dict[str, str], affected: list[str], now: str,
                   max_age_days: int) -> list[str]:
    reasons = []
    for key, now_hash in sorted(changed.items()):
        sealed_hash = fingerprint["files"][key]
        if now_hash == "absent":
            reasons.append(f"file {echo(key)} was deleted at origin")
        elif sealed_hash == "absent":
            reasons.append(f"file {echo(key)} to create now exists at origin")
    total = len(fingerprint["slices"])
    if 2 * len(affected) > total:
        reasons.append(f"{len(affected)} of {total} slices declare a changed file")
    try:
        sealed_at = datetime.fromisoformat(fingerprint["sealed_at"])
        age = datetime.fromisoformat(now) - sealed_at
    except (ValueError, TypeError):
        return reasons + ["the seal date cannot be compared with now"]
    if age < timedelta(0):
        reasons.append("the seal is dated in the future")
    elif age > timedelta(days=max_age_days):
        reasons.append(f"the seal is older than {max_age_days} days")
    return reasons


def classify(sealed: plansealed.Sealed, projects: dict[str, Path], main: str, now: str, max_age_days: int) -> dict:
    """`{result, reasons, bases, changed_files, slices}`; result is error, changed, stale, review or fresh."""
    if sealed.invalid:
        return _result("error", list(sealed.invalid))
    if not _valid_max_age(max_age_days):
        return _result("error", [f"planning.max_age_days must be an integer of 1 or more, got {echo(max_age_days)}"])
    if sealed.changed:
        return _result("changed", [f"plan file {echo(key)} changed after the seal" for key in sealed.changed])
    fingerprint = sealed.fingerprint
    bases: dict[str, str] = {}
    for project in fingerprint["bases"]:
        repo = projects.get(project)
        sha = planbase.origin_sha(repo, main) if repo is not None else None
        if sha is None:
            return _result("error", [f"no local origin/{echo(main)} for project {echo(project)}"], bases)
        bases[project] = sha
    changed: dict[str, str] = {}
    for key, sealed_hash in fingerprint["files"].items():
        project, path = _split(key)
        try:
            now_hash = planseal.blob_sha256(projects[project], bases[project], path)
        except ValueError as exc:
            return _result("error", [f"cannot hash {echo(key)}: {echo(exc)}"], bases, changed)
        if now_hash != sealed_hash:
            changed[key] = now_hash
    affected = [slice_id for slice_id, item in fingerprint["slices"].items()
                if any(key in changed for key in item["writes"] + item["reads"])]
    reasons = _stale_reasons(fingerprint, changed, affected, now, max_age_days)
    if reasons:
        return _result("stale", reasons, bases, changed, affected)
    if changed:
        return _result("review", [f"{len(changed)} declared file(s) changed at origin"], bases, changed, affected)
    return _result("fresh", [], bases)


# --------------------------------------------------------------------------- events (untrusted input)

def last_check(events: list[dict], plan_id: str) -> dict | None:
    """The LAST plan_check event of the plan by masflow, whatever its result or digest (RC17)."""
    found = [event for event in events if isinstance(event, dict) and event.get("agent") == AGENT
             and event.get("mode") == MODE and event.get("plan") == plan_id]
    return found[-1] if found else None


def recorded_review(events: list[dict], plan_id: str, digest: str | None) -> dict | None:
    """The last review stored by a plan_check event of this plan and fingerprint digest."""
    if digest is None:
        return None
    found = [event["review"] for event in events
             if isinstance(event, dict) and event.get("agent") == AGENT and event.get("mode") == MODE
             and event.get("plan") == plan_id and event.get("fingerprint_sha256") == digest
             and isinstance(event.get("review"), dict)]
    return found[-1] if found else None


def review_valid(review: dict | None, changed_files: dict) -> bool:
    """A review holds only while the files it showed are exactly the files that differ now (RC2)."""
    return (isinstance(review, dict) and bool(changed_files) and isinstance(review.get("files"), dict)
            and review["files"] == changed_files)

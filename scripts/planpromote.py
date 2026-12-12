"""
MAS-Flow plan promote: every reason a sealed plan may not become the live story, and the one event it leaves.

The decision only: no write, no lock, no network. The caller holds `state.locked`; the live state is read by `lstat`
and never through a symlink (RC22). The events are untrusted: the freshness rule trusts only what it filters on and
compares (RC17). Untrusted text enters a reason only through `plansealed.echo` (RC21).
"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path

import plancheck
import planlane
import planseal
import plansealed
import state

MAX_CHECK_AGE_MINUTES = 60
AGENT = "masflow"
MODE = "plan_promote"
echo = plansealed.echo


def _busy(state_dir: Path) -> list[str]:
    """Why the live state cannot take a story (RC22): by `lstat`, failing closed."""
    handoff = state_dir / "handoff.md"
    try:
        mode = handoff.lstat().st_mode
    except OSError:
        return ["the live handoff.md is missing or unreadable"]
    if not stat.S_ISREG(mode):
        return ["the live handoff.md is not a regular file"]
    try:
        text = planseal.read_regular(handoff).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ["the live handoff.md is not readable UTF-8"]
    found = [f"the live handoff repeats the front matter key {echo(key)}" for key in planlane.duplicated_keys(text)]
    meta = state.split_front_matter(text)[0]
    if meta.get("story") is not None:
        found.append(f"the live handoff holds the story {echo(meta.get('story'))}")
    if meta.get("status") != "idle":
        found.append(f"the live handoff status is {echo(meta.get('status'))}, not idle")
    slices = state_dir / "slices"
    try:
        slices_mode = slices.lstat().st_mode
    except FileNotFoundError:
        return found
    except OSError:
        return found + ["the live slices directory is unreadable"]
    if not stat.S_ISDIR(slices_mode):
        return found + ["the live slices is not a real directory"]
    try:
        if os.listdir(slices):
            found.append("the live slices directory is not empty")
    except OSError:
        found.append("the live slices directory is unreadable")
    return found


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None and moment.utcoffset() is not None else None


def _freshness(events: list[dict], sealed: plansealed.Sealed, classification: dict, now: str) -> list[str]:
    """RC17: the LAST plan_check event of the plan must be a recent, matching fresh or review."""
    again = "run plan-check again"
    last = plancheck.last_check(events, sealed.plan_id)
    if last is None:
        return [f"no plan-check event for this plan: {again}"]
    if last.get("result") not in ("fresh", "review"):
        return [f"the last plan-check result is {echo(last.get('result'))}: {again}"]
    if last.get("fingerprint_sha256") != sealed.digest:
        return [f"the last plan-check is of another seal: {again}"]
    bases = last.get("bases")
    if not isinstance(bases, dict) or bases != classification["bases"]:
        return [f"origin moved since the last plan-check: {again}"]
    checked, current = _moment(last.get("ts")), _moment(now)
    if checked is None or current is None:
        return [f"the last plan-check has no usable date: {again}"]
    if checked > current:
        return [f"the last plan-check is dated in the future: {again}"]
    if current - checked > timedelta(minutes=MAX_CHECK_AGE_MINUTES):
        return [f"the last plan-check is older than {MAX_CHECK_AGE_MINUTES} minutes: {again}"]
    return []


def _promoted(events: list[dict], plan: str) -> bool:
    return any(isinstance(item, dict) and item.get("agent") == AGENT and item.get("mode") == MODE
               and item.get("status") == "success" and item.get("plan") == plan for item in events)


def refusals(state_dir: Path, sealed: plansealed.Sealed, snap: planseal.Snapshot, projects: dict[str, Path], main: str,
             config: dict, events: list[dict], now: str, *, handoff_keys: list[str]) -> tuple[list[str], dict]:
    """`(reasons, classification)`: no reasons means promotable. Rules 1 and 2 return at once with `{}`."""
    busy = _busy(state_dir)
    if busy:
        return busy, {}
    if sealed.invalid:
        return list(sealed.invalid), {}
    if sealed.changed:
        return [f"plan file {echo(key)} changed after the seal: review and seal it again" for key in sealed.changed], {}
    plan = sealed.plan_id
    if _promoted(events, plan):
        return [f"the plan {echo(plan)} was already promoted"], {}
    found = planseal.seal_problems(state_dir, plan, projects, main, handoff_keys, config, events, snap=snap,
                                   content_only=True)
    if found:
        return [echo(problem) for problem in found], {}
    classification = plancheck.classify(sealed, projects, main, now, planlane.settings(config)["max_age_days"])
    result = classification["result"]
    if result == "review":
        review = plancheck.recorded_review(events, plan, sealed.digest)
        if not plancheck.review_valid(review, classification["changed_files"]):
            return ["declared files changed at origin and no valid recorded review: run plan-check, then "
                    "plan-check --record-review --by <name>"], classification
    elif result != "fresh":
        return [f"plan-check result is {echo(result)}: {echo('; '.join(classification['reasons']))}"], classification
    return _freshness(events, sealed, classification, now), classification


def promote_event(sealed: plansealed.Sealed, classification: dict, review: dict | None, now: str) -> dict:
    """The one `plan_promote` event of a promoted plan: exactly the keys `planinstall.EVENT_KEYS` pins."""
    fingerprint = sealed.fingerprint
    try:
        identity = json.loads(fingerprint["plan_files"]["handoff#meta"])
    except (KeyError, TypeError, ValueError):
        identity = {}
    track = identity.get("track") if isinstance(identity, dict) else None
    return {"ts": now, "story": sealed.plan_id, "plan": sealed.plan_id, "agent": AGENT, "mode": MODE,
            "status": "success", "phase": "4", "track": track, "fingerprint_sha256": sealed.digest,
            "bases": dict(fingerprint["bases"]), "checked_bases": dict(classification["bases"]), "review": review,
            "message": f"promoted {sealed.plan_id} from the sealed plan {sealed.digest[:12]}"}

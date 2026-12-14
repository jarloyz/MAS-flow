"""
MAS-Flow proposal command: stores a classifier proposal, read from stdin, as `.masflow/classify-proposal.json`.

The bytes are validated with the same strict parser the dry run uses (size cap, strict UTF-8, one JSON object, no
duplicate keys, no NaN) and written exactly as received. The target is never followed through a link: a symlink, a
hard link, a directory or any special file refuses the write before and again right before the rename.
"""
from __future__ import annotations

import hashlib
import logging
import os
import stat
from pathlib import Path
from typing import BinaryIO

import intakeapply
import state

LOG = logging.getLogger("masflow.proposalwrite")

PROPOSAL_NAME = "classify-proposal.json"
ERROR_LIMIT = 120


def _envelope(status: str, summary: str, data: dict, log: str) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data, "handoff_log": log[:240]}


def _target_problem(target: Path) -> str | None:
    """Why `target` must not be written, or None when it is absent or a regular single-link file."""
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot inspect {target.name}: {exc.strerror}"
    if not stat.S_ISREG(info.st_mode):
        return f"{target.name} is not a regular file (link, directory or special file)"
    if info.st_nlink != 1:
        return f"{target.name} has other hard links"
    return None


def _check_target(target: Path) -> None:
    problem = _target_problem(target)
    if problem is not None:
        raise state.UnsafeFileError(problem)


def run(state_dir: Path, stream: BinaryIO) -> dict:
    """Validate the proposal bytes on `stream` and write them to the state dir; the masflow result envelope."""
    isatty = getattr(stream, "isatty", None)
    if callable(isatty) and isatty():
        return _envelope("rejected", "pipe the proposal on stdin", {}, "proposal: stdin is a terminal")
    raw = stream.read(intakeapply.MAX_BYTES + 1)
    if len(raw) > intakeapply.MAX_BYTES:
        return _envelope("rejected", f"proposal is larger than {intakeapply.MAX_BYTES} bytes", {},
                         "proposal: over the size cap")
    try:
        intakeapply.parse_proposal(raw)
    except intakeapply.ProposalError as exc:
        text = str(exc)
        shown = text[:ERROR_LIMIT].encode("ascii", "backslashreplace").decode("ascii")
        return _envelope("rejected", f"proposal refused: {shown}", {"problems": [text]}, "proposal: not a valid proposal")
    try:
        directory = os.lstat(state_dir)
    except OSError:
        directory = None
    if directory is None or not stat.S_ISDIR(directory.st_mode):
        return _envelope("needs_human", "the state directory is missing or not a real directory", {},
                         "proposal: state dir unusable")
    target = state_dir / PROPOSAL_NAME
    problem = _target_problem(target)
    if problem is not None:
        return _envelope("rejected", f"refused: {problem}", {"problems": [problem]}, "proposal: target refused")
    try:
        with state.locked(state_dir):
            state.write_atomic(target, raw.decode("utf-8"), check=lambda: _check_target(target))
    except OSError as exc:
        LOG.warning("proposal write refused: %s", exc)
        return _envelope("needs_human", f"proposal not written: {exc}", {"problems": [str(exc)]},
                         "proposal: write refused")
    digest = hashlib.sha256(raw).hexdigest()
    LOG.info("proposal written: %d bytes", len(raw))
    return _envelope("success", f"proposal written ({len(raw)} bytes)",
                     {"path": str(target), "bytes": len(raw), "sha256": digest}, f"proposal: {len(raw)} bytes written")

"""Size budget for the rendered orchestrator prompt: validate the config block and compare measured sizes. No I/O."""
from __future__ import annotations

from statebudget import printable

# Derived by rule, not chosen: the largest measured size of the trimmed orchestrator prompt, plus 2 %, rounded up to the
# next multiple of 1024, and below the size before the trim so that undoing it is noticed. Inputs and result are in
# .masflow/ops/METHOD-10/baseline.md.
DEFAULT_ORCHESTRATOR_BYTES: int = 48128
_BLOCK = "config.prompt_budgets"
_KNOWN_KEYS = ("orchestrator", "strict")


def config_problems(config: dict) -> list[str]:
    """Problems in `config["prompt_budgets"]`; an absent block has none."""
    if "prompt_budgets" not in config:
        return []
    block = config["prompt_budgets"]
    if not isinstance(block, dict):
        return [f"{_BLOCK} must be an object"]
    problems: list[str] = []
    for key in sorted(str(key) for key in block if key not in _KNOWN_KEYS):
        problems.append(f"{_BLOCK}.{printable(key)} is not a known key")
    if "orchestrator" in block:
        value = block["orchestrator"]
        if type(value) is not int or value <= 0:
            problems.append(f"{_BLOCK}.orchestrator must be a positive integer")
    if "strict" in block and type(block["strict"]) is not bool:
        problems.append(f"{_BLOCK}.strict must be true or false")
    return problems


def check(config: dict, sizes: dict[str, int]) -> dict:
    """Report lines plus warnings, or problems when `strict` is on; `sizes` maps runtime to prompt bytes."""
    problems = config_problems(config)
    if problems:
        return {"lines": [], "warnings": [], "problems": problems}
    block = config.get("prompt_budgets", {})
    strict = bool(block.get("strict", False))
    budget, source = (block["orchestrator"], "config") if "orchestrator" in block else (DEFAULT_ORCHESTRATOR_BYTES, "default")
    lines: list[str] = []
    notes: list[str] = []
    for runtime, size in sizes.items():
        label = printable(str(runtime))
        lines.append(f"orchestrator prompt ({label}): {size} B, budget {budget} B ({source})")
        if size > budget:
            notes.append(f"orchestrator prompt ({label}) is {size} B, over budget {budget} B (prompt_budgets.orchestrator)")
    return {"lines": lines, "warnings": [] if strict else notes, "problems": notes if strict else []}

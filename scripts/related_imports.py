"""
MAS-Flow related-tests: static import relation between sources and tests.

Pure text analysis: no I/O, nothing analysed is ever imported, executed or compiled. Python goes
through `ast.parse` (syntax only), TypeScript through a few linear regexes on the first level of
import statements.

    names = python_modules(test_source, "tests/test_a.py")
    python_matches(names, "pkg/a.py")
"""
from __future__ import annotations

import ast
import posixpath
import re
import warnings

MAX_SOURCE_BYTES = 1024 * 1024
_SPEC = r"""(['"])([^'"\r\n]{1,500})\1"""
_WS = r"[ \t\r\n]*"
TS_PATTERNS = (
    rf"\bfrom{_WS}{_SPEC}",
    rf"\bimport{_WS}{_SPEC}",
    rf"\bimport{_WS}\({_WS}{_SPEC}",
    rf"\brequire{_WS}\({_WS}{_SPEC}",
)
TS_EXTENSIONS = (".ts", ".tsx")


class Unreadable(ValueError):
    """A source that cannot be analysed (the message never carries content or a file name)."""


def _package_of(test_path: str, level: int) -> str | None:
    """Dotted package a relative import of `level` dots starts from, '' at the project root, None above it."""
    parts = [p for p in posixpath.dirname(test_path).split("/") if p]
    up = level - 1
    if up > len(parts):
        return None
    return ".".join(parts[: len(parts) - up])


def python_modules(source: str, test_path: str) -> set[str]:
    """Dotted names of every import (any depth) in `source`; relative imports resolve against `test_path`'s folder."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise Unreadable(f"cannot parse python source ({type(exc).__name__})") from None
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package = _package_of(test_path, node.level)
                if package is None:
                    continue
                base = ".".join(p for p in (package, base) if p)
            if base:
                names.add(base)
            names.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names if alias.name != "*")
    return names


def python_matches(names: set[str], module_path: str) -> bool:
    """True when an imported name designates the project file `module_path` (by whole dotted components)."""
    if not module_path.endswith(".py"):
        return False
    dotted = module_path[: -len(".py")].replace("/", ".")
    if dotted == "__init__":
        return False
    if dotted.endswith(".__init__"):
        dotted = dotted[: -len(".__init__")]
    return any(n == dotted or n.endswith("." + dotted) or dotted.endswith("." + n) for n in names)


def ts_specifiers(source: str) -> set[str]:
    """String literals of `import … from`, `export … from`, `import 'x'`, `import('x')` and `require('x')`."""
    found: set[str] = set()
    for pattern in TS_PATTERNS:
        found.update(m.group(2) for m in re.finditer(pattern, source))
    return found


def ts_targets(test_path: str, specifier: str) -> set[str]:
    """Project-relative files a relative `specifier` can designate from `test_path` (empty for packages or escapes)."""
    if not (specifier.startswith("./") or specifier.startswith("../")):
        return set()
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(test_path), specifier))
    if joined == ".." or joined.startswith("../") or joined.startswith("/") or joined == ".":
        return set()
    out = {joined, *(joined + ext for ext in TS_EXTENSIONS), *(f"{joined}/index{ext}" for ext in TS_EXTENSIONS)}
    for js, ts in ((".jsx", ".tsx"), (".js", ".ts")):
        if joined.endswith(js):
            out.add(joined[: -len(js)] + ts)
    return out

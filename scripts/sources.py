"""Check the Kodi source map: each symbol is still here and each Kodi name it follows exists."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCES = Path(__file__).resolve().parent / "sources.json"


@lru_cache(maxsize=None)
def _symbols(path: Path) -> set[str]:
    """Qualified names of the file's classes and functions, plus "<module>"; none without a file."""
    if not path.is_file():
        return set()
    names = {"<module>"}

    def walk(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(prefix + child.name)
                walk(child, prefix + child.name + ".")

    walk(ast.parse(path.read_text(encoding="utf-8")))
    return names


def _defines(text: str, name: str) -> bool:
    """True when the Kodi source defines a class, function, member or constant of that name."""
    escaped = re.escape(name)
    if "::" in name:
        return re.search(rf"\b{escaped}\s*\(", text) is not None
    pattern = rf"\b{escaped}\s*[(=]|#define\s+{escaped}\b|\bclass\s+{escaped}\b|\b{escaped}::"
    return re.search(pattern, text) is not None


@lru_cache(maxsize=None)
def _kodi_text(clone: str, ref: str, path: str) -> str:
    """Text of a Kodi source file in one version of the clone, empty when it is not there."""
    return subprocess.run(["git", "-C", clone, "show", f"{ref}:{path}"],
                          capture_output=True, text=True).stdout


def _missing(row: dict, clone: str, ref: str):
    """Yield a line if the symbol is gone here, and one per followed Kodi file or name gone."""
    file, _, symbol = row["symbol"].partition(":")
    if symbol not in _symbols(REPO_ROOT / file):
        yield f"{row['symbol']}: not in this repo"
    for entry in row["kodi"]:
        path, _, name = entry.partition(":")
        text = _kodi_text(clone, ref, path)
        if not text:
            yield f"{row['symbol']}: {path} not at {ref}"
        elif name and not _defines(text, name):
            yield f"{row['symbol']}: {name} not in {path} at {ref}"


def main() -> int:
    """Check rows against an xbmc clone, upstream/master by default; 1 on a miss, 2 if no clone."""
    if len(sys.argv) < 2:
        print("usage: sources.py <xbmc clone> [ref]", file=sys.stderr)
        return 2
    clone = sys.argv[1]
    ref = sys.argv[2] if len(sys.argv) > 2 else "upstream/master"
    rows = json.loads(SOURCES.read_text(encoding="utf-8"))
    missing = [line for row in rows for line in _missing(row, clone, ref)]
    for line in missing:
        print(line)
    print(f"{len(rows)} rows, {len(missing)} missing at {ref}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())

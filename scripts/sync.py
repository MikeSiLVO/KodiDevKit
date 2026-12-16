"""Mirror the shared engine from KodiDevKit, the canonical copy, into kdk, or check it still is."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent

SHARED_LIB_DIRS = ("addon", "infoprovider", "polib", "reporting", "skin", "utils", "validation")

SHARED_LIB_FILES = ("__init__.py", "coredata.py")

SHARED_DATA = ("kodi_builtin_controls.xml",)
SHARED_DATA_DIRS = ("omega", "piers", "q", "kodi/omega", "kodi/piers", "kodi/q", "addon_schema")

SHARED_SCRIPTS = ("refresh.py", "windows.py")

# each repo's own front end: same path in both trees, different on purpose
FRONTEND = {
    "libs/infoprovider/loader.py",
    "libs/infoprovider/provider.py",
    "libs/reporting/text.py",
}

# never leaves KodiDevKit: needs Sublime, mdpopups or the live-Kodi client
EDITOR_ONLY = {
    "libs/sublime", "libs/kodi",
    "libs/infoprovider/tooltips.py", "libs/infoprovider/navigation.py",
    "libs/infoprovider/pystrings.py",
    "libs/reporting/html.py", "libs/reporting/server.py",
    "libs/utils/decorators.py",
}

EDITOR_ONLY_TESTS = {
    "run_tests.py", "test_hover.py",
    "test_negation_twin_filter.py", "test_report_filtering.py",
    "test_include_param_roles.py", "test_pystrings.py", "test_report_picker.py", "test_builtin.py",
    "test_report_server.py", "test_browse.py",
}

# --apply skips these files whole; move a divergence into a FRONTEND file where possible
EXEMPT: dict[str, set[str]] = {}


class StripDocs(ast.NodeTransformer):
    """Transformer dropping docstrings, leaving only the logic to compare."""

    def _strip(self, node):
        """Strip the node's docstring after visiting its children."""
        self.generic_visit(node)
        if (node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)):
            node.body = node.body[1:] or [ast.Pass()]
        return node

    visit_FunctionDef = _strip
    visit_AsyncFunctionDef = _strip
    visit_ClassDef = _strip
    visit_Module = _strip


def _bound_names(node) -> list[str]:
    """Plain names this statement assigns, empty for anything else."""
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _named_units(node, prefix=""):
    """Yield (qualified name, source) per function, method and assigned name, then the rest."""
    # statements binding no plain name still change behavior; compare them as one lump
    residual = []
    for child in node.body:
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + child.name, ast.unparse(child)
        elif isinstance(child, ast.ClassDef):
            yield from _named_units(child, prefix + child.name + ".")
        elif names := _bound_names(child):
            # whitelists and severity constants drift as readily as code
            for name in names:
                yield prefix + name, ast.unparse(child)
        else:
            residual.append(ast.unparse(child))
    if residual:
        yield f"<{prefix.rstrip('.')} body>" if prefix else "<module prelude>", "\n".join(residual)


def units(path: Path) -> dict[str, str]:
    """Comparable pieces of the file by qualified name, as source without docstrings."""
    try:
        tree = StripDocs().visit(ast.parse(path.read_text(encoding="utf-8")))
    except (OSError, SyntaxError):
        return {}
    return dict(_named_units(tree))


def find_kdk(explicit: str | None) -> Path:
    """Find kdk: the path given, KDK_ROOT, a sibling kdk folder or /mnt/c/kdk; exit when none is."""
    for candidate in (explicit, os.environ.get("KDK_ROOT"),
                      str(HERE.parent / "kdk"), "/mnt/c/kdk"):
        if candidate and (Path(candidate) / "src" / "kdk" / "libs").is_dir():
            return Path(candidate)
    sys.exit("Could not locate the kdk checkout; pass --kdk or set KDK_ROOT.")


def _mirrored_lib(rel: str) -> bool:
    """True when kdk mirrors the shared libs file: not a cache, frontend or editor-only file."""
    return ("__pycache__" not in rel and rel not in FRONTEND
            and not any(rel == e or rel.startswith(e + "/") for e in EDITOR_ONLY))


def pairs(kdk: Path):
    """Yield (label, canonical path, kdk path) for every file that mirrors."""
    engine = kdk / "src" / "kdk"
    for folder, names, root in (("libs", SHARED_LIB_FILES, engine), ("data", SHARED_DATA, engine),
                                ("scripts", SHARED_SCRIPTS, kdk)):
        for fname in names:
            src = HERE / folder / fname
            if src.is_file():
                yield f"{folder}/{fname}", src, root / folder / fname
    for sub in SHARED_DATA_DIRS:
        for src in sorted((HERE / "data" / sub).glob("*")):
            if src.is_file():
                rel = f"data/{sub}/{src.name}"
                yield rel, src, engine / rel
    for name in SHARED_LIB_DIRS:
        for src in sorted((HERE / "libs" / name).rglob("*.py")):
            rel = src.relative_to(HERE).as_posix()
            if _mirrored_lib(rel):
                yield rel, src, engine / rel
    for src in sorted((HERE / "tests").glob("*.py")):
        if src.name in EDITOR_ONLY_TESTS:
            continue
        rel = src.relative_to(HERE).as_posix()
        yield rel, src, kdk / rel


def versions(kdk: Path) -> tuple[str, str]:
    """KodiDevKit's newest messages.json version and kdk's __version__, which release as one."""
    released = [k for k in json.loads((HERE / "messages.json").read_text(encoding="utf-8")) if k[:1].isdigit()]
    ours = max(released, key=lambda v: tuple(int(p) for p in v.split(".")))
    init = (kdk / "src" / "kdk" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'^__version__ = "([^"]+)"', init, re.MULTILINE)
    return ours, found.group(1) if found else "unknown"


def _compare(rel: str, src: Path, dst: Path) -> tuple[str, list[str]]:
    """Compare a kdk file with ours: missing, same, text, exempt, or drift with its names."""
    if not dst.exists():
        return "missing", []
    if src.read_bytes() == dst.read_bytes():
        return "same", []
    if src.suffix != ".py":
        return "drift", ["<file contents>"]
    a, b = units(src), units(dst)
    differing = {name for name in a.keys() | b.keys() if a.get(name) != b.get(name)}
    unexpected = differing - EXEMPT.get(rel, set())
    if unexpected:
        return "drift", sorted(unexpected)
    return ("exempt" if differing else "text"), []


def _print_fixes(drifted: list[str], missing: list[str]) -> None:
    """Print which files --apply fixes and which need porting by hand."""
    auto = [rel for rel in drifted if rel not in EXEMPT] + missing
    manual = [rel for rel in drifted if rel in EXEMPT]
    print()
    if auto:
        print(f"`--apply` fixes {len(auto)}: " + ", ".join(auto))
    if manual:
        print(f"`--apply` will NOT touch {len(manual)} (declared divergent); port by hand "
              "or widen the entry in EXEMPT: " + ", ".join(manual))


def check(kdk: Path) -> int:
    """Check mirror and versions, print a summary; 1 on drift, a missing file or split versions."""
    found = [(rel, *_compare(rel, src, dst)) for rel, src, dst in pairs(kdk)]
    counts = Counter(state for _, state, _ in found)
    drifted = [(rel, names) for rel, state, names in found if state == "drift"]
    missing = [rel for rel, state, _ in found if state == "missing"]

    print(f"byte-identical: {counts['same']}   logic-identical (text differs): {counts['text']}   "
          f"declared-divergent: {counts['exempt']}   DRIFT: {len(drifted)}   missing: {len(missing)}")
    ours, theirs = versions(kdk)
    print(f"version: KodiDevKit {ours}   kdk {theirs}" + ("" if ours == theirs else "   MISMATCH"))
    for rel in missing:
        print(f"  MISSING in kdk: {rel}")
    for rel, names in drifted:
        print(f"  DRIFT {rel}")
        for n in names:
            print(f"      {n}")
    if drifted or missing:
        _print_fixes([rel for rel, _ in drifted], missing)
        return 1
    return int(ours != theirs)


def apply(kdk: Path) -> int:
    """Apply the mirror, copying each changed file into kdk, then confirm kdk still imports."""
    copied = 0
    for rel, src, dst in pairs(kdk):
        if rel in EXEMPT:
            continue
        if dst.exists() and src.read_bytes() == dst.read_bytes():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        print(f"  {rel} -> {dst.relative_to(kdk)}")
        copied += 1
    print(f"{copied} file(s) mirrored" if copied else "already in sync")
    if EXEMPT:
        print(f"{len(EXEMPT)} file(s) hold exempt symbols and were skipped; port those by hand.")
    return _verify_importable(kdk)


def _verify_importable(kdk: Path) -> int:
    """Verify kdk's engine imports, in a subprocess; 1 when the mirror broke it."""
    import subprocess
    probe = ("import importlib, pkgutil, sys; sys.path.insert(0, %r); import kdk.libs; "
             "[importlib.import_module(m.name) "
             "for m in pkgutil.walk_packages(kdk.libs.__path__, 'kdk.libs.')]" % str(kdk / "src"))
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    if result.returncode:
        print("\nMirror left kdk unimportable:")
        print("  " + (result.stderr.strip().splitlines() or ["?"])[-1])
        return 1
    print("kdk imports cleanly after mirroring.")
    return 0


def main() -> int:
    """Run --check or --apply against the kdk checkout found."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report drift without writing")
    ap.add_argument("--apply", action="store_true", help="copy canonical files into kdk")
    ap.add_argument("--kdk", help="path to the kdk checkout")
    args = ap.parse_args()
    if args.check == args.apply:
        ap.error("pass exactly one of --check or --apply")
    kdk = find_kdk(args.kdk)
    print(f"canonical: {HERE}\nkdk:       {kdk}\n")
    return check(kdk) if args.check else apply(kdk)


if __name__ == "__main__":
    sys.exit(main())

"""Check that every internal import (function-level ones too) names something that exists."""

import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "backend" / "src"
modules = {}
for path in SRC.rglob("*.py"):
    parts = list(path.relative_to(SRC).with_suffix("").parts)
    package = parts[-1] == "__init__"
    modules[".".join(parts[:-1] if package else parts)] = (path, package)


def names(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found |= {(a.asname or a.name).split(".")[0] for a in node.names}
    return found


trees = {name: ast.parse(path.read_text()) for name, (path, _) in modules.items()}
defined = {name: names(tree) for name, tree in trees.items()}
problems = []
for name, (path, package) in modules.items():
    base = name.split(".") if package else name.split(".")[:-1]
    for node in ast.walk(trees[name]):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("workbench") and alias.name not in modules:
                    problems.append(f"{path.relative_to(SRC)}:{node.lineno}: {alias.name}")
        if not isinstance(node, ast.ImportFrom):
            continue
        prefix = base[: len(base) - node.level + 1] if node.level else []
        target = ".".join(prefix + ([node.module] if node.module else []))
        if not target.startswith("workbench"):
            continue
        for alias in node.names:
            if f"{target}.{alias.name}" in modules:
                continue
            if target not in modules or alias.name not in defined[target]:
                problems.append(f"{path.relative_to(SRC)}:{node.lineno}: {target}.{alias.name}")

print("\n".join(problems) or f"ok: {len(modules)} modules")
sys.exit(bool(problems))

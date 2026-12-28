"""Mutation testing for the test suite (stdlib only).

Coverage says a line ran; it doesn't say any test would notice if the line were wrong. This
makes one small change at a time to a *copy* of the package, runs the suite against each, and
lists the changes no test caught ("survivors"). The working tree is never modified.

    python scripts/mutation_test.py                                # every module
    python scripts/mutation_test.py backtest/ signals/scoring.py   # a subset
    python scripts/mutation_test.py --json out.json                # keep every outcome
    python scripts/mutation_test.py --recheck out.json             # only its survivors

A survivor is one of: a missing test, an equivalent mutant (no observable difference), or
cosmetic (message text). A killed mutant only proves the tests pin *current* behaviour. It says
nothing about whether that behaviour is right; tests/test_spec_*.py exist for that.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

ROOT = Path(__file__).resolve().parents[1]
PKG = Path("src/congress_trades")

COMPARE = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq,
           ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot,
           ast.IsNot: ast.Is}
BINOP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
         ast.FloorDiv: ast.Mult, ast.Mod: ast.Mult, ast.Pow: ast.Mult, ast.BitAnd: ast.BitOr,
         ast.BitOr: ast.BitAnd}
CALLS = {"min": "max", "max": "min", "any": "all", "all": "any", "sorted": "list",
         "bisect_right": "bisect_left", "abs": "float", "lower": "upper", "upper": "lower"}
COSMETIC_KW = {"help", "description", "prog", "metavar"}
# zip(strict=) and dataclass(frozen=) are guards: flipping them changes nothing in valid code.
GUARD_KW = {"strict", "frozen"}


def _set(node: ast.AST, field: str, value) -> None:
    setattr(node, field, value)


def _const(value) -> ast.Constant:
    return ast.Constant(value)


def mutations(node: ast.AST) -> Iterator[tuple[str, str, object]]:
    """(description, field, new value) for each single change to make to ``node``."""
    if isinstance(node, ast.Compare):
        for i, op in enumerate(node.ops):
            ops = list(node.ops)
            ops[i] = COMPARE[type(op)]()
            yield f"{type(op).__name__}->{type(ops[i]).__name__}", "ops", ops
    elif isinstance(node, ast.BinOp | ast.AugAssign) and type(node.op) in BINOP:
        new = BINOP[type(node.op)]
        yield f"{type(node.op).__name__}->{new.__name__}", "op", new()
    elif isinstance(node, ast.BoolOp):
        new = ast.Or if isinstance(node.op, ast.And) else ast.And
        yield f"{type(node.op).__name__}->{new.__name__}", "op", new()
        for i in range(len(node.values)):
            if len(node.values) > 1:
                yield f"drop operand {i}", "values", node.values[:i] + node.values[i + 1:]
    elif isinstance(node, ast.If | ast.IfExp | ast.While):
        yield "negate condition", "test", ast.UnaryOp(ast.Not(), node.test)
    elif isinstance(node, ast.Return) and node.value is not None:
        if not (isinstance(node.value, ast.Constant) and node.value.value is None):
            yield "return None", "value", _const(None)
    elif isinstance(node, ast.comprehension):
        for i in range(len(node.ifs)):
            yield f"drop filter {i}", "ifs", node.ifs[:i] + node.ifs[i + 1:]
    elif isinstance(node, ast.Slice):
        for f in ("lower", "upper"):
            if getattr(node, f) is not None:
                yield f"drop slice {f}", f, None
    elif isinstance(node, ast.Call):
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in CALLS:
            func = copy.deepcopy(node.func)
            _set(func, "id" if isinstance(func, ast.Name) else "attr", CALLS[name])
            yield f"{name}->{CALLS[name]}", "func", func
        for i, kw in enumerate(node.keywords):
            if kw.arg and kw.arg not in COSMETIC_KW | GUARD_KW:
                yield f"drop {kw.arg}=", "keywords", node.keywords[:i] + node.keywords[i + 1:]
    elif isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool):
            yield f"{v}->{not v}", "value", not v
        elif isinstance(v, int):
            yield f"{v}->{v + 1}", "value", v + 1
        elif isinstance(v, float):
            yield f"{v}->{v * 2 + 1}", "value", v * 2 + 1
        elif isinstance(v, str) and v:
            yield f"{v[:30]!r}->'XX'+", "value", "XX" + v


def _skip(node: ast.AST, parent: ast.AST, field: str) -> bool:
    """Parts of the tree with no runtime behaviour to test."""
    if field in {"annotation", "returns"}:
        return True
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return True  # docstring
    if isinstance(node, ast.ImportFrom | ast.Import):
        return True
    if isinstance(node, ast.keyword) and node.arg in COSMETIC_KW | GUARD_KW:
        return True
    return isinstance(parent, ast.FormattedValue) and field == "format_spec"


def _walk(node: ast.AST, path=(), message=False) -> Iterator[tuple[tuple, ast.AST]]:
    # Wording of errors and printed lines isn't behaviour; the logic inside them still is.
    message = (message or isinstance(node, ast.Raise)
               or isinstance(node, ast.Call) and getattr(node.func, "id", "") == "print")
    if not (message and isinstance(node, ast.Constant) and isinstance(node.value, str)):
        yield path, node
    for field, value in ast.iter_fields(node):
        for i, child in enumerate(value) if isinstance(value, list) else [(None, value)]:
            if isinstance(child, ast.AST) and not _skip(child, node, field):
                yield from _walk(child, (*path, (field, i)), message)


def _at(tree: ast.AST, path: tuple) -> ast.AST:
    for field, i in path:
        tree = getattr(tree, field)
        if i is not None:
            tree = tree[i]
    return tree


def _delete_statement(tree: ast.Module, path: tuple) -> ast.Module | None:
    """Replace a side-effecting statement with ``pass``."""
    (field, i) = path[-1]
    if i is None:
        return None
    new = copy.deepcopy(tree)
    getattr(_at(new, path[:-1]), field)[i] = ast.Pass()
    return new


def _entry(tree: ast.AST, path: tuple) -> int:
    """First line of the innermost function whose body contains ``path``; 0 = runs on import
    (module and class level, decorators, default arguments)."""
    for k in range(len(path) - 1, -1, -1):
        node = _at(tree, path[:k])
        if isinstance(node, ast.FunctionDef) and path[k][0] == "body":
            return min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return 0


def generate(source: str) -> Iterator[tuple[int, int, str, str, str]]:
    """(line, function entry line, scope, description, mutated source)."""
    tree = ast.parse(source)
    for path, node in _walk(tree):
        entry = _entry(tree, path)
        line = getattr(node, "lineno", None)
        if line is None:
            line = min((n.lineno for n in ast.walk(node) if hasattr(n, "lineno")), default=0)
        scope = ".".join(n.name for k in range(len(path) + 1)
                         if isinstance(n := _at(tree, path[:k]),
                                       ast.FunctionDef | ast.ClassDef))
        if isinstance(node, ast.Expr | ast.AugAssign | ast.Continue | ast.Break | ast.Raise):
            if (new := _delete_statement(tree, path)) is not None:
                yield line, entry, scope, f"delete {type(node).__name__}", ast.unparse(new)
        for desc, field, value in mutations(node):
            new = copy.deepcopy(tree)
            _set(_at(new, path), field, copy.deepcopy(value))
            yield line, entry, scope, desc, ast.unparse(ast.fix_missing_locations(new))


# Pytest plugin: records which package functions a test file enters (and which modules it
# imports), so each mutant only runs the test files that can possibly notice it.
TRACER = """
import json, os, sys
SRC, seen = os.environ["MUT_SRC"], set()
def tracer(frame, event, arg):
    code = frame.f_code
    if code.co_filename.startswith(SRC):
        first = 0 if code.co_name == "<module>" else code.co_firstlineno
        seen.add((code.co_filename[len(SRC) + 1:], first))
sys.settrace(tracer)
def pytest_sessionfinish():
    sys.settrace(None)
    with open(os.environ["MUT_OUT"], "w") as f:
        json.dump(sorted(seen), f)
"""


def _env(box: Path) -> dict[str, str]:
    # A stale .pyc (same size, same mtime second) would silently run the wrong mutant.
    return {**os.environ, "PYTHONPATH": f"{box / 'src'}{os.pathsep}{box}",
            "PYTHONDONTWRITEBYTECODE": "1"}


def _pytest(*args: str) -> list[str]:
    return [sys.executable, "-B", "-m", "pytest", "-x", "-q", "--no-header",
            "-p", "no:cacheprovider", *args]


def trace(box: Path, test_file: str) -> set[tuple[str, int]]:
    out = box / "seen.json"
    (box / "mut_tracer.py").write_text(TRACER)
    env = {**_env(box), "MUT_SRC": str(box / PKG), "MUT_OUT": str(out)}
    subprocess.run(_pytest("-p", "mut_tracer", test_file), cwd=box, env=env, check=True,
                   capture_output=True)
    return {(f, n) for f, n in json.loads(out.read_text())}


def run_suite(box: Path, timeout: float, tests: list[str]) -> str:
    try:
        p = subprocess.run(_pytest(*tests), cwd=box, env=_env(box), capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    # 3 = pytest died, e.g. the mutant calls sys.exit() on import. 4 and 5 are our mistake.
    if p.returncode not in (0, 1, 2, 3):
        raise RuntimeError(f"pytest exited {p.returncode}:\n{p.stdout[-800:]}{p.stderr[-800:]}")
    return "survived" if p.returncode == 0 else "killed"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("only", nargs="*", help="Path prefixes inside the package")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--tests", nargs="*", default=[], help="Limit to these test files")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--json", type=Path, help="Write every mutant's outcome here")
    ap.add_argument("--recheck", type=Path, metavar="JSON",
                    help="Only rerun the survivors of an earlier --json run")
    args = ap.parse_args()

    pkg = args.root / PKG
    files = [p for p in sorted(pkg.rglob("*.py")) if "sync-conflict" not in p.name
             and (not args.only or str(p.relative_to(pkg)).startswith(tuple(args.only)))]
    ignore = shutil.ignore_patterns("__pycache__", "*sync-conflict*")
    with tempfile.TemporaryDirectory() as tmp:
        boxes: Queue[Path] = Queue()
        for i in range(args.jobs):
            box = Path(tmp) / str(i)
            shutil.copytree(args.root / "src", box / "src", ignore=ignore)
            shutil.copytree(args.root / "tests", box / "tests", ignore=ignore)
            shutil.copy(args.root / "pyproject.toml", box)
            for extra in ("scripts", "docs"):  # some tests import or read these
                if (args.root / extra).is_dir():
                    shutil.copytree(args.root / extra, box / extra, ignore=ignore)
            boxes.put(box)

        tests = args.tests or [str(p.relative_to(args.root)) for p in
                               sorted((args.root / "tests").glob("test_*.py"))
                               if "sync-conflict" not in p.name]

        def traced(test_file):
            box = boxes.get()
            try:
                return trace(box, test_file)
            finally:
                boxes.put(box)

        with ThreadPoolExecutor(args.jobs) as pool:
            reach = dict(zip(tests, pool.map(traced, tests), strict=True))

        # Control: the unmutated source, round-tripped through ast, must pass.
        box = boxes.get()
        for f in files:
            (box / f.relative_to(args.root)).write_text(ast.unparse(ast.parse(f.read_text())))
        if run_suite(box, args.timeout, tests) != "survived":
            print("control run failed: the suite must pass on unmutated code first")
            return 2
        for f in files:
            shutil.copy(f, box / f.relative_to(args.root))
        boxes.put(box)

        def one(job):
            f, line, entry, scope, desc, src = job
            name = str(f.relative_to(pkg))
            result = {"file": name, "line": line, "scope": scope, "mutation": desc}
            relevant = [t for t in tests if (name, entry) in reach[t]]
            if not relevant:
                return {**result, "status": "survived", "reached": False}
            box = boxes.get()
            target = box / f.relative_to(args.root)
            try:
                target.write_text(src)
                status = run_suite(box, args.timeout, relevant)
            finally:
                shutil.copy(f, target)
                boxes.put(box)
            return {**result, "status": status, "reached": True}

        jobs = [(f, *m) for f in files for m in generate(f.read_text())]
        if args.recheck:
            # Generation is deterministic, so position identifies a mutant.
            earlier = json.loads(args.recheck.read_text())
            if len(earlier) != len(jobs):
                raise SystemExit("--recheck needs a run over the same source and modules")
            jobs = [j for j, r in zip(jobs, earlier, strict=True) if r["status"] == "survived"]
        print(f"{len(jobs)} mutants in {len(files)} files, {args.jobs} workers", flush=True)
        with ThreadPoolExecutor(args.jobs) as pool:
            results = list(pool.map(one, jobs))

    if args.json:
        args.json.write_text(json.dumps(results, indent=1))
    by_file: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_file[r["file"]].append(r)
    for name, rs in by_file.items():
        alive = [r for r in rs if r["status"] == "survived"]
        print(f"{name:<32} {len(rs) - len(alive):>4}/{len(rs):<4} killed "
              f"{1 - len(alive) / len(rs):>6.1%}")
        for r in alive:
            note = "" if r["reached"] else "  (never executed)"
            print(f"    {name}:{r['line']} {r['scope']}: {r['mutation']}{note}")
    killed = sum(r["status"] != "survived" for r in results)
    print(f"TOTAL {killed}/{len(results)} killed {killed / max(1, len(results)):.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

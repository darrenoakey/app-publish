"""Release check: whole-repo static gates plus the real tests a change can break.

Static gates (format, lint, compile, banned words, missing tests, secret access) always
cover the whole repo. Test files are selected by impact: a test runs when the change
touches anything it reaches through imports or by naming a file. A change that cannot be
mapped runs every test, so an unknown is never a silent gap.
"""

import ast
import functools
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dazpycheck.main import check_banned_words_in_file, should_require_test
from dazpycheck.secret_scan import check_legacy_secret_access
from dazpycheck.test_runner import run_test_on_file

ROOT = Path(__file__).resolve().parent.parent
CODE_DIRS = ("src", "templates")
MAIN = "main"
LINE_LENGTH = "--line-length=120"


# ##################################################################
# git lines
# output lines of one git query, or None when git cannot answer it
def git_lines(root: Path, *args: str) -> list[str] | None:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    return result.stdout.splitlines() if result.returncode == 0 else None


# ##################################################################
# changed files
# committed, uncommitted and untracked paths that differ from main; None when unknown
def changed_files(root: Path) -> set[str] | None:
    base = git_lines(root, "merge-base", "HEAD", MAIN)
    if not base:
        return None
    changed = git_lines(root, "diff", "--name-only", "--no-renames", base[0])
    untracked = git_lines(root, "ls-files", "--others", "--exclude-standard")
    if changed is None or untracked is None:
        return None
    return set(changed) | set(untracked)


# ##################################################################
# code files
# text of every python file and everything under the code directories, by repo-relative path
def code_files(root: Path) -> dict[str, str]:
    names = git_lines(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", *CODE_DIRS, "*.py")
    if not names:
        raise SystemExit(f"ERROR: git lists no code files under {root}")
    present = sorted(name for name in set(names) if (root / name).is_file())
    return {name: (root / name).read_text(encoding="utf-8", errors="ignore") for name in present}


# ##################################################################
# syntax nodes
# every syntax node of one python file, parsed once
@functools.lru_cache(maxsize=None)
def syntax_nodes(text: str) -> tuple[ast.AST, ...]:
    return tuple(ast.walk(ast.parse(text)))


# ##################################################################
# imported files
# repo files one python file imports, from src or from its own directory
def imported_files(name: str, text: str, files: dict[str, str]) -> set[str]:
    modules: set[str] = set()
    for node in syntax_nodes(text):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = f"{node.module}." if node.module else ""
            modules.update(prefix + alias.name for alias in node.names)
    found: set[str] = set()
    for module in modules:
        parts = module.split(".")
        for base in {"src", str(Path(name).parent)}:
            for end in range(1, len(parts) + 1):
                stem = "/".join([base, *parts[:end]])
                found.update({f"{stem}.py", f"{stem}/__init__.py"} & files.keys())
    return found


# ##################################################################
# named text
# where one file can name another: whole text, or for python every string that is not
# just printed, since a usage hint such as print("python3 src/x.py") depends on nothing
def named_text(name: str, text: str) -> str:
    if not name.endswith(".py"):
        return text
    nodes = syntax_nodes(text)
    printed = {
        id(part)
        for call in nodes
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "print"
        for part in ast.walk(call)
    }
    strings = (node for node in nodes if isinstance(node, ast.Constant) and id(node) not in printed)
    return "\n".join(node.value for node in strings if isinstance(node.value, str))


# ##################################################################
# reached files
# for each test file, everything its result can depend on inside the repo
def reached_files(files: dict[str, str]) -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for name, text in files.items():
        named = named_text(name, text)
        edges[name] = {other for other in files if other != name and Path(other).name in named}
        if name.endswith(".py"):
            edges[name] |= imported_files(name, text, files)
        if name.endswith("_test.py"):
            edges[name] |= {name.replace("_test.py", ".py")} & files.keys()
    reached = {}
    for test in (name for name in files if name.endswith("_test.py")):
        seen: set[str] = set()
        queue = [test]
        while queue:
            current = queue.pop()
            if current not in seen:
                seen.add(current)
                queue.extend(edges[current])
        reached[test] = seen
    return reached


# ##################################################################
# is prose
# documentation and artwork that no code path loads
def is_prose(name: str) -> bool:
    return name.startswith("docs/") or name in {"AGENTS.md", "README.md", "banner.jpg", ".gitignore"}


# ##################################################################
# select tests
# the tests a change can break and the reason; anything unmapped selects all of them
def select_tests(changed: set[str] | None, files: dict[str, str]) -> tuple[list[str], str]:
    reached = reached_files(files)
    everything = sorted(reached)
    if not changed:
        return everything, "no change against main could be established"
    selected: set[str] = set()
    for name in sorted(changed):
        if is_prose(name):
            continue
        hits = {test for test, seen in reached.items() if name in seen}
        if not hits or name == "src/gate_check.py":
            return everything, f"{name} can affect any test"
        selected |= hits
    return sorted(selected), f"reached by {len(changed)} changed file(s)"


# ##################################################################
# static errors
# whole-repo checks that need no test run
def static_errors(root: Path, files: dict[str, str]) -> list[str]:
    errors = []
    ruff = [sys.executable, "-m", "ruff"]
    subprocess.run([*ruff, "format", LINE_LENGTH, str(root)], capture_output=True)
    lint = subprocess.run([*ruff, "check", "--fix", LINE_LENGTH, str(root)], capture_output=True, text=True)
    if lint.returncode != 0:
        errors.append(lint.stdout + lint.stderr)
    for name in (name for name in files if name.endswith(".py")):
        path = root / name
        try:
            compile(path.read_bytes(), name, "exec")
        except SyntaxError as error:
            errors.append(f"{name}: {error}")
        if name.endswith("_test.py"):
            if name.replace("_test.py", ".py") not in files:
                errors.append(f"{name} has no source file")
        elif not should_require_test(str(path)):
            continue
        elif name.replace(".py", "_test.py") not in files:
            errors.append(f"Missing test file for {name}")
        ok, message = check_banned_words_in_file(str(path))
        if not ok:
            errors.append(message)
    ok, message = check_legacy_secret_access(str(root))
    if not ok:
        errors.append(message)
    return errors


# ##################################################################
# timed test
# one test file in its own process with its coverage floor, and how long it took
def timed_test(root: Path, name: str) -> tuple[str, float, bool, str]:
    started = time.monotonic()
    ok, message = run_test_on_file(str(root / name))
    return name, time.monotonic() - started, ok, message


# ##################################################################
# main
# static gates first, then the selected tests in parallel, with timings in the gate log
def main(root: Path = ROOT) -> int:
    started = time.monotonic()
    changed = changed_files(root)
    files = code_files(root)
    errors = static_errors(root, files)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    selected, reason = select_tests(changed, files)
    total = sum(name.endswith("_test.py") for name in files)
    print(f"static gates {time.monotonic() - started:.1f}s; running {len(selected)}/{total} test files: {reason}")
    with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
        results = list(pool.map(lambda name: timed_test(root, name), selected))
    for name, seconds, ok, message in sorted(results, key=lambda result: -result[1]):
        print(f"{seconds:7.1f}s {'ok  ' if ok else 'FAIL'} {name}")
        if not ok:
            print(message, file=sys.stderr)
    print(f"check total {time.monotonic() - started:.1f}s")
    return 0 if all(ok for _, _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())

import subprocess
from pathlib import Path

import pytest

import gate_check as gate

FILES = {
    "src/alpha.py": 'ROOT = 1\nprint("run python3 src/delta.py")\n',
    "src/alpha_test.py": "from alpha import ROOT\n",
    "src/pkg/__init__.py": "",
    "src/pkg/beta.py": "import json\nfrom alpha import ROOT\n",
    "src/pkg/beta_test.py": "from pkg import beta\n",
    "src/pkg/gamma.py": "import re\n",
    "src/pkg/gamma_test.py": 'import pkg.gamma\n\nTEMPLATE = "flow.yml"\n',
    "src/delta.py": "import sys\n\nprint(sys.argv)\n",
    "src/delta_test.py": 'SCRIPT = "delta.py"\n',
    "templates/flow.yml": "run: python omega.py\n",
    "templates/release/omega.py": "import os\n",
    "templates/release/omega_test.py": "import omega\n",
    "templates/unread.erb": "nothing names this\n",
}
ALL = sorted(name for name in FILES if name.endswith("_test.py"))


def git(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=Gate Test", "-c", "user.email=gate@example.com"]
    subprocess.run(["git", *identity, *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name, text in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / ".gitignore").write_text("__pycache__/\n")
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    git(tmp_path, "checkout", "-b", "work")
    return tmp_path


@pytest.mark.parametrize(
    ("changed", "tests"),
    [
        ("src/alpha.py", ["src/alpha_test.py", "src/pkg/beta_test.py"]),
        ("src/pkg/beta.py", ["src/pkg/beta_test.py"]),
        ("src/pkg/beta_test.py", ["src/pkg/beta_test.py"]),
        ("src/pkg/__init__.py", ["src/pkg/beta_test.py", "src/pkg/gamma_test.py"]),
        ("src/delta.py", ["src/delta_test.py"]),
        ("templates/flow.yml", ["src/pkg/gamma_test.py"]),
        ("templates/release/omega.py", ["src/pkg/gamma_test.py", "templates/release/omega_test.py"]),
        ("docs/guide.md", []),
    ],
)
def test_a_change_selects_every_test_that_reaches_it(changed, tests):
    assert gate.select_tests({changed}, FILES)[0] == tests


@pytest.mark.parametrize(
    "changed",
    [None, set(), {"run"}, {"requirements.txt"}, {"src/deleted.py"}, {"templates/unread.erb"}, {"src/gate_check.py"}],
)
def test_an_unmapped_change_runs_every_test(changed):
    assert gate.select_tests(changed, FILES)[0] == ALL
    assert gate.select_tests((changed or set()) | {"no/such/file"}, FILES)[0] == ALL


def test_committed_edited_new_and_deleted_files_all_count_as_changed(repo):
    assert gate.changed_files(repo) == set()
    (repo / "src/alpha.py").write_text("ROOT = 2\n")
    git(repo, "commit", "-am", "edit")
    (repo / "src/delta.py").write_text("import json\n")
    (repo / "src/extra.py").write_text("")
    (repo / "src/pkg/gamma.py").unlink()
    assert gate.changed_files(repo) == {"src/alpha.py", "src/delta.py", "src/extra.py", "src/pkg/gamma.py"}
    assert "src/extra.py" in gate.code_files(repo)
    assert "src/pkg/gamma.py" not in gate.code_files(repo)


def test_a_repository_without_main_reports_an_unknown_change(repo):
    git(repo, "branch", "-D", "main")
    assert gate.changed_files(repo) is None


def test_static_gates_reject_broken_untested_and_banned_code(repo):
    (repo / "src/delta.py").write_text("def broken(:\n")
    (repo / "src/lonely.py").write_text("VALUE = 1\n")
    (repo / "src/alpha_test.py").write_text("NOTE = '" + "mo" + "ck'\n")
    (repo / "src/orphan_test.py").write_text("VALUE = 1\n")
    errors = "\n".join(gate.static_errors(repo, gate.code_files(repo)))
    assert "src/delta.py" in errors
    assert "Missing test file for src/lonely.py" in errors
    assert "src/orphan_test.py has no source file" in errors
    assert "alpha_test.py:1: Banned word" in errors


def test_a_failing_selected_test_fails_the_check(repo, capsys):
    source = "from alpha import ROOT\n\n\ndef test_root():\n    assert ROOT == {}\n"
    git(repo, "rm", "-r", "src/pkg", "templates")
    git(repo, "commit", "-m", "keep alpha and delta")
    git(repo, "branch", "-f", "main")
    (repo / "src/alpha_test.py").write_text(source.format(2))
    assert gate.main(repo) == 1
    out = capsys.readouterr()
    assert "running 1/2 test files" in out.out and "FAIL src/alpha_test.py" in out.out
    assert "assert 1 == 2" in out.err
    (repo / "src/alpha_test.py").write_text(source.format(1))
    assert gate.main(repo) == 0

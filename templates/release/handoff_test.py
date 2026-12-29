"""handoff.py: its storage rules on plain data, and its refusals against the live GitHub API.

Nothing here writes. The live calls read this public repository, which must be refused.
"""

import hashlib
import json
import re
import subprocess
from pathlib import Path

import handoff
import pytest

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "iphone-build-test-private-handoff.yml"
PUBLIC_REPOSITORY = "darrenoakey/app-publish"
REPO = {"id": 1, "owner": {"id": 2}, "private": True}
RELEASE = {"id": 7, "tag_name": "draft-tag", "draft": True}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    values = {
        "HANDOFF_REPOSITORY": PUBLIC_REPOSITORY,
        "HANDOFF_REPO_ID": "1",
        "HANDOFF_OWNER_ID": "2",
        "HANDOFF_DRAFT_ID": "7",
        "HANDOFF_DRAFT_TAG": "draft-tag",
        "GITHUB_RUN_ID": "99",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_the_configured_private_draft_is_accepted():
    handoff.check_repository(REPO)
    handoff.check_release(RELEASE)


@pytest.mark.parametrize(
    ("change", "message"),
    [({"private": False}, "not private"), ({"id": 5}, "identity changed"), ({"owner": {"id": 5}}, "identity changed")],
)
def test_wrong_repository_is_refused(change, message):
    with pytest.raises(SystemExit, match=message):
        handoff.check_repository({**REPO, **change})


@pytest.mark.parametrize("change", [{"draft": False}, {"id": 8}, {"tag_name": "other"}])
def test_wrong_release_is_refused(change):
    with pytest.raises(SystemExit, match="private draft release"):
        handoff.check_release({**RELEASE, **change})


def test_asset_names_are_per_run_and_never_reused(monkeypatch):
    names = handoff.asset_names(["out/App.zip"])
    assert names == ["run-99-1-App.zip"]
    handoff.check_no_clash(names, [{"name": "run-98-1-App.zip"}])
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        handoff.check_no_clash(names, [{"name": names[0]}])
    with pytest.raises(SystemExit, match="share one asset name"):
        handoff.asset_names(["a/App.zip", "b/App.zip"])
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    with pytest.raises(SystemExit, match="not the first attempt"):
        handoff.asset_names(["App.zip"])


def test_a_stored_asset_must_match_size_digest_and_state():
    data = b"unsigned product"
    good = {
        "id": 3,
        "name": "App.zip",
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
        "state": "uploaded",
    }
    assert handoff.confirm("App.zip", data, [good])["id"] == 3
    for change in ({"size": 1}, {"digest": "sha256:0"}, {"state": "starter"}, {"name": "Other.zip"}):
        with pytest.raises(SystemExit, match="does not match"):
            handoff.confirm("App.zip", data, [{**good, **change}])


@pytest.mark.parametrize("command", ["preflight", "package"])
def test_the_live_public_repository_is_refused(command, monkeypatch, tmp_path):
    product = tmp_path / "App.zip"
    product.write_bytes(b"unsigned product")
    with pytest.raises(SystemExit, match="identity changed"):
        handoff.main(["handoff.py", command, str(product)])
    live = json.loads(subprocess.check_output(["gh", "api", f"repos/{PUBLIC_REPOSITORY}"], timeout=60))
    monkeypatch.setenv("HANDOFF_REPO_ID", str(live["id"]))
    monkeypatch.setenv("HANDOFF_OWNER_ID", str(live["owner"]["id"]))
    with pytest.raises(SystemExit, match="not private"):
        handoff.main(["handoff.py", command, str(product)])


def test_missing_setting_and_bad_command_are_refused(monkeypatch):
    with pytest.raises(SystemExit, match="preflight"):
        handoff.main(["handoff.py", "publish", "App.zip"])
    monkeypatch.setenv("HANDOFF_REPOSITORY", "")
    with pytest.raises(SystemExit, match="HANDOFF_REPOSITORY is not set"):
        handoff.main(["handoff.py", "preflight", "App.zip"])


def test_the_workflow_sets_every_required_value_and_is_opt_in():
    package = WORKFLOW.read_text().partition("\n  package:")[2]
    for name in set(re.findall(r"HANDOFF_[A-Z_]+", Path(handoff.__file__).read_text())):
        assert re.search(rf"^      {name}: \S", package, re.M), name
    for condition in (
        "github.event_name == 'workflow_dispatch'",
        "inputs.mode == 'package'",
        "github.event.repository.private",
        "github.repository_id == '",
        "vars.HANDOFF_DRAFT_ID != ''",
    ):
        assert condition in package.partition("runs-on")[0]
    steps = ("handoff.py preflight", "xcodebuild archive", 'release/handoff.py" package')
    assert [package.index(step) for step in steps] == sorted(package.index(step) for step in steps)

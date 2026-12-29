import copy
import hashlib
import io
import json
import tarfile

import pytest

from modules import handoff_readback as h

SPEC = {
    "repository": "darrenoakey/app-publish",
    "repository_id": 1,
    "owner_id": 2,
    "draft_id": 7,
    "draft_tag": "draft-tag",
    "bundle_id": "me.app",
}
COMMIT = "a" * 40
WORKFLOW = ".github/workflows/unsigned-release.yml"
RUN = {
    "id": 99,
    "head_sha": COMMIT,
    "event": "workflow_dispatch",
    "status": "completed",
    "conclusion": "success",
    "run_attempt": 1,
    "path": WORKFLOW,
    "repository": {"id": 1},
}
PACKAGE = b"package bytes"
SHA = hashlib.sha256(PACKAGE).hexdigest()
MANIFEST = {
    "schema_version": 2,
    "git_sha": COMMIT,
    "run_id": "99",
    "run_attempt": "1",
    "repository_id": "1",
    "app": {"CFBundleIdentifier": "me.app"},
    "package": {"name": "App.tar.gz", "size": len(PACKAGE), "sha256": SHA},
}


def receipt(name, number, data=PACKAGE):
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    return {"id": number, "name": f"run-99-1-{name}", "size": len(data), "digest": digest}


ASSETS = [receipt("App.tar.gz", 11), receipt("manifest.json", 12)]
LOG = "".join(f"2026-12-30T00:00:00.0Z HANDOFF {json.dumps(a)}\n" for a in ASSETS)


def test_every_link_of_a_good_run_is_accepted():
    h.check_storage(
        {"id": 1, "owner": {"id": 2}, "private": True}, {"id": 7, "tag_name": "draft-tag", "draft": True}, SPEC
    )
    h.check_run(RUN, COMMIT, WORKFLOW, SPEC)
    assert h.package_job([{"id": 5, "name": "package", "conclusion": "success"}]) == 5
    wanted = h.receipts(LOG, 99)
    h.check_assets(wanted, [{**a, "state": "uploaded"} for a in ASSETS])
    h.check_bytes("App.tar.gz", PACKAGE, wanted["App.tar.gz"])
    assert h.check_manifest(MANIFEST, RUN, wanted, SPEC) == "App.tar.gz"


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": "b" * 40},
        {"event": "push"},
        {"conclusion": "failure"},
        {"run_attempt": 2},
        {"path": ".github/workflows/other.yml"},
        {"repository": {"id": 3}},
    ],
)
def test_any_other_run_is_refused(change):
    with pytest.raises(h.Refused, match="not an acceptable release run"):
        h.check_run({**RUN, **change}, COMMIT, WORKFLOW, SPEC)


def test_public_moved_or_published_storage_is_refused():
    repo, release = {"id": 1, "owner": {"id": 2}, "private": True}, {"id": 7, "tag_name": "draft-tag", "draft": True}
    for bad_repo, bad_release in (
        ({**repo, "private": False}, release),
        ({**repo, "id": 9}, release),
        (repo, {**release, "draft": False}),
        (repo, {**release, "tag_name": "x"}),
    ):
        with pytest.raises(h.Refused):
            h.check_storage(bad_repo, bad_release, SPEC)


def test_replaced_asset_changed_bytes_and_foreign_receipts_are_refused():
    wanted = h.receipts(LOG, 99)
    replaced = [{**a, "id": a["id"] + 100, "state": "uploaded"} for a in ASSETS]
    with pytest.raises(h.Refused, match="not the file the run stored"):
        h.check_assets(wanted, replaced)
    with pytest.raises(h.Refused, match="does not match its receipt"):
        h.check_bytes("App.tar.gz", b"other", wanted["App.tar.gz"])
    with pytest.raises(h.Refused, match="unexpected receipt"):
        h.receipts(LOG, 98)
    with pytest.raises(h.Refused, match="unexpected receipt"):
        h.receipts("HANDOFF " + json.dumps(receipt("../up", 13)), 99)
    with pytest.raises(h.Refused, match="no receipt for manifest.json"):
        h.receipts("nothing", 99)
    with pytest.raises(h.Refused, match="no single successful package job"):
        h.package_job([{"id": 5, "name": "package", "conclusion": "cancelled"}])


def test_manifest_for_another_run_app_or_package_is_refused():
    wanted = h.receipts(LOG, 99)
    for key, value in (("run_id", "98"), ("git_sha", "b" * 40), ("app", {"CFBundleIdentifier": "you.app"})):
        with pytest.raises(h.Refused):
            h.check_manifest({**MANIFEST, key: value}, RUN, wanted, SPEC)
    swapped = copy.deepcopy(MANIFEST)
    swapped["package"]["sha256"] = "0" * 64
    with pytest.raises(h.Refused, match="package does not match"):
        h.check_manifest(swapped, RUN, wanted, SPEC)


def tar(path, *names):
    with tarfile.open(path, "w:gz") as stream:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = 1
            stream.addfile(info, io.BytesIO(b"x"))
    return path


def test_extract_returns_the_one_app_and_refuses_escapes(tmp_path):
    good = tar(tmp_path / "good.tar.gz", "App.xcarchive/Products/Applications/App.app/Info.plist")
    assert h.extract(good, tmp_path / "good").name == "App.app"
    with pytest.raises(h.Refused, match="not safe to unpack"):
        h.extract(tar(tmp_path / "bad.tar.gz", "../escaped"), tmp_path / "bad")
    assert not (tmp_path / "escaped").exists()
    with pytest.raises(h.Refused, match="exactly one archive"):
        h.extract(tar(tmp_path / "none.tar.gz", "App.xcarchive/readme"), tmp_path / "none")


def test_unapproved_app_and_the_live_public_repository_are_refused(tmp_path):
    with pytest.raises(h.Refused, match="no approved private draft release"):
        h.readback({}, "golf", 99, COMMIT, WORKFLOW, tmp_path / "out")
    config = {"apps": {"golf": {"handoff": SPEC}}}
    with pytest.raises(h.Refused, match="40-character"):
        h.readback(config, "golf", 99, "abc", WORKFLOW, tmp_path / "out")
    with pytest.raises(h.Refused):
        h.readback(config, "golf", 99, COMMIT, WORKFLOW, tmp_path / "out")
    assert not (tmp_path / "out").exists()

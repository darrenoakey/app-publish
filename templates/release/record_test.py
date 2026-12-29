import hashlib
import json
import plistlib
import tarfile
from pathlib import Path

import pytest
import record

INFO = {
    "CFBundleIdentifier": "me.app",
    "CFBundleShortVersionString": "3",
    "CFBundleVersion": "2612300900",
    "BuildMachineOSBuild": "26A434",
    "DTXcodeBuild": "27B52",
    "DTSDKName": "iphoneos27.2",
}


@pytest.fixture
def archive(tmp_path, monkeypatch):
    for key, name in record.RUN_VALUES.items():
        monkeypatch.setenv(name, {"run_attempt": "1", "run_id": "99"}.get(key, key))
    app = tmp_path / "App-unsigned.xcarchive" / "Products" / "Applications" / "App.app"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps(INFO))
    (app / "link").symlink_to("Info.plist")
    return tmp_path / "App-unsigned.xcarchive"


def test_package_and_manifest_name_the_run_and_the_exact_bytes(archive, tmp_path):
    out = tmp_path / "out"
    assert record.main(["--archive", str(archive), "--build-number", "2612300900", "--out", str(out)]) == 0
    manifest = json.loads((out / "manifest.json").read_text())
    data = (out / "App-unsigned.xcarchive.tar.gz").read_bytes()
    assert manifest["package"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert (manifest["git_sha"], manifest["run_id"], manifest["run_attempt"]) == ("git_sha", "99", "1")
    assert manifest["app"] == INFO and manifest["schema_version"] == 2
    assert (out / "build_number.txt").read_text() == "2612300900\n"
    with tarfile.open(out / "App-unsigned.xcarchive.tar.gz") as stream:
        assert {Path(n).parts[0] for n in stream.getnames()} == {"App-unsigned.xcarchive"}


def test_tree_digest_changes_with_content_mode_and_link(archive):
    seen = {record.tree_digest(archive)}
    info = archive / "Products/Applications/App.app/Info.plist"
    info.chmod(0o755)
    seen.add(record.tree_digest(archive))
    info.write_bytes(b"other")
    seen.add(record.tree_digest(archive))
    (info.parent / "link").unlink()
    (info.parent / "link").symlink_to("elsewhere")
    seen.add(record.tree_digest(archive))
    assert len(seen) == 4


def test_signed_wrong_build_and_unnamed_run_are_refused(archive, tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="is not 7"):
        record.record(archive, "7", tmp_path / "a")
    signature = archive / "Products/Applications/App.app/_CodeSignature"
    signature.mkdir()
    with pytest.raises(SystemExit, match="signed"):
        record.record(archive, INFO["CFBundleVersion"], tmp_path / "b")
    signature.rmdir()
    monkeypatch.delenv("GITHUB_RUN_ID")
    with pytest.raises(SystemExit, match="GITHUB_RUN_ID"):
        record.record(archive, INFO["CFBundleVersion"], tmp_path / "c")
    assert not list(tmp_path.glob("[abc]"))


def test_an_archive_without_one_stamped_app_is_refused(archive):
    (archive / "Products/Applications/App.app/Info.plist").write_bytes(plistlib.dumps({**INFO, "DTSDKName": ""}))
    with pytest.raises(SystemExit, match="DTSDKName"):
        record.app_stamps(archive)
    (archive / "Products/Applications/Two.app").mkdir()
    with pytest.raises(SystemExit, match="found 2"):
        record.app_stamps(archive)

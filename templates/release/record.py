#!/usr/bin/env python3
"""Package one unsigned .xcarchive so the signer can tie it to the exact run and commit.

    record.py --archive App-unsigned.xcarchive --build-number N --out DIR

Writes DIR/<archive>.tar.gz, DIR/manifest.json and DIR/build_number.txt, the three
files ``handoff.py package`` stores. The manifest names the commit, repository, run and
attempt, the package's size and sha256, and the toolchain stamped in the app.
Copy this file into ``.github/release/record.py`` of an app repo.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import stat
import sys
import tarfile
from pathlib import Path

STAMPS = (
    "CFBundleIdentifier",
    "CFBundleShortVersionString",
    "CFBundleVersion",
    "BuildMachineOSBuild",
    "DTXcodeBuild",
    "DTSDKName",
)
RUN_VALUES = {
    "git_sha": "GITHUB_SHA",
    "repository": "GITHUB_REPOSITORY",
    "repository_id": "GITHUB_REPOSITORY_ID",
    "run_id": "GITHUB_RUN_ID",
    "run_attempt": "GITHUB_RUN_ATTEMPT",
}


def tree_digest(archive: Path) -> str:
    """sha256 over every path, mode, symlink target and file digest, following no links."""
    digest = hashlib.sha256()
    paths = [archive]
    for parent, dirs, files in os.walk(archive, followlinks=False):
        paths.extend(Path(parent) / name for name in dirs + files)
    for path in sorted(paths):
        mode = path.lstat().st_mode
        entry = {"path": path.relative_to(archive).as_posix(), "mode": stat.S_IMODE(mode)}
        if stat.S_ISLNK(mode):
            entry.update(kind="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(mode):
            entry.update(kind="directory")
        elif stat.S_ISREG(mode):
            entry.update(kind="file", digest=hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            raise SystemExit(f"record: unsupported entry type {path}")
        digest.update(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def app_stamps(archive: Path) -> dict:
    apps = list((archive / "Products" / "Applications").glob("*.app"))
    if len(apps) != 1:
        raise SystemExit(f"record: expected one app in {archive}, found {len(apps)}")
    if (apps[0] / "_CodeSignature").exists() or (apps[0] / "embedded.mobileprovision").exists():
        raise SystemExit("record: the app is signed; only an unsigned product may be handed off")
    info = plistlib.loads((apps[0] / "Info.plist").read_bytes())
    missing = [key for key in STAMPS if not info.get(key)]
    if missing:
        raise SystemExit(f"record: Info.plist lacks {missing}")
    return {key: str(info[key]) for key in STAMPS}


def record(archive: Path, build_number: str, out: Path) -> dict:
    missing = [name for name in RUN_VALUES.values() if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"record: {missing} not set; a package must name its run")
    stamps = app_stamps(archive)
    if stamps["CFBundleVersion"] != build_number:
        raise SystemExit(f"record: app build {stamps['CFBundleVersion']} is not {build_number}")
    out.mkdir(parents=True, exist_ok=True)
    package = out / f"{archive.name}.tar.gz"
    with tarfile.open(package, "w:gz", dereference=False) as stream:
        stream.add(archive, arcname=archive.name)
    data = package.read_bytes()
    manifest = {
        "schema_version": 2,
        **{key: os.environ[name] for key, name in RUN_VALUES.items()},
        "build_number": build_number,
        "archive_tree_sha256": tree_digest(archive),
        "package": {"name": package.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()},
        "app": stamps,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (out / "build_number.txt").write_text(build_number + "\n")
    return manifest


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--build-number", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    print("RECORD " + json.dumps(record(args.archive, args.build_number, args.out)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

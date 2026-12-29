#!/usr/bin/env python3
"""Store one run's handoff files on the app's verified private draft release.

Only this script is ever given a write token; it never touches Actions artifact
storage, never writes a public release and never overwrites an existing asset.
Before every store it checks that the repository identity, private visibility and
draft release are the configured ones, and after storing it confirms each asset's
size and sha256. Copy this file into ``.github/release/handoff.py`` of an app repo.

    handoff.py preflight <name> [<name> ...]   check storage before the build; writes nothing
    handoff.py package <file> [<file> ...]     store the files and confirm size and sha256

Configuration comes from the caller's environment:
  HANDOFF_REPO_ID, HANDOFF_OWNER_ID, HANDOFF_DRAFT_ID, HANDOFF_DRAFT_TAG,
  HANDOFF_REPOSITORY (owner/name), GITHUB_RUN_ATTEMPT, GH_TOKEN.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _need(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"handoff: {name} is not set")
    return value


def _api(path: str) -> object:
    out = subprocess.check_output(["gh", "api", f"repos/{_need('HANDOFF_REPOSITORY')}{path}"], timeout=120)
    return json.loads(out)


def check_repository(repo: dict) -> None:
    if str(repo.get("id")) != _need("HANDOFF_REPO_ID") or str(repo.get("owner", {}).get("id")) != _need(
        "HANDOFF_OWNER_ID"
    ):
        raise SystemExit("handoff: repository identity changed")
    if not repo.get("private"):
        raise SystemExit("handoff: repository is not private")


def check_release(release: dict) -> None:
    if (
        str(release.get("id")) != _need("HANDOFF_DRAFT_ID")
        or release.get("tag_name") != _need("HANDOFF_DRAFT_TAG")
        or release.get("draft") is not True
    ):
        raise SystemExit("handoff: storage is not the configured private draft release")


def asset_names(paths: list) -> list:
    """This run's asset names for ``paths``; only a run's first attempt may store."""
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if attempt != "1":
        raise SystemExit(f"handoff: run attempt {attempt} is not the first attempt")
    names = [f"run-{os.environ.get('GITHUB_RUN_ID', 'local')}-{attempt}-{Path(p).name}" for p in paths]
    if len(set(names)) != len(names):
        raise SystemExit("handoff: two files share one asset name")
    return names


def check_no_clash(names: list, assets: list) -> None:
    clash = sorted({a.get("name") for a in assets} & set(names))
    if clash:
        raise SystemExit(f"handoff: refusing to overwrite {clash}")


def _assets() -> list:
    found = _api(f"/releases/{_need('HANDOFF_DRAFT_ID')}/assets?per_page=100")
    if len(found) >= 100:
        raise SystemExit("handoff: draft release has too many assets to list safely")
    return found


def confirm(name: str, data: bytes, assets: list) -> dict:
    found = [a for a in assets if a.get("name") == name]
    expected = (len(data), "sha256:" + hashlib.sha256(data).hexdigest(), "uploaded")
    if len(found) != 1 or (found[0].get("size"), found[0].get("digest"), found[0].get("state")) != expected:
        raise SystemExit(f"handoff: stored asset does not match {name}")
    return {k: found[0].get(k) for k in ("id", "name", "size", "digest")}


def preflight(paths: list) -> list:
    """Asset names for ``paths``, once the storage is proven right and has no such asset."""
    names = asset_names(paths)
    check_repository(_api(""))
    check_release(_api(f"/releases/{_need('HANDOFF_DRAFT_ID')}"))
    check_no_clash(names, _assets())
    return names


def store(paths: list) -> None:
    data = {name: Path(p).read_bytes() for name, p in zip(preflight(paths), paths)}
    with tempfile.TemporaryDirectory() as directory:
        for name, payload in data.items():
            (Path(directory) / name).write_bytes(payload)
        subprocess.run(
            [
                "gh",
                "release",
                "upload",
                _need("HANDOFF_DRAFT_TAG"),
                *sorted(str(p) for p in Path(directory).iterdir()),
                "--repo",
                _need("HANDOFF_REPOSITORY"),
            ],
            check=True,
            timeout=600,
        )
    stored = _assets()
    for name, payload in data.items():
        print("HANDOFF " + json.dumps(confirm(name, payload, stored)), flush=True)


def main(argv: list) -> int:
    commands = {"preflight": preflight, "package": store}
    if len(argv) < 3 or argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[argv[1]](argv[2:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

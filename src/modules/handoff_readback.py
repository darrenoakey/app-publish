"""Signer-side readback of an unsigned package a hosted run stored on a private draft release.

Read-only. The signer accepts a package only when every link holds:
  * the app has an approved private draft release in local/config.toml;
  * the run is a successful first attempt, dispatched by hand, for the exact commit and
    workflow, in the approved repository;
  * the run's own ``package`` job log printed a HANDOFF receipt (id, size, sha256) for
    each file, and the release still holds those same assets, so a later replacement
    is refused;
  * the downloaded bytes match, and the manifest names the same run, commit and package.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tarfile
from pathlib import Path

KEYS = ("repository", "repository_id", "owner_id", "draft_id", "draft_tag", "bundle_id")
_RECEIPT = re.compile(r"(?:^|Z )HANDOFF (\{.*\})\s*$", re.M)


class Refused(ValueError):
    """The package must not be signed; the message says exactly why."""


def approved(config: dict, app: str) -> dict:
    spec = config.get("apps", {}).get(app, {}).get("handoff", {})
    missing = [key for key in KEYS if not spec.get(key)]
    if missing:
        raise Refused(f"{app} has no approved private draft release: [apps.{app}.handoff] lacks {missing}")
    return spec


def check_storage(repo: dict, release: dict, spec: dict) -> None:
    if (repo.get("id"), repo.get("owner", {}).get("id")) != (spec["repository_id"], spec["owner_id"]):
        raise Refused("repository identity is not the approved one")
    if repo.get("private") is not True:
        raise Refused("repository is not private")
    held = (release.get("id"), release.get("tag_name"), release.get("draft"))
    if held != (spec["draft_id"], spec["draft_tag"], True):
        raise Refused("release is not the approved private draft")


def check_run(run: dict, commit: str, workflow: str, spec: dict) -> None:
    wanted = {
        "head_sha": commit,
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
        "path": workflow,
    }
    wrong = {key: run.get(key) for key, value in wanted.items() if run.get(key) != value}
    if wrong or run.get("repository", {}).get("id") != spec["repository_id"]:
        raise Refused(f"run {run.get('id')} is not an acceptable release run: {wrong or 'wrong repository'}")


def package_job(jobs: list) -> int:
    done = [job["id"] for job in jobs if job.get("name") == "package" and job.get("conclusion") == "success"]
    if len(done) != 1:
        raise Refused("run has no single successful package job (a build-test only run stores nothing)")
    return done[0]


def receipts(log: str, run_id: int) -> dict:
    """{plain file name: receipt} from the package job's log."""
    prefix = f"run-{run_id}-1-"
    found: dict = {}
    for text in _RECEIPT.findall(log):
        receipt = json.loads(text)
        name = receipt["name"].removeprefix(prefix)
        if not receipt["name"].startswith(prefix) or name in found or Path(name).name != name:
            raise Refused(f"unexpected receipt {receipt['name']}")
        found[name] = receipt
    if "manifest.json" not in found:
        raise Refused("the package job log has no receipt for manifest.json")
    return found


def check_assets(wanted: dict, assets: list) -> None:
    held = {asset.get("id"): asset for asset in assets}
    for name, receipt in wanted.items():
        asset = held.get(receipt["id"], {})
        same = all(asset.get(key) == receipt[key] for key in ("name", "size", "digest"))
        if not same or asset.get("state") != "uploaded":
            raise Refused(f"{name} on the release is not the file the run stored")


def check_bytes(name: str, data: bytes, receipt: dict) -> None:
    if (len(data), "sha256:" + hashlib.sha256(data).hexdigest()) != (receipt["size"], receipt["digest"]):
        raise Refused(f"downloaded {name} does not match its receipt")


def check_manifest(manifest: dict, run: dict, wanted: dict, spec: dict) -> str:
    """The package's file name, once the manifest agrees with the run and the receipts."""
    expected = {
        "schema_version": 2,
        "git_sha": run["head_sha"],
        "run_id": str(run["id"]),
        "run_attempt": "1",
        "repository_id": str(spec["repository_id"]),
    }
    wrong = {key: manifest.get(key) for key, value in expected.items() if manifest.get(key) != value}
    if wrong:
        raise Refused(f"manifest does not describe this run: {wrong}")
    bundle_id = manifest.get("app", {}).get("CFBundleIdentifier")
    if bundle_id != spec["bundle_id"]:
        raise Refused(f"manifest names app {bundle_id}, not {spec['bundle_id']}")
    package = manifest["package"]
    receipt = wanted.get(package["name"])
    if not receipt or (package["size"], "sha256:" + package["sha256"]) != (receipt["size"], receipt["digest"]):
        raise Refused("manifest package does not match the run's receipt")
    return package["name"]


def extract(package: Path, out: Path) -> Path:
    """The package's single app, unpacked by tarfile's link- and escape-refusing filter."""
    try:
        with tarfile.open(package, "r:gz") as stream:
            stream.extractall(out, filter="data")
    except tarfile.TarError as error:
        raise Refused(f"package is not safe to unpack: {error}") from error
    apps = list(out.glob("*.xcarchive/Products/Applications/*.app"))
    if len(apps) != 1:
        raise Refused("package does not hold exactly one archive with one app")
    return apps[0]


def _gh(*args: str) -> bytes:
    # Job logs and packages hold escape bytes, which gh otherwise refuses to print. They are only parsed here.
    command = ["gh", "api", "--allow-escape-sequences", *args]
    done = subprocess.run(command, capture_output=True, timeout=300, check=False)
    if done.returncode:
        raise Refused(f"gh api {args[-1]}: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def readback(config: dict, app: str, run_id: int, commit: str, workflow: str, out: Path) -> Path:
    """Verify and unpack one run's package under the new directory ``out``; returns the unsigned .app."""
    spec = approved(config, app)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Refused("commit must be a full 40-character sha")
    base = f"repos/{spec['repository']}"
    release = f"{base}/releases/{spec['draft_id']}"
    check_storage(json.loads(_gh(base)), json.loads(_gh(release)), spec)
    run = json.loads(_gh(f"{base}/actions/runs/{run_id}"))
    check_run(run, commit, workflow, spec)
    job = package_job(json.loads(_gh(f"{base}/actions/runs/{run_id}/attempts/1/jobs?per_page=100"))["jobs"])
    wanted = receipts(_gh(f"{base}/actions/jobs/{job}/logs").decode(errors="replace"), run_id)
    check_assets(wanted, json.loads(_gh(f"{release}/assets?per_page=100")))
    out.mkdir(parents=True)
    for name, receipt in wanted.items():
        data = _gh("-H", "Accept: application/octet-stream", f"{base}/releases/assets/{receipt['id']}")
        check_bytes(name, data, receipt)
        (out / name).write_bytes(data)
    package = check_manifest(json.loads((out / "manifest.json").read_text()), run, wanted, spec)
    return extract(out / package, out)

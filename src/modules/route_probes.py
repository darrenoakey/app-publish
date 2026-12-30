"""Read-only probes that turn real hosts and GitHub-hosted images into route facts.

Local and SSH hosts run the same shell probe (``HOST_PROBE``): it only reads
``sw_vers``, ``uname``, Xcode bundles' plists and binary architectures. GitHub
hosted routes are described from the published runner-images readme for their
label, and hosted availability comes from annotations on recent real jobs (billing,
capacity, artifact storage), so a route is never assumed usable without evidence.
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess

from modules import routes as routes_mod

HOST_PROBE = r"""
echo "arch=$(uname -m)"
echo "macos_build=$(sw_vers -buildVersion)"
echo "macos_version=$(sw_vers -productVersion)"
for x in /Applications/Xcode*.app; do
  [ -d "$x" ] || continue
  pb=/usr/libexec/PlistBuddy
  v=$($pb -c 'Print :CFBundleShortVersionString' "$x/Contents/Info.plist" 2>/dev/null)
  b=$($pb -c 'Print :ProductBuildVersion' "$x/Contents/version.plist" 2>/dev/null)
  m=$($pb -c 'Print :LSMinimumSystemVersion' "$x/Contents/Info.plist" 2>/dev/null)
  a=$(lipo -archs "$x/Contents/MacOS/Xcode" 2>/dev/null)
  s=$($pb -c 'Print :Version' "$x/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk/SDKSettings.plist" 2>/dev/null)
  t=$($pb -c 'Print :Version' "$x/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs/iPhoneSimulator.sdk/SDKSettings.plist" 2>/dev/null)
  c=no; [ -x "$x/Contents/Developer/usr/bin/xcodebuild" ] && c=yes
  g=no; [ $c = yes ] && DEVELOPER_DIR="$x/Contents/Developer" xcrun metal --version >/dev/null 2>&1 && g=yes
  echo "xcode=$x|$v|$b|$m|$a|$s|$t|$c|$g"
done
"""
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=yes"]
ANNOTATION_CLASSES = {
    "billing": "recent account payments have failed or your spending limit",
    "capacity": "was not acquired by Runner of type hosted",
    "artifact_storage": "Artifact storage quota has been hit",
}


def parse_host_probe(text: str, route: str) -> dict:
    """Facts for one host from HOST_PROBE output."""
    facts = {"route": route, "kind": "host", "reachable": True, "xcodes": []}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key in ("arch", "macos_build", "macos_version"):
            facts[key] = value.strip()
        elif key == "xcode":
            path, version, build, minimum, archs, sdk, sim_sdk, has_cli, metal = (value.split("|") + [""] * 9)[:9]
            facts["xcodes"].append(
                {
                    "path": path,
                    "version": version,
                    "build": build,
                    "minimum_macos": minimum,
                    "archs": archs.split(),
                    "iphoneos_sdk": sdk,
                    "iphonesimulator_sdk": sim_sdk,
                    "has_xcodebuild": has_cli == "yes",
                    "metal_toolchain": {"yes": True, "no": False}.get(metal),
                }
            )
    if not facts.get("macos_build"):
        return {
            "route": route,
            "kind": "host",
            "reachable": False,
            "unreachable_reason": "probe returned no macOS build",
        }
    for xcode in facts["xcodes"]:
        reason = ""
        if facts.get("arch") not in xcode["archs"]:
            reason = f"Xcode binary is {'/'.join(xcode['archs']) or 'unknown'}; host CPU is {facts.get('arch')}"
        elif not xcode["has_xcodebuild"]:
            reason = "xcodebuild is missing from the Xcode bundle"
        elif routes_mod.version_tuple(facts.get("macos_version", "0")) < routes_mod.version_tuple(
            xcode["minimum_macos"] or "0"
        ):
            reason = f"needs macOS {xcode['minimum_macos']}; host has {facts.get('macos_version')}"
        xcode["runnable"] = not reason
        if reason:
            xcode["not_runnable_reason"] = reason
    return facts


def probe_host(route: str, ssh_host: str = "", timeout: int = 40) -> dict:
    """Run HOST_PROBE locally (no ssh_host) or over key-only SSH."""
    command = ["/bin/bash", "-s"] if not ssh_host else ["ssh", *SSH_OPTIONS, ssh_host, "/bin/bash -s"]
    try:
        result = subprocess.run(command, input=HOST_PROBE, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {
            "route": route,
            "kind": "host",
            "reachable": False,
            "unreachable_reason": f"probe timed out after {timeout}s",
        }
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return {
            "route": route,
            "kind": "host",
            "reachable": False,
            "unreachable_reason": (detail[-1] if detail else f"exit {result.returncode}")[:200],
        }
    return parse_host_probe(result.stdout, route)


def parse_runner_readme(text: str, route: str, label: str) -> dict:
    """Facts for a GitHub-hosted label from its runner-images readme.

    The readme's SDK tables name, per SDK, the Xcode versions that ship it
    (for example Xcode 26.6 ships the iOS 26.5 SDK), so each Xcode gets exactly
    the SDK the image says it provides.
    """
    arch = "arm64" if label.endswith("-arm64") or label.startswith("xcode-") else "x86_64"
    facts = {"route": route, "kind": "github-hosted", "label": label, "reachable": True, "arch": arch, "xcodes": []}
    os_match = re.search(r"OS Version: macOS ([0-9.]+) \(([0-9A-Za-z]+)\)", text)
    image = re.search(r"Image Version: ([0-9.]+)", text)
    if not os_match:
        return {
            "route": route,
            "kind": "github-hosted",
            "reachable": False,
            "unreachable_reason": "readme has no OS Version",
        }
    facts.update(
        macos_version=os_match.group(1), macos_build=os_match.group(2), image_version=image.group(1) if image else ""
    )
    sdk_for: dict[tuple[str, str], str] = {}
    for kind, sdk, xcodes in re.findall(r"\| (iphoneos|iphonesimulator)([0-9.]+)\s*\| ([0-9., ]+?)\s*\|", text):
        for xcode_version in xcodes.split(","):
            sdk_for[(kind, xcode_version.strip())] = sdk
    for version, build, path in re.findall(
        r"^\| ([0-9][0-9.]*)(?: \(default\))?\s*\| ([0-9]{2}[A-Z][0-9]{1,5}[a-z]?)\s*\| (/Applications/[^ |]+)",
        text,
        re.M,
    ):
        facts["xcodes"].append(
            {
                "path": path,
                "version": version,
                "build": build,
                "archs": [arch],
                "iphoneos_sdk": sdk_for.get(("iphoneos", version), ""),
                "iphonesimulator_sdk": sdk_for.get(("iphonesimulator", version), ""),
                "has_xcodebuild": True,
                "runnable": True,
            }
        )
    return facts


def _gh(path: str, timeout: int = 30) -> object:
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"gh api {path}: {(result.stderr or result.stdout).strip()[:200]}")
    return json.loads(result.stdout)


def runner_readme(label_readme: str) -> str:
    result = subprocess.run(
        [
            "gh",
            "api",
            "-H",
            "Accept: application/vnd.github.raw",
            f"repos/actions/runner-images/contents/images/macos/{label_readme}",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"runner-images readme {label_readme}: {(result.stderr or result.stdout).strip()[:200]}")
    return result.stdout


def stored_event(repo: str, artifact: dict) -> dict:
    """Evidence that the account's artifact storage accepted a file at this time."""
    return {
        "repo": repo,
        "run": (artifact.get("workflow_run") or {}).get("id"),
        "job": None,
        "labels": [],
        "conclusion": None,
        "at": artifact["created_at"],
        "ran_on_hosted": False,
        "classes": [],
        "messages": [],
        "artifact_stored": True,
    }


def hosted_evidence(repos: list[str], runs_per_repo: int = 6) -> list[dict]:
    """Real hosted macOS job outcomes and annotations from recent runs, newest first."""
    events = []
    for repo in repos:
        # Public repositories do not draw on the private storage allowance, so they prove nothing about it.
        if _gh(f"repos/{repo}")["private"]:
            for stored in _gh(f"repos/{repo}/actions/artifacts?per_page=1").get("artifacts", []):
                events.append(stored_event(repo, stored))
        runs = _gh(f"repos/{repo}/actions/runs?per_page={runs_per_repo}")
        for run in runs.get("workflow_runs", []):
            for job in _gh(f"repos/{repo}/actions/runs/{run['id']}/jobs").get("jobs", []):
                labels = job.get("labels") or []
                if not any(label.startswith(("macos", "xcode")) for label in labels):
                    continue
                event = {
                    "repo": repo,
                    "run": run["id"],
                    "job": job["id"],
                    "labels": labels,
                    "conclusion": job.get("conclusion"),
                    "at": job.get("completed_at") or job.get("started_at") or run.get("created_at"),
                    "ran_on_hosted": bool(job.get("runner_name")) and job.get("runner_group_name") == "GitHub Actions",
                    "classes": [],
                    "messages": [],
                }
                if job.get("conclusion") not in ("success", None):
                    for note in _gh(f"repos/{repo}/check-runs/{job['id']}/annotations"):
                        message = note.get("message", "")
                        event["messages"].append(message[:200])
                        event["classes"] += [name for name, text in ANNOTATION_CLASSES.items() if text in message]
                events.append(event)
    events.sort(key=lambda e: e["at"] or "", reverse=True)
    return events


def hosted_blockers(events: list[dict], label: str) -> tuple[list[str], str]:
    """Blockers still current for one hosted label: the newest evidence of each class wins.

    A billing or artifact-storage failure is account-wide and cleared by any later job
    that a hosted runner actually ran; artifact storage only by an artifact stored later,
    because a successful job that stores nothing proves nothing about storage.
    Capacity is per label and cleared by a later job on that label that a runner took.
    """
    blockers, artifact = [], ""
    for name in ANNOTATION_CLASSES:
        hit = next((e for e in events if name in e["classes"] and (name != "capacity" or label in e["labels"])), None)
        if hit is None:
            continue

        def clears(e: dict) -> bool:
            if name == "capacity":
                return label in e["labels"] and e["ran_on_hosted"]
            if name == "artifact_storage":
                return bool(e.get("artifact_stored"))
            return e["ran_on_hosted"]

        if any(clears(e) and (e["at"] or "") > (hit["at"] or "") for e in events):
            continue
        text = (
            f"hosted {name.replace('_', ' ')} failure is current: {hit['repo']} run {hit['run']} job {hit['job']} "
            f"at {hit['at']}: {next((m for m in hit['messages'] if ANNOTATION_CLASSES[name] in m), '-').splitlines()[0]}"
        )
        if name == "artifact_storage":
            artifact = text + " The monthly allowance resets at 00:00 UTC on the 1st."
        else:
            blockers.append(text)
    return blockers, artifact


def probe_signer() -> tuple[bool, str]:
    """Read-only readiness of this host as the protected signer (same checks as `run health`, no Apple call)."""
    from apple_portal import P12_ACCOUNT, SERVICE, secrets_store
    from modules.signing import _rcodesign_binary

    try:
        _rcodesign_binary()
    except Exception as error:
        return False, str(error)
    try:
        present = secrets_store.get_secret_bytes(SERVICE, P12_ACCOUNT) is not None
    except Exception as error:
        return False, f"daz-secrets lookup failed: {error}"
    return (True, "") if present else (False, f"daz-secrets {SERVICE}/{P12_ACCOUNT} is absent")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

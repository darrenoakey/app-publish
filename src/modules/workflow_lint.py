"""Static drift checks for an app's GitHub iPhone build workflow.

Each check compares the workflow text with route facts (the runner image's real
Xcodes and SDKs) and the app's requirement, and returns plain findings:
  * ``runs-on`` label with no known route (queues forever or never starts);
  * an Xcode path the label's current image no longer ships;
  * the selected Xcode's iOS SDK below the app's minimum (for example iPhone Duo
    full-display needs the iOS 27.1 SDK, which no ``macos-26`` image ships);
  * ``actions/upload-artifact`` without ``retention-days`` (unbounded storage use);
  * an archive upload with no cheap artifact-capacity probe before the build, so a
    full account artifact quota is found only after the whole build;
  * a checkout in a job that was granted no ``contents`` permission;
  * a private draft handoff that is not opt-in, checks its storage only after the
    archive, grants write to another job, or still uses Actions artifacts;
  * App Store signing or upload on a hosted runner, instead of handing an unsigned
    product to the protected signer route.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from modules import routes as routes_mod

_RUNS_ON = re.compile(r"^\s*runs-on:\s*\[?\s*([^\]\n#]+?)\s*\]?\s*(?:#.*)?$", re.M)
_CHECKOUT = re.compile(r"uses:\s*actions/checkout@")
_NO_PERMISSIONS = re.compile(r"^permissions:\s*\{\s*\}", re.M)
_CONTENTS = re.compile(r"^\s+contents:\s*(read|write)\b", re.M)
_XCODE_PATH = re.compile(r"/Applications/(Xcode[^\s\"'/]*\.app)")
_UPLOAD = re.compile(r"uses:\s*actions/upload-artifact@")
_PROBE_MARK = "artifact-capacity-probe"
_BUILD = re.compile(
    r"xcodebuild\b[^\n]*\b(archive|build|build-for-testing|test)\b|fastlane\s+(ios\s+)?(build|archive|gym)\b|package\.py\s+archive"
)
_HANDOFF_STORE = re.compile(r"handoff\.py\"? package\b")
_HANDOFF_CONDITIONS = (
    "github.event_name == 'workflow_dispatch'",
    "github.event.repository.private",
    "github.repository_id == '",
    "vars.HANDOFF_DRAFT_ID != ''",
)
_SIGNING = re.compile(
    r"upload_binary|altool|xcrun\s+notarytool|\bpilot\b|\bdeliver\b|APP_STORE_CONNECT_API_KEY|\.p12\b|import_certificate"
)


@dataclass(frozen=True)
class Finding:
    check: str
    detail: str


def _labels(text: str) -> list[str]:
    labels = []
    for match in _RUNS_ON.findall(text):
        labels.extend(part.strip().strip("'\"") for part in match.split(","))
    return [label for label in labels if label]


def _jobs(text: str) -> list[str]:
    """Each job's text (the whole workflow when there is no jobs: block)."""
    _, found, body = text.partition("\njobs:")
    if not found:
        return [text]
    return [job for job in re.split(r"\n  (?=[A-Za-z0-9_-]+:\s*\n)", body) if job.strip()]


def _steps(text: str) -> list[str]:
    """Workflow split at each step start, in order."""
    return re.split(r"\n\s*- (?=name:|uses:|run:)", text)


def lint(text: str, label_facts: dict[str, dict], requirement: routes_mod.Requirement) -> list[Finding]:
    findings: list[Finding] = []
    labels = _labels(text)
    if not labels:
        findings.append(Finding("runs-on", "no runs-on label found"))
    for label in labels:
        facts = label_facts.get(label)
        if facts is None:
            findings.append(Finding("runs-on", f"label {label!r} matches no configured route"))
            continue
        installed = {x["path"].rsplit("/", 1)[-1]: x for x in facts.get("xcodes", [])}
        aliases = {}
        for xcode in facts.get("xcodes", []):
            version = xcode["version"]
            for name in (f"Xcode_{version}.app", f"Xcode_{version}.0.app", f"Xcode_{version.split('.')[0]}.app"):
                aliases.setdefault(name, xcode)
        for path in sorted(set(_XCODE_PATH.findall(text))):
            if path == "Xcode.app":
                continue
            xcode = installed.get(path) or aliases.get(path)
            if xcode is None:
                findings.append(
                    Finding(
                        "xcode-path",
                        f"/Applications/{path} is not on the {label} image {facts.get('image_version', '')}",
                    )
                )
                continue
            sdk = xcode.get("iphoneos_sdk", "")
            if routes_mod.version_tuple(sdk or "0") < routes_mod.version_tuple(requirement.min_ios_sdk):
                findings.append(
                    Finding(
                        "ios-sdk",
                        f"{path} on {label} provides iOS SDK {sdk or 'none'}; {requirement.app} needs >= {requirement.min_ios_sdk}",
                    )
                )
    hosted = [label for label in labels if label_facts.get(label, {}).get("kind") == "github-hosted"]
    if hosted and _SIGNING.search(text):
        findings.append(
            Finding(
                "hosted-signing",
                f"signs or uploads to App Store Connect on hosted {hosted}; build unsigned there and sign on the protected signer",
            )
        )
    findings.extend(_handoff_findings(text))
    for job in _jobs(text):
        if _CHECKOUT.search(job) and _NO_PERMISSIONS.search(text) and not _CONTENTS.search(job):
            findings.append(
                Finding(
                    "checkout-permission",
                    "the workflow grants no permissions and this job checks out without contents: read; "
                    "a private repository's checkout fails",
                )
            )
        findings.extend(_artifact_findings(_steps(job)))
    return findings


def _handoff_findings(text: str) -> list[Finding]:
    jobs = _jobs(text)
    storing = [job for job in jobs if _HANDOFF_STORE.search(job)]
    if not storing:
        return []
    problems = []
    if re.search(r"uses:\s*actions/(upload|download)-artifact@", text):
        problems.append("the private draft path must not use Actions artifacts")
    if any(re.search(r"^\s+contents:\s*write\b", job, re.M) for job in jobs if job not in storing):
        problems.append("a job that stores nothing has contents: write")
    if not _NO_PERMISSIONS.search(text):
        problems.append("the workflow must start from `permissions: {}`")
    for job in storing:
        condition = job.partition("runs-on:")[0]
        lacking = [part for part in _HANDOFF_CONDITIONS if part not in condition]
        if lacking:
            problems.append(f"the storing job's `if` lacks {lacking}")
        check, build = job.find("handoff.py preflight"), _BUILD.search(job)
        if check < 0 or (build and check > build.start()):
            problems.append("storage is not checked before the archive")
    return [Finding("handoff-scope", problem) for problem in problems]


def _artifact_findings(steps: list[str]) -> list[Finding]:
    findings = []
    uploads = [i for i, step in enumerate(steps) if _UPLOAD.search(step)]
    for index in uploads:
        if "retention-days:" not in steps[index]:
            findings.append(
                Finding(
                    "artifact-retention",
                    "actions/upload-artifact has no retention-days; artifacts hold quota for 90 days",
                )
            )
    builds = [i for i, step in enumerate(steps) if _BUILD.search(step)]
    real_uploads = [i for i in uploads if _PROBE_MARK not in steps[i]]
    if real_uploads and builds:
        probes = [i for i in uploads if _PROBE_MARK in steps[i]]
        if not any(p < builds[0] for p in probes):
            findings.append(
                Finding(
                    "artifact-capacity",
                    "uploads an artifact after building but has no artifact-capacity-probe step before the first "
                    "xcodebuild; a full account artifact quota is found only after the build",
                )
            )
    return findings

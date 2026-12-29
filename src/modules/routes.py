"""Shared iPhone build/test, release-build and signing route selection.

Pure logic over probed facts (see ``route_probes``) and the Apple toolchain
registry (``toolchain_registry``). Portable build/test can run on any host whose
installed Xcode genuinely provides the needed SDK; release builds additionally
need Apple-GA Xcode and an accepted host class; signing only ever runs on a route
configured as the protected signer. When nothing qualifies, ``select`` returns
every route's exact reasons instead of leaving a job to queue.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from modules import toolchain_registry as registry_mod

BUILD_TEST, RELEASE_BUILD, SIGN = "build_test", "release_build", "sign"
STAGES = (BUILD_TEST, RELEASE_BUILD, SIGN)


@dataclass
class Requirement:
    """What one app needs from a route. Values come from local/config.toml."""

    app: str
    min_ios_sdk: str = "0"
    release_host_classes: tuple[str, ...] = (registry_mod.GA,)
    allowed_macos_builds: tuple[str, ...] = ()
    exact_xcode_build: str = ""
    needs_artifact_storage: bool = True
    # True only when a read-only check confirmed this app's sanctioned private draft
    # release accepts its handoff files, so a full Actions artifact quota is not a
    # blocker for the hosted release handoff.
    private_draft_ready: bool = False
    # True for an app with .metal shaders: Xcode ships without the Metal Toolchain, so
    # an otherwise suitable Xcode fails that app's build minutes in.
    needs_metal_toolchain: bool = False


@dataclass
class Verdict:
    route: str
    stage: str
    eligible: bool
    reasons: list[str] = field(default_factory=list)
    xcode: dict | None = None


def version_tuple(value: str) -> tuple[int, ...]:
    parts = []
    for piece in str(value).split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _xcode_candidates(
    facts: dict, requirement: Requirement, registry: dict, stage: str
) -> tuple[list[dict], list[str]]:
    """Installed Xcodes on this route that can build for the app at this stage, newest first."""
    usable, reasons = [], []
    for xcode in facts.get("xcodes", []):
        label = f"Xcode {xcode.get('version')} ({xcode.get('build')})"
        if not xcode.get("runnable", False):
            reasons.append(f"{label} cannot run on this host: {xcode.get('not_runnable_reason', 'unknown')}")
            continue
        sdk = xcode.get("iphoneos_sdk", "")
        if not sdk or version_tuple(sdk) < version_tuple(requirement.min_ios_sdk):
            reasons.append(f"{label} provides iOS SDK {sdk or 'none'}; app needs >= {requirement.min_ios_sdk}")
            continue
        if requirement.exact_xcode_build and xcode.get("build") != requirement.exact_xcode_build:
            reasons.append(f"{label} is not the app's pinned Xcode build {requirement.exact_xcode_build}")
            continue
        if requirement.needs_metal_toolchain and xcode.get("metal_toolchain") is False:
            reasons.append(
                f"{label} has no Metal Toolchain and the app compiles .metal shaders; "
                "`xcodebuild -downloadComponent MetalToolchain` adds it"
            )
            continue
        if requirement.needs_metal_toolchain and xcode.get("metal_toolchain") is None:
            reasons.append(f"{label}: nothing here proves the Metal Toolchain the app's .metal shaders need")
            continue
        entry = registry_mod.classify(registry, "Xcode", xcode.get("build"))
        if stage == RELEASE_BUILD and entry["class"] != registry_mod.GA:
            reasons.append(f"{label} is Apple class '{entry['class']}'; App Store builds need a GA Xcode")
            continue
        if stage == BUILD_TEST and entry["class"] == registry_mod.UNREVIEWED:
            reasons.append(f"{label} is not an Apple-published Xcode build")
            continue
        usable.append(dict(xcode, apple_class=entry["class"], apple_title=entry.get("title", "")))
    usable.sort(key=lambda x: version_tuple(x.get("version", "0")), reverse=True)
    return usable, reasons


def _host_reasons(facts: dict, requirement: Requirement, registry: dict, stage: str) -> list[str]:
    reasons = []
    build = facts.get("macos_build")
    entry = registry_mod.classify(registry, "macOS", build)
    if requirement.allowed_macos_builds and stage != BUILD_TEST:
        if build not in requirement.allowed_macos_builds:
            reasons.append(
                f"host macOS {build} is not in the app's pinned host list {list(requirement.allowed_macos_builds)}"
            )
        return reasons
    if stage == BUILD_TEST:
        if entry["class"] == registry_mod.UNREVIEWED:
            reasons.append(f"host macOS {build} is not an Apple-published build")
        return reasons
    if entry["class"] not in requirement.release_host_classes:
        reasons.append(
            f"host macOS {build} is Apple class '{entry['class']}' ({entry.get('title', '')}); "
            f"release builds accept {list(requirement.release_host_classes)}"
        )
    return reasons


def evaluate(facts: dict, requirement: Requirement, registry: dict, stage: str) -> Verdict:
    """Can this route do this stage for this app right now? Every failing condition is reported."""
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    name = facts.get("route", "?")
    verdict = Verdict(route=name, stage=stage, eligible=False)
    if not facts.get("reachable", False):
        verdict.reasons.append(f"route unreachable: {facts.get('unreachable_reason', 'no probe result')}")
        return verdict
    verdict.reasons.extend(facts.get("blockers", []))
    if stage == SIGN:
        if not facts.get("signer", False):
            verdict.reasons.append("not the protected signer; portable routes never hold signing identities")
        elif not facts.get("signer_ready", False):
            verdict.reasons.append(f"protected signer not ready: {facts.get('signer_reason', 'unverified')}")
        verdict.eligible = not verdict.reasons
        return verdict
    verdict.reasons.extend(_host_reasons(facts, requirement, registry, stage))
    candidates, xcode_reasons = _xcode_candidates(facts, requirement, registry, stage)
    if candidates:
        verdict.xcode = candidates[0]
    else:
        verdict.reasons.extend(xcode_reasons or ["no Xcode installed on this route"])
    if stage == RELEASE_BUILD and facts.get("artifact_storage_blocked"):
        # A full Actions artifact quota blocks the default hosted handoff, but not an
        # app whose verified private draft release takes the unsigned product instead.
        if requirement.needs_artifact_storage and not requirement.private_draft_ready:
            verdict.reasons.append(facts["artifact_storage_blocked"])
    verdict.eligible = not verdict.reasons
    return verdict


@dataclass
class Selection:
    app: str
    stage: str
    chosen: Verdict | None
    verdicts: list[Verdict]

    @property
    def no_route_reason(self) -> str:
        if self.chosen:
            return ""
        lines = [f"NO ROUTE for {self.app} {self.stage}:"]
        for verdict in self.verdicts:
            lines.append(f"  {verdict.route}: " + "; ".join(verdict.reasons))
        return "\n".join(lines)


def select(routes: list[dict], requirement: Requirement, registry: dict, stage: str) -> Selection:
    """First eligible route in configured preference order, plus every route's verdict."""
    verdicts = [evaluate(facts, requirement, registry, stage) for facts in routes]
    chosen = next((verdict for verdict in verdicts if verdict.eligible), None)
    return Selection(app=requirement.app, stage=stage, chosen=chosen, verdicts=verdicts)


def readiness(routes: list[dict], requirement: Requirement, registry: dict) -> dict[str, Selection]:
    """Build/test, release-build and signing selections for one app."""
    return {stage: select(routes, requirement, registry, stage) for stage in STAGES}


def provenance_reasons(info: dict, registry: dict, requirement: Requirement) -> list[str]:
    """Why a built product's own Info.plist stamps are not release-eligible ([] when they are)."""
    reasons = []
    xcode_build = info.get("DTXcodeBuild")
    xcode = registry_mod.classify(registry, "Xcode", xcode_build)
    if xcode["class"] != registry_mod.GA:
        reasons.append(f"product DTXcodeBuild {xcode_build} is Apple class '{xcode['class']}', not GA")
    if requirement.exact_xcode_build and xcode_build != requirement.exact_xcode_build:
        reasons.append(f"product DTXcodeBuild {xcode_build} differs from pinned {requirement.exact_xcode_build}")
    sdk_name = str(info.get("DTSDKName", ""))
    if not sdk_name.startswith("iphoneos"):
        reasons.append(f"product DTSDKName {sdk_name!r} is not a device SDK")
    elif version_tuple(sdk_name[len("iphoneos") :]) < version_tuple(requirement.min_ios_sdk):
        reasons.append(
            f"product DTSDKName {sdk_name} is older than the app's minimum iOS SDK {requirement.min_ios_sdk}"
        )
    host = info.get("BuildMachineOSBuild")
    if requirement.allowed_macos_builds:
        if host not in requirement.allowed_macos_builds:
            reasons.append(f"product BuildMachineOSBuild {host} is not in {list(requirement.allowed_macos_builds)}")
    else:
        host_entry = registry_mod.classify(registry, "macOS", host)
        if host_entry["class"] not in requirement.release_host_classes:
            reasons.append(
                f"product BuildMachineOSBuild {host} is Apple class '{host_entry['class']}'; "
                f"accepted {list(requirement.release_host_classes)}"
            )
    return reasons

import pytest

from modules import routes as r
from modules import toolchain_registry as t

REGISTRY = {
    "schema": "app-publish-toolchain-registry/v1",
    "macOS": {
        "26A434": {"class": "ga", "version": "27.0.1", "title": "macOS 27.0.1 (26A434)"},
        "26C60": {"class": "rc", "version": "27.3", "title": "macOS 27.3 RC (26C60)"},
        "26C62": {"class": "ga", "version": "27.3", "title": "macOS 27.3 (26C62)"},
        "26B123": {"class": "ga", "version": "27.2", "title": "macOS 27.2 (26B123)"},
    },
    "Xcode": {
        "27C47": {"class": "ga", "version": "27.3", "title": "Xcode 27.3 (27C47)"},
        "27B52": {"class": "ga", "version": "27.2", "title": "Xcode 27.2 (27B52)"},
        "27C5035i": {"class": "beta", "version": "27.3", "title": "Xcode 27.3 beta 2 (27C5035i)"},
        "17F113": {"class": "ga", "version": "26.6", "title": "Xcode 26.6 (17F113)"},
    },
}


def xcode(version, build, sdk, runnable=True, reason=""):
    entry = {
        "version": version,
        "build": build,
        "iphoneos_sdk": sdk,
        "runnable": runnable,
        "path": f"/Applications/Xcode_{version}.app",
    }
    if reason:
        entry["not_runnable_reason"] = reason
    return entry


MAIN = {
    "route": "main",
    "reachable": True,
    "macos_build": "26C60",
    "xcodes": [xcode("27.3", "27C47", "27.3")],
    "signer": True,
    "signer_ready": True,
}
HOSTED = {
    "route": "gh-xcode-27",
    "reachable": True,
    "macos_build": "26A434",
    "xcodes": [xcode("27.2", "27B52", "27.2"), xcode("27.3", "27C47", "27.3")],
}
OLD = {"route": "gh-macos-26", "reachable": True, "macos_build": "26A434", "xcodes": [xcode("26.6", "17F113", "26.5")]}
INTEL = {
    "route": "mini",
    "reachable": True,
    "macos_build": "26A434",
    "xcodes": [xcode("26.6", "17F113", "26.5", False, "Xcode binary is arm64; host CPU is x86_64")],
}
DOWN = {"route": "boringstack", "reachable": False, "unreachable_reason": "ssh: connect timed out"}
DUO = r.Requirement(app="golf", min_ios_sdk="27.1")


def test_build_test_accepts_rc_host_with_ga_xcode():
    verdict = r.evaluate(MAIN, DUO, REGISTRY, r.BUILD_TEST)
    assert verdict.eligible and verdict.xcode["build"] == "27C47"


def test_release_build_refuses_rc_host_with_exact_reason():
    verdict = r.evaluate(MAIN, DUO, REGISTRY, r.RELEASE_BUILD)
    assert not verdict.eligible
    assert "host macOS 26C60 is Apple class 'rc'" in verdict.reasons[0]


def test_release_build_picks_newest_ga_xcode_on_ga_host():
    verdict = r.evaluate(HOSTED, DUO, REGISTRY, r.RELEASE_BUILD)
    assert verdict.eligible and verdict.xcode["version"] == "27.3"


def test_artifact_storage_blocks_only_release_handoff():
    blocked = dict(HOSTED, artifact_storage_blocked="artifact storage quota hit")
    assert r.evaluate(blocked, DUO, REGISTRY, r.BUILD_TEST).eligible
    verdict = r.evaluate(blocked, DUO, REGISTRY, r.RELEASE_BUILD)
    assert not verdict.eligible and "artifact storage quota hit" in verdict.reasons
    local = r.Requirement(app="golf", min_ios_sdk="27.1", needs_artifact_storage=False)
    assert r.evaluate(blocked, local, REGISTRY, r.RELEASE_BUILD).eligible
    # A verified private draft release carries the product when artifact storage is full.
    private = r.Requirement(app="golf", min_ios_sdk="27.1", private_draft_ready=True)
    assert r.evaluate(blocked, private, REGISTRY, r.RELEASE_BUILD).eligible
    unverified = r.Requirement(app="golf", min_ios_sdk="27.1")
    assert not r.evaluate(blocked, unverified, REGISTRY, r.RELEASE_BUILD).eligible


def test_sdk_too_old_and_not_runnable_reasons():
    assert "provides iOS SDK 26.5; app needs >= 27.1" in r.evaluate(OLD, DUO, REGISTRY, r.BUILD_TEST).reasons[0]
    assert "cannot run on this host" in r.evaluate(INTEL, DUO, REGISTRY, r.BUILD_TEST).reasons[0]


def test_beta_xcode_only_for_build_test_and_unpublished_refused():
    beta = dict(HOSTED, xcodes=[xcode("27.3", "27C5035i", "27.3")])
    assert r.evaluate(beta, DUO, REGISTRY, r.BUILD_TEST).eligible
    assert "App Store builds need a GA Xcode" in r.evaluate(beta, DUO, REGISTRY, r.RELEASE_BUILD).reasons[0]
    unknown = dict(HOSTED, xcodes=[xcode("27.9", "27Z1", "27.9")])
    assert "not an Apple-published Xcode" in r.evaluate(unknown, DUO, REGISTRY, r.BUILD_TEST).reasons[0]
    nothing = dict(HOSTED, xcodes=[])
    assert r.evaluate(nothing, DUO, REGISTRY, r.BUILD_TEST).reasons == ["no Xcode installed on this route"]


def test_app_pins_are_honoured_not_widened():
    pinned = r.Requirement(
        app="cobble", min_ios_sdk="27.1", allowed_macos_builds=("26B123",), exact_xcode_build="27B52"
    )
    verdict = r.evaluate(HOSTED, pinned, REGISTRY, r.RELEASE_BUILD)
    assert not verdict.eligible and "not in the app's pinned host list" in verdict.reasons[0]
    on_pinned = dict(HOSTED, macos_build="26B123")
    ok = r.evaluate(on_pinned, pinned, REGISTRY, r.RELEASE_BUILD)
    assert ok.eligible and ok.xcode["build"] == "27B52"
    assert r.evaluate(HOSTED, pinned, REGISTRY, r.BUILD_TEST).eligible


def test_signing_only_on_ready_signer():
    assert r.evaluate(MAIN, DUO, REGISTRY, r.SIGN).eligible
    assert "not the protected signer" in r.evaluate(HOSTED, DUO, REGISTRY, r.SIGN).reasons[0]
    unready = dict(MAIN, signer_ready=False, signer_reason="identity absent")
    assert "identity absent" in r.evaluate(unready, DUO, REGISTRY, r.SIGN).reasons[0]


def test_select_reports_every_route_when_none_qualifies():
    selection = r.select([DOWN, MAIN, OLD, INTEL], DUO, REGISTRY, r.RELEASE_BUILD)
    assert selection.chosen is None
    text = selection.no_route_reason
    assert text.startswith("NO ROUTE for golf release_build:")
    for name in ("boringstack", "main", "gh-macos-26", "mini"):
        assert f"  {name}: " in text
    chosen = r.select([DOWN, MAIN, HOSTED], DUO, REGISTRY, r.RELEASE_BUILD)
    assert chosen.chosen.route == "gh-xcode-27" and chosen.no_route_reason == ""


def test_readiness_covers_all_stages_and_unknown_stage_refused():
    result = r.readiness([MAIN, HOSTED], DUO, REGISTRY)
    assert set(result) == set(r.STAGES)
    assert result[r.SIGN].chosen.route == "main"
    with pytest.raises(ValueError):
        r.evaluate(MAIN, DUO, REGISTRY, "publish")


def test_provenance_reasons():
    good = {"DTXcodeBuild": "27C47", "DTSDKName": "iphoneos27.3", "BuildMachineOSBuild": "26A434"}
    assert r.provenance_reasons(good, REGISTRY, DUO) == []
    bad = {"DTXcodeBuild": "27C5035i", "DTSDKName": "iphonesimulator27.3", "BuildMachineOSBuild": "26C60"}
    reasons = r.provenance_reasons(bad, REGISTRY, DUO)
    assert len(reasons) == 3
    old_sdk = dict(good, DTSDKName="iphoneos26.5")
    assert "older than the app's minimum iOS SDK" in r.provenance_reasons(old_sdk, REGISTRY, DUO)[0]
    pinned = r.Requirement(app="cobble", allowed_macos_builds=("26B123",), exact_xcode_build="27B52")
    pinned_reasons = r.provenance_reasons(good, REGISTRY, pinned)
    assert any("differs from pinned 27B52" in x for x in pinned_reasons)
    assert any("BuildMachineOSBuild 26A434 is not in" in x for x in pinned_reasons)


def test_version_tuple_handles_suffixes():
    assert r.version_tuple("27.3") > r.version_tuple("27.1") > r.version_tuple("26.5")
    assert r.version_tuple("27.0.1") == (27, 0, 1)
    assert r.version_tuple("x") == (0,)
    assert t.GA == "ga"


def test_metal_app_needs_a_proven_metal_toolchain():
    metal = r.Requirement(app="koi", min_ios_sdk="18.0", needs_metal_toolchain=True)

    def verdict(state, requirement=metal):
        facts = dict(MAIN, xcodes=[dict(xcode("27.3", "27C47", "27.3"), metal_toolchain=state)])
        return r.evaluate(facts, requirement, REGISTRY, r.BUILD_TEST)

    assert verdict(True).eligible
    assert "has no Metal Toolchain" in verdict(False).reasons[0]
    assert "nothing here proves the Metal Toolchain" in verdict(None).reasons[0]
    assert verdict(False, DUO).eligible

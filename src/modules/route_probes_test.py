import subprocess

from modules import route_probes as p

ARM_PROBE = """arch=arm64
macos_build=26C60
macos_version=27.3
xcode=/Applications/Xcode.app|27.3|27C47|26.6|arm64|27.3|27.3|yes|no
xcode=/Applications/Xcode_28.app|28.0|28A1|28.1|arm64|28.0|28.0|yes|yes
xcode=/Applications/Xcode_broken.app|27.2|27B52|26.6|arm64|27.2|27.2|no
"""
INTEL_PROBE = """arch=x86_64
macos_build=24G716
macos_version=15.7.7
xcode=/Applications/Xcode.app|26.6|17F113|15.6|arm64|26.5|26.5|yes
"""
README = """
- OS Version: macOS 27.0.1 (26A434)
- Image Version: 20261216.0451.1
| 27.3           | 27C47   | /Applications/Xcode_27.3_Release_Candidate.app | /Applications/Xcode_27.3.app |
| 27.1 (default) | 27A9275 | /Applications/Xcode_27.1.app                   | /Applications/Xcode.app      |
| iOS 27.1                  | iphoneos27.1         | 27.1          |
| iOS 27.3                  | iphoneos27.3         | 27.3          |
| Simulator - iOS 27.3      | iphonesimulator27.3  | 27.3          |
"""
INTEL_README = """
- OS Version: macOS 26.7.3 (25G342)
| 26.6 (default) | 17F113 | /Applications/Xcode_26.6.app | /Applications/Xcode.app |
| iOS 26.5                  | iphoneos26.5         | 26.5, 26.6    |
"""


def test_parse_host_probe_marks_runnable_and_reasons():
    facts = p.parse_host_probe(ARM_PROBE, "main")
    by_build = {x["build"]: x for x in facts["xcodes"]}
    assert facts["reachable"] and facts["macos_build"] == "26C60" and facts["arch"] == "arm64"
    assert by_build["27C47"]["runnable"]
    assert "needs macOS 28.1" in by_build["28A1"]["not_runnable_reason"]
    assert "xcodebuild is missing" in by_build["27B52"]["not_runnable_reason"]
    intel = p.parse_host_probe(INTEL_PROBE, "mini")
    assert intel["xcodes"][0]["not_runnable_reason"] == "Xcode binary is arm64; host CPU is x86_64"
    assert not p.parse_host_probe("", "x")["reachable"]


def test_probe_host_runs_the_real_local_probe():
    facts = p.probe_host("local")
    assert facts["reachable"] and facts["macos_build"]
    assert facts["arch"] == subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()


def test_probe_host_reports_unreachable_ssh_host():
    facts = p.probe_host("nowhere", "no-such-host.invalid", timeout=20)
    assert not facts["reachable"] and facts["unreachable_reason"]


def test_parse_runner_readme_maps_each_xcode_to_its_sdk():
    facts = p.parse_runner_readme(README, "gh-xcode-27", "xcode-27")
    assert facts["macos_build"] == "26A434" and facts["image_version"] == "20261216.0451.1"
    sdks = {x["build"]: (x["iphoneos_sdk"], x["iphonesimulator_sdk"]) for x in facts["xcodes"]}
    assert sdks == {"27C47": ("27.3", "27.3"), "27A9275": ("27.1", "")}
    intel = p.parse_runner_readme(INTEL_README, "gh-macos-26", "macos-26")
    assert intel["arch"] == "x86_64" and intel["xcodes"][0]["iphoneos_sdk"] == "26.5"
    assert not p.parse_runner_readme("nothing", "r", "l")["reachable"]


def event(at, labels, conclusion, ran, classes, message=""):
    return {
        "repo": "o/r",
        "run": 1,
        "job": 2,
        "labels": labels,
        "conclusion": conclusion,
        "at": at,
        "ran_on_hosted": ran,
        "classes": classes,
        "messages": [message] if message else [],
    }


ARTIFACT = "Failed to CreateArtifact: Artifact storage quota has been hit. Unable to upload\nMore info"
BILLING = (
    "The job was not started because recent account payments have failed or your spending limit needs to be increased."
)
CAPACITY = "The job was not acquired by Runner of type hosted even after multiple attempts"


def test_hosted_blockers_newest_evidence_wins():
    events = [
        event("2026-12-29T20:48:06Z", ["xcode-27"], "failure", True, ["artifact_storage"], ARTIFACT),
        event("2026-12-09T21:29:41Z", ["xcode-27"], "cancelled", False, ["capacity"], CAPACITY),
        event("2026-11-26T03:55:30Z", ["macos-26"], "failure", False, ["billing"], BILLING),
    ]
    blockers, artifact = p.hosted_blockers(events, "xcode-27")
    assert blockers == [] and "Unable to upload" in artifact
    blockers, _ = p.hosted_blockers(events[1:], "macos-26")
    assert len(blockers) == 1 and "billing" in blockers[0]
    blockers, _ = p.hosted_blockers(events[1:], "xcode-27")
    assert any("capacity" in b for b in blockers) and any("billing" in b for b in blockers)
    # A later successful job that stored nothing clears capacity and billing, never artifact storage.
    ran = [event("2026-12-30T00:00:00Z", ["xcode-27"], "success", True, [])] + events
    blockers, artifact = p.hosted_blockers(ran, "xcode-27")
    assert blockers == [] and "Unable to upload" in artifact and "resets" in artifact
    stored = [p.stored_event("o/r", {"created_at": "2027-01-01T00:10:00Z", "workflow_run": {"id": 5}})] + events
    assert p.hosted_blockers(stored, "xcode-27") == ([], "")
    older = [p.stored_event("o/r", {"created_at": "2026-12-01T00:10:00Z"})] + events
    assert p.hosted_blockers(older, "xcode-27")[1]


def test_now_is_utc_iso():
    assert p.now().endswith("+00:00")


def test_host_probe_reads_the_metal_toolchain_and_leaves_unknown_unknown():
    facts = p.parse_host_probe(ARM_PROBE, "main")
    assert [x["metal_toolchain"] for x in facts["xcodes"]] == [False, True, None]

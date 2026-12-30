import json
from pathlib import Path

import pytest
import run_native


def phone(name, family="iPhone"):
    return {"name": name, "identifier": name.replace(" ", "-"), "productFamily": family}


def runtime(version, *devices, available=True):
    return {
        "platform": "iOS",
        "version": version,
        "identifier": f"iOS-{version}-{devices[0]['name']}",
        "isAvailable": available,
        "supportedDeviceTypes": list(devices),
    }


RUNTIMES = [
    runtime("26.5", phone("iPhone 17")),
    runtime("27.10", phone("iPhone 18 Pro"), phone("iPhone 18 Pro Max"), phone("iPhone 17 Pro Max")),
    runtime("27.2", phone("iPhone Duo")),
    runtime("27.11", phone("iPhone 99"), available=False),
]


def test_pick_uses_the_newest_ready_runtime_that_has_the_device():
    assert run_native.pick(RUNTIMES) == ("iOS-27.10-iPhone 18 Pro", "iPhone-18-Pro-Max")
    assert run_native.pick(RUNTIMES, "iPhone Duo") == ("iOS-27.2-iPhone Duo", "iPhone-Duo")
    with pytest.raises(SystemExit, match="iPhone 3G"):
        run_native.pick(RUNTIMES, "iPhone 3G")


def test_only_the_exact_count_with_every_test_passed_is_accepted():
    good = {"totalTestCount": 4, "passedTests": 4, "result": "Passed"}
    assert run_native.problems(good, 4) == []
    assert run_native.problems(good, 5)
    assert run_native.problems({}, 4)
    assert run_native.problems({**good, "totalTestCount": 5}, 4)
    assert run_native.problems({**good, "result": "Failed"}, 4)
    failed = {**good, "totalTestCount": 5, "testFailures": [{"testName": "t", "failureText": "why"}]}
    assert "t: why" in run_native.problems(failed, 4)


def test_command_runs_the_given_tests_unsigned_on_the_owned_simulator():
    extra = ["-project", "A.xcodeproj", "-scheme", "A", "-only-testing:T"]
    command = run_native.xcodebuild_command("UDID", Path("r.xcresult"), extra)
    assert command[:6] == ["xcodebuild", *extra] and command[-1] == "test"
    assert "platform=iOS Simulator,id=UDID" in command and "CODE_SIGNING_ALLOWED=NO" in command
    with pytest.raises(SystemExit, match="-scheme"):
        run_native.xcodebuild_command("UDID", Path("r"), ["-project", "A.xcodeproj"])


def test_an_unknown_device_stops_before_any_simulator_is_created():
    with pytest.raises(SystemExit, match="no installed iOS runtime supports iPhone Zero"):
        run_native.main(["--expect", "1", "--device", "iPhone Zero", "--", "-project", "A", "-scheme", "A"])


def test_receipt_names_the_commit_simulator_and_counts(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    line = run_native.receipt(
        {"result": "Passed", "totalTestCount": 2, "passedTests": 2, "failedTests": 0}, "Duo", "27"
    )
    label, _, data = line.partition(" ")
    assert label == "NATIVE_TESTS" and json.loads(data)["commit"] == "a" * 40
    assert json.loads(data)["totalTestCount"] == 2 and json.loads(data)["device"] == "Duo"

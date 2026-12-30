#!/usr/bin/env python3
"""Run an app's native tests on one task-owned simulator and require an exact result.

    run_native.py --expect N [--device "iPhone Duo"] [--grant camera:bundle.id] \
        -- -project P -scheme S -configuration C [-only-testing:...]

Creates a simulator, runs ``xcodebuild test`` with the given arguments, deletes the
simulator again, and fails unless exactly N tests ran and all N passed.
Nothing is uploaded: a NATIVE_TESTS receipt line and any failures go to the job log.
Copy this file into ``.github/release/run_native.py`` of an app repo.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def pick(runtimes: list, device: str = "") -> tuple:
    """(runtime id, device type id) on the newest iOS runtime that supports the wanted iPhone."""
    ready = [r for r in runtimes if r.get("platform") == "iOS" and r.get("isAvailable")]
    ready.sort(key=lambda r: [int(x) for x in r["version"].split(".")], reverse=True)
    for runtime in ready:
        phones = [d for d in runtime.get("supportedDeviceTypes", []) if d.get("productFamily") == "iPhone"]
        if device:
            phones = [d for d in phones if d["name"] == device]
        else:
            phones = [d for d in phones if "Duo" not in d["name"]]
            phones = [d for d in phones if d["name"].endswith("Pro Max")] or phones
        if phones:  # simctl lists the newest model first
            return runtime["identifier"], phones[0]["identifier"]
    raise SystemExit(f"run_native: no installed iOS runtime supports {device or 'an ordinary iPhone'}")


def problems(summary: dict, expected: int) -> list:
    counts = {key: summary.get(key) for key in ("totalTestCount", "passedTests")}
    found = [f"{f.get('testName')}: {f.get('failureText')}" for f in summary.get("testFailures", [])]
    if set(counts.values()) != {expected} or summary.get("result") != "Passed":
        found.append(f"expected {expected} tests, all passed; got {counts}, result {summary.get('result')}")
    return found


def receipt(summary: dict, device: str, runtime: str) -> str:
    """One log line naming the commit, simulator and Xcode's own counts for this run."""
    counts = {key: summary.get(key) for key in ("result", "totalTestCount", "passedTests", "failedTests")}
    commit = os.environ.get("GITHUB_SHA", "local")
    return "NATIVE_TESTS " + json.dumps({"commit": commit, "device": device, "runtime": runtime, **counts})


def xcodebuild_command(udid: str, bundle: Path, extra: list) -> list:
    if "-project" not in extra or "-scheme" not in extra:
        raise SystemExit("run_native: give -project and -scheme after --")
    return [
        "xcodebuild",
        *extra,
        "-destination",
        f"platform=iOS Simulator,id={udid}",
        "-resultBundlePath",
        str(bundle),
        "-destination-timeout",
        "120",
        "-collect-test-diagnostics",
        "never",
        "-parallel-testing-enabled",
        "NO",
        "CODE_SIGNING_ALLOWED=NO",
        "EXCLUDED_ARCHS=x86_64",
        "test",
    ]


def _simctl(*args: str, timeout: int = 300) -> str:
    return subprocess.run(
        ["xcrun", "simctl", *args], check=True, text=True, stdout=subprocess.PIPE, timeout=timeout
    ).stdout.strip()


def run(expected: int, device: str, grant: str, extra: list) -> int:
    runtime, kind = pick(json.loads(_simctl("list", "runtimes", "available", "-j"))["runtimes"], device)
    udid = _simctl("create", f"native-test-{os.getpid()}", kind, runtime)
    print(f"simulator {udid} {kind} {runtime}", flush=True)
    try:
        if grant:
            service, _, bundle_id = grant.partition(":")
            _simctl("boot", udid)
            _simctl("bootstatus", udid, "-b", timeout=600)
            _simctl("privacy", udid, "grant", service, bundle_id)
        with tempfile.TemporaryDirectory() as scratch:
            bundle = Path(scratch) / "native.xcresult"
            status = subprocess.run(xcodebuild_command(udid, bundle, extra), check=False).returncode
            if not bundle.exists():
                raise SystemExit(f"run_native: xcodebuild exited {status} without a result bundle")
            text = subprocess.check_output(
                ["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", str(bundle)], timeout=300
            )
        summary = json.loads(text)
        print(receipt(summary, kind, runtime), flush=True)
        found = problems(summary, expected)
        for line in found:
            print(f"::error::{line}", flush=True)
        return status or int(bool(found))
    finally:
        subprocess.run(["xcrun", "simctl", "delete", udid], check=False, timeout=300)


def main(argv: list) -> int:
    split = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expect", type=int, required=True)
    parser.add_argument("--device", default="")
    parser.add_argument("--grant", default="")
    args = parser.parse_args(argv[:split])
    return run(args.expect, args.device, args.grant, argv[split + 1 :])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

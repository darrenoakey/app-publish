import argparse
import io
import json
import plistlib
import subprocess
import zipfile
from contextlib import redirect_stderr, redirect_stdout

import pytest

import runner_routes as rr
from modules import routes

CONFIG = """
order = ["main", "gh"]
[routes.main]
kind = "local"
signer = true
[routes.gh]
kind = "github-hosted"
label = "xcode-27"
readme = "xcode-27-arm64-Readme.md"
[app_defaults]
min_ios_sdk = "27.1"
[apps.golf]
workflow = ".github/workflows/appstore.yml"
[apps.cobble]
allowed_macos_builds = ["26B123"]
exact_xcode_build = "27B52"
needs_artifact_storage = false
[apps.private]
private_draft_ready = true
"""
FACTS = [
    {
        "route": "main",
        "reachable": True,
        "macos_build": "26C60",
        "signer": True,
        "signer_ready": True,
        "xcodes": [
            {
                "version": "27.3",
                "build": "27C47",
                "iphoneos_sdk": "27.3",
                "runnable": True,
                "path": "/Applications/Xcode.app",
            }
        ],
    },
    {
        "route": "gh",
        "reachable": True,
        "macos_build": "26A434",
        "artifact_storage_blocked": "artifact storage full",
        "xcodes": [
            {
                "version": "27.3",
                "build": "27C47",
                "iphoneos_sdk": "27.3",
                "runnable": True,
                "path": "/Applications/Xcode_27.3.app",
            }
        ],
    },
]


def write_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    return path


def test_load_config_and_requirements(tmp_path):
    config = rr.load_config(write_config(tmp_path))
    golf = rr.requirement_for(config, "golf")
    assert golf.min_ios_sdk == "27.1" and golf.release_host_classes == ("ga",)
    cobble = rr.requirement_for(config, "cobble")
    assert cobble.allowed_macos_builds == ("26B123",) and not cobble.needs_artifact_storage
    assert not golf.private_draft_ready and rr.requirement_for(config, "private").private_draft_ready is True
    with pytest.raises(SystemExit):
        rr.load_config(tmp_path / "absent.toml")
    empty = tmp_path / "empty.toml"
    empty.write_text("x = 1\n")
    with pytest.raises(SystemExit):
        rr.load_config(empty)


def probe_args(tmp_path, **extra):
    facts = tmp_path / "facts.json"
    facts.write_text(json.dumps(FACTS))
    values = {
        "facts": str(facts),
        "write_facts": None,
        "json": str(tmp_path / "report.json"),
        "app": None,
        "stage": None,
    }
    values.update(extra)
    return argparse.Namespace(**values)


def test_probe_reports_routes_and_fails_fast_without_one(tmp_path):
    config = rr.load_config(write_config(tmp_path))
    registry = {
        "macOS": {
            "26C60": {"class": "rc", "title": "macOS 27.3 RC (26C60)"},
            "26A434": {"class": "ga", "title": "macOS 27.0.1 (26A434)"},
        },
        "Xcode": {"27C47": {"class": "ga", "title": "Xcode 27.3 (27C47)"}},
    }
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = rr.command_probe(probe_args(tmp_path, app="golf"), config, registry)
    assert code == rr.NO_ROUTE
    assert "OK    golf               build_test     -> main with Xcode 27.3 (27C47)" in out.getvalue()
    assert "NO ROUTE for golf release_build:" in err.getvalue()
    assert "artifact storage full" in err.getvalue() and "Apple class 'rc'" in err.getvalue()
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["golf"]["sign"]["chosen"] == "main" and report["golf"]["release_build"]["chosen"] is None
    with redirect_stdout(io.StringIO()):
        assert rr.command_probe(probe_args(tmp_path, app="golf", stage=routes.BUILD_TEST), config, registry) == 0


def ipa(tmp_path, info):
    path = tmp_path / "App.ipa"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Payload/App.app/Info.plist", plistlib.dumps(info))
    return path


def test_provenance_from_ipa_and_app_bundle(tmp_path):
    config = write_config(tmp_path)
    good = {"DTXcodeBuild": "27C47", "DTSDKName": "iphoneos27.3", "BuildMachineOSBuild": "26A434"}
    assert rr.provenance_check(ipa(tmp_path, good), "golf", config) == []
    app = tmp_path / "App.app"
    app.mkdir()
    (app / "Info.plist").write_bytes(plistlib.dumps(dict(good, BuildMachineOSBuild="26C60")))
    assert "Apple class 'rc'" in rr.provenance_check(app, "golf", config)[0]
    pinned = rr.provenance_check(ipa(tmp_path, good), "cobble", config)
    assert any("pinned 27B52" in reason for reason in pinned)
    defaults = rr.provenance_check(ipa(tmp_path, good), "golf", tmp_path / "no-config.toml")
    assert defaults == []
    broken = tmp_path / "broken.ipa"
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("Payload/readme.txt", "x")
    with pytest.raises(ValueError):
        rr.read_info_plist(broken)


def test_lint_command_reads_app_workflows(tmp_path):
    repo = tmp_path / "golf"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "appstore.yml").write_text("    runs-on: macos-13\n")
    config = {
        "routes": {"main": {"kind": "local"}},
        "apps": {
            "golf": {"repo": str(repo), "workflow": ".github/workflows/appstore.yml"},
            "koi": {"repo": str(repo)},
            "gone": {"repo": str(tmp_path / "missing"), "workflow": "x.yml"},
        },
    }
    out = io.StringIO()
    with redirect_stdout(out):
        code = rr.command_lint(argparse.Namespace(app=None), config, {})
    text = out.getvalue()
    assert code == 1
    assert "DRIFT golf: [runs-on]" in text and "NOTE  koi: no GitHub workflow configured" in text
    assert "FAIL  gone: workflow" in text


def test_refresh_from_saved_page_and_cli_parsing(tmp_path, monkeypatch):
    page = tmp_path / "page.html"
    page.write_text(
        '<article id="1" class="a"><h2>macOS 27.3 (26C62)</h2></article>'
        '<article id="2" class="a"><h2>Xcode 27.3 (27C47)</h2></article>'
    )
    target = tmp_path / "registry.json"
    monkeypatch.setattr(rr.toolchain_registry, "REGISTRY_PATH", target)
    monkeypatch.setattr(rr.toolchain_registry.refresh, "__defaults__", (target,))
    with redirect_stdout(io.StringIO()):
        assert rr.main(["refresh-registry", "--page", str(page)]) == 0
    assert json.loads(target.read_text())["macOS"]["26C62"]["class"] == "ga"
    good = {"DTXcodeBuild": "27C47", "DTSDKName": "iphoneos27.3", "BuildMachineOSBuild": "26C62"}
    monkeypatch.setattr(rr.toolchain_registry.load, "__defaults__", (target,))
    with redirect_stdout(io.StringIO()):
        assert rr.main(["provenance", "--app", "golf", str(ipa(tmp_path, good))]) == 0


def test_metal_shaders_are_found_in_the_app_checkout(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    config = {"apps": {"koi": {"repo": str(tmp_path)}, "gone": {"repo": str(tmp_path / "missing")}}}
    assert not rr.requirement_for(config, "koi").needs_metal_toolchain
    (tmp_path / "Water.metal").write_text("// shader\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "Water.metal"], check=True)
    assert rr.requirement_for(config, "koi").needs_metal_toolchain
    assert not rr.requirement_for(config, "gone").needs_metal_toolchain
    config["apps"]["koi"]["needs_metal_toolchain"] = False
    assert not rr.requirement_for(config, "koi").needs_metal_toolchain


def test_readback_refuses_an_app_with_no_approved_storage(tmp_path):
    errors = io.StringIO()
    with redirect_stderr(errors):
        code = rr.main(
            ["readback", "--app", "nobody", "--run", "1", "--commit", "a" * 40, "--out", str(tmp_path / "x")]
        )
    assert code == 1 and "REFUSE nobody has no approved private draft release" in errors.getvalue()

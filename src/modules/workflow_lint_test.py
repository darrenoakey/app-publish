from pathlib import Path

from modules import routes as r
from modules import workflow_lint as w

LABELS = {
    "xcode-27": {
        "kind": "github-hosted",
        "image_version": "20261216",
        "xcodes": [
            {"path": "/Applications/Xcode_27.3.app", "version": "27.3", "iphoneos_sdk": "27.3"},
            {"path": "/Applications/Xcode_27.2.app", "version": "27.2", "iphoneos_sdk": "27.2"},
        ],
    },
    "macos-26": {
        "kind": "github-hosted",
        "image_version": "20261215",
        "xcodes": [{"path": "/Applications/Xcode_26.6.app", "version": "26.6", "iphoneos_sdk": "26.5"}],
    },
}
DUO = r.Requirement(app="golf", min_ios_sdk="27.1")

DRIFTED = """
jobs:
  release:
    runs-on: macos-26
    steps:
      - name: Select Xcode
        run: sudo xcode-select -s /Applications/Xcode_26.6.app
      - name: Archive
        run: fastlane ios build
      - name: Upload binary
        run: fastlane ios upload_binary
      - name: Keep IPA
        uses: actions/upload-artifact@v4
        with:
          name: ipa
"""


def checks(findings):
    return sorted(f.check for f in findings)


def test_drifted_workflow_reports_every_class():
    found = w.lint(DRIFTED, LABELS, DUO)
    assert checks(found) == ["artifact-capacity", "artifact-retention", "hosted-signing", "ios-sdk"]
    assert "provides iOS SDK 26.5; golf needs >= 27.1" in next(f.detail for f in found if f.check == "ios-sdk")


def test_missing_and_unknown_labels_and_removed_xcode():
    assert checks(w.lint("jobs: {}", LABELS, DUO)) == ["runs-on"]
    assert "matches no configured route" in w.lint("    runs-on: macos-13\n", LABELS, DUO)[0].detail
    gone = "    runs-on: [xcode-27]\n      - run: sudo xcode-select -s /Applications/Xcode_26.6.app\n"
    assert "is not on the xcode-27 image" in w.lint(gone, LABELS, DUO)[0].detail
    default = "    runs-on: xcode-27\n      - run: sudo xcode-select -s /Applications/Xcode.app\n"
    assert w.lint(default, LABELS, DUO) == []


def test_shared_template_is_clean():
    template = Path(__file__).resolve().parents[2] / "templates" / "workflows" / "iphone-build-test-package.yml"
    assert w.lint(template.read_text(), LABELS, DUO) == []


def test_private_handoff_template_is_clean():
    template = Path(__file__).resolve().parents[2] / "templates" / "workflows" / "iphone-build-test-private-handoff.yml"
    assert w.lint(template.read_text(), LABELS, DUO) == []


def test_label_with_a_trailing_comment_is_still_checked():
    text = "jobs:\n  a:\n    runs-on: macos-99   # pinned\n    steps:\n      - run: true\n"
    assert [f.check for f in w.lint("\n" + text, LABELS, DUO)] == ["runs-on"]


def test_checkout_without_contents_permission_is_drift():
    text = """
permissions: {}
jobs:
  a:
    runs-on: xcode-27
    steps:
      - uses: actions/checkout@v4
"""
    assert [f.check for f in w.lint(text, LABELS, DUO)] == ["checkout-permission"]
    allowed = text.replace("    steps:", "    permissions:\n      contents: read\n    steps:")
    assert w.lint(allowed, LABELS, DUO) == []


def test_private_handoff_must_stay_opt_in_scoped_and_artifact_free():
    template = Path(__file__).resolve().parents[2] / "templates" / "workflows" / "iphone-build-test-private-handoff.yml"
    text = template.read_text()
    changes = {
        "lacks": ("github.event.repository.private && ", ""),
        "no permissions": ("permissions: {}", "permissions:\n  contents: read"),
        "stores nothing has": ("contents: read ", "contents: write "),
        "before the archive": ("handoff.py preflight", "handoff.py other"),
        "must not use Actions artifacts": ("actions/checkout@v4", "actions/upload-artifact@v4"),
    }
    for expected, (old, new) in changes.items():
        assert old in text
        found = [f for f in w.lint(text.replace(old, new), LABELS, DUO) if f.check == "handoff-scope"]
        assert found, expected


def test_default_package_template_never_asks_for_write_permission():
    path = Path(__file__).resolve().parents[2] / "templates" / "workflows" / "iphone-build-test-package.yml"
    text = path.read_text()
    assert "permissions: {}" in text
    assert not [line for line in text.splitlines() if line.partition("#")[0].rstrip().endswith(": write")]
    package = text.partition("\n  package:")[2]
    order = [
        "artifact-capacity-probe-${{",
        "xcodebuild archive",
        "record.py",
        "name: unsigned-${{ github.sha }}-${{ github.run_id }}",
    ]
    assert [package.index(x) for x in order] == sorted(package.index(x) for x in order)
    assert package.count("retention-days: 1") == 2 and "github.event.repository.private" in package

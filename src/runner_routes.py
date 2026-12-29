"""Shared iPhone build/test, release-build and signing route readiness.

  ./run routes probe [--app APP] [--stage STAGE] [--facts FILE] [--write-facts FILE]
  ./run routes lint-workflows [--app APP]
  ./run routes provenance --app APP PATH.(ipa|app)
  ./run routes refresh-registry [--page FILE]

Routes and app requirements come from local/config.toml (gitignored); see
docs/runner-routes.md. ``probe`` exits 0 only when every requested app/stage has a
route and otherwise prints every route's exact reason and exits 3, so a job is
never left waiting on a runner that cannot take it.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

from modules import handoff_readback, route_probes, routes, toolchain_registry, workflow_lint

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "local" / "config.toml"
NO_ROUTE = 3


def load_config(path: Path = CONFIG_PATH) -> dict:
    if not path.is_file():
        raise SystemExit(f"ERROR: {path} is missing; routes and apps are configured there (docs/runner-routes.md)")
    config = tomllib.loads(path.read_text())
    if not config.get("routes"):
        raise SystemExit(f"ERROR: {path} has no [routes.*] tables")
    return config


def has_metal_shaders(repo: str) -> bool:
    """Does the app's checkout track .metal sources (so its build needs the Metal Toolchain)?"""
    if not repo or not Path(repo).is_dir():
        return False
    listed = subprocess.run(
        ["git", "-C", repo, "ls-files", "*.metal"], capture_output=True, text=True, timeout=30, check=False
    )
    return bool(listed.stdout.strip())


def requirement_for(config: dict, app: str) -> routes.Requirement:
    defaults = config.get("app_defaults", {})
    spec = {**defaults, **config.get("apps", {}).get(app, {})}
    return routes.Requirement(
        app=app,
        min_ios_sdk=str(spec.get("min_ios_sdk", "0")),
        release_host_classes=tuple(spec.get("release_host_classes", [toolchain_registry.GA])),
        allowed_macos_builds=tuple(spec.get("allowed_macos_builds", [])),
        exact_xcode_build=str(spec.get("exact_xcode_build", "")),
        needs_artifact_storage=bool(spec.get("needs_artifact_storage", True)),
        private_draft_ready=bool(spec.get("private_draft_ready", False)),
        needs_metal_toolchain=bool(spec.get("needs_metal_toolchain", has_metal_shaders(str(spec.get("repo", ""))))),
    )


def gather(config: dict) -> list[dict]:
    """Live facts for every configured route, in configured preference order."""
    repos = config.get("evidence", {}).get("repos", [])
    events = route_probes.hosted_evidence(repos) if repos else []
    facts = []
    for name in config.get("order", list(config["routes"])):
        spec = config["routes"][name]
        kind = spec.get("kind")
        if kind == "local":
            fact = route_probes.probe_host(name)
        elif kind == "ssh":
            fact = route_probes.probe_host(name, spec["ssh_host"])
        elif kind == "github-hosted":
            try:
                fact = route_probes.parse_runner_readme(route_probes.runner_readme(spec["readme"]), name, spec["label"])
            except RuntimeError as error:
                fact = {"route": name, "reachable": False, "unreachable_reason": str(error)}
            if not repos:
                fact.setdefault("blockers", []).append("no [evidence] repos configured; hosted availability unverified")
            else:
                blockers, artifact = route_probes.hosted_blockers(events, spec["label"])
                fact.setdefault("blockers", []).extend(blockers)
                if artifact:
                    fact["artifact_storage_blocked"] = artifact
        else:
            fact = {"route": name, "reachable": False, "unreachable_reason": f"unknown route kind {kind!r}"}
        fact["route"] = name
        if spec.get("signer"):
            fact["signer"] = True
            if fact.get("reachable"):
                fact["signer_ready"], fact["signer_reason"] = route_probes.probe_signer()
        fact["probed_at"] = route_probes.now()
        facts.append(fact)
    return facts


def _verdict_json(verdict: routes.Verdict) -> dict:
    xcode = verdict.xcode or {}
    return {
        "route": verdict.route,
        "eligible": verdict.eligible,
        "reasons": verdict.reasons,
        "xcode": {k: xcode.get(k) for k in ("version", "build", "path", "iphoneos_sdk")} if xcode else None,
    }


def command_probe(args: argparse.Namespace, config: dict, registry: dict) -> int:
    facts = json.loads(Path(args.facts).read_text()) if args.facts else gather(config)
    if args.write_facts:
        Path(args.write_facts).write_text(json.dumps(facts, indent=1, sort_keys=True) + "\n")
    apps = [args.app] if args.app else sorted(config.get("apps", {}))
    stages = [args.stage] if args.stage else list(routes.STAGES)
    missing, report = [], {}
    for app in apps:
        requirement = requirement_for(config, app)
        report[app] = {}
        for stage in stages:
            selection = routes.select(facts, requirement, registry, stage)
            report[app][stage] = {
                "chosen": selection.chosen.route if selection.chosen else None,
                "verdicts": [_verdict_json(v) for v in selection.verdicts],
            }
            if selection.chosen:
                xcode = selection.chosen.xcode or {}
                tool = f" with Xcode {xcode.get('version')} ({xcode.get('build')})" if xcode else ""
                print(f"OK    {app:<18} {stage:<14} -> {selection.chosen.route}{tool}")
            else:
                missing.append(selection.no_route_reason)
                print(f"NONE  {app:<18} {stage:<14} -> no eligible route")
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    for reason in missing:
        print(reason, file=sys.stderr)
    return NO_ROUTE if missing else 0


def command_lint(args: argparse.Namespace, config: dict, registry: dict) -> int:
    label_facts = {}
    for name, spec in config["routes"].items():
        if spec.get("kind") == "github-hosted":
            label_facts[spec["label"]] = route_probes.parse_runner_readme(
                route_probes.runner_readme(spec["readme"]), name, spec["label"]
            )
    total = 0
    for app, spec in sorted(config.get("apps", {}).items()):
        if args.app and app != args.app:
            continue
        workflow = spec.get("workflow")
        if not workflow:
            print(f"NOTE  {app}: no GitHub workflow configured")
            continue
        path = Path(spec["repo"]) / workflow
        if not path.is_file():
            print(f"FAIL  {app}: workflow {path} not found")
            total += 1
            continue
        findings = workflow_lint.lint(path.read_text(), label_facts, requirement_for(config, app))
        total += len(findings)
        for finding in findings:
            print(f"DRIFT {app}: [{finding.check}] {finding.detail}")
        if not findings:
            print(f"OK    {app}: {workflow}")
    return 1 if total else 0


def read_info_plist(path: Path) -> dict:
    if path.suffix == ".ipa":
        with zipfile.ZipFile(path) as archive:
            names = [
                n
                for n in archive.namelist()
                if n.count("/") == 2 and n.startswith("Payload/") and n.endswith(".app/Info.plist")
            ]
            if len(names) != 1:
                raise ValueError(f"{path} does not contain exactly one Payload/*.app/Info.plist")
            return plistlib.loads(archive.read(names[0]))
    return plistlib.loads((path / "Info.plist").read_bytes())


def provenance_check(path: Path, app: str, config_path: Path = CONFIG_PATH) -> list[str]:
    """Release-eligibility reasons for a built product; uses app config when present, defaults otherwise."""
    config = tomllib.loads(config_path.read_text()) if config_path.is_file() else {}
    return routes.provenance_reasons(read_info_plist(path), toolchain_registry.load(), requirement_for(config, app))


def command_readback(args: argparse.Namespace) -> int:
    """Print the unsigned .app a hosted run stored, once its origin and toolchain are both accepted."""
    config = tomllib.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.is_file() else {}
    try:
        app = handoff_readback.readback(config, args.app, args.run, args.commit, args.workflow, args.out)
    except handoff_readback.Refused as error:
        print(f"REFUSE {error}", file=sys.stderr)
        return 1
    reasons = provenance_check(app, args.app)
    for reason in reasons:
        print(f"REFUSE {reason}", file=sys.stderr)
    if reasons:
        return 1
    print(app)
    return 0


def command_provenance(args: argparse.Namespace) -> int:
    reasons = provenance_check(Path(args.path), args.app)
    for reason in reasons:
        print(f"REFUSE {reason}", file=sys.stderr)
    if not reasons:
        print(f"OK    {args.path} is release-eligible for {args.app}")
    return 1 if reasons else 0


def command_refresh(args: argparse.Namespace) -> int:
    if args.page:
        page = Path(args.page).read_text(encoding="utf-8")
    else:
        import requests

        response = requests.get(
            toolchain_registry.RELEASES_URL, timeout=60, headers={"User-Agent": "app-publish toolchain registry"}
        )
        response.raise_for_status()
        page = response.text
    registry = toolchain_registry.refresh(page)
    print(
        f"registry: {len(registry['macOS'])} macOS and {len(registry['Xcode'])} Xcode builds from {registry['source']}"
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="routes", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("--app")
    probe.add_argument("--stage", choices=routes.STAGES)
    probe.add_argument("--facts", help="evaluate recorded facts instead of probing")
    probe.add_argument("--write-facts", help="write the probed facts here")
    probe.add_argument("--json", help="write the full verdict report here")
    lint = sub.add_parser("lint-workflows")
    lint.add_argument("--app")
    prov = sub.add_parser("provenance")
    prov.add_argument("--app", required=True)
    prov.add_argument("path")
    back = sub.add_parser("readback", help="verify and unpack a hosted run's unsigned package; signs nothing")
    back.add_argument("--app", required=True)
    back.add_argument("--run", type=int, required=True)
    back.add_argument("--commit", required=True)
    back.add_argument("--workflow", default=".github/workflows/unsigned-release.yml")
    back.add_argument("--out", type=Path, required=True, help="new directory for the package")
    refresh = sub.add_parser("refresh-registry")
    refresh.add_argument("--page", help="use a saved copy of Apple's releases page")
    args = parser.parse_args(argv)
    if args.cmd == "readback":
        return command_readback(args)
    if args.cmd == "provenance":
        return command_provenance(args)
    if args.cmd == "refresh-registry":
        return command_refresh(args)
    config, registry = load_config(), toolchain_registry.load()
    return command_probe(args, config, registry) if args.cmd == "probe" else command_lint(args, config, registry)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

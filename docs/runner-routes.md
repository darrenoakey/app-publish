# Runner routes: shared iPhone build/test, release-build and signing readiness

`./run routes` decides, before any job is queued, which configured machine can do
each stage for each app, and fails fast with every machine's exact reason when none
can. It never installs, upgrades, signs, uploads or starts a simulator.

| Stage | Needs |
|---|---|
| `build_test` | reachable host; an Apple-published Xcode that runs on that CPU and macOS and ships the app's minimum iOS SDK |
| `release_build` | the above, plus a GA Xcode, a host macOS in the app's accepted classes (default `ga`, or the app's pinned build list), and for hosted routes a working handoff to the signer: Actions artifact storage, or a verified private draft release (`private_draft_ready = true`) when artifact storage is full |
| `sign` | only routes configured `signer = true`; ready when `rcodesign` and the encrypted distribution identity are present (same checks as `run health`, no Apple call) |

Commands (from this repo):

```sh
./run routes probe [--app APP] [--stage build_test|release_build|sign] [--json FILE] [--write-facts FILE]
./run routes probe --facts FILE          # re-evaluate recorded facts offline
./run routes lint-workflows [--app APP]  # drift in each app's GitHub workflow
./run routes provenance --app APP PATH   # release eligibility of a built .ipa or .app
./run routes refresh-registry            # refetch Apple's releases page into src/toolchain_registry.json
```

`probe` exits 0 when every requested app/stage has a route and 3 otherwise. The
`upload` pipeline step calls the same provenance check and refuses an IPA whose own
`DTXcodeBuild`, `DTSDKName` or `BuildMachineOSBuild` is not release-eligible.

## Sources of truth

* `src/toolchain_registry.json` (committed): every macOS and Xcode build on Apple's
  Developer Releases page, classed `ga`, `rc` or `beta`. GA wins when Apple ships the
  final release under the RC build. A release build numbered above a GA build of the
  same train (for example `25G342` after `25G83`) is a post-GA update and counts as GA.
  Anything else is `unreviewed`. Refresh it whenever Apple publishes a release.
* Hosts: a read-only shell probe (`sw_vers`, Xcode bundle plists, binary architectures,
  whether `metal` runs) run locally or over key-only SSH. An app that tracks `.metal`
  files needs a route with a proven Metal Toolchain, which Xcode does not include.
* GitHub-hosted labels: the `actions/runner-images` readme for the label (its real
  Xcodes and the SDK each ships), and the annotations of recent real jobs in the
  `[evidence]` repos. Billing, capacity and artifact-storage failures stay current until
  a later job proves them cleared.

## `local/config.toml` (gitignored)

```toml
order = ["main", "gh-xcode-27", "mini"]          # preference order

[routes.main]
kind = "local"
signer = true
[routes.gh-xcode-27]
kind = "github-hosted"
label = "xcode-27"
readme = "xcode-27-arm64-Readme.md"
[routes.mini]
kind = "ssh"
ssh_host = "10.0.0.46"

[evidence]
repos = ["owner/app"]

[app_defaults]
min_ios_sdk = "27.1"
release_host_classes = ["ga"]

[apps.cobble]
repo = "/path/to/checkout"
workflow = ".github/workflows/package.yml"
allowed_macos_builds = ["26B123", "26B131"]     # an app's own intentional pin is honoured, never widened
exact_xcode_build = "27B52"
private_draft_ready = true                      # read-only verified private draft release handoff; never assumed
```

## Workflow shape

`templates/workflows/iphone-build-test-package.yml` is the default. Every job is
read-only: build/test stores nothing, and `package` tests artifact storage before the
release archive, then keeps the unsigned product for one day. Signing stays on the signer
route. `lint-workflows` reports each app's drift from that shape.

Private repositories of one account share one artifact allowance. It is charged as
storage over time, so a deleted file still counts for the rest of the month; the allowance
resets at 00:00 UTC on the 1st. `probe` treats storage as full until a private
`[evidence]` repository stores a file later than the failure. Large files kept for the
default 90 days are what fill it, so always set `retention-days: 1`.

`templates/workflows/iphone-build-test-private-handoff.yml` with the three scripts in
`templates/release/` is the quota-independent variant. It uses no Actions artifacts.

* `run_native.py` runs the app's own native tests on one simulator it creates and
  deletes, and requires that exactly the expected number of tests ran and passed.
* `handoff.py preflight` refuses wrong storage before the archive starts; `package`
  stores the files and confirms each by size and sha256. It never writes a public
  release and never overwrites an asset.
* `record.py` writes the package and a manifest naming the commit, run and attempt.

It is opt-in, not the default: storing needs a manual dispatch with `mode=package`, in
the one private repository whose ID is written in the workflow, after its owner has set
`HANDOFF_DRAFT_ID` and `HANDOFF_DRAFT_TAG`. `lint-workflows` checks that scope
(`handoff-scope`). Such an app sets `private_draft_ready = true` only after a read-only
check confirms its draft release accepts files.

The signer takes a package with

    ./run routes readback --app <app> --run <run id> --commit <full sha> --out <new directory>

which signs nothing. It needs the app's approved storage in `local/config.toml`:

```toml
[apps.<app>.handoff]
repository = "owner/name"
repository_id = 1
owner_id = 2
draft_id = 3
draft_tag = "unsigned-builds"
bundle_id = "com.example.app"
```

For the default artifact route, set `storage = "artifact"` and leave out both `draft_`
lines. The artifact is accepted only when it was made by that run in that repository, its
bytes match GitHub's digest, and its manifest is the one the job printed.

It refuses unless the run is a successful first attempt of that workflow and commit, the
run's own log names the exact assets still on the draft release, the downloaded bytes
and manifest match, and the app's toolchain passes `provenance`.

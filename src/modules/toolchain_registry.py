"""Apple-published macOS and Xcode release classes, kept as a versioned registry.

The registry is generated from Apple's Developer Releases page
(https://developer.apple.com/news/releases/) and committed as
``src/toolchain_registry.json``. A build counts as GA when Apple published at least
one non-beta, non-RC release with that build number: Apple often ships the final
release under the RC build (for example Xcode 27.3 RC and Xcode 27.3 are both
27C47), so the GA entry wins. Builds Apple has not published are ``unreviewed``.
"""

from __future__ import annotations

import datetime
import hashlib
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path

RELEASES_URL = "https://developer.apple.com/news/releases/"
REGISTRY_PATH = Path(__file__).resolve().parent.parent / "toolchain_registry.json"
PRODUCTS = ("macOS", "Xcode")
GA, RC, BETA, UNREVIEWED = "ga", "rc", "beta", "unreviewed"
_RANK = {GA: 3, RC: 2, BETA: 1}
_ARTICLE = re.compile(r'<article id="([0-9a-z]+)"[^>]*>(.*?)</article>', re.S)
_TITLE = re.compile(r"<h2>([^<]+)</h2>")
_DATE = re.compile(r'article-date">([^<]+)<')
_RELEASE = re.compile(
    r"^(?P<product>macOS|Xcode) (?P<version>\d+(?:\.\d+)*)(?: (?P<label>beta(?: \d+)?(?: v\.?\s?\d+)?|RC(?: \d+)?))?"
    r" \((?P<build>[0-9]{2}[A-Z][0-9]{1,5}[a-z]?)\)$"
)


@dataclass(frozen=True)
class Release:
    product: str
    version: str
    release_class: str
    build: str
    title: str
    date: str
    url: str


def release_class(label: str | None) -> str:
    if not label:
        return GA
    return RC if label.startswith("RC") else BETA


def parse_releases(page: str) -> list[Release]:
    """Every macOS and Xcode release article on Apple's releases page."""
    releases = []
    for article_id, body in _ARTICLE.findall(page):
        title_match = _TITLE.search(body)
        if not title_match:
            continue
        title = html.unescape(title_match.group(1)).strip()
        match = _RELEASE.match(title)
        if not match:
            continue
        date_match = _DATE.search(body)
        releases.append(
            Release(
                product=match["product"],
                version=match["version"],
                release_class=release_class(match["label"]),
                build=match["build"],
                title=title,
                date=date_match.group(1).strip() if date_match else "",
                url=f"{RELEASES_URL}release-{article_id}/",
            )
        )
    return releases


def build_registry(page: str, fetched_at: str, source_sha256: str) -> dict:
    """Collapse releases to one entry per build; GA beats RC beats beta for the same build."""
    builds: dict[str, dict[str, dict]] = {product: {} for product in PRODUCTS}
    for release in parse_releases(page):
        table = builds[release.product]
        current = table.get(release.build)
        if current is None or _RANK[release.release_class] > _RANK[current["class"]]:
            table[release.build] = {
                "class": release.release_class,
                "version": release.version,
                "title": release.title,
                "date": release.date,
                "url": release.url,
            }
    if not builds["macOS"] or not builds["Xcode"]:
        raise ValueError("Apple releases page yielded no macOS or Xcode releases; refusing an empty registry")
    return {
        "schema": "app-publish-toolchain-registry/v1",
        "source": RELEASES_URL,
        "source_sha256": source_sha256,
        "fetched_at": fetched_at,
        "macOS": dict(sorted(builds["macOS"].items())),
        "Xcode": dict(sorted(builds["Xcode"].items())),
    }


def refresh(page: str, path: Path = REGISTRY_PATH) -> dict:
    """Rewrite the committed registry from a fetched Apple releases page."""
    registry = build_registry(
        page,
        fetched_at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        source_sha256=hashlib.sha256(page.encode("utf-8")).hexdigest(),
    )
    path.write_text(json.dumps(registry, indent=1, sort_keys=True) + "\n")
    return registry


def load(path: Path = REGISTRY_PATH) -> dict:
    registry = json.loads(path.read_text())
    if registry.get("schema") != "app-publish-toolchain-registry/v1":
        raise ValueError(f"unexpected toolchain registry schema in {path}")
    return registry


_TRAIN = re.compile(r"^(\d{2}[A-Z])(\d+)$")


def classify(registry: dict, product: str, build: str | None) -> dict:
    """Registry entry for a build, or an explicit unreviewed entry.

    Apple's releases page omits later point and security updates (for example
    macOS 26.7.3, 25G342, on GitHub's macos-26 image). A release build (no
    lowercase seed suffix) numbered above a GA build of the same train (``25G``)
    is such a post-GA update and is classed GA with that provenance stated.
    """
    entry = registry[product].get(build or "")
    if entry is not None:
        return entry
    match = _TRAIN.match(build or "")
    if match:
        train, number = match.group(1), int(match.group(2))
        earlier = [
            (int(m.group(2)), known)
            for known, value in registry[product].items()
            if value["class"] == GA and (m := _TRAIN.match(known)) and m.group(1) == train and int(m.group(2)) < number
        ]
        if earlier:
            base = registry[product][max(earlier)[1]]
            return {
                "class": GA,
                "version": "",
                "title": f"{product} build {build}: post-GA update of train {train} after {base['title']}",
                "url": base.get("url", ""),
            }
    return {"class": UNREVIEWED, "version": "", "title": f"{product} build {build!r} is not in Apple's releases"}

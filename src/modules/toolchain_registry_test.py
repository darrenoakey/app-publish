import json

import pytest

from modules import toolchain_registry as t


def article(article_id: str, title: str, date: str = "December 14, 2026") -> str:
    return (
        f'<article id="{article_id}" class="article thumbnail-layout">'
        f'<a class="article-title" href="/download/"><h2>{title}</h2></a>'
        f'<p class="lighter article-date">{date}</p></article>'
    )


PAGE = "".join(
    [
        article("20261214e", "macOS 27.3 (26C62)"),
        article("20261207e", "macOS 27.3 RC (26C60)", "December 7, 2026"),
        article("20261130d", "macOS 27.3 beta 3 (26C5056a)", "November 30, 2026"),
        article("20261214h", "Xcode 27.3 (27C47)"),
        article("20261207h", "Xcode 27.3 RC (27C47)", "December 7, 2026"),
        article("20261029a", "Xcode 27.2 (27B52)", "October 29, 2026"),
        article("20260801a", "macOS 26.6.2 (25G83)", "August 1, 2026"),
        article("20261214f", "iPadOS 27.3 (24C69)"),
        article("20261214g", "macOS 27.4 beta 1 v2 (26D5036l)"),
    ]
)


def registry() -> dict:
    return t.build_registry(PAGE, "2026-12-30T00:00:00+00:00", "abc")


def test_parse_releases_reads_only_macos_and_xcode():
    releases = t.parse_releases(PAGE)
    assert {r.product for r in releases} == {"macOS", "Xcode"}
    rc = next(r for r in releases if r.build == "26C60")
    assert rc.release_class == t.RC and rc.version == "27.3"
    assert rc.url == "https://developer.apple.com/news/releases/release-20261207e/"
    assert next(r for r in releases if r.build == "26D5036l").release_class == t.BETA


def test_ga_wins_over_rc_for_the_same_build():
    entry = registry()["Xcode"]["27C47"]
    assert entry["class"] == t.GA and entry["title"] == "Xcode 27.3 (27C47)"


def test_classify_known_unknown_and_post_ga_update():
    reg = registry()
    assert t.classify(reg, "macOS", "26C60")["class"] == t.RC
    assert t.classify(reg, "macOS", "26C5056a")["class"] == t.BETA
    update = t.classify(reg, "macOS", "25G342")
    assert update["class"] == t.GA and "post-GA update of train 25G" in update["title"]
    assert t.classify(reg, "macOS", "26C59")["class"] == t.UNREVIEWED
    assert t.classify(reg, "macOS", "24G716")["class"] == t.UNREVIEWED
    assert t.classify(reg, "macOS", None)["class"] == t.UNREVIEWED


def test_empty_page_is_refused():
    with pytest.raises(ValueError):
        t.build_registry("<html></html>", "now", "x")


def test_refresh_and_load_round_trip(tmp_path):
    path = tmp_path / "registry.json"
    written = t.refresh(PAGE, path)
    assert t.load(path) == written
    assert written["source_sha256"] and written["macOS"]["26C62"]["class"] == t.GA


def test_load_rejects_wrong_schema(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"schema": "other"}))
    with pytest.raises(ValueError):
        t.load(path)


def test_committed_registry_is_current_schema():
    reg = t.load()
    assert reg["macOS"] and reg["Xcode"]

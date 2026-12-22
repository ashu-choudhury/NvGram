"""The version is written in four places and they must agree.

This test imports nothing that needs wx, so CI can run it. The check that used
to live in test_integrated.py needed a toolkit, CI never ran it, and uv.lock
drifted for three releases without anyone noticing.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _init_version() -> str:
    text = (ROOT / "src" / "nvgram" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    assert match, "no __version__ in src/nvgram/__init__.py"
    return match.group(1)


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "no version in pyproject.toml"
    return match.group(1)


def _lock_version() -> str:
    text = (ROOT / "uv.lock").read_text(encoding="utf-8")
    match = re.search(r'\[\[package\]\]\s*\nname = "nvgram"\s*\nversion = "([^"]+)"', text)
    assert match, "uv.lock has no nvgram package entry"
    return match.group(1)


def _metainfo_newest_version() -> str:
    text = (ROOT / "packaging" / "flatpak" / "in.ashuchoudhury.nvgram.metainfo.xml").read_text(
        encoding="utf-8"
    )
    match = re.search(r'<release\s+version="([^"]+)"', text)
    assert match, "the metainfo has no release entry"
    return match.group(1)


def test_the_version_is_a_plain_semver() -> None:
    assert _SEMVER.match(_init_version()), _init_version()


def test_the_version_agrees_in_all_four_places() -> None:
    found = {
        "src/nvgram/__init__.py": _init_version(),
        "pyproject.toml": _pyproject_version(),
        "uv.lock": _lock_version(),
        "metainfo.xml (newest release)": _metainfo_newest_version(),
    }
    assert len(set(found.values())) == 1, f"the version disagrees: {found}"


def test_the_metainfo_newest_release_is_dated() -> None:
    text = (ROOT / "packaging" / "flatpak" / "in.ashuchoudhury.nvgram.metainfo.xml").read_text(
        encoding="utf-8"
    )
    match = re.search(r'<release\s+version="[^"]+"\s+date="(\d{4}-\d{2}-\d{2})"', text)
    assert match, "the newest metainfo release has no date"


def test_the_changelog_has_a_section_for_this_version() -> None:
    """The Flatpak release workflow reads the release body from this heading.

    It looks for a line starting "## [<version>]" and takes everything up to the
    next "## [" as the body. If the heading is missing or written differently the
    workflow silently falls back to a one-line body pointing at the changelog, so
    the mistake would only show up on a published release. Catch it here, at the
    moment the version is bumped.
    """
    version = _init_version()
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = re.findall(r"^## \[([^\]]*)\]", text, re.MULTILINE)
    assert re.search(rf"^## \[{re.escape(version)}\]", text, re.MULTILINE), (
        f"CHANGELOG.md has no '## [{version}]' heading; headings found: {headings}"
    )

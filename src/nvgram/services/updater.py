"""Opt-in Integrated releases. Only the launcher loads staged updates, after restart."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zipfile import ZipFile

from nvgram import __version__

REPO = "ashu-choudhury/NvGram"
PAGE = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
MAX_SIZE = 32 * 1024 * 1024
VERSION = r"(?:0|[1-9][0-9]{0,6})"
TAG = re.compile(rf"integrated-v({VERSION}\.{VERSION}\.{VERSION})")


@dataclass(frozen=True)
class Release:
    version: str
    digest: str
    notes: str

    @property
    def url(self) -> str:
        return f"{PAGE}/download/integrated-v{self.version}/nvgram-{self.version}-py3-none-any.whl"


def number(version: str):
    return tuple(map(int, version.split(".")))


def select_release(releases, current=__version__) -> Release | None:
    candidates = []
    for item in releases:
        match = TAG.fullmatch(item.get("tag_name", ""))
        if not match or item.get("draft") or item.get("prerelease"):
            continue
        version = match[1]
        if number(version) > number(current):
            candidates.append((number(version), version, item))
    if not candidates:
        return None
    _, version, item = max(candidates, key=lambda row: row[0])
    for asset in item.get("assets", []):
        digest = asset.get("digest") or ""
        if asset.get("name") == f"nvgram-{version}-py3-none-any.whl" and re.fullmatch(
            r"sha256:[0-9a-f]{64}", digest
        ):
            return Release(version, digest[7:], (item.get("body") or "")[:3000])
    raise ValueError(f"Integrated {version} has no verifiable wheel yet.")


def fetch(url, limit):
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("Update requires HTTPS.")
    with urlopen(
        Request(url, headers={"User-Agent": "NVGram-Integrated/" + __version__}), timeout=20
    ) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("Update requires HTTPS.")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Download exceeds the size limit.")
        return data


def check():
    return select_release(json.loads(fetch(API, 4 * 1024 * 1024)))


def stage(release: Release, root: Path) -> None:
    if not TAG.fullmatch("integrated-v" + release.version) or number(release.version) <= number(
        __version__
    ):
        raise ValueError("Invalid update version.")
    data = fetch(release.url, MAX_SIZE)
    if hashlib.sha256(data).hexdigest() != release.digest:
        raise ValueError("Update checksum mismatch.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    max_expanded = MAX_SIZE * 3
    with TemporaryDirectory(dir=root) as work:
        work = Path(work)
        wheel = work / "release.whl"
        wheel.write_bytes(data)
        package = work / "app"
        package.mkdir(parents=True, exist_ok=True)
        package_root = package.resolve()
        with ZipFile(wheel) as archive:
            if sum(m.file_size for m in archive.infolist()) > max_expanded:
                raise ValueError("Update expands beyond the size limit.")
            written_total = 0
            for member in archive.infolist():
                normalized = member.filename.replace("\\", "/")
                path = Path(normalized)
                if path.is_absolute() or ".." in path.parts or (len(path.parts) > 0 and ":" in path.parts[0]):
                    raise ValueError("Unsafe archive path.")
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError("Archive symlinks are not allowed.")
                if not normalized.startswith("nvgram/") or member.is_dir():
                    continue
                destination = (package_root / path).resolve()
                if package_root not in destination.parents:
                    raise ValueError("Unsafe archive path.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, destination.open("xb") as out:
                    while True:
                        chunk = source.read(65536)
                        if not chunk:
                            break
                        written_total += len(chunk)
                        if written_total > max_expanded:
                            raise ValueError("Update expands beyond the size limit.")
                        out.write(chunk)
        init = package / "nvgram/__init__.py"
        if (
            f'__version__ = "{release.version}"' not in init.read_text()
            or not (package / "nvgram/app.py").is_file()
        ):
            raise ValueError("Unexpected application package.")
        # Never overwrite a running package or touch the user's Telegram data.
        target = root / (release.version + "-" + work.name)
        package.rename(target)
        pointer = work / "current"
        pointer.symlink_to(target.name, target_is_directory=True)
        pointer.replace(root / "current")


def is_flatpak() -> bool:
    return Path("/.flatpak-info").is_file() or bool(os.environ.get("FLATPAK_ID"))


def update_directory():
    if is_flatpak():
        return None
    launcher = os.environ.get("NVGRAM_LINUX_LAUNCHER")
    return Path(launcher).parent / ".venv-linux/updates" if launcher else None

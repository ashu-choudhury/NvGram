# Releasing & Updating NVGram

This guide documents how to cut a new release of NVGram and how Flatpak, GitHub Releases, GitHub Pages, and FlatPark are automatically updated.

## 1. Version files to update

Bump the version number (e.g., `2.1.1`) in all five places enforced by `tests/test_version_consistency.py`:

1. `pyproject.toml` — `version = "X.Y.Z"`
2. `src/nvgram/__init__.py` — `__version__ = "X.Y.Z"`
3. `uv.lock` — the `nvgram` package entry version (e.g., via `uv lock`)
4. `packaging/flatpak/in.ashuchoudhury.nvgram.metainfo.xml` — add a new `<release version="X.Y.Z" date="YYYY-MM-DD">` entry at the top of `<releases>`
5. `CHANGELOG.md` — add a `## [X.Y.Z] - YYYY-MM-DD` section (the release workflow uses it as the GitHub Release body)

*(Only when changing Python dependencies or the GNOME SDK runtime version, also regenerate `packaging/flatpak/python3-deps.json` and update `runtime-version` in `packaging/flatpak/in.ashuchoudhury.nvgram.yml`.)*

## 2. Commit, tag, and push

```bash
git add pyproject.toml src/nvgram/__init__.py uv.lock CHANGELOG.md packaging/flatpak/in.ashuchoudhury.nvgram.metainfo.xml
git commit -m "Release vX.Y.Z"
git tag vX.Y.Z
git push origin master --tags
```

## 3. What happens automatically on GitHub Actions

Pushing any `v*` tag triggers [`.github/workflows/flatpak-release.yml`](.github/workflows/flatpak-release.yml), which runs three jobs:

1. **`build-flatpak` (`x86_64` and `aarch64`)**
   - Restores the GNOME 51 `.flatpak-builder/cache` (including `wxpython`, `portaudio`, `speexdsp`, and `python3-deps`).
   - Builds the Flatpak repository, exports `.flatpak` bundles and Linux `.tar.gz` tarballs, and uploads them to the **GitHub Release** for the tag.
2. **`publish-pages`**
   - Merges both architecture OSTree repos, signs them with `FLATPAK_GPG_PRIVATE_KEY` / `FLATPAK_GPG_PASSPHRASE`, and publishes the updated Flatpak repository to GitHub Pages.
3. **`notify-flatpark`**
   - Runs `flatpark/publish-action@v1` for `in.ashuchoudhury.nvgram` to trigger an automatic FlatPark update.

## 4. Required repository secrets

For the full release pipeline to succeed:

- `FLATPAK_GPG_PRIVATE_KEY` — GPG private key used to sign the OSTree Flatpak repository.
- `FLATPAK_GPG_PASSPHRASE` — Passphrase for that GPG key (if set).

## 5. Local development builds (`master` branch)

To test local changes without pushing or triggering CI:

```bash
./install-flatpak
flatpak run --branch=master in.ashuchoudhury.nvgram
```

This installs onto the `master` Flatpak branch and leaves the official `stable` release untouched.

"""Tests for local preference loading.

The defect these guard: an unreadable preferences.json silently reset every local
preference and the next save overwrote it, so starred messages, reminders,
templates and favourites were gone with no copy anywhere.
"""

from __future__ import annotations

import json
from pathlib import Path

from nvgram.services.settings_service import AppPreferences, SettingsService


def _service(tmp_path: Path) -> SettingsService:
    return SettingsService(gateway=None, data_dir=tmp_path)  # type: ignore[arg-type]


def test_valid_preferences_load_without_a_backup(tmp_path: Path) -> None:
    (tmp_path / "preferences.json").write_text(
        json.dumps({"zoom": 2, "starred": {"1": [[10, 20]]}}), encoding="utf-8"
    )
    service = _service(tmp_path)
    assert service.prefs.zoom == 2
    assert service.prefs.starred == {"1": [(10, 20)]}
    assert not list(tmp_path.glob("preferences.json.unreadable-*"))


def test_unreadable_preferences_are_kept_instead_of_being_overwritten(tmp_path: Path) -> None:
    original = '{"zoom": 2, "starred": {"1": [[10, 20]]}'  # truncated JSON
    (tmp_path / "preferences.json").write_text(original, encoding="utf-8")

    service = _service(tmp_path)
    assert service.prefs == AppPreferences()

    backups = list(tmp_path.glob("preferences.json.unreadable-*"))
    assert len(backups) == 1, "the unreadable preferences were not preserved"
    assert backups[0].read_text(encoding="utf-8") == original
    assert not (tmp_path / "preferences.json").exists(), "the bad file should be out of the way"

    # A save now writes a clean file and leaves the backup alone.
    service.save_prefs()
    assert json.loads((tmp_path / "preferences.json").read_text(encoding="utf-8"))["zoom"] == 0
    assert backups[0].read_text(encoding="utf-8") == original

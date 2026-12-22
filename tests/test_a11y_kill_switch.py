"""The ATK list patch can be switched off for attribution."""

from __future__ import annotations

import importlib
import os
import sys


def test_the_env_var_disables_the_patch(monkeypatch) -> None:
    monkeypatch.setenv("NVGRAM_NO_GTK_LIST_A11Y", "1")
    module = _reload()
    assert module._A11Y_DISABLED is True
    # Even a direct call must do nothing, not just the global install.
    assert module.apply_gtk_list_a11y(object()) is False
    monkeypatch.delenv("NVGRAM_NO_GTK_LIST_A11Y")


def test_the_patch_is_on_by_default(monkeypatch) -> None:
    monkeypatch.delenv("NVGRAM_NO_GTK_LIST_A11Y", raising=False)
    module = _reload()
    assert module._A11Y_DISABLED is False


def _reload():
    import nvgram.a11y.gtk_list as gtk_list

    return importlib.reload(gtk_list)

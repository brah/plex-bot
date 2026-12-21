"""Isolate tests from any local config.json, map.json or top_roles.json in the repo checkout."""

import pytest

from plexbot import utilities
from plexbot.utilities import UserMappings


@pytest.fixture(autouse=True)
def _isolate_local_state_files(tmp_path, monkeypatch):
    monkeypatch.setattr(UserMappings, "_mapping_file", str(tmp_path / "map.json"))
    monkeypatch.setattr(UserMappings, "_mappings", None)
    monkeypatch.setattr(UserMappings, "_by_plex", None)
    monkeypatch.setattr(UserMappings, "_by_discord", None)
    monkeypatch.setattr(UserMappings, "_ignored", None)
    monkeypatch.setattr(UserMappings, "_unreadable", False)
    monkeypatch.setattr(UserMappings, "_unreadable_version", None)
    monkeypatch.setattr(utilities, "_TOP_ROLES_FILE", str(tmp_path / "top_roles.json"))
    monkeypatch.setattr(utilities, "_top_roles_cache", None)

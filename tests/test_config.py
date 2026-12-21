import json

import pytest

from plexbot.config import Config, HexColour, parse_env_value, setup_default_config


def fresh_config(monkeypatch):
    """A Config with every real setting registered, so env names match the bot's."""
    from plexbot import config as config_module

    fresh = Config()
    monkeypatch.setattr(config_module, "config", fresh)
    setup_default_config()
    return fresh


@pytest.mark.parametrize(
    "raw, default, expected",
    [
        ("yes", False, True),
        ("0", True, False),
        ("3600", 0, 3600),
        ("#E5A00D", HexColour(0), 0xE5A00D),
        ("0xE5A00D", HexColour(0), 0xE5A00D),
        ("15040013", HexColour(0), 15040013),
        ("2.5", 1.0, 2.5),
        ("123, 456,", [], ["123", "456"]),
        ("host:8181", "", "host:8181"),
    ],
)
def test_parse_env_value(raw, default, expected):
    assert parse_env_value(raw, default) == expected


@pytest.mark.parametrize(
    "raw, default",
    [
        ("maybe", False),
        ("abc", 0),
        ("#E5A00D", 0),  # plain integer settings reject hex syntax
        ("#FFFFFFFF", HexColour(0)),  # 24-bit RGB ceiling enforced
        ("-1", HexColour(0)),
    ],
)
def test_parse_env_value_rejects_bad_values(raw, default):
    with pytest.raises(ValueError):
        parse_env_value(raw, default)


def test_environment_alone_is_enough(monkeypatch, tmp_path):
    cfg = fresh_config(monkeypatch)
    env = {
        "PLEXBOT_CORE_TOKEN": "t",
        "PLEXBOT_TAUTULLI_IP": "tautulli:8181",
        "PLEXBOT_TAUTULLI_APIKEY": "k",
        "PLEXBOT_TAUTULLI_USE_HTTPS": "false",
        "PLEXBOT_DISCORD_ADMIN_IDS": "1,2",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert cfg.initialize(str(tmp_path / "missing.json"))
    assert cfg.get("tautulli", "ip") == "tautulli:8181"
    assert cfg.get("tautulli", "use_https") is False
    assert cfg.get("discord", "admin_ids") == ["1", "2"]
    assert cfg.get("qbittorrent", "ip") == ""


def test_text_in_the_file_is_read_as_the_settings_type(monkeypatch, tmp_path, caplog):
    cfg = fresh_config(monkeypatch)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "core": {"token": "t"},
                "tautulli": {"ip": "h:8181", "apikey": "k", "use_https": "false"},
                "cache": {"update_interval": "3600"},
                "discord": {"top_role_id": "", "admin_ids": "1, 2"},
                "charts": {"dpi": "lots"},
                "ui": {"plex_embed_color": "#FFFFFFFF"},
            }
        ),
        encoding="utf-8",
    )
    assert cfg.initialize(str(path))
    assert cfg.get("tautulli", "use_https") is False
    assert cfg.get("cache", "update_interval") == 3600
    assert cfg.get("discord", "top_role_id") == 0
    assert cfg.get("discord", "admin_ids") == ["1", "2"]
    assert cfg.get("charts", "dpi") == 200 and "charts.dpi" in caplog.text
    assert cfg.get("ui", "plex_embed_color") == 0xE5A00D and "ui.plex_embed_color" in caplog.text


def test_environment_overrides_file_and_empty_means_unset(monkeypatch, tmp_path):
    cfg = fresh_config(monkeypatch)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"core": {"token": "file"}, "tautulli": {"ip": "file:8181", "apikey": "k"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("PLEXBOT_TAUTULLI_IP", "env:8181")
    monkeypatch.setenv("PLEXBOT_CORE_TOKEN", "")
    assert cfg.initialize(str(path))
    assert cfg.get("tautulli", "ip") == "env:8181"
    assert cfg.get("core", "token") == "file"


def test_missing_required_names_the_variable(monkeypatch, tmp_path, caplog):
    cfg = fresh_config(monkeypatch)
    monkeypatch.setenv("PLEXBOT_TAUTULI_IP", "typo")
    assert not cfg.initialize(str(tmp_path / "missing.json"))
    assert "PLEXBOT_CORE_TOKEN" in caplog.text
    assert "Unknown setting PLEXBOT_TAUTULI_IP" in caplog.text


def test_a_section_that_isnt_an_object_is_named(monkeypatch, tmp_path, caplog):
    cfg = fresh_config(monkeypatch)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "core": {"token": "t"},
                "tautulli": {"ip": "h:8181", "apikey": "k"},
                "sonarr": None,
            }
        ),
        encoding="utf-8",
    )
    assert not cfg.initialize(str(path))
    assert "'sonarr' isn't" in caplog.text
    assert cfg.get("sonarr", "url") == ""


def test_blank_required_value_in_the_file_is_missing(monkeypatch, tmp_path, caplog):
    cfg = fresh_config(monkeypatch)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"core": {"token": "t"}, "tautulli": {"ip": "h:8181", "apikey": " "}}),
        encoding="utf-8",
    )
    assert not cfg.initialize(str(path))
    assert "tautulli.apikey (PLEXBOT_TAUTULLI_APIKEY)" in caplog.text

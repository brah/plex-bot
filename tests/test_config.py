import json
from types import SimpleNamespace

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


def _with_discord(monkeypatch, tmp_path, **discord):
    """(config, config.json's path) for a working config.json with these discord settings."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "core": {"token": "t"},
                "tautulli": {"ip": "h:8181", "apikey": "k"},
                "discord": discord,
            }
        ),
        encoding="utf-8",
    )
    return fresh_config(monkeypatch), str(path)


@pytest.mark.parametrize(
    "server_id", ["your-discord-server-id", "12 34", "-5", "²", "0", 0, -5, 1.5, True, False, [123]]
)
def test_an_invalid_server_id_is_refused_by_name(monkeypatch, tmp_path, caplog, server_id):
    cfg, path = _with_discord(monkeypatch, tmp_path, server_id=server_id)
    assert not cfg.initialize(path)
    assert "discord.server_id (PLEXBOT_DISCORD_SERVER_ID)" in caplog.text
    assert repr(server_id) in caplog.text


def test_an_invalid_server_id_in_the_environment_is_refused(monkeypatch, tmp_path, caplog):
    cfg, path = _with_discord(monkeypatch, tmp_path, server_id="123456")
    monkeypatch.setenv("PLEXBOT_DISCORD_SERVER_ID", "your-discord-server-id")
    assert not cfg.initialize(path)
    assert "PLEXBOT_DISCORD_SERVER_ID" in caplog.text


@pytest.mark.parametrize(
    "discord, expected",
    [
        ({}, None),
        ({"server_id": ""}, None),
        ({"server_id": "  "}, None),
        ({"server_id": None}, None),
        ({"server_id": "123456"}, 123456),
        ({"server_id": " 123456 "}, 123456),
        ({"server_id": 123456}, 123456),
    ],
)
def test_a_blank_or_numeric_server_id_starts(monkeypatch, tmp_path, discord, expected):
    from plexbot.config import parse_server_id

    cfg, path = _with_discord(monkeypatch, tmp_path, **discord)
    assert cfg.initialize(path)
    assert parse_server_id(cfg.get("discord", "server_id")) == expected


@pytest.mark.parametrize("key", ["admin_ids", "stream_manager_ids"])
@pytest.mark.parametrize("ids", [42, "42", "7, 42", [42], ["42"]])
def test_ids_without_brackets_are_read_as_a_list(monkeypatch, tmp_path, key, ids):
    from plexbot import slash_commands

    cfg, path = _with_discord(monkeypatch, tmp_path, **{key: ids})
    monkeypatch.setattr(slash_commands, "config", cfg)
    assert cfg.initialize(path)
    member, stranger = SimpleNamespace(id=42), SimpleNamespace(id=4)
    assert slash_commands.listed(member, cfg.get("discord", key))
    assert not slash_commands.listed(stranger, cfg.get("discord", key))
    assert slash_commands.is_admin(member, None) is (key == "admin_ids")
    assert not slash_commands.is_admin(stranger, None)


@pytest.mark.parametrize("ids", [True, 4.2, {"id": 42}])
def test_ids_of_the_wrong_type_are_ignored_by_name(monkeypatch, tmp_path, caplog, ids):
    cfg, path = _with_discord(monkeypatch, tmp_path, admin_ids=ids)
    assert cfg.initialize(path)
    assert cfg.get("discord", "admin_ids") == []
    assert "discord.admin_ids" in caplog.text


@pytest.mark.parametrize(
    "ids, expected",
    [(42, True), ("42", True), ((7, "42"), True), ({7, 42}, True), (True, False), (None, False)],
)
def test_listed_takes_a_single_id_or_any_collection(ids, expected):
    from plexbot.slash_commands import listed

    # User 1 would match True, and user 4 a digit of "42".
    assert listed(SimpleNamespace(id=42), ids) is expected
    assert not listed(SimpleNamespace(id=1), ids)
    assert not listed(SimpleNamespace(id=4), ids)

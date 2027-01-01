"""config.json and PLEXBOT_* environment variables, read once at startup, with a default for every
setting."""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("plexbot.config")


class HexColour(int):
    """An integer setting that also accepts 24-bit RGB hex strings ("#E5A00D", "0xE5A00D")."""


def parse_colour(value: Any) -> Optional[int]:
    """Parse an int or hex string as a 24-bit RGB colour (0..0xFFFFFF); None when invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            if raw.startswith("#") or raw.lower().startswith("0x"):
                value = int(raw.lstrip("#"), 16)
            else:
                value = int(raw)
        except ValueError:
            return None
    if isinstance(value, int) and 0 <= value <= 0xFFFFFF:
        return int(value)
    return None


def parse_server_id(value: Any) -> Optional[int]:
    """discord.server_id as a number; None when blank. Raises ValueError, naming the setting."""
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and int(text)):
        raise ValueError(
            f"discord.server_id ({env_name('discord', 'server_id')}) must be your Discord server's "
            f"numeric ID, or blank to register commands globally, but it's {value!r}"
        )
    return int(text)


class ConfigSection:
    """A section of configuration values: key -> (default, description, required)."""

    def __init__(self, name: str, description: str):
        self.name = name
        self.description = description
        self._values: Dict[str, Tuple[Any, str, bool]] = {}

    def add(self, key: str, default: Any, description: str, required: bool = False) -> None:
        self._values[key] = (default, description, required)

    def get_required_keys(self) -> List[str]:
        return [key for key, (_default, _description, required) in self._values.items() if required]


class Config:
    """Centralized configuration manager for PlexBot."""

    def __init__(self):
        self._sections: Dict[str, ConfigSection] = {}
        self._user_config: Dict[str, Dict[str, Any]] = {}
        self._initialized = False

    def add_section(self, name: str, description: str) -> ConfigSection:
        section = ConfigSection(name, description)
        self._sections[name] = section
        return section

    def initialize(self, config_file: str = "config.json") -> bool:
        """Load the user configuration and check the required values are there.

        Returns True if initialization was successful, False otherwise.
        """
        if self._initialized:
            return True

        config_path = Path(config_file)
        if config_path.exists():
            # Checked before it's kept: the log filter reads secrets from it on every line.
            try:
                with open(config_path, encoding="utf-8") as f:
                    loaded = json.load(f)
                not_sections = [
                    repr(name) for name, values in loaded.items() if not isinstance(values, dict)
                ]
                if not_sections:
                    bad = ", ".join(not_sections)
                    raise ValueError(f"each section must be {{...}}, but {bad} isn't")
            except Exception as e:
                logger.error(f"Failed to load configuration from {config_file}: {e}")
                return False
            self._user_config = loaded
            logger.info(f"Configuration loaded from {config_file}")
        else:
            logger.info(f"No {config_file}; using environment variables and defaults")

        self._type_file_values(config_file)
        self._apply_environment(os.environ)

        missing_required = [
            f"{section_name}.{key} ({env_name(section_name, key)})"
            for section_name, section in self._sections.items()
            for key in section.get_required_keys()
            # Blank text counts as missing.
            if not str(self._user_config.get(section_name, {}).get(key, "")).strip()
        ]
        if missing_required:
            logger.error(f"Missing required configuration: {', '.join(missing_required)}")
            return False

        try:
            parse_server_id(self.get("discord", "server_id"))
        except ValueError as error:
            logger.error(error)
            return False

        self._initialized = True
        return True

    def _type_file_values(self, config_file: str) -> None:
        """Text in config.json for a non-text setting ("false", "3600") is parsed like env vars."""
        for section_name, section in self._sections.items():
            values = self._user_config.get(section_name)
            if not isinstance(values, dict):
                continue
            for key, (default, _description, _required) in section._values.items():
                raw = values.get(key)
                if isinstance(default, HexColour) and not isinstance(raw, str) and raw is not None:
                    if parse_colour(raw) is None:
                        del values[key]
                        logger.error(
                            f"Ignoring {section_name}.{key} in {config_file}: "
                            f"{raw!r} isn't a valid 24-bit colour"
                        )
                    continue
                if isinstance(default, list) and isinstance(raw, (int, float, dict)):
                    if type(raw) is int:  # not a bool
                        values[key] = [raw]
                    else:
                        del values[key]
                        logger.error(
                            f"Ignoring {section_name}.{key} in {config_file}: {raw!r} isn't a valid list"
                        )
                    continue
                if not isinstance(raw, str) or isinstance(default, str):
                    continue
                del values[key]  # blank or unreadable text counts as unset, as in the environment
                if raw.strip():
                    try:
                        values[key] = parse_env_value(raw.strip(), default)
                    except ValueError:
                        kind = "24-bit colour" if isinstance(default, HexColour) else type(default).__name__
                        logger.error(
                            f"Ignoring {section_name}.{key} in {config_file}: {raw!r} isn't a valid {kind}"
                        )

    def _apply_environment(self, environ) -> None:
        """PLEXBOT_<SECTION>_<KEY> variables override config.json. Empty ones count as unset."""
        known = set()
        used = []
        for section_name, section in self._sections.items():
            for key, (default, _description, _required) in section._values.items():
                name = env_name(section_name, key)
                known.add(name)
                raw = environ.get(name, "").strip()
                if not raw:
                    continue
                try:
                    value = parse_env_value(raw, default)
                except ValueError:
                    kind = "24-bit colour" if isinstance(default, HexColour) else type(default).__name__
                    logger.error(f"Ignoring {name}: {raw!r} isn't a valid {kind}")
                    continue
                self._user_config.setdefault(section_name, {})[key] = value
                used.append(name)
        if used:
            # Names only: values hold secrets.
            logger.info(f"Settings from the environment: {', '.join(used)}")
        unknown = sorted(
            n for n in environ if n.upper().startswith("PLEXBOT_") and n.upper() not in known
        )
        for name in unknown:
            logger.warning(f"Unknown setting {name} ignored; check the spelling")

    def get(self, section: str, key: str) -> Any:
        """The user's value, else the registered default. Unregistered settings raise KeyError."""
        default = self._sections[section]._values[key][0]
        return self._user_config.get(section, {}).get(key, default)


def env_name(section: str, key: str) -> str:
    return f"PLEXBOT_{section}_{key}".upper()


def parse_env_value(raw: str, default: Any) -> Any:
    """Read an environment string as the type of the setting's default. Raises ValueError."""
    if isinstance(default, bool):
        lowered = raw.lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise ValueError(raw)
    if isinstance(default, HexColour):
        colour = parse_colour(raw)
        if colour is None:
            raise ValueError(raw)
        return colour
    if isinstance(default, int):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, list):
        return [item.strip() for item in raw.split(",") if item.strip()]  # IDs; read as digit strings
    return raw


# Create a singleton instance
config = Config()


def setup_default_config():
    """Register every setting the bot reads, with its default."""
    core = config.add_section("core", "Core bot settings")
    core.add("token", "", "Discord bot token", required=True)
    core.add(
        "prefix", "plex ", "Prefix of the old text commands, so they can point at their slash command"
    )
    core.add(
        "legacy_text_commands",
        False,
        "Answer old prefix commands with their slash name; needs Discord's Message Content intent",
    )
    core.add("log_level", "INFO", "Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)")

    tautulli = config.add_section("tautulli", "Tautulli API settings")
    tautulli.add("ip", "localhost:8181", "Tautulli server IP and port", required=True)
    tautulli.add("apikey", "", "Tautulli API key", required=True)
    tautulli.add("use_https", False, "Use HTTPS for Tautulli API connections")

    discord = config.add_section("discord", "Discord server settings")
    discord.add("server_id", "", "Discord server ID")
    discord.add(
        "admin_ids",
        [],
        "Discord user or role IDs allowed to use /plexadmin and stop streams, from any server",
    )
    discord.add("top_role_id", 0, "Role ID for top Plex user")
    discord.add("second_role_id", 0, "Role ID for second Plex user")
    discord.add("third_role_id", 0, "Role ID for third Plex user")
    discord.add(
        "top_role_days",
        7,
        "Days of watch time that decide the top-watcher roles, and /plex top's default",
    )
    discord.add(
        "stream_manager_ids",
        [],
        "Discord user or role IDs allowed to stop streams via /plex watchers (bot admins always can)",
    )
    discord.add(
        "show_recent_viewers",
        False,
        "When nobody's watching, list the last viewers and what they watched on /plex watchers (public)",
    )

    qbit = config.add_section("qbittorrent", "qBittorrent settings")
    qbit.add("ip", "", "qBittorrent WebUI IP")
    qbit.add("port", "8080", "qBittorrent WebUI port")
    qbit.add(
        "username", "", "qBittorrent WebUI username; blank when qBittorrent asks for no login"
    )
    qbit.add("password", "", "qBittorrent WebUI password")

    tmdb = config.add_section("tmdb", "TMDB API settings")
    tmdb.add("apikey", "", "TMDB API key")

    sonarr = config.add_section("sonarr", "Sonarr settings, for /plex upcoming")
    sonarr.add("url", "", 'Sonarr\'s address, like "http://192.168.1.10:8989"')
    sonarr.add("apikey", "", "Sonarr API key (Settings > General)")

    radarr = config.add_section("radarr", "Radarr settings, for /plex upcoming")
    radarr.add("url", "", 'Radarr\'s address, like "http://192.168.1.10:7878"')
    radarr.add("apikey", "", "Radarr API key (Settings > General)")

    ui = config.add_section("ui", "User interface settings")
    ui.add(
        "plex_embed_color",
        HexColour(0xE5A00D),
        'Embed color: a number (15040013) or hex text ("#E5A00D")',
    )

    cache = config.add_section("cache", "Cache settings")
    cache.add("update_interval", 3600, "Cache update interval in seconds (default 1 hour)")
    cache.add("media_cache_path", "cache/media_cache.json", "Path to media cache file")

    defaults = config.add_section("defaults", "Default values for commands")
    defaults.add("recent_count", 10, "Default number of recent items to show")
    defaults.add("time_range", 30, "Default time range in days")

    charts = config.add_section("charts", "Chart and visualization settings")
    charts.add("width", 7, "Chart width in inches")
    charts.add("height", 3.5, "Chart height in inches")
    charts.add("dpi", 200, "Chart DPI")

    commands = config.add_section("commands", "Command-specific settings")
    commands.add("recommendation_timeout", 180, "Timeout in seconds for recommendation buttons")


setup_default_config()

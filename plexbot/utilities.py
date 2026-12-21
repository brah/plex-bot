"""Plex user to Discord member links (map.json), top-watcher roles (top_roles.json), viewer names and
avatars, and log redaction."""

import json
import logging
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from nextcord.utils import escape_markdown

from plexbot.config import config
from plexbot.ui.format import format_duration, to_int

__all__ = [
    "FINISHED_MOVIE_SECONDS",
    "ITEM_KEYS",
    "LinkResult",
    "MappingsUnavailable",
    "RedactSecrets",
    "UserMappings",
    "config_secrets",
    "favourite_genres",
    "format_duration",
    "history_work_key",
    "history_work_title",
    "ignored_usernames",
    "library_totals",
    "mapped_discord_user",
    "normalise_mappings",
    "play_seconds",
    "plex_username",
    "redact",
    "save_top_role_ids",
    "top_role_ids",
    "viewer_avatar",
    "viewer_mention",
    "viewer_name",
    "watched_keys",
    "write_safely",
]

logger = logging.getLogger("plexbot.utilities")


# --- secrets in logs -----------------------------------------------------------
# aiohttp errors include the full request URL, and Tautulli/TMDB keys travel as query parameters.
_SECRET_PARAM = re.compile(r"((?:apikey|api_key|token|password)=)[^&\s'\"]+", re.IGNORECASE)
_REDACTED = "[REDACTED]"


def redact(text: str, secrets) -> str:
    """Replace configured secret values and secret-looking URL parameters."""
    values = {str(s) for s in secrets if s not in (None, "")}
    # Longest first, so a secret containing another is replaced whole.
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, _REDACTED)
    return _SECRET_PARAM.sub(rf"\g<1>{_REDACTED}", text)


def config_secrets() -> list:
    return [
        config.get("core", "token"),
        config.get("tautulli", "apikey"),
        config.get("tmdb", "apikey"),
        config.get("sonarr", "apikey"),
        config.get("radarr", "apikey"),
        config.get("qbittorrent", "password"),
    ]


class RedactSecrets(logging.Filter):
    """Scrubs secrets from every record before a handler writes it (console, plexbot.log, journald)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "_plexbot_redacted", False):
            return True
        secrets = config_secrets()
        record.msg, record.args = redact(record.getMessage(), secrets), None
        if record.exc_info or record.exc_text:
            # Formatters reuse exc_text, so the traceback is redacted once for every handler.
            text = record.exc_text or logging.Formatter().formatException(record.exc_info)
            record.exc_text = redact(text, secrets)
        record._plexbot_redacted = True
        return True


def write_safely(path: Path, text: str) -> None:
    """Write a temporary file and swap it in, so a crash can't leave half a file. Raises OSError.

    A Docker single-file bind mount can't be swapped, so then it writes in place after a .bak copy.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    try:
        os.replace(temporary, path)
    except OSError:
        if path.exists():
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
        path.write_text(text, encoding="utf-8")
        temporary.unlink(missing_ok=True)


_write_safely = write_safely


class MappingsUnavailable(Exception):
    """map.json exists but couldn't be read, so saving over it would lose every mapping."""


def normalise_mappings(entries) -> List[Dict[str, Any]]:
    """One entry per Plex username, Discord ids as strings, ignore as a bool.

    Old versions could write two entries for one Plex user (an ignore-only entry, then a
    link), and lookups found only the first; merging heals that. Entries that neither link
    nor ignore anyone are dropped, and unknown keys are kept.
    """
    merged: Dict[str, Dict[str, Any]] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        plex = str(entry.get("plex_username") or "").strip()
        if not plex:
            continue
        target = merged.setdefault(plex, {"plex_username": plex, "discord_id": "", "ignore": False})
        discord_id = str(entry.get("discord_id") or "").strip()
        if discord_id and not target["discord_id"]:
            target["discord_id"] = discord_id
        target["ignore"] = target["ignore"] or bool(entry.get("ignore", False))
        for key, value in entry.items():
            target.setdefault(key, value)
    return [m for m in merged.values() if m["discord_id"] or m["ignore"]]


@dataclass
class LinkResult:
    plex_username: str
    discord_id: str
    replaced_discord_id: Optional[str] = None  # who that Plex user was linked to before
    moved_from_plex: Optional[str] = None  # the Plex user that Discord account was linked to before


class UserMappings:
    """Plex user <-> Discord member links and ignored Plex users, stored in map.json.

    Each Plex user links to at most one Discord member and each member to at most one Plex user.
    """

    _mappings: Optional[List[Dict[str, Any]]] = None
    _by_plex: Optional[Dict[str, Dict[str, Any]]] = None
    _by_discord: Optional[Dict[str, Dict[str, Any]]] = None
    _ignored: Optional[FrozenSet[str]] = None
    _mapping_file = "map.json"
    _unreadable = False  # the file exists but couldn't be read; saving is refused
    _unreadable_version = None  # the file's modified time when it couldn't be read

    @classmethod
    def _path(cls) -> Path:
        return Path(cls._mapping_file)

    @classmethod
    def _version(cls):
        try:
            return cls._path().stat().st_mtime_ns
        except OSError:
            return None

    @classmethod
    def _set_mappings(cls, entries: List[Dict[str, Any]]) -> None:
        cls._mappings = entries
        cls._by_plex = {m["plex_username"]: m for m in entries}
        cls._by_discord = {str(m["discord_id"]): m for m in entries if m.get("discord_id")}
        cls._ignored = frozenset(m["plex_username"] for m in entries if m.get("ignore", False))

    @classmethod
    def load_user_mappings(cls) -> List[Dict[str, Any]]:
        """The mappings (read once, kept in memory). An unreadable file is retried once it changes."""
        if cls._mappings is None or (cls._unreadable and cls._version() != cls._unreadable_version):
            cls._unreadable = False
            try:
                raw = json.loads(cls._path().read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    raise ValueError("expected a JSON list")
                cls._set_mappings(normalise_mappings(raw))
                logger.info("User mappings loaded successfully.")
            except FileNotFoundError:
                cls._set_mappings([])
            except (OSError, ValueError) as err:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
                logger.error(
                    f"Couldn't read {cls._mapping_file}; links and ignores are off until fixed: {err}"
                )
                cls._unreadable = True
                cls._unreadable_version = cls._version()
                cls._set_mappings([])
        return cls._mappings

    @classmethod
    def is_unreadable(cls) -> bool:
        cls.load_user_mappings()
        return cls._unreadable

    @classmethod
    def save_user_mappings(cls, data: List[Dict[str, Any]]) -> None:
        """Write the mappings. Raises MappingsUnavailable or OSError; never wipes an unreadable file."""
        if cls.is_unreadable():
            raise MappingsUnavailable(f"{cls._mapping_file} couldn't be read")
        data = normalise_mappings(data)
        write_safely(cls._path(), json.dumps(data, indent=4))
        cls._set_mappings(data)
        logger.info("User mappings saved.")

    @classmethod
    def get_mapping_by_discord_id(cls, discord_id: str) -> Optional[Dict[str, Any]]:
        """Get the mapping for a given Discord ID."""
        mappings = cls.load_user_mappings()
        key = str(discord_id)
        if mappings is cls._mappings and cls._by_discord is not None:
            return cls._by_discord.get(key)
        return next((m for m in mappings if str(m.get("discord_id")) == key), None)

    @classmethod
    def get_mapping_by_plex_username(cls, plex_username: str) -> Optional[Dict[str, Any]]:
        """Get the mapping for a given Plex username."""
        mappings = cls.load_user_mappings()
        if mappings is cls._mappings and cls._by_plex is not None:
            return cls._by_plex.get(plex_username)
        return next((m for m in mappings if m.get("plex_username") == plex_username), None)

    @classmethod
    def _copy(cls) -> List[Dict[str, Any]]:
        return [dict(m) for m in cls.load_user_mappings()]

    @staticmethod
    def _entry(data: list, plex_username: str) -> Dict[str, Any]:
        entry = next((m for m in data if m["plex_username"] == plex_username), None)
        if entry is None:
            entry = {"plex_username": plex_username, "discord_id": "", "ignore": False}
            data.append(entry)
        return entry

    @classmethod
    def link(cls, plex_username: str, discord_id) -> LinkResult:
        """Link a Plex user to a Discord member, replacing either side's previous link."""
        discord_id = str(discord_id)
        data = cls._copy()
        result = LinkResult(plex_username, discord_id)
        for entry in data:
            if entry["discord_id"] == discord_id and entry["plex_username"] != plex_username:
                result.moved_from_plex = entry["plex_username"]
                entry["discord_id"] = ""
        entry = cls._entry(data, plex_username)
        if entry["discord_id"] and entry["discord_id"] != discord_id:
            result.replaced_discord_id = entry["discord_id"]
        entry["discord_id"] = discord_id
        cls.save_user_mappings(data)
        return result

    @classmethod
    def unlink(cls, plex_username: str) -> Optional[str]:
        """Remove a Plex user's link; returns the Discord id it had, or None if it had none."""
        data = cls._copy()
        entry = next((m for m in data if m["plex_username"] == plex_username and m["discord_id"]), None)
        if entry is None:
            return None
        previous, entry["discord_id"] = entry["discord_id"], ""
        cls.save_user_mappings(data)
        return previous

    @classmethod
    def toggle_ignore(cls, plex_username: str) -> bool:
        """Flip whether a Plex user is ignored; returns the new state. Their link is kept."""
        data = cls._copy()
        entry = cls._entry(data, plex_username)
        entry["ignore"] = not entry["ignore"]
        cls.save_user_mappings(data)
        return entry["ignore"]


# --- top-watcher roles ------------------------------------------------------------

_TOP_ROLE_KEYS = ("top_role_id", "second_role_id", "third_role_id")
_TOP_ROLES_FILE = "top_roles.json"
_top_roles_cache: Optional[Tuple[Tuple[str, int, int], List[int]]] = None


def top_role_ids() -> List[int]:
    """First, second and third place's role IDs (0 for none): from top_roles.json, else config."""
    global _top_roles_cache
    path = Path(_TOP_ROLES_FILE)
    try:
        st = path.stat()
        stamp = (str(path), st.st_mtime_ns, st.st_size)
        if _top_roles_cache is not None and _top_roles_cache[0] == stamp:
            return list(_top_roles_cache[1])
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError("expected a JSON object")
        ids = [to_int(saved.get(key)) for key in _TOP_ROLE_KEYS]
        _top_roles_cache = (stamp, ids)
        return list(ids)
    except FileNotFoundError:
        _top_roles_cache = None
    except (OSError, ValueError) as err:
        _top_roles_cache = None
        logger.error(f"Couldn't read {_TOP_ROLES_FILE}; using the role IDs in config: {err}")
    return [to_int(config.get("discord", key)) for key in _TOP_ROLE_KEYS]


def save_top_role_ids(role_ids: List[int]) -> None:
    """Raises OSError."""
    global _top_roles_cache
    path = Path(_TOP_ROLES_FILE)
    payload = dict(zip(_TOP_ROLE_KEYS, role_ids, strict=True))
    write_safely(path, json.dumps(payload, indent=4))
    try:
        st = path.stat()
        _top_roles_cache = ((str(path), st.st_mtime_ns, st.st_size), [to_int(r) for r in role_ids])
    except OSError:
        _top_roles_cache = None


# --- Plex viewers as the Discord server knows them ---------------------------
# Tautulli names the Plex username "username" in sessions and user stats, but "user" in
# history and home-stats rows; these helpers accept either.


def plex_username(row: Dict[str, Any]) -> Optional[str]:
    return row.get("username") or row.get("user")


def play_seconds(row: Dict[str, Any]) -> int:
    """How long a play ran, pauses left out (Tautulli's play_duration, else duration)."""
    return to_int(row.get("play_duration")) or to_int(row.get("duration"))


def history_work_key(row: Dict[str, Any]) -> str:
    """Grouping key for a movie or an episode's show in watch history."""
    if row.get("media_type") == "episode":
        return str(row.get("grandparent_rating_key") or row.get("grandparent_title") or "")
    return str(row.get("rating_key") or row.get("title") or "")


def history_work_title(row: Dict[str, Any], *, with_year: bool = False) -> str:
    """Title of a movie or an episode's show in watch history."""
    if row.get("media_type") == "episode":
        return row.get("grandparent_title") or row.get("title") or "Unknown"
    title = row.get("title") or "Unknown"
    year = row.get("year") if with_year else None
    return f"{title} ({year})" if year else str(title)


# A movie play counts as watched again when Tautulli marks it watched and it ran this long (/plex hot,
# /plex wrapped). Tautulli marks a play watched by where it ended, so resuming the last minutes doesn't.
# shortcut: history rows have no runtime, so movies under 45 minutes never count; use the media cache's.
FINISHED_MOVIE_SECONDS = 45 * 60


ITEM_KEYS = ("rating_key", "parent_rating_key", "grandparent_rating_key")  # items a history row touches
_TOP_GENRES = 3


def watched_keys(history: list) -> set:
    """Every item a history touches: episodes bring their season and show along."""
    return {str(entry[key]) for entry in history for key in ITEM_KEYS if entry.get(key)}


def favourite_genres(history: list, item_for) -> List[str]:
    """The top genres (lower-case, most first), counted once per watched item, show or season.

    item_for(rating_key) returns the media cache item or None.
    """
    counts: Counter = Counter()
    for key in sorted(watched_keys(history)):  # sorted, so ties break the same way every time
        for genre in (item_for(key) or {}).get("genres") or []:
            counts[genre.lower()] += 1
    return [genre for genre, _count in counts.most_common(_TOP_GENRES)]


def ignored_usernames() -> set:
    """Plex users an admin marked as ignored (plex ignore): left out of stats and lists."""
    mappings = UserMappings.load_user_mappings()
    if mappings is UserMappings._mappings and UserMappings._ignored is not None:
        return set(UserMappings._ignored)
    return {m["plex_username"] for m in mappings if m.get("ignore", False)}


def mapped_discord_user(bot, username: Optional[str]):
    """The Discord user mapped to a Plex username, if the bot can see them."""
    mapping = UserMappings.get_mapping_by_plex_username(username) if username else None
    if not mapping or not mapping.get("discord_id"):
        return None
    try:
        return bot.get_user(int(mapping["discord_id"]))
    except (TypeError, ValueError):
        return None


def viewer_name(bot, row: Dict[str, Any]) -> str:
    """Their Discord name when mapped (who people recognise here), else their Plex name."""
    member = mapped_discord_user(bot, plex_username(row))
    if member:
        return member.display_name
    return row.get("friendly_name") or plex_username(row) or "Unknown"


def viewer_mention(bot, row: Dict[str, Any]) -> str:
    """Their Discord @mention when mapped, else their Plex name, escaped: ready for embed text.

    Only embed descriptions and field values render mentions (and never ping from there); titles,
    authors, footers, labels and choices show the raw <@id>, so they use viewer_name instead.
    """
    member = mapped_discord_user(bot, plex_username(row))
    if member:
        return member.mention
    return escape_markdown(row.get("friendly_name") or plex_username(row) or "Unknown")


def viewer_avatar(bot, row: Dict[str, Any]) -> Optional[str]:
    """Their Discord avatar when mapped, else their Plex one."""
    member = mapped_discord_user(bot, plex_username(row))
    if member:
        return member.display_avatar.url
    thumb = row.get("user_thumb") or row.get("thumb") or ""
    return thumb if thumb.startswith("http") else None


def library_totals(rows) -> dict:
    """Sum Tautulli's library rows into movie, show, episode, artist and track counts."""
    totals = {"movies": 0, "shows": 0, "episodes": 0, "artists": 0, "tracks": 0}
    for row in rows or []:
        kind = row.get("section_type")
        if kind == "movie":
            totals["movies"] += to_int(row.get("count"))
        elif kind == "show":
            totals["shows"] += to_int(row.get("count"))
            totals["episodes"] += to_int(row.get("child_count"))
        elif kind == "artist":
            totals["artists"] += to_int(row.get("count"))
            totals["tracks"] += to_int(row.get("child_count"))
    return totals

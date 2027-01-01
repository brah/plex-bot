"""The server's Plex users, for commands with a `user` option (/plex history, /plex chart ...)."""

import asyncio
import time
from typing import Optional

import nextcord
from nextcord.utils import escape_markdown

from plexbot.tautulli_wrapper import Tautulli
from plexbot.ui.embeds import ErrorKind, error_state, service_down
from plexbot.ui.format import prefix_matches, truncate, unique_choices
from plexbot.ui.theme import Limits
from plexbot.utilities import ignored_usernames, viewer_name

_TTL = 300  # autocomplete asks on every keystroke; the user list rarely changes
_RETRY_FAILED = 30  # seconds after Tautulli failed before autocomplete asks it again


class PlexUsers:
    """Tautulli's users minus ignored ones, named as the Discord server knows them."""

    def __init__(self, bot, tautulli):
        self.bot = bot
        self.tautulli = tautulli
        self._cache: tuple = (0.0, [])  # (fetched at, users)
        self._failed_at: Optional[float] = None
        self._autocomplete_lock = asyncio.Lock()

    async def everyone(self, *, for_autocomplete: bool = False) -> Optional[list]:
        """Every Plex user Tautulli knows, ignored ones included; None when Tautulli didn't answer.

        for_autocomplete doesn't ask Tautulli for 30 seconds after it failed.
        """
        if for_autocomplete:
            async with self._autocomplete_lock:  # keystrokes sent during a slow request share its answer
                failed_at = self._failed_at
                if failed_at is not None and time.monotonic() - failed_at < _RETRY_FAILED:
                    return None
                return await self.everyone()
        fetched, users = self._cache
        if users and time.monotonic() - fetched < _TTL:
            return users
        response = await self.tautulli.get_users()
        if not Tautulli.check_response(response):
            self._failed_at = time.monotonic()
            return None
        self._failed_at = None
        users = [row for row in Tautulli.get_response_data(response, []) or [] if row.get("username")]
        self._cache = (time.monotonic(), users)
        return users

    async def all(self, *, for_autocomplete: bool = False) -> Optional[list]:
        """Every user who isn't ignored (applied on each call, so an ignore takes effect at once)."""
        users = await self.everyone(for_autocomplete=for_autocomplete)
        if users is None:
            return None
        ignored = ignored_usernames()
        return [row for row in users if row["username"] not in ignored]

    def name(self, row: dict) -> str:
        return viewer_name(self.bot, row)

    def label(self, row: dict) -> str:
        """"Alice" or, when their Discord name differs from their Plex one, "Ali (alice)"."""
        shown, plex_name = self.name(row), row.get("friendly_name") or row["username"]
        return shown if shown == plex_name else f"{shown} ({plex_name})"

    def match(self, users: list, wanted: str) -> Optional[dict]:
        """The user whose Plex username is `wanted` (what the suggestions send), else the one whose
        Plex username or Plex name is `wanted` in any case, else the one whose Discord name is."""
        wanted = wanted.strip()
        exact = next((row for row in users if row["username"] == wanted), None)
        if exact:
            return exact
        wanted = wanted.lower()
        # Plex names first: one user's Discord name can be another user's Plex name.
        for row in users:
            if wanted in {name.lower() for name in (row["username"], row.get("friendly_name")) if name}:
                return row
        return next((row for row in users if self.name(row).lower() == wanted), None)

    async def choices(self, typed: str) -> dict:
        """Autocomplete choices: {label: username}."""
        users = await self.all(for_autocomplete=True) or []
        entries = [(self.label(row), row["username"]) for row in users]
        matched = prefix_matches(entries, typed, key=lambda pair: f"{pair[0]} {pair[1]}")
        return unique_choices(matched, limit=Limits.SELECT_OPTIONS, label_limit=Limits.SELECT_LABEL)

    async def resolve(self, interaction: nextcord.Interaction, wanted: str) -> tuple:
        """(user, True) for a `user` option, after a public defer.

        On failure the private error has been sent already and this returns (None, False).
        """
        users = await self.all()
        if users is None:
            await service_down("Tautulli").send(interaction, ephemeral=True, replace_placeholder=True)
            return None, False
        person = self.match(users, wanted)
        if person is None:
            await unknown_user(wanted).send(interaction, ephemeral=True, replace_placeholder=True)
            return None, False
        return person, True


def unknown_user(wanted: str):
    """The error for a `user` option that names nobody."""
    return error_state(
        ErrorKind.INPUT,
        f"No Plex user called **{escape_markdown(truncate(wanted, 80))}**.",
        hint="Pick one from the suggestions as you type.",
    )

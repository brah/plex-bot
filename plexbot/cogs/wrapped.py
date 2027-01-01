"""/plex wrapped: a year on Plex as a story of slides; your own is public, someone else's private."""

import asyncio
import logging
from datetime import datetime, tzinfo
from typing import Dict, FrozenSet, List, Optional, Tuple, Union

import aiohttp
import nextcord
from nextcord.ext import commands

from plexbot.errors import LoggedView
from plexbot.media_cache import MediaCache
from plexbot.plays import Play, plays_between
from plexbot.plex_users import PlexUsers, unknown_user
from plexbot.slash_commands import plex
from plexbot.tautulli_wrapper import Tautulli
from plexbot.ui.embeds import (
    ErrorKind,
    Reply,
    card,
    empty_state,
    error_state,
    service_down,
    set_thumbnail,
)
from plexbot.ui.images import IMAGE_TIMEOUT, Attachment, mascot, plex_image
from plexbot.ui.theme import brand_colour
from plexbot.ui.wrapped import story
from plexbot.utilities import (
    UserMappings,
    ignored_usernames,
    mapped_discord_user,
    viewer_mention,
    viewer_name,
)
from plexbot.wrapped_year import WrappedYear, default_year, wrap_year, year_window

logger = logging.getLogger("plexbot.wrapped")

# The message is only edited through an interaction token (15 minutes from the command/click),
# and the timer starts once the slides are drawn: time out well before, so the buttons clear.
_TIMEOUT = 600
_CURRENT_YEAR_TTL = 300  # 5 minutes: avoids re-paging history when several members run Wrapped
_PAST_YEAR_TTL = 3600  # 1 hour: completed calendar years rarely change
_YearKey = Tuple[int, str, FrozenSet[str]]  # year, timezone, the ignored users its plays leave out


class WrappedView(LoggedView):
    """◀ and ▶ page through the slides; Share, on a private story, posts the summary in the channel once."""

    def __init__(self, slides: List[Attachment], share_text: str, timeout: float = _TIMEOUT):
        super().__init__(timeout=timeout)
        self.slides, self.share_text = slides, share_text
        self.index, self.shared = 0, False
        self._sync()

    def _sync(self) -> None:
        self.back.disabled = self.index == 0
        self.next.disabled = self.index == len(self.slides) - 1
        self.page.label = f"{self.index + 1} / {len(self.slides)}"

    async def _turn(self, interaction: nextcord.Interaction, step: int) -> None:
        self.index = max(0, min(len(self.slides) - 1, self.index + step))
        self._sync()
        self.refresh_private(interaction)
        await interaction.response.edit_message(
            file=self.slides[self.index].to_file(), attachments=[], view=self
        )

    @nextcord.ui.button(label="◀", style=nextcord.ButtonStyle.secondary)
    async def back(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        await self._turn(interaction, -1)

    @nextcord.ui.button(label="1 / 1", style=nextcord.ButtonStyle.secondary, disabled=True)
    async def page(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        pass  # a counter, never clickable

    @nextcord.ui.button(label="▶", style=nextcord.ButtonStyle.secondary)
    async def next(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        await self._turn(interaction, 1)

    @nextcord.ui.button(label="Share", style=nextcord.ButtonStyle.success)
    async def share(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if self.shared:  # a second click that raced the first
            await interaction.response.defer()
            return
        self.shared = True
        button.disabled, button.label = True, "Shared"
        self.refresh_private(interaction)
        await interaction.response.edit_message(view=self)
        # Sharing someone else's year names them without pinging them.
        await interaction.followup.send(
            content=self.share_text,
            file=self.slides[-1].to_file(),
            ephemeral=False,
            allowed_mentions=nextcord.AllowedMentions.none(),
        )


class Wrapped(commands.Cog):
    help_category = "stats"

    def __init__(self, bot):
        self.bot = bot
        self.tautulli: Tautulli = bot.shared_resources.get("tautulli")
        self.media_cache: MediaCache = bot.shared_resources.get("media_cache")
        self.users = PlexUsers(bot, self.tautulli)
        # One year at a time: a busy server's year of plays can take over 100 MB.
        self._year_cache: Dict[_YearKey, List[Play]] = {}
        self._year_expiry: Optional[asyncio.TimerHandle] = None
        self._year_inflight: Dict[_YearKey, asyncio.Task] = {}

    def cog_unload(self) -> None:
        for task in self._year_inflight.values():
            task.cancel()
        if self._year_expiry:
            self._year_expiry.cancel()
        self._year_cache.clear()

    async def _year_plays(
        self, year: int, zone: tzinfo, current_year: int
    ) -> Optional[List[Play]]:
        """Everyone's plays in `year`, cached briefly and coalesced across concurrent callers."""
        key = (year, str(zone), frozenset(ignored_usernames()))
        cached = self._year_cache.get(key)
        if cached is not None:
            return cached
        inflight = self._year_inflight.get(key)
        if inflight is not None:
            return await asyncio.shield(inflight)
        task = asyncio.create_task(plays_between(self.tautulli, *year_window(year, zone)))
        self._year_inflight[key] = task
        try:
            plays = await asyncio.shield(task)
        finally:
            if self._year_inflight.get(key) is task:
                del self._year_inflight[key]
        if plays is not None:
            if self._year_expiry:
                self._year_expiry.cancel()
            self._year_cache = {key: plays}
            self._year_expiry = asyncio.get_running_loop().call_later(
                _CURRENT_YEAR_TTL if year >= current_year else _PAST_YEAR_TTL,
                self._year_cache.clear,
            )
        return plays

    @plex.subcommand(description="Someone's year on Plex as a story, with a card to share")
    async def wrapped(
        self,
        interaction: nextcord.Interaction,
        user: str = nextcord.SlashOption(
            description="Whose year (default: yours)",
            required=False,
            autocomplete=True,
            max_length=100,
        ),
        year: int = nextcord.SlashOption(
            description="Which year (default: this one, or last year in January)",
            required=False,
            min_value=2000,
            max_value=2100,
        ),
    ):
        loading = card(
            title="Wrapping your year…", description="Counting your plays.", colour=brand_colour()
        )
        gift = mascot("mascot-gift")
        set_thumbnail(loading, gift)
        own = self._is_own_year(interaction, user)
        sent = await Reply([loading], [gift] if gift else []).send(interaction, ephemeral=not own)
        reply = await self._story(interaction, user, year)
        if reply.view:
            reply.view.message = sent
            if own:
                reply.view.remove_item(reply.view.share)  # already in the channel
        elif own:
            await reply.send(interaction, ephemeral=True, replace_placeholder=True)
            return
        await reply.edit(interaction)

    @staticmethod
    def _is_own_year(interaction: nextcord.Interaction, wanted: Optional[str]) -> bool:
        """Whether this wraps the caller's own year. Reads only map.json, as Discord needs the first
        response, which fixes who can see the message, within three seconds."""
        mapping = UserMappings.get_mapping_by_discord_id(str(interaction.user.id))
        if not mapping or mapping.get("ignore"):
            return False
        return not wanted or wanted.strip().lower() == mapping["plex_username"].lower()

    @wrapped.on_autocomplete("user")
    async def _wrapped_user_autocomplete(self, interaction: nextcord.Interaction, user: str):
        await interaction.response.send_autocomplete(await self.users.choices(user))

    async def _story(
        self, interaction: nextcord.Interaction, wanted: Optional[str], year: Optional[int]
    ) -> Reply:
        """The first slide under its paging view, or the frame that says why there's no story."""
        zone = await self.tautulli.server_timezone()
        today = datetime.now(zone).date()
        year = year or default_year(today)
        if year > today.year:
            return error_state(ErrorKind.INPUT, f"{year} hasn't happened yet.")
        person = await self._person(interaction, wanted)
        if isinstance(person, Reply):
            return person
        plays = await self._year_plays(year, zone, today.year)
        if plays is None:
            return service_down("Tautulli")
        await self.media_cache.ensure_cache_valid()
        result = wrap_year(plays, person["username"], self.media_cache.media_items.get, year)
        mention = viewer_mention(self.bot, person)
        if result is None:
            return empty_state(f"Not enough to wrap yet for **{mention}** in {year}.")
        posters, avatar = await asyncio.gather(self._posters(result), self._avatar(person))
        slides = await asyncio.to_thread(
            story, result, name=viewer_name(self.bot, person), avatar=avatar, posters=posters
        )
        view = WrappedView(slides, f"📼 {mention}'s {year} on Plex · try `/plex wrapped`")
        return Reply([], [slides[0]], view)

    async def _person(
        self, interaction: nextcord.Interaction, wanted: Optional[str]
    ) -> Union[dict, Reply]:
        """The Plex user named by `user`, else the caller's linked one; else an error Reply."""
        users = await self.users.all()
        if users is None:
            return service_down("Tautulli")
        if wanted:
            return self.users.match(users, wanted) or unknown_user(wanted)
        mapping = UserMappings.get_mapping_by_discord_id(str(interaction.user.id)) or {}
        username = mapping.get("plex_username")
        if not username:
            return error_state(
                ErrorKind.INPUT,
                "You aren't linked to a Plex account.",
                hint="Pick a user, or ask an admin to link you with /plexadmin link.",
            )
        if username in ignored_usernames():
            return error_state(
                ErrorKind.INPUT,
                "You're hidden from stats, so there's no Wrapped for you.",
                hint="An admin can unhide you with /plexadmin ignore.",
            )
        return next((row for row in users if row["username"] == username), {"username": username})

    async def _posters(self, year: WrappedYear) -> Dict[str, bytes]:
        picks = [
            year.top_show.show if year.top_show else None,
            year.top_movie.movie if year.top_movie else None,
            *year.top5,
        ]
        keys = list(
            dict.fromkeys(
                filter(
                    None,
                    [
                        *(pick.poster for pick in picks if pick),
                        *year.genre_posters,
                        year.first.poster,
                        year.last.poster,
                    ],
                )
            )
        )
        images = await asyncio.gather(*(self._poster(key, year.poster_items[key]) for key in keys))
        return {key: image.data for key, image in zip(keys, images, strict=True) if image}

    async def _poster(self, key: str, rating_key: str) -> Optional[Attachment]:
        """The poster saved with a play, else the title's current one: Plex can drop a replaced poster."""
        size = {"filename": "poster.jpg", "width": 300, "height": 450}
        image = await plex_image(self.tautulli, key, **size)
        if image:
            return image

        async def current() -> Optional[Attachment]:
            metadata = Tautulli.data(await self.tautulli.get_metadata(rating_key)) or {}
            return await plex_image(self.tautulli, metadata.get("thumb"), **size)

        try:
            return await asyncio.wait_for(current(), timeout=IMAGE_TIMEOUT)
        except TimeoutError:
            logger.warning(f"Timed out looking up the current poster of {rating_key}")
            return None

    async def _avatar(self, person: dict) -> Optional[bytes]:
        """Their Discord avatar when linked; Plex avatars would need a fetch from plex.tv."""
        member = mapped_discord_user(self.bot, person.get("username"))
        if not member:
            return None
        try:
            return await asyncio.wait_for(member.display_avatar.read(), timeout=IMAGE_TIMEOUT)
        except (nextcord.DiscordException, aiohttp.ClientError, TimeoutError) as e:
            logger.warning(f"Couldn't fetch the avatar for /plex wrapped: {e}")
            return None


def setup(bot):
    bot.add_cog(Wrapped(bot))

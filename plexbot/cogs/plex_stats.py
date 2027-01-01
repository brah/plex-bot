"""Stats commands: /plex top, /plex stats, /plex history and /plex hot."""

import asyncio
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import partial
from typing import Awaitable, Callable, List, Optional

import nextcord
from nextcord.ext import commands, tasks
from nextcord.utils import escape_markdown

from plexbot import plays as play_history
from plexbot.config import config
from plexbot.errors import LoggedView
from plexbot.plex_users import PlexUsers
from plexbot.slash_commands import plex
from plexbot.tautulli_wrapper import Tautulli
from plexbot.ui.cards import media_icon, recent_viewer_line, session_title
from plexbot.ui.embeds import Reply, bot_token_handle, card, empty_state, service_down
from plexbot.ui.format import format_duration, join, plural, timestamp, to_int, truncate
from plexbot.ui.images import fetch_poster_strip, fetch_sectioned_strip, poster_key
from plexbot.ui.theme import Colour, Limits, brand_colour
from plexbot.utilities import (
    FINISHED_MOVIE_SECONDS,
    ITEM_KEYS,
    UserMappings,
    history_work_key,
    history_work_title,
    ignored_usernames,
    library_totals,
    play_seconds,
    plex_username,
    top_role_ids,
    viewer_avatar,
    viewer_mention,
    viewer_name,
)

logger = logging.getLogger("plexbot.plex_stats")

_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
_RANKED = 10
_PODIUM = 3  # /plex top and Users give the top three a second line
_VIDEO_KINDS = ("movie", "episode")


def _role_days() -> int:
    """The window behind the top-watcher roles, and /plex top's default."""
    return max(1, to_int(config.get("discord", "top_role_days"), 7))


def rank_prefix(rank: int) -> str:
    return _MEDALS.get(rank, f"`{rank}.`")


def _escaped(text, limit: int = 80) -> str:
    return escape_markdown(truncate(str(text or "Unknown"), limit))


def _poster_keys(rows) -> list:
    """The rows' distinct poster keys, in order."""
    return list(dict.fromkeys(key for key in map(poster_key, rows) if key))


async def _poster_strip(tautulli, rows) -> Optional[object]:
    """A poster strip for rows (distinct titles, at most STRIP_POSTERS), or None."""
    return await fetch_poster_strip(tautulli, _poster_keys(rows))


# --- /plex top and Users podium --------------------------------------------------


def _last_watched(row: dict) -> Optional[str]:
    if row.get("media_type") == "episode":
        return row.get("grandparent_title") or row.get("title")
    return row.get("grandchild_title") or row.get("title")


def _podium_lines(
    rows,
    *,
    name: Callable[[dict], str],
    include_plays: bool = False,
    include_last_play: bool = False,
) -> List[str]:
    """Ranked viewer lines (top 3 podium with Last watched, blank gap, then ranks 4..10)."""
    lines: List[str] = []
    for rank, row in enumerate(rows[:_RANKED], 1):
        if rank == _PODIUM + 1:
            lines.append("")
        watched = format_duration(to_int(row.get("total_duration")))
        plays_part = plural(to_int(row.get("total_plays")), "play") if include_plays else None
        lines.append(join([f"{rank_prefix(rank)} **{name(row)}**", watched, plays_part]))
        last = _last_watched(row)
        if last and rank <= _PODIUM:
            when = to_int(row.get("last_play")) if include_last_play else 0
            lines.append(
                join([f"-# Last watched {_escaped(last)}", timestamp(when) if when else None])
            )
    return lines


_SECONDS = {"day": 86400, "hr": 3600, "min": 60, "sec": 1}


def tautulli_duration(text: str) -> str:
    """Tautulli's own duration text ("41 days 6 hrs 2 mins") in the bot's style ("41d 6h 2m").

    Anything not entirely "<number> <unit>" pairs is shown as Tautulli wrote it, never half-read.
    """
    words = str(text).split()
    if not words or len(words) % 2:
        return str(text)
    seconds = 0
    for count, raw_unit in zip(words[::2], words[1::2], strict=True):
        unit = raw_unit.removesuffix("s")
        if not count.isdigit() or unit not in _SECONDS:
            return str(text)
        seconds += int(count) * _SECONDS[unit]
    return format_duration(seconds)


def top_card(
    rows, *, days: int, name: Callable[[dict], str], all_time: Optional[str] = None
) -> nextcord.Embed:
    """The podium (top three, with what they last watched), then everyone else one line each."""
    lines = [f"-# Last {plural(days, 'day')} · by watch time", "", *_podium_lines(rows, name=name)]
    total = sum(to_int(row.get("total_duration")) for row in rows[:_RANKED])
    embed = card(title="🏆 Top watchers", description="\n".join(lines), colour=Colour.GOLD)
    embed.set_footer(
        text=join([
            f"Together {format_duration(total)}",
            f"All time {tautulli_duration(all_time)}" if all_time else None,
        ])
    )
    return embed


# --- /plex stats -----------------------------------------------------------------


def library_line(rows) -> Optional[str]:
    totals = library_totals(rows)
    watched = sum(to_int(row.get("duration")) for row in rows or [])
    return (
        join([
            plural(totals["movies"], "movie") if totals["movies"] else None,
            plural(totals["shows"], "show") if totals["shows"] else None,
            plural(totals["episodes"], "episode") if totals["episodes"] else None,
            f"{format_duration(watched)} watched all time" if watched else None,
        ])
        or None
    )


def popular_lines(rows, limit: int = 5) -> Optional[str]:
    lines = [
        join([
            # Medals are reserved for people (top, shows).
            f"`{rank}.` **{_escaped(session_title(row))}**",
            plural(to_int(row.get("total_plays")), "play"),
            plural(to_int(row.get("users_watched")), "person", "people"),
        ])
        for rank, row in enumerate(rows[:limit], 1)
    ]
    return "\n".join(lines) or None


_POPULAR = 10  # titles on the movie and TV pages
_TEASER = 3  # of those, on the overview
_WATCH_TIME = 5
_PLATFORMS = 3
_ALL_TIME = 36500  # days: home stats has no "all time" option
_ACTIVITY_DAYS = 365  # the Activity page loads every play in its window
# The home-stats cards /plex stats reads, with their extra get_home_stats params.
_STATS = {
    "popular_movies": {"stats_count": _POPULAR},
    "popular_tv": {"stats_count": _POPULAR},
    "top_tv": {"stats_count": _WATCH_TIME, "stats_type": "duration"},
    "top_libraries": {"stats_count": 50},  # every library, so the per-type sums are whole
    "top_platforms": {"stats_count": _PLATFORMS},
    "most_concurrent": {},
    # The Users page is all time, whatever the days option.
    # shortcut: the viewer count and total stop at 100 viewers; page the stat if a server has more.
    "top_users": {"stats_count": 100, "stats_type": "duration", "time_range": _ALL_TIME},
}
_SECTION_KINDS = {"movie": "🎬 Movies", "show": "📺 TV", "artist": "🎵 Music"}


def _usage(rows) -> tuple:
    """Plays and seconds watched, summed over top_libraries rows."""
    return (
        sum(to_int(row.get("total_plays")) for row in rows),
        sum(to_int(row.get("total_duration")) for row in rows),
    )


def _usage_line(rows) -> Optional[str]:
    plays, seconds = _usage(rows)
    return f"**{plural(plays, 'play')}** · **{format_duration(seconds)}** watched" if plays else None


def peak_line(rows) -> Optional[str]:
    """The most streams at once in the window, and when ("6 streams at once · <date>")."""
    streams = next((row for row in rows if row.get("title") == "Concurrent Streams"), None)
    count = to_int((streams or {}).get("count"))
    if not count:
        return None
    started = to_int(streams.get("started"))
    return join([f"{plural(count, 'stream')} at once", timestamp(started, "d") if started else None])


def platform_lines(rows) -> Optional[str]:
    return (
        "\n".join(
            f"**{_escaped(row.get('platform'), 40)}** · {plural(to_int(row.get('total_plays')), 'play')}"
            for row in rows[:_PLATFORMS]
        )
        or None
    )


def watch_time_lines(rows) -> Optional[str]:
    return (
        "\n".join(
            f"`{rank}.` **{_escaped(session_title(row))}** · "
            f"{format_duration(to_int(row.get('total_duration')))}"
            for rank, row in enumerate(rows[:_WATCH_TIME], 1)
        )
        or None
    )


def overview_card(stats: dict, libraries, *, days: int, strip) -> nextcord.Embed:
    """The window at a glance: plays per media type, top three of each, platforms, peak streams."""
    by_kind = defaultdict(list)
    for row in stats["top_libraries"]:
        by_kind[row.get("section_type")].append(row)
    embed = card(
        title="📊 Server stats",
        colour=brand_colour(),
        description=join(
            [f"-# Last {plural(days, 'day')}", _usage_line(stats["top_libraries"])], sep="\n"
        ),
    )
    for kind, heading in _SECTION_KINDS.items():
        if by_kind[kind]:
            plays, seconds = _usage(by_kind[kind])
            embed.add_field(
                name=heading,
                value=f"{plural(plays, 'play')}\n{format_duration(seconds)}",
                inline=True,
            )
    movies, shows = stats["popular_movies"], stats["popular_tv"]
    for heading, rows in (("🎬 Top movies", movies), ("📺 Top shows", shows)):
        lines = popular_lines(rows, _TEASER)
        if lines:
            embed.add_field(name=heading, value=truncate(lines, Limits.FIELD_VALUE), inline=False)
    if not (movies or shows):
        embed.add_field(
            name="Top titles",
            value=f"Nothing was watched in the last {plural(days, 'day')}.",
            inline=False,
        )
    for heading, value in (
        ("📱 Platforms", platform_lines(stats["top_platforms"])),
        ("📈 Busiest", peak_line(stats["most_concurrent"])),
    ):
        if value:
            embed.add_field(name=heading, value=value, inline=True)
    if strip:
        embed.set_image(url=strip.url)
    totals = library_line(libraries)
    if totals:
        embed.set_footer(text=totals)
    return embed


def media_card(kind: str, stats: dict, libraries, *, days: int, strip) -> nextcord.Embed:
    """The movie (kind "movie") or TV ("show") page: top ten, per-library plays and totals."""
    movie = kind == "movie"
    sections = [row for row in stats["top_libraries"] if row.get("section_type") == kind]
    embed = card(
        title="🎬 Movie stats" if movie else "📺 TV stats",
        colour=Colour.MOVIE if movie else Colour.TV,
        description=join([f"-# Last {plural(days, 'day')}", _usage_line(sections)], sep="\n"),
    )
    popular = popular_lines(stats["popular_movies" if movie else "popular_tv"], _POPULAR)
    embed.add_field(
        name="🔥 Most popular",
        inline=False,
        value=truncate(
            popular or f"Nothing was watched in the last {plural(days, 'day')}.", Limits.FIELD_VALUE
        ),
    )
    # For movies this is nearly the list above; for TV it's where the binges show.
    watch_time = None if movie else watch_time_lines(stats["top_tv"])
    if watch_time:
        embed.add_field(
            name="⏱️ Most watch time", value=truncate(watch_time, Limits.FIELD_VALUE), inline=False
        )
    if len(sections) > 1:
        lines = "\n".join(
            join([
                f"**{_escaped(row.get('section_name'), 40)}**",
                plural(to_int(row.get("total_plays")), "play"),
                format_duration(to_int(row.get("total_duration"))),
            ])
            for row in sections
        )
        embed.add_field(
            name="📚 By library", value=truncate(lines, Limits.FIELD_VALUE), inline=False
        )
    if strip:
        embed.set_image(url=strip.url)
    totals = library_line([row for row in libraries if row.get("section_type") == kind])
    if totals:
        embed.set_footer(text=totals)
    return embed


def users_card(rows, *, name: Callable[[dict], str], avatar: Optional[str]) -> nextcord.Embed:
    """The Users page: all-time watch time and plays per viewer, podium with last watched."""
    lines = [
        "-# All time · by watch time",
        "",
        *_podium_lines(rows, name=name, include_plays=True, include_last_play=True),
    ]
    if not rows:
        lines.append("Nobody's watched anything yet.")
    embed = card(title="👥 User stats", description="\n".join(lines), colour=Colour.GOLD)
    if avatar:
        embed.set_thumbnail(url=avatar)
    if rows:
        total = sum(to_int(row.get("total_duration")) for row in rows)
        embed.set_footer(text=f"{plural(len(rows), 'viewer')} · {format_duration(total)} together")
    return embed


_PAGE_EMOJI = {"Overview": "📊", "Movies": "🎬", "TV": "📺", "Users": "👥", "Activity": "📈"}


class StatsPageButton(nextcord.ui.Button):
    def __init__(self, label: str):
        super().__init__(label=label, emoji=_PAGE_EMOJI[label], style=nextcord.ButtonStyle.secondary)

    async def callback(self, interaction: nextcord.Interaction):
        view: StatsView = self.view
        view.message = interaction.message  # bot-token handle; the command's webhook expires
        view.latest = self.label
        if self.label in view.pages:
            await interaction.response.edit_message(**view.show(self.label).edit_payload())
            return
        await interaction.response.defer()
        built = await view.lazy[self.label]()
        if built is None:
            await service_down("Tautulli").send(interaction, ephemeral=True)
            return
        embed, image = built
        view.pages[self.label] = Reply([embed], [image] if image else [], view=view)
        if view.latest == self.label:  # else another page was clicked while this one loaded
            await view.show(self.label).edit(interaction)


class StatsView(LoggedView):
    """Page buttons under the public /plex stats message. Anyone can flip it; the stats were fetched
    once, and a lazy page's image or chart is on its first click."""

    def __init__(self, pages: dict, lazy: Optional[dict] = None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.pages = {
            label: Reply([embed], [strip] if strip else [], view=self)
            for label, (embed, strip) in pages.items()
        }
        self.lazy: dict[str, Callable[[], Awaitable]] = lazy or {}
        self.latest = next(iter(pages), None)
        for label in _PAGE_EMOJI:
            if label in pages or label in self.lazy:
                self.add_item(StatsPageButton(label))

    def show(self, label: str) -> Reply:
        """The page's reply, with its button highlighted."""
        for button in self.children:
            button.style = (
                nextcord.ButtonStyle.primary
                if button.label == label
                else nextcord.ButtonStyle.secondary
            )
        return self.pages[label]


# --- /plex history ---------------------------------------------------------------

_HISTORY_ROWS = 15


def history_card(
    rows, *, name: Callable[[dict], str], person: Optional[str], strip
) -> nextcord.Embed:
    lines = [
        recent_viewer_line(row, user=name(row), show_user=person is None)
        for row in rows[:_HISTORY_ROWS]
    ]
    embed = card(title="🕘 Watch history", description="\n".join(lines), colour=brand_colour())
    if strip:
        embed.set_image(url=strip.url)
    suffix = "" if person else " on the server"
    embed.set_footer(text=f"Last {plural(len(lines), 'play')}{suffix}")
    return embed


# --- /plex hot -------------------------------------------------------------------


def _awards(plays, per_user: dict, name: Callable[[dict], str]) -> list:
    """One line per award someone earned: most rewatched, night owl, longest day, explorer."""
    rewatches: Counter = Counter()  # (user, movie) -> plays watched to the end
    night: Counter = Counter()  # user -> plays started midnight to 5am, server time
    day_seconds: Counter = Counter()  # (user, server date) -> watch time
    items: dict = {}
    for started, row in plays:
        user = plex_username(row)
        if (
            row["media_type"] == "movie"
            and row.get("watched_status") == 1
            and play_seconds(row) >= FINISHED_MOVIE_SECONDS
        ):
            key = str(row.get("rating_key"))
            rewatches[user, key] += 1
            items.setdefault(key, row)
        if started.hour < 5:
            night[user] += 1
        day_seconds[user, started.date()] += play_seconds(row)

    lines = []
    if rewatches and (top := rewatches.most_common(1)[0])[1] >= 2:
        (user, key), count = top
        lines.append(
            f"🔁 Most rewatched · **{name(per_user[user]['row'])}** watched "
            f"**{_escaped(session_title(items[key]))}** {count} times"
        )
    if night and (top := night.most_common(1)[0])[1] >= 2:
        lines.append(
            f"🦉 Night owl · **{name(per_user[top[0]]['row'])}**, {top[1]} plays after midnight"
        )
    if day_seconds and (top := day_seconds.most_common(1)[0])[1] >= 3 * 3600:
        (user, day), seconds = top
        lines.append(
            f"🛋️ Longest day · **{name(per_user[user]['row'])}**, {format_duration(seconds)} "
            f"on {day:%a} {day.day} {day:%b}"
        )
    explorer = max(per_user.values(), key=lambda s: len(s["titles"]), default=None)
    if explorer and len(explorer["titles"]) >= 3:
        lines.append(
            f"🗺️ Explorer · **{name(explorer['row'])}**, {len(explorer['titles'])} titles"
        )
    return lines


@dataclass
class HotSummary:
    """What /plex hot's card shows."""

    totals: str
    sections: list[tuple[str, list[str]]]  # (heading, lines)
    leader: Optional[str]  # movies against TV; None unless both were played
    posters: list[dict]  # history rows


def hot_summary(plays, recent_items, *, days: int, name: Callable[[dict], str]) -> HotSummary:
    """What's been popular: totals, then each section's lines (empty sections are left out).

    Only movie and episode plays count: every song is a play, so music would swamp trending,
    most active and explorer.
    """
    video_plays = [
        (started, row) for started, row in plays if row.get("media_type") in _VIDEO_KINDS
    ]
    history = [row for _started, row in video_plays]
    plays_by_key = Counter(
        str(row[key]) for row in history for key in ITEM_KEYS if row.get(key)
    )
    titles: dict = {}  # show (or movie) key -> {"title", "users", "plays", "row"}
    per_user: dict = defaultdict(lambda: {"plays": 0, "titles": set(), "row": None})
    episodes: dict = defaultdict(Counter)  # user -> show -> episodes
    for row in history:
        user = plex_username(row)
        key = history_work_key(row)
        title = history_work_title(row)
        entry = titles.setdefault(key, {"title": title, "users": set(), "plays": 0, "row": row})
        entry["users"].add(user)
        entry["plays"] += 1
        stats = per_user[user]
        stats["plays"] += 1
        stats["titles"].add(key)  # the show, not the episode, as the totals line counts them
        stats["row"] = stats["row"] or row
        if row.get("media_type") == "episode" and row.get("grandparent_title"):
            episodes[user][row["grandparent_title"]] += 1

    sections = []
    trending = sorted(
        (t for t in titles.values() if len(t["users"]) > 1),
        key=lambda t: (len(t["users"]), t["plays"]),
        reverse=True,
    )[:5]
    if trending:
        sections.append((
            "🔥 Trending",
            [
                f"**{_escaped(t['title'])}** · "
                f"{plural(len(t['users']), 'person', 'people')} · {plural(t['plays'], 'play')}"
                for t in trending
            ],
        ))
    new_hits = sorted(
        (
            (item, plays_by_key[str(item.get("rating_key"))])
            for item in recent_items
            if plays_by_key[str(item.get("rating_key"))]
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )[:5]
    if new_hits:
        sections.append((
            "🆕 New and watched",
            [
                f"{media_icon(item.get('media_type'))} **{_escaped(session_title(item))}** · "
                f"{plural(count, 'play')}"
                for item, count in new_hits
            ],
        ))
    active = sorted(per_user.values(), key=lambda s: s["plays"], reverse=True)[:5]
    if active:
        sections.append((
            "🏃 Most active",
            [
                f"{rank_prefix(rank)} **{name(s['row'])}** · {plural(s['plays'], 'play')} · "
                f"{plural(len(s['titles']), 'title')}"
                for rank, s in enumerate(active, 1)
            ],
        ))
    binges = sorted(
        (
            (user, *shows.most_common(1)[0])
            for user, shows in episodes.items()
            if shows.most_common(1)[0][1] >= 5
        ),
        key=lambda b: b[2],
        reverse=True,
    )[:3]
    if binges:
        sections.append((
            "🍿 Binge watchers",
            [
                f"**{name(per_user[user]['row'])}** binged **{_escaped(show)}** ({count} episodes)"
                for user, show, count in binges
            ],
        ))
    # By show, for a recent season or episode.
    recent_keys = {
        str(
            item.get("grandparent_rating_key")
            or item.get("parent_rating_key")
            or item.get("rating_key")
        )
        for item in recent_items
    }
    discoveries = [
        t
        for key, t in titles.items()
        if key in recent_keys and len(t["users"]) == 1 and t["plays"] <= 2
    ][:3]
    if discoveries:
        sections.append((
            "🧭 First to check out",
            [f"**{name(t['row'])}** tried **{_escaped(t['title'])}**" for t in discoveries],
        ))
    awards = _awards(video_plays, per_user, name)
    if awards:
        sections.append(("🏅 Awards", awards))

    kinds = Counter(row.get("media_type") for row in history)
    movies, shows = kinds.get("movie", 0), kinds.get("episode", 0)
    leader = None
    if movies and shows:
        leader = (
            f"Movies lead: {plural(movies, 'movie')} to {plural(shows, 'episode')}"
            if movies > shows
            else f"TV leads: {plural(shows, 'episode')} to {plural(movies, 'movie')}"
        )
    return HotSummary(
        totals=join([
            f"**{plural(len(history), 'play')}**",
            plural(len(per_user), "person", "people"),
            plural(len(titles), "title"),
            f"{len(history) / days:.1f} a day",
        ]),
        sections=sections,
        leader=leader,
        posters=[t["row"] for t in trending] or list(history),
    )


def hot_card(summary: HotSummary, *, days: int, strip) -> nextcord.Embed:
    description = join([f"-# Last {plural(days, 'day')}", summary.totals], "\n")
    embed = card(title="🔥 What's hot", description=description, colour=Colour.WARNING)
    for heading, lines in summary.sections:
        embed.add_field(
            name=heading, value=truncate("\n".join(lines), Limits.FIELD_VALUE), inline=False
        )
    if summary.leader:
        embed.set_footer(text=summary.leader)
    if strip:
        embed.set_image(url=strip.url)
    return embed


# --- the cog ---------------------------------------------------------------------


class PlexStats(commands.Cog):
    """Who watches what, and how much."""

    help_category = "stats"

    def __init__(self, bot):
        self.bot = bot
        self.tautulli: Tautulli = bot.shared_resources.tautulli
        self.users = PlexUsers(bot, self.tautulli)
        self.move_top_roles.start()  # type: ignore[attr-defined]

    def cog_unload(self):
        self.move_top_roles.cancel()  # type: ignore[attr-defined]

    def _name(self, row: dict) -> str:
        return viewer_name(self.bot, row)

    def _mention(self, row: dict) -> str:
        return viewer_mention(self.bot, row)

    @staticmethod
    def _rows(response, default=None):
        """The rows of a home-stats or list response; None when Tautulli failed."""
        if not Tautulli.check_response(response):
            return None
        data = Tautulli.get_response_data(response, default if default is not None else {})
        return data.get("rows", []) if isinstance(data, dict) else data

    # --- /plex top ---------------------------------------------------------------

    @plex.subcommand(description="Top watchers on the server, by watch time")
    async def top(
        self,
        interaction: nextcord.Interaction,
        days: int = nextcord.SlashOption(
            description="How many days back (default 7, unless the server changed it)",
            required=False,
            min_value=1,
            max_value=3650,
        ),
    ):
        await interaction.response.defer()
        role_days = _role_days()
        days = days or role_days
        ranked, history_r = await asyncio.gather(
            self._ranking(days),
            self.tautulli.get_history({"length": 1}),  # carries the server's all-time watch total
        )
        if ranked is None:
            await service_down("Tautulli").send(
                interaction, ephemeral=True, replace_placeholder=True
            )
            return
        if not ranked:
            await empty_state(
                f"Nobody's watched anything in the last {plural(days, 'day')}."
            ).send(interaction)
            return
        all_time = None
        if Tautulli.check_response(history_r):
            all_time = (Tautulli.get_response_data(history_r, {}) or {}).get("total_duration")
        embed = top_card(ranked, days=days, name=self._mention, all_time=all_time)
        avatar = viewer_avatar(self.bot, ranked[0])
        if avatar:
            embed.set_thumbnail(url=avatar)
        await Reply([embed]).send(interaction)
        # Roles follow the server's standard ranking, not whatever window someone asked for.
        if interaction.guild and days == role_days:
            await self._assign_top_roles(interaction.guild, ranked[:3])

    async def _ranking(self, days: int) -> Optional[list]:
        """The top watchers by watch time, ignored users left out; None when Tautulli failed."""
        response = await self.tautulli.get_home_stats(
            params={
                "stats_type": "duration",
                "stat_id": "top_users",
                "stats_count": str(_RANKED + 10),
                "time_range": days,
            }
        )
        rows = self._rows(response)
        if rows is None:
            return None
        ignored = ignored_usernames()
        return [row for row in rows if plex_username(row) not in ignored][:_RANKED]

    @tasks.loop(hours=24)
    async def move_top_roles(self):
        """Move the top-watcher roles daily, so they don't wait for someone to run /plex top."""
        try:
            if not any(top_role_ids()):
                return
            ranked = await self._ranking(_role_days())
            if ranked is None:
                logger.warning(
                    "Couldn't reach Tautulli to move the top-watcher roles; trying again tomorrow."
                )
                return
            for guild in self.bot.guilds:
                await self._assign_top_roles(guild, ranked[:3])
        except Exception:
            logger.exception("Couldn't move the top-watcher roles")

    @move_top_roles.before_loop  # type: ignore[attr-defined]
    async def _before_move_top_roles(self):
        await self.bot.wait_until_ready()

    async def _assign_top_roles(self, guild: nextcord.Guild, top_rows: list) -> None:
        """Give the top three their roles (/plexadmin roles). A place without a role, or with one
        above the bot's own, is skipped."""
        roles = [guild.get_role(role_id) if role_id else None for role_id in top_role_ids()]
        out_of_reach = {role for role in roles if role and not guild.me.top_role > role}
        if out_of_reach:
            names = ", ".join(sorted(role.name for role in out_of_reach))
            logger.warning(
                f"Bot role hierarchy too low to manage top user roles: {names}; "
                "skipping their places."
            )
        roles = [None if role in out_of_reach else role for role in roles]
        managed = list(dict.fromkeys(role for role in roles if role))
        if not managed:
            logger.debug("No top roles the bot can hand out; skipping role assignment.")
            return
        winners = {}
        for row, role in zip(top_rows, roles, strict=False):
            mapping = UserMappings.get_mapping_by_plex_username(plex_username(row))
            if role and mapping and mapping.get("discord_id"):
                winners[to_int(mapping["discord_id"])] = role
        holders = {member for role in managed for member in role.members}
        for member in holders - {guild.get_member(uid) for uid in winners}:
            try:
                await member.remove_roles(*managed, reason="No longer a top user.")
            except nextcord.HTTPException as e:
                logger.error(f"Failed to remove top roles from {member.display_name}: {e}")
        for user_id, role in winners.items():
            member = guild.get_member(user_id)
            if not member:
                continue
            try:
                if role not in member.roles:  # most runs change nothing; skip the API call
                    await member.add_roles(role, reason="Top Plex user.")
                others = [r for r in managed if r != role and r in member.roles]
                if others:
                    await member.remove_roles(*others, reason="Clearing other top roles.")
            except nextcord.HTTPException as e:
                logger.error(f"Failed to assign a top role to {member.display_name}: {e}")

    # --- /plex stats -------------------------------------------------------------

    @plex.subcommand(description="Server stats, with pages for movies and TV")
    async def stats(
        self,
        interaction: nextcord.Interaction,
        days: int = nextcord.SlashOption(
            description="How many days back (default 30)",
            required=False,
            min_value=1,
            max_value=3650,
        ),
    ):
        await interaction.response.defer()
        days = days or to_int(config.get("defaults", "time_range"), 30)
        *responses, libraries_r = await asyncio.gather(
            *(
                self.tautulli.get_home_stats(
                    params={"stat_id": stat_id, "time_range": days, **params}
                )
                for stat_id, params in _STATS.items()
            ),
            self.tautulli.get_libraries_table(),
        )
        stats = {
            stat_id: self._rows(response)
            for stat_id, response in zip(_STATS, responses, strict=True)
        }
        if all(rows is None for rows in stats.values()):
            await service_down("Tautulli").send(
                interaction, ephemeral=True, replace_placeholder=True
            )
            return
        stats = {stat_id: rows or [] for stat_id, rows in stats.items()}
        libraries = []
        if Tautulli.check_response(libraries_r):
            libraries = (Tautulli.get_response_data(libraries_r, {}) or {}).get("data") or []
        movies, shows = stats["popular_movies"], stats["popular_tv"]
        ignored = ignored_usernames()
        users = [row for row in stats["top_users"] if plex_username(row) not in ignored]
        strip = await fetch_sectioned_strip(
            self.tautulli,
            [
                ("MOVIES", Colour.MOVIE, _poster_keys(movies[:_TEASER])),
                ("TV", Colour.TV, _poster_keys(shows[:_TEASER])),
            ],
        )

        async def media_page(kind: str, rows: list):
            strip = await _poster_strip(self.tautulli, rows)
            return media_card(kind, stats, libraries, days=days, strip=strip), strip

        lazy = {
            "Movies": partial(media_page, "movie", movies),
            "TV": partial(media_page, "show", shows),
        }
        charts = self.bot.get_cog("Visualizations")  # the Activity page's chart lives there
        if charts:
            lazy["Activity"] = partial(charts.activity_page, min(days, _ACTIVITY_DAYS))
        top_avatar = viewer_avatar(self.bot, users[0]) if users else None
        view = StatsView(
            {
                "Overview": (overview_card(stats, libraries, days=days, strip=strip), strip),
                "Users": (users_card(users, name=self._mention, avatar=top_avatar), None),
            },
            lazy=lazy,
        )
        view.message = bot_token_handle(interaction, await view.show("Overview").send(interaction))

    # --- /plex history -----------------------------------------------------------

    @plex.subcommand(description="Recent plays on the server, or one person's")
    async def history(
        self,
        interaction: nextcord.Interaction,
        user: str = nextcord.SlashOption(
            description="Whose history (default: everyone)",
            required=False,
            autocomplete=True,
            max_length=100,
        ),
    ):
        await interaction.response.defer()
        person = None
        length, filters = _HISTORY_ROWS + 25, {}  # room for ignored users' plays
        if user:
            person, ok = await self.users.resolve(interaction, user)
            if not ok:
                return
            length, filters = _HISTORY_ROWS, {"user_id": person.get("user_id")}
        response = await self.tautulli.get_latest_history(length, **filters)
        if not Tautulli.check_response(response):
            await service_down("Tautulli").send(
                interaction, ephemeral=True, replace_placeholder=True
            )
            return
        ignored = ignored_usernames()
        rows = [
            row
            for row in Tautulli.get_response_data(response, {}).get("data") or []
            if plex_username(row) not in ignored
        ][:_HISTORY_ROWS]
        if not rows:
            who = f"**{self._mention(person)}** hasn't" if person else "Nobody has"
            await empty_state(f"{who} watched anything yet.").send(interaction)
            return
        strip = await _poster_strip(self.tautulli, rows)
        embed = history_card(rows, name=self._mention, person=person, strip=strip)
        if person:
            embed.set_author(
                name=truncate(self._name(person), Limits.AUTHOR),
                icon_url=viewer_avatar(self.bot, person) or None,
            )
        await Reply([embed], [strip] if strip else []).send(interaction)

    @history.on_autocomplete("user")
    async def _history_user_autocomplete(self, interaction: nextcord.Interaction, user: str):
        await interaction.response.send_autocomplete(await self.users.choices(user))

    # --- /plex hot ---------------------------------------------------------------

    @plex.subcommand(
        description="What's been popular lately: trending titles, binges, new hits, awards"
    )
    async def hot(
        self,
        interaction: nextcord.Interaction,
        days: int = nextcord.SlashOption(
            description="How many days back (default 7)",
            required=False,
            min_value=1,
            max_value=365,
        ),
    ):
        await interaction.response.defer()
        days = days or 7
        # Compute window_start once so plays and recently_added share the exact cutoff across midnight.
        since = await play_history.window_start(self.tautulli, days)
        plays, recent_r = await asyncio.gather(
            play_history.plays_between(self.tautulli, since),
            self.tautulli.get_recently_added(count=50),
        )
        if plays is None:
            await service_down("Tautulli").send(
                interaction, ephemeral=True, replace_placeholder=True
            )
            return
        if not any(row.get("media_type") in _VIDEO_KINDS for _started, row in plays):
            await empty_state(
                f"Nobody's watched anything in the last {plural(days, 'day')}."
            ).send(interaction)
            return
        cutoff = since.timestamp()
        recent = []
        if Tautulli.check_response(recent_r):
            added = (Tautulli.get_response_data(recent_r, {}) or {}).get("recently_added") or []
            recent = [item for item in added if to_int(item.get("added_at")) >= cutoff]
        # Names come from Discord's cache and map.json, which only the event loop's thread may read.
        mentions = {
            username: self._mention(row)
            for username, row in {plex_username(row): row for _started, row in plays}.items()
        }
        summary = await asyncio.to_thread(
            hot_summary, plays, recent, days=days, name=lambda row: mentions[plex_username(row)]
        )
        strip = await _poster_strip(self.tautulli, summary.posters)
        await Reply([hot_card(summary, days=days, strip=strip)], [strip] if strip else []).send(
            interaction
        )


def setup(bot):
    bot.add_cog(PlexStats(bot))

"""Shared test fakes: Tautulli session payloads and nextcord dispatch helpers."""

import asyncio
import contextlib
import io
from datetime import datetime
from types import SimpleNamespace

import aiohttp
import nextcord
from nextcord.ext import commands
from PIL import Image

from plexbot.tautulli_wrapper import Tautulli

MOVIE_PLAYING = {
    "session_id": "abc",
    "session_key": "1",
    "media_type": "movie",
    "state": "playing",
    "friendly_name": "Alice",
    "username": "alice",
    "user_thumb": "https://plex.tv/users/1/avatar",
    "title": "The Matrix",
    "full_title": "The Matrix",
    "year": "1999",
    "rating_key": "101",
    "thumb": "/library/metadata/101/thumb/1",
    "art": "/library/metadata/101/art/1",
    "bif_thumb": "/library/parts/55/indexes/sd/600000",
    "indexes": 1,
    "view_offset": "600000",
    "duration": "8160000",
    "transcode_decision": "direct play",
    "video_decision": "direct play",
    "audio_decision": "direct play",
    "video_full_resolution": "1080p",
    "stream_video_full_resolution": "1080p",
    "video_codec": "h264",
    "audio_codec": "eac3",
    "audio_channel_layout": "5.1(side)",
    "player": "Living Room",
    "product": "Plex for Roku",
    "platform": "Roku",
    "location": "lan",
    "bandwidth": "12000",
}

EPISODE_PAUSED = {
    "session_id": "def",
    "session_key": "2",
    "media_type": "episode",
    "state": "paused",
    "friendly_name": "Bob",
    "username": "bob",
    "user_thumb": "",
    "title": "Hello, Ms. Cobel",
    "grandparent_title": "Severance",
    "parent_media_index": "1",
    "media_index": "2",
    "year": "2022",
    "rating_key": "202",
    "thumb": "/library/metadata/202/thumb/1",
    "grandparent_thumb": "/library/metadata/200/thumb/1",
    "art": "/library/metadata/200/art/1",
    "bif_thumb": "",
    "indexes": 0,
    "view_offset": "100000",
    "duration": "3000000",
    "transcode_decision": "transcode",
    "video_decision": "transcode",
    "audio_decision": "copy",
    "video_full_resolution": "4k",
    "stream_video_full_resolution": "1080p",
    "video_codec": "hevc",
    "audio_codec": "truehd",
    "audio_channel_layout": "7.1",
    "subtitle_codec": "srt",
    "subtitle_language": "English",
    "subtitle_decision": "burn",
    "player": "Bob's iPhone",
    "product": "Plex for iOS",
    "platform": "iOS",
    "location": "wan",
    "bandwidth": "8000",
}

TRACK_PLAYING = {
    "session_id": "ghi",
    "media_type": "track",
    "state": "playing",
    "friendly_name": "Cara",
    "username": "cara",
    "title": "Bye Bye Bye",
    "grandparent_title": "*NSYNC",
    "parent_thumb": "/library/metadata/300/thumb/1",
    "thumb": "/library/metadata/301/thumb/1",
    "view_offset": "60000",
    "duration": "200000",
    "transcode_decision": "direct play",
    "audio_codec": "flac",
    "audio_channel_layout": "stereo",
    "player": "Desktop",
    "location": "lan",
}

LIVE_TV = {
    "session_id": "jkl",
    "media_type": "clip",
    "state": "playing",
    "username": "dan",
    "title": "News at Ten",
    "view_offset": "0",
    "duration": "0",
    "thumb": "",
    "transcode_decision": "",
    "location": "wan",
}

MARKDOWN_TITLE = dict(
    MOVIE_PLAYING, session_id="mno", friendly_name="_eve_", title="**Bold** _Live_"
)


def many_sessions(n: int) -> list:
    return [
        dict(
            MOVIE_PLAYING,
            session_id=f"s{i}",
            friendly_name=f"User {i}",
            username=f"user{i}",
            title=f"Film {i}",
        )
        for i in range(n)
    ]


GUILD_ID = 123
MESSAGE_ID = 5555


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (20, 30), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


class FakeTautulli:
    """Stands in for tautulli_wrapper.Tautulli; responses use Tautulli's envelope."""

    tautulli_ip, use_https, api_key = "host:8181", False, "key"

    def __init__(self, sessions=None, reachable=True):
        self.sessions = list(sessions or [])
        self.reachable = reachable
        self.terminated = []
        self.history = []
        self.history_reachable = True
        self.history_calls = []
        self._pms_identifier = None
        self._zone = None

        # Library data for the media commands: metadata by rating key, plus per-item stats.
        self.metadata = {}
        self.user_stats = {}
        self.watch_time = {}
        self.libraries = []
        self.library_items = {}  # section_id -> rows
        self.recently_added = []
        self.recent_calls = []

        # Stats data: home stats by stat_id, library tables, users and settings.
        self.home_stats = {}
        self.home_stats_calls = []
        self.libraries_table = []
        self.users = []
        self.settings = {"default_timezone": "UTC"}

    def _ok(self, data):
        return {"response": {"result": "success", "data": data}} if self.reachable else None

    async def get_activity(self):
        bandwidth = sum(int(s.get("bandwidth") or 0) for s in self.sessions)
        return self._ok(
            {
                "sessions": self.sessions,
                "stream_count": len(self.sessions),
                "total_bandwidth": bandwidth,
            }
        )

    async def get_server_info(self):
        return self._ok(
            {
                "pms_identifier": "srv1",
                "pms_name": "Home",
                "pms_version": "1.41.0",
                "pms_platform": "Linux",
                "pms_plexpass": 1,
            }
        )

    async def get_history(self, params=None):
        self.history_calls.append(params)
        if not self.history_reachable:
            return None
        rows = self.history
        if params and "start" in params:  # a paged request (Tautulli.get_history_rows)
            rows = rows[params["start"] : params["start"] + params["length"]]
        return self._ok({"data": rows})

    get_history_rows = Tautulli.get_history_rows
    get_latest_history = Tautulli.get_latest_history
    get_library_media_rows = Tautulli.get_library_media_rows
    _all_rows = Tautulli._all_rows
    server_id = Tautulli.server_id
    server_timezone = Tautulli.server_timezone
    check_response = staticmethod(Tautulli.check_response)
    get_response_data = staticmethod(Tautulli.get_response_data)

    async def terminate_session(self, session_key=None, session_id=None, message=None):
        self.terminated.append((session_id, message))
        self.sessions = [s for s in self.sessions if s.get("session_id") != session_id]
        return 200

    async def get_metadata(self, rating_key):
        if self.reachable and str(rating_key) not in self.metadata:
            return {
                "response": {
                    "result": "error",
                    "message": "Unable to retrieve metadata.",
                    "data": {},
                }
            }
        return self._ok(self.metadata.get(str(rating_key)))

    async def get_item_user_stats(self, rating_key, params=None):
        return self._ok(self.user_stats.get(str(rating_key), []))

    async def get_item_watch_time_stats(self, rating_key, params=None):
        return self._ok(self.watch_time.get(str(rating_key), []))

    async def get_libraries(self):
        return self._ok(self.libraries)

    async def get_library_media_info(
        self, section_id=None, search=None, length=50, start=0, **kwargs
    ):
        rows = self.library_items.get(str(section_id), [])
        if search:
            rows = [r for r in rows if search.lower() in r.get("title", "").lower()]
        return self._ok({"data": rows[start : start + length]})

    async def get_home_stats(self, params=None):
        self.home_stats_calls.append(params)
        return self._ok({"rows": self.home_stats.get(params["stat_id"], [])})

    async def get_libraries_table(self):
        return self._ok({"data": self.libraries_table})

    async def get_users(self):
        return self._ok(self.users)

    async def get_settings(self):
        return self._ok(self.settings)

    async def get_recently_added(self, count, media_type=None):
        self.recent_calls.append((count, media_type))
        return self._ok({"recently_added": self.recently_added[:count]})


class FakeTMDB:
    """Stands in for tautulli_wrapper.TMDB: answers by (kind, tmdb id), or None when down."""

    def __init__(self, titles=None, pages=None, shows=None, reachable=True):
        self.titles, self.pages, self.shows = titles or {}, pages or {}, shows or {}
        self.reachable = reachable
        self.calls = []

    async def title(self, kind, tmdb_id):
        self.calls.append(("title", kind, tmdb_id))
        return self.titles.get((kind, tmdb_id)) if self.reachable else None

    async def recommendations(self, kind, tmdb_id, page=2):
        self.calls.append(("recommendations", kind, tmdb_id))
        return self.pages.get((kind, tmdb_id), []) if self.reachable else None

    async def show(self, tmdb_id):
        self.calls.append(("show", tmdb_id))
        return self.shows.get(tmdb_id) if self.reachable else None

    async def close(self):
        pass


class FakeSonarr:
    """Stands in for tautulli_wrapper.Sonarr: the calendar's episodes, or None when down."""

    def __init__(self, items=None, reachable=True):
        self.items, self.reachable = list(items or []), reachable
        self.calls = []

    async def calendar(self, start, end):
        self.calls.append((start, end))
        return self.items if self.reachable else None

    async def close(self):
        pass


class FakeRadarr(FakeSonarr):
    """Stands in for tautulli_wrapper.Radarr: movies with a release from start to end."""

    async def calendar(self, start, end):
        movies = await super().calendar(start, end)
        if movies is None:
            return None
        return [
            movie
            for movie in movies
            if any(
                start <= datetime.fromisoformat(movie[field]) <= end
                for field in ("inCinemas", "digitalRelease", "physicalRelease")
                if movie.get(field)
            )
        ]


class FakeHTTPSession:
    """Stands in for an aiohttp session: answers each get() with the next (status, json body)."""

    closed = False

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    @contextlib.asynccontextmanager
    async def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        status, body = self.answers.pop(0)
        response = SimpleNamespace(status=status, json=lambda: _resolved(body))

        def raise_for_status():
            if status >= 400:
                raise aiohttp.ClientResponseError(None, (), status=status)

        response.raise_for_status = raise_for_status
        yield response


async def _resolved(value):
    return value


def patch_images(monkeypatch):
    """Make every Plex image fetch return a tiny valid PNG instead of hitting the network."""

    async def fake_image(self, key, width=300, height=450):
        return _png() if key else None

    monkeypatch.setattr(FakeTautulli, "get_image", fake_image, raising=False)


class FakeMessage:
    def __init__(self, recorder, message_id=MESSAGE_ID):
        self.id = message_id
        self.recorder = recorder

    async def edit(self, **kwargs):
        self.recorder.calls.append(("message.edit", kwargs))


class Recorder:
    """Replaces Discord-facing interaction methods and records what the bot sent."""

    def __init__(self, monkeypatch):
        self.calls = []
        recorder = self

        async def defer(self, *, ephemeral=False, with_message=False):
            recorder.calls.append(
                ("defer", {"ephemeral": ephemeral, "with_message": with_message})
            )

        def is_done(self):
            return any(
                kind in ("defer", "send_message", "edit_message", "send_modal")
                for kind, _ in recorder.calls
            )

        async def send_message(self, content=None, **kwargs):
            recorder.calls.append(("send_message", dict(kwargs, content=content)))
            return nextcord.PartialInteractionMessage(self._parent)  # as nextcord returns

        async def edit_message(self, **kwargs):
            recorder.calls.append(("edit_message", kwargs))

        async def send_modal(self, modal):
            recorder.calls.append(("send_modal", {"modal": modal}))

        async def edit_original_message(self, **kwargs):
            recorder.calls.append(("edit_original_message", kwargs))

        async def delete_original_message(self, **kwargs):
            recorder.calls.append(("delete_original_message", {}))

        async def clicked_message_edit(self, **kwargs):
            recorder.calls.append(("clicked_message.edit", dict(kwargs, message=self)))

        class Followup:
            async def send(self, content=None, **kwargs):
                recorder.calls.append(("followup", dict(kwargs, content=content)))
                return FakeMessage(recorder, message_id=6666)

        monkeypatch.setattr(nextcord.InteractionResponse, "defer", defer)
        monkeypatch.setattr(nextcord.InteractionResponse, "is_done", is_done)
        monkeypatch.setattr(nextcord.InteractionResponse, "send_message", send_message)
        monkeypatch.setattr(nextcord.InteractionResponse, "edit_message", edit_message)
        monkeypatch.setattr(nextcord.InteractionResponse, "send_modal", send_modal)
        monkeypatch.setattr(nextcord.Interaction, "edit_original_message", edit_original_message)
        monkeypatch.setattr(
            nextcord.Interaction, "delete_original_message", delete_original_message
        )
        monkeypatch.setattr(nextcord.Message, "edit", clicked_message_edit)
        monkeypatch.setattr(nextcord.Interaction, "followup", property(lambda self: Followup()))

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def last(self, kind):
        return next(kwargs for k, kwargs in reversed(self.calls) if k == kind)


def build_cog_bot(cog_class, tautulli, *, items=None, tmdb=None, sonarr=None, radarr=None):
    """A PlexBot with `cog_class` loaded and any background loops stopped, without connecting."""
    from plexbot.bot import PlexBot, SharedResources, install_slash_groups
    from plexbot.media_cache import MediaCache

    resources = SharedResources(tautulli=tautulli, tmdb=tmdb, sonarr=sonarr, radarr=radarr)
    if items is not None:
        cache = MediaCache(tautulli)
        cache.media_items = {str(item["rating_key"]): item for item in items}
        cache.last_updated = datetime.now()
        resources.media_cache = cache
    bot = PlexBot(
        command_prefix=commands.when_mentioned,
        intents=nextcord.Intents.default(),
        help_command=None,
        default_guild_ids=[GUILD_ID],
    )
    bot.shared_resources = resources
    bot._connection.application_id = 999
    install_slash_groups(bot)
    cog = cog_class(bot)
    for loop_name in ("status_task", "move_top_roles"):
        loop = getattr(cog, loop_name, None)
        if loop is not None:
            loop.cancel()
    bot.add_cog(cog)
    return bot, cog


def build_bot(tautulli):
    """A PlexBot with ServerCommands loaded the way setup_hook does, without connecting."""
    from plexbot.cogs.server_commands import ServerCommands

    return build_cog_bot(ServerCommands, tautulli)


def build_media_bot(tautulli, items=(), tmdb=None):
    """A PlexBot with MediaCommands loaded."""
    from plexbot.cogs.media_commands import MediaCommands

    return build_cog_bot(MediaCommands, tautulli, items=items, tmdb=tmdb)


def build_upcoming_bot(tautulli, tmdb, items=(), sonarr=None, radarr=None):
    """A PlexBot with Upcoming loaded."""
    from plexbot.cogs.upcoming import Upcoming

    return build_cog_bot(
        Upcoming, tautulli, items=items, tmdb=tmdb, sonarr=sonarr, radarr=radarr
    )


def build_wrapped_bot(tautulli, items=()):
    """A PlexBot with only Wrapped loaded: it reads plays without the charts cog."""
    from plexbot.cogs.wrapped import Wrapped

    return build_cog_bot(Wrapped, tautulli, items=items)


def build_stats_bot(tautulli):
    """A PlexBot with PlexStats loaded."""
    from plexbot.cogs.plex_stats import PlexStats

    return build_cog_bot(PlexStats, tautulli)


def interaction(bot, **kwargs):
    """A component-style interaction from user 42; good enough for slash command bodies too."""
    return nextcord.Interaction(data=component_payload("cmd", **kwargs), state=bot._connection)


def member_payload(user_id=42, permissions="0", roles=()):
    return {
        "user": {
            "id": str(user_id),
            "username": f"user{user_id}",
            "discriminator": "0",
            "avatar": None,
        },
        "roles": [str(r) for r in roles],
        "joined_at": "2020-01-01T00:00:00+00:00",
        "deaf": False,
        "mute": False,
        "permissions": permissions,
        "flags": 0,
    }


def component_payload(
    custom_id, *, component_type=2, values=None, member=None, message_id=MESSAGE_ID
):
    """A button (type 2) or select (type 3) click as Discord sends it over the gateway."""
    data = {"custom_id": custom_id, "component_type": component_type}
    if values is not None:
        data["values"] = values
    return {
        "id": "1",
        "application_id": "999",
        "type": 3,
        "token": "tok",
        "version": 1,
        "guild_id": str(GUILD_ID),
        "channel_id": "777",
        "locale": "en-US",
        "app_permissions": "0",
        "entitlements": [],
        "authorizing_integration_owners": {},
        "member": member or member_payload(),
        "message": {
            "id": str(message_id),
            "channel_id": "777",
            "type": 0,
            "content": "",
            "author": {"id": "999", "username": "bot", "discriminator": "0", "avatar": None},
            "attachments": [],
            "embeds": [],
            "mentions": [],
            "mention_roles": [],
            "pinned": False,
            "mention_everyone": False,
            "tts": False,
            "timestamp": "2026-10-14T00:00:00+00:00",
            "edited_timestamp": None,
            "flags": 0,
            "components": [],
        },
        "data": data,
    }


async def settle():
    """Let nextcord's dispatched view/modal callback tasks run."""
    for _ in range(5):
        await asyncio.sleep(0.01)


def permissions_user(admin=False, user_id=42, role_ids=()):
    return SimpleNamespace(
        id=user_id,
        roles=[SimpleNamespace(id=r) for r in role_ids],
        guild_permissions=SimpleNamespace(administrator=admin),
    )

"""The bot itself: logging, shared resources, cog loading and startup. `python -m plexbot` calls main()."""

import asyncio
import contextlib
import logging
import sys
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

import nextcord
from nextcord.ext import commands

from plexbot.config import config, parse_server_id
from plexbot.errors import ErrorHandler
from plexbot.media_cache import MediaCache
from plexbot.slash_commands import SlashGroups, admin_check
from plexbot.tautulli_wrapper import TMDB, Radarr, Sonarr, Tautulli
from plexbot.ui.format import is_truthy
from plexbot.ui.theme import Emoji
from plexbot.utilities import RedactSecrets
from plexbot.version import bot_version

logger = logging.getLogger("plexbot")
_logging_configured = False


def configure_logging() -> None:
    """Attach console and rotating file handlers with secret redaction. Safe to call repeatedly."""
    global _logging_configured
    if _logging_configured:
        return
    handlers = [
        logging.StreamHandler(),
        # Capped so `/plexadmin logs` can always upload the full file within Discord's 10 MB
        # limit alongside a matches file that is at most as large.
        RotatingFileHandler("plexbot.log", maxBytes=4_000_000, backupCount=3, encoding="utf-8"),
    ]
    redactor = RedactSecrets()
    for handler in handlers:
        handler.addFilter(redactor)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )
    _logging_configured = True


async def check_tautulli(tautulli: Tautulli) -> None:
    """Log whether Tautulli answers. Run in the background: an unreachable one takes up to 30 s to fail."""
    response = await tautulli.get_server_info()
    if Tautulli.check_response(response):
        server_name = Tautulli.get_response_data(response, {}).get("pms_name", "Unknown")
        logger.info(f"Tautulli connection established to server: {server_name}")
    else:
        logger.error("Tautulli connection test failed. Please check your API key and host settings.")


@dataclass
class SharedResources:
    """The API clients and library cache every cog shares; None for a service that isn't set up."""

    tautulli: Optional[Tautulli] = None
    media_cache: Optional[MediaCache] = None
    tmdb: Optional[TMDB] = None
    sonarr: Optional[Sonarr] = None
    radarr: Optional[Radarr] = None


async def initialize_resources() -> SharedResources:
    """Initialize shared resources that require async initialization."""
    logger.info("Initializing Tautulli client...")
    tautulli_ip = config.get("tautulli", "ip")
    tautulli_apikey = config.get("tautulli", "apikey")
    tautulli_https = config.get("tautulli", "use_https")
    # Each client opens its shared HTTP session on its first request.
    tautulli = Tautulli(api_key=tautulli_apikey, tautulli_ip=tautulli_ip, use_https=tautulli_https)
    resources = SharedResources(tautulli=tautulli)

    tmdb_api_key = config.get("tmdb", "apikey")
    if tmdb_api_key:
        logger.info("Initializing TMDB client...")
        resources.tmdb = TMDB(api_key=tmdb_api_key)
    else:
        logger.info("No TMDB API key provided, TMDB features will be disabled.")

    for client in (Sonarr, Radarr):
        name = client.__name__.lower()
        url, key = config.get(name, "url"), config.get(name, "apikey")
        if url and key:
            setattr(resources, name, client(url, key))
        elif url or key:
            logger.warning(
                f"{client.__name__} needs both {name}.url and {name}.apikey; /plex upcoming won't use it."
            )

    logger.info("Initializing media cache...")
    media_cache_path = config.get("cache", "media_cache_path")
    cache_update_interval = config.get("cache", "update_interval")
    media_cache = MediaCache(
        tautulli, cache_file_path=media_cache_path, update_interval=cache_update_interval
    )
    await media_cache.initialize()
    resources.media_cache = media_cache

    return resources


def cog_names() -> list[str]:
    """Every module in the cogs directory, as an importable name."""
    # Beside this file, not the working directory: in Docker the bot runs from its /data volume.
    cog_files = sorted((Path(__file__).parent / "cogs").glob("*.py"))
    return [f"plexbot.cogs.{path.stem}" for path in cog_files if not path.name.startswith("_")]


def load_cogs(bot):
    """Load every cog in the cogs directory."""
    for cog_name in cog_names():
        try:
            bot.load_extension(cog_name)
            logger.info(f"Loaded cog: {cog_name}")
        except Exception as e:
            logger.exception(f"Failed to load cog {cog_name}: {e}")


PLEX_EMOJI = Path(__file__).resolve().parent.parent / "assets" / "emoji" / "plex.png"


async def install_plex_emoji(bot) -> None:
    """Use the bot's :plex: emoji, uploading it the first time. It's an application emoji: it belongs
    to the bot rather than a server, so it shows in every server and needs no permissions."""
    await bot.wait_until_ready()  # the application id arrives with the first connection
    try:
        emoji = next((e for e in await bot.fetch_application_emojis() if e.name == "plex"), None)
        if emoji is None:
            emoji = await bot.create_application_emoji(name="plex", image=PLEX_EMOJI.read_bytes())
            logger.info("Uploaded the :plex: emoji to the bot's application.")
        Emoji.PLEX = str(emoji)
    except (nextcord.HTTPException, OSError) as exc:
        logger.warning(f'No :plex: emoji, so replies say "Plex Media Server" instead: {exc}')


def install_slash_groups(bot) -> None:
    """Add the cog owning the /plex and /plexadmin roots.

    Subcommands bind to their own cogs when those are instantiated, so this can run
    before or after load_cogs; being a cog is what keeps the groups registered
    across nextcord's READY state reset and every reconnect.
    """
    bot.add_cog(SlashGroups())
    bot.add_application_command_check(admin_check)


class PlexBot(commands.Bot):
    """Bot subclass that owns one-time async initialization and graceful teardown.

    All setup lives in ``setup_hook`` rather than ``on_ready`` because ``on_ready``
    can fire multiple times (on every gateway reconnect/resume); doing heavy
    initialization there would re-create clients, leak aiohttp sessions, and
    re-populate the media cache on every reconnect.
    """

    async def setup_hook(self) -> None:
        """One-time async initialization. Invoked explicitly from start() below,
        because nextcord — unlike discord.py — never calls setup_hook() itself."""
        self.shared_resources = await initialize_resources()
        logger.info("Shared resources initialized")
        install_slash_groups(self)
        load_cogs(self)
        self._emoji_task = asyncio.create_task(install_plex_emoji(self))
        self._tautulli_check = asyncio.create_task(check_tautulli(self.shared_resources.tautulli))

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.shared_resources = SharedResources()
        self._shut_down = asyncio.Event()  # set once close() has closed everything

    async def start(self, *args, **kwargs) -> None:
        # nextcord (unlike discord.py) never invokes setup_hook(); call it
        # ourselves so shared resources + cogs initialize once before connecting.
        await self.setup_hook()
        try:
            await super().start(*args, **kwargs)
        finally:
            if self.is_closed():
                # On SIGTERM (docker stop) nextcord runs close() as a task, and run() cancels tasks
                # 0.1 s after this returns: let close() finish closing HTTP sessions first, bounded
                # so a hung close can't outlast Docker's 10 s grace period.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._shut_down.wait(), timeout=5)

    async def on_error(self, event_method: str, *args, **kwargs) -> None:
        """Log exceptions from event handlers, such as the command sync on connect.

        nextcord's default prints them to stderr, so they never reach plexbot.log.
        Called from inside the failing handler's except block, so the traceback is live.
        """
        logger.exception(f"Unhandled exception in {event_method}")

    async def close(self) -> None:
        """Shut down the gateway first, then close shared aiohttp sessions.

        super().close() unloads the cogs (cancelling background loops like
        ServerCommands.status_task via cog_unload) and stops the gateway before we
        close the shared Tautulli/TMDB sessions here, so we don't tear those sessions
        down while a task is still mid-request — which would otherwise error or
        silently re-open a new, never-closed session via Tautulli._ensure_session().
        """
        try:
            await super().close()

            logger.info("Closing shared resources...")
            for name in ("media_cache", "tautulli", "tmdb", "sonarr", "radarr"):
                client = getattr(self.shared_resources, name)
                if client is not None:
                    try:
                        await client.close()
                    except Exception as e:
                        logger.exception(f"Error closing {name} client during shutdown: {e}")
        finally:
            self._shut_down.set()


def main():
    """Main entry point for the bot."""
    configure_logging()
    logger.info(f"Starting PlexBot {bot_version()}...")

    if not config.initialize():
        logger.error("Failed to load the configuration; see the errors above.")
        return

    log_level = str(config.get("core", "log_level")).upper()
    if log_level not in logging.getLevelNamesMapping():
        logger.warning(f"Unknown core.log_level {log_level!r}; using INFO.")
        log_level = "INFO"
    # Bot loggers only: DEBUG on the root would flood the log with nextcord's gateway chatter.
    logging.getLogger("plexbot").setLevel(log_level)

    token = config.get("core", "token")  # initialize() refused a blank one

    intents = nextcord.Intents.default()
    intents.members = True
    # Message content (privileged) only serves the old prefix commands' redirect. Without it,
    # Discord still sends the text of messages that mention the bot, so "@PlexBot status" works.
    legacy = is_truthy(config.get("core", "legacy_text_commands"))
    intents.message_content = legacy
    bot_prefix = config.get("core", "prefix")

    # Register slash commands to the configured server: guild commands update
    # instantly, whereas global ones can take up to an hour to appear.
    try:
        server_id = parse_server_id(config.get("discord", "server_id"))
    except ValueError as error:
        logger.error(error)
        return
    if server_id:
        guild_ids = [server_id]
        logger.info(f"Slash commands will register to server {server_id}.")
    else:
        guild_ids = None
        logger.info(
            "No discord.server_id set; slash commands register globally (may take up to an hour)."
        )
        if not config.get("discord", "admin_ids"):
            logger.warning(
                "Neither discord.server_id nor discord.admin_ids is set, so nobody can use /plexadmin."
            )

    prefix = (
        commands.when_mentioned_or(bot_prefix, bot_prefix.title())
        if legacy
        else commands.when_mentioned
    )
    nextcord.VoiceClient.warn_nacl = False  # the bot never joins voice, so PyNaCl's absence isn't news
    bot = PlexBot(
        command_prefix=prefix,
        intents=intents,
        help_command=None,
        default_guild_ids=guild_ids,
    )

    error_handler = ErrorHandler(bot)
    error_handler.setup()
    logger.info("Error handler initialized.")

    @bot.event
    async def on_ready():
        """Triggered whenever the gateway (re)connects. Keep this idempotent and cheap."""
        logger.info(f"Logged in as {bot.user} (ID: {bot.user.id})")
        logger.info(f"PlexBot is now ready to serve {len(bot.guilds)} servers")

    try:
        bot.run(token)
    except KeyboardInterrupt:
        logger.info("Bot shutdown requested by user.")
    except Exception as e:
        logger.exception(f"Failed to run the bot: {e}")
        # Non-zero exit so systemd's Restart=on-failure (and Docker's restart policy) bring it back.
        sys.exit(1)

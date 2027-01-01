"""Guards for our nextcord UI classes (views, modals, selects).

nextcord calls many methods on these classes itself, so a subclass method that
reuses one of their names silently replaces it. WatchersView.refresh() did exactly
that: nextcord calls View.refresh(components) whenever a message with buttons is
edited, got ours (no arguments) instead, and the TypeError took down the bot.
"""

import asyncio
import importlib
import inspect
import pkgutil

import nextcord
import pytest
from fakes import FakeTautulli
from nextcord.ext import commands

from plexbot import cogs, errors, media_details
from plexbot.bot import PlexBot, SharedResources
from plexbot.cogs.media_commands import MediaCommands, RecentView
from plexbot.cogs.server_commands import ServerCommands, StreamDetailsSelect, WatchersView
from plexbot.cogs.utility_commands import HelpEntry, HelpView
from plexbot.cogs.visualizations import (
    ChartKindSelect,
    ChartView,
    ChartViewerSelect,
    Visualizations,
)
from plexbot.media_details import MediaDetails, MoreLikeThisSelect

# Methods nextcord documents as meant to be overridden.
OVERRIDABLE_HOOKS = {"callback", "interaction_check", "on_timeout", "on_error"}
UI_BASES = (nextcord.ui.View, nextcord.ui.Modal, nextcord.ui.Item)


def _our_ui_classes():
    modules = [errors, media_details] + [
        importlib.import_module(f"plexbot.cogs.{info.name}")
        for info in pkgutil.iter_modules(cogs.__path__)
    ]
    return [
        obj
        for module in modules
        for obj in vars(module).values()
        if inspect.isclass(obj)
        and issubclass(obj, UI_BASES)
        and obj.__module__ == module.__name__
    ]


def test_finds_our_ui_classes():
    names = {cls.__name__ for cls in _our_ui_classes()}
    expected = {
        "AutoSelect",
        "CacheView",
        "ChartKindSelect",
        "ChartView",
        "ChartViewerSelect",
        "DownloadsView",
        "HelpCategorySelect",
        "LoggedView",
        "MoreLikeThisSelect",
        "RandomView",
        "RecentDetailsSelect",
        "RecentView",
        "RecommendationView",
        "StatusView",
        "StopStreamModal",
        "StreamDetailView",
        "StreamDetailsSelect",
        "WatchersView",
    }
    assert expected <= names


@pytest.mark.parametrize("cls", _our_ui_classes(), ids=lambda cls: cls.__name__)
def test_ui_class_does_not_replace_nextcord_methods(cls):
    nextcord_bases = [base for base in cls.__mro__ if base.__module__.startswith("nextcord")]
    for name in vars(cls):
        if name.startswith("__") or name in OVERRIDABLE_HOOKS:
            continue
        clashes = [base.__name__ for base in nextcord_bases if name in vars(base)]
        assert not clashes, f"{cls.__name__}.{name} replaces nextcord's {clashes[0]}.{name}"


def _custom_ids(view):
    return [
        component.get("custom_id")
        for row in view.to_components()
        for component in row["components"]
    ]


def test_selects_send_a_custom_id():
    """Every StringSelect subclass generates a unique custom_id via AutoSelect."""

    async def run():
        bot = PlexBot(
            command_prefix=commands.when_mentioned,
            intents=nextcord.Intents.default(),
            help_command=None,
        )
        bot.shared_resources = SharedResources(tautulli=FakeTautulli([]))
        help_view = HelpView([HelpEntry("/plex status", "Server health", "watching")])
        watchers_view = WatchersView(object.__new__(ServerCommands), [])
        watchers_view.add_item(StreamDetailsSelect({"Alice - The Matrix": "abc"}))
        recent_view = RecentView(
            object.__new__(MediaCommands), [{"rating_key": "1", "title": "Heat"}]
        )
        more_view = errors.LoggedView()
        more_view.add_item(
            MoreLikeThisSelect(
                MediaDetails(bot, bot.shared_resources.tautulli),
                [{"rating_key": "1", "title": "Heat"}],
            )
        )
        chart_cog = Visualizations(bot)
        chart_view = ChartView(chart_cog, None, 30)
        chart_view.plays = []
        chart_view.add_item(ChartKindSelect("media"))
        chart_view.add_item(ChartViewerSelect(chart_view))
        return (
            _custom_ids(help_view)
            + _custom_ids(watchers_view)
            + _custom_ids(recent_view)
            + _custom_ids(more_view)
            + _custom_ids(chart_view)
        )

    ids = asyncio.run(run())
    assert len(ids) == 7  # 6 selects + WatchersView's Refresh button
    assert all(ids), ids
    assert len(set(ids)) == len(ids)


def test_editing_a_watchers_message_does_not_crash():
    """The crash path: nextcord re-syncs a tracked view when its message is edited."""

    async def run():
        bot = PlexBot(
            command_prefix=commands.when_mentioned,
            intents=nextcord.Intents.default(),
            help_command=None,
        )
        view = WatchersView(object.__new__(ServerCommands), [])
        bot._connection.store_view(view, 5555)
        assert bot._connection._view_store.is_message_tracked(5555)
        bot._connection._view_store.update_from_message(5555, view.to_components())
        assert [child.label for child in view.children] == ["Refresh"]

    asyncio.run(run())

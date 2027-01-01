"""/plex wrapped: a story of slides paged with buttons; your own is public, someone else's private."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fakes import (
    MESSAGE_ID,
    FakeTautulli,
    Recorder,
    build_wrapped_bot,
    component_payload,
    interaction,
    patch_images,
    settle,
)

from plexbot import utilities
from plexbot.cogs.wrapped import Wrapped, WrappedView
from plexbot.ui.images import Attachment
from plexbot.wrapped_year import wrap_year

USERS = [{"username": "sam", "friendly_name": "Sam", "user_id": 1},
         {"username": "alex", "friendly_name": "Alex", "user_id": 2}]


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    utilities.UserMappings._set_mappings([{"discord_id": "42", "plex_username": "sam"}])
    patch_images(monkeypatch)


def _row(user, month, day, *, movie=None, show=None, episode=1, seconds=3600):
    started = int(datetime(2026, month, day, 20, tzinfo=timezone.utc).timestamp())
    row = {"user": user, "friendly_name": user.title(), "started": started, "play_duration": seconds,
           "watched_status": 1}
    if movie:
        row.update(media_type="movie", rating_key=f"m-{movie}", title=movie, thumb=f"/t/{movie}")
    else:
        row.update(
            media_type="episode",
            rating_key=f"{show}-{episode}",
            title=f"Episode {episode}",
            grandparent_rating_key=f"s-{show}",
            grandparent_title=show,
            grandparent_thumb=f"/t/{show}",
        )
    return row


def _tautulli(rows=None):
    tautulli = FakeTautulli()
    tautulli.users = USERS
    tautulli.history = rows if rows is not None else (
        [_row("sam", 3, 2 + i, show="Cold Open", episode=i) for i in range(6)]
        + [_row("sam", 5, 1, movie="Night Ferry", seconds=7200), _row("sam", 9, 9, movie="Red Meridian")]
        + [_row("alex", 4, 1 + i, show="Cold Open", episode=i) for i in range(3)]
    )
    return tautulli


def _run(fn, tautulli):
    async def run():
        bot, cog = build_wrapped_bot(tautulli)
        return await fn(bot, cog)

    return asyncio.run(run())


def _open(user=None, year=2026):
    async def run(bot, cog):
        await Wrapped.wrapped.callback(cog, interaction(bot), user=user, year=year)
        return bot

    return run


def _edited_text(recorder):
    assert recorder.calls[0][1]["ephemeral"] is True
    return recorder.last("edit_original_message")["embeds"][0].description


def _private_text(recorder):
    """What replaced the public "Wrapping your year…" when there was no story."""
    assert recorder.kinds()[-2:] == ["delete_original_message", "followup"]
    sent = recorder.last("followup")
    assert sent["ephemeral"] is True
    return sent["embeds"][0].description


@pytest.mark.parametrize("user", [None, "Sam"])
def test_your_own_year_is_public(monkeypatch, user):
    recorder = Recorder(monkeypatch)
    _run(_open(user=user), _tautulli())
    kind, first = recorder.calls[0]
    assert kind == "send_message" and first["ephemeral"] is False
    assert first["embeds"][0].title == "Wrapping your year…"
    edit = recorder.last("edit_original_message")
    assert edit["embeds"] == []
    assert [file.filename for file in edit["files"]] == ["wrapped-1.jpg"]
    view = edit["view"]
    assert isinstance(view, WrappedView)
    assert view.page.label == f"1 / {len(view.slides)}"
    assert view.back.disabled and not view.next.disabled
    assert view.share not in view.children


def _click(recorder, *names, user=None):
    async def run(bot, cog):
        await _open(user=user)(bot, cog)
        view = recorder.last("edit_original_message")["view"]
        bot._connection.store_view(view, MESSAGE_ID)
        for name in names:
            bot._connection.parse_interaction_create(component_payload(getattr(view, name).custom_id))
            await settle()
        return view

    return run


def test_paging_moves_between_slides(monkeypatch):
    recorder = Recorder(monkeypatch)
    view = _run(_click(recorder, "next"), _tautulli())
    sent = recorder.last("edit_message")
    assert sent["file"].filename == "wrapped-2.jpg"
    assert view.page.label == f"2 / {len(view.slides)}"
    assert not view.back.disabled
    recorder.calls.clear()
    view = _run(_click(recorder, "next", "back"), _tautulli())
    assert recorder.last("edit_message")["file"].filename == "wrapped-1.jpg"
    assert view.back.disabled


def test_share_posts_the_summary_once(monkeypatch):
    recorder = Recorder(monkeypatch)
    rows = [_row("alex", 4, 1 + i, show="Cold Open", episode=i) for i in range(5)]
    view = _run(_click(recorder, "share", "share", user="alex"), _tautulli(rows))
    posts = [kwargs for kind, kwargs in recorder.calls if kind == "followup"]
    assert len(posts) == 1
    post = posts[0]
    assert post["ephemeral"] is False
    assert post["file"].filename == f"wrapped-{len(view.slides)}.jpg"
    assert "2026 on Plex" in post["content"]
    assert post["allowed_mentions"].users is False
    assert view.share.disabled and view.share.label == "Shared"


def test_unlinked_person_is_told_to_pick_a_user(monkeypatch):
    utilities.UserMappings._set_mappings([])
    recorder = Recorder(monkeypatch)
    _run(_open(), _tautulli())
    assert "aren't linked" in _edited_text(recorder)


def test_unknown_user(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(_open(user="nobody"), _tautulli())
    assert "No Plex user called" in _edited_text(recorder)


def test_someone_elses_year_is_private(monkeypatch):
    recorder = Recorder(monkeypatch)
    rows = [_row("alex", 4, 1 + i, show="Cold Open", episode=i) for i in range(5)]
    _run(_open(user="alex"), _tautulli(rows))
    view = recorder.last("edit_original_message")["view"]
    assert recorder.calls[0][1]["ephemeral"] is True
    assert view.share in view.children
    assert "Alex" in view.share_text


def test_a_poster_that_wont_load_uses_the_titles_current_one(monkeypatch):
    async def get_image(self, key, width=300, height=450, fallback=None):
        return None if key == "/t/Cold Open" else (key or "").encode() or None

    monkeypatch.setattr(FakeTautulli, "get_image", get_image)
    tautulli = _tautulli()
    tautulli.metadata = {"s-Cold Open": {"thumb": "/t/current"}}

    async def run(bot, cog):
        plays = await cog._year_plays(2026, timezone.utc, 2026)
        return await cog._posters(wrap_year(plays, "sam", {}.get, 2026))

    posters = _run(run, tautulli)
    assert posters["/t/Cold Open"] == b"/t/current"
    assert posters["/t/Night Ferry"] == b"/t/Night Ferry"


def test_a_slow_current_poster_lookup_is_given_up(monkeypatch):
    from plexbot.cogs import wrapped

    async def no_image(self, key, width=300, height=450, fallback=None):
        return None

    async def hang(self, rating_key):
        await asyncio.Event().wait()

    monkeypatch.setattr(wrapped, "IMAGE_TIMEOUT", 0.01)
    monkeypatch.setattr(FakeTautulli, "get_image", no_image)
    monkeypatch.setattr(FakeTautulli, "get_metadata", hang)

    async def run(bot, cog):
        return await asyncio.wait_for(cog._poster("/t/old", "1"), timeout=5)

    assert _run(run, _tautulli()) is None


def test_not_enough_to_wrap(monkeypatch):
    recorder = Recorder(monkeypatch)
    rows = [_row("sam", 3, 2, movie="Night Ferry"), _row("sam", 3, 3, movie="Red Meridian")]
    _run(_open(), _tautulli(rows))
    assert "Not enough to wrap yet" in _private_text(recorder)


def test_future_year_is_refused(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(_open(year=datetime.now(timezone.utc).year + 1), _tautulli())
    assert "hasn't happened yet" in _private_text(recorder)


def test_tautulli_down(monkeypatch):
    recorder = Recorder(monkeypatch)
    tautulli = _tautulli()
    tautulli.history_reachable = False
    _run(_open(), tautulli)
    assert "Couldn't reach **Tautulli**" in _private_text(recorder)


def test_view_times_out_while_its_message_can_still_be_edited():
    """The command's token lasts 15 minutes; the view starts after the year is drawn."""
    async def build():
        return WrappedView([Attachment("wrapped-1.jpg", b"x")], "x")

    assert asyncio.run(build()).timeout <= 600


def test_hidden_caller_is_told_so(monkeypatch):
    utilities.UserMappings._set_mappings([{"discord_id": "42", "plex_username": "sam", "ignore": True}])
    recorder = Recorder(monkeypatch)
    _run(_open(), _tautulli())
    assert "hidden from stats" in _edited_text(recorder)


def test_year_plays_are_cached_between_users_and_failures_are_not(monkeypatch):
    recorder = Recorder(monkeypatch)
    rows = [
        *(_row("sam", 3, 2 + i, show="Cold Open", episode=i) for i in range(6)),
        *(_row("alex", 4, 1 + i, show="Cold Open", episode=i) for i in range(6)),
    ]
    tautulli = _tautulli(rows)

    async def run(bot, cog):
        tautulli.history_reachable = False
        await Wrapped.wrapped.callback(cog, interaction(bot), user="sam", year=2026)
        assert "Couldn't reach **Tautulli**" in _private_text(recorder)
        recorder.calls.clear()
        # Outages aren't cached: once Tautulli answers, the next call fetches and caches the year.
        tautulli.history_reachable = True
        tautulli.history_calls.clear()
        await Wrapped.wrapped.callback(cog, interaction(bot), user="sam", year=2026)
        await Wrapped.wrapped.callback(cog, interaction(bot), user="alex", year=2026)

    _run(run, tautulli)
    assert len(tautulli.history_calls) == 1
    assert isinstance(recorder.last("edit_original_message")["view"], WrappedView)


def test_ignore_changes_apply_at_once_and_only_one_year_is_kept(monkeypatch):
    Recorder(monkeypatch)
    tautulli = _tautulli([_row("alex", 4, 1, show="Cold Open")])

    async def run(bot, cog):
        async def viewers(year):
            plays = await cog._year_plays(year, timezone.utc, 2026)
            return {row["user"] for _started, row in plays}

        assert await viewers(2026) == {"alex"}
        utilities.UserMappings._set_mappings([{"plex_username": "alex", "ignore": True}])
        assert await viewers(2026) == set()
        utilities.UserMappings._set_mappings([])
        assert await viewers(2026) == {"alex"}
        await viewers(2025)
        assert [year for year, *_ in cog._year_cache] == [2025]

    _run(run, tautulli)


def test_a_cached_year_is_dropped_when_it_expires(monkeypatch):
    from plexbot.cogs import wrapped

    monkeypatch.setattr(wrapped, "_PAST_YEAR_TTL", 0.05)

    async def run(bot, cog):
        await cog._year_plays(2025, timezone.utc, 2026)
        await cog._year_plays(2026, timezone.utc, 2026)
        await asyncio.sleep(0.1)
        kept = [year for year, *_ in cog._year_cache]  # 2025's timer leaves its replacement alone
        await cog._year_plays(2025, timezone.utc, 2026)
        await asyncio.sleep(0.1)
        return kept, cog._year_cache

    assert _run(run, _tautulli()) == ([2026], {})


def test_unloading_drops_the_cached_year_and_its_timer():
    async def run(bot, cog):
        await cog._year_plays(2026, timezone.utc, 2026)
        cog.cog_unload()
        return cog._year_cache, cog._year_expiry.cancelled()

    assert _run(run, _tautulli()) == ({}, True)


@pytest.mark.parametrize("failure", ["error", "hang"])
def test_avatar_failures_fall_back_to_the_initial(monkeypatch, failure):
    import aiohttp

    from plexbot.cogs import wrapped

    async def read():
        if failure == "error":
            raise aiohttp.ClientConnectionError("cdn down")
        await asyncio.sleep(3600)

    member = SimpleNamespace(display_avatar=SimpleNamespace(read=read))
    monkeypatch.setattr(wrapped, "mapped_discord_user", lambda bot, username: member)
    monkeypatch.setattr(wrapped, "IMAGE_TIMEOUT", 0.05)
    recorder = Recorder(monkeypatch)
    _run(_open(), _tautulli())
    assert isinstance(recorder.last("edit_original_message")["view"], WrappedView)

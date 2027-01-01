"""PlexUsers: suggestions stop asking Tautulli for a while after it fails, commands don't."""

import asyncio
from types import SimpleNamespace

import pytest
from fakes import FakeTautulli

from plexbot import plex_users
from plexbot.plex_users import PlexUsers


class CountingTautulli(FakeTautulli):
    def __init__(self, reachable=True):
        super().__init__(reachable=reachable)
        self.users = [{"user_id": 1, "username": "alice", "friendly_name": "Alice"}]
        self.asked = 0

    async def get_users(self):
        self.asked += 1
        await asyncio.sleep(0)  # let the other keystrokes in, as a real request does
        return await super().get_users()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(plex_users, "time", SimpleNamespace(monotonic=lambda: now.seconds))
    return now


def _users(tautulli):
    return PlexUsers(SimpleNamespace(get_user=lambda user_id: None), tautulli)


@pytest.mark.parametrize("at_once", [False, True])
def test_ten_keystrokes_while_tautulli_is_down_ask_it_once(clock, at_once):
    tautulli = CountingTautulli(reachable=False)

    async def run():
        users = _users(tautulli)
        if at_once:
            return await asyncio.gather(*(users.choices("a") for _ in range(10)))
        return [await users.choices("a") for _ in range(10)]

    assert asyncio.run(run()) == [{}] * 10
    assert tautulli.asked == 1


def test_suggestions_ask_again_after_thirty_seconds(clock):
    tautulli = CountingTautulli(reachable=False)

    async def run():
        users = _users(tautulli)
        await users.choices("a")
        tautulli.reachable = True
        clock.seconds += 29
        assert await users.choices("a") == {}
        assert tautulli.asked == 1
        clock.seconds += 1
        assert list((await users.choices("a")).values()) == ["alice"]
        assert tautulli.asked == 2

    asyncio.run(run())


def test_a_command_asks_at_once_and_its_answer_brings_suggestions_back(clock):
    tautulli = CountingTautulli(reachable=False)

    async def run():
        users = _users(tautulli)
        await users.choices("a")
        tautulli.reachable = True
        person, found = await users.resolve(None, "alice")
        assert found and person["username"] == "alice"
        assert tautulli.asked == 2
        assert list((await users.choices("a")).values()) == ["alice"]

        tautulli.reachable = False
        clock.seconds += plex_users._TTL
        assert await users.all() is None
        assert await users.everyone() is None
        assert tautulli.asked == 4

    asyncio.run(run())

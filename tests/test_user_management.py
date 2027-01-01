"""/plexadmin users, link, unlink, ignore and roles against a temp map.json and fake Tautulli."""

import asyncio
import json
from types import SimpleNamespace

import nextcord
import pytest
from fakes import FakeTautulli, Recorder, build_cog_bot, interaction

from plexbot import plex_users, utilities
from plexbot.cogs.user_management import UserManagement, users_card
from plexbot.utilities import UserMappings

USERS = [
    {"user_id": 1, "username": "alice", "friendly_name": "Alice"},
    {"user_id": 2, "username": "bob", "friendly_name": "bob"},
    {"user_id": 3, "username": "mallory", "friendly_name": "Mallory"},
]


@pytest.fixture(autouse=True)
def map_file(tmp_path, monkeypatch):
    path = tmp_path / "map.json"
    path.write_text(
        json.dumps([
            {"plex_username": "alice", "discord_id": "11"},
            {"plex_username": "mallory", "discord_id": "", "ignore": True},
            {"plex_username": "gone", "discord_id": "99"},
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(UserMappings, "_mapping_file", str(path))
    monkeypatch.setattr(UserMappings, "_mappings", None)
    monkeypatch.setattr(UserMappings, "_by_plex", {})
    monkeypatch.setattr(UserMappings, "_by_discord", {})
    monkeypatch.setattr(UserMappings, "_unreadable", False)
    monkeypatch.setattr(UserMappings, "_unreadable_version", None)
    return path


def _run(fn, tautulli=None):
    if tautulli is None:
        tautulli = FakeTautulli([])
        tautulli.users = USERS

    async def run():
        bot, cog = build_cog_bot(UserManagement, tautulli)
        return await fn(bot, cog)

    return asyncio.run(run())


def _sent(recorder):
    sent = recorder.last("followup")
    assert sent["ephemeral"] is True
    return sent["embeds"][0].description


def test_users_card_lists_links_ignores_and_stale_entries():
    embed = users_card(USERS, UserMappings.load_user_mappings(), unreadable=False)
    blocks = embed.description.split("\n\n")
    assert blocks[0] == "**3 Plex users** · 1 linked · 1 ignored"
    assert blocks[1].split("\n") == [
        "**Alice (alice)** · → <@11>",
        "**bob** · not linked",
        "**Mallory (mallory)** · not linked · 🙈 ignored",
    ]
    assert blocks[2] == "-# In map.json but not on the Plex server: gone"


def test_users_card_warns_when_map_json_is_unreadable():
    embed = users_card(USERS, [], unreadable=True)
    assert embed.description.startswith("⚠️ map.json couldn't be read")


def test_users_command(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(lambda bot, cog: UserManagement.users_list.callback(cog, interaction(bot)))
    assert "**3 Plex users**" in _sent(recorder)


def test_link_validates_against_tautulli_and_moves_links(monkeypatch, map_file):
    recorder = Recorder(monkeypatch)
    member = SimpleNamespace(id=11, display_name="Ali")
    _run(
        lambda bot, cog: UserManagement.link.callback(
            cog, interaction(bot), plex_user="BOB", member=member
        )
    )
    description = _sent(recorder)
    assert description.startswith("✅ Linked **bob** to <@11>.")
    assert "<@11> was linked to **alice** before; that link was removed." in description
    stored = {
        m["plex_username"]: m["discord_id"]
        for m in json.loads(map_file.read_text(encoding="utf-8"))
    }
    assert stored == {"bob": "11", "mallory": "", "gone": "99"}


def test_link_unknown_plex_user(monkeypatch, map_file):
    recorder = Recorder(monkeypatch)
    before = map_file.read_text(encoding="utf-8")
    _run(
        lambda bot, cog: UserManagement.link.callback(
            cog,
            interaction(bot),
            plex_user="nobody",
            member=SimpleNamespace(id=5, display_name="X"),
        )
    )
    assert "No Plex user called **nobody**" in _sent(recorder)
    assert map_file.read_text(encoding="utf-8") == before


def test_link_refused_when_map_json_is_unreadable(monkeypatch, map_file):
    recorder = Recorder(monkeypatch)
    map_file.write_text("{oops", encoding="utf-8")
    _run(
        lambda bot, cog: UserManagement.link.callback(
            cog, interaction(bot), plex_user="bob", member=SimpleNamespace(id=5, display_name="X")
        )
    )
    assert "map.json couldn't be read" in _sent(recorder)
    assert map_file.read_text(encoding="utf-8") == "{oops"


def test_unlink(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(lambda bot, cog: UserManagement.unlink.callback(cog, interaction(bot), plex_user="alice"))
    assert _sent(recorder) == "✅ Unlinked **alice** from <@11>."
    _run(lambda bot, cog: UserManagement.unlink.callback(cog, interaction(bot), plex_user="alice"))
    assert "isn't linked to anyone" in _sent(recorder)


def test_unlink_matches_case_discord_name_and_departed_users(monkeypatch):
    recorder = Recorder(monkeypatch)
    # Departed user (in map.json only), matched case-insensitively.
    _run(lambda bot, cog: UserManagement.unlink.callback(cog, interaction(bot), plex_user="GONE"))
    assert _sent(recorder) == "✅ Unlinked **gone** from <@99>."

    # Active user matched by their Discord display name.
    async def unlink_by_discord(bot, cog):
        cog.users.name = lambda row: "Ali" if row["username"] == "alice" else row["friendly_name"]
        await UserManagement.unlink.callback(cog, interaction(bot), plex_user="Ali")

    _run(unlink_by_discord)
    assert _sent(recorder) == "✅ Unlinked **alice** from <@11>."


def test_ignore_toggles_and_works_for_users_who_left(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(
        lambda bot, cog: UserManagement.ignore.callback(cog, interaction(bot), plex_user="mallory")
    )
    assert _sent(recorder) == "✅ **Mallory (mallory)** is no longer ignored."
    _run(lambda bot, cog: UserManagement.ignore.callback(cog, interaction(bot), plex_user="gone"))
    assert "**gone** is now ignored" in _sent(recorder)


def test_ignore_finds_a_plex_user_by_their_discord_name(monkeypatch):
    recorder = Recorder(monkeypatch)

    async def run(bot, cog):
        cog.users.name = lambda row: "Ali" if row["username"] == "alice" else row["friendly_name"]
        await UserManagement.ignore.callback(cog, interaction(bot), plex_user="ali")

    _run(run)
    assert _sent(recorder) == "✅ **Alice (alice)** is now ignored: left out of stats, charts and lists."


def test_tautulli_down(monkeypatch):
    recorder = Recorder(monkeypatch)
    _run(
        lambda bot, cog: UserManagement.ignore.callback(cog, interaction(bot), plex_user="bob"),
        FakeTautulli([], reachable=False),
    )
    assert "Couldn't reach **Tautulli**" in _sent(recorder)


def test_autocomplete_labels_and_unlink_offers_only_linked_users():
    async def run(bot, cog):
        monkeypatch_user = SimpleNamespace(display_name="QueenAli")
        bot.get_user = lambda uid: monkeypatch_user if uid == 11 else None
        return (
            await cog._choices(""),
            await cog._choices("", linked_only=True),
            await cog._choices("mal"),
            await cog._choices("queen", linked_only=True),
        )

    every, linked, typed, by_discord = _run(run)
    assert every == {
        "Alice (alice) · linked to QueenAli": "alice",
        "bob": "bob",
        "Mallory (mallory) · ignored": "mallory",
    }
    assert linked == {"Alice (alice) · linked to QueenAli": "alice"}
    assert typed == {"Mallory (mallory) · ignored": "mallory"}
    assert by_discord == {"Alice (alice) · linked to QueenAli": "alice"}


def test_autocomplete_lists_plex_users_only_to_admins(monkeypatch):
    from plexbot.config import config

    sent = []

    async def send_autocomplete(self, choices):
        sent.append(choices)

    monkeypatch.setattr(nextcord.InteractionResponse, "send_autocomplete", send_autocomplete)
    real_get = config.get
    admins = []
    monkeypatch.setattr(
        config,
        "get",
        lambda section, key: (
            admins if (section, key) == ("discord", "admin_ids") else real_get(section, key)
        ),
    )

    async def run(bot, cog):
        await cog._plex_user_autocomplete(interaction(bot), "")
        await cog._linked_user_autocomplete(interaction(bot), "")
        admins.append("42")
        await cog._plex_user_autocomplete(interaction(bot), "")
        await cog._linked_user_autocomplete(interaction(bot), "")

    _run(run)
    assert sent[:2] == [{}, {}]
    assert "alice" in sent[2].values()
    assert "alice" in sent[3].values()


def test_suggestions_wait_thirty_seconds_after_tautulli_fails(monkeypatch):
    clock = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(plex_users, "time", SimpleNamespace(monotonic=lambda: clock.seconds))
    tautulli = FakeTautulli([], reachable=False)
    tautulli.users = USERS
    get_users = tautulli.get_users
    asked = []

    async def counted_get_users():
        asked.append(clock.seconds)
        return await get_users()

    tautulli.get_users = counted_get_users

    async def run(bot, cog):
        assert [await cog._choices("") for _ in range(10)] == [{}] * 10
        tautulli.reachable = True
        clock.seconds += 29
        assert await cog._choices("") == {}
        clock.seconds += 1
        assert "alice" in (await cog._choices("")).values()

    _run(run, tautulli)
    assert asked == [1000, 1030]


def test_admin_commands_registered_and_old_names_redirect():
    from plexbot.errors import slash_equivalent
    from plexbot.slash_commands import command_paths

    async def run(bot, cog):
        return [path for path, _command in command_paths(bot)]

    paths = _run(run)
    assert {
        "/plexadmin users",
        "/plexadmin link",
        "/plexadmin unlink",
        "/plexadmin ignore",
        "/plexadmin roles",
    } <= set(paths)
    assert slash_equivalent("mapdiscord", paths) == "/plexadmin link"
    assert slash_equivalent("ignore", paths) == "/plexadmin ignore"


class _Role(SimpleNamespace):
    def __lt__(self, other):
        return self.position < other.position


def _role(role_id, *, position=1, assignable=True, default=False, managed=False):
    return _Role(
        id=role_id,
        position=position,
        mention=f"<@&{role_id}>",
        managed=managed,
        is_default=lambda: default,
        is_assignable=lambda: assignable,
    )


def _admin(*, manage_roles=True, top=10, user_id=42):
    return SimpleNamespace(
        id=user_id,
        guild_permissions=SimpleNamespace(manage_roles=manage_roles),
        top_role=_Role(position=top),
    )


def _roles(monkeypatch, tmp_path, guild_roles, *, user=None, **options):
    """Run /plexadmin roles in a guild holding guild_roles; returns what it sent and saved."""
    path = tmp_path / "top_roles.json"
    monkeypatch.setattr(utilities, "_TOP_ROLES_FILE", str(path))
    recorder = Recorder(monkeypatch)
    guild = SimpleNamespace(
        get_role={role.id: role for role in guild_roles}.get,
        owner_id=1,
        _resolve_channel=lambda _id: None,
    )

    async def run(bot, cog):
        ix = interaction(bot)
        ix.user = user or _admin()
        kwargs = {"first": None, "second": None, "third": None, "remove": None} | options
        with monkeypatch.context() as patch:
            patch.setattr(type(ix), "guild", property(lambda self: guild))
            await UserManagement.roles.callback(cog, ix, **kwargs)

    _run(run)
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    return _sent(recorder), saved


def test_roles_sets_any_place_and_warns_about_ones_out_of_reach(monkeypatch, tmp_path):
    king, three = _role(5), _role(7, assignable=False)
    sent, saved = _roles(monkeypatch, tmp_path, [king, three], first=king, third=three)
    assert saved == {"top_role_id": 5, "second_role_id": 0, "third_role_id": 7}
    assert sent.split("\n")[:3] == ["🥇 <@&5>", "🥈 no role", "🥉 <@&7>"]
    assert "The bot can't hand out <@&7>." in sent

    sent, saved = _roles(monkeypatch, tmp_path, [king, three], remove="third")
    assert saved == {"top_role_id": 5, "second_role_id": 0, "third_role_id": 0}


def test_roles_bare_shows_without_saving(monkeypatch, tmp_path):
    sent, saved = _roles(monkeypatch, tmp_path, [])
    assert sent.startswith("🥇 no role")
    assert saved is None


def test_roles_refuses_everyone_and_bot_roles(monkeypatch, tmp_path):
    sent, saved = _roles(monkeypatch, tmp_path, [], first=_role(1, default=True))
    assert "The bot can't hand out <@&1>." in sent
    assert saved is None


@pytest.mark.parametrize("user", [_admin(manage_roles=False), _admin(top=5)])
def test_roles_refuses_a_role_the_admin_couldnt_hand_out_themselves(monkeypatch, tmp_path, user):
    moderator = _role(5, position=5)
    sent, saved = _roles(monkeypatch, tmp_path, [moderator], user=user, first=moderator)
    assert "You can't hand out <@&5> yourself" in sent
    assert saved is None


def test_roles_lets_the_owner_pick_any_role(monkeypatch, tmp_path):
    moderator = _role(5, position=50)
    _sent_text, saved = _roles(
        monkeypatch,
        tmp_path,
        [moderator],
        user=_admin(manage_roles=False, user_id=1),
        first=moderator,
    )
    assert saved["top_role_id"] == 5

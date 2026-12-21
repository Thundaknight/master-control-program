"""Renames and the name filter."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from mcpbot import namefilter as nf
from mcpbot.cogs.rename import BLOCKED_REPLY, Rename
from mcpbot.common import BotError
from tests.fakes import FakeChannel, FakeGuild, make_bot, run


@pytest.mark.parametrize("name", ["Bob", "Classic Gamer", "Scunthorpe", "Cockpit Carl", "Assassin", "Titan",
                                  "therapist", "Grid Runner", "Sussex", "Bass player", "x Neon x", "Zoë"])
def test_ordinary_names_pass(name):
    assert nf.check(name).ok, nf.check(name)


@pytest.mark.parametrize("name", ["fuck", "F.U.C.K", "fuuuuck", "Big Fuck", "sh1t", "$h!t", "n1gg3r", "nіgger",
                                  "a s s", "Retarded", "the rapist", "Hi 🖕", "kys"])
def test_bad_names_are_blocked(name):
    verdict = nf.check(name)
    assert not verdict.ok and verdict.reason == "blocked term", (name, verdict)


@pytest.mark.parametrize("name,reason", [("x", "length must be 2 to 32"), ("@everyone", "mention"),
                                         ("<@123>", "mention"), ("discord.gg/abc", "link"),
                                         ("hi​there", "invisible character"), ("ża̴̢̧lgo", "zalgo"),
                                         ("!!!", "no letters"), ("Master  Control", "impersonation")])
def test_shape_and_impersonation(name, reason):
    assert nf.check(name).reason == reason


def test_admin_lists_and_impersonating_members():
    lists = nf.TermLists(block={"grape"}, allow={"dickens"})
    assert not nf.check("Grape Juice", lists).ok
    assert nf.check("Charles Dickens", lists).ok
    assert nf.check("Th0under", protected=["Thunder"]).ok
    assert nf.check("Thunderrr", protected=["Thunder"]).reason == "impersonation"


# ---- the cog -------------------------------------------------------------------------------------
class Role(SimpleNamespace):
    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position


class Member:
    def __init__(self, id, guild, nick=None, position=1, bot=False, roles=()):
        self.id, self.guild, self.nick, self.bot = id, guild, nick, bot
        self.name = self.global_name = f"user{id}"
        self.mention = f"<@{id}>"
        self.top_role = Role(id=0, position=position)
        self.roles = list(roles)
        self.edits = []
        self.guild_permissions = SimpleNamespace(administrator=False)

    @property
    def display_name(self):
        return self.nick or self.name

    async def edit(self, nick=None, reason=None):
        self.nick = nick
        self.edits.append(nick)

    def __str__(self):
        return self.name


async def setup():
    bot = await make_bot()
    g = FakeGuild()
    g.owner_id = 1
    g.me = Member(999, g, position=50)
    g.me.name = "Master Control Program"
    g.me.guild_permissions = SimpleNamespace(manage_nicknames=True)
    announce = g.add_channel(FakeChannel(70, "renames"))
    for uid, nick in ((1, None), (2, None), (3, "Sparky"), (4, None)):
        g.members_by_id[uid] = Member(uid, g, nick=nick)
    await bot.db.get_settings(g.id)
    await bot.db.set_setting(g.id, "rename_enabled", 1)
    await bot.db.set_setting(g.id, "rename_channel_id", 70)
    await bot.db.change_shards(g.id, 2, 100, "test")
    await bot.db.change_shards(g.id, 4, 100, "test")
    await bot.db.change_shards(g.id, 3, 15, "test")
    bot.get_guild = lambda gid: g
    return bot, g, announce, Rename(bot)


def test_rename_charges_shards_and_overwrite_keeps_original_name():
    async def go():
        bot, g, announce, cog = await setup()
        target = g.get_member(3)
        await cog.do_rename(g, g.get_member(2), target, "Disco Byte")
        assert target.nick == "Disco Byte"
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 75
        assert "<t:" in announce.sent[-1] and "Disco Byte" in announce.sent[-1]
        with pytest.raises(BotError, match="rename again"):
            await cog.do_rename(g, g.get_member(2), target, "Another One")
        await cog.do_rename(g, g.get_member(4), target, "Light Cycle")
        current = await bot.db.active_rename(g.id, 3)
        assert current["new_name"] == "Light Cycle" and current["original_nick"] == "Sparky"
        assert len(await bot.db.list_renames(g.id, active_only=True)) == 1
        await cog.undo(g, target)
        assert target.nick == "Sparky"
        assert (await bot.db.get_member(g.id, 3))["cipher_shards"] == 5
        assert await bot.db.active_rename(g.id, 3) is None
        await bot.db.close()
    run(go())


def test_who_cannot_be_renamed():
    async def go():
        bot, g, announce, cog = await setup()
        renamer = g.get_member(2)
        for target, message in ((renamer, "yourself"), (g.get_member(1), "owner")):
            with pytest.raises(BotError, match=message):
                await cog.do_rename(g, renamer, target, "Fine Name")
        g.members_by_id[5] = Member(5, g, position=60)
        with pytest.raises(BotError, match="above mine"):
            await cog.do_rename(g, renamer, g.get_member(5), "Fine Name")
        with pytest.raises(BotError, match="costs"):
            await cog.do_rename(g, g.get_member(3), g.get_member(4), "Fine Name")   # 15 shards < 25
        await bot.db.close()
    run(go())


def test_blocked_names_cost_nothing_and_three_lock_renames():
    async def go():
        bot, g, announce, cog = await setup()
        renamer, target = g.get_member(2), g.get_member(4)
        for attempt in range(3):
            with pytest.raises(BotError) as err:
                await cog.do_rename(g, renamer, target, "sh1t head")
            assert str(err.value).startswith(BLOCKED_REPLY)
        assert "locked" in str(err.value)
        with pytest.raises(BotError, match="locked"):
            await cog.do_rename(g, renamer, target, "Nice Name")
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100
        assert target.nick is None
        with pytest.raises(BotError):
            await cog.do_rename(g, g.get_member(4), g.get_member(3), "user2")          # copies a member
        await bot.db.close()
    run(go())


def test_expiry_restores_and_own_change_ends_it():
    async def go():
        bot, g, announce, cog = await setup()
        target = g.get_member(3)
        await cog.do_rename(g, g.get_member(2), target, "Disco Byte")
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        await bot.db._run("UPDATE renames SET expires_at = ?", (past,))
        await cog.expiry.coro(cog)
        assert target.nick == "Sparky"
        assert (await bot.db.list_renames(g.id))[0]["end_reason"] == "expired"

        await cog.do_rename(g, g.get_member(4), target, "Neon Byte")
        before = SimpleNamespace(nick="Neon Byte")
        target.nick = "My Own Name"
        await cog.on_member_update(before, target)
        assert (await bot.db.list_renames(g.id))[0]["end_reason"] == "changed"
        await bot.db.close()
    run(go())


# ---- name changes the admins do by hand -----------------------------------------------------------
class Message:
    def __init__(self, channel, content, kwargs):
        self.channel, self.content, self.kwargs = channel, content, kwargs
        self.id = 5000 + len(channel.posts)
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs


class AuditChannel(FakeChannel):
    def __init__(self, id):
        super().__init__(id, "audit")
        self.posts = []

    async def send(self, content=None, **kwargs):
        self.sent.append(content)
        message = Message(self, content, kwargs)
        self.posts.append(message)
        return message


async def manual_setup():
    bot, g, announce, cog = await setup()
    audit_ch = g.add_channel(AuditChannel(80))
    await bot.db.set_setting(g.id, "audit_channel_id", 80)
    g.add_role(900, "MCP Admin")
    await bot.db.set_setting(g.id, "admin_role_id", 900)
    g.members_by_id[5] = Member(5, g, nick="Boss", position=60)             # above MCP
    await bot.db.change_shards(g.id, 5, 50, "test")
    admin = Member(6, g, roles=[g.get_role(900)])
    g.members_by_id[6] = admin
    return bot, g, announce, audit_ch, cog, admin


def press(cog, g, who, message, request_id, action="done"):
    return cog.press_request(SimpleNamespace(guild=g, user=who, message=message), request_id, action)


def test_rename_above_mcp_goes_to_admins_and_complete_charges():
    async def go():
        bot, g, announce, audit_ch, cog, admin = await manual_setup()
        renamer, boss = g.get_member(2), g.get_member(5)
        reply = await cog.do_rename(g, renamer, boss, "Tiny Boss")
        assert "admins" in reply and boss.nick == "Boss" and boss.edits == []
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100      # nothing taken yet
        post = audit_ch.posts[-1]
        assert "<@&900>" in post.content and post.kwargs["view"] is not None
        request = await bot.db.open_name_request(g.id, target_id=5)
        assert request["kind"] == "rename" and request["new_nick"] == "Tiny Boss" and request["original_nick"] == "Boss"
        with pytest.raises(BotError, match="waiting"):
            await cog.do_rename(g, renamer, g.get_member(4), "Other Name")      # one open request at a time

        with pytest.raises(BotError, match="administrators"):
            await press(cog, g, g.get_member(4), post, request["id"])
        boss.nick = "Tiny Boss"                                                 # the admin does it by hand
        await cog.on_member_update(SimpleNamespace(nick="Boss"), boss)
        text = await press(cog, g, admin, post, request["id"])
        assert "25 Cipher Shards" in text
        assert post.edited["view"] is None and "Completed by" in str(post.edited["embed"].to_dict())
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 75
        current = await bot.db.active_rename(g.id, 5)
        assert current["new_name"] == "Tiny Boss" and current["original_nick"] == "Boss"
        assert "Tiny Boss" in announce.sent[-1]
        with pytest.raises(BotError, match="already been handled"):
            await press(cog, g, admin, post, request["id"])

        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        await bot.db._run("UPDATE renames SET expires_at = ?", (past,))
        await cog.expiry.coro(cog)                                              # MCP can't put it back itself
        assert boss.edits == []
        restore = await bot.db.open_name_request(g.id, target_id=5)
        assert restore["kind"] == "restore" and restore["new_nick"] == "Boss"
        assert "Marked as done" in await press(cog, g, admin, audit_ch.posts[-1], restore["id"])
        await bot.db.close()
    run(go())


def test_undo_and_cancel_by_hand():
    async def go():
        bot, g, announce, audit_ch, cog, admin = await manual_setup()
        boss = g.get_member(5)
        request = await bot.db.add_name_request(g.id, "rename", 2, 5, "Tiny Boss", "Boss", 25, 7)
        await press(cog, g, admin, None, request)
        reply = await cog.undo(g, boss)
        assert "admins" in reply
        undo = await bot.db.open_name_request(g.id, target_id=5)
        assert undo["kind"] == "undo" and undo["new_nick"] == "Boss"
        assert (await bot.db.get_member(g.id, 5))["cipher_shards"] == 50
        await press(cog, g, admin, audit_ch.posts[-1], undo["id"])
        assert (await bot.db.get_member(g.id, 5))["cipher_shards"] == 40
        assert await bot.db.active_rename(g.id, 5) is None

        await cog.do_rename(g, g.get_member(4), boss, "Big Boss")
        req = await bot.db.open_name_request(g.id, target_id=5)
        assert "Cancelled" in await press(cog, g, admin, audit_ch.posts[-1], req["id"], "cancel")
        assert (await bot.db.get_member(g.id, 4))["cipher_shards"] == 100
        assert await bot.db.active_rename(g.id, 5) is None
        await bot.db.close()
    run(go())


def test_complete_refuses_when_buyer_spent_the_shards():
    async def go():
        bot, g, announce, audit_ch, cog, admin = await manual_setup()
        await cog.do_rename(g, g.get_member(2), g.get_member(5), "Tiny Boss")
        req = await bot.db.open_name_request(g.id, target_id=5)
        await bot.db.change_shards(g.id, 2, -90, "spent")
        with pytest.raises(BotError, match="Cancel"):
            await press(cog, g, admin, audit_ch.posts[-1], req["id"])
        assert (await bot.db.get_name_request(req["id"]))["status"] == "open"
        await bot.db.close()
    run(go())


def test_discord_refusal_goes_to_admins():
    async def go():
        import discord
        bot, g, announce, audit_ch, cog, admin = await manual_setup()
        target = g.get_member(4)

        async def refuse(nick=None, reason=None):
            raise discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        target.edit = refuse
        reply = await cog.do_rename(g, g.get_member(2), target, "Neon Byte")
        assert "admins" in reply
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100      # refunded until Complete
        req = await bot.db.open_name_request(g.id, target_id=4)
        assert "Discord refused" in req["why"]
        await bot.db.close()
    run(go())


def test_name_change_requests_use_the_approval_channel():
    async def go():
        bot, g, announce, audit_ch, cog, admin = await manual_setup()
        approvals = g.add_channel(AuditChannel(81))
        await bot.db.set_setting(g.id, "reward_request_channel_id", 81)
        await cog.do_rename(g, g.get_member(2), g.get_member(5), "Tiny Boss")
        assert len(approvals.posts) == 1 and audit_ch.posts == []
        [row] = await bot.db.open_requests(g.id)
        assert row["source"] == "name" and row["kind"] == "rename" and row["channel_id"] == 81
        await bot.db.close()
    run(go())

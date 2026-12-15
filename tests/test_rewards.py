"""The Rewards shop: shop text, mutes, shields and gifts."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from mcpbot import rewards
from mcpbot.cogs.rewards import Rewards, shop_embed
from mcpbot.common import BotError
from mcpbot.db import SETTINGS_DEFAULTS
from tests.fakes import run
from tests.test_rename import Member, setup as rename_setup


class MuteMember(Member):
    def __init__(self, *a, admin=False, **kw):
        super().__init__(*a, **kw)
        self.guild_permissions = SimpleNamespace(administrator=admin)
        self.timeouts = []

    async def timeout(self, length, reason=None):
        self.timeouts.append(length)

    def is_timed_out(self):
        return bool(self.timeouts)


async def setup():
    bot, g, announce, rename = await rename_setup()
    for uid, m in list(g.members_by_id.items()):
        g.members_by_id[uid] = MuteMember(uid, g, nick=m.nick)
    g.me.guild_permissions.moderate_members = True
    bot.get_cog = lambda name: rename if name == "Rename" else None
    await bot.db.set_setting(g.id, "mute_enabled", 1)
    await bot.db.set_setting(g.id, "shield_enabled", 1)
    await bot.db.set_setting(g.id, "gift_enabled", 1)
    return bot, g, announce, rename, Rewards(bot)


def test_shop_lists_only_rewards_on_sale():
    settings = dict(SETTINGS_DEFAULTS)
    assert rewards.on_sale(settings) == []
    assert "closed" in shop_embed(settings).description
    settings.update(rename_enabled=1, mute_enabled=1, mute_cost=40, mute_minutes=5, gift_enabled=1)
    keys = [r.key for r in rewards.on_sale(settings)]
    assert keys == ["rename", "unrename", "mute", "gift", "balance"]
    embed = shop_embed(settings)
    names = [f.name for f in embed.fields]
    assert names[2] == "🔇 Mute · 40 Ciphers" and names[3].endswith("free")
    assert "5 minutes" in embed.fields[2].value and "24 hours" in embed.fields[2].value


def test_mute_wait_rules():
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    assert rewards.mute_wait(now, None, None, 24, 24) == (None, None)
    assert rewards.mute_wait(now, now - timedelta(hours=2), None, 24, 24)[0] == "buyer"
    assert rewards.mute_wait(now, now - timedelta(hours=2), None, 1, 24) == (None, None)
    assert rewards.mute_wait(now, None, now - timedelta(hours=30), 24, 24) == (None, None)
    assert rewards.mute_wait(now, None, now - timedelta(hours=3), 24, 24)[0] == "target"


def test_gift_limits():
    assert rewards.gift_problem(0, 50, 0, 50) == "Gift at least 1 Cipher."
    assert "left today" in rewards.gift_problem(20, 100, 40, 50)
    assert "tomorrow" in rewards.gift_problem(1, 100, 50, 50)
    assert "only have" in rewards.gift_problem(30, 10, 0, 50)
    assert rewards.gift_problem(10, 10, 40, 50) is None


def test_mute_charges_times_out_and_protects():
    async def go():
        bot, g, announce, rename, cog = await setup()
        buyer, target = g.get_member(2), g.get_member(4)
        text = await cog.do_mute(g, buyer, target)
        assert "muted until" in text and target.timeouts == [timedelta(minutes=5)]
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 60
        assert "🔇" in announce.sent[-1]
        await bot.db.change_shards(g.id, 3, 100, "test")
        with pytest.raises(BotError, match="already muted"):
            await cog.do_mute(g, g.get_member(3), target)
        target.timeouts.clear()
        with pytest.raises(BotError, match="muted recently"):
            await cog.do_mute(g, g.get_member(3), target)
        with pytest.raises(BotError, match="buy another mute"):
            await cog.do_mute(g, buyer, g.get_member(3))
        await bot.db.change_shards(g.id, 3, -100, "test")
        with pytest.raises(BotError, match="costs"):
            await cog.do_mute(g, g.get_member(3), buyer)       # 15 Ciphers < 40
        await bot.db.close()
    run(go())


def test_who_cannot_be_muted():
    async def go():
        bot, g, announce, rename, cog = await setup()
        buyer = g.get_member(2)
        g.members_by_id[5] = MuteMember(5, g, admin=True)
        for target, message in ((buyer, "yourself"), (g.get_member(1), "owners"), (g.get_member(5), "admins")):
            with pytest.raises(BotError, match=message):
                await cog.do_mute(g, buyer, target)
        await bot.db.set_setting(g.id, "mute_enabled", 0)
        with pytest.raises(BotError, match="switched off"):
            await cog.do_mute(g, buyer, g.get_member(4))
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100
        await bot.db.close()
    run(go())


def test_shield_blocks_renames_and_mutes():
    async def go():
        bot, g, announce, rename, cog = await setup()
        target = g.get_member(4)
        assert "shield is up" in await cog.do_shield(g, target)
        assert (await bot.db.get_member(g.id, 4))["cipher_shards"] == 70
        with pytest.raises(BotError, match="already up"):
            await cog.do_shield(g, target)
        with pytest.raises(BotError, match="shield"):
            await rename.do_rename(g, g.get_member(2), target, "Disco Byte")
        with pytest.raises(BotError, match="shield"):
            await cog.do_mute(g, g.get_member(2), target)
        assert target.nick is None and target.timeouts == []
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100
        await bot.db.close()
    run(go())


def test_gift_moves_ciphers_up_to_the_daily_limit():
    async def go():
        bot, g, announce, rename, cog = await setup()
        giver, friend = g.get_member(2), g.get_member(3)
        assert "80" in await cog.do_gift(g, giver, friend, 20)
        assert (await bot.db.get_member(g.id, 3))["cipher_shards"] == 35
        await cog.do_gift(g, giver, friend, 30)
        with pytest.raises(BotError, match="tomorrow"):
            await cog.do_gift(g, giver, friend, 1)
        with pytest.raises(BotError, match="yourself"):
            await cog.do_gift(g, friend, friend, 1)
        assert len(await bot.db.recent_gifts(g.id)) == 2
        await bot.db.close()
    run(go())

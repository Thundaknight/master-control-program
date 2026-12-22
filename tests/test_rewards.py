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
        self.voice = SimpleNamespace(channel=SimpleNamespace(id=80), mute=False)
        self.mutes = []

    async def edit(self, nick=None, reason=None, mute=None):
        if mute is None:
            return await super().edit(nick=nick, reason=reason)
        self.voice.mute = mute
        self.mutes.append(mute)


async def setup():
    bot, g, announce, rename = await rename_setup()
    for uid, m in list(g.members_by_id.items()):
        g.members_by_id[uid] = MuteMember(uid, g, nick=m.nick)
    g.me.guild_permissions.mute_members = True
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
        assert "muted in voice until" in text and target.voice.mute and target.mutes == [True]
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 60
        assert "🔇" in announce.sent[-1]
        await bot.db.change_shards(g.id, 3, 100, "test")
        with pytest.raises(BotError, match="already server muted"):
            await cog.do_mute(g, g.get_member(3), target)
        target.voice.mute = False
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
        # With nowhere to send a request, the owner and Administrators are refused.
        for target, message in ((buyer, "yourself"), (g.get_member(1), "own the server"),
                                (g.get_member(5), "Administrator")):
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
        assert target.nick is None and target.mutes == []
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


def test_only_members_in_voice_can_be_muted_and_mcp_unmutes_them():
    async def go():
        bot, g, announce, rename, cog = await setup()
        bot.get_guild = lambda gid: g
        target = g.get_member(4)
        target.voice = None
        with pytest.raises(BotError, match="isn't in a voice channel"):
            await cog.do_mute(g, g.get_member(2), target)
        target.voice = SimpleNamespace(channel=SimpleNamespace(id=80), mute=False)
        await cog.do_mute(g, g.get_member(2), target)
        await cog.unmuter.coro(cog)
        assert target.voice.mute                                   # not over yet
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        await bot.db._run("UPDATE mutes SET ends_at = ?", (past,))
        target.voice = None                                        # left voice before it ended
        await cog.unmuter.coro(cog)
        assert await bot.db.active_mute(g.id, 4) is not None       # can't unmute someone who isn't connected
        before = SimpleNamespace(channel=None, mute=False)
        target.voice = SimpleNamespace(channel=SimpleNamespace(id=81), mute=True)   # Discord keeps the server mute
        await cog.on_voice_state_update(target, before, target.voice)
        assert target.voice.mute is False and await bot.db.active_mute(g.id, 4) is None
        await bot.db.close()
    run(go())


# ---- custom rewards (an admin hands them out) ------------------------------------------------------
def test_custom_rewards_join_the_shop_after_the_built_in_ones():
    settings = dict(SETTINGS_DEFAULTS, gift_enabled=1)
    custom = [{"id": 3, "label": "Pick movie night", "description": "Choose Friday's film.", "cost": 80, "enabled": 1},
              {"id": 4, "label": "Hidden", "description": "", "cost": 5, "enabled": 0}]
    keys = [r.key for r in rewards.on_sale(settings, custom)]
    assert keys == ["gift", "custom:3", "balance"]
    embed = shop_embed(settings, custom)
    assert embed.fields[1].name == "🎟️ Pick movie night · 80 Ciphers" and embed.fields[1].value == "Choose Friday's film."
    assert "admin" in embed.footer.text
    only = rewards.on_sale(dict(SETTINGS_DEFAULTS), custom)            # a custom reward alone opens the shop
    assert [r.key for r in only] == ["custom:3", "balance"]
    many = [dict(custom[0], id=i) for i in range(1, 30)]
    assert len(rewards.custom_items(many)) == rewards.MAX_CUSTOM_ON_SALE
    assert rewards.custom_id("custom:12") == 12 and rewards.custom_id("mute") is None


def test_custom_reward_problems():
    assert rewards.custom_problem("", "x", 5) == "Give the button some text."
    assert "40" in rewards.custom_problem("x" * 41, "", 5)
    assert "300" in rewards.custom_problem("VIP", "x" * 301, 5)
    assert "whole number" in rewards.custom_problem("VIP", "", -1)
    assert rewards.custom_problem("VIP", "", 0) is None


def test_buying_a_custom_reward_asks_the_admins_and_complete_charges():
    from tests.test_rename import AuditChannel
    async def go():
        bot, g, announce, rename, cog = await setup()
        buyer = g.get_member(2)                                            # 100 Ciphers
        reward_id = await bot.db.add_custom_reward(g.id, "Pick movie night", "Choose the film.", 80, True)
        with pytest.raises(BotError, match="channel for requests"):
            await cog.request_custom(g, buyer, reward_id)
        audit_ch = g.add_channel(AuditChannel(80))
        await bot.db.set_setting(g.id, "audit_channel_id", 80)
        g.add_role(900, "MCP Admin")
        await bot.db.set_setting(g.id, "admin_role_id", 900)
        admin = Member(6, g, roles=[g.get_role(900)])
        g.members_by_id[6] = admin

        text = await cog.request_custom(g, buyer, reward_id, "  the  new one  ")
        assert "Sent to the admins" in text and "80 Ciphers" in text
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100      # nothing taken yet
        post = audit_ch.posts[-1]
        assert "<@&900>" in post.content and post.kwargs["view"] is not None
        embed = post.kwargs["embed"].to_dict()
        assert "Pick movie night" in embed["description"] and embed["fields"][0]["value"] == "the new one"
        with pytest.raises(BotError, match="already asked"):
            await cog.request_custom(g, buyer, reward_id)

        request = (await bot.db.recent_reward_requests(g.id))[0]
        press = lambda who, action="done": cog.press_request(SimpleNamespace(guild=g, user=who, message=post),
                                                             request["id"], action)
        with pytest.raises(BotError, match="administrators"):
            await press(g.get_member(4))
        await bot.db.update_custom_reward(reward_id, "Pick movie night", "", 500, True)   # the request keeps 80
        assert "80 Cipher Shards" in await press(admin)
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 20
        assert post.edited["view"] is None and "Completed by" in str(post.edited["embed"].to_dict())
        assert "Pick movie night" in announce.sent[-1]
        with pytest.raises(BotError, match="already been handled"):
            await press(admin)

        with pytest.raises(BotError, match="costs"):                       # 20 Ciphers < 500
            await cog.request_custom(g, buyer, reward_id)
        await bot.db.update_custom_reward(reward_id, "Pick movie night", "", 10, True)
        await cog.request_custom(g, buyer, reward_id)
        request = (await bot.db.recent_reward_requests(g.id))[0]
        await bot.db.change_shards(g.id, 2, -15, "spent")
        with pytest.raises(BotError, match="Cancel"):
            await press(admin)
        assert (await bot.db.get_reward_request(request["id"]))["status"] == "open"
        assert "Nothing was charged" in await press(admin, "cancel")
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 5

        await bot.db.update_custom_reward(reward_id, "Pick movie night", "", 1, False)
        with pytest.raises(BotError, match="isn't on sale"):
            await cog.request_custom(g, buyer, reward_id)
        await bot.db.close()
    run(go())


def test_custom_reward_requests_go_to_the_approval_channel_when_one_is_set():
    from tests.test_rename import AuditChannel
    async def go():
        bot, g, announce, rename, cog = await setup()
        buyer = g.get_member(2)
        reward_id = await bot.db.add_custom_reward(g.id, "Pick movie night", "", 10, True)
        approvals = g.add_channel(AuditChannel(81))
        await bot.db.set_setting(g.id, "reward_request_channel_id", 81)      # no audit channel needed
        await cog.request_custom(g, buyer, reward_id)
        assert len(approvals.posts) == 1
        request = (await bot.db.recent_reward_requests(g.id))[0]
        assert request["channel_id"] == 81
        assert [(r["source"], r["label"]) for r in await bot.db.open_requests(g.id)] == [("reward", "Pick movie night")]

        audit_ch = g.add_channel(AuditChannel(80))
        await bot.db.set_setting(g.id, "audit_channel_id", 80)
        await bot.db.set_setting(g.id, "reward_request_channel_id", 99)      # deleted channel: back to the audit one
        other = await bot.db.add_custom_reward(g.id, "Song request", "", 0, True)
        await cog.request_custom(g, buyer, other)
        assert len(audit_ch.posts) == 1 and len(approvals.posts) == 1
        await bot.db.close()
    run(go())


def test_shop_view_has_a_button_per_custom_reward():
    from mcpbot.cogs.rewards import CustomShopButton, ShopView
    async def go():
        settings = dict(SETTINGS_DEFAULTS, mute_enabled=1)
        custom = [{"id": 7, "label": "VIP for a day", "description": "", "cost": 50, "enabled": 1}]
        view = ShopView(None, rewards.on_sale(settings, custom))
        ids = [item.custom_id for item in view.children]
        assert ids == ["mcp:shop:mute", "mcp:shop:custom:7", "mcp:shop:balance"]
        assert any(isinstance(item, CustomShopButton) for item in view.children)
    run(go())


def test_field_rules():
    assert rewards.field_problem("", "", "text") == "Give the field a name."
    assert "45" in rewards.field_problem("x" * 46, "", "text")
    assert "100" in rewards.field_problem("Movie", "x" * 101, "text")
    assert "Pick" in rewards.field_problem("Movie", "", "video")
    assert rewards.field_problem("Movie", "Which film?", "image") is None
    raw = ('[{"name": " Movie ", "request": "Which", "kind": "text"}, {"name": "", "kind": "file"}, 3, '
           '{"name": "Clip", "kind": "odd", "required": false}]')
    assert rewards.load_fields(raw) == [{"name": "Movie", "request": "Which", "kind": "text", "required": True},
                                        {"name": "Clip", "request": "", "kind": "text", "required": False}]
    assert rewards.load_fields("not json") == [] and rewards.load_fields(None) == []
    image = {"name": "Poster", "kind": "image", "required": True}
    media = dict(image, kind="file")
    mb = 10 * 1024 * 1024
    assert "Add a file" in rewards.upload_problem(image, [], mb)
    assert "needs an image" in rewards.upload_problem(image, [("a.pdf", "application/pdf", 10)], mb)
    assert "needs an image" in rewards.upload_problem(image, [("song.mp3", "audio/mpeg", 10)], mb)
    assert rewards.upload_problem(image, [("a.PNG", "image/png", 10)], mb) is None
    assert rewards.upload_problem(dict(image, required=False), [], mb) is None
    for name, ctype in (("setup.exe", "application/x-msdownload"), ("disk.iso", "application/x-iso9660-image"),
                        ("notes.pdf", "application/pdf"), ("evil.exe", "image/png"), ("evil.png.exe", "image/png"),
                        ("noext", "video/mp4"), ("clip.mp4", "application/octet-stream")):
        assert "needs an image, sound or video" in rewards.upload_problem(media, [(name, ctype, 10)], mb), name
    for name, ctype in (("a.jpg", "image/jpeg"), ("b.mp3", "audio/mpeg"), ("c.ogg", "audio/ogg"),
                        ("d.mp4", "video/mp4"), ("e.webm", "video/webm"), ("f.mov", "video/quicktime")):
        assert rewards.upload_problem(media, [(name, ctype, 10)], mb) is None, name
    assert "too big" in rewards.upload_problem(media, [("big.mp4", "video/mp4", mb + 1)], mb)


@pytest.mark.parametrize("head,kind", [(b"\x89PNG\r\n\x1a\n" + b"\0" * 8, "image"), (b"\xff\xd8\xff\xe0", "image"),
                                       (b"GIF89a", "image"), (b"RIFF\0\0\0\0WEBP", "image"),
                                       (b"ID3\x04", "audio"), (b"\xff\xfb\x90", "audio"), (b"OggS", "audio"),
                                       (b"fLaC", "audio"), (b"RIFF\0\0\0\0WAVE", "audio"),
                                       (b"\0\0\0\x20ftypM4A ", "audio"), (b"\0\0\0\x18ftypmp42", "video"),
                                       (b"\0\0\0\x14ftypqt  ", "video"), (b"\x1a\x45\xdf\xa3", "video"),
                                       (b"RIFF\0\0\0\0AVI ", "video"), (b"MZ\x90\0", None),
                                       (b"\0" * 16, None), (b"%PDF-1.7", None), (b"PK\x03\x04", None),
                                       (b"#!/bin/sh", None)])
def test_media_kind_reads_the_file_itself(head, kind):
    assert rewards.media_kind(head) == kind


def test_content_check_catches_renamed_files():
    media = {"name": "Clip", "kind": "file", "required": True}
    assert "isn't a real" in rewards.content_problem(media, "funny.mp4", b"MZ\x90\0\x03")       # an .exe
    assert rewards.content_problem(media, "funny.mp4", b"\0\0\0\x18ftypmp42") is None
    image = dict(media, kind="image")
    assert "isn't a real" in rewards.content_problem(image, "pic.png", b"OggS")
    assert rewards.content_problem(image, "pic.png", b"\x89PNG\r\n\x1a\n") is None


class Upload(SimpleNamespace):
    async def read(self):
        return self.data


def test_redeem_pop_up_asks_for_the_fields_and_passes_answers_and_files():
    import discord
    from mcpbot.cogs.rewards import CustomModal
    from tests.test_rename import AuditChannel
    async def go():
        bot, g, announce, rename, cog = await setup()
        audit_ch = g.add_channel(AuditChannel(80))
        await bot.db.set_setting(g.id, "audit_channel_id", 80)
        g.filesize_limit = 1000
        reward_id = await bot.db.add_custom_reward(g.id, "Custom emoji", "", 30, True)
        reward = await bot.db.get_custom_reward(reward_id)
        modal = CustomModal(cog, reward)                                   # no fields: just the optional note
        assert [type(c) for c in modal.children] == [discord.ui.TextInput]

        await bot.db.set_custom_reward_fields(reward_id, [
            {"name": "Emoji name", "request": "One word", "kind": "text", "required": True},
            {"name": "Picture", "request": "", "kind": "image", "required": True},
            {"name": "Extra", "request": "Anything else", "kind": "file", "required": False}])
        modal = CustomModal(cog, await bot.db.get_custom_reward(reward_id))
        assert all(isinstance(c, discord.ui.Label) for c in modal.children) and len(modal.children) == 3
        assert isinstance(modal.inputs[1], discord.ui.FileUpload) and modal.inputs[2].required is False
        assert modal.children[0].text == "Emoji name" and modal.children[0].description == "One word"

        modal.inputs[0]._value = " neon "
        png = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
        modal.inputs[1]._values = [Upload(filename="a.pdf", content_type="application/pdf", size=10, data=b"%PDF")]
        with pytest.raises(BotError, match="needs an image"):
            await modal.collect(g)
        modal.inputs[1]._values = [Upload(filename="neon.png", content_type="image/png", size=len(png), data=png)]
        modal.inputs[2]._values = [Upload(filename="setup.exe", content_type="application/x-msdownload", size=10,
                                          data=b"MZ")]
        with pytest.raises(BotError, match="image, sound or video"):
            await modal.collect(g)
        modal.inputs[2]._values = [Upload(filename="clip.mp4", content_type="video/mp4", size=10, data=b"MZ\x90\0")]
        with pytest.raises(BotError, match="isn't a real"):                # an .exe renamed to .mp4
            await modal.collect(g)
        modal.inputs[2]._values = [Upload(filename="big.mp4", content_type="video/mp4", size=5000, data=b"")]
        with pytest.raises(BotError, match="too big"):
            await modal.collect(g)
        mp3 = b"ID3\x04" + b"\0" * 20
        modal.inputs[2]._values = [Upload(filename="hum.mp3", content_type="audio/mpeg", size=len(mp3), data=mp3)]
        answers, files = await modal.collect(g)
        assert answers == [{"name": "Emoji name", "kind": "text", "value": "neon"},
                           {"name": "Picture", "kind": "image", "value": ["neon.png"]},
                           {"name": "Extra", "kind": "file", "value": ["hum.mp3"]}]
        assert [f.filename for f in files] == ["neon.png", "hum.mp3"] and files[0].fp.read() == png

        await cog.request_custom(g, g.get_member(2), reward_id, "", answers, files)
        post = audit_ch.posts[-1]
        assert post.kwargs["files"] == files
        fields = {f["name"]: f["value"] for f in post.kwargs["embed"].to_dict()["fields"]}
        assert fields == {"Emoji name": "neon", "Picture": "`neon.png` (attached)",
                          "Extra": "`hum.mp3` (attached)"}
        request = (await bot.db.recent_reward_requests(g.id))[0]
        assert rewards.load_answers(request["answers"]) == answers
        await bot.db.close()
    run(go())


# ---- rank limits ---------------------------------------------------------------------------------------
def test_rank_limit_rules():
    assert rewards.parse_ranks("3, 1,x,0,3") == {1, 3} and rewards.parse_ranks(None) == set()
    assert rewards.store_ranks({5, 2}) == "2,5"
    assert rewards.rank_problem("", 1) is None and rewards.rank_problem("2,3", 3) is None
    assert rewards.rank_problem("4,5,6", 2, {5: 1005}) == "That reward is only for Rank 4, <@&1005> or Rank 6."
    settings = dict(SETTINGS_DEFAULTS, mute_enabled=1, mute_ranks="5")
    custom = [{"id": 3, "label": "VIP", "description": "Be a VIP.", "cost": 80, "enabled": 1, "ranks": "8,9"}]
    blurbs = {r.key: r.blurb for r in rewards.on_sale(settings, custom, {9: 1009})}
    assert blurbs["mute"].endswith(" Only for Rank 5.") and blurbs["custom:3"] == "Be a VIP. Only for Rank 8 or <@&1009>."
    assert "Only for" not in rewards.on_sale(dict(SETTINGS_DEFAULTS, rename_enabled=1))[0].blurb


def test_rank_limits_are_checked_when_buying():
    from tests.test_rename import AuditChannel
    async def go():
        bot, g, announce, rename, cog = await setup()
        buyer = g.get_member(2)
        await bot.db.ensure_member(g.id, 2)
        g.add_channel(AuditChannel(80))
        await bot.db.set_setting(g.id, "audit_channel_id", 80)
        reward_id = await bot.db.add_custom_reward(g.id, "VIP", "", 10, True, "3,4")
        with pytest.raises(BotError, match="only for Rank 3 or Rank 4"):
            await cog.request_custom(g, buyer, reward_id)
        await bot.db.set_member_rank(g.id, 2, 4)
        assert "Sent to the admins" in await cog.request_custom(g, buyer, reward_id)

        await bot.db.set_setting(g.id, "mute_ranks", "7")
        with pytest.raises(BotError, match="only for Rank 7"):
            await cog.do_mute(g, buyer, g.get_member(4))
        await bot.db.set_setting(g.id, "shield_ranks", "1")
        with pytest.raises(BotError, match="only for Rank 1"):
            await cog.do_shield(g, buyer)
        await bot.db.set_setting(g.id, "gift_ranks", "2,3")
        with pytest.raises(BotError, match="only for"):
            await cog.do_gift(g, buyer, g.get_member(4), 5)
        await bot.db.set_setting(g.id, "rename_ranks", "9")
        with pytest.raises(BotError, match="only for Rank 9"):
            await rename.do_rename(g, buyer, g.get_member(4), "Neon Byte")
        await bot.db.set_setting(g.id, "rename_ranks", "4")
        assert "Neon Byte" in await rename.do_rename(g, buyer, g.get_member(4), "Neon Byte")
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 75   # nothing taken by refused buys
        await bot.db.close()
    run(go())


# ---- mutes MCP can't make itself -----------------------------------------------------------------------
async def manual_mute_setup():
    from tests.test_rename import AuditChannel
    bot, g, announce, rename, cog = await setup()
    approvals = g.add_channel(AuditChannel(81))
    await bot.db.set_setting(g.id, "reward_request_channel_id", 81)
    g.add_role(900, "MCP Admin")
    await bot.db.set_setting(g.id, "admin_role_id", 900)
    admin = g.members_by_id[6] = MuteMember(6, g, roles=[g.get_role(900)])
    boss = g.members_by_id[5] = MuteMember(5, g, nick="Boss", position=60)      # above MCP

    async def press(request, action="done", who=admin):
        interaction = SimpleNamespace(guild=g, user=who, message=approvals.posts[-1])
        return await cog.press_request(interaction, request["id"], action)
    return bot, g, announce, approvals, cog, boss, press


def refuse(status):
    import discord

    async def edit(**kwargs):
        raise discord.HTTPException(SimpleNamespace(status=status, reason="No"), "Missing Permissions")
    return edit


async def end_mutes(bot):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
    await bot.db._run("UPDATE mutes SET ends_at = ?", (past,))


def test_mute_on_a_higher_role_goes_to_the_approval_channel():
    async def go():
        bot, g, announce, approvals, cog, boss, press = await manual_mute_setup()
        buyer = g.get_member(2)
        assert "asked the admins" in await cog.do_mute(g, buyer, boss)
        assert boss.mutes == [] and (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100
        embed = str(approvals.posts[-1].kwargs["embed"].to_dict())
        assert "<@&900>" in approvals.posts[-1].content and "<@5>" in embed and "roles are above mine" in embed
        [row] = await bot.db.open_requests(g.id)
        assert row["kind"] == "mute" and row["label"] == "Mute Boss" and row["channel_id"] == 81
        with pytest.raises(BotError, match="already have a mute waiting"):
            await cog.do_mute(g, buyer, g.get_member(3))
        with pytest.raises(BotError, match="already has a mute waiting"):
            await cog.do_mute(g, g.get_member(4), boss)

        with pytest.raises(BotError, match="administrators"):
            await press(row, who=buyer)
        with pytest.raises(BotError, match="isn't server muted"):          # Complete before muting them
            await press(row)
        assert (await bot.db.get_reward_request(row["id"]))["status"] == "open"
        assert await bot.db.active_mute(g.id, 5) is None
        boss.voice.mute = True
        assert "40 Cipher Shards" in await press(row)
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 60
        assert (await bot.db.active_mute(g.id, 5))["minutes"] == 5 and "🔇" in announce.sent[-1]
        assert "Completed by" in str(approvals.posts[-1].edited["embed"].to_dict())
        await bot.db.close()
    run(go())


def test_mutes_on_the_owner_and_administrators_go_to_the_approval_channel():
    async def go():
        bot, g, announce, approvals, cog, boss, press = await manual_mute_setup()
        low_admin = g.members_by_id[7] = MuteMember(7, g, admin=True)           # below MCP, still asks first
        for buyer, target, why in ((2, g.get_member(1), "own the server"), (4, low_admin, "Administrator")):
            assert "asked the admins" in await cog.do_mute(g, g.get_member(buyer), target)
            assert target.mutes == [] and why in str(approvals.posts[-1].kwargs["embed"].to_dict())
        assert len(await bot.db.open_requests(g.id)) == 2
        await bot.db.close()
    run(go())


def test_mute_request_cancel_and_short_of_shards():
    async def go():
        bot, g, announce, approvals, cog, boss, press = await manual_mute_setup()
        with pytest.raises(BotError, match="costs"):
            await cog.do_mute(g, g.get_member(3), boss)                    # 15 < 40
        assert approvals.posts == []
        await cog.do_mute(g, g.get_member(2), boss)
        [row] = await bot.db.open_requests(g.id)
        boss.voice.mute = True
        await bot.db.change_shards(g.id, 2, -90, "spent")
        with pytest.raises(BotError, match="Cancel"):
            await press(row)
        assert await bot.db.active_mute(g.id, 5) is None
        assert "Nothing was charged" in await press(row, "cancel")
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 10
        await bot.db.set_setting(g.id, "reward_request_channel_id", None)
        boss.voice.mute = False
        with pytest.raises(BotError, match="roles are above mine"):        # nowhere to ask
            await cog.do_mute(g, g.get_member(4), boss)
        await bot.db.close()
    run(go())


def test_discord_refusing_a_mute_asks_the_admins_but_other_errors_do_not():
    async def go():
        bot, g, announce, approvals, cog, boss, press = await manual_mute_setup()
        target = g.get_member(4)
        target.edit = refuse(400)
        with pytest.raises(BotError, match="refunded"):
            await cog.do_mute(g, g.get_member(2), target)
        assert approvals.posts == []
        target.edit = refuse(403)
        assert "asked the admins" in await cog.do_mute(g, g.get_member(2), target)
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 100
        assert "Discord refused" in (await bot.db.open_requests(g.id))[0]["why"]
        await bot.db.close()
    run(go())


@pytest.mark.parametrize("action", ["done", "cancel"])
def test_unmute_mcp_cannot_do_is_asked_for_once(action):
    async def go():
        bot, g, announce, approvals, cog, boss, press = await manual_mute_setup()
        await cog.do_mute(g, g.get_member(2), boss)
        boss.voice.mute = True
        await press((await bot.db.open_requests(g.id))[0])
        await end_mutes(bot)
        boss.edit = refuse(403)
        await cog.unmuter.coro(cog)
        await cog.unmuter.coro(cog)
        [row] = await bot.db.open_requests(g.id)
        assert row["kind"] == "unmute" and len(approvals.posts) == 2
        if action == "done":
            with pytest.raises(BotError, match="still server muted"):
                await press(row)
            boss.voice.mute = False
        await press(row, action)
        await cog.unmuter.coro(cog)
        assert await bot.db.active_mute(g.id, 5) is None and len(approvals.posts) == 2
        assert (await bot.db.get_member(g.id, 2))["cipher_shards"] == 60
        await bot.db.close()
    run(go())


def test_mute_request_audit_entries_are_rewards():
    from mcpbot.auditlog import tag_for
    for action in ("Mute", "Mute sent to admins", "Unmute completed by hand", "Mute cancelled"):
        assert tag_for(action) == "rewards"
    assert tag_for("Mute reward") == "settings"

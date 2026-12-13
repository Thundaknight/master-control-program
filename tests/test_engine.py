"""Rank engine against a real (in-memory) database and fake Discord members."""
from datetime import date, datetime, timedelta, timezone

from mcpbot import grid
from mcpbot.common import DEFAULT_WELCOME, render_welcome
from tests.fakes import mapped_guild, make_bot, run


def test_promotion_swaps_to_one_rank_role():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        m = guild.add_member(1, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 1)
        for _ in range(5):
            await bot.db.add_activity(guild.id, 1, 50, grid.local_day().isoformat(), messages=1, xp=3, energy=3)
        assert await bot.engine.check_promotion(m) == 2
        assert [r.id for r in m.roles] == [1002]
        row = await bot.db.get_member(guild.id, 1)
        assert row["current_rank"] == 2
        changes = await bot.db.rank_changes_between(guild.id, "0", "9")
        assert [(c["from_rank"], c["to_rank"], c["reason"]) for c in changes] == [(1, 2, "promotion")]
        assert await bot.engine.check_promotion(m) is None
        await bot.db.close()
    run(go())


def test_promotion_is_announced_without_pings():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        from tests.fakes import FakeChannel
        ch = guild.add_channel(FakeChannel(77, "promotions"))
        await bot.db.set_setting(guild.id, "promo_channel_id", 77)
        m = guild.add_member(1)
        await bot.db.add_activity(guild.id, 1, 50, grid.local_day().isoformat(), messages=5, xp=15, energy=15)
        await bot.engine.check_promotion(m)
        assert ch.sent == ["⬆️ Program upgrade complete: <@1> is now a **Role2**."]
        await bot.db.close()
    run(go())


def test_weekly_demotion_respects_upkeep_floor_and_hold():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        today = date(2026, 12, 14)   # a Monday
        last_week_day = date(2026, 12, 10).isoformat()
        for uid, rank, energy in [(1, 8, 119), (2, 8, 120), (3, 6, 0), (4, 5, 0), (5, 9, 0)]:
            guild.add_member(uid, roles=[guild.get_role(1000 + rank)])
            await bot.db.ensure_member(guild.id, uid, rank=rank)
            if energy:
                await bot.db.add_activity(guild.id, uid, 50, last_week_day, energy=energy)
        hold = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(timespec="seconds")
        await bot.db.set_hold(guild.id, 5, hold)
        dropped = await bot.engine.weekly_demotions(guild, today)
        assert sorted(dropped) == [(1, 8, 7), (3, 6, 5)]
        assert [r.id for r in guild.get_member(1).roles] == [1007]
        # Running again the same day does nothing.
        assert await bot.engine.weekly_demotions(guild, today) == []
        await bot.db.close()
    run(go())


def test_upkeep_warning_dm():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        await bot.db.set_setting(guild.id, "upkeep_warning", "dm")
        thursday = date(2026, 12, 17)
        m = guild.add_member(1)
        await bot.db.ensure_member(guild.id, 1, rank=8)
        await bot.db.add_activity(guild.id, 1, 50, "2026-12-15", energy=40)
        assert await bot.engine.upkeep_warnings(guild, thursday) == 1
        assert "40 of 120 Energy" in m.dms[0]
        assert await bot.engine.upkeep_warnings(guild, thursday) == 0
        await bot.db.close()
    run(go())


def test_energy_window_and_seed_is_idempotent():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        assert await bot.db.seed_ranks(guild.id, grid.DEFAULT_RANKS) == 0
        await bot.db.add_activity(guild.id, 1, 50, "2026-12-01", energy=10)
        await bot.db.add_activity(guild.id, 1, 51, "2026-12-07", energy=5)
        await bot.db.add_activity(guild.id, 1, 51, "2026-12-08", energy=7)
        assert await bot.db.energy_between(guild.id, 1, "2026-12-01", "2026-12-07") == 15
        row = await bot.db.get_member(guild.id, 1)
        assert row["energy"] == 22
        await bot.db.close()
    run(go())


def test_welcome_render():
    text = render_welcome(None, user="<@5>", server="Stormburst Network",
                          channels={"📜・channels-and-roles": 42, "general": 7})
    assert text.startswith("Hey <@5>! We're absolutely thrilled to welcome you to Stormburst Network,")
    assert text.endswith("Visit <#42> to see all channels and roles!")
    assert DEFAULT_WELCOME.count("{channel:") == 1
    assert render_welcome("Hi {user}, see {channel:rules} and {channel:123}", user="u", server="s",
                          channels={}) == "Hi u, see rules and <#123>"


def test_welcome_test_goes_to_audit_without_pings():
    async def go():
        from mcpbot.cogs.welcome import Welcome
        from tests.fakes import FakeChannel
        bot = await make_bot()
        guild = await mapped_guild(bot)
        audit_ch = guild.add_channel(FakeChannel(80, "audit"))
        sent = []

        async def send(content=None, **kw):
            sent.append((content, kw.get("allowed_mentions")))
        audit_ch.send = send
        m = guild.add_member(9)
        guild.text_channels = list(guild.channels)
        await Welcome(bot).send_welcome(m, channel=audit_ch, test=True)
        text, mentions = sent[0]
        assert text.startswith("🧪 **Welcome message test**") and "<@9>" in text
        assert mentions.users is False and mentions.everyone is False
        await bot.db.close()
    run(go())


def test_welcome_links_community_pages():
    text = render_welcome(None, user="<@5>", server="Stormburst Network", channels={"general": 1})
    assert "<id:customize>" in text
    assert render_welcome("{channel:Browse Channels} {channel:Server Guide} {channel:nope}", user="u",
                          server="s", channels={}) == "<id:browse> <id:guide> nope"


def test_v3_migration_merges_xp_into_energy(tmp_path):
    async def go():
        import aiosqlite
        from mcpbot import db as dbmod
        path = str(tmp_path / "old.db")
        conn = await aiosqlite.connect(path)
        for v in (1, 2):
            await conn.executescript(dbmod.MIGRATIONS[v])
        await conn.execute("PRAGMA user_version = 2")
        await conn.execute("INSERT INTO members (server_id, user_id, xp, energy, created_at) VALUES (1, 5, 50, 30, 'x')")
        await conn.execute("INSERT INTO ranks (server_id, rank_number, min_xp) VALUES (1, 3, 40)")
        await conn.commit()
        await conn.close()
        db = await dbmod.Database.open(path)
        m = await db.get_member(1, 5)
        assert (m["xp"], m["energy"]) == (50, 50)
        r = await db.get_rank(1, 3)
        assert (r["min_xp"], r["min_energy"]) == (0, 40)
        await db.close()
    run(go())

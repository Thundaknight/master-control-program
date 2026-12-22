"""Telemetry report: the pure rules, and gathering a day from fake channels and the database."""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

from mcpbot import telemetry as t
from mcpbot.cogs import telemetry as cog
from mcpbot.cogs.voice import VoiceTracker
from tests.fakes import FakeGuild, make_bot, run

PACIFIC = t.ZONE
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=PACIFIC)          # a Tuesday morning
START = datetime(2026, 12, 14, 9, 0, tzinfo=PACIFIC)          # the report covers 9 AM to 9 AM


def test_window_runs_from_report_to_report_and_is_named_for_yesterday():
    yesterday, start, end = t.report_window(NOW)
    assert yesterday == date(2026, 12, 14)
    assert start == START and end == NOW == START + timedelta(days=1)
    # A late or test run on the same morning still covers 9 AM yesterday to 9 AM today.
    assert t.report_window(datetime(2026, 12, 15, 9, 7, tzinfo=PACIFIC))[1:] == (START, NOW)
    # The window keeps to 9 AM Pacific, whatever zone `now` is given in.
    assert t.report_window(NOW.astimezone(timezone.utc))[1] == START


def test_thresholds_parse_and_fall_back():
    assert t.parse_thresholds("10, 20,30,40") == (10, 20, 30, 40)
    for bad in ("1,2,3", "5,4,6,7", "a,b,c,d", "0,1,2,3"):
        with pytest.raises(ValueError):
            t.parse_thresholds(bad)
    assert t.thresholds_of(None) == t.DEFAULT_THRESHOLDS


def test_bands_and_load():
    assert t.reading(0)[1] == "DORMANT"
    assert t.reading(40)[1] == "IDLE"
    assert t.reading(350)[1] == "POWER SURGE"
    loads = [t.reading(n)[0] for n in range(0, 600, 5)]
    assert loads == sorted(loads)      # load never goes down as activity goes up
    assert t.activity_units(10, 600) == 12


def test_lines_skip_empty_and_use_no_digits_in_ai_facts():
    assert t.build_lines(t.Stats()) == []
    stats = t.Stats(messages=120, voice_seconds=3600, voice_people=3, voice_peak=2, new_members=1,
                    rank_ups=[(5, "Tracer")], streamers=2, busiest=(9, 80),
                    decrypts=[t.DecryptRound(START, "CIPHER", 5, 42)], channel_names={9: "general"})
    lines = t.build_lines(stats, monday=False)
    keys = [line.key for line in lines]
    assert keys == ["activity", "new_members", "voice", "rank_ups", "streams", "busiest", "decrypt"]
    text = "\n".join(line.text for line in lines)
    assert "<@5> to Tracer" in text and "**CIPHER**, cracked by <@5>" in text
    assert "demotions" not in keys
    embed = t.build_embed(lines, t.builtin_quips(lines, date(2026, 12, 15)), START, date(2026, 12, 14))
    assert embed.title == t.TITLE
    noon = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)    # Dec 14 in every zone from UTC-11 to UTC+11
    assert f"<t:{int(noon.timestamp())}:D>" in embed.description
    assert embed.footer.text is None                     # "End of line." is the last thing in the post


def test_demotions_only_on_monday():
    stats = t.Stats(messages=5, demotions=2)
    assert "demotions" not in [x.key for x in t.build_lines(stats, monday=False)]
    assert "demotions" in [x.key for x in t.build_lines(stats, monday=True)]


def test_peak_people():
    a = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
    h = timedelta(hours=1)
    assert cog.peak_people([(a, a + 2 * h), (a + h, a + 3 * h), (a + 2 * h, a + 4 * h)]) == 2
    assert cog.peak_people([]) == 0


# ---- gathering ------------------------------------------------------------------------------------
class Perms(SimpleNamespace):
    pass


class Room:
    def __init__(self, id, name, kind=discord.ChannelType.text, messages=(), public=True, guild=None):
        self.id, self.name, self.type = id, name, kind
        self.category_id = None
        self.flags = SimpleNamespace(value=0)
        self.messages = list(messages)
        self.public = public
        self.guild = guild
        self.sent = []

    def permissions_for(self, who):
        if getattr(who, "is_everyone", False):
            return Perms(view_channel=self.public)
        return Perms(view_channel=True, read_message_history=True, send_messages=True, embed_links=True,
                     manage_threads=False)

    async def history(self, limit=None, after=None, before=None):
        for m in self.messages:
            if after <= m.created_at < before:
                yield m

    async def archived_threads(self, limit=None, **kw):
        return
        yield

    async def send(self, content=None, embed=None, **kw):
        self.sent.append(embed or content)


def msg(at, author=1, reactions=0, content="", files=(), bot=False):
    return SimpleNamespace(
        created_at=at, author=SimpleNamespace(id=author, bot=bot), content=content, is_system=lambda: False,
        reactions=[SimpleNamespace(count=reactions)] if reactions else [], jump_url=f"https://x/{at.hour}",
        attachments=[SimpleNamespace(content_type="image/png", filename=f) for f in files],
    )


def gather_guild():
    g = FakeGuild()
    g.default_role = SimpleNamespace(id=g.id, is_everyone=True)
    g.me = SimpleNamespace(id=999)
    g.forums, g.threads = [], []
    at = START + timedelta(hours=12)
    general = Room(10, "general", messages=[msg(at), msg(at, 2, reactions=4), msg(at, 3, bot=True),
                                             msg(at - timedelta(days=1)),
                                             msg(START - timedelta(minutes=1)),      # 8:59 AM: the report before
                                             msg(START + timedelta(hours=23, minutes=59))], guild=g)   # 8:59 next AM
    art = Room(11, "art", messages=[msg(at, 1, files=["a.png", "b.png"])], guild=g)
    staff = Room(12, "staff", messages=[msg(at), msg(at), msg(at)], public=False, guild=g)
    hidden = Room(13, "spoilers", messages=[msg(at)], guild=g)
    g.text_channels = [general, art, staff, hidden]
    for room in g.text_channels:
        g.add_channel(room)
    g.get_channel_or_thread = g.get_channel
    return g


def test_gather_counts_public_and_private_but_names_only_public():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        await bot.db.get_settings(g.id)
        await bot.db.set_channel_flag(g.id, 13, "excluded_from_report", True)
        await bot.db.add_watch(g.id, 11, "images")
        stats = await cog.gather(bot, g, await bot.db.get_settings(g.id), START, START + timedelta(days=1))
        assert stats.messages == 7                 # general 3 + art 1 + staff 3; bot, old and excluded skipped
        assert stats.busiest == (10, 3)            # staff is busier but not public
        assert stats.top_message[1] == 4
        assert 12 not in stats.channel_names
        assert stats.watches[0].count == 2
        await bot.db.close()
    run(go())


def test_gather_reads_rank_ups_streams_and_decrypt():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        g.text_channels = []
        s = await bot.db.get_settings(g.id)
        mid = t.utc_iso(START + timedelta(hours=13))
        await bot.db.add_stream_start(g.id, 1, 50, mid)
        await bot.db.add_stream_start(g.id, 1, 50, mid)
        rnd = await bot.db.create_round(g.id, "2026-12-14", "CIPHER")
        await bot.db.claim_win(rnd, 7, 10)
        await bot.db._run("UPDATE word_rounds SET started_at = ?, solved_at = ? WHERE id = ?",
                          (t.utc_iso(START + timedelta(hours=12)), t.utc_iso(START + timedelta(hours=12, minutes=30)), rnd))
        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert stats.streamers == 0                         # the switch is off by default
        await bot.db.set_setting(g.id, "report_streams", 1)
        s = await bot.db.get_settings(g.id)
        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert stats.streamers == 1                         # one person going live twice is one
        assert t.build_lines(stats)[0].text == "🔴 **1 program** went live in voice"
        began = START + timedelta(hours=12)
        assert stats.decrypts == [t.DecryptRound(began, None, 7, 30)]   # still open until the next noon: no word
        await bot.db.update_round(rnd, closed=1)
        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert stats.decrypts == [t.DecryptRound(began, "CIPHER", 7, 30)]
        await bot.db.close()
    run(go())


def test_open_unsolved_round_is_not_spoiled():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        g.text_channels = []
        await bot.db.create_round(g.id, "2026-12-14", "CIPHER")
        stats = await cog.gather(bot, g, await bot.db.get_settings(g.id), START, START + timedelta(days=1))
        assert stats.decrypts == []
        await bot.db.close()
    run(go())


def test_post_is_once_a_day_and_test_goes_to_audit():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        report = g.add_channel(Room(20, "telemetry", guild=g))
        audit = g.add_channel(Room(21, "audit", guild=g))
        await bot.db.get_settings(g.id)
        for key, value in (("report_enabled", 1), ("report_channel_id", 20), ("audit_channel_id", 21),
                           ("report_ai", 0)):
            await bot.db.set_setting(g.id, key, value)
        c = cog.Telemetry(bot)
        now = NOW
        await c.post(g, test=True, now=now)
        assert audit.sent and not report.sent
        assert (await c.post(g, now=now)).startswith("Posted")
        assert "already" in await c.post(g, now=now)
        assert len(report.sent) == 1
        await bot.db.close()
    run(go())


def test_deleted_temp_voice_channel_still_counts_in_its_category():
    """VoiceMaster's join-to-create channels are deleted when people leave, before the report runs."""
    async def go():
        bot = await make_bot()
        g = gather_guild()
        g.text_channels = []
        category = Room(30, "Game grid", kind=discord.ChannelType.category, guild=g)
        lobby = Room(31, "Join to create", kind=discord.ChannelType.voice, guild=g)
        lobby.category_id = 30
        g.add_channel(category)
        g.add_channel(lobby)
        await bot.db.add_watch(g.id, 30, "voice")
        s = await bot.db.get_settings(g.id)
        a, b = START + timedelta(hours=20), START + timedelta(hours=21)
        for uid in (1, 2):
            sid = await bot.db.open_voice(g.id, 999, uid, t.utc_iso(a), 30, "Thunder's room")   # 999 is deleted
            await bot.db.end_voice_session(sid, t.utc_iso(b))
        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert stats.voice_seconds == 7200 and stats.voice_people == 2 and stats.voice_peak == 2
        assert stats.voice_busiest is None                  # a deleted channel is never named
        watch = stats.watches[0]
        assert (watch.voice_seconds, watch.voice_people) == (7200, 2)
        await bot.db.close()
    run(go())


def test_greetings_use_the_servers_own_name():
    lines = [t.Line("activity", "x", 2)]
    friday = date(2026, 12, 18)
    assert t.builtin_quips(lines, friday, "Neon Harbor")["opener"].endswith("Good morning, Neon Harbor.")
    assert t.builtin_quips(lines, friday, "")["opener"].endswith("Good morning, programs.")
    assert t.builtin_quips(lines, friday, "**@Bad**`")["opener"].endswith("Good morning, Bad.")
    openers = {t.builtin_quips(lines, date(2026, 12, 1) + timedelta(days=i), "Neon Harbor")["opener"]
               for i in range(60)}
    assert not any("{server}" in o for o in openers)
    prompt = t.prompt_for(lines, t.Stats(), friday, server="Neon Harbor")
    assert "called Neon Harbor" in prompt and "greeting Neon Harbor" in prompt
    assert "community's Discord. The server's theme" in t.prompt_for(lines, t.Stats(), friday)


def test_watch_kinds_fold_to_all():
    assert t.watch_rows(["voice", "images"]) == ["images", "voice"]
    assert t.watch_rows(["images", "videos", "messages", "voice"]) == ["all"]
    assert t.watch_rows(["all", "bogus"]) == ["all"]
    assert t.watch_rows([]) == []
    assert t.watch_label(["all"]) == "All (images, videos, messages, voice)"
    assert t.watch_label(["messages", "images"]) == "Images, Messages"


# ---- every game's results ----------------------------------------------------------------------
def test_every_decrypt_round_is_listed_once():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        g.text_channels = []
        db = bot.db
        s = await db.get_settings(g.id)

        async def add(hours, length, word, solved_after=None, closed=1):
            began = START + timedelta(hours=hours)
            rnd = await db.create_round(g.id, began.date().isoformat(), word, slot=f"{began:%H:%M}",
                                        started_at=t.utc_iso(began), ends_at=t.utc_iso(began + timedelta(hours=length)))
            if solved_after is not None:
                await db.claim_win(rnd, 7, 10)
                await db.claim_late_solve(rnd, 8, 1)
                await db._run("UPDATE word_rounds SET solved_at = ? WHERE id = ?",
                              (t.utc_iso(began + timedelta(hours=solved_after)), rnd))
            await db.update_round(rnd, closed=closed)

        await add(-3, 6, "BEFORE", solved_after=1)      # solved before the window: the last report had it
        await add(-3.5, 6, "MISSED")                    # ran past 9 AM and ended unsolved inside the window
        await add(3, 6, "CIPHER", solved_after=2)
        await add(9, 6, "ROUTER")
        await add(15, 12, "SECRET", solved_after=1, closed=0)
        await add(21, 6, "ONGOING", closed=0)           # unsolved and still open: not mentioned
        await add(18, 6, "ENDSATNINE")                  # ends exactly at 9 AM: the next report's
        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert [(r.word, r.winner, r.minutes, r.later) for r in stats.decrypts] == [
            ("MISSED", None, None, 0), ("CIPHER", 7, 120, 1), ("ROUTER", None, None, 0), (None, 7, 60, 1)]
        text = t.build_lines(stats)[0].text
        assert text.startswith("🔐 **Decrypt the Grid**: 2 of 4 rounds cracked\n")
        assert "**CIPHER**, cracked by <@7> in 2h, then by 1 more" in text and "**ROUTER** went uncracked" in text
        assert "SECRET" not in text and "ONGOING" not in text
        following = await cog.gather(bot, g, s, START + timedelta(days=1), START + timedelta(days=2))
        assert [r.word for r in following.decrypts] == ["ENDSATNINE"]
        await db.close()
    run(go())


def test_gather_reads_every_other_game():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        g.text_channels = []
        db = bot.db
        s = await db.get_settings(g.id)
        began, ended = t.utc_iso(START + timedelta(hours=2)), t.utc_iso(START + timedelta(hours=8))
        inside = t.utc_iso(START + timedelta(hours=9))

        disc = await db.create_disk_round(g.id, "2026-12-14", "11:00", 1, "Tron", 1982, 6, began, ended)
        await db.disk_guess(disc, 1, True)
        await db.disk_guess(disc, 2, False)
        await db.set_disk_payout(disc, 1, 1, 5, 20)
        await db.close_disk_round(disc)
        unplayed = await db.create_disk_round(g.id, "2026-12-14", "12:00", 2, "Alien", 1979, 6, began, ended)
        await db.close_disk_round(unplayed)

        quiz = await db.create_quiz(g.id, "2026-12-14", 1, 2, 50, "50 51", began, ended)
        for uid, choice in ((50, 50), (3, 50), (4, 51)):          # 50 wrote the quote, so it isn't counted
            await db.add_quiz_guess(quiz, uid, choice, choice == 50)
        await db.claim_quiz_first(quiz, 3)
        await db.close_quiz(quiz)

        rows = json.dumps([{"q": "?", "choices": ["a", "b", "c", "d"], "answer": 0}] * 5)
        trivia = await db.create_trivia(g.id, "2026-12-14", rows, "builtin", 20, 2, 5, began, ended)
        await db.add_trivia_result(trivia, 5, 4, 8)
        await db.add_trivia_result(trivia, 6, 2, 4)
        await db.close_trivia(trivia)

        done = await db.create_surge(g.id, "2026-12-08", "messages", 500, 10, 20)      # its 7 days end on the 14th
        await db.update_surge(done, hit_at="2026-12-12T00:00:00+00:00", closed=1, paid_count=6, overcharge_level=2)
        running = await db.create_surge(g.id, "2026-12-14", "messages", 300, 10, 20)
        await db.update_surge(running, hit_at=inside)

        heist = await db.create_heist(g.id, "2026-12-14", 10, 0)
        await db._run("INSERT INTO heist_stakes (heist_id, user_id, amount) VALUES (?, 1, 5), (?, 2, 5)", (heist, heist))
        await db.resolve_heist(heist, "cracked")
        await db.update_heist(heist, resolved_at=inside, payout_total=30)

        await db.claim_streak(g.id, "2026-12-07", 10)
        await db.set_streak_paid(g.id, "2026-12-07", 9)
        await db._run("UPDATE cipher_streaks SET paid_at = ?", (inside,))

        stats = await cog.gather(bot, g, s, START, START + timedelta(days=1))
        assert stats.discs == [t.DiscRound("Tron (1982)", 2, 1, 1)]
        assert stats.recognizers == [t.RecognizerRound(2, 1, 3)]
        assert stats.trivia == [t.TriviaRound(5, [(5, 4), (6, 2)])]
        assert stats.surges == [t.SurgeResult("500 messages", True, True, 6, 2),
                                t.SurgeResult("300 messages", True, False)]
        assert stats.heists == [t.HeistResult(True, 2, 30)]
        assert stats.streak_paid == 9
        lines = t.build_lines(stats)
        assert [x.key for x in lines] == ["disc_check", "trivia", "recognizer", "energy_surge", "energy_surge",
                                          "data_heist", "cipher_streak"]
        facts = str(t.facts_for_ai(lines, stats, date(2026, 12, 15)))
        assert "<@" not in facts and "Tron" not in facts        # Gemini gets numbers only
        for days in (-1, 1):                                     # neither neighbouring report repeats them
            other = await cog.gather(bot, g, s, START + timedelta(days=days), START + timedelta(days=days + 1))
            assert not t.game_lines(other)
        await db.close()
    run(go())


def test_game_line_wording():
    assert t.disc_line([t.DiscRound("Tron (1982)", 3)]).text == "💿 Disc Check: **Tron (1982)** stumped 3 programs"
    both = t.disc_line([t.DiscRound("Tron (1982)", 3, 2, 5), t.DiscRound("Alien (1979)", 1)]).text
    assert both.startswith("💿 **Disc Check**: 1 of 2 films identified\n") and "won by <@5> (2 of 3 programs" in both
    assert t.trivia_line(t.TriviaRound(5, [(1, 5), (2, 5), (3, 1)])).text == \
        "🧠 Grid Trivia: **3 programs** played. Top score 5/5 by <@1> and <@2>"
    assert "Nobody got one right" in t.trivia_line(t.TriviaRound(5, [(1, 0)])).text
    assert "nobody picked the right author" in t.recognizer_line(t.RecognizerRound(2)).text
    assert "fell short of **500 messages**" in t.surge_line(t.SurgeResult("500 messages", False)).text
    assert "overcharged to x3. **4 programs** got paid" in t.surge_line(t.SurgeResult("x", True, True, 4, 3)).text
    assert "tripped the alarm" in t.heist_line(t.HeistResult(False, 2)).text
    many = t.decrypt_line([t.DecryptRound(START, "WORD")] * (t.MAX_ROUNDS + 2)).text
    assert many.count("\n") == t.MAX_ROUNDS + 1 and many.endswith("and 2 more")


def test_go_live_is_only_recorded_when_switched_on():
    async def go():
        bot = await make_bot()
        g = gather_guild()
        await bot.db.get_settings(g.id)
        room = Room(40, "Lounge", kind=discord.ChannelType.voice, guild=g)
        member = SimpleNamespace(id=5, bot=False, guild=g)
        quiet = SimpleNamespace(self_stream=False, channel=room)
        live = SimpleNamespace(self_stream=True, channel=room)
        tracker = VoiceTracker(bot)

        async def starts():
            return len(await bot.db.stream_starts_between(g.id, "2000", "3000"))

        await tracker.on_voice_state_update(member, quiet, live)
        assert await starts() == 0
        await bot.db.set_setting(g.id, "report_streams", 1)
        await tracker.on_voice_state_update(member, quiet, live)
        await tracker.on_voice_state_update(member, live, live)      # a mute mid-stream isn't a new one
        assert await starts() == 1
        await bot.db.close()
    run(go())

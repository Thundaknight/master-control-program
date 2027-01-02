"""Firewall Breach: the rules, a whole raid played through the cog, and the admin page."""
import json
import random
from datetime import timedelta, timezone
from types import SimpleNamespace

import aiosqlite
import discord
import pytest

from mcpbot import grid, raid, trivia
from mcpbot import web as w
from mcpbot.cogs import raid as cog_mod
from mcpbot.db import MIGRATIONS, SETTINGS_DEFAULTS, Database
from tests.fakes import FakeChannel, run
from tests.test_decrypt import GameChannel, Message
from tests.test_games import local, setup
from tests.test_web import client_for, patch_roles

FRIDAY = local(2026, 12, 25, 20).astimezone(timezone.utc)


# ---- rules ------------------------------------------------------------------------------------------------
def test_next_signup_is_the_coming_friday():
    assert raid.next_signup(local(2026, 12, 23, 12), 4, 20, grid.ZONE) == local(2026, 12, 25, 20)
    assert raid.next_signup(local(2026, 12, 25, 19), 4, 20, grid.ZONE) == local(2026, 12, 25, 20)
    assert raid.next_signup(local(2026, 12, 25, 20), 4, 20, grid.ZONE) == local(2027, 1, 1, 20)


def test_question_timer_and_queue():
    assert raid.question_minutes(100, 30, 5) == 5 and raid.question_minutes(0, 30, 5) == 30
    assert raid.question_minutes(40, 30, 5) == 20
    t = FRIDAY
    assert raid.advance_queue(t, 0, 4, 30, t + timedelta(minutes=29)) == (t, 0)
    assert raid.advance_queue(t, 0, 4, 5, t + timedelta(minutes=11)) == (t + timedelta(minutes=10), 2)
    assert raid.advance_queue(t, 1, 4, 5, t + timedelta(hours=9)) == (None, 4)           # full: the timer pauses
    assert raid.advance_queue(None, 4, 4, 5, t) == (None, 4)
    assert raid.advance_queue(None, 3, 4, 5, t) == (t, 3)                                # and restarts with room


def test_damage_and_breakout_stop():
    s = {**SETTINGS_DEFAULTS, "raid_scan_bonus": 50}
    assert [raid.question_damage(s, n, False) for n in range(4)] == [100, 75, 50, 25]
    assert [raid.question_damage(s, n, True) for n in range(4)] == [150, 112, 75, 37]
    assert raid.question_damage({**s, "raid_wrong_cut": 100, "raid_min_damage": 40}, 3, False) == 40
    assert raid.hit(4000, 4000, 100, 5, False) == (3900, 100, "")
    assert raid.hit(250, 4000, 100, 5, False) == (200, 50, "breakout")                   # stops at 5%
    assert raid.hit(4000, 4000, 9999, 5, False) == (200, 3800, "breakout")               # can't be skipped
    assert raid.hit(200, 4000, 100, 5, True) == (100, 100, "")
    assert raid.hit(100, 4000, 100, 5, True) == (0, 100, "won")
    assert raid.hit(100, 4000, 100, 0, False) == (0, 100, "won")                         # breakout off


def test_picture_changes_as_hp_drops():
    assert [raid.picture_stage(p) for p in (100, 76, 75, 51, 50, 26, 25, 6, 5, 0)] == \
        [100, 100, 75, 75, 50, 50, 25, 25, 5, 5]
    assert all((cog_mod.DATA / f"raid-{n}.jpg").is_file() for n in raid.PICTURES)


def test_alerts_fit_the_breakout_two_at_a_time():
    for seed in range(200):
        times = raid.alert_times(FRIDAY, 1800, 120, 8, random.Random(seed))
        assert len(times) == 8 and times == sorted(times)
        assert times[0] >= FRIDAY and times[-1] <= FRIDAY + timedelta(minutes=28)
        assert all(c - a >= timedelta(minutes=2) for a, c in zip(times, times[2:]))
    assert len(raid.alert_times(FRIDAY, 240, 120, 50, random.Random(1))) == 4                # only as many as fit
    assert raid.alert_times(FRIDAY, 60, 120, 8) == []
    assert len(raid.alert_times(FRIDAY, 900, 30, 20, random.Random(1))) == 20            # the default breakout


def test_alert_time_and_heal_ranges():
    assert raid.alert_seconds(SETTINGS_DEFAULTS) == (20, 30)
    assert raid.alert_seconds({"raid_alert_low": 40, "raid_alert_high": 15}) == (15, 40)
    rng = random.Random(1)
    assert {raid.heal_roll(SETTINGS_DEFAULTS, rng) for _ in range(300)} == {1, 2, 3, 4, 5}
    assert raid.seconds_text(20, 30) == "20 to 30 seconds" and raid.seconds_text(25, 25) == "25 seconds"
    assert raid.seconds_text(120, 120) == "2 minutes"


def test_healing_is_capped():
    assert raid.heal_amount(4000, 200, 10, 0, 25) == (400, 10)
    assert raid.heal_amount(4000, 1000, 10, 20, 25) == (200, 5)
    assert raid.heal_amount(4000, 1200, 10, 25, 25) == (0, 0)


def test_ciphers_decode():
    assert raid.encode("shift", "XYZ", 3) == "ABC" and raid.encode("mirror", "ABZ") == "ZYA"
    assert raid.encode("numbers", "ACE") == "1-3-5" and raid.encode("reverse", "GRID") == "DIRG"
    assert raid.encode("morse", "SOS") == "... / --- / ..." and raid.encode("binary", "A") == "01000001"
    assert len(raid.MORSE) == 26 and len(set(raid.MORSE.values())) == 26
    for seed in range(60):
        c = raid.make_cipher("LEVEL", "Flat", random.Random(seed))
        assert "LEVEL" not in c["text"] and raid.cipher_solved(c, " level ") and not raid.cipher_solved(c, "lever")
        assert "LEVEL" not in raid.cipher_text(c)


def test_intel_always_holds_the_answer():
    q = trivia.Question("Which one is it?", ["a", "b", "c", "d"], 2)
    for seed in range(30):
        picks = [int(i) for i in raid.pick_intel(q, random.Random(seed)).split(",")]
        assert len(picks) == 2 and 2 in picks and picks == sorted(picks)


def test_phrases_and_gemini_extras():
    assert raid.phrase_key("  NEON   Horizon! ") == "neon horizon"
    assert all(raid.phrase_key(p) == p for p in raid.PHRASES)
    words, phrases = raid.parse_extras("```json\n" + json.dumps({
        "words": [{"word": "laser", "hint": "A thin beam"}, {"word": "two words", "hint": "x"}, {"word": "ox", "hint": ""},
                  {"word": "Tunnel", "hint": "A tunnel under a hill"}, "junk"],
        "phrases": ["Neon Tide!", "one", "far too many words here", 7]}) + "\n```")
    assert words == [("LASER", "A thin beam"), ("TUNNEL", "")] and phrases == ["neon tide"]
    for bad in (None, "nope", "[]", '{"words": 3, "phrases": null}'):
        assert raid.parse_extras(bad) == ([], [])


def test_uneven_team_warning():
    assert raid.short_roles({"breaker": 2}, "breaker", 3) == []
    assert raid.short_roles({"breaker": 6, "scanner": 5}, "breaker", 3) == ["patcher"]
    assert raid.crowded_text({"breaker": 6}, "breaker", ["scanner", "patcher"]) == \
        "6 players are already Breakers and nobody is a Scanner or Patcher. Do you really want this?"
    assert "only 1 is a Scanner" in raid.crowded_text({"breaker": 6, "scanner": 1}, "breaker", ["scanner", "patcher"])


def player(uid, role, **kw):
    base = dict(user_id=uid, role=role, answers_right=0, damage=0, scans=0, charges=0, restored=0, typed=0, blocks=0)
    return {**base, **kw}


def test_synergy_counts_active_players():
    assert raid.synergy({"breaker": 6, "scanner": 2, "patcher": 2}, 30)
    assert not raid.synergy({"breaker": 7, "scanner": 2, "patcher": 2}, 30)
    assert not raid.synergy({"breaker": 6, "scanner": 6}, 30)
    assert raid.active_teams([player(1, "breaker", answers_right=1), player(2, "scanner"), player(3, None, typed=4)]) == \
        {"breaker": 1, "scanner": 0, "patcher": 0}


def test_payouts():
    pay = raid.Pay(minimum=3, base=15, pool=10, synergy=5, finisher=10, loss_pct=50)
    crew = [player(1, "breaker", answers_right=30, damage=3000), player(2, "breaker", answers_right=10, damage=1000),
            player(3, "scanner", scans=5), player(4, "patcher", charges=1, restored=40, typed=2),
            player(5, None, typed=3), player(6, "scanner")]
    won = raid.payouts(crew, pay, True, True, finisher_id=2)
    # Breakers share 2 x 10 three to one; a lone Scanner or Patcher gets a full 10 however few actions it took.
    assert won == {1: 15 + 15 + 5, 2: 15 + 5 + 5 + 10, 3: 30, 4: 30, 5: 15}
    lost = raid.payouts(crew, pay, False, False, finisher_id=2)
    assert lost == {1: 15, 2: 10, 3: 13, 4: 13, 5: 8}


def test_text():
    assert raid.percent(1, 4000) == 1 and raid.percent(0, 4000) == 0 and len(raid.bar(37)) == raid.BAR_CELLS
    assert raid.length_text(90) == "1.5 hours" and raid.length_text(60) == "1 hour" and raid.length_text(48 * 60) == "48 hours"
    assert cog_mod.parse_id("mcp:raid:ans:12:3") == ("ans", 12, "3")
    assert cog_mod.parse_id("mcp:raid:charge:4") == ("charge", 4, "")
    assert cog_mod.parse_id("mcp:raid:x") is None and cog_mod.parse_id("mcp:trivia:a:1") is None


# ---- the cog ----------------------------------------------------------------------------------------------
class RaidMessage(Message):
    pinned = False

    async def pin(self):
        self.pinned = True

    def take(self, files):
        """Like Discord: an uploaded picture's embed comes back with a link to it."""
        self.files = [f.filename for f in files]
        if self.files:
            assert self.embed.image.url == f"attachment://{self.files[0]}"
            self.embed.set_image(url=f"https://cdn.test/{self.files[0]}")

    async def edit(self, embed=None, view=None, attachments=None):
        self.embed, self.view = embed, view
        if attachments is not None:
            self.uploads = getattr(self, "uploads", 0) + 1
            self.take(attachments)
        return self

    @property
    def embeds(self):
        return [self.embed]


class RaidChannel(GameChannel):
    type = discord.ChannelType.text
    position = 0

    async def send(self, content=None, embed=None, view=None, allowed_mentions=None, **kw):
        self.next_id += 1
        msg = RaidMessage(self.id * 10000 + self.next_id, embed, view, self)
        msg.content, msg.allowed = content, allowed_mentions
        msg.take([kw["file"]] if kw.get("file") else [])
        self.messages[msg.id] = msg
        self.sent.append(msg)
        return msg

    def titles(self):
        return [m.embed.title for m in self.messages.values()]


class Response:
    def __init__(self):
        self.sent, self.edits, self.modal = [], [], None

    async def send_message(self, text=None, **kw):
        assert kw["ephemeral"]
        self.sent.append(SimpleNamespace(text=text, view=kw.get("view")))

    async def edit_message(self, **kw):
        self.edits.append(SimpleNamespace(text=kw["content"], view=kw["view"]))

    async def send_modal(self, modal):
        self.modal = modal


class Raid:
    """A server with a raid cog, a clock and shorthand for pressing buttons."""

    @classmethod
    async def make(cls, **settings):
        self = cls()
        self.bot, self.guild, self.channel = await setup(RaidChannel)
        self.db = self.bot.db
        self.general, self.lounge = (self.guild.add_channel(RaidChannel(i, n)) for i, n in ((70, "general"), (71, "lounge")))
        self.guild.text_channels = [self.channel, self.general, self.lounge]
        self.guild.default_role = SimpleNamespace(id=self.guild.id)
        for key, value in {"raid_enabled": 1, "raid_payouts": 1, **settings}.items():
            await self.db.set_setting(self.guild.id, key, value)
        self.cog = cog_mod.FirewallBreach(self.bot)
        self.cog.rng = random.Random(5)
        self.now = FRIDAY
        return self

    async def tick(self, **later):
        self.now += timedelta(**later)
        await self.cog.tick(self.guild, self.now)
        return await self.raid()

    async def raid(self):
        return (await self.db.recent_raids(self.guild.id))[0]

    def member(self, uid):
        return self.guild.get_member(uid) or self.guild.add_member(uid)

    async def press(self, uid, action, ident, value=""):
        response = Response()
        i = SimpleNamespace(guild=self.guild, guild_id=self.guild.id, user=self.member(uid), response=response)
        await self.cog.press(i, action, ident, str(value), now=self.now)
        return (response.edits or response.sent or [response])[-1]

    async def solve(self, uid, question_id, text):
        response = Response()
        i = SimpleNamespace(guild=self.guild, guild_id=self.guild.id, user=self.member(uid), response=response)
        await self.cog.solve_cipher(i, question_id, text, now=self.now)
        return response.sent[-1].text

    async def say(self, uid, text, channel=None):
        async def react(emoji):
            pass
        return await self.cog.typed(SimpleNamespace(guild=self.guild, author=self.member(uid), content=text,
                                                    channel=channel or self.channel, add_reaction=react), now=self.now)

    async def question(self):
        rows = await self.db.raid_questions((await self.raid())["id"], "open")
        return rows[0] if rows else None

    async def right(self, uid):
        q = await self.question()
        return await self.press(uid, "ans", q["id"], json.loads(q["question"])["answer"])

    async def start(self, roles=("scanner", "breaker", "patcher"), fight_minutes=48 * 60):
        """A raid in its fight, with members 1, 2, 3... in `roles`."""
        await self.db.create_raid(self.guild.id, cog_mod.iso(self.now), 480, fight_minutes)
        r = await self.tick()
        for uid, role in enumerate(roles, 1):
            await self.press(uid, "join", r["id"], role)
        return await self.tick(hours=8)


@pytest.fixture(autouse=True)
def no_gemini(monkeypatch):
    async def silent(prompt, **kw):
        return None
    monkeypatch.setattr(cog_mod, "gemini_text", silent)


def test_signup_opens_on_time_and_sets_the_boss_hp():
    async def go():
        t = await Raid.make(raid_scanner_role_id=501)
        scanner_role = t.guild.add_role(501, "Scanners")
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        t.now -= timedelta(minutes=5)
        await t.cog.tick(t.guild, t.now)
        assert not t.channel.messages
        r = await t.tick(minutes=5)
        post = t.channel.messages[r["message_id"]]
        assert r["status"] == "signup" and post.pinned and post.embed.title == "🧱 Firewall Breach"
        assert "You're a **Scanner**" in (await t.press(1, "join", r["id"], "scanner")).text
        assert scanner_role in t.member(1).roles
        assert "can't be changed" in (await t.press(1, "join", r["id"], "breaker")).text
        await t.press(2, "join", r["id"], "breaker")
        await t.press(3, "join", r["id"], "patcher")
        assert [b.label for b in post.view.children] == ["Scanner (1)", "Breaker (1)", "Patcher (1)"]
        r = await t.tick(hours=8)
        assert r["status"] == "fight" and r["hp"] == r["max_hp"] == 2600 and r["capacitor"] == 100
        assert when_hours(r["fight_at"], r["ends_at"]) == 48
        q = await t.question()
        assert q["n"] == 1 and q["source"] == "builtin" and q["message_id"] in t.channel.messages
        await t.db.close()
    run(go())


def when_hours(a, b):
    return (cog_mod.when(b) - cog_mod.when(a)).total_seconds() / 3600


def test_too_few_players_extends_once_then_calls_it_off():
    async def go():
        t = await Raid.make()
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        r = await t.tick()
        await t.press(1, "join", r["id"], "breaker")
        r = await t.tick(hours=8)
        assert r["status"] == "signup" and r["extended"] and "⏳ Sign-up extended" in t.channel.titles()
        r = await t.tick(hours=8)
        assert r["status"] == "cancelled" and r["settled"] and "🧱 Raid called off" in t.channel.titles()
        assert t.channel.messages[r["message_id"]].view is None
        await t.db.close()
    run(go())


def test_scheduled_raid_is_dropped_when_off_or_long_missed():
    async def go():
        t = await Raid.make(raid_enabled=0)
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        assert (await t.tick())["note"] == "Firewall Breach was off"
        await t.db.set_setting(t.guild.id, "raid_enabled", 1)
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY + timedelta(minutes=1)), 480, 2880)
        r = await t.tick(hours=30)
        assert r["status"] == "cancelled" and "offline" in r["note"] and not t.channel.messages
        await t.db.close()
    run(go())


def test_crowded_team_asks_first():
    async def go():
        t = await Raid.make()
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        r = await t.tick()
        for uid in (1, 2, 3):
            await t.press(uid, "join", r["id"], "breaker")
        ask = await t.press(4, "join", r["id"], "breaker")
        assert ask.text.startswith("3 players are already Breakers")
        assert [b.label for b in ask.view.children] == ["Join anyway as Breaker", "Join as Scanner", "Join as Patcher"]
        assert await t.db.raid_player(r["id"], 4) is None
        assert "**Breaker**" in (await t.press(4, "sure", r["id"], "breaker")).text
        assert (await t.db.raid_teams(r["id"])) == {"breaker": 4}
        await t.db.close()
    run(go())


def test_scan_answer_and_charge():
    async def go():
        t = await Raid.make()
        r = await t.start(("scanner", "breaker", "patcher", "breaker"))
        q = await t.question()
        answer = json.loads(q["question"])["answer"]
        wrong = [i for i in range(4) if i != answer]
        assert "Only Breakers" in (await t.press(1, "ans", q["id"], answer)).text
        assert "Only Scanners" in (await t.press(2, "scan", q["id"])).text
        # A blind miss: -50%, the choice is crossed out, less damage, and that Breaker waits 2 minutes.
        assert "dropped to 50%" in (await t.press(2, "ans", q["id"], wrong[0])).text
        assert "Try again" in (await t.press(2, "ans", q["id"], answer)).text
        assert "ruled out" in (await t.press(4, "ans", q["id"], wrong[0])).text
        post = t.channel.messages[q["message_id"]]
        assert "**75** damage" in post.embed.description and post.view.children[wrong[0]].disabled
        # The Scanner solves the cipher, with a wait after a wrong try.
        assert "```" in (await t.press(1, "scan", q["id"])).text
        word = json.loads(q["cipher"])["word"]
        assert "isn't the word" in await t.solve(1, q["id"], "nope")
        assert "recharging" in await t.solve(1, q["id"], word)
        t.now += timedelta(seconds=16)
        assert (await t.press(1, "solve", q["id"])).modal is not None
        assert "Tell the Breakers" in await t.solve(1, q["id"], word.lower())
        assert "Tell the Breakers" in (await t.press(1, "scan", q["id"])).text
        # After a scan a miss costs 20%.
        assert "dropped to 30%" in (await t.press(4, "ans", q["id"], wrong[1])).text
        t.now += timedelta(minutes=2)
        assert "**50** damage" in (await t.press(2, "ans", q["id"], answer)).text
        r = await t.raid()
        assert r["hp"] == r["max_hp"] - 50 and r["capacitor"] == 20
        assert t.channel.messages[q["message_id"]].view is None
        assert "Too late" in (await t.press(4, "ans", q["id"], answer)).text
        # Charging: the phrase is private, each person counts once, and the Patcher gets the credit.
        assert "Only Patchers" in (await t.press(1, "charge", r["id"])).text
        text = (await t.press(3, "charge", r["id"])).text
        phrase = (await t.db.raid_charges(r["id"]))[0]["phrase"]
        assert phrase in text and all(phrase not in str(m.embed.description) for m in t.channel.messages.values())
        assert await t.say(3, phrase.upper() + "!") and await t.say(9, phrase) and not await t.say(9, phrase)
        assert not await t.say(1, phrase, t.general) and not await t.say(1, "something else")
        assert (await t.raid())["capacitor"] == 40
        patcher, helper = await t.db.raid_player(r["id"], 3), await t.db.raid_player(r["id"], 9)
        assert (patcher["restored"], patcher["charges"], patcher["typed"]) == (20, 1, 1)
        assert helper["role"] is None and helper["typed"] == 1
        t.now += timedelta(minutes=16)
        assert not await t.say(1, phrase) and "cooling down" in (await t.press(3, "charge", r["id"])).text
        await t.db.close()
    run(go())


def test_questions_follow_the_timer_and_survive_a_restart():
    async def go():
        t = await Raid.make()
        await t.start()
        first = await t.question()
        r = await t.tick(minutes=11)
        assert r["queued"] == 2 and (await t.question())["id"] == first["id"]
        await t.right(2)
        second = await t.question()                                    # the queue fills in straight away
        assert second["n"] == 2 and (await t.raid())["queued"] == 1
        t.cog = cog_mod.FirewallBreach(t.bot)
        before = len(t.channel.messages)
        r = await t.tick(hours=5)
        assert r["queued"] == 4 and r["timer_from"] is None and len(t.channel.messages) == before
        await t.right(2)
        assert (await t.raid())["timer_from"] is not None
        texts = [json.loads(q["question"])["q"] for q in await t.db.recent_raid_questions(t.guild.id)]
        assert len(texts) == len(set(texts)) == 3
        await t.db.close()
    run(go())


def test_late_joiner_can_add_hp_and_nothing_says_so():
    async def go():
        t = await Raid.make(raid_late_chance=100)
        r = await t.start()
        await t.right(2)
        reply = (await t.press(7, "join", r["id"], "breaker")).text
        r = await t.raid()
        assert (r["hp"], r["max_hp"]) == (2700, 2800) and "HP" not in reply
        assert not any("7" == m.content for m in t.channel.sent)
        await t.db.set_setting(t.guild.id, "raid_late_chance", 0)
        await t.press(8, "join", r["id"], "breaker")
        assert (await t.raid())["max_hp"] == 2800
        await t.db.close()
    run(go())


async def to_breakout(t):
    r = await t.start()
    await t.db.update_raid(r["id"], hp=150)                            # 5% of 2,600 is 130
    await t.right(2)
    return await t.raid()


def test_breakout_blocks_heals_and_finishes_with_a_win():
    async def go():
        t = await Raid.make(rank_bonus_games="raid")
        await t.db.ensure_member(t.guild.id, 2, rank=9)                # x5
        r = await to_breakout(t)
        assert r["status"] == "breakout" and r["hp"] == 130 and await t.question() is None
        call = next(m for m in t.channel.sent if m.embed.title == "🚨 Breakout!")
        assert "<@1>" in call.content and "<@3>" in call.content        # no raid roles set: the players are pinged
        assert "closed" in (await t.press(8, "join", r["id"], "breaker")).text
        assert "within 20 to 30 seconds" in call.embed.description
        blocked, posts = 0, lambda: {**t.general.messages, **t.lounge.messages}
        for _ in range(1000):
            r = await t.tick(seconds=1)
            for a in await t.db.raid_alerts(r["id"]):
                if a["status"] == "up" and blocked < 4:
                    assert a["channel_id"] in (70, 71)                 # never the raid's own channel
                    if "Blocked!" in (await t.press(20 + blocked, "block", a["id"])).text:
                        blocked += 1
                        assert "first" in (await t.press(30, "block", a["id"])).text
            alerts = await t.db.raid_alerts(r["id"])
            assert sum(a["status"] == "up" for a in alerts) <= 2
            # Blocked or missed, a post is there until its time runs out and no longer.
            assert set(posts()) == {a["message_id"] for a in alerts if a["expires_at"] and r["status"] == "breakout"
                                    and t.now < cog_mod.when(a["expires_at"])}
            if r["status"] == "fight":
                break
        alerts = await t.db.raid_alerts(r["id"])
        assert sorted(a["status"] for a in alerts) == ["blocked"] * 4 + ["missed"] * 16
        assert all(1 <= a["heal_pct"] <= 5 for a in alerts) and sum(a["heal_pct"] for a in alerts) > 25
        assert r["status"] == "fight" and r["breakout_done"] and r["healed_pct"] == 25
        assert r["hp"] == 130 + sum(2600 * p // 100 for p in heals(alerts, 25))
        assert not t.general.messages and not t.lounge.messages         # the alert posts are cleaned up
        assert r["queued"] == 3 and await t.question() is not None
        await t.db.update_raid(r["id"], hp=100)
        assert "finishing blow" in (await t.right(2)).text
        r = await t.raid()
        assert r["status"] == "won" and r["settled"] and r["finisher_id"] == 2 and r["hp"] == 0
        report = next(m.embed for m in t.channel.sent if m.embed.title == "🏆 Firewall breached")
        assert any(f.name == "🚨 Breakout" and f.value == "4 of 20 blocked" for f in report.fields)
        # Base needs 3 useful things; the pool and the finishing blow don't. Rank 9 multiplies it all by 5.
        assert (await t.db.raid_player(r["id"], 2))["answers_right"] == 2
        assert (await t.db.get_member(t.guild.id, 2))["cipher_shards"] == (10 + 10) * 5
        await t.tick(hours=1)
        assert (await t.db.get_member(t.guild.id, 2))["cipher_shards"] == 100      # paid once
        await t.db.close()
    run(go())


def test_alert_clock_ticks_when_an_alert_is_due(monkeypatch):
    async def go():
        t = await Raid.make()
        r = await to_breakout(t)
        first = cog_mod.when((await t.db.raid_alerts(r["id"]))[0]["due_at"])
        assert t.cog.alert_next[t.guild.id] == first
        for late, status in ((-1, "waiting"), (0, "up")):
            monkeypatch.setattr(cog_mod, "utcnow", lambda: first + timedelta(seconds=late))
            await t.cog.alert_clock.coro(t.cog)
            assert (await t.db.raid_alerts(r["id"]))[0]["status"] == status
        assert t.cog.alert_next[t.guild.id] > first
        await t.db.close()
    run(go())


def test_old_breakout_defaults_move_and_changed_ones_stay(tmp_path):
    async def go():
        path = str(tmp_path / "old.db")
        old = await aiosqlite.connect(path)
        for v in range(1, 53):
            await old.executescript(MIGRATIONS[v])
        await old.execute("PRAGMA user_version = 52")
        await old.execute("INSERT INTO settings (server_id) VALUES (1)")
        await old.execute("INSERT INTO settings (server_id, raid_alerts, raid_heal_high) VALUES (2, 6, 8)")
        await old.commit()
        await old.close()
        db = await Database.open(path)
        await db.set_setting(3, "raid_enabled", 1)                     # a server added after the update
        keys = ("raid_breakout_minutes", "raid_alert_low", "raid_alert_high", "raid_alerts", "raid_heal_low",
                "raid_heal_high")
        got = {sid: [(await db.get_settings(sid))[k] for k in keys] for sid in (1, 2, 3)}
        assert got == {1: [15, 20, 30, 20, 1, 5], 2: [15, 20, 30, 6, 5, 8], 3: [15, 20, 30, 20, 1, 5]}
        await db.close()
    run(go())


def heals(alerts, cap):
    left = cap
    for a in alerts:
        if a["status"] == "missed":
            got = min(a["heal_pct"], left)
            left -= got
            yield got


def test_breakout_extends_a_raid_that_was_about_to_end():
    async def go():
        t = await Raid.make()
        r = await to_breakout(t)
        await t.db.update_raid(r["id"], ends_at=cog_mod.iso(t.now + timedelta(minutes=5)))
        r = await t.tick(minutes=40)                                   # offline: missed alerts nobody saw don't heal
        assert r["status"] == "fight" and r["hp"] == 130
        assert {a["status"] for a in await t.db.raid_alerts(r["id"])} == {"skipped"}
        assert cog_mod.when(r["ends_at"]) == t.now + timedelta(minutes=60)
        await t.db.close()
    run(go())


def test_boss_picture_follows_the_hp():
    async def go():
        g = await Raid.make()
        r = await g.start()
        post = g.channel.messages[r["message_id"]]
        assert post.files == ["raid-100.jpg"] and not hasattr(post, "uploads")            # the sign-up upload is reused
        for hp, name in ((r["max_hp"] * 74 // 100, "raid-75.jpg"), (r["max_hp"] * 70 // 100, "raid-75.jpg"),
                         (r["max_hp"] // 5, "raid-25.jpg")):
            await g.db.update_raid(r["id"], hp=hp)
            await g.tick(seconds=10)
            assert post.files == [name] and post.embed.image.url == f"https://cdn.test/{name}"
        assert post.uploads == 2
        g.cog = cog_mod.FirewallBreach(g.bot)                                              # a restart uploads it again
        await g.tick(seconds=10)
        assert post.uploads == 3 and post.files == ["raid-25.jpg"]
        await g.db.set_setting(g.guild.id, "raid_picture", 0)
        await g.tick(seconds=10)
        assert post.files == [] and not post.embed.image
    run(go())


def test_no_attach_files_still_posts_the_raid():
    async def go():
        g = await Raid.make()
        g.channel.guild, g.guild.me = g.guild, SimpleNamespace(id=1)
        g.channel.permissions_for = lambda who: SimpleNamespace(attach_files=False)
        r = await g.start()
        post = g.channel.messages[r["message_id"]]
        assert post.files == [] and not post.embed.image
    run(go())


def test_loss_pays_half_and_reports_from_a_temporary_channel():
    async def go():
        t = await Raid.make(raid_breaker_role_id=502, raid_category_id=90, raid_announce_channel_id=70, raid_pay_min=1)
        role = t.guild.add_role(502, "Breakers")
        t.guild.add_channel(SimpleNamespace(id=90, name="Raids", type=discord.ChannelType.category, category_id=None))

        async def create(name, category=None, reason=None):
            made = t.guild.add_channel(RaidChannel(99, name, category_id=category.id))

            async def delete(reason=None):
                t.guild.channels_by_id.pop(99)
            made.delete = delete
            t.channel = made
            return made
        t.guild.create_text_channel = create
        keeper = t.member(4)
        keeper.roles.append(role)                                       # had the role before the raid
        r = await t.start(("scanner", "breaker", "patcher", "breaker"))
        assert r["channel_id"] == 99 and role in t.member(2).roles
        await t.right(2)
        r = await t.tick(hours=48)
        assert r["status"] == "lost" and t.guild.get_channel(99) is None
        report = t.general.sent[-1].embed
        assert report.description.startswith("**The Grid thanks you for your service.**")
        assert "Half the Cipher Shards were paid." in report.description
        assert (await t.db.get_member(t.guild.id, 2))["cipher_shards"] == 13      # half of 15 + 10, rounded
        assert role not in t.member(2).roles and role in keeper.roles
        await t.db.close()
    run(go())


def test_payouts_off_pays_nothing_and_promises_nothing():
    async def go():
        t = await Raid.make(raid_payouts=0)
        assert SETTINGS_DEFAULTS["raid_payouts"] == 0 and SETTINGS_DEFAULTS["raid_enabled"] == 0
        await t.start()
        assert not any(f.name.startswith("Rewards") for f in t.channel.sent[0].embed.fields)
        await t.right(2)
        await t.tick(hours=48)
        assert "Cipher Shards" not in str(t.channel.sent[-1].embed.to_dict())
        assert await t.db.shard_history(t.guild.id) == []
        await t.db.close()
    run(go())


def test_gemini_writes_ahead(monkeypatch):
    async def fake(prompt, **kw):
        assert kw["label"] == "Firewall Breach"
        if "trivia questions" in prompt:
            return json.dumps([{"question": f"Raid question number {i}?", "correct": "Yes", "wrong": ["No", "Maybe", "Never"]}
                               for i in range(5)])
        return json.dumps({"words": [{"word": "laser", "hint": "A thin beam"}], "phrases": ["neon tide"]})
    monkeypatch.setattr(cog_mod, "gemini_text", fake)

    async def go():
        t = await Raid.make()
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        r = await t.tick()
        await t.cog.filling[t.guild.id]
        stock = await t.db.raid_questions(r["id"], "stock")
        assert len(stock) == 5 and "LASER" in {json.loads(q["cipher"])["word"] for q in stock}
        assert json.loads((await t.raid())["phrases"]) == ["neon tide"]
        assert await t.cog.fill(t.guild.id, r["id"], t.now) == 0        # the same questions again: none are added
        for uid, role in ((1, "breaker"), (2, "patcher"), (3, "scanner")):
            await t.press(uid, "join", r["id"], role)
        await t.tick(hours=8)
        assert (await t.question())["source"] == "gemini"
        await t.db.update_raid(r["id"], capacitor=50)
        assert "neon tide" in (await t.press(2, "charge", r["id"])).text
        await t.db.close()
    run(go())


def test_announcements_ping_only_the_picked_role():
    async def go():
        t = await Raid.make(raid_announce=1, raid_ping_role_id=503)
        role = t.guild.add_role(503, "Raiders")
        await t.db.create_raid(t.guild.id, cog_mod.iso(FRIDAY), 480, 2880)
        t.now -= timedelta(hours=20)
        await t.cog.tick(t.guild, t.now)
        await t.cog.tick(t.guild, t.now)
        assert len(t.channel.sent) == 1 and t.channel.sent[0].content == role.mention
        assert t.channel.sent[0].allowed.roles == [role] and not t.channel.sent[0].allowed.everyone
        await t.tick(hours=20)
        assert "🧱 Raid sign-up is open" in t.channel.titles()
        await t.db.close()
    run(go())


def test_joining_never_gives_the_admin_role():
    async def go():
        t = await Raid.make(raid_scanner_role_id=504, admin_role_id=504)
        t.guild.add_role(504, "Admins")
        await t.start()
        assert not t.member(1).roles
        await t.db.close()
    run(go())


# ---- the admin page ---------------------------------------------------------------------------------------
class Chan(FakeChannel):
    type = discord.ChannelType.text


def test_admin_page():
    async def go():
        bot, guild, client, csrf = await client_for()
        for rid, perms in ((601, {}), (602, {"manage_messages": True})):
            role = guild.add_role(rid, f"Extra{rid}")
            role.position, role.permissions = 1, SimpleNamespace(**perms)
        patch_roles(guild)
        guild.get_role = guild.roles.get
        game = cog_mod.FirewallBreach(bot)
        bot.get_cog = lambda name: game if name == "FirewallBreach" else None
        base = f"/s/{guild.id}"

        async def post(path, **data):
            resp = await client.post(base + path, data={"csrf": csrf, **data}, allow_redirects=False)
            assert resp.status == 302, await resp.text()
            return resp.headers["Location"]

        from mcpbot import webraid
        for view, _ in webraid.VIEWS:
            resp = await client.get(f"{base}/raid?view={view}")
            assert resp.status == 200, (view, await resp.text())
        assert "aren't told" in w.html.unescape(await (await client.get(f"{base}/raid?view=fight")).text())

        # Every section saves its own defaults without a complaint.
        for section in webraid.SECTION_VIEWS:
            data = {k: SETTINGS_DEFAULTS[k] for k, _, _, kind in w.SECTIONS[section]
                    if SETTINGS_DEFAULTS[k] or kind.startswith("int")}
            assert "msg=Nothing" in await post(f"/save/{section}", **data), section
        settings = await bot.db.get_settings(guild.id)
        keys = {k for s in webraid.SECTION_VIEWS for k, *_ in w.SECTIONS[s]}
        assert keys == {k for k in settings if k.startswith("raid_")}             # everything is editable

        roles = {"raid_role_warning": "1", "raid_role_gap": "3"}
        assert "moderator" in await post("/save/raid_roles", raid_breaker_role_id="602", **roles)
        assert "rank%20role" in await post("/save/raid_roles", raid_breaker_role_id="1003", **roles)
        assert "msg=" in await post("/save/raid_roles", raid_breaker_role_id="601", **roles)
        assert (await bot.db.get_settings(guild.id))["raid_breaker_role_id"] == 601

        when = {"signup_hours": "8", "fight_hours": "48"}
        assert "passed" in await post("/raid/action", action="schedule", signup_at="2020-01-03T20:00", **when)
        assert "0.25" in await post("/raid/action", action="schedule", signup_at="2099-01-02T20:00", signup_hours="0", fight_hours="1")
        assert "err=" in await post("/raid/action", action="schedule", signup_at="2099-01-02T20:00", signup_hours="nan", fight_hours="1")
        assert "is%20off" in await post("/raid/action", action="schedule", signup_at="2099-01-02T20:00", **when)
        await bot.db.set_setting(guild.id, "raid_enabled", 1)
        assert "overlaps" in await post("/raid/action", action="schedule", signup_at="2099-01-04T20:00", **when)
        row = (await bot.db.scheduled_raids(guild.id))[0]
        assert row["signup_at"] == cog_mod.iso(local(2099, 1, 2, 20)) and row["fight_minutes"] == 2880
        assert "saved" in await post("/raid/action", action="edit", raid_id=str(row["id"]), signup_at="2099-01-03T20:00", **when)
        assert "cancelled" in await post("/raid/action", action="cancel", raid_id=str(row["id"]))
        assert "err=" in await post("/raid/action", action="cancel", raid_id=str(row["id"]))
        assert await bot.db.scheduled_raids(guild.id) == []

        room = guild.add_channel(RaidChannel(55, "arena"))
        await bot.db.set_setting(guild.id, "raid_channel_id", 55)
        assert "opened%20in%20%23arena" in await post("/raid/action", action="start", signup_hours="0.5", fight_hours="1.5")
        raid_row = await bot.db.active_raid(guild.id)
        assert raid_row["signup_minutes"] == 30 and room.messages
        assert "Nobody" in await post("/raid/action", action="fight")
        await bot.db.join_raid(raid_row["id"], 2, "breaker", cog_mod.iso(FRIDAY), False)
        assert "started" in await post("/raid/action", action="fight")
        page = await (await client.get(f"{base}/raid")).text()
        assert "The fight is on" in page
        assert "HP left" in await (await client.get(base)).text()
        assert "overlaps" in await post("/raid/action", action="start", signup_hours="0.5", fight_hours="1")
        assert "ended" in await post("/raid/action", action="end")
        assert await bot.db.active_raid(guild.id) is None
        assert "msg=" in await post("/flag", flag="raid_breakout", tab="raid?view=breakout", channel_id="50", value="1")
        assert await bot.db.channels_flagged(guild.id, "raid_breakout") == {50}
        assert "raid?view=posts" in await post("/posttext", game="raid", text="# Hi\n{boss}")
        await client.close()
        await bot.db.close()
    run(go())

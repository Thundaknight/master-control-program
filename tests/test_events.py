"""Event planner: the rules, the database, the cog with fake Discord objects, and the Events tab."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import discord

from mcpbot import events as rules
from mcpbot import grid, posttext
from mcpbot.cogs import events as evcog
from tests.fakes import FakeChannel, make_bot, mapped_guild, run

UTC = timezone.utc


# ---- rules ------------------------------------------------------------------------------------------------------------
def test_start_on_is_pacific():
    at = rules.start_on(date(2026, 12, 18), "19:00")
    assert at == datetime(2026, 12, 19, 2, 0, tzinfo=UTC)          # 7 PM BC (UTC-7) = 2 AM UTC next day


def test_repeats():
    fri = date(2026, 12, 18)
    assert rules.occurrence(fri, "weekly", 1) == date(2026, 12, 25)
    assert rules.occurrence(fri, "biweekly", 1) == date(2027, 1, 1)
    assert rules.occurrence(fri, "daily", 3) == date(2026, 12, 21)
    assert rules.occurrence(fri, "once", 1) is None
    assert rules.occurrence(fri, "monthly_date", 1) == date(2027, 1, 18)
    # Third Friday of December 2026 -> third Friday of January 2027
    assert rules.occurrence(fri, "monthly_weekday", 1) == date(2027, 1, 15)
    assert rules.dates_between(fri, "weekly", date(2026, 12, 1), date(2027, 1, 3)) == [
        date(2026, 12, 18), date(2026, 12, 25), date(2027, 1, 1)]
    after = rules.start_on(fri, "19:00")
    assert rules.next_start(fri, "weekly", "19:00", after) == rules.start_on(date(2026, 12, 25), "19:00")
    assert rules.next_start(fri, "once", "19:00", after) is None


def test_reminders_and_window():
    start = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
    made = start - timedelta(days=2)
    assert not rules.reminder_due(start, 4, "hours", start - timedelta(hours=5), made)
    assert rules.reminder_due(start, 4, "hours", start - timedelta(hours=3, minutes=59), made)
    # a reminder whose time had passed when the date was set up is skipped
    assert not rules.reminder_due(start, 4, "hours", start - timedelta(hours=1), start - timedelta(hours=2))
    assert rules.should_start(start, 30, start - timedelta(minutes=29), [5, 6], [6, 9])
    assert not rules.should_start(start, 30, start - timedelta(minutes=31), [5, 6], [6])
    assert not rules.should_start(start, 30, start, [5], [9])
    assert rules.window_missed(start, 30, start + timedelta(minutes=31))


def test_poll_options_remembered_first_then_most_suggested():
    remembered = [{"game_key": "minecraft", "name": "Minecraft", "plays": 3, "last_played": "2026-12-11"}]
    sugg = [{"game_key": "amongus", "name": "Among Us"}, {"game_key": "lethal", "name": "Lethal"},
            {"game_key": "lethal", "name": "Lethal"}, {"game_key": "minecraft", "name": "Minecraft"}]
    names = [o.name for o in rules.poll_options(remembered, sugg, 10, 2, True)]
    assert names == ["Minecraft", "Lethal", "Among Us"]
    assert [o.name for o in rules.poll_options(remembered, sugg, 2, 2, True)] == ["Minecraft", "Lethal"]
    assert rules.pick_winner([("A", 1), ("B", 3)]) == ("B", 3)
    assert rules.vote_sentence(3, 4) == "3 of 4 votes."
    assert rules.vote_sentence(3, 4, multiple=True) == "Picked by 3 of 4 voters."
    assert rules.vote_sentence(0, 0, multiple=True) == ""
    assert rules.game_key("Lethal Company!") == "lethalcompany"


def test_month_grid_and_check():
    days = rules.month_grid(2026, 12)
    assert days[0].weekday() == 0 and len(days) % 7 == 0 and date(2026, 12, 31) in days
    assert rules.check_event({"name": "", "repeat": "weekly", "length_minutes": 60})
    assert rules.check_event({"name": "Game night", "repeat": "nope", "length_minutes": 60})


def test_event_posts_have_defaults_and_values():
    for kind in posttext.EVENT_KINDS:
        assert posttext.DEFAULTS[kind]
        assert posttext.problems(kind, posttext.DEFAULTS[kind]) == []
    assert posttext.problems("ev_signup", "# Hi {nope}")


# ---- fakes for Discord ----------------------------------------------------------------------------------------------
class Msg:
    def __init__(self, mid, kwargs):
        self.id, self.kwargs = mid, kwargs


class Chan(FakeChannel):
    type = discord.ChannelType.text
    position = 0

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.posts = []
        self.edits = []

    async def send(self, content=None, **kwargs):
        msg = Msg(9000 + len(self.posts) + self.id * 100, {"content": content, **kwargs})
        self.posts.append(msg)
        return msg

    def get_partial_message(self, mid):
        chan = self

        class P:
            async def edit(self, **kw):
                chan.edits.append((mid, kw))
        return P()


class Voice(FakeChannel):
    type = discord.ChannelType.voice
    position = 1


class SchedEvent:
    def __init__(self, eid, **kw):
        self.id, self.kw = eid, kw
        self.status = discord.EventStatus.scheduled
        self.calls = []

    async def start(self, reason=None):
        self.calls.append("start")
        self.status = discord.EventStatus.active

    async def end(self, reason=None):
        self.calls.append("end")
        self.status = discord.EventStatus.completed

    async def cancel(self, reason=None):
        self.calls.append("cancel")
        self.status = discord.EventStatus.cancelled

    async def edit(self, **kw):
        self.calls.append(("edit", kw))

    async def delete(self, reason=None):
        self.calls.append("delete")


async def setup_guild():
    bot = await make_bot()
    guild = await mapped_guild(bot)
    plan = guild.add_channel(Chan(50, "game-night"))
    voice = guild.add_channel(Voice(60, "Game Night VC"))
    guild.scheduled = {}

    async def create_scheduled_event(**kw):
        ev = SchedEvent(7000 + len(guild.scheduled), **kw)
        guild.scheduled[ev.id] = ev
        return ev
    guild.create_scheduled_event = create_scheduled_event
    guild.get_scheduled_event = lambda eid: guild.scheduled.get(eid)
    cog = evcog.Events(bot)
    return bot, guild, cog, plan, voice


async def make_event(bot, guild, **kw):
    fields = dict(name="Game night", description="Weekly games", planning_channel_id=50, voice_channel_id=60,
                  first_date="2026-12-18", start_time="19:00", repeat="weekly")
    fields.update(kw)
    eid = await bot.db.create_event(guild.id, 1, **fields)
    await bot.db.set_event_reminders(eid, [(1, 0, 4, "hours"), (1, 1, 15, "minutes")])
    return eid


START = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)       # Fri Dec 18, 7 PM Pacific


# ---- database -------------------------------------------------------------------------------------------------------
def test_db_events_and_reminder_ids_stay():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild)
        ev = await bot.db.get_event(eid)
        assert ev["repeat"] == "weekly" and ev["signup_enabled"] == 1
        first = [r["id"] for r in await bot.db.event_reminders(eid)]
        await bot.db.set_event_reminders(eid, [(1, 0, 2, "hours"), (1, 1, 10, "minutes"), (0, 0, 1, "hours")])
        rems = await bot.db.event_reminders(eid)
        assert [r["id"] for r in rems][:2] == first and rems[0]["amount"] == 2 and len(rems) == 3
        did = await bot.db.add_event_date(eid, guild.id, START.isoformat())
        assert await bot.db.add_signup(did, 5, "button")
        assert not await bot.db.add_signup(did, 5, "interested")
        assert len(await bot.db.signups(did)) == 1
        await bot.db.add_game_play(guild.id, "minecraft", "Minecraft", "2026-12-18")
        await bot.db.add_game_play(guild.id, "mc", "MC", "2026-12-18")
        await bot.db.rename_event_game(guild.id, "mc", "minecraft", "Minecraft")
        games = await bot.db.event_games(guild.id)
        assert len(games) == 1 and games[0]["plays"] == 2
        await bot.db.delete_event(eid)
        assert await bot.db.get_event(eid) is None
    run(go())


# ---- the cog --------------------------------------------------------------------------------------------------------
def test_tick_sets_up_date_then_reminds_then_autostarts():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild)
        now = START - timedelta(days=1)
        await cog.tick(guild, now)
        row = await bot.db.open_event_date(eid)
        assert row is not None and row["starts_at"] == START.isoformat(timespec="seconds")
        assert row["discord_event_id"] in guild.scheduled and row["signup_message_id"]
        assert len(plan.posts) == 1 and plan.posts[0].kwargs["embed"].title
        # Signups from the button list and Discord's Interested click
        await bot.db.add_signup(row["id"], 2, "button")
        await cog.on_scheduled_event_user_add(SimpleNamespace(id=row["discord_event_id"], guild=guild),
                                              SimpleNamespace(id=3, bot=False))
        assert {s["user_id"] for s in await bot.db.signups(row["id"])} == {2, 3}
        await cog.tick(guild, START - timedelta(hours=3, minutes=59))
        assert len(plan.posts) == 2 and not plan.posts[1].kwargs.get("content")       # plain reminder, no ping
        await cog.tick(guild, START - timedelta(minutes=14))
        final = plan.posts[2]
        assert "<@2>" in final.kwargs["content"] and "<@3>" in final.kwargs["content"]
        assert isinstance(final.kwargs["view"], evcog.DelayView)
        await cog.tick(guild, START - timedelta(minutes=13))
        assert len(plan.posts) == 3                                                 # sent once
        # someone signed up joins voice inside the window
        voice.members = [SimpleNamespace(id=2, bot=False)]
        await cog.tick(guild, START - timedelta(minutes=10))
        row = await bot.db.get_event_date(row["id"])
        assert row["status"] == "live" and "start" in guild.scheduled[row["discord_event_id"]].calls
        # Discord ends the event when voice empties; the next date follows
        guild.scheduled[row["discord_event_id"]].status = discord.EventStatus.completed
        await cog.tick(guild, START + timedelta(hours=2))
        assert (await bot.db.get_event_date(row["id"]))["status"] == "done"
        await cog.tick(guild, START + timedelta(hours=2, minutes=1))
        nxt = await bot.db.open_event_date(eid)
        assert nxt["starts_at"] == (START + timedelta(days=7)).isoformat(timespec="seconds")
    run(go())


def test_nobody_shows_cancels_and_delay_moves_once():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild)
        await cog.tick(guild, START - timedelta(days=1))
        row = await bot.db.open_event_date(eid)
        msg = await cog.apply_delay(guild, await bot.db.get_event(eid), row, 15, None, START - timedelta(minutes=5))
        assert "15 minutes" in msg
        row = await bot.db.get_event_date(row["id"])
        assert rules.date_start(row) == START + timedelta(minutes=15)
        assert "already" in await cog.apply_delay(guild, await bot.db.get_event(eid), row, 30, None,
                                                  START - timedelta(minutes=4))
        await cog.tick(guild, START + timedelta(minutes=15 + 31))
        row = await bot.db.get_event_date(row["id"])
        assert row["status"] == "cancelled"
        assert "cancel" in guild.scheduled[row["discord_event_id"]].calls
    run(go())


def test_poll_flow_records_winner():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild, poll_enabled=1, suggest_close_hours=24, poll_end_hours=1)
        await cog.tick(guild, START - timedelta(days=2))
        row = await bot.db.open_event_date(eid)
        assert row["suggest_message_id"]
        await bot.db.add_suggestion(row["id"], 2, "minecraft", "Minecraft")
        await bot.db.add_suggestion(row["id"], 3, "amongus", "Among Us")
        await cog.tick(guild, START - timedelta(hours=23))
        row = await bot.db.get_event_date(row["id"])
        poll_msg = next(p for p in plan.posts if "poll" in p.kwargs)
        assert row["poll_message_id"] == poll_msg.id
        assert [a.text for a in poll_msg.kwargs["poll"].answers] == ["Minecraft", "Among Us"]

        class Answer:
            def __init__(self, text, votes):
                self.text, self.vote_count = text, votes
        done = SimpleNamespace(poll=SimpleNamespace(answers=[Answer("Minecraft", 1), Answer("Among Us", 3)],
                                                    is_finalized=lambda: True))

        async def fetch_message(mid):
            return done
        plan.fetch_message = fetch_message
        await cog.tick(guild, START - timedelta(minutes=59))
        row = await bot.db.get_event_date(row["id"])
        assert row["winner_game"] == "Among Us" and row["poll_closed"]
        assert (await bot.db.get_event_game(guild.id, "amongus"))["plays"] == 1
    run(go())


def test_admin_actions_and_edit_moves_date():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild, paused=1)
        now = START - timedelta(days=1)
        assert "set up" in await cog.admin_action(guild, eid, "setup", now=now)
        row = await bot.db.open_event_date(eid)
        await bot.db.update_event(eid, start_time="20:00")
        await cog.event_changed(guild, eid, now=now)
        row = await bot.db.get_event_date(row["id"])
        assert rules.date_start(row) == START + timedelta(hours=1)
        assert any(c[0] == "edit" for c in guild.scheduled[row["discord_event_id"]].calls if isinstance(c, tuple))
        assert "skipped" in await cog.admin_action(guild, eid, "skip", now=now)
        assert (await bot.db.get_event_date(row["id"]))["status"] == "skipped"
    run(go())


def test_poll_multiple_picks_counts_voters_once():
    """On an event set to multiple choice, the Discord poll lets members pick several games;
    the most-voted game still wins and the winner post counts people, not votes."""
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild, poll_enabled=1, poll_multi=1, suggest_close_hours=24, poll_end_hours=1)
        await cog.tick(guild, START - timedelta(days=2))
        row = await bot.db.open_event_date(eid)
        await bot.db.add_suggestion(row["id"], 2, "minecraft", "Minecraft")
        await bot.db.add_suggestion(row["id"], 3, "amongus", "Among Us")
        await cog.tick(guild, START - timedelta(hours=23))
        poll_msg = next(p for p in plan.posts if "poll" in p.kwargs)
        assert poll_msg.kwargs["poll"].multiple is True

        class Answer:
            def __init__(self, text, users):
                self.text, self.users, self.vote_count = text, users, len(users)

            async def voters(self):
                for u in self.users:
                    yield SimpleNamespace(id=u)
        # members 2 and 3 pick both games, member 4 picks only Among Us: 5 votes from 3 people
        done = SimpleNamespace(poll=SimpleNamespace(answers=[Answer("Minecraft", [2, 3]), Answer("Among Us", [2, 3, 4])],
                                                    is_finalized=lambda: True, multiple=True))

        async def fetch_message(mid):
            return done
        plan.fetch_message = fetch_message
        await cog.tick(guild, START - timedelta(minutes=59))
        row = await bot.db.get_event_date(row["id"])
        assert row["winner_game"] == "Among Us"
        winner = next(p for p in plan.posts if "embed" in p.kwargs and "Among Us" in (p.kwargs["embed"].title or ""))
        assert "Picked by 3 of 3 voters." in winner.kwargs["embed"].description
    run(go())


def test_poll_single_pick_by_default():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        await bot.db.set_setting(guild.id, "event_poll_multi", 1)      # only the default for new events
        eid = await make_event(bot, guild, poll_enabled=1, suggest_close_hours=24, poll_end_hours=1)
        await cog.tick(guild, START - timedelta(days=2))
        row = await bot.db.open_event_date(eid)
        await bot.db.add_suggestion(row["id"], 2, "minecraft", "Minecraft")
        await bot.db.add_suggestion(row["id"], 3, "amongus", "Among Us")
        await cog.tick(guild, START - timedelta(hours=23))
        poll_msg = next(p for p in plan.posts if "poll" in p.kwargs)
        assert poll_msg.kwargs["poll"].multiple is False
    run(go())


# ---- the Events tab -------------------------------------------------------------------------------------------------
def test_events_tab_create_render_and_save():
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        guild.add_channel(Voice(60, "Game Night VC"))
        sid = guild.id
        for tab in ("events_calendar", "events", "events_settings"):
            resp = await client.get(f"/s/{sid}/{tab}")
            assert resp.status == 200, await resp.text()
        page = await (await client.get(f"/s/{sid}/events?event=new")).text()
        assert "+ Add reminder" in page and "+ Add poll" in page and 'name="rem_on_0"' in page
        day = (grid.local_day() + timedelta(days=3)).isoformat()
        form = {"csrf": csrf, "event": "new", "name": "Game night", "description": "Games", "planning_channel_id": "50",
                "voice_channel_id": "60", "first_date": day, "start_time": "19:00", "length_hours": "3",
                "repeat": "weekly", "signup_enabled": "1", "autostart_enabled": "1", "autostart_window": "30",
                "cancel_enabled": "1", "poll_enabled": "1", "suggest_close_hours": "24", "poll_end_hours": "30",
                "poll_end_unit": "minutes",
                "poll_answers": "10", "poll_remembered": "1",
                "rem": ["0", "1005"], "rem_on_0": "1", "rem_amount_0": "4", "rem_unit_0": "hours",
                "rem_on_1005": "1", "rem_final_1005": "1", "rem_amount_1005": "15", "rem_unit_1005": "minutes"}
        resp = await client.post(f"/s/{sid}/events/save", data=form, allow_redirects=False)
        assert resp.status == 302 and "msg=" in resp.headers["Location"], resp.headers["Location"]
        events = await bot.db.list_events(sid)
        assert len(events) == 1 and events[0]["poll_enabled"] == 1
        assert events[0]["poll_end_hours"] == 30 and events[0]["poll_end_unit"] == "minutes"
        eid = events[0]["id"]
        rems = await bot.db.event_reminders(eid)
        assert [(r["final"], r["amount"], r["unit"]) for r in rems] == [(0, 4, "hours"), (1, 15, "minutes")]
        page = await (await client.get(f"/s/{sid}/events?event={eid}")).text()
        assert "Game night" in page and "Edit text" in page and "Suggestions" in page
        cal = await (await client.get(f"/s/{sid}/events_calendar?m={day[:7]}")).text()
        assert "Game night" in cal and "Open event" in cal
        # a missing name is refused
        bad = dict(form, event=str(eid), name="")
        resp = await client.post(f"/s/{sid}/events/save", data=bad, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        # post text: unknown values refused, good text saved, preview answers
        pt = {"csrf": csrf, "event": str(eid), "kind": "ev_signup", "action": "save", "text": "# {name} {oops}"}
        resp = await client.post(f"/s/{sid}/events/posttext", data=pt, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        pt["text"] = "# Join {name}\n{time}"
        resp = await client.post(f"/s/{sid}/events/posttext", data=pt, allow_redirects=False)
        assert "msg=" in resp.headers["Location"]
        assert (await bot.db.event_post_texts(eid))["ev_signup"] == "# Join {name}\n{time}"
        resp = await client.post(f"/s/{sid}/events/posttext/preview", data=pt)
        assert "Join Game night" in (await resp.json())["html"]
        # settings and game memory
        sform = {"csrf": csrf, "event_repeat": "biweekly", "event_start_time": "18:30", "event_length_hours": "2",
                 "event_on_signup": "1", "event_on_poll": "1", "event_reminder_hours": "6", "event_final_minutes": "10",
                 "event_delay_who": "admins"}
        resp = await client.post(f"/s/{sid}/events/settings", data=sform, allow_redirects=False)
        s = await bot.db.get_settings(sid)
        assert s["event_repeat"] == "biweekly" and s["event_start_time"] == "18:30" and s["event_on_final"] == 0
        assert s["event_length_minutes"] == 120 and s["event_delay_who"] == "admins" and s["event_poll_multi"] == 0
        resp = await client.post(f"/s/{sid}/events/settings", data=dict(sform, event_poll_multi="1"),
                                 allow_redirects=False)
        assert (await bot.db.get_settings(sid))["event_poll_multi"] == 1
        await bot.db.add_game_play(sid, "mc", "MC", "2026-12-18")
        resp = await client.post(f"/s/{sid}/events/game", data={"csrf": csrf, "game": "mc", "action": "rename",
                                                                "name": "Minecraft"}, allow_redirects=False)
        assert (await bot.db.get_event_game(sid, "minecraft"))["name"] == "Minecraft"
        page = await (await client.get(f"/s/{sid}/events_settings")).text()
        assert "New Event Defaults" in page and "Default Times" in page
        assert '<option value="1" selected>Multiple choice</option>' in page
        page = await (await client.get(f"/s/{sid}/events?event=new")).text()
        assert '<option value="1" selected>Multiple choice</option>' in page      # new events start from the default
        page = await (await client.get(f"/s/{sid}/events?event={eid}")).text()
        assert '<option value="0" selected>Single choice</option>' in page        # this one keeps its own
        games = await (await client.get(f"/s/{sid}/events_games")).text()
        assert "Not remembered yet" in games and "Minecraft" in games
        await bot.db.add_game_play(sid, "minecraft", "Minecraft", "2026-12-19")
        games = await (await client.get(f"/s/{sid}/events_games")).text()
        assert "Recent winner" in games and "Not remembered yet" not in games
        resp = await client.post(f"/s/{sid}/events/delete", data={"csrf": csrf, "event": str(eid)},
                                 allow_redirects=False)
        assert await bot.db.list_events(sid) == []
        await client.close()
    run(go())


# ---- signup start time and post text before an event exists ---------------------------------
def test_signup_opens_rules():
    assert rules.signup_opens(START, 0, "days") is None
    assert rules.signup_opens(START, 2, "days") == START - timedelta(days=2)
    assert rules.signup_open(START, 3, "hours", START - timedelta(hours=3))
    assert not rules.signup_open(START, 3, "hours", START - timedelta(hours=4))
    assert rules.check_event({"name": "x", "repeat": "weekly", "length_minutes": 60, "poll_enabled": 1,
                              "suggest_close_hours": 24, "signup_open_amount": 12, "signup_open_unit": "hours"})


def test_signup_waits_for_its_start_time():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild, signup_open_amount=2, signup_open_unit="days")
        await cog.tick(guild, START - timedelta(days=5))
        row = await bot.db.open_event_date(eid)
        assert row is not None and not row["signup_message_id"] and not row["discord_event_id"]
        assert plan.posts == [] and guild.scheduled == {}
        await cog.tick(guild, START - timedelta(days=2))
        row = await bot.db.get_event_date(row["id"])
        assert row["signup_message_id"] and row["discord_event_id"] in guild.scheduled
        await cog.tick(guild, START - timedelta(days=1))
        assert len(plan.posts) == 1
    run(go())


def test_new_event_saves_post_text_and_signup_time():
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        guild.add_channel(Voice(60, "Game Night VC"))
        sid = guild.id
        page = await (await client.get(f"/s/{sid}/events?event=new")).text()
        assert 'data-kind="ev_signup"' in page and "Saved with the event" in page and "Signup start time" in page
        resp = await client.post(f"/s/{sid}/events/posttext/preview",
                                 data={"csrf": csrf, "event": "new", "kind": "ev_signup", "text": "# Hi {name}"})
        assert "Hi New event" in (await resp.json())["html"]
        day = (grid.local_day() + timedelta(days=3)).isoformat()
        form = {"csrf": csrf, "event": "new", "name": "Game night", "planning_channel_id": "50",
                "voice_channel_id": "60", "first_date": day, "start_time": "19:00", "length_hours": "3",
                "repeat": "weekly", "signup_enabled": "1", "signup_open_amount": "2", "signup_open_unit": "days",
                "post_ev_signup": "# Hi {oops}"}
        resp = await client.post(f"/s/{sid}/events/save", data=form, allow_redirects=False)
        assert "err=" in resp.headers["Location"] and await bot.db.list_events(sid) == []
        form["post_ev_signup"] = "# Join {name}"
        form["post_ev_final"] = posttext.DEFAULTS["ev_final"]          # unchanged text isn't stored
        resp = await client.post(f"/s/{sid}/events/save", data=form, allow_redirects=False)
        assert "msg=" in resp.headers["Location"]
        ev = (await bot.db.list_events(sid))[0]
        assert ev["signup_open_amount"] == 2 and ev["signup_open_unit"] == "days"
        assert await bot.db.event_post_texts(ev["id"]) == {"ev_signup": "# Join {name}"}
        resp = await client.post(f"/s/{sid}/events/settings",
                                 data={"csrf": csrf, "event_start_time": "19:00", "event_signup_amount": "3",
                                       "event_signup_unit": "hours"}, allow_redirects=False)
        s = await bot.db.get_settings(sid)
        assert s["event_signup_amount"] == 3 and s["event_signup_unit"] == "hours"
        await client.close()
    run(go())


# ---- hours or minutes for suggestions close and poll ends -----------------------------------
def test_suggestions_and_poll_in_minutes():
    ev = {"suggest_close_hours": 90, "suggest_close_unit": "minutes", "poll_end_hours": 15, "poll_end_unit": "minutes"}
    assert rules.event_suggestions_close(ev, START) == START - timedelta(minutes=90)
    assert rules.event_poll_ends(ev, START) == START - timedelta(minutes=15)
    base = {"name": "x", "repeat": "weekly", "length_minutes": 60, "poll_enabled": 1, "voice_channel_id": 1,
            "planning_channel_id": 2}
    assert rules.check_event({**base, **ev}) == []
    assert rules.check_event({**base, "suggest_close_hours": 30, "suggest_close_unit": "minutes",
                              "poll_end_hours": 1, "poll_end_unit": "hours"})

    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        eid = await make_event(bot, guild, poll_enabled=1, **ev)
        await cog.tick(guild, START - timedelta(days=1))
        row = await bot.db.open_event_date(eid)
        await bot.db.add_suggestion(row["id"], 2, "minecraft", "Minecraft")
        await bot.db.add_suggestion(row["id"], 3, "amongus", "Among Us")
        await cog.tick(guild, START - timedelta(minutes=91))
        assert not (await bot.db.get_event_date(row["id"]))["poll_message_id"]
        await cog.tick(guild, START - timedelta(minutes=89))
        assert (await bot.db.get_event_date(row["id"]))["poll_message_id"]
    run(go())


# ---- remembered games: at most half the poll, 2 recent winners then random ---------------
def test_remembered_games_take_at_most_half():
    import random
    games = [{"game_key": f"g{i}", "name": f"Game {i}", "plays": 3, "last_played": f"2026-11-{10 + i:02d}"}
             for i in range(8)]
    games.append({"game_key": "rare", "name": "Rare", "plays": 1, "last_played": "2026-12-12"})    # not remembered
    sugg = [{"game_key": f"s{i}", "name": f"Sugg {i}"} for i in range(10)]
    for seed in range(20):
        opts = rules.poll_options(games, sugg, 10, 2, True, rng=random.Random(seed))
        picked = [o for o in opts if o.remembered]
        assert len(opts) == 10 and len(picked) == 5
        assert [o.name for o in picked[:2]] == ["Game 7", "Game 6"]        # the two most recent winners
        assert "Rare" not in [o.name for o in picked]
    seen = {o.name for seed in range(20)
            for o in rules.poll_options(games, sugg, 10, 2, True, rng=random.Random(seed))[2:5]}
    assert len(seen) > 3                                                  # the rest are random
    assert len([o for o in rules.poll_options(games, [], 7, 2, True) if o.remembered]) == 3      # 7 // 2


# ---- tags on events and games ---------------------------------------------------------------
def test_parse_tags():
    assert rules.parse_tags(" Guest  night, co-op,, #guest night ,GUEST NIGHT") == ["Guest night", "co-op"]
    assert rules.parse_tags(None) == []
    assert len(rules.parse_tags(",".join(f"t{i}" for i in range(30)))) == rules.TAGS_MAX


def test_tagged_event_only_recommends_matching_games():
    async def go():
        bot, guild, cog, plan, voice = await setup_guild()
        db = bot.db
        for key, name, tags in (("jackbox", "Jackbox", "Guest Night, party"), ("minecraft", "Minecraft", ""),
                                ("raft", "Raft", "co-op")):
            await db.add_game_play(guild.id, key, name, "2026-12-11", plays=2)
            await db.set_event_game_tags(guild.id, key, tags)
        await db.add_game_play(guild.id, "newish", "Newish", "2026-12-11")      # tagged, but not remembered yet
        await db.set_event_game_tags(guild.id, "newish", "guest night")
        tagged = await make_event(bot, guild, poll_enabled=1, suggest_close_hours=24, tags="guest night")
        plain = await make_event(bot, guild, poll_enabled=1, suggest_close_hours=24)
        names = {eid: {g["name"] for g in await cog.remembered(guild, await db.get_event(eid))}
                 for eid in (tagged, plain)}
        assert names == {tagged: {"Jackbox"}, plain: {"Jackbox", "Minecraft", "Raft"}}
        await db.update_event(plain, paused=1)
        await cog.tick(guild, START - timedelta(days=2))
        row = await db.open_event_date(tagged)
        await db.add_suggestion(row["id"], 2, "amongus", "Among Us")           # members can still suggest anything
        await cog.tick(guild, START - timedelta(hours=23))
        poll = next(p for p in plan.posts if "poll" in p.kwargs).kwargs["poll"]
        assert [a.text for a in poll.answers] == ["Jackbox", "Among Us"]
        # merging keeps both games' tags
        await db.rename_event_game(guild.id, "raft", "jackbox", "Jackbox")
        assert (await db.get_event_game(guild.id, "jackbox"))["tags"] == "Guest Night, party, co-op"
    run(go())


def test_tags_and_poll_choice_on_the_pages():
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.add_channel(Voice(60, "Game Night VC"))
        sid = guild.id
        await bot.db.add_game_play(sid, "jackbox", "Jackbox", "2026-12-18", plays=2)
        await bot.db.add_game_play(sid, "raft", "Raft", "2026-12-18", plays=2)
        form = {"csrf": csrf, "event": "new", "name": "Guests", "planning_channel_id": "50", "voice_channel_id": "60",
                "first_date": (grid.local_day() + timedelta(days=3)).isoformat(), "start_time": "19:00",
                "length_hours": "3", "repeat": "weekly", "poll_enabled": "1", "suggest_close_hours": "24",
                "poll_end_hours": "1", "poll_remembered": "1", "poll_multi": "1", "tags": "guest night,  Guest Night, <b>"}
        await client.post(f"/s/{sid}/events/save", data=form, allow_redirects=False)
        ev = (await bot.db.list_events(sid))[0]
        assert ev["tags"] == "guest night, <b>" and ev["poll_multi"] == 1
        url = f"/s/{sid}/events?event={ev['id']}"
        page = await (await client.get(url)).text()
        assert "No remembered game has a matching tag yet" in page and "Select one or more answers" in page
        assert 'data-tag="&lt;b&gt;"' in page and 'data-tag="<b>"' not in page
        resp = await client.post(f"/s/{sid}/events/game", allow_redirects=False,
                                 data={"csrf": csrf, "game": "jackbox", "action": "tags", "tags": "Guest night"})
        assert "msg=" in resp.headers["Location"]
        assert "Matching games: Jackbox</p>" in await (await client.get(url)).text()
        assert 'value="Guest night"' in await (await client.get(f"/s/{sid}/events_games")).text()
        await client.close()
    run(go())


def test_v46_keeps_each_events_poll_choice(tmp_path):
    """Events made before v46 keep what the server-wide switch said."""
    import aiosqlite
    from mcpbot import db as dbmod

    async def go():
        path = tmp_path / "old.db"
        conn = await aiosqlite.connect(path)
        for v in range(1, 46):
            await conn.executescript(dbmod.MIGRATIONS[v])
        await conn.execute("PRAGMA user_version = 45")
        await conn.execute("INSERT INTO settings (server_id, event_poll_multi) VALUES (1, 1), (2, 0)")
        for sid in (1, 2, 3):
            await conn.execute("INSERT INTO events (server_id, name, first_date, start_time, repeat, created_at) "
                               "VALUES (?, 'x', '2026-12-18', '19:00', 'weekly', '2026-12-18')", (sid,))
        await conn.commit()
        await conn.close()
        db = await dbmod.Database.open(str(path))
        assert [(await db.list_events(s))[0]["poll_multi"] for s in (1, 2, 3)] == [1, 0, 0]
        assert (await db.list_events(1))[0]["tags"] == ""
        await db.close()
    run(go())

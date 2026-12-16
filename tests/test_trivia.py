"""Grid Trivia: days, questions from Gemini or the built-in list, timed private answers, results at midnight."""
import json
import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from mcpbot import grid, trivia
from mcpbot.cogs import trivia as trivia_cog
from tests.fakes import run
from tests.test_decrypt import interaction
from tests.test_games import local, setup


def ai_reply(n=7, prefix="Q"):
    return json.dumps([{"question": f"{prefix} number {i}: which is right?", "correct": f"Right {i}",
                        "wrong": [f"Wrong {i}a", f"Wrong {i}b", f"Wrong {i}c"]} for i in range(n)])


# ---- rules ------------------------------------------------------------------------------------------------
def test_days():
    assert trivia.parse_days("0,2,4") == {0, 2, 4}
    assert trivia.parse_days("9, x, 3,3") == {3}
    assert trivia.days_text({0, 2, 4}) == "Mon, Wed, Fri"
    assert trivia.days_text(range(7)) == "Every day" and trivia.days_text(range(5)) == "Weekdays"
    assert trivia.days_text(set()) == "No days"
    assert trivia.store_days({4, 0, 2}) == "0,2,4"
    assert trivia.is_trivia_day(date(2026, 12, 14), {0}) and not trivia.is_trivia_day(date(2026, 12, 15), {0})
    assert trivia.next_trivia_day(date(2026, 12, 14), {0}) == date(2026, 12, 21)
    assert trivia.next_trivia_day(date(2026, 12, 14), set()) is None
    assert trivia.close_at(date(2026, 12, 15), grid.ZONE) == local(2026, 12, 16, 0)


def test_questions_are_checked_and_shuffled():
    rng = random.Random(3)
    q = trivia.make_question("What colour is the sky?", "Blue", ["Green", "Red", "Purple"], rng)
    assert q.choices[q.answer] == "Blue" and sorted(q.choices) == ["Blue", "Green", "Purple", "Red"]
    assert trivia.make_question("What colour is the sky?", "Blue", ["Blue", "Red", "Purple"], rng) is None
    assert trivia.make_question("What colour is the sky?", "Blue", ["Green", "Red"], rng) is None
    assert trivia.make_question("Who is <@123>?", "Blue", ["Green", "Red", "Pink"], rng) is None
    assert trivia.make_question("Visit http://x.y now?", "Blue", ["Green", "Red", "Pink"], rng) is None
    assert trivia.make_question("What colour?", "B" * 90, ["Green", "Red", "Pink"], rng) is None
    answers = {trivia.make_question("What colour is the sky?", "Blue", ["Green", "Red", "Purple"],
                                    random.Random(i)).answer for i in range(40)}
    assert answers == {0, 1, 2, 3}                                    # the right answer isn't always A
    parsed = trivia.parse_ai("```json\n" + ai_reply(3) + "\n```", rng)
    assert len(parsed) == 3
    assert trivia.parse_ai('{"questions": ' + ai_reply(2) + "}", rng) and trivia.parse_ai("not json", rng) == []
    assert trivia.parse_ai(None, rng) == []
    built = trivia.load_builtin(rng)
    assert len(built) >= 50 and all(len(q.choices) == 4 for q in built)
    assert "Never mention" in trivia.prompt(5, ["space"] * 5, ["Old one?"]) and "Old one?" in trivia.prompt(5, [], ["Old one?"])


def test_choose_prefers_gemini_tops_up_and_skips_repeats():
    rng = random.Random(1)
    ai = trivia.parse_ai(ai_reply(3), rng)
    built = trivia.load_builtin(rng)
    picked, source = trivia.choose(ai, built, {trivia.key(ai[0].text)}, 5, rng)
    assert len(picked) == 5 and source == "mixed"
    assert ai[0] not in picked and ai[1] in picked and ai[2] in picked
    assert trivia.choose(trivia.parse_ai(ai_reply(7), rng), built, set(), 5, rng)[1] == "gemini"
    assert trivia.choose([], built, set(), 5, rng)[1] == "builtin"
    everything = {trivia.key(q.text) for q in built}
    assert len(trivia.choose([], built, everything, 5, rng)[0]) == 5       # all used lately: repeats allowed
    qs = trivia.load(trivia.dump(picked))
    assert [q.text for q in qs] == [q.text for q in picked]


def test_scoring():
    shown = datetime(2026, 12, 15, 22, tzinfo=timezone.utc)
    assert not trivia.timed_out(shown, shown + timedelta(seconds=21), 20)
    assert trivia.timed_out(shown, shown + timedelta(seconds=23), 20)
    assert not trivia.timed_out(shown, shown + timedelta(hours=2), 0)
    assert trivia.payout(5, 5, 2, 5) == 15 and trivia.payout(4, 5, 2, 5) == 8 and trivia.payout(0, 5, 2, 5) == 0
    lines = trivia.results_lines([(1, 3, 6), (2, 5, 15), (3, 0, 0)], 5)
    assert lines[0].startswith("🌟 <@2> **5/5**") and "<@1>" in lines[1]


# ---- the cog ----------------------------------------------------------------------------------------------
class Response:
    def __init__(self):
        self.sent, self.edits = [], []

    async def send_message(self, content=None, **kw):
        self.sent.append(SimpleNamespace(content=content, **kw))

    async def edit_message(self, **kw):
        self.edits.append(SimpleNamespace(**kw))


def press(guild, member, message_id=None):
    i = interaction(guild, member, message_id)
    i.response = Response()
    return i


def last(i):
    return (i.response.edits or i.response.sent)[-1]


def test_round_posts_on_picked_days_plays_privately_and_pays_at_midnight(monkeypatch):
    async def fake_gemini(prompt, **kw):
        assert "member" not in prompt.lower() or "Never mention" in prompt
        return ai_reply(7)
    monkeypatch.setattr(trivia_cog, "gemini_text", fake_gemini)

    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "trivia_enabled", 1)
        await db.set_setting(guild.id, "trivia_days", "1")                   # Tuesdays only
        cog = trivia_cog.GridTrivia(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 16).astimezone(timezone.utc))      # Monday: nothing
        assert await db.trivia_for_day(guild.id, "2026-12-14") is None
        await cog.tick(guild, now=local(2026, 12, 15, 14, 55).astimezone(timezone.utc))  # too early
        assert await db.trivia_for_day(guild.id, "2026-12-15") is None
        start = local(2026, 12, 15, 15, 2).astimezone(timezone.utc)
        await cog.tick(guild, now=start)
        row = await db.trivia_for_day(guild.id, "2026-12-15")
        assert row["source"] == "gemini" and row["seconds"] == 20
        questions = trivia.load(row["questions"])
        assert len(questions) == 5
        post = channel.messages[row["message_id"]]
        assert "Start trivia" in post.view.children[0].label and "**20 seconds**" in post.embed.fields[0].value
        assert "already" in await cog.start(guild, now=start)

        ace, mid, slow = guild.add_member(6), guild.add_member(7), guild.add_member(8)
        # A perfect run.
        i = press(guild, ace, row["message_id"])
        await cog.press_start(i, now=start)
        assert "Question 1 of 5" in last(i).embed.title and len(last(i).view.children) == 4
        assert last(i).ephemeral
        for n, q in enumerate(questions):
            i = press(guild, ace)
            await cog.press_answer(i, row["id"], n, q.answer, now=start + timedelta(seconds=n * 5))
            assert "locked in" in last(i).content and "right" not in last(i).content.lower()
        assert "All answers transmitted" in last(i).content and last(i).view is None
        again = press(guild, ace)
        await cog.press_answer(again, row["id"], 4, 0, now=start)
        assert "already answered" in last(again).content
        assert post.embed.footer.text == "1 player"

        # Three right, one wrong, then leaves and comes back.
        for n, q in enumerate(questions[:4]):
            i = press(guild, mid, row["message_id"]) if n == 0 else press(guild, mid)
            if n == 0:
                await cog.press_start(i, now=start)
            pick = q.answer if n < 3 else (q.answer + 1) % 4
            await cog.press_answer(press(guild, mid), row["id"], n, pick, now=start)
        back = press(guild, mid, row["message_id"])
        await cog.press_start(back, now=start + timedelta(seconds=10))   # timer still running
        assert "Picking up" in last(back).content and "Question 5 of 5" in last(back).embed.title

        # Too slow: the first answer is late, the second question times out while away.
        await cog.press_start(press(guild, slow, row["message_id"]), now=start)
        late = press(guild, slow)
        await cog.press_answer(late, row["id"], 0, questions[0].answer, now=start + timedelta(seconds=40))
        assert "Time ran out" in last(late).content and "Question 2" in last(late).embed.title
        resume = press(guild, slow, row["message_id"])
        await cog.press_start(resume, now=start + timedelta(minutes=5))
        assert "Question 3 of 5" in last(resume).embed.title                  # question 2 counted wrong
        timer = await db.trivia_answers(row["id"], 8)
        assert [a["choice"] for a in timer] == [-1, -1, None]

        await cog.tick(guild, now=local(2026, 12, 15, 23, 55).astimezone(timezone.utc))
        assert not (await db.get_trivia(row["id"]))["closed"]
        await cog.tick(guild, now=local(2026, 12, 16, 0, 2).astimezone(timezone.utc))
        assert (await db.get_trivia(row["id"]))["closed"]
        assert (await db.get_member(guild.id, 6))["cipher_shards"] == 15      # 5 x 2 + 5
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 6       # 3 x 2, question 5 never answered
        assert (await db.get_member(guild.id, 8)) is None or (await db.get_member(guild.id, 8))["cipher_shards"] == 0
        results = channel.sent[-1]
        assert results.title == "🧠 Grid Trivia results"
        assert results.description.index("<@6>") < results.description.index("<@7>") < results.description.index("<@8>")
        assert "**5/5**" in results.description and "**0/5**" in results.description
        assert "closed" in post.embed.title and questions[0].choices[questions[0].answer] in post.embed.description
        assert post.view.children[0].disabled
        closed = press(guild, ace, row["message_id"])
        await cog.press_start(closed, now=local(2026, 12, 16, 0, 3).astimezone(timezone.utc))
        assert "closed" in last(closed).content
        await cog.close(guild, await db.get_trivia(row["id"]))                # paid once only
        assert (await db.get_member(guild.id, 6))["cipher_shards"] == 15
        await db.close()
    run(go())


def test_falls_back_to_the_builtin_list(monkeypatch):
    async def no_gemini(prompt, **kw):
        return None
    monkeypatch.setattr(trivia_cog, "gemini_text", no_gemini)

    async def go():
        bot, guild, channel = await setup()
        cog = trivia_cog.GridTrivia(bot)
        assert await cog.start(guild) == "Grid Trivia is off."
        result = await cog.run_now(guild)
        assert "built-in list" in result
        row = await bot.db.trivia_for_day(guild.id, grid.local_day().isoformat())
        assert row["source"] == "builtin" and len(trivia.load(row["questions"])) == 5
        await bot.db.close()
    run(go())


def test_parse_answer_id():
    assert trivia_cog.parse_answer_id("mcp:trivia:a:4:2:3") == (4, 2, 3)
    assert trivia_cog.parse_answer_id("mcp:trivia:a:x") is None
    assert trivia_cog.parse_answer_id("mcp:decrypt:guess") is None


def test_how_to_play_wording():
    from datetime import datetime, timezone
    from mcpbot import trivia as rules
    closes = datetime(2026, 12, 17, 8, tzinfo=timezone.utc)
    text = rules.how_to_play(5, 20, 2, 5, closes)
    assert "Answer 5 multiple-choice questions" in text and "**20 seconds**" in text
    assert "one try per run" in text and f"<t:{int(closes.timestamp())}:R>" in text
    assert "**Rewards:** 2 Cipher Shards for each right answer, and 5 more for a perfect score." in text

"""Decrypt the Grid: rules, rounds, guesses and Cipher Shards."""
import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from mcpbot import decrypt as rules
from mcpbot.cogs import decrypt as cog
from tests.fakes import FakeChannel, mapped_guild, make_bot, run


def test_word_list_is_clean():
    words = rules.load_words()
    assert len(words) >= 150
    assert len({w for w, _ in words}) == len(words)
    for word, clue in words:
        assert rules.valid_word(word) is None, word
        assert clue and word not in rules.normalize(clue), word


def test_normalize_and_validation():
    assert rules.normalize(" Cïpher! ") == "CIPHER"
    assert rules.valid_word("grid") is None
    assert rules.valid_word("abc")
    assert rules.valid_word("two words")


def test_scramble_never_returns_the_word():
    for seed in range(50):
        s = rules.scramble("GRID", seed)
        assert s != "GRID" and sorted(s) == sorted("GRID")
    assert rules.scramble("ZZZZ", 1) == "ZZZZ"


def test_pick_word_skips_recent_words():
    today = date(2026, 12, 12)
    rows = [{"word": "GRID", "clue": None, "last_used": "2026-12-01"},
            {"word": "DISC", "clue": "x", "last_used": None},
            {"word": "USER", "clue": None, "last_used": "2026-01-01"}]
    picks = {rules.pick_word(rows, today, random.Random(i))[0] for i in range(40)}
    assert picks == {"DISC", "USER"}
    all_recent = [{"word": "GRID", "clue": None, "last_used": "2026-12-01"},
                  {"word": "DISC", "clue": None, "last_used": "2026-11-30"}]
    assert rules.pick_word(all_recent, today)[0] == "DISC"
    assert rules.pick_word([], today) is None


def test_hints_and_shards():
    start = datetime(2026, 12, 12, 20, tzinfo=timezone.utc)
    assert rules.hints_due(start, start + timedelta(hours=1, minutes=59)) == 0
    assert rules.hints_due(start, start + timedelta(hours=4)) == 2
    assert rules.hints_due(start, start + timedelta(hours=9, minutes=59)) == 3
    assert rules.hints_due(start, start + timedelta(hours=30)) == 4
    assert rules.next_hint_at(start, 1) == start + timedelta(hours=4)
    assert rules.next_hint_at(start, 3) == start + timedelta(hours=10)
    assert rules.next_hint_at(start, 4) is None
    assert rules.pattern("CIPHER", 0) == "_ _ _ _ _ _"
    assert rules.pattern("CIPHER", 1) == "C _ _ _ _ _"
    assert rules.pattern("CIPHER", 3) == "C _ _ _ _ R"
    assert [rules.base_for(h) for h in range(6)] == [4, 3, 2, 1, 1, 1]
    assert [rules.streak_bonus(n) for n in (1, 2, 3, 4)] == [0, 0, 5, 0]


def test_clue_safety():
    assert rules.safe_clue("Spins on a program's back", "DISC") == "Spins on a program's back"
    assert rules.safe_clue("A disc game", "DISC") is None
    assert rules.safe_clue("Ciphers galore", "CIPHER") is None
    assert rules.safe_clue("", "DISC") is None


def test_hint_text_and_win_lines():
    assert rules.hint_title(3) == "Hint 3 of 4: last letter"
    assert rules.hint_body(1, "CIPHER", "x") == "`C _ _ _ _ _`"
    assert rules.hint_body(2, "CIPHER", "Scrambles") == "*Scrambles*"
    assert rules.hint_body(3, "CIPHER", None) == "`C _ _ _ _ R`"
    assert rules.hint_title(4) == "Hint 4 of 4: scrambled middle letters"
    for seed in range(20):
        middle = rules.middle_scrambled("CIPHER", seed)
        assert sorted(middle) == sorted("IPHE") and middle != "IPHE"
        body = rules.hint_body(4, "CIPHER", None, seed)
        assert body.startswith(f"`C` `{' '.join(middle)}` `R`")
    assert rules.wins_line(1) == "This is their first win!"
    assert rules.wins_line(4) == "They have now won **4** times."
    nxt = rules.next_round_at(date(2026, 12, 14), cog.grid.ZONE)
    assert nxt.isoformat() == "2026-12-15T12:00:00-07:00"
    assert f"<t:{int(nxt.timestamp())}:R>" in rules.how_to_play(nxt)


def test_feedback():
    assert rules.letter_feedback("GRIP", "GRID") == "3 of 4 letters are in the right place."
    assert rules.letter_feedback("GR", "GRID") == "The key is 4 letters long."


# ---- the cog -------------------------------------------------------------------------------------
class Message:
    def __init__(self, id, embed=None, view=None, channel=None):
        self.id, self.embed, self.view, self.channel = id, embed, view, channel

    async def edit(self, embed=None, view=None):
        self.embed, self.view = embed, view

    async def delete(self):
        self.channel.deleted.append(self.id)
        del self.channel.messages[self.id]


class GameChannel(FakeChannel):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.messages, self.deleted = {}, []
        self.next_id = 500

    async def send(self, content=None, embed=None, view=None, embeds=None, **kw):
        self.next_id += 1
        embed = embed if embed is not None else (embeds[0] if embeds else None)
        msg = Message(self.next_id, embed, view, self)
        msg.all_embeds = list(embeds or ([embed] if embed is not None else []))
        self.messages[msg.id] = msg
        self.sent.append(content if embed is None else embed)
        return msg

    def get_partial_message(self, id):
        return self.messages[id]


class Response:
    def __init__(self):
        self.sent, self.modal, self.deferred = [], None, False

    async def send_message(self, text=None, **kw):
        self.sent.append(text)

    async def send_modal(self, modal):
        self.modal = modal

    async def defer(self, **kw):
        self.deferred = True


class Followup:
    """Replies after a defer; they land in the same list as the direct ones."""
    def __init__(self, response):
        self.response = response

    async def send(self, text=None, **kw):
        assert self.response.deferred
        self.response.sent.append(text)


def interaction(guild, member, message_id=None):
    response = Response()
    return SimpleNamespace(guild=guild, guild_id=guild.id, user=member, response=response, followup=Followup(response),
                           message=SimpleNamespace(id=message_id))


async def setup_game():
    bot = await make_bot()
    guild = await mapped_guild(bot)
    channel = guild.add_channel(GameChannel(60, "decrypt-the-grid"))
    await bot.db.get_settings(guild.id)
    await bot.db.set_setting(guild.id, "game_enabled", 1)
    await bot.db.set_setting(guild.id, "game_channel_id", 60)
    await bot.db.seed_words(guild.id, [("CIPHER", "Scrambles a message")])
    bot.get_guild = lambda gid: guild
    return bot, guild, channel, cog.Decrypt(bot)


def test_round_starts_once_and_closes_the_last_one():
    async def go():
        bot, guild, channel, game = await setup_game()
        assert (await game.start_round(guild, today=date(2026, 12, 11))).startswith("Round started")
        assert "already" in await game.start_round(guild, today=date(2026, 12, 11))
        first = await bot.db.round_for_day(guild.id, "2026-12-11")
        assert first["word"] == "CIPHER" and first["message_id"] in channel.messages
        old_post = first["message_id"]
        await game.start_round(guild, today=date(2026, 12, 12))
        first = await bot.db.get_round(first["id"])
        assert first["closed"] == 1
        assert old_post in channel.deleted and old_post not in channel.messages    # yesterday's post is gone
        assert first["message_id"] is None
        assert len(await bot.db.open_rounds()) == 1
        assert len(channel.messages) == 1
        await bot.db.close()
    run(go())


def test_next_round_deletes_the_solved_post_and_winner_post():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 11))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)
        await game.handle_guess(interaction(guild, player), rnd["id"], "cipher")
        rnd = await bot.db.get_round(rnd["id"])
        assert rnd["winner_id"] == 7 and rnd["winner_message_id"] in channel.messages
        winner_post, round_post = rnd["winner_message_id"], rnd["message_id"]
        assert "already" in await game.start_round(guild, today=date(2026, 12, 11))
        assert winner_post in channel.messages                                   # same day: nothing deleted
        await game.start_round(guild, today=date(2026, 12, 12))
        assert {round_post, winner_post} <= set(channel.deleted)
        rnd = await bot.db.get_round(rnd["id"])
        assert rnd["message_id"] is None and rnd["winner_message_id"] is None
        assert len(channel.messages) == 1                                        # only today's round
        await bot.db.close()
    run(go())


def test_wrong_then_right_guess_pays_shards_xp_and_promotes():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)

        post = channel.messages[rnd["message_id"]].embed
        key = next(f.value for f in post.fields if f.name == "Key")
        assert key == "```_ _ _ _ _ _```" and "Cipher" not in [f.name for f in post.fields]   # length only
        rules_text = next(f.value for f in post.fields if f.name == "How to play")
        assert "Transmit guess" in rules_text and "30 seconds" in rules_text and ":R>" in rules_text

        click = interaction(guild, player, rnd["message_id"])
        await game.open_guess(click)
        assert click.response.modal is not None

        wrong = interaction(guild, player)
        await game.handle_guess(wrong, rnd["id"], "cipers")
        assert wrong.response.sent[0].startswith("❌ Decryption failed")

        early = interaction(guild, player)
        await game.handle_guess(early, rnd["id"], "cipher")
        assert "recharging" in early.response.sent[0]       # 30 s between guesses
        again = interaction(guild, player, rnd["message_id"])
        await game.open_guess(again)
        assert again.response.modal is None and "recharging" in again.response.sent[0]

        start = datetime.fromisoformat(rnd["started_at"])
        await game.reveal_hints(guild, rnd, now=start + timedelta(hours=2, minutes=1))
        hint_ids = cog.hint_ids(await bot.db.get_round(rnd["id"]))
        assert len(hint_ids) == 1 and hint_ids[0] in channel.messages

        game.cooldowns.clear()
        right = interaction(guild, player)
        await game.handle_guess(right, rnd["id"], " Cipher ")
        reply = right.response.sent[0]
        assert "Decrypted" in reply and "**3** Cipher Shards" in reply and "now have **3**" in reply
        assert "cracked in **2** guesses" in reply
        kept = await bot.db._all("SELECT server_id, game, round_id, user_id, guess, correct FROM guess_log ORDER BY id")
        assert [tuple(r) for r in kept] == [(guild.id, "decrypt", rnd["id"], 7, "CIPERS", 0),
                                            (guild.id, "decrypt", rnd["id"], 7, "CIPHER", 1)]
        row = await bot.db.get_member(guild.id, 7)
        assert row["cipher_shards"] == 3 and row["game_wins"] == 1 and row["xp"] == 20
        done = await bot.db.get_round(rnd["id"])
        assert done["winner_id"] == 7 and done["guesses"] == 2 and done["closed"] == 0   # stays open
        assert done["winner_guesses"] == 2
        assert done["hint_message_ids"] == " ".join(map(str, hint_ids)) and channel.deleted == []  # hints stay up
        main = channel.messages[rnd["message_id"]]
        assert [b.disabled for b in main.view.children] == [False]          # still guessable
        assert "still open" in main.embed.title and "CIPHER" not in main.embed.description
        assert "Cracked by <@7> in **2** guesses" in main.embed.description
        winner = channel.sent[-1]
        assert winner.title == "🏆 Grid decrypted" and "<@7>" in winner.description
        assert "first win" in winner.description and "CIPHER" not in winner.description
        assert "decrypted today's key in **2** guesses!" in winner.description

        # The winner can't play again; later solvers get 1 shard, once, with no rank bonus, Energy or win.
        again = interaction(guild, player, rnd["message_id"])
        await game.open_guess(again)
        assert again.response.modal is None and "already decrypted" in again.response.sent[0]
        late_member = guild.add_member(8, roles=[guild.get_role(1006)])
        await bot.db.ensure_member(guild.id, 8, rank=9)                     # x5 would apply to a winner
        late = interaction(guild, late_member)
        await game.handle_guess(late, rnd["id"], "cipher")
        assert "got there first" in late.response.sent[0]
        assert "**1** Cipher Shard, 10 Energy and a win" in late.response.sent[0]
        row = await bot.db.get_member(guild.id, 8)
        assert row["cipher_shards"] == 1 and row["game_wins"] == 1 and row["xp"] == 10   # half a win's 20 Energy
        game.cooldowns.clear()
        twice = interaction(guild, late_member)
        await game.handle_guess(twice, rnd["id"], "cipher")
        assert "already decrypted" in twice.response.sent[0]
        assert (await bot.db.get_member(guild.id, 8))["cipher_shards"] == 1
        assert await bot.db.late_solves(rnd["id"]) == 1
        await game.refresh(guild, rnd["id"])
        assert "1 more program decrypted it after" in main.embed.description
        later_hint = cog.hint_embed(await bot.db.get_round(rnd["id"]), 2)
        assert "Already decrypted" in later_hint.description

        # The next round closes it: the word shows (if the post can't go) and the hints go.
        await game.start_round(guild, today=date(2026, 12, 13))
        closed = await bot.db.get_round(rnd["id"])
        assert closed["closed"] == 1 and set(hint_ids) <= set(channel.deleted)
        assert "The key was **CIPHER**" in main.embed.description and main.view.children[0].disabled
        late2 = interaction(guild, guild.add_member(9))
        await game.handle_guess(late2, rnd["id"], "cipher")
        assert "closed" in late2.response.sent[0]
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())


def test_third_win_in_a_week_pays_the_streak_bonus():
    async def go():
        bot, guild, channel, game = await setup_game()
        player = guild.add_member(7, roles=[guild.get_role(1006)])
        await bot.db.ensure_member(guild.id, 7, rank=6)          # x3 multiplier: 12 shards a win
        for day in (14, 15, 16):           # Monday to Wednesday
            await game.start_round(guild, today=date(2026, 12, day))
            rnd = (await bot.db.open_rounds())[0]
            await bot.db._run("UPDATE word_rounds SET started_at = ? WHERE id = ?",
                              (datetime(2026, 12, day, 20, tzinfo=timezone.utc).isoformat(), rnd["id"]))
            rnd = await bot.db.get_round(rnd["id"])
            result = await game.award(guild, player, rnd)
        assert result.bonus == 5 and result.shards == 17 and result.total_wins == 3
        assert (await bot.db.get_member(guild.id, 7))["cipher_shards"] == 41
        await bot.db.close()
    run(go())


def test_hints_reveal_on_the_clock_with_a_clue():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        start = datetime.fromisoformat(rnd["started_at"])
        await game.reveal_hints(guild, rnd, now=start + timedelta(hours=4, minutes=1))
        rnd = await bot.db.get_round(rnd["id"])
        assert rnd["hints_revealed"] == 2 and rnd["clue"] == "Scrambles a message"
        ids = cog.hint_ids(rnd)
        assert len(ids) == 2                                     # both missed hints post, one embed each
        first, second = (channel.messages[i].embed for i in ids)
        assert first.title == "📡 Hint 1 of 4: first letter" and "C _ _ _ _ _" in first.description
        assert "Scrambles a message" in second.description and "**2** Cipher Shards" in second.description
        assert f"/{rnd['message_id']})" in second.description    # links back to the round
        embed = channel.messages[rnd["message_id"]].embed
        hints = next(f.value for f in embed.fields if f.name == "Hints")
        assert "2 of 4 posted below" in hints and ":R>" in hints
        key = next(f.value for f in embed.fields if f.name == "Key")
        assert "C _ _ _ _ _" in key                               # the first-letter hint shows on the post too
        await game.reveal_hints(guild, rnd, now=start + timedelta(hours=4, minutes=6))
        assert len(cog.hint_ids(await bot.db.get_round(rnd["id"]))) == 2   # nothing new due: no repost

        # The next day's round closes this one (word revealed), removes its hints, then deletes its post.
        old = channel.messages[rnd["message_id"]]
        await game.start_round(guild, today=date(2026, 12, 13))
        assert channel.deleted == ids + [old.id]
        assert "transmission lost" in old.embed.title and old.view.children[0].disabled
        await bot.db.close()
    run(go())


def test_bought_hints_are_private_in_order_and_keep_the_reward():
    import pytest
    from mcpbot.common import BotError

    async def go():
        bot, guild, channel, game = await setup_game()
        with pytest.raises(BotError, match="no Decrypt"):
            await game.buy_hint(guild, SimpleNamespace(id=7), 5)
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)
        with pytest.raises(BotError, match="costs"):
            await game.buy_hint(guild, player, 5)
        await bot.db.change_shards(guild.id, 7, 12, "test")
        first = await game.buy_hint(guild, player, 5)
        assert "Hint 1 of 4" in first and "`C _ _ _ _ _`" in first and "doesn't drop" in first
        second = await game.buy_hint(guild, player, 5)
        assert "Hint 2 of 4" in second and "Scrambles a message" in second
        assert (await bot.db.get_member(guild.id, 7))["cipher_shards"] == 2
        assert len(channel.messages) == 1                   # nothing posted in the channel
        win = await game.award(guild, player, await bot.db.get_round(rnd["id"]))
        assert win.base == 4                                # paid-for hints keep the full base
        await bot.db.close()
    run(go())


def test_guess_counts_are_per_member_and_the_phrase_reads_well():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        assert await bot.db.count_guess(rnd["id"], 7) == 1
        assert await bot.db.count_guess(rnd["id"], 8) == 1
        assert await bot.db.count_guess(rnd["id"], 7) == 2
        assert (await bot.db.get_round(rnd["id"]))["guesses"] == 3
        await bot.db.close()
    run(go())
    assert rules.guesses_phrase(None) == "" and rules.guesses_phrase(0) == ""
    assert rules.guesses_phrase(1) == " on the first guess"
    assert rules.guesses_phrase(4) == " in **4** guesses"
    assert "decrypted today's key on the first guess!" in cog.winner_embed("<@1>", 1, 1).description
    assert "decrypted today's key!" in cog.winner_embed("<@1>", 1).description
    assert rules.later_line(1) == "1 more program decrypted it after."
    assert rules.later_line(3) == "3 more programs decrypted it after."


def test_gemini_word_reply_is_checked():
    good = '{"word": "Lantern", "clue": "Carried to light a dark path"}'
    assert rules.parse_word_reply(good, []) == ("LANTERN", "Carried to light a dark path")
    assert rules.parse_word_reply("```json\n" + good + "\n```", []) == ("LANTERN", "Carried to light a dark path")
    assert rules.parse_word_reply(good, ["lantern"]) is None                               # used in the last 90 days
    assert rules.parse_word_reply('{"word": "GRID", "clue": "A network of lines"}', []) is None   # under 5 letters
    assert rules.parse_word_reply('{"word": "ICE CREAM", "clue": "Cold dessert"}', []) is None
    assert rules.parse_word_reply('{"word": "EXTRAORDINARY", "clue": "Very unusual"}', []) is None  # over 10
    assert rules.parse_word_reply('{"word": "LANTERN", "clue": "A lantern, obviously"}', []) is None  # gives it away
    assert rules.parse_word_reply('{"word": "LANTERN"}', []) is None
    assert rules.parse_word_reply("not json", []) is None
    assert rules.parse_word_reply(None, []) is None
    prompt = rules.word_prompt(["CIPHER", "PIXEL"])
    assert "CIPHER, PIXEL" in prompt and "5 to 10" in prompt


def test_round_uses_gemini_word_and_falls_back_to_the_list(monkeypatch):
    calls = []

    async def gemini(prompt, **kw):
        calls.append(prompt)
        return '{"word": "LANTERN", "clue": "Carried to light a dark path"}'

    async def go():
        bot, guild, channel, game = await setup_game()
        monkeypatch.setattr(cog, "gemini_text", gemini)
        result = await game.start_round(guild, today=date(2026, 12, 11))
        assert "Gemini" in result
        rnd = await bot.db.round_for_day(guild.id, "2026-12-11")
        assert (rnd["word"], rnd["clue"], rnd["word_source"]) == ("LANTERN", "Carried to light a dark path", "gemini")
        # The next day Gemini repeats itself twice, so the list is used, and yesterday's word was in the prompt.
        await game.start_round(guild, today=date(2026, 12, 12))
        assert len(calls) == 3 and "LANTERN" in calls[-1]
        rnd = await bot.db.round_for_day(guild.id, "2026-12-12")
        assert (rnd["word"], rnd["word_source"]) == ("CIPHER", "list")
        # Turned off: Gemini isn't asked.
        await bot.db.set_setting(guild.id, "decrypt_ai", 0)
        await game.start_round(guild, today=date(2026, 12, 13))
        assert len(calls) == 3
        await bot.db.close()
    run(go())


def test_no_gemini_key_uses_the_list_without_retrying(monkeypatch):
    calls = []

    async def no_gemini(prompt, **kw):
        calls.append(prompt)
        return None

    async def go():
        bot, guild, channel, game = await setup_game()
        monkeypatch.setattr(cog, "gemini_text", no_gemini)
        await game.start_round(guild, today=date(2026, 12, 11))
        rnd = await bot.db.round_for_day(guild.id, "2026-12-11")
        assert (rnd["word"], rnd["word_source"]) == ("CIPHER", "list") and len(calls) == 1
        await bot.db.close()
    run(go())


def test_guess_check_rules():
    assert rules.repeated_letter("AAAAA") and not rules.repeated_letter("AAAAB")
    assert '"PLANET"' in rules.guess_prompt("PLANET")
    assert rules.parse_guess_reply('{"real": true}') is True
    assert rules.parse_guess_reply('{"real": false}') is False
    for unclear in (None, "", "yes", "[]", "{}", '{"real": "no"}', '{"real": 0}'):
        assert rules.parse_guess_reply(unclear) is None


async def one_guess(game, guild, member, round_id, text):
    game.cooldowns.clear()
    act = interaction(guild, member)
    await game.handle_guess(act, round_id, text)
    assert len(act.response.sent) == 1
    return act.response.sent[0]


def test_guesses_must_be_real_words(monkeypatch):
    asked = []
    answers = {"PLANET": '{"real": true}', "ABCDEF": '{"real": false}'}

    async def gemini(prompt, **kw):
        assert kw["label"] == "Decrypt guess" and "CIPHER" not in prompt and "user7" not in prompt
        asked.append(prompt)
        return next((a for w, a in answers.items() if w in prompt), None)

    async def go():
        bot, guild, channel, game = await setup_game()
        await bot.db.set_setting(guild.id, "decrypt_ai", 0)
        monkeypatch.setattr(cog, "gemini_text", gemini)
        await game.start_round(guild, today=date(2026, 12, 12))
        rid = (await bot.db.open_rounds())[0]["id"]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)

        async def guess(text):
            return await one_guess(game, guild, player, rid, text)

        async def count():
            return (await bot.db.get_round(rid))["guesses"]

        # One repeated letter is refused with no call, gives nothing away and isn't counted.
        reply = await guess("cccccc")
        assert "isn't a word" in reply and "right place" not in reply
        assert asked == [] and await count() == 0
        # Gemini's no and yes are both saved, so the second try doesn't ask again.
        for _ in range(2):
            assert "isn't a word" in await guess("abcdef")
        assert len(asked) == 1 and await count() == 0
        for _ in range(2):
            assert "letters are in the right place" in await guess("planet")
        assert len(asked) == 2 and await count() == 2
        # An admin's word passes even after Gemini said no.
        await bot.db.seed_words(guild.id, [("ABCDEF", None)])
        assert "right place" in await guess("abcdef")
        # The wrong length only hears the length, so it isn't checked.
        assert "6 letters long" in await guess("zzz")
        assert len(asked) == 2 and await count() == 4
        # No answer from Gemini lets the guess through and is asked again next time.
        for _ in range(2):
            assert "right place" in await guess("qwerty")
        assert len(asked) == 4 and await bot.db.word_check("QWERTY") is None
        # Off: anything goes. The key itself is never checked.
        await bot.db.set_setting(guild.id, "decrypt_word_check", 0)
        assert "right place" in await guess("cccccc")
        await bot.db.set_setting(guild.id, "decrypt_word_check", 1)
        assert "Decrypted" in await guess("cipher")
        assert len(asked) == 4
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())


def test_round_that_closes_during_the_word_check_takes_no_guess(monkeypatch):
    async def go():
        bot, guild, channel, game = await setup_game()
        await bot.db.set_setting(guild.id, "decrypt_ai", 0)
        await game.start_round(guild, today=date(2026, 12, 12))
        rid = (await bot.db.open_rounds())[0]["id"]

        async def slow(prompt, **kw):
            await bot.db.update_round(rid, closed=1)
            return '{"real": true}'

        monkeypatch.setattr(cog, "gemini_text", slow)
        assert "closed" in await one_guess(game, guild, guild.add_member(7), rid, "planet")
        assert (await bot.db.get_round(rid))["guesses"] == 0
        await bot.db.close()
    run(go())


def test_winner_post_goes_to_the_announcement_channel_and_is_deleted_next_round():
    async def go():
        bot, guild, channel, game = await setup_game()
        news = guild.add_channel(GameChannel(61, "announcements"))
        await bot.db.set_setting(guild.id, "decrypt_announce_channel_id", 61)
        await game.start_round(guild, today=date(2026, 12, 11))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)
        await game.handle_guess(interaction(guild, player), rnd["id"], "cipher")
        rnd = await bot.db.get_round(rnd["id"])
        assert rnd["winner_channel_id"] == 61 and rnd["winner_message_id"] in news.messages
        post = news.messages[rnd["winner_message_id"]].embed
        assert "<@7>" in post.description and "on the first guess" in post.description
        assert "CIPHER" not in post.description and f"/{rnd['message_id']})" in post.description
        assert len(channel.messages) == 1                                   # only the round in the game channel
        await game.start_round(guild, today=date(2026, 12, 12))
        assert rnd["winner_message_id"] in news.deleted
        await bot.db.close()
    run(go())


def test_hint_after_a_win_is_sold_but_not_to_solvers():
    import pytest
    from mcpbot.common import BotError

    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        winner = guild.add_member(7, roles=[guild.get_role(1001)])
        other = guild.add_member(8, roles=[guild.get_role(1001)])
        for uid in (7, 8):
            await bot.db.ensure_member(guild.id, uid)
            await bot.db.change_shards(guild.id, uid, 10, "test")
        await game.handle_guess(interaction(guild, winner), rnd["id"], "cipher")
        with pytest.raises(BotError, match="already decrypted"):
            await game.buy_hint(guild, winner, 5)
        text = await game.buy_hint(guild, other, 5)
        assert "Hint 1 of 4" in text and "already been decrypted" in text
        await bot.db.close()
    run(go())


def test_late_reward_follows_the_settings():
    async def go():
        bot, guild, channel, game = await setup_game()
        await bot.db.set_setting(guild.id, "decrypt_late_shards", 3)
        await bot.db.set_setting(guild.id, "decrypt_late_energy_pct", 0)
        await bot.db.set_setting(guild.id, "decrypt_late_win", 0)
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        for uid in (7, 8):
            guild.add_member(uid, roles=[guild.get_role(1001)])
            await bot.db.ensure_member(guild.id, uid)
        await game.handle_guess(interaction(guild, guild.get_member(7)), rnd["id"], "cipher")
        late = interaction(guild, guild.get_member(8))
        await game.handle_guess(late, rnd["id"], "cipher")
        assert "you get **3** Cipher Shards." in late.response.sent[0]
        row = await bot.db.get_member(guild.id, 8)
        assert row["cipher_shards"] == 3 and row["game_wins"] == 0 and row["xp"] == 0
        await game.refresh(guild, rnd["id"])
        assert "**3** Cipher Shards" in channel.messages[rnd["message_id"]].embed.description
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())
    assert rules.late_energy(20, 50) == 10 and rules.late_energy(25, 50) == 13 and rules.late_energy(20, 0) == 0


def test_reopen_reposts_a_round_locked_by_the_old_rules():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)
        start = datetime.fromisoformat(rnd["started_at"])
        await game.reveal_hints(guild, rnd, now=start + timedelta(hours=2, minutes=1))
        await game.handle_guess(interaction(guild, player), rnd["id"], "cipher")
        # As the old rules left it: closed on the win, hints deleted.
        await game.clear_hints(guild, rnd["id"])
        await bot.db.update_round(rnd["id"], closed=1)
        await bot.db._run("UPDATE word_rounds SET started_at = ? WHERE id = ?",
                          ((start - timedelta(hours=3)).isoformat(), rnd["id"]))      # 3 hours in: 1 hint due
        old = await bot.db.get_round(rnd["id"])
        result = await game.reopen_round(guild, today=date(2026, 12, 12))
        assert "open again" in result
        new = await bot.db.get_round(rnd["id"])
        assert new["closed"] == 0 and new["winner_id"] == 7
        assert {old["message_id"], old["winner_message_id"]} <= set(channel.deleted)
        post = channel.messages[new["message_id"]]
        assert "still open" in post.embed.title and post.view is game.view
        winner = channel.messages[new["winner_message_id"]].embed
        assert "<@7>" in winner.description and "CIPHER" not in winner.description
        assert "first win" in winner.description
        assert new["hints_revealed"] == 1 and len(cog.hint_ids(new)) == 1   # the hints so far, posted again
        late = interaction(guild, guild.add_member(8))
        await bot.db.ensure_member(guild.id, 8)
        await game.handle_guess(late, new["id"], "cipher")
        assert "got there first" in late.response.sent[0]
        assert "no round" in await game.reopen_round(guild, today=date(2026, 12, 13))
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())


# ---- several rounds a day -------------------------------------------------------
def pacific(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=cog.grid.ZONE)


def test_round_times_parse_and_schedule():
    rows = rules.parse_times("18:00 8:00 -21:30 25:00 junk 08:00")
    assert rows == [("18:00", True), ("08:00", True), ("21:30", False)]
    assert rules.format_times(rows) == "18:00 08:00 -21:30"
    assert rules.active_slots("18:00 08:00 -21:30 12:00") == ["08:00", "12:00", "18:00"]
    times = "08:00 12:00 18:00"
    assert rules.slot_due(times, pacific(2026, 12, 18, 12, 5))[1:] == ("12:00", pacific(2026, 12, 18, 12))
    day, slot, _ = rules.slot_due(times, pacific(2026, 12, 18, 2))         # before 8 AM: last night's round
    assert (day, slot) == (date(2026, 12, 17), "18:00")
    assert rules.slot_due("-12:00", pacific(2026, 12, 18, 13)) is None
    assert rules.next_slot_after(times, pacific(2026, 12, 18, 12)) == pacific(2026, 12, 18, 18)
    assert rules.next_slot_after(times, pacific(2026, 12, 18, 18)) == pacific(2026, 12, 19, 8)
    assert rules.next_slot_after("12:00", pacific(2026, 12, 18, 12)) == pacific(2026, 12, 19, 12)
    assert rules.later_slot_on_day(times, "12:00") and not rules.later_slot_on_day(times, "18:00")
    assert rules.slot_label("18:00") == "6:00 PM" and rules.slot_label("00:30") == "12:30 AM"


def test_hint_times_fit_the_round():
    assert rules.hint_minutes(24 * 60) == [120, 240, 360, 600]                # one round a day: as before
    assert rules.hint_minutes(6 * 60) == [30, 60, 90, 150]
    assert rules.hint_minutes(6 * 60, "fixed") == [120, 240]                  # the rest would come after the end
    assert rules.hints_phrase([120, 240, 360, 600]) == "2, 4, 6 and 10 hours"
    assert rules.hints_phrase([30, 60, 90, 150]) == "30 minutes, 1 hour, 1½ hours and 2½ hours"
    assert rules.hint_hours_value([30, 60, 90, 150]) == "0.5, 1, 1.5 and 2.5"
    start = pacific(2026, 12, 18, 12)
    assert rules.hints_due(start, start + timedelta(minutes=61), [30, 60, 90, 150]) == 2
    assert rules.next_hint_at(start, 3, [30, 60, 90, 150]) == start + timedelta(minutes=150)
    assert rules.next_hint_at(start, 2, [120, 240]) is None
    assert rules.scaled(6, 50) == 3 and rules.scaled(1, 50) == 1 and rules.scaled(5, 0) == 0
    assert rules.scaled(20, 100) == 20 and rules.scaled(3, 50) == 2


def test_rounds_start_at_each_time_and_later_rounds_pay_less():
    async def go():
        bot, guild, channel, game = await setup_game()
        await bot.db.set_setting(guild.id, "decrypt_times", "08:00 12:00 18:00")
        await bot.db.set_setting(guild.id, "decrypt_ai", 0)
        assert await game.start_due_round(guild, now=pacific(2026, 12, 18, 7, 0)) is None   # 6 PM was too long ago
        assert (await game.start_due_round(guild, now=pacific(2026, 12, 18, 8, 1))).startswith("Round started")
        assert await game.start_due_round(guild, now=pacific(2026, 12, 18, 8, 2)) is None   # once per time
        first = await bot.db.latest_round(guild.id)
        assert first["slot"] == "08:00" and first["reward_pct"] == 100 and first["hint_minutes"] == "20 40 60 100"
        assert cog.next_round(first) == pacific(2026, 12, 18, 12)
        how = next(f.value for f in channel.messages[first["message_id"]].embed.fields if f.name == "How to play")
        assert "after 20 minutes, 40 minutes, 1 hour and 1 hour 40 minutes" in how

        assert (await game.start_due_round(guild, now=pacific(2026, 12, 18, 12, 0))).startswith("Round started")
        second = await bot.db.latest_round(guild.id)
        assert second["slot"] == "12:00" and second["reward_pct"] == 50 and second["day"] == "2026-12-18"
        assert (await bot.db.get_round(first["id"]))["closed"] == 1
        assert first["message_id"] in channel.deleted                         # only the current round stays up

        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)
        right = interaction(guild, player)
        await game.handle_guess(right, second["id"], "cipher")
        assert "**2** Cipher Shards" in right.response.sent[0] and "50% for a later round" in right.response.sent[0]
        row = await bot.db.get_member(guild.id, 7)
        assert row["cipher_shards"] == 2 and row["xp"] == 10                  # half of 4 shards and of 20 Energy
        assert (await bot.db.get_round(second["id"]))["shards_awarded"] == 2

        # A round started by hand runs until the next time, which replaces it.
        await game.start_round(guild, force=True, now=pacific(2026, 12, 18, 16, 0))
        manual = await bot.db.latest_round(guild.id)
        assert manual["slot"] == "16:00" and cog.next_round(manual) == pacific(2026, 12, 18, 18)
        assert (await game.start_due_round(guild, now=pacific(2026, 12, 18, 18, 0))).startswith("Round started")
        assert (await bot.db.latest_round(guild.id))["slot"] == "18:00"
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())


def test_streak_can_need_every_round_of_a_day():
    async def go():
        bot, guild, channel, game = await setup_game()
        db = bot.db
        for slot, winner in (("08:00", 5), ("18:00", None)):
            rid = await db.create_round(guild.id, "2026-12-14", "CIPHER", slot=slot)
            if winner:
                await db.claim_win(rid, winner, 4, 1)
        rid = await db.create_round(guild.id, "2026-12-15", "CIPHER", slot="08:00")
        await db.claim_win(rid, 5, 4, 1)
        assert await db.solved_days(guild.id, "2026-12-14", "2026-12-20") == {"2026-12-14", "2026-12-15"}
        assert await db.solved_days(guild.id, "2026-12-14", "2026-12-20", "all") == {"2026-12-15"}
        await db.close()
    run(go())


# ---- the round results post -------------------------------------------------------------------
def test_results_rank_by_fewest_guesses_and_add_a_slow_first_solver():
    start = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
    at = lambda m: start + timedelta(minutes=m)                        # noqa: E731
    solvers = [{"user_id": 1, "guesses": 9, "solved_at": at(5), "first": True, "hints": 0}]
    solvers += [{"user_id": uid, "guesses": g, "solved_at": at(m), "first": False, "hints": h}
                for uid, g, m, h in ((2, 3, 10, 1), (3, 2, 30, 2), (4, 3, 8, 0), (5, 4, 40, 3), (6, 8, 50, 4),
                                     (7, None, 60, 0))]
    values = rules.results_values(solvers, "CIPHER", start, 12)
    lines = values["top"].split("\n")
    assert lines == ["🥇 <@3>: 2 guesses, 2 hints", "🥈 <@4>: 3 guesses, no hints", "🥉 <@2>: 3 guesses, 1 hint",
                     "4. <@5>: 4 guesses, 3 hints", "5. <@6>: 8 guesses, 4 hints"]
    assert values["first"] == "<@1>: 9 guesses, no hints"
    assert values["word"] == "CIPHER" and values["solvers"] == "7" and values["players"] == "12"
    # The first solver in the five gets no extra line, so its section is dropped.
    quick = rules.results_values(solvers[:3], "CIPHER", start, 3)
    assert quick["first"] == "" and "<@1>: 9 guesses" in quick["top"]
    embed = cog.results_embed(quick)
    assert [f.name for f in embed.fields] == ["Fewest guesses"] and "**CIPHER**" in embed.description
    assert rules.results_values([], "CIPHER", start, 4)["top"] == "Nobody decrypted it this round."
    assert cog.results_embed(quick, "# Done\n{top}\n## First\n{first}").description.startswith("🥇")


def test_hints_out_counts_public_and_bought_hints_at_the_solve():
    start = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
    offsets = [120, 240, 360, 600]
    assert rules.hints_out(start, start + timedelta(minutes=250), offsets) == 2
    bought = [(1, start + timedelta(minutes=5)), (2, start + timedelta(minutes=6)), (3, start + timedelta(minutes=99))]
    assert rules.hints_out(start, start + timedelta(minutes=10), offsets, bought) == 2   # hint 3 was bought later
    assert rules.hints_out(start, start + timedelta(minutes=700), offsets, bought) == 4


def test_round_end_posts_results_to_the_announcement_channel_when_on():
    async def go():
        bot, guild, channel, game = await setup_game()
        news = guild.add_channel(GameChannel(61, "announcements"))
        await bot.db.set_setting(guild.id, "decrypt_announce_channel_id", 61)
        await game.start_round(guild, today=date(2026, 12, 11))
        rnd = (await bot.db.open_rounds())[0]
        for uid in (7, 8, 9):
            guild.add_member(uid, roles=[guild.get_role(1001)])
            await bot.db.ensure_member(guild.id, uid)
        await bot.db.change_shards(guild.id, 9, 10, "test")

        async def guess(uid, word):
            game.cooldowns.clear()
            await game.handle_guess(interaction(guild, guild.get_member(uid)), rnd["id"], word)

        for word in ("wrongs", "wrongs", "cipher"):          # 7 wins in 3 guesses
            await guess(7, word)
        await guess(8, "cipher")                              # 8 in 1
        await game.buy_hint(guild, guild.get_member(9), 5)
        await guess(9, "wrongs")
        await guess(9, "cipher")                              # 9 in 2, with the hint they bought
        await game.start_round(guild, today=date(2026, 12, 12))
        assert len(news.messages) == 0                        # off by default: no results post
        rnd = (await bot.db.open_rounds())[0]
        await bot.db.set_setting(guild.id, "decrypt_results", 1)
        for uid, words in ((8, ("a", "b", "c", "d", "cipher")), (7, ("cipher",))):
            for word in words:
                await guess(uid, word)
        await game.buy_hint(guild, guild.get_member(9), 5)
        await guess(9, "cipher")
        await game.start_round(guild, today=date(2026, 12, 13))
        posts = [m.embed for m in news.messages.values() if m.embed.title.endswith("round results")]
        assert len(posts) == 1
        top = posts[0].fields[0].value.split("\n")
        assert top == ["🥇 <@7>: 1 guess, no hints", "🥈 <@9>: 1 guess, 1 hint", "🥉 <@8>: 5 guesses, no hints"]
        assert len(posts[0].fields) == 1                      # the first solver (8) is in the top five
        assert "**CIPHER**" in posts[0].description
        assert news.sent and all(m.embed.title != "🏆 Grid decrypted" for m in news.messages.values())
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())


def test_words_are_in_uk_spelling():
    for word, _ in rules.load_words():
        assert rules.uk_spelling(word) == word and word not in rules.NOT_UK, word
    table = rules.uk_spellings()
    assert not set(table) & set(table.values())
    for us, uk in (("CALDRON", "CAULDRON"), ("COLOR", "COLOUR"), ("CENTER", "CENTRE"), ("REALIZE", "REALISE"),
                   ("GRAY", "GREY"), ("JEWELRY", "JEWELLERY"), ("TRAVELER", "TRAVELLER"), ("FIBER", "FIBRE")):
        assert rules.uk_spelling(us) == uk
    for fine in ("CAULDRON", "PRIZE", "PRIZED", "SIZE", "SEIZE", "CAPSIZE", "PROGRAM", "DISC", "LANTERN", "ERROR",
                 "MIRROR", "ACTOR", "WHISKEY", "ADAPTER", "PENNE"):
        assert rules.uk_spelling(fine) == fine
    assert "UK (British) spelling" in rules.word_prompt([]) and "UK spelling" in rules.clue_prompt("CIPHER")


def test_gemini_american_spelling_becomes_uk():
    reply = '{"word": "Caldron", "clue": "A witch stirs potions in it"}'
    assert rules.parse_word_reply(reply, []) == ("CAULDRON", "A witch stirs potions in it")
    assert rules.parse_word_reply(reply, ["CALDRON"]) is None and rules.parse_word_reply(reply, ["CAULDRON"]) is None
    assert rules.parse_word_reply('{"word": "FIBER", "clue": "Dietary fiber"}', []) is None      # gives it away
    assert rules.parse_word_reply('{"word": "METER", "clue": "A hundred centimetres"}', []) is None
    assert rules.parse_word_reply('{"word": "ENROLLMENT", "clue": "Joining a course"}', []) == (
        "ENROLMENT", "Joining a course")
    assert rules.parse_word_reply('{"word": "ARCHEOLOGY", "clue": "Digging up the past"}', []) is None   # 11 letters


def test_american_word_on_a_servers_list_is_played_in_uk_spelling():
    async def go():
        bot, guild, channel, game = await setup_game()
        await bot.db.set_setting(guild.id, "decrypt_ai", 0)
        await bot.db.remove_word(guild.id, "CIPHER")
        await bot.db.seed_words(guild.id, [("FIBER", "Glass threads carrying light"), ("METER", "x"), ("ARCHEOLOGY", "y")])
        await game.start_round(guild, today=date(2026, 12, 12))
        assert (await bot.db.round_for_day(guild.id, "2026-12-12"))["word"] == "FIBRE"
        used = {r["word"]: r["last_used"] for r in await bot.db.list_words(guild.id)}
        assert used == {"FIBER": "2026-12-12", "METER": None, "ARCHEOLOGY": None}
        for task in game.edit_tasks.values():
            task.cancel()
        await bot.db.close()
    run(go())

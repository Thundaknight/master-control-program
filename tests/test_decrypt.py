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
    all_recent = [{"word": "A", "clue": None, "last_used": "2026-12-01"},
                  {"word": "B", "clue": None, "last_used": "2026-11-30"}]
    assert rules.pick_word(all_recent, today)[0] == "B"
    assert rules.pick_word([], today) is None


def test_hints_and_shards():
    start = datetime(2026, 12, 12, 20, tzinfo=timezone.utc)
    assert rules.hints_due(start, start + timedelta(hours=1, minutes=59)) == 0
    assert rules.hints_due(start, start + timedelta(hours=4)) == 2
    assert rules.hints_due(start, start + timedelta(hours=30)) == 3
    assert rules.next_hint_at(start, 1) == start + timedelta(hours=4)
    assert rules.next_hint_at(start, 3) is None
    assert rules.pattern("CIPHER", 0) == "_ _ _ _ _ _"
    assert rules.pattern("CIPHER", 1) == "C _ _ _ _ _"
    assert rules.pattern("CIPHER", 3) == "C _ _ _ _ R"
    assert [rules.rank_multiplier(n) for n in range(1, 13)] == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 5, 5]
    assert [rules.shards_for(n) for n in (1, 3, 6, 8, 10)] == [4, 8, 12, 16, 20]
    assert [rules.shards_for(6, h) for h in range(5)] == [12, 9, 6, 3, 3]
    assert [rules.streak_bonus(n) for n in (1, 2, 3, 4)] == [0, 0, 5, 0]


def test_clue_safety():
    assert rules.safe_clue("Spins on a program's back", "DISC") == "Spins on a program's back"
    assert rules.safe_clue("A disc game", "DISC") is None
    assert rules.safe_clue("Ciphers galore", "CIPHER") is None
    assert rules.safe_clue("", "DISC") is None


def test_feedback():
    assert rules.letter_feedback("GRIP", "GRID") == "3 of 4 letters are in the right place."
    assert rules.letter_feedback("GR", "GRID") == "The key is 4 letters long."


# ---- the cog -------------------------------------------------------------------------------------
class Message:
    def __init__(self, id, embed=None, view=None):
        self.id, self.embed, self.view = id, embed, view

    async def edit(self, embed=None, view=None):
        self.embed, self.view = embed, view


class GameChannel(FakeChannel):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.messages = {}

    async def send(self, content=None, embed=None, view=None, **kw):
        msg = Message(len(self.messages) + 500, embed, view)
        self.messages[msg.id] = msg
        self.sent.append(content if embed is None else embed)
        return msg

    def get_partial_message(self, id):
        return self.messages[id]


class Response:
    def __init__(self):
        self.sent, self.modal = [], None

    async def send_message(self, text=None, **kw):
        self.sent.append(text)

    async def send_modal(self, modal):
        self.modal = modal


def interaction(guild, member, message_id=None):
    return SimpleNamespace(guild=guild, guild_id=guild.id, user=member, response=Response(),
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
        await game.start_round(guild, today=date(2026, 12, 12))
        first = await bot.db.get_round(first["id"])
        assert first["closed"] == 1
        old = channel.messages[first["message_id"]]
        assert old.view is None and "CIPHER" in old.embed.description
        assert len(await bot.db.open_rounds()) == 1
        await bot.db.close()
    run(go())


def test_wrong_then_right_guess_pays_shards_xp_and_promotes():
    async def go():
        bot, guild, channel, game = await setup_game()
        await game.start_round(guild, today=date(2026, 12, 12))
        rnd = (await bot.db.open_rounds())[0]
        player = guild.add_member(7, roles=[guild.get_role(1001)])
        await bot.db.ensure_member(guild.id, 7)

        click = interaction(guild, player, rnd["message_id"])
        await game.open_guess(click)
        assert click.response.modal is not None

        wrong = interaction(guild, player)
        await game.handle_guess(wrong, rnd["id"], "cipers")
        assert wrong.response.sent[0].startswith("❌ Decryption failed")

        early = interaction(guild, player)
        await game.handle_guess(early, rnd["id"], "cipher")
        assert "recharging" in early.response.sent[0]       # 30 s between guesses

        game.cooldowns.clear()
        right = interaction(guild, player)
        await game.handle_guess(right, rnd["id"], " Cipher ")
        assert "Decrypted" in right.response.sent[0]
        row = await bot.db.get_member(guild.id, 7)
        assert row["cipher_shards"] == 4 and row["game_wins"] == 1 and row["xp"] == 20
        done = await bot.db.get_round(rnd["id"])
        assert done["winner_id"] == 7 and done["guesses"] == 2
        assert "decrypted **CIPHER**" in channel.sent[-1]

        late = interaction(guild, guild.add_member(8))
        await game.handle_guess(late, rnd["id"], "cipher")
        assert "closed" in late.response.sent[0]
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
        assert result[1] == 5 and result[0] == 17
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
        embed = channel.messages[rnd["message_id"]].embed
        hints = next(f.value for f in embed.fields if f.name == "Hints")
        assert "C _ _ _ _ _" in hints and "Scrambles a message" in hints and ":R>" in hints
        await bot.db.close()
    run(go())

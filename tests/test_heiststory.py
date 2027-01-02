"""The Data Heist story: the prompt, checking Gemini's reply, the built-in story and the result post."""
import json
import random
import re
from datetime import timezone
from types import SimpleNamespace

from mcpbot import heiststory
from mcpbot.cogs import heist as heist_cog
from mcpbot.namefilter import TermLists
from tests.fakes import run
from tests.test_games import local, setup

GOOD = {"outcome": "success", "opening": "The Grid went dark.",
        "moments": ["{p2} passed the analysis desk with a classic bluff.", "{p1} followed {p2} and reset the laser."],
        "ending": "The vault opened and everyone rode home."}


def reply(**changes):
    return json.dumps({**GOOD, **changes})


def test_prompt_has_the_outcome_and_only_placeholders():
    won, lost = (heiststory.prompt_for(3, ok, heiststory.SCENES[0]) for ok in (True, False))
    assert "SUCCESS" in won and "FAILURE" not in won and "FAILURE" in lost and "SUCCESS" not in lost
    assert "{p1}, {p2}, {p3}." in won and "{p4}" not in won and "<@" not in won


def test_a_good_reply_keeps_its_order_and_gets_mentions():
    story = heiststory.render(heiststory.parse_reply(reply(), 2, True), [70, 80])
    assert story.startswith("The Grid went dark.") and story.endswith("everyone rode home.")
    assert story.index("<@80> passed") < story.index("<@70> followed <@80>") and "{" not in story


def test_replies_that_are_not_usable():
    for text in (None, "", "nope", "[]", reply(outcome="failure"), reply(opening=""), reply(ending="They won 500."),
                 reply(ending="See www.example.com"), reply(opening="Hi @everyone"), reply(opening="x" * 400),
                 reply(opening="Meet {p3}."), reply(opening=None), reply(moments=[]), reply(moments="{p1} ran.")):
        assert heiststory.parse_reply(text, 2, True) is None, text
    assert heiststory.parse_reply(reply(), 2, False) is None
    assert heiststory.parse_reply(reply(ending="What a zorblat."), 2, True, TermLists({"zorblat"}, set())) is None


def test_a_forgotten_player_gets_a_built_in_line():
    story = heiststory.parse_reply(reply(moments=["{p1} sang.", "{p2} has 3 hats."]), 2, True, rng=random.Random(1))
    assert "{p1} sang." in story and "hats" not in story
    assert any(deed.replace("{who}", "{p2}") in story for deed in heiststory.DEEDS)


def test_built_in_story_names_everyone_and_fits():
    for size in (1, 2, 20, 40):
        for ok in (True, False):
            cast, extras = heiststory.casting([10 ** 18 + n for n in range(size)], random.Random(size))
            story = heiststory.render(heiststory.builtin(len(cast), ok), cast, extras)
            assert len(story) <= heiststory.STORY_MAX
            assert all(f"<@{uid}>" in story for uid in cast) and any(e in story for e in heiststory.ENDINGS[ok])
            assert not extras or f"{len(extras) - heiststory.EXTRAS_SHOWN} more" in story


def test_a_story_too_long_to_post_is_refused():
    assert heiststory.render("{p1} " * 400, [10 ** 18]) is None


def crack(monkeypatch, roll, on=1, answer=None):
    """Two members stake, the vault is cracked with `roll`. Returns (posts, prompts, heist row, shards of 7)."""
    prompts = []

    async def fake(prompt, **kw):
        prompts.append((prompt, kw))
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(heist_cog, "gemini_text", fake)

    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "heist_enabled", 1)
        await db.set_setting(guild.id, "heist_story", on)
        cog = heist_cog.DataHeist(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))
        row = await db.heist_for_week(guild.id, "2026-12-14")
        for uid in (7, 8):
            guild.add_member(uid)
            await db.change_shards(guild.id, uid, 20, "test")
            await db.add_stake(guild.id, row["id"], uid, 20, 50)
        await cog.tick(guild, now=local(2026, 12, 18, 18, 1).astimezone(timezone.utc),
                       rng=SimpleNamespace(randint=lambda lo, hi: roll))
        out = (channel.sent[-1], channel.messages[row["message_id"]].embed, prompts, await db.get_heist(row["id"]),
               (await db.get_member(guild.id, 7))["cipher_shards"])
        await db.close()
        return out
    return run(go())


def test_result_post_tells_geminis_story(monkeypatch):
    post, vault, prompts, row, shards = crack(monkeypatch, 1, answer=reply())
    assert row["status"] == "cracked" and shards > 20
    assert post.description.startswith("The Grid went dark.") and "Rolled **1**" in post.description
    assert "<@7>" in post.description and "<@8>" in post.description
    assert vault.description.startswith("Rolled")                       # only the result post has the story
    (prompt, kw), = prompts
    assert "SUCCESS" in prompt and not re.search(r"<@|\b[78]\b", prompt) and kw["label"] == "Data Heist"


def test_failed_heist_and_broken_gemini_still_get_a_story_and_a_result(monkeypatch):
    for answer in (None, "nonsense", reply()):                        # the last one tells the wrong outcome
        post, _, prompts, row, _ = crack(monkeypatch, 100, answer=answer)
        assert row["status"] == "failed" and "FAILURE" in prompts[0][0]
        assert any(e in post.description for e in heiststory.ENDINGS[False]), answer
        assert "<@7>" in post.description and "<@8>" in post.description
    post, _, _, row, shards = crack(monkeypatch, 1, answer=RuntimeError("boom"))
    assert row["status"] == "cracked" and shards > 20 and post.description.startswith("Rolled")


def test_off_by_default_means_no_story_and_no_call(monkeypatch):
    post, _, prompts, _, _ = crack(monkeypatch, 1, on=0, answer=reply())
    assert not prompts and post.description.startswith("Rolled")

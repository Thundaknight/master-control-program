from datetime import datetime, timezone

from mcpbot import posttext as pt
from mcpbot import web as w
from mcpbot.cogs.decrypt import round_embed
from mcpbot.cogs.trivia import round_embed as trivia_embed
from mcpbot.db import SETTINGS_DEFAULTS

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)


def test_parse_splits_title_description_and_sections():
    post = pt.parse("# Hi {x}\nline one\n\nline two\n## Big\nwide\n### Small\nside")
    assert post.title == "Hi {x}" and post.description == "line one\n\nline two"
    assert post.fields == [("Big", "wide", False), ("Small", "side", True)]


def test_render_fills_values_and_drops_empty_sections():
    post = pt.render("decrypt", "# T\n## Streak\n{streak}\n## Key\n{key} {nope}", {"streak": "", "key": "_ _"})
    assert post.fields == [("Key", "_ _ {nope}", False)]


def test_every_default_uses_only_its_own_values():
    for game in pt.GAMES:
        assert pt.problems(game, pt.DEFAULTS[game]) == [], game
    assert pt.unknown("glitch", "{reward} {questions}") == ["questions"]
    assert pt.problems("glitch", "  ") != []


def test_values_never_blow_discord_limits():
    post = pt.render("recognizer", "# x\n{quote}\n## A\n{quote}", {"quote": "y" * 9000})
    assert len(post.description) == pt.DESC_MAX and len(post.fields[0][1]) == pt.VALUE_MAX


def test_every_game_post_follows_its_saved_text():
    s = dict(SETTINGS_DEFAULTS)
    for game in pt.GAMES:
        s[pt.setting_key(game)] = f"# Custom {game}\nHello"
        embed = w.SAMPLES[game](s, NOW)[0]
        assert embed.title == f"Custom {game}" and embed.description == "Hello", game
        assert not embed.fields, game


def test_editing_keeps_live_values_live():
    rnd = w.sample_round(NOW)
    embed = round_embed(rnd, NOW, template="# Go\n{letters} letters, {reward} shards")
    assert embed.description == "7 letters, 4 shards"
    row = {"questions": "[]", "closed": 0, "seconds": 0, "reward": 3, "perfect_bonus": 1,
           "started_at": NOW.isoformat(), "closes_at": NOW.isoformat()}
    assert trivia_embed(row, 0, "# T\n{timer} {reward}").description == "There's no timer, but no searching! 3"

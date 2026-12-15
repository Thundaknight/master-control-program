"""Pure rules: weights, time windows, promotion and demotion."""
from datetime import date, datetime, timezone

from mcpbot import grid

RANKS = [dict(r, role_id=1000 + r["rank_number"],
              **{k: r.get(k, 0) for k in ("min_messages", "min_xp", "min_energy", "min_wins", "weekly_upkeep")})
         for r in grid.DEFAULT_RANKS]


def standing(rank=1, messages=0, xp=0, energy=0, wins=0, week=0):
    return grid.Standing(rank=rank, messages=messages, xp=xp, energy=energy, wins=wins, week_energy=week)


def test_weights_ignore_junk_and_keep_divisors_positive():
    w = grid.weights({"message": 5, "media": "lots", "voice_minutes": 0, "nope": 9, "game_win": True})
    assert w["message"] == 5
    assert w["media"] == 5
    assert w["voice_minutes"] == 10
    assert w["game_win"] == 20
    assert "nope" not in w


def test_rank2_needs_five_messages():
    assert grid.promotion_target(RANKS, standing(messages=4, xp=12)) == 1
    assert grid.promotion_target(RANKS, standing(messages=5, xp=15)) == 2


def test_climbs_several_ranks_at_once():
    assert grid.promotion_target(RANKS, standing(messages=50, xp=260, energy=260)) == 5


def test_high_ranks_need_energy_and_upkeep():
    # Plenty of XP but no Energy: stuck at 5.
    assert grid.promotion_target(RANKS, standing(rank=5, messages=500, xp=9000, energy=100, week=500)) == 5
    # Lifetime Energy for 7 but only 60 this week: reaches 6, not 7.
    assert grid.promotion_target(RANKS, standing(rank=5, messages=500, xp=9000, energy=1300, week=60)) == 6
    assert grid.promotion_target(RANKS, standing(rank=5, messages=500, xp=9000, energy=1300, week=90)) == 7


def test_iso_needs_three_wins():
    s = dict(rank=7, messages=900, xp=9000, energy=2100, week=200)
    assert grid.promotion_target(RANKS, standing(wins=2, **s)) == 7
    assert grid.promotion_target(RANKS, standing(wins=3, **s)) == 8


def test_unmapped_role_stops_the_climb():
    ranks = [dict(r) for r in RANKS]
    ranks[3]["role_id"] = None   # rank 4
    assert grid.promotion_target(ranks, standing(messages=50, xp=260, energy=260)) == 3


def test_new_rank_11_is_used_when_added():
    ranks = RANKS + [dict(rank_number=11, role_id=1011, min_messages=0, min_xp=0, min_energy=8000, min_wins=0,
                          weekly_upkeep=250)]
    s = standing(rank=10, messages=1, xp=1, energy=8000, wins=3, week=250)
    assert grid.promotion_target(ranks, s) == 11


def test_demotion_one_rank_and_floor():
    assert grid.demotion_target(RANKS, standing(rank=8, week=119), floor=5) == 7
    assert grid.demotion_target(RANKS, standing(rank=8, week=120), floor=5) == 8
    assert grid.demotion_target(RANKS, standing(rank=6, week=0), floor=5) == 5
    assert grid.demotion_target(RANKS, standing(rank=5, week=0), floor=5) == 5
    assert grid.demotion_target(RANKS, standing(rank=3, week=0), floor=5) == 3
    assert grid.demotion_target(RANKS, standing(rank=8, week=0), floor=8) == 8


def test_weeks():
    thursday = date(2026, 12, 17)
    assert grid.week_start(thursday) == date(2026, 12, 14)
    assert grid.last_full_week(date(2026, 12, 14)) == (date(2026, 12, 7), date(2026, 12, 13))
    assert grid.rolling_week(thursday) == (date(2026, 12, 11), date(2026, 12, 17))


def test_local_day_is_pacific_fixed_utc_minus_7():
    # 06:30 UTC on Dec 13 is still Dec 12 in BC (UTC-7, no winter change any more).
    assert grid.local_day(datetime(2026, 12, 13, 6, 30, tzinfo=timezone.utc)) == date(2026, 12, 12)
    assert grid.local_day(datetime(2026, 12, 13, 7, 30, tzinfo=timezone.utc)) == date(2026, 12, 13)
    assert grid.local_midnight_utc(date(2026, 12, 13)) == "2026-12-13T07:00:00+00:00"


def test_discord_timestamp():
    assert grid.discord_ts(datetime(2026, 12, 13, 7, 0, tzinfo=timezone.utc), "R") == "<t:1797145200:R>"


def test_media():
    assert grid.is_media([object()], "")
    assert grid.is_media([], "look https://tenor.com/view/abc")
    assert not grid.is_media([], "plain text https://example.com")


def test_upkeep_pace():
    assert grid.upkeep_behind(120, 40, 3)        # 40/120 by Thursday morning: behind (needs ~51)
    assert not grid.upkeep_behind(120, 60, 3)
    assert not grid.upkeep_behind(0, 0, 3)


def test_describe_requirement():
    assert grid.describe_requirement(RANKS[7]) == "2,000 Energy, 3 game wins; upkeep 120 Energy a week"
    assert grid.describe_requirement(RANKS[0]) == "joins the server"


def test_old_weight_keys_carry_over():
    w = grid.weights({"message": 4, "media_bonus": 3, "voice_minutes_per_xp": 15, "stream_minutes_per_xp": 5})
    assert (w["media"], w["voice_minutes"], w["stream_minutes"], w["voice_points"]) == (7, 15, 5, 1)


def test_media_cooldown_starts_from_old_shared_cooldown():
    assert grid.weights({"message_cooldown": 60})["media_cooldown"] == 60
    assert grid.weights({"message_cooldown": 60, "media_cooldown": 5})["media_cooldown"] == 5

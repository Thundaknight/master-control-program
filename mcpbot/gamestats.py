"""Game numbers for the Stats > Games page. Pure logic, no Discord calls.

Everything here works from rows the games keep (rounds, guesses, answers, catches, stakes and the Cipher Shard ledger). A "play" is one member taking part in one round of one game:

    {"game", "round", "day", "user_id", "guesses", "right", "won", "seconds"}

`guesses` is how many tries the member made (Decrypt and Disc Check count every guess, Recognizer Patrol is one pick,
Grid Trivia is the questions answered, Glitch Hunt has none), `right` how many were right (1 for a solve, the right
answers in Trivia), `won` whether the member took the round (first solver, first right pick, a perfect Trivia round, a
glitch caught), and `seconds` how long the solve or catch took from the round's start (None when unknown).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Optional

from . import trivia

# (key, label) in the order the page shows them.
GAMES = (("decrypt", "Decrypt the Grid"), ("diskcheck", "Disc Check"), ("recognizer", "Recognizer Patrol"),
         ("trivia", "Grid Trivia"), ("glitch", "Glitch Hunt"), ("heist", "Data Heist"))
LABELS = dict(GAMES)
# Games where a round is something to solve, so "solve rate" and "guesses per solve" mean something.
SOLVE_GAMES = ("decrypt", "diskcheck", "recognizer")

# Shard ledger reasons (see the cogs' change_shards calls), matched by prefix, first match wins.
EARNED = (("Decrypt the Grid", "Decrypt the Grid"), ("Disc Check", "Disc Check"),
          ("Recognizer Patrol", "Recognizer Patrol"), ("Grid Trivia", "Grid Trivia"), ("Glitch Hunt", "Glitch Hunt"),
          ("Data Heist payout", "Data Heist"), ("Energy Surge", "Energy Surge"), ("Cipher Streak", "Cipher Streak"),
          ("Firewall Breach", "Firewall Breach"))
SPENT = (("Data Heist stake", "Data Heist stakes"), ("Decrypt hint", "Decrypt hints"), ("rename", "Renames"),
         ("undo rename", "Rename undos"), ("mute", "Mutes"), ("shield", "Shields"), ("reward ", "Custom rewards"))
REFUNDS = ("rename refund", "undo refund", "mute refund", "Decrypt hint refund")


def ledger_source(reason: str, amount: int) -> Optional[tuple[str, str]]:
    """("earned" | "spent", label) for a shard ledger row, or None for gifts, admin changes, events and refunds
    (they move shards around but aren't earned from a game or spent in the shop)."""
    reason = reason or ""
    if reason in REFUNDS or reason.startswith(("gift ", "admin", "Event ")):
        return None
    if amount > 0:
        for prefix, label in EARNED:
            if reason.startswith(prefix):
                return "earned", label
        return None
    if amount < 0:
        for prefix, label in SPENT:
            if reason.startswith(prefix):
                return "spent", label
    return None


def shard_flows(rows: Iterable) -> tuple[dict[str, int], dict[str, int], dict[int, dict[str, int]]]:
    """(earned by source, spent by purpose, earned per member by source) from shard ledger rows
    (user_id, amount, reason). Refunds are netted off the spending they undo."""
    earned: dict[str, int] = defaultdict(int)
    spent: dict[str, int] = defaultdict(int)
    by_member: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    refunds = {"rename refund": "Renames", "undo refund": "Rename undos", "mute refund": "Mutes",
               "Decrypt hint refund": "Decrypt hints"}
    for r in rows:
        amount, reason = r["amount"], r["reason"] or ""
        if reason in refunds and amount > 0:
            spent[refunds[reason]] -= amount
            continue
        src = ledger_source(reason, amount)
        if src is None:
            continue
        kind, label = src
        if kind == "earned":
            earned[label] += amount
            by_member[r["user_id"]][label] += amount
        else:
            spent[label] += -amount
    return (dict(earned), {k: v for k, v in spent.items() if v > 0},
            {uid: dict(src) for uid, src in by_member.items()})


def seconds_between(start: Optional[str], end: Optional[str]) -> Optional[float]:
    """Seconds from one ISO time to another, or None if either is missing or they're out of order."""
    if not start or not end:
        return None
    try:
        s = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except (TypeError, ValueError):
        return None
    return s if s >= 0 else None


def play(game: str, rnd, day: str, user_id: int, guesses: Optional[int], right: int, won: bool,
         seconds: Optional[float] = None) -> dict:
    return {"game": game, "round": rnd, "day": day, "user_id": user_id, "guesses": guesses,
            "right": int(right or 0), "won": bool(won), "seconds": seconds}


def plays_from(raw: dict) -> list[dict]:
    """Plays from the database's raw rows (Database.game_rows)."""
    out = []
    for r in raw.get("decrypt", ()):
        out.append(play("decrypt", r["round_id"], r["day"], r["user_id"], r["guesses"], r["solved"], r["won"],
                        seconds_between(r["started_at"], r["solved_at"]) if r["solved"] else None))
    for r in raw.get("diskcheck", ()):
        solved = r["solved_at"] is not None
        out.append(play("diskcheck", r["round_id"], r["day"], r["user_id"], r["guesses"], solved, r["place"] == 1,
                        seconds_between(r["started_at"], r["solved_at"]) if solved else None))
    for r in raw.get("recognizer", ()):
        out.append(play("recognizer", r["round_id"], r["day"], r["user_id"], 1, r["correct"], r["first_id"] == r["user_id"],
                        seconds_between(r["started_at"], r["created_at"])))
    for r in raw.get("trivia", ()):
        perfect = bool(r["questions"]) and r["right"] >= r["questions"]
        out.append(play("trivia", r["round_id"], r["day"], r["user_id"], r["answered"], r["right"], perfect,
                        r["answer_seconds"]))
    for r in raw.get("glitch", ()):
        out.append(play("glitch", r["id"], r["day"], r["winner_id"], None, 1, True,
                        seconds_between(r["posted_at"], r["caught_at"])))
    for r in raw.get("heist", ()):
        out.append(play("heist", r["heist_id"], r["week"], r["user_id"], None, 1 if (r["payout"] or 0) > 0 else 0,
                        (r["payout"] or 0) > 0))
    return out


def guess_history(raw: dict, mine: dict, user_id: int, name: Callable[[int], str]) -> list[dict]:
    """One member's guesses round by round, newest round first. `raw` is Database.game_rows, `mine`
    Database.member_guess_rows and `name` gives a member's name (Recognizer picks are members). Each entry:

        {"game", "round", "day", "slot", "closed", "answer", "guesses", "count", "right", "won"}

    `guesses` are in the order made: {"text", "right"}, plus "question" and "key" (the right choice) in Trivia.
    `count` is how many guesses the game counted, more than len(guesses) when some were made before their text was
    kept, and None when unknown."""
    log: dict[tuple, list] = defaultdict(list)
    for r in mine["log"]:
        log[(r["game"], r["round_id"])].append({"text": r["guess"], "right": bool(r["correct"])})
    for r in mine["recognizer"]:
        log[("recognizer", r["round_id"])].append({"text": name(r["choice"]), "right": bool(r["correct"])})
    sets: dict[int, list] = {}
    for r in mine["trivia"]:
        if r["round_id"] not in sets:
            sets[r["round_id"]] = trivia.load(r["questions"])
        q, choice = sets[r["round_id"]][r["question"]], r["choice"]
        text = "no answer" if choice is None else "ran out of time" if choice < 0 else q.choices[choice]
        log[("trivia", r["round_id"])].append({"text": text, "right": bool(r["correct"]), "question": q.text,
                                               "key": q.choices[q.answer]})
    out = []
    for game in ("decrypt", "diskcheck", "recognizer", "trivia"):
        for r in raw[game]:
            if r["user_id"] != user_id:
                continue
            p = plays_from({game: [r]})[0]
            answer = {"decrypt": lambda: r["word"], "diskcheck": lambda: film_label(r["title"], r["year"]),
                      "recognizer": lambda: name(r["author_id"]), "trivia": lambda: ""}[game]()
            out.append({"game": game, "round": r["round_id"], "day": r["day"], "started_at": r["started_at"],
                        "slot": r["slot"] if game in ("decrypt", "diskcheck") else "", "closed": bool(r["closed"]),
                        "answer": answer, "guesses": log[(game, r["round_id"])], "count": p["guesses"],
                        "right": p["right"], "won": p["won"]})
    out.sort(key=lambda x: (x["day"], x["started_at"]), reverse=True)
    return out


def film_label(title: str, year: Optional[int]) -> str:
    return f"{title} ({year})" if year else title


def ratio(a: float, b: float) -> Optional[float]:
    return a / b if b else None


def summary(plays: list[dict]) -> dict:
    """Totals for a set of plays."""
    rounds = {(p["game"], p["round"]) for p in plays}
    solve = [p for p in plays if p["game"] in SOLVE_GAMES]
    solved = [p for p in solve if p["right"]]
    guesses = sum(p["guesses"] or 0 for p in plays)
    solve_guesses = [p["guesses"] for p in solved if p["guesses"]]
    counted = [p for p in plays if p["guesses"]]
    return {"plays": len(plays), "rounds": len(rounds), "players": len({p["user_id"] for p in plays}),
            "guesses": guesses, "right": sum(p["right"] for p in plays), "wins": sum(1 for p in plays if p["won"]),
            "solve_rate": ratio(len(solved), len(solve)),
            "guesses_per_solve": ratio(sum(solve_guesses), len(solve_guesses)),
            "accuracy": ratio(sum(min(p["right"], p["guesses"]) for p in counted), sum(p["guesses"] for p in counted))}


def by_game(plays: list[dict]) -> dict[str, dict]:
    groups: dict[str, list] = defaultdict(list)
    for p in plays:
        groups[p["game"]].append(p)
    return {g: summary(groups[g]) for g, _ in GAMES if groups.get(g)}


def by_member(plays: list[dict]) -> dict[int, dict]:
    groups: dict[int, list] = defaultdict(list)
    for p in plays:
        groups[p["user_id"]].append(p)
    return {uid: summary(ps) for uid, ps in groups.items()}


def per_day(plays: list[dict], days: list[date]) -> dict[str, list[int]]:
    """Plays per day for each game that has any, over `days` (weekly games count on their week's Monday)."""
    index = {d.isoformat(): i for i, d in enumerate(days)}
    out: dict[str, list[int]] = {}
    for p in plays:
        i = index.get(p["day"])
        if i is None:
            continue
        out.setdefault(p["game"], [0] * len(days))[i] += 1
    return {g: out[g] for g, _ in GAMES if g in out}


def streaks(days_by_member: dict[int, set[str]], today: date) -> dict[int, tuple[int, int]]:
    """(longest run, current run) of days in a row with a solve, per member. The current run still counts when
    the member hasn't solved yet today but did yesterday."""
    out = {}
    for uid, days in days_by_member.items():
        ds = sorted({date.fromisoformat(d) for d in days})
        best = run = 0
        prev = None
        for d in ds:
            run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
            best = max(best, run)
            prev = d
        current = run if prev is not None and (today - prev).days <= 1 else 0
        out[uid] = (best, current)
    return out


def solve_days(plays: list[dict], game: str = "decrypt") -> dict[int, set[str]]:
    out: dict[int, set[str]] = defaultdict(set)
    for p in plays:
        if p["game"] == game and p["right"]:
            out[p["user_id"]].add(p["day"])
    return dict(out)


def rounds_table(plays: list[dict]) -> list[dict]:
    """One row per round of the solve games: players, guesses, solvers, and how long the first solve took."""
    groups: dict[tuple, list] = defaultdict(list)
    for p in plays:
        if p["game"] in SOLVE_GAMES:
            groups[(p["game"], p["round"])].append(p)
    out = []
    for (game, rnd), ps in groups.items():
        times = [p["seconds"] for p in ps if p["right"] and p["seconds"] is not None]
        out.append({"game": game, "round": rnd, "day": ps[0]["day"], "players": len(ps),
                    "guesses": sum(p["guesses"] or 0 for p in ps), "solvers": sum(1 for p in ps if p["right"]),
                    "first_solve": min(times) if times else None})
    return out


def duration(seconds: Optional[float]) -> str:
    """A short "3 min" / "2 h 5 min" / "45 s" for a span, or "–"."""
    if seconds is None:
        return "–"
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"

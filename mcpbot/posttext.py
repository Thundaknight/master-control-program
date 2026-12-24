"""Editable text for each game's post.

Admins rewrite a game's post on its admin page. The text is one block, written like this:

    # 🧠 Grid Trivia                     <- the first line, if it starts with "# ", is the title
    It's Trivia Night in the Grid!        <- then the description
    ## How to play                        <- "## Name" starts a full-width section (an embed field)
    1. Answer {questions} questions.      <- {name} fills in a live value
    ### Reward                            <- "### Name" starts a small side-by-side box

Only the post as it is while the game is running uses this text; the solved, closed and result posts keep their
built-in wording, except Decrypt the Grid's round results post ("decrypt_results"), which has its own text.
A section whose text comes out empty (say {streak} with no streak running) is left out.
Pure logic: no Discord calls.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

TOKEN = re.compile(r"\{([a-z_]+)\}")

# Discord's embed limits.
TITLE_MAX, DESC_MAX, NAME_MAX, VALUE_MAX, FIELDS_MAX, TOTAL_MAX = 256, 4096, 256, 1024, 25, 6000
TEMPLATE_MAX = 5000      # what the admin page accepts for one game's text


@dataclass
class Post:
    title: Optional[str] = None
    description: Optional[str] = None
    fields: list[tuple[str, str, bool]] = field(default_factory=list)   # (name, value, side by side)


GAMES = ("decrypt", "decrypt_results", "glitch", "surge", "heist", "recognizer", "trivia", "diskcheck",
         "raid", "raid_fight")
NAMES = {"decrypt": "Decrypt the Grid", "decrypt_results": "Decrypt the Grid results", "glitch": "Glitch Hunt", "surge": "Energy Surge", "heist": "Data Heist",
         "recognizer": "Recognizer Patrol", "trivia": "Grid Trivia", "diskcheck": "Disc Check",
         "raid": "Firewall Breach sign-up", "raid_fight": "Firewall Breach fight"}


def setting_key(game: str) -> str:
    return f"post_{game}"


# Each game's built-in text. It reads exactly as the post did before the text could be edited.
DEFAULTS: dict[str, str] = {
    "decrypt": """# 🔐 Decrypt the Grid
An encrypted transmission was intercepted. Decrypt the key word before anyone else.
## Key
```{key}```
### Length
{letters} letters
### Reward
{reward} Cipher Shards{rank_bonus}
## How to play
1. Work out the hidden key word. You only know how many letters it has until the hints drop.
2. Press **Transmit guess** below and type your answer in the window that opens.
3. You can guess once every {cooldown} seconds. Only you see the reply, with how many letters are in the right place.
4. The first program to decrypt it wins Cipher Shards and Energy. Everyone who decrypts it after that gets {late_reward}.
5. Hints post in this channel after {hint_times}. Each one lowers the reward.
6. The round stays open until the next transmission {next_round}.
## Hints
{hints}
## Cipher Streak
{streak}""",
    "decrypt_results": """# 🏁 Decrypt the Grid: round results
The transmission from {started} has closed. The key was **{word}**.
## Fewest guesses
{top}
## First to decrypt
{first}""",
    "glitch": """# ⚠️ Glitch detected
{flavour}

The first program to press **Capture** wins **{reward}** Cipher Shards{rank_bonus}. It fades {fades}.""",
    "surge": """# ⚡ Energy Surge
Energy is surging through the Grid, we need to collect it. Reach **{goals}** between {dates}.
## Progress
{progress}
### Reward
**{reward}** Cipher Shards each{rank_bonus}
### Ends
{ends}
## Overcharge
{overcharge}
## How it works
1. Working together, we need to generate Energy to collect. Every one of your {counts} this week counts.
2. If the Grid hits {goal_word} by the end of {last_day}, everyone who earned at least **{min_energy}** Energy this week gets **{reward}** Cipher Shards{rank_bonus}.
3. Payouts land when the surge subsides.""",
    "heist": """# 🏦 Data Heist
A data vault has been located on the Grid. Pooling Cipher Shards we can attempt to overload the vault lock on {crack_day}.
### Vault
**{vault}** Cipher Shards
### Crew
{crew_count}
### Crack chance
{chance}
## Crack attempt
{crack_time} ({crack_in})
## How it works
1. Press **Add Ciphers** to add your own Cipher Shards to charge the overload, up to {max_stake} each this week.
2. The overload will go off at {crack_time} and it has a {base_chance}% chance, plus {per_member}% for every crew member, up to {max_chance}%. Bring friends.
3. If the overload works, the vault pays out {payout_pct}%, split by how much each member staked.
4. If it fails, {on_fail}.
## Crew
{crew_list}""",
    "recognizer": """# 🛰️ Recognizer Patrol
An old transmission was intercepted. Who sent it?

{quote}
### Sent
{sent}
## How to play
1. Pick who you think sent the message from the menu below. You get **one** guess.
2. Everyone who's right wins **{reward}** Cipher Shards, and the first right answer gets **{first_bonus}** more{rank_bonus}.
3. The answer is revealed {reveal}.
*The original author is welcome to guess but they are ineligible for Cipher Shards this time.*""",
    "trivia": """# 🧠 Grid Trivia
It's Trivia Night in the Grid! Can you answer the questions in time?
## How to play
1. Press **Start trivia** below.
2. Answer {questions} multiple-choice questions, one at a time. {timer}
3. Once you answer, you can't change it, and you only get one try per run.
4. Results post when trivia closes {closes}

**Rewards:** {reward} Cipher Shards for each right answer, and {perfect_bonus} more for a perfect score{rank_bonus}.""",
    "diskcheck": """# 💿 Disc Check
An identity disc surfaced on the Grid, holding a whole film squeezed into one stripe: every moment of it, left to right. Which film is it?
### Year
{year}
### Genre
{genres}
### Closes
{closes}
## How to play
1. Press **Scan disc** and type the film's title. The year isn't needed.
2. Guess as often as you like, once every {cooldown} seconds. Every guess counts, and only you see the replies.
3. Each guess scores 1 until the hints arrive, then {multipliers}. Waiting for the hints costs you!
4. When the scan ends, the lowest score wins: {first} Cipher Shards for 1st, {second} for 2nd, {third} for 3rd and {rest} for everyone else who got it{rank_bonus}, plus Energy.
5. Hints post here after {hint_times}. Winners are revealed in {results}.
## Hints
{hints}""",
    "raid": """# 🧱 Firewall Breach
**{boss}** has sealed off a sector of the Grid. Pick a role and bring it down together.
## Pick one role
🛰️ **Scanner:** press **Scan** on a question and solve a cipher to narrow it to two answers.
⚔️ **Breaker:** answer the question. Every right answer damages the Firewall.
🔋 **Patcher:** press **Charge** and rally people to type a secret phrase. A charged Capacitor brings questions faster.

You keep your role for the whole raid.
## Teams
{teams}
### Fight starts
{starts}
### Time to win
{length}
## Rewards for a win
{rewards}{rank_bonus}""",
    "raid_fight": """# 🧱 {boss}
{state}
## Firewall
`{hp_bar}` **{hp}** of {max_hp} HP ({hp_pct}%)
## Team Capacitor
`{capacitor_bar}` **{capacitor}%**, a question every {interval}
### Next question
{next}
### Waiting in the queue
{queue}
### Raid ends
{ends}
## Teams
{teams}""",
}

RANK_BONUS_HELP = "\"times your rank multiplier (x1 to x5)\" with your lowest and highest bonus, empty when this game doesn't have the rank bonus"

# What each game's {name}s are, in the order the admin page lists them. Times are Discord timestamps, so each
# member sees their own time zone.
VARIABLES: dict[str, tuple[tuple[str, str], ...]] = {
    "decrypt": (
        ("key", "the word as blanks, with any letters the hints have shown"),
        ("letters", "how many letters the word has"),
        ("reward", "the base Cipher Shard reward right now (it drops as hints post)"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("max_multiplier", "the biggest rank multiplier (1 when the rank bonus is off)"),
        ("late_reward", "the reward for decrypting it after someone else won, like \"1 Cipher Shard\""),
        ("cooldown", "seconds between a member's guesses"),
        ("hint_times", "when the hints post, like \"2, 4, 6 and 10 hours\" (follows the round's length)"),
        ("hint_hours", "the same in hours without the word, like 2, 4, 6 and 10"),
        ("hints", "how many hints are out and when the next one posts"),
        ("next_round", "when the next round starts (relative time)"),
        ("streak", "the Cipher Streak line, empty when the streak is off"),
    ),
    "decrypt_results": (
        ("top", "the five who decrypted it in the fewest guesses, each with their guesses and the hints they had out"),
        ("first", "the first solver's line, empty when they're already in the top five"),
        ("word", "the key word (the round is over, so it's no secret now)"),
        ("started", "when the round started"),
        ("solvers", "how many decrypted it"),
        ("players", "how many guessed at all"),
    ),
    "glitch": (
        ("flavour", "a random line about the glitch"),
        ("reward", "the Cipher Shards this glitch pays"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("fades", "when it fades (relative time)"),
        ("minutes", "how many minutes a glitch stays up"),
    ),
    "surge": (
        ("goals", "the goal, like 500 messages"),
        ("dates", "the surge's days, like Dec 14 to 20"),
        ("progress", "the progress bars"),
        ("reward", "Cipher Shards each member gets"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("min_energy", "Energy a member needs that week to be paid"),
        ("ends", "when the surge ends (relative time)"),
        ("last_day", "the surge's last day, like Sunday"),
        ("counts", "what counts, like messages that earn Energy"),
        ("goal_word", "\"the goal\", or \"both goals\" for a two-goal surge"),
        ("overcharge", "the overcharge ladder, level and next step, empty when overcharge is off"),
    ),
    "heist": (
        ("vault", "Cipher Shards in the vault"),
        ("crew_count", "how many members have staked"),
        ("crew_list", "who has staked and how much"),
        ("chance", "the crack chance now"),
        ("crack_day", "the day of the crack, like Friday"),
        ("crack_time", "the crack's date and time"),
        ("crack_in", "the crack time, relative (in 2 days)"),
        ("max_stake", "the most a member can stake"),
        ("base_chance", "the base chance, in %"),
        ("per_member", "extra chance per crew member, in %"),
        ("max_chance", "the highest chance, in %"),
        ("payout_pct", "what a crack pays out, in % of the vault"),
        ("on_fail", "what happens on a failed crack"),
        ("seed", "the Cipher Shards the vault starts with"),
    ),
    "recognizer": (
        ("quote", "the old message, as a quote"),
        ("sent", "the month and year it was sent, like October 2026"),
        ("reward", "Cipher Shards for a right guess"),
        ("first_bonus", "extra Cipher Shards for the first right guess"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("reveal", "when the answer is revealed (relative time)"),
        ("hours", "how many hours the quiz stays open"),
    ),
    "trivia": (
        ("questions", "how many questions"),
        ("seconds", "seconds for each question"),
        ("timer", "the timer sentence (or \"There's no timer\" when it's off)"),
        ("reward", "Cipher Shards for each right answer"),
        ("perfect_bonus", "extra Cipher Shards for a perfect score"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("closes", "when trivia closes and results post (relative time)"),
    ),
    "diskcheck": (
        ("year", "the film's release year"),
        ("genres", "the film's genres (up to three)"),
        ("closes", "when the round closes and results post (relative time)"),
        ("hours", "how many hours the round stays open"),
        ("library", "how many films are in the barcode library"),
        ("cooldown", "seconds between a member's guesses"),
        ("first", "Cipher Shards for 1st place, before the rank multiplier"),
        ("second", "Cipher Shards for 2nd place"),
        ("third", "Cipher Shards for 3rd place"),
        ("rest", "Cipher Shards for everyone else who got it"),
        ("rank_bonus", RANK_BONUS_HELP),
        ("hint_times", "when the hints post, like \"2, 4, 6 and 10 hours\" (follows the round's length)"),
        ("multipliers", "what one guess counts as after each hint, like \"2 after hint 1, 3 after hint 2, ...\""),
        ("hints", "the hints posted so far, and when the next one posts"),
        ("results", "where the results post, like #announcements"),
    ),
    "raid": (
        ("boss", "the Firewall's name"),
        ("teams", "how many players each role has"),
        ("players", "how many have joined"),
        ("min_players", "the fewest players a raid needs"),
        ("starts", "when the fight starts (relative time)"),
        ("start_time", "the fight's start date and time"),
        ("length", "how long the fight lasts, like 48 hours"),
        ("rewards", "what a win pays, empty when payouts are off"),
        ("rank_bonus", RANK_BONUS_HELP),
    ),
    "raid_fight": (
        ("boss", "the Firewall's name"),
        ("state", "what to do now, or the breakout warning"),
        ("hp", "HP left"),
        ("max_hp", "full HP"),
        ("hp_pct", "HP left, in %"),
        ("hp_bar", "HP left as a bar"),
        ("capacitor", "the Capacitor's charge, in %"),
        ("capacitor_bar", "the charge as a bar"),
        ("interval", "how often questions arrive now, like 5 minutes"),
        ("next", "when the next question arrives (relative time)"),
        ("queue", "how many questions wait behind the open one"),
        ("ends", "when the raid ends (relative time)"),
        ("teams", "how many players each role has"),
    ),
}


def template_for(game: str, saved: Optional[str]) -> str:
    """The saved text, or the built-in one when nothing is saved."""
    return saved if saved and saved.strip() else DEFAULTS[game]


def fill(text: str, values: dict[str, object]) -> str:
    """Put the values in. A {name} with no value is left as typed, so a typo shows instead of vanishing."""
    return TOKEN.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def unknown(game: str, text: str) -> list[str]:
    """The {name}s in `text` that this game doesn't have."""
    known = {name for name, _ in VARIABLES[game]}
    seen: list[str] = []
    for name in TOKEN.findall(text):
        if name not in known and name not in seen:
            seen.append(name)
    return seen


def parse(text: str) -> Post:
    """Split the text into a title, a description and sections. Values are not filled in yet."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    post = Post()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].startswith("# "):
        post.title = lines.pop(0)[2:].strip()
    desc: list[str] = []
    current: Optional[list] = None       # [name, lines, inline]
    for line in lines:
        head = re.match(r"^(#{2,3}) (.*)$", line)
        if head:
            if current is not None:
                post.fields.append((current[0], "\n".join(current[1]), current[2]))
            current = [head.group(2).strip(), [], len(head.group(1)) == 3]
        elif current is not None:
            current[1].append(line)
        else:
            desc.append(line)
    if current is not None:
        post.fields.append((current[0], "\n".join(current[1]), current[2]))
    post.description = "\n".join(desc)
    return post


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def render(game: str, saved: Optional[str], values: dict[str, object]) -> Post:
    """The post, filled in and cut to Discord's limits. Empty sections are dropped."""
    raw = parse(template_for(game, saved))
    post = Post(title=_cut(fill(raw.title, values).strip(), TITLE_MAX) if raw.title else None)
    desc = fill(raw.description or "", values).strip("\n")
    post.description = _cut(desc, DESC_MAX) if desc.strip() else None
    for name, value, inline in raw.fields:
        name = fill(name, values).strip()
        value = fill(value, values).strip("\n")
        if not value.strip():
            continue
        if len(post.fields) == FIELDS_MAX:
            break
        post.fields.append((_cut(name or "​", NAME_MAX), _cut(value, VALUE_MAX), inline))
    return post


def problems(game: str, text: str) -> list[str]:
    """Why the admin page won't save this text, if anything. (Values are checked against Discord's limits when the
    post is made, so a long quote can't stop a post.)"""
    out = []
    if len(text) > TEMPLATE_MAX:
        out.append(f"The text is {len(text):,} characters; the most is {TEMPLATE_MAX:,}.")
    bad = unknown(game, text)
    if bad:
        out.append("Unknown " + ("value" if len(bad) == 1 else "values") + ": "
                   + ", ".join("{" + b + "}" for b in bad) + ". Pick from the list.")
    post = parse(text)
    if not (post.title or (post.description or "").strip() or post.fields):
        out.append("The text is empty. Use Reset to go back to the built-in text.")
    if len(post.fields) > FIELDS_MAX:
        out.append(f"A post can have at most {FIELDS_MAX} sections.")
    return out


# ---- event planner posts ---------------------------------------------------------------------
# Each event can rewrite its own posts on its page; the text is kept per event (event_posts), not in settings.
EVENT_KINDS = ("ev_signup", "ev_suggest", "ev_poll", "ev_winner", "ev_reminder", "ev_final", "ev_cancel")
EVENT_KIND_NAMES = {"ev_signup": "Signup post", "ev_suggest": "Suggestions", "ev_poll": "Poll",
                    "ev_winner": "Poll winner", "ev_reminder": "Reminder", "ev_final": "Final reminder",
                    "ev_cancel": "Cancelled"}

DEFAULTS.update({
    "ev_signup": """# 🎮 {name}: sign up
{description}
Press **Sign up** so you get the final reminder. Clicking Interested on the Discord event signs you up too.
### When
{time}
{countdown}
### Where
{voice}
## Signed up ({count})
{signups}""",
    "ev_suggest": """# 🕹️ What should we play at {name}?
Press **Suggest a game** to add one. Suggestions close {closes}, then a poll opens.
### Suggested so far
{suggestions}
### Remembered games
{remembered}""",
    "ev_poll": """# What are we playing at {name}?""",
    "ev_winner": """# 🏆 The Grid has chosen: {game}
{name} starts {countdown}, at {time}. {votes}""",
    "ev_reminder": """# ⏰ {name} is coming up
Starts {countdown}, at {time}.
{game_line}
### Where
{voice}
### Signed up
{count}""",
    "ev_final": """# 🚀 {name} starts soon
Starts {countdown}. Hop into **{voice}**.
Running late? Press a delay button. If nobody who signed up is in by {window_end}, it's cancelled.""",
    "ev_cancel": """# {name} is cancelled
Nobody who signed up was in {voice} by {window_end}. {next_line}""",
})

_EVENT_COMMON = (
    ("name", "the event's name"),
    ("description", "the event's description"),
    ("time", "the start date and time, in each reader's own time zone"),
    ("countdown", "the start, relative (in 3 hours)"),
    ("voice", "the voice channel"),
    ("count", "how many have signed up"),
)
VARIABLES.update({
    "ev_signup": _EVENT_COMMON + (("signups", "the names of those signed up"),),
    "ev_suggest": _EVENT_COMMON + (("closes", "when suggestions close (relative time)"),
                                   ("suggestions", "the games suggested so far, with counts"),
                                   ("remembered", "games played often enough to be remembered; up to half the poll comes from these")),
    "ev_poll": _EVENT_COMMON + (("day", "the day of the event, like Friday"),),
    "ev_winner": _EVENT_COMMON + (("game", "the winning game"), ("votes", "the vote count sentence")),
    "ev_reminder": _EVENT_COMMON + (("game", "the poll winner, if there was a poll"),
                                    ("game_line", "\"We're playing X (won the poll).\" or nothing")),
    "ev_final": _EVENT_COMMON + (("window_end", "the last time someone can join before it's cancelled"),),
    "ev_cancel": _EVENT_COMMON + (("window_end", "the end of the start window"),
                                  ("next_line", "\"Next one: (date)\" for a repeating event, or nothing")),
})

"""The Data Heist story: how the crew's attempt on the vault went, told under the result. No Discord calls.

MCP rolls first and then asks Gemini for a story that ends the way the roll did, in which every crew member does
something. When Gemini is off, can't answer or its answer isn't usable, a story is put together from the built-in
lines below.

Gemini never sees who is in the crew. Players are {p1}, {p2} and so on, in a random order, and MCP swaps in the
mentions afterwards. The shards, chance and roll stay out of the story, so it can't get them wrong: the result post
gives those itself. A player Gemini forgets gets a built-in line, so nobody is left out.
"""
from __future__ import annotations

import json
import random
import re
from typing import Optional, Sequence

from . import trivia
from .namefilter import TermLists, blocked_term

LABEL = "Data Heist"
MAX_CAST = 20                # players with a part of their own; a bigger crew's others are named together
EXTRAS_SHOWN = 5
EDGE_MAX = 320               # the opening and the ending, before mentions are filled in
MOMENT_MAX = 240
MOMENTS_TOTAL = 2400         # shared by the cast, so a big crew gets shorter parts
STORY_MAX = 3700             # with mentions filled in: leaves room in Discord's 4096 for the result line
PER_PARAGRAPH = 3
MAX_TOKENS = 2048

_PLAYER = re.compile(r"\{p(\d+)\}")

# A random one goes in each prompt, so the weekly stories don't all start from the same scene.
SCENES = (
    "the vault is at the top of a tower in the middle of a neon storm",
    "the vault is on a solar sailer that never stops moving",
    "the vault is under the disc arena, during a championship match",
    "the vault is in a frozen, forgotten sector where old programs still patrol",
    "the crew has to pose as a cleaning crew for the circuits",
    "the vault is guarded by a very polite but very suspicious security program",
    "the crew's getaway light cycles are borrowed and barely work",
    "the plan falls apart in the first minute and everyone improvises",
    "the vault door only opens while a loud party next door covers the noise",
    "the whole Grid is about to reboot, so the crew is racing the clock",
)

OPENINGS = (
    "The Grid went quiet, the vault hummed, and the crew slipped in through a maintenance port nobody had patched.",
    "Neon rain was falling when the crew rolled up to the vault on borrowed light cycles with their lights off.",
    "The plan was drawn on a napkin and the vault was older than the Grid itself. The crew went in anyway.",
    "Somewhere below the disc arena, a vault door glowed. The crew had one shot before the next patrol.",
)
DEEDS = (
    "{who} looped the security feed and waved at the cameras anyway.",
    "{who} distracted a Recognizer by asking it for directions.",
    "{who} held the overload cable steady while sparks flew everywhere.",
    "{who} slid under a closing gate with no room to spare.",
    "{who} talked a guard program into taking an early lunch.",
    "{who} cracked the outer lock with a perfectly thrown disc.",
    "{who} carried all the heavy gear and only complained twice.",
    "{who} mapped the laser grid and danced straight through it.",
    "{who} kept the light cycles running for the getaway.",
    "{who} rewired the alarm to play elevator music.",
    "{who} found the back door by leaning on it.",
    "{who} called out every patrol from the rooftop.",
    "{who} guessed the second passcode on the very first try.",
    "{who} dropped a smoke program at exactly the right moment.",
    "{who} poured every last drop of charge into the overload.",
    "{who} swapped the vault's warning sign for one that said free samples.",
    "{who} hid the whole crew inside an empty data crate.",
    "{who} outran a tracer through the lower circuits.",
    "{who} whispered the countdown and somehow made it dramatic.",
    "{who} pulled the final lever with both eyes closed.",
)
ENDINGS = {
    True: (
        "The overload hit, the door blew open, and light poured out. The crew rode off with the Ciphers before the "
        "first siren.",
        "One long hum, one loud click, and the vault swung open. The crew filled their packs and vanished into the "
        "neon.",
        "The vault held for a breath and then gave in. By the time the Recognizers arrived, there was only an empty "
        "room and a smiley face on the wall.",
    ),
    False: (
        "Then the overload fizzled, every light turned red, and the alarm tripped. The crew got out, but the Ciphers "
        "didn't.",
        "The door shook, sparked and stayed shut. With sirens closing in, the crew ran for the light cycles with "
        "empty hands.",
        "It almost worked. The vault swallowed the whole charge, locked itself tighter and called the Recognizers. "
        "The crew scattered into the dark.",
    ),
}


def moment_max(cast: int) -> int:
    return min(MOMENT_MAX, MOMENTS_TOTAL // max(cast, 1))


def prompt_for(cast: int, success: bool, scene: str) -> str:
    """The Gemini prompt for one heist. Only the crew's size and the outcome go in, never who they are."""
    players = ", ".join(f"{{p{n}}}" for n in range(1, cast + 1))
    outcome = (
        'The heist is a SUCCESS: the overload works, the vault opens and the crew gets away with the Ciphers.'
        if success else
        'The heist is a FAILURE: the overload does not work, the vault stays shut, the alarm trips and the crew '
        'escapes with nothing. Nobody is caught or hurt.')
    return "\n".join((
        "You are the Master Control Program, the playful AI that runs the Grid on a Discord gaming server with a Tron "
        "theme (programs, light cycles, discs, Recognizers, circuits, neon).",
        "Tell the story of this week's Data Heist: a crew charged up an overload to blow open a vault full of Ciphers. "
        f"Setting: {scene}.",
        outcome,
        f"The crew is: {players}. Write those placeholders exactly as they are wherever a player is named. Every one "
        "of them must do at least one specific, different, fun thing during the heist. Never use he or she for a "
        "player, and don't invent names for them.",
        "Write it as one story that flows from part to part and builds up to the outcome, exciting and funny, with "
        "short plain sentences. Don't give the outcome away before the ending. Family friendly. No digits, "
        "amounts of Ciphers, odds, links, @, hashtags, emoji or markdown.",
        f"opening: one or two sentences that set the scene, under {EDGE_MAX - 60} characters. moments: one part for "
        f"each player, in story order, each under {moment_max(cast) - 20} characters and with that player's "
        f"placeholder in it. ending: one or two sentences with the outcome, under {EDGE_MAX - 60} characters.",
        'Reply with JSON only: {"outcome": "success" or "failure", "opening": "...", "moments": ["...", "..."], '
        '"ending": "..."}',
    ))


def _part(value, cast: int, limit: int, lists: Optional[TermLists]) -> str:
    """One part of Gemini's story, or "" when it isn't safe to post."""
    text = trivia._clean(value) if isinstance(value, str) else ""
    bare = _PLAYER.sub(" ", text)
    if not text or len(text) > limit or not trivia._safe(text) or re.search(r"[\d{}#]", bare):
        return ""
    if any(not 1 <= int(n) <= cast for n in _PLAYER.findall(text)):
        return ""
    # Word by word: the name filter reads a whole sentence with its spaces squeezed out, which finds bad words that
    # aren't there.
    if any(blocked_term(word, lists) for word in set(re.findall(r"[^\W_]+", bare.casefold()))):
        return ""
    return text


def _paragraphs(opening: str, moments: Sequence[str], ending: str) -> str:
    middle = [" ".join(moments[i:i + PER_PARAGRAPH]) for i in range(0, len(moments), PER_PARAGRAPH)]
    return "\n\n".join([opening, *middle, ending])


def parse_reply(text: Optional[str], cast: int, success: bool, lists: Optional[TermLists] = None,
                rng: Optional[random.Random] = None) -> Optional[str]:
    """Gemini's story with its {p1} placeholders still in, or None if it isn't usable: no opening or ending, the
    wrong outcome, or parts for less than half the crew. Players it left out get a built-in line."""
    try:
        data = json.loads((text or "").strip().strip("`").removeprefix("json"))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("outcome") != ("success" if success else "failure"):
        return None
    opening = _part(data.get("opening"), cast, EDGE_MAX, lists)
    ending = _part(data.get("ending"), cast, EDGE_MAX, lists)
    raw = data.get("moments")
    parts = [_part(m, cast, moment_max(cast), lists) for m in (raw if isinstance(raw, list) else [])[:cast * 2]]
    moments = [m for m in parts if m]
    named = {int(n) for m in moments for n in _PLAYER.findall(m)}
    if not opening or not ending or len(named) * 2 < cast:
        return None
    missing = [n for n in range(1, cast + 1) if n not in named]
    return _paragraphs(opening, moments + _deeds(missing, rng or random.Random()), ending)


def _deeds(players: Sequence[int], rng: random.Random) -> list[str]:
    return [deed.replace("{who}", f"{{p{n}}}") for n, deed in zip(players, rng.sample(DEEDS, len(players)))]


def builtin(cast: int, success: bool, rng: Optional[random.Random] = None) -> str:
    rng = rng or random.Random()
    return _paragraphs(rng.choice(OPENINGS), _deeds(range(1, cast + 1), rng), rng.choice(ENDINGS[success]))


def casting(user_ids: Sequence[int], rng: Optional[random.Random] = None) -> tuple[list[int], list[int]]:
    """(players with a part, the rest), shuffled so the biggest stake doesn't always get the first part."""
    order = list(user_ids)
    (rng or random.Random()).shuffle(order)
    return order[:MAX_CAST], order[MAX_CAST:]


def render(template: str, cast: Sequence[int], extras: Sequence[int] = ()) -> Optional[str]:
    """The story with mentions filled in, or None when that makes it too long to post."""
    story = _PLAYER.sub(lambda m: f"<@{cast[int(m.group(1)) - 1]}>", template)
    if extras:
        names = [f"<@{uid}>" for uid in extras[:EXTRAS_SHOWN]]
        if len(extras) > EXTRAS_SHOWN:
            names.append(f"{len(extras) - EXTRAS_SHOWN} more")
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        story += f"\n\nKeeping lookout all night: {who}."
    return story if len(story) <= STORY_MAX else None

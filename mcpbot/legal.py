"""The public Terms of Service (/terms) and Privacy Policy (/privacy). No Discord calls.

Both describe what the code does, so a change to what is stored, how long it's kept or who it's sent to has to
change PRIVACY too. They stay generic: no server, domain, person or hosting details.
"""
from __future__ import annotations

import html
import os
import re

from . import auditlog, forget

UPDATED = "December 29, 2026"        # change it whenever the wording below changes
BOT = "Master Control Program"
DEFAULT_CONTACT = "Message an administrator of the Discord server where you use the bot, who can pass it on to us."
EMAIL = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+")

CSS = """
.legal{max-width:760px} .legal h2{margin:36px 0 10px} .legal p,.legal ul{margin:0 0 14px} .legal ul{padding-left:22px}
.legal li{margin:0 0 8px} .legal .updated{color:var(--muted);margin-bottom:28px}
.legalfoot{display:flex;flex-wrap:wrap;gap:4px 24px;margin-top:56px;padding-top:16px;border-top:1px solid var(--rule);font-size:15px}
.legalfoot a{display:inline-flex;align-items:center;min-height:44px}
"""


def contact_html() -> str:
    """LEGAL_CONTACT as a sentence: a web link, an email address or plain text. Empty: the server's admins."""
    raw = os.environ.get("LEGAL_CONTACT", "").strip()
    text = html.escape(raw)
    if not raw:
        return DEFAULT_CONTACT
    if re.fullmatch(r"https?://\S+", raw):
        return f'Contact us at <a href="{text}">{text}</a>.'
    if EMAIL.fullmatch(raw):
        return f'Email <a href="mailto:{text}">{text}</a>.'
    return text


def footer() -> str:
    return (f'<style>{CSS}</style><footer class="legalfoot"><a href="/terms">Terms of Service</a>'
            '<a href="/privacy">Privacy Policy</a></footer>')


TERMS = """
<p>These terms cover your use of {bot} ("the bot"), a Discord bot, and its admin web page. "We" means the people who
operate the bot.</p>

<h2>Acceptance</h2>
<p>By using the bot, adding it to a server, or logging in to its web page, you accept these terms and the
<a href="/privacy">Privacy Policy</a>. If you don't agree, don't use the bot. You must also follow
<a href="https://discord.com/terms">Discord's Terms of Service</a>, including its minimum age.</p>

<h2>Description</h2>
<p>The bot adds activity ranks, games and community tools to a Discord server. Server administrators choose which
features are on. They include:</p>
<ul>
<li><b>Ranks:</b> members earn Energy for messages, media, voice time, streaming and games, and get or lose rank roles.</li>
<li><b>Games:</b> word, trivia, movie, quote and team games that pay Cipher Shards.</li>
<li><b>Rewards:</b> spending Cipher Shards on things such as renaming or muting another member, a shield, hints, gifts
and custom rewards set by administrators.</li>
<li><b>Community tools:</b> welcome messages, a daily activity report, server statistics, and events with signups,
reminders and polls.</li>
<li><b>Admin web page:</b> settings, statistics, member management and an audit log for server administrators.</li>
</ul>
<p>Energy, ranks and Cipher Shards are part of the game. They have no cash value and can't be exchanged for money.
Administrators can adjust or reset them. Some text is written by AI and can be wrong.</p>

<h2>Acceptable use</h2>
<p>You agree not to:</p>
<ul>
<li>abuse, exploit or disrupt the bot, including using bugs, automation or extra accounts to gain Energy or Cipher Shards;</li>
<li>use names, answers, uploads or any other feature to harass people or share hateful, sexual or illegal content;</li>
<li>try to get into the admin page, other people's data or the bot's systems without permission;</li>
<li>use the bot to break the law, Discord's rules or the rules of the server you're in.</li>
</ul>

<h2>Availability</h2>
<p>The bot is provided "as is" and "as available". We don't guarantee that it will always be online, free of errors, or
keep every feature, score or balance. Features can change or stop at any time.</p>

<h2>Termination</h2>
<p>We can restrict or end anyone's access to the bot, or remove it from a server, at any time, including when these
terms are broken. Server administrators can remove the bot from their server at any time, and you can stop using it
at any time.</p>

<h2>Liability</h2>
<p>As far as the law allows, we aren't liable for indirect or consequential losses, or for lost data, Energy, Cipher
Shards, ranks or access, that come from using the bot or not being able to use it. We aren't responsible for what
members or administrators do with the bot, or for Discord and other outside services. Nothing in these terms limits
rights or liability that the law doesn't allow to be limited.</p>

<h2>Changes</h2>
<p>We may update these terms from time to time. The date at the top shows the latest version. If you keep using the bot
after a change, you accept the updated terms.</p>

<h2>Contact</h2>
<p>Questions about the bot or these terms: {contact}</p>
"""

PRIVACY = """
<p>This policy explains what {bot} ("the bot") and its admin web page access, store and share. "We" means the people who
operate the bot. Which of these apply in a server depends on the features its administrators turn on.</p>

<h2>What Discord information the bot accesses</h2>
<ul>
<li><b>Server information:</b> the server's name, channels, roles and members, including names, nicknames, roles and
join events.</li>
<li><b>Messages in channels the bot can see:</b> who posted, where and when, the text, attachments and reactions. The text is
read to count messages, media, links and emoji and to run games.</li>
<li><b>Older messages:</b> message history is read to make the daily report, to check whether a member has posted enough
for an early rank, and to pick quotes for the "who said it?" game.</li>
<li><b>Voice activity:</b> who is in which voice channel, whether they are muted, and whether they are streaming.</li>
<li><b>What you do with the bot:</b> commands, button presses, form answers, event signups and poll votes.</li>
<li><b>Web page logins:</b> your Discord user ID and name. The login doesn't ask Discord for your email address, messages
or server list, and the bot never sees your password.</li>
</ul>

<h2>What is stored</h2>
<ul>
<li><b>IDs:</b> Discord user IDs, server IDs, and the IDs of channels, roles and some messages.</li>
<li><b>Names:</b> there is no general list of usernames. Names are stored in some records: nicknames bought or tried through
the rename reward, the nickname to restore afterwards, and names in the audit log, such as the name on a web page
login.</li>
<li><b>Activity counts:</b> messages, media, emoji, reactions, voice minutes and streaming minutes by member, channel and
day or hour.</li>
<li><b>Progress and games:</b> Energy, rank and rank history, Cipher Shard balance and history, game results and answers,
purchases, gifts, mutes, shields and opt-outs.</li>
<li><b>Events:</b> signups and the games members suggest.</li>
<li><b>Audit log:</b> changes made through the bot or its web page, web page logins, and who made them.</li>
<li><b>Server settings</b> chosen by administrators.</li>
</ul>

<h2>Messages and message content</h2>
<p>The bot doesn't store the text of your ordinary messages. It reads them as described above and keeps only counts, the
emoji used, and message IDs.</p>
<p>Some exceptions and details:</p>
<ul>
<li>The "who said it?" game can repost an older message from a channel members can see. The bot stores that message's ID and
author, and the quote itself is posted in Discord. Use <code>/recognizer optout</code> to keep your messages out of it.</li>
<li>Text you type into the bot's own forms can be stored, such as a new nickname, a game suggestion, or a note or
answer sent with a reward request. Files uploaded with a reward request are posted in a Discord channel for
administrators, and the bot stores only their names.</li>
<li>Guesses in the word and film games are saved with who made them, so administrators can see each member's guesses on
the web page. Words are also saved with whether they are real words, in a separate list that doesn't say who guessed
them.</li>
</ul>

<h2>Voice channels</h2>
<p>The bot stores which voice channel a member was in, when they joined and left, and when they started a stream if
that is counted in the daily report. It also stores total voice and streaming minutes. It never listens to, records or
stores audio or video.</p>

<h2>How long information is kept</h2>
<ul>
<li><b>Voice join and leave times, and stream starts:</b> deleted once they are more than 30 days old, when the daily
report is sent. If no daily report is being sent, they are kept until it is or until they are deleted on request.</li>
<li><b>Audit log:</b> {short} days for general changes and {long} days for security, rank and Energy changes.</li>
<li><b>AI usage counts</b> (no member information): {ai} days.</li>
<li><b>Everything else</b>, including activity counts, ranks, balances, game history and rename records: kept while the bot
is in the server, until deleted on request.</li>
<li><b>When the bot is removed from a server:</b> everything stored for that server is deleted {left} days later, unless the
bot is added back before then.</li>
</ul>
<p>Posts the bot makes in Discord, including copies of audit entries, stay there until someone deletes them. Technical logs
and backups can hold some of the same information until they are replaced.</p>

<h2>Who information is shared with</h2>
<p>We don't sell your information or use it for advertising. It is shared only with:</p>
<ul>
<li><b>Members and administrators of your server:</b> ranks, game results and similar posts appear in Discord, and
administrators can see member statistics, game guesses, balances and the audit log on the web page.</li>
<li><b>Discord</b>, which the bot runs on. See <a href="https://discord.com/privacy">Discord's Privacy Policy</a>.</li>
<li><b>Google Gemini</b>, if AI features are on, to write text and check words. It gets things such as activity totals, game
results, and server, channel and rank names. It also gets the single words guessed in the word game and, if the
AI name check is on, nicknames proposed for the rename reward, without saying who sent them. It isn't sent usernames, user IDs
or your messages. See <a href="https://policies.google.com/privacy">Google's Privacy Policy</a>.</li>
<li><b>Google Fonts</b>, when you open this web site. Your browser loads fonts from Google, which receives your IP address.</li>
<li><b>Authorities</b>, if the law requires it.</li>
</ul>

<h2>Cookies</h2>
<p>The web page uses one cookie to keep you logged in for up to 7 days, holding your Discord user ID and name, and one that
lasts 10 minutes while you log in. Your browser also remembers which admin notifications you've seen. There are no
advertising or tracking cookies.</p>

<h2>Asking for your data to be deleted</h2>
<p>You can ask for a copy of the information stored about you, or ask for it to be deleted. {contact} Include
your Discord user ID and the server's name so the right records can be found. We may ask you to show that the account is
yours.</p>
<p>A server's administrators can delete everything the bot stores about you in that server. This resets your Energy,
rank, Cipher Shards and game history, and can't be undone. Where other members' records mention you, such as a gift
you sent them or a game you won, the mention is removed and their record is kept. If something you're part of is still
running, such as a game round or a rename, it is done once that ends. If you stay in the server, you go back to the first
rank and new activity is recorded again.</p>
<p>Two things are kept: audit log entries, which are the security record and are deleted on the schedule above, and
your <code>/recognizer optout</code> choice, so your messages stay out of the "who said it?" game. We may also keep what is needed by law.
Messages in Discord are deleted through Discord.</p>

<h2>Changes</h2>
<p>We may update this policy when the bot or the rules change. The date at the top shows the latest version.</p>
"""


def _document(title: str, text: str, **values) -> str:
    body = text.format(bot=BOT, contact=contact_html(), **values)
    return f'<article class="legal"><h1>{title}</h1><p class="updated">Last updated {UPDATED}</p>{body}</article>{footer()}'


def terms() -> str:
    return _document("Terms of Service", TERMS)


def privacy() -> str:
    days = [kept for _, kept, _ in auditlog.TAGS.values()]
    return _document("Privacy Policy", PRIVACY, short=min(days), long=max(days), ai=auditlog.AI_USAGE_DAYS,
                     left=forget.LEFT_DAYS)

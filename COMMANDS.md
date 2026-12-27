# Master Control Program commands

_Last updated: 2026-12-24_

Admin commands need Discord **Administrator** or the role set with `/mcp config adminrole`. Every
admin change is written to the audit log (and the audit channel, when one is set). Replies are private.

Any command below can be switched off on the admin web page (Settings, Commands, with Everyone and Admin sub
tabs). A command that is off disappears from Discord's / menu on that server.

## Everyone

| Command | What it does |
| --- | --- |
| `/status [member]` | Shows rank, Energy (lifetime and last 7 days), weekly upkeep and the next rank's requirements. |
| `/ciphers` | How many Cipher Shards you have (only you see the reply). |
| `/rename <member> <name>` | Spend Cipher Shards (default 25) to give another member a nickname for 7 days, or until someone else renames them. One rename per day. The name must pass the SFW filter. If an admin limited renames to some ranks (Rewards > Rename, Who can buy), only those ranks can use it. |
| `/unrename` | Spend Cipher Shards (default 10) to undo the rename someone gave you. |
| `/recognizer optout` | Keep your messages out of the Recognizer Patrol quiz. |
| `/recognizer optin` | Let Recognizer Patrol quote your old messages again. |

Events have no commands either: members press **Sign up** (or Interested on the Discord event),
**Suggest a game** and the delay buttons on the event's posts, and admins run events from the Events tab.

The games have no commands: press the buttons on their posts. **Transmit guess** for Decrypt the Grid,
**Capture** for a Glitch Hunt glitch, **Add Ciphers** on the Data Heist vault, and the author menu on a
Recognizer Patrol quiz, **Start trivia** on a Grid Trivia round, and **Scan disc** on a Disc Check round. A Firewall Breach raid
has a button per team (Scanner, Breaker, Patcher), then **Scan**, the four answers and **Charge** during the fight, and a
button to block each breakout alert. Energy Surge and the Cipher Streak need nothing from members. Admins start or
spawn the new games by hand from their pages under **Games** on the admin web page.

The **Rewards shop** has no command either: press a button on the shop post (Rename, Undo rename, Mute,
Shield, Decrypt hint, Gift Ciphers, any custom rewards the admins made, My Ciphers). Only the rewards an admin
has switched on show up. Custom rewards are made on the admin page (Settings, Rewards, Custom), not by command.

**Name change requests** have no command: when MCP can't change a nickname itself (the member's roles are
above MCP's, or Discord refuses), `/rename`, `/unrename` and the shop post it in the audit channel for the
admins. An MCP admin changes the nickname by hand and presses **Complete** (charges the Cipher Shards and
starts or ends the rename) or **Cancel** (nothing charged).

**Mute requests** work the same way: a mute on the server owner, an Administrator or a member above MCP's role goes to the approval channel (the audit
channel when none is set). An MCP admin server mutes the member by hand and presses **Complete** or **Cancel**.

## `/mcp rank`

| Command | What it does |
| --- | --- |
| `/mcp rank list` | Every rank, its Discord role and requirements. |
| `/mcp rank set <number> [role] [min_messages] [min_energy] [min_wins] [weekly_upkeep]` | Maps a rank to a role and sets its requirements. A new number adds a rank (for example Rank 11). |
| `/mcp rank remove <number>` | Removes the highest rank, if nobody holds it. |

## `/mcp member`

| Command | What it does |
| --- | --- |
| `/mcp member setrank <member> <rank>` | Sets a member's rank by hand and swaps their rank role. |
| `/mcp member hold <member> <days>` | Skips the member's weekly upkeep check for that many days (0 clears it). |

## `/mcp energy`

| Command | What it does |
| --- | --- |
| `/mcp energy show` | Energy weights and channels that earn no Energy. |
| `/mcp energy weight <key> <value>` | Changes one weight: `message` (Energy per message), `media` (Energy per message with an image, GIF or file, instead of `message`), `message_cooldown` (seconds between counted plain messages), `media_cooldown` (seconds between counted image, GIF or file messages), `voice_points` and `voice_minutes` (Energy every N voice minutes), `stream_points` and `stream_minutes` (extra Energy every N Go Live minutes), `game_win`. |
| `/mcp energy exclude <channel or category>` | That channel (with its threads), or every channel in that category, stops earning Energy. |
| `/mcp energy include <channel or category>` | Undoes an exclusion. |

## `/mcp welcome`

| Command | What it does |
| --- | --- |
| `/mcp welcome channel [channel]` | Where welcomes are posted. Empty turns welcomes off. |
| `/mcp welcome edit` | Opens a form to edit the welcome text. Placeholders: `{user}`, `{server}`, `{channel:<name or ID>}` (also `Channels & Roles`, `Browse Channels`, `Server Guide`). |
| `/mcp welcome test` | Posts the welcome, with you as the new member, in the audit channel. Labelled as a test and pings nobody. Also on the web page's Welcome tab. |

## `/mcp config`

| Command | What it does |
| --- | --- |
| `/mcp config adminrole [role]` | Extra role allowed to run `/mcp` (Administrator only). |
| `/mcp config auditlog [channel]` | Channel that mirrors every MCP change. |
| `/mcp config promotions [channel] [announce_demotions]` | Where rank upgrades are announced; demotions are quiet unless turned on. |
| `/mcp config upkeep [floor] [warnings]` | Lowest rank the weekly check can drop anyone to (default 5), and Thursday DM warnings (`off` or `dm`). |
| `/mcp config show` | Current settings. |

## `/mcp report` (Telemetry Report)

| Command | What it does |
| --- | --- |
| `/mcp report channel [channel]` | Where the report posts at 09:00 Pacific. Empty turns it off. |
| `/mcp report ai <enabled>` | Gemini quips on or off (built-in quips otherwise). Only for servers in `HOME_SERVER_IDS`. |
| `/mcp report thresholds <values>` | Where IDLE, STABLE, ENERGIZED and POWER SURGE start, e.g. `40,100,200,350`. |
| `/mcp report memberrole [role]` | Channels this role can see count as public (named in the report). |
| `/mcp report exclude <channel or category>` / `include` | Leave a channel out of the report, or count it again. |
| `/mcp report watch <channel or category> <kind>` | Add a sector watch: `images`, `videos`, `messages`, `voice` or `all`. |
| `/mcp report unwatch <number>` | Remove a watch (numbers are in `/mcp report show`). |
| `/mcp report show` | Current settings and watches. |
| `/mcp report test` | Post the report in the audit channel now (9 AM yesterday to 9 AM today, Pacific; so far, if run before 9 AM). |

## `/mcp game` (Decrypt the Grid)

| Command | What it does |
| --- | --- |
| `/mcp game channel [channel]` | Where the rounds post (at the admin page's Round times, noon Pacific by default). Empty turns the game off. |
| `/mcp game start` | Start a new round now. It closes the current one and runs until the next round time. |
| `/mcp game reopen` | Repost the current round with its **Transmit guess** button. For a round that was locked when it was solved (before rounds stayed open all day): it opens again, the old round post and "Grid decrypted" post are deleted, the hints so far post again and the winner is announced again without the word. On an open round it just reposts it. |
| `/mcp game ai <true/false>` | Gemini picks each day's word and clue (any word in UK spelling, 5 to 10 letters), with the word list as the fallback. On by default. Only for servers in `HOME_SERVER_IDS`. |
| `/mcp game addword <word> [clue]` | Add a word (4 to 10 letters). An American spelling is saved in UK spelling. Without a clue, Gemini writes one at the 4-hour hint. |
| `/mcp game removeword <word>` | Take a word off the list. |
| `/mcp game words` | Word list size, whether Gemini picks the words, and the last 7 rounds (Gemini's marked). |
| `/mcp game ciphers <member> <amount> [reason]` | Give (or with a negative amount, take) Cipher Shards. |

## `/mcp rename`

| Command | What it does |
| --- | --- |
| `/mcp rename setup <enabled> [channel]` | Turn renames on or off and pick where they are announced. |
| `/mcp rename prices [cost] [undo_cost] [days]` | Defaults: 25 Cipher Shards, 10 to undo, 7 days. |
| `/mcp rename immune [role]` | Members with this role can't be renamed or muted. |
| `/mcp rename aicheck <enabled>` | Also ask Gemini about each name after the word filter. Only for servers in `HOME_SERVER_IDS`. |
| `/mcp rename block <term>` | Add a word or phrase to the filter. |
| `/mcp rename allow <word>` | Allow an ordinary word the filter blocks by mistake. |
| `/mcp rename unlist <term> <list>` | Remove a term you blocked or allowed. |
| `/mcp rename test <name>` | Check a name against the filter without renaming anyone. |
| `/mcp rename end <member>` | End a rename now and restore the old name (no refund). |
| `/mcp rename list` | Active renames and recent blocked tries. |

## `/mcp rewards`

| Command | What it does |
| --- | --- |
| `/mcp rewards shop [channel]` | Post the Rewards shop in that channel (or the shop channel already set), or update the post that is already there. |
| `/mcp rewards mute <enabled> [cost] [minutes] [protect_hours] [buyer_hours]` | Mute reward (a voice server mute for a member in a voice channel; text chat isn't affected). Defaults: 40 Cipher Shards, 5 minutes, the same member can't be muted again for 24 hours, one mute per buyer every 24 hours. |
| `/mcp rewards shield <enabled> [cost] [days]` | Shield reward: blocks new renames and mutes on the buyer. Defaults: 30 Cipher Shards, 3 days. |
| `/mcp rewards hint <enabled> [cost]` | Let members buy today's next Decrypt the Grid hint early, privately (default 5 Cipher Shards each). Bought hints don't lower the winner's reward. |
| `/mcp rewards gift <enabled> [daily_max]` | Let members gift Cipher Shards to each other, up to `daily_max` (default 50) per member per 24 hours. |

Rename prices stay under `/mcp rename prices`. Changing any reward updates the shop post.

## `/mcp sync`

First-run setup. Run it once after mapping Ranks 1 and 2:

1. Members who already hold a rank role keep the highest one.
2. Everyone else gets Rank 1.
3. MCP reads message history only to find Rank 1 members with 5 or more past messages and moves
   them to Rank 2. Old messages give no Energy; everyone's Energy starts at zero.

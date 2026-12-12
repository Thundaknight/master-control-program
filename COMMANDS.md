# Master Control Program commands

_Last updated: 2026-12-12_

Admin commands need Discord **Administrator** or the role set with `/mcp config adminrole`. Every
admin change is written to the audit log (and the audit channel, when one is set). Replies are private.

## Everyone

| Command | What it does |
| --- | --- |
| `/status [member]` | Shows rank, XP, Energy (lifetime and last 7 days), weekly upkeep and the next rank's requirements. |

## `/mcp rank`

| Command | What it does |
| --- | --- |
| `/mcp rank list` | Every rank, its Discord role and requirements. |
| `/mcp rank set <number> [role] [min_messages] [min_xp] [min_energy] [min_wins] [weekly_upkeep]` | Maps a rank to a role and sets its requirements. A new number adds a rank (for example Rank 11). |
| `/mcp rank remove <number>` | Removes the highest rank, if nobody holds it. |

## `/mcp member`

| Command | What it does |
| --- | --- |
| `/mcp member setrank <member> <rank>` | Sets a member's rank by hand and swaps their rank role. |
| `/mcp member hold <member> <days>` | Skips the member's weekly upkeep check for that many days (0 clears it). |

## `/mcp xp`

| Command | What it does |
| --- | --- |
| `/mcp xp show` | XP weights and channels excluded from XP. |
| `/mcp xp weight <key> <value>` | Changes one weight: `message`, `media_bonus`, `message_cooldown`, `voice_minutes_per_xp`, `stream_minutes_per_xp`, `game_win`. |
| `/mcp xp exclude <channel or category>` | That channel (with its threads), or every channel in that category, stops earning XP. |
| `/mcp xp include <channel or category>` | Undoes an exclusion. |

## `/mcp welcome`

| Command | What it does |
| --- | --- |
| `/mcp welcome channel [channel]` | Where welcomes are posted. Empty turns welcomes off. |
| `/mcp welcome edit` | Opens a form to edit the welcome text. Placeholders: `{user}`, `{server}`, `{channel:<name or ID>}`. |
| `/mcp welcome test` | Posts the welcome for yourself in the current channel. |

## `/mcp config`

| Command | What it does |
| --- | --- |
| `/mcp config adminrole [role]` | Extra role allowed to run `/mcp` (Administrator only). |
| `/mcp config auditlog [channel]` | Channel that mirrors every MCP change. |
| `/mcp config promotions [channel] [announce_demotions]` | Where rank upgrades are announced; demotions are quiet unless turned on. |
| `/mcp config upkeep [floor] [warnings]` | Lowest rank the weekly check can drop anyone to (default 5), and Thursday DM warnings (`off` or `dm`). |
| `/mcp config show` | Current settings. |

## `/mcp sync`

First-run setup. Run it once after mapping Ranks 1 and 2:

1. Members who already hold a rank role keep the highest one.
2. Everyone else gets Rank 1.
3. MCP reads message history only to find Rank 1 members with 5 or more past messages and moves
   them to Rank 2. Old messages give no XP; everyone's XP starts at zero.

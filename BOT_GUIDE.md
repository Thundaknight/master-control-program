# Master Control Program: guide

Master Control Program (MCP) runs the Grid on **Stormburst Network**: ranks from activity, welcomes,
and (in later phases) the StormBurst Grid Telemetry report, Decrypt the Grid, the admin web page and
shard-paid renames.

## Changelog

- **2026-12-12, phase 1 (foundation):** activity tracking (XP and Energy), ranks 1 to 10 with
  promotion and weekly demotion, welcome messages, voice stay logging for the coming report, `/status`
  and the `/mcp` admin commands. New setup: see "Setup" below.

## How ranks work

- **XP** is everything a member earns. **Energy** is the part from messages and voice only.
- Earning (defaults, change with `/mcp xp weight`):

  | Activity | XP | Energy |
  | --- | --- | --- |
  | Message (one per 30 seconds per member) | 3 | 3 |
  | Image, GIF or attachment on that message | +2 | 0 |
  | Every 10 voice minutes (unmuted, undeafened, not AFK, with someone else there) | 1 | 1 |
  | Every 10 minutes streaming with Go Live | +1 | 0 |
  | Winning Decrypt the Grid (phase 3) | 20 | 0 |

- Default ranks (change with `/mcp rank set`):

  | Rank | Needs (lifetime) | Weekly upkeep (Energy) |
  | --- | --- | --- |
  | 1 | Joins the server | none |
  | 2 | 5 messages | none |
  | 3 | 40 XP | none |
  | 4 | 100 XP | none |
  | 5 | 250 XP | none |
  | 6 | 600 Energy | 60 |
  | 7 | 1,200 Energy | 90 |
  | 8 | 2,000 Energy and 3 game wins | 120 |
  | 9 | 3,200 Energy | 160 |
  | 10 | 5,000 Energy | 200 |

- **Promotion** is checked whenever someone earns XP, and again every night at 00:10 Pacific. Reaching a
  rank with an upkeep also needs that much Energy in the last 7 days, so a demoted member can't bounce
  straight back. A member can climb several ranks at once. Climbing stops at a rank with no role mapped.
- **Demotion**: every Monday at 09:00 Pacific, anyone at Rank 6 or above who earned less Energy than
  their rank's upkeep last Monday to Sunday drops one rank. Nobody drops below the floor (Rank 5).
  Members on hold (`/mcp member hold`) are skipped.
- **Warnings**: with `/mcp config upkeep warnings:dm`, MCP DMs members on Thursday at 09:00 Pacific
  when they're behind the pace for their upkeep.
- Each member holds exactly one rank role. Role names and colours are read live from Discord.

## Setup

### Discord developer portal

1. Create an application and a bot. Copy the bot token.
2. Under **Bot → Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content
   Intent**.
3. Invite the bot with the `bot` and `applications.commands` scopes and the permissions **Manage
   Roles**, **Manage Nicknames**, **View Channels**, **Send Messages**, **Embed Links** and **Read
   Message History**.
4. In Server Settings → Roles, drag the MCP role **above every rank role**.

### On Thor (Unraid)

```
git clone https://github.com/Thundaknight/master-control-program /mnt/user/appdata/master-control-program-src
cd /mnt/user/appdata/master-control-program-src
cp .env.example .env      # paste DISCORD_TOKEN
docker compose -p master-control-program up -d --build
```

The database is `/mnt/user/appdata/master-control-program/mcp.db`. Back it up nightly (the n8n cron
that backs up AzerothCore can copy it). To update: `git pull` then the same `docker compose ... up -d
--build` (a plain `restart` doesn't pick up changes).

### In Discord, once

1. Map each rank to its role: `/mcp rank set number:1 role:@Stray Bit`, and so on to Rank 10.
2. `/mcp config auditlog`, `/mcp config promotions`, `/mcp welcome channel`.
3. Exclude spam or bot channels: `/mcp xp exclude`.
4. Run `/mcp sync` once. It keeps existing rank roles, gives Rank 1 to everyone else, and moves members
   with 5+ past messages to Rank 2.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | (required) | The bot token. |
| `DB_PATH` | `/data/mcp.db` | Database file inside the container. |
| `LOG_LEVEL` | `INFO` | Logging detail. |

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Bot won't start: `PrivilegedIntentsRequired` | Turn on both privileged intents in the developer portal. |
| Ranks don't change | `/mcp rank list`: is the next rank's role mapped? Is the MCP role above the rank roles? The audit channel shows a warning when Discord refuses a role change. |
| Images don't earn the media bonus | Message Content Intent is off. |
| Voice time isn't counting | Voice XP needs two people in the channel, unmuted and undeafened, not in the AFK channel or an excluded channel. |
| Scheduled checks happen at the wrong hour | They run on `America/Vancouver`; the image needs tzdata 2026.2 or newer (in `requirements.txt`). |

# Master Control Program

A self-hosted Discord bot for community servers with a Tron-style "Grid" theme. It rewards activity
with ranks, runs daily games with their own currency, posts a daily activity report, and comes with an
admin web page so most settings can be changed without typing commands.

![The admin web page's Stats tab, with example data](docs/images/admin-stats.png)

<sub>The admin web page's Stats tab, shown with example data.</sub>

## Features

- **Activity ranks.** Members earn **Energy** for messages, images, voice time and streaming. Ranks 1 to
  10 (you can add more) map to your own Discord roles and are promoted automatically. Higher ranks have
  a weekly upkeep, so members who go quiet drop one rank at a time, down to a floor you choose.
- **Welcome messages** with placeholders for the member, the server and channel links.
- **Daily Telemetry Report.** Yesterday's messages, voice time, new members, rank changes, busiest
  channel and game results, with a "Grid status" level and an optional AI-written opener.
- **Games that pay Cipher Shards.** Decrypt the Grid (a daily word puzzle with timed hints), Glitch Hunt,
  Energy Surge, Data Heist, Recognizer Patrol, Grid Trivia, Disc Check, the Cipher Streak and Firewall
  Breach, a weekend raid where three teams bring down one boss together. Members play with
  buttons on the bot's posts, not commands.
- **Rewards shop.** Members spend Cipher Shards to rename another member for a week, undo a rename,
  server mute someone in voice, buy a shield, buy a puzzle hint, gift shards, or buy custom rewards
  the admins make (handed out by an admin, who presses Complete). Names go through a
  safe-for-work filter that sees through leetspeak and lookalike letters.
- **Admin web page** with Discord login: a dashboard, server stats with charts and CSV export, member
  management, game settings with live previews of each post, and a tagged, searchable audit log and Gemini AI token usage.
- **Privacy by design.** Ordinary messages are only counted, never stored. The optional Gemini
  integration never receives usernames or messages; puzzle guesses go to it as single words, with no name attached.
  Admins can delete a member's data from the Members tab, and a server's data is deleted 30 days after MCP leaves it.
- **Terms of Service and Privacy Policy** pages, public at `/terms` and `/privacy` on the admin page's address.
  They are a template: review them before you rely on them.

## Requirements

- Python 3.12, or Docker with Docker Compose
- A Discord application with a bot user
- Optional: a domain and an HTTPS reverse proxy for the admin web page
- Optional: a [Google AI Studio](https://aistudio.google.com/) API key for Gemini text

## Installation

### 1. Create the Discord bot

1. In the [Discord Developer Portal](https://discord.com/developers/applications), create an
   application, add a bot and copy its token.
2. Under **Bot > Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content
   Intent**.
3. Invite the bot with the `bot` and `applications.commands` scopes and these permissions: Manage Roles,
   Manage Nicknames, Mute Members, View Channels, Send Messages, Embed Links and Read Message History.
   Add Manage Channels on a category if you want games to run in temporary channels there, and Pin
   Messages and Attach Files for the Firewall Breach raid post.
4. In **Server Settings > Roles**, drag the bot's role above every role it will hand out.

### 2. Configure

```bash
git clone https://github.com/Thundaknight/master-control-program.git
cd master-control-program
cp .env.example .env
```

Edit `.env`. Only `DISCORD_TOKEN` is required.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | (required) | The bot token. |
| `DB_PATH` | `/data/mcp.db` | Where the SQLite database is kept. |
| `LOG_LEVEL` | `INFO` | Logging detail. |
| `GEMINI_API_KEY` | (empty) | Optional. Report quips, puzzle clues, a real word check on puzzle guesses, trivia and raid questions, the Data Heist story, a second check on renames and the bot's daily status. Built-in text is used without it. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model. |
| `HOME_SERVER_IDS` | (empty) | Your own server's ID, or several separated by commas. Only these can use Gemini, set the bot status and see the AI Usage and Barcodes pages; empty means none can. |
| `WEB_BASE_URL` | (empty) | Public address of the admin page, such as `https://bot.example.com`. |
| `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` | (empty) | From the application's **OAuth2** page. |
| `WEB_SESSION_SECRET` | (empty) | 32 or more random characters that sign login cookies. |
| `WEB_PORT` | `8095` | Port the admin page listens on. |
| `LEGAL_CONTACT` | (empty) | Contact shown on the public `/terms` and `/privacy` pages: a link, an email address or a sentence. Empty points people to their server's administrators. |

The admin page starts only when `WEB_BASE_URL`, both client values and `WEB_SESSION_SECRET` are set.
Add `WEB_BASE_URL/callback` (for example `https://bot.example.com/callback`) under **OAuth2 >
Redirects** in the Developer Portal, and point your reverse proxy at the web port. A session secret can
be made with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### 3. Run

**With Docker (recommended):**

```bash
docker compose up -d --build
```

The database is kept in the volume mounted at `/data`. Change the host path under `volumes` in
`docker-compose.yml` to suit your machine, and back up `mcp.db` regularly. To update, run `git pull`
and the same command again.

**Without Docker:**

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
DB_PATH=./mcp.db python -m mcpbot
```

### 4. First-time setup in Discord

1. Map each rank to a role: `/mcp rank set number:1 role:@YourRole`, and so on for each rank.
2. Pick channels for the audit log, promotions, welcomes, the daily report and the games
   (`/mcp config auditlog`, `/mcp config promotions`, `/mcp welcome channel`, `/mcp report channel`,
   `/mcp game channel`), or do it all on the admin page.
3. Leave spam or bot channels out of Energy with `/mcp energy exclude`.
4. Run `/mcp sync` once. Members who already hold a rank role keep it, everyone else gets Rank 1, and
   members with 5 or more past messages move to Rank 2.
5. Turn on the games and rewards you want under **Games** and **Settings** on the admin page.

## Usage

### For members

| Command | What it does |
| --- | --- |
| `/status [member]` | Rank, Energy, weekly upkeep and what the next rank needs. |
| `/ciphers` | Your Cipher Shard balance. |
| `/rename <member> <name>` | Spend Cipher Shards to rename another member for 7 days. |
| `/unrename` | Pay to undo a rename someone gave you. |
| `/recognizer optout` / `optin` | Keep your messages out of, or back in, the Recognizer Patrol quiz. |

Games and the rewards shop are played with the buttons on the bot's posts.

### For admins

Members with **Administrator**, or the admin role set with `/mcp config adminrole`, can use the `/mcp`
commands and the admin web page. The main groups are:

| Group | Used for |
| --- | --- |
| `/mcp rank`, `/mcp member` | Ranks, their requirements, and setting or holding a member's rank. |
| `/mcp energy` | How much Energy each activity earns, and which channels earn none. |
| `/mcp welcome`, `/mcp config` | Welcome text, audit and promotion channels, upkeep floor and warnings. |
| `/mcp report` | The daily report's channel, thresholds, exclusions and test posts. |
| `/mcp game`, `/mcp rename`, `/mcp rewards` | Decrypt the Grid, the rename filter and prices, and the rewards shop. |

Every change is written to the audit log (kept 90 days, or 180 for admin changes and log ins). Scheduled jobs run on Pacific time (`America/Vancouver`),
and times in the bot's posts are Discord timestamps, so each reader sees their own time zone.

## Documentation

- **[Admin guide (BOT_GUIDE.md)](BOT_GUIDE.md):** full setup, how ranks, games and rewards work, the
  admin web page, troubleshooting and the changelog.
- **[Command reference (COMMANDS.md)](COMMANDS.md):** every command and its options.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Game and rank rules live in plain Python modules with no Discord calls (such as `grid.py`,
`telemetry.py` and `decrypt.py`), the cogs in `mcpbot/cogs` do the Discord work, and the tests use
fakes in place of Discord. The admin page is `mcpbot/web.py` (aiohttp, running in the bot's process).

## Credits

The name filter uses the
[LDNOOBW English list](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words)
(`mcpbot/data/blocklist_en.txt`), licensed CC BY 4.0.

The UK spelling table (`mcpbot/data/uk_spelling.txt`) is a cut-down version of
[VarCon](http://wordlist.aspell.net/), copyright Kevin Atkinson and Benjamin Titze; its notice is in the file.
